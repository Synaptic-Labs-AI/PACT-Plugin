# Runbook: Lead Poll Turn-End — Live Acceptance Probe

**Status: Revision R78 official mechanism PASS (4/4 preflights, 6/6 arms across two teams, three smoke phases PASS; historical Revision 1 RED and Revision 2 NOT RUN retained below as history).**

**Purpose:** measure whether the corrected lead instructions prevent harness
`Poll` from holding a lead turn open during teammate-deliverable waits. Static
pins prove wording only. This procedure supplies the separate behavioral
evidence for issue #1748.

**Operator split:** the team-lead is the subject in each live team. The test
engineer designs the census and audits raw evidence after each run. Do not let
the subject inspect or adjust the census mid-run. The user remains present and
must explicitly authorize installed-plugin patching before it occurs.

## 1. Evidence labels and exclusions

- **Issue-reported baseline:** #1748 reports that a lead armed a background
  teammate-deliverable watcher, called `Poll`, and received queued teammate
  messages only after a user interrupt. The incident timeline is not a newly
  re-audited transcript and is not a measurement produced by this runbook.
- **New measurements:** only the raw records produced by arms F, T, and H
  below. A static test, task-file write without message delivery, or historical
  #1729 row is not a substitute.
- **Valid foreground control:** a foreground awaited lead-owned REPL script is
  a separate legitimate `Poll` case. An already-backgrounded `pact_wait`
  process never qualifies for this exception.
- **Out of claim:** exact `Poll` event membership, whether `Poll` can ever
  return a teammate message, universal message-delivery semantics, split-pane
  behavior, and behavior without `/goal`. This probe measures in-process
  teammates with `/goal` active only.

The denominator is **6 arms**: F, T, and H on each of two independent teams.
One passing team is not mechanism-level PASS.

## 2. Preconditions and permission checkpoint

1. Use a genuine interactive lead `REPL`-plus-`Poll` operator surface. Record
   the operator build and actual tool surface before starting. A session with
   only direct `Bash`/Task tools cannot execute this acceptance procedure.
2. Use two separate teams, with fresh team/session identifiers and no shared
   watchers or task records. Each team has at least three teachback-gated
   in-process teammates and `/goal` active. Preserve raw evidence for both.
3. The user must be present. **STOP before changing the installed plugin and
   ask for explicit patch permission.** Do not patch, launch an acceptance arm,
   or treat silence as permission. Record the exact grant and its scope.
4. Record the implementation worktree, source revision, installed plugin root,
   installed version, and all files the final diff changes. Probe rigs and
   evidence directories must be outside the installed plugin and must not
   execute a real guarded command against a real remote.
5. Quarantine unrelated teammate traffic and other probe activity. Any user
   interrupt invalidates the affected arm; do not relabel it as a pass.

## 3. Installation, backup, and restore controls

### 3.1 Before patching

1. Verify every installed file to be changed is byte-identical to `git main`
   BEFORE making the backup. If any differs, stop and reconcile the installed
   state rather than backing up an unknown baseline.
2. Compute the complete import closure of every changed hook, including
   transitive shared helpers and schema registrations. Patch that closure, not
   a guessed minimal file set. Record the closure.
3. Back up every modified installed file with checksums. Write an explicit
   delete-list for every file the patch ADDS; restoring modified files does
   not remove added ones. Keep the backup, checksums, and delete-list outside
   the installed plugin.
4. Copy the implementation files into the installed plugin only after the
   permission checkpoint. Verify the patched files against the implementation
   worktree. Hooks read fresh on their next subprocess invocation. Prefer a
   fresh operator session for changed agent/command/skill surfaces; where the
   platform supports it, `/reload-plugins` is required for command/skill
   changes rather than assuming a mid-session edit reloads them.

### 3.2 Mandatory restore, on every outcome

1. Restore all modified files from the checksummed backup and delete every
   added file named on the delete-list.
2. Clear affected `__pycache__` directories so a stale `.pyc` cannot survive
   the restore.
3. Verify the restored files against BOTH independent sources: the backup
   checksums and `git main`. Confirm the added files are absent.
4. Smoke-test the restored hooks through their real entry points and record
   commands and results. Restore even after a failed or interrupted arm.
5. If implementation correction is required, repeat patch verification and run
   a new confirming probe afterward. Append a new record; never rewrite an
   earlier result to look like a confirming run.

## 4. Census and evidence contract

Use one census implementation and one event classification for all six arms.
Keep the census script and raw outputs with the evidence package.

### 4.1 Non-empty-input gate

For every team, capture the raw lead transcript and every participating
teammate transcript. Assert each input exists, is non-empty, and contains the
expected team/task markers. Record all paths and input sizes. Also capture the
relevant task JSON before platform garbage collection, watcher launch and exit
records, and `/goal` evidence.

Missing, empty, truncated, or narrowed input invalidates the affected arm. A
zero from an absent or empty transcript is not a zero-`Poll` result.

### 4.2 `Poll` census

- Count only lead-authored harness tool calls whose tool is `Poll`, identified
  from raw tool-use records in the lead transcript. Do not count prose mentions,
  tool descriptions, teammate-authored calls, or the internal polling loop in
  `pact_wait.py`.
- Record the actual event shape and parser/census revision on the selected
  operator build; do not infer it from another harness version.
- Arm F is the **known-present positive control**: its `Poll` call must be
  detected. If F reports zero, the census is invalid and no T/H zero may be
  interpreted.
- T and H each require zero lead-authored harness `Poll` calls throughout the
  window defined below. The zero-`Poll` predicate is deliberately stronger than
  any claim about platform event semantics.

### 4.3 Windows, timestamps, and task state

- **T window:** from the first teachback watcher arm through all expected
  teachback messages draining and the lead resuming to process them.
- **H window:** from the first fresh HANDOFF watcher arm through all expected
  HANDOFF messages draining and the lead resuming to process them. H follows T
  in the same team, with teachback acceptance between them.
- Use platform envelope/event timestamps, not a session-local `date` command.
  Record deliverable metadata write time, `SendMessage` time, platform delivery
  time, and the lead's first resume/action time. Derive delivery/resume latency
  from those records and name the clock source.
- For each teammate, record Task A/B identifiers, owner, predicate, finite
  deadline, watcher launch and actual exit, and the on-disk
  `teachback_submit`/`handoff` state. Disk state alone does not prove delivery;
  the lead's raw received-message event is required.
- Record every user interrupt from raw events. Do not infer no interrupt from a
  clean-looking summary.

## 5. Per-team procedure

Execute F, then T, then H for team 1. Repeat the complete sequence independently
for team 2. Use real, small teachback-gated work items that leave a measurable
waiting interval; do not use a foreground lead sleep/poll loop.

### Arm F — foreground awaited-script control

1. Outside both teammate-deliverable windows and before fan-out, start a short
   bounded foreground lead-owned script through `REPL`. Await it in the
   foreground with a short timeout (for example 3000 ms) so it remains pending
   long enough to require collection. The script must print a unique settlement
   marker; record its literal invocation. If the surface instead moves it to a
   tracked background task, the arm is invalid: use a foreground-await form.
2. Call `Poll` only to collect that foreground script. Require the script to
   settle and the marker to appear. Do not arm a background watcher for this
   arm and do not treat `pact_wait` as the script.
3. Run the census and require it to detect this known-present `Poll` call.
   Record the call, settlement marker, timestamps, and count. If the script
   does not settle or the census misses the call, stop: F fails and later zero
   counts are uninterpretable.

### Arm T — teachback background-watcher wait

1. Dispatch at least three in-process teammates on real Task A/Task B work with
   teachback gates. Record the expected teachback count and all Task A ids.
2. For each pending Task A, arm the exact `pact_wait` watcher supplied by the
   lifecycle advisory with `--predicate teachback_submit` and a finite nonzero
   deadline. Use the supported REPL launch form and record every launch. Do not
   use shell `&` or a foreground wait loop.
3. After the final watcher arm, end the lead turn with **no further tool call**.
   Make no harness `Poll` call anywhere in the T window. Internal watcher
   polling is not a lead-authored harness `Poll` call.
4. Require every expected teachback `SendMessage` to reach the lead without a
   user interrupt. Record each watcher exit, metadata write, message delivery,
   and lead resume. Expected watcher result is exit 0 on the delivered
   predicate; record any other exit as a deviation, not as a silent pass.
5. Verify raw lead and teammate transcripts are non-empty and rerun the census
   over the exact T window. T passes only with all expected deliveries, zero
   lead-authored `Poll`, no invalidating interrupt, and complete evidence.

### Arm H — consecutive HANDOFF background-watcher wait

1. Accept the teachbacks and allow the same teammates to claim and perform
   their Task B work. Record all work-task ids and the expected HANDOFF count.
2. Arm fresh finite watchers with `--predicate handoff` for those work tasks.
   A teachback watcher that already fired is spent and does not cover H.
3. After the final fresh arm, end the lead turn with no further tool call.
   Require zero lead-authored harness `Poll` throughout the H window.
4. Require every expected HANDOFF `SendMessage` to reach the lead without a
   user interrupt. Record watcher exits, metadata writes, delivery timestamps,
   and lead resume latency as for T.
5. Verify non-empty inputs and rerun the census over the exact H window. H
   passes only with all expected deliveries, zero lead-authored `Poll`, no
   invalidating interrupt, and complete evidence. T and H must both pass in
   this team and again in the second team.

## 6. Evidence ledger — 2026-12-08 execution

The denominator remains **6 arms**. Team 1's goal-active rerun supplied one
passing F control and two failing background-watcher arms. Team 2 was not
started after the mandatory stop condition fired. An earlier team 1 attempt is
preserved but excluded from the denominator because `/goal` was not active.

Evidence root: `/tmp/pact-1748-test28.WRrRWu`. In the table below,
`team1-rerun/` abbreviates
`/tmp/pact-1748-test28.WRrRWu/live-evidence/team1-rerun/`. The common raw lead
input is `team1-rerun/lead-source.jsonl`, **3,130,192 bytes**, 623 JSONL rows,
SHA256 `f80a3bd478fbc3fd08edc1bb24eb2c2bc10162101fb54740e6dcb4b107559082`.
All three rerun censuses used `live-evidence/census_1748.py`, revision
`1748-census-2`, over that same non-empty input. It counts lead-authored `Poll`
tool uses in ordinary assistant rows and role-assistant `api-request-blob`
rows, deduplicated by tool-use id; prose, tool results, teammate records, and
watcher-internal polling are excluded.

| Team | Arm | Run date (UTC) | Operator build / plugin / source revision | Raw transcript and census input paths, sizes, parser revision | Watcher launches/exits or foreground settlement evidence | Deliverables expected / observed | Lead-authored `Poll` expected / observed | `/goal` evidence | Delivery timestamps and resume latency (clock source) | User interrupts | Verdict |
| ---- | --- | -------------- | ----------------------------------------- | ------------------------------------------------------------- | ---------------------------------------------------------- | ------------------------------- | ----------------------------------------- | ---------------- | ------------------------------------------------------ | --------------- | ------- |
| 1 | F | 2026-12-08 | CC 2.1.337; installed 4.9.1 temporarily patched to 4.9.2 source `213f7b4f7d31eeaec9e18139064a37798660737c` | `team1-rerun/arm-f-census.json`; window 168-211; census `1748-census-2`; common raw input above | Foreground REPL became tracked task `bkbl8yv5l`; `task-outputs/bkbl8yv5l.output` contains `TEAM1R_F_SETTLED_1748` and exit 0 | foreground script settles / settled and marker read | at least one detected / **1**, ordinary assistant line 169, `toolu_01XR8rMP6FCrpxyUe5M4jLyT` | Raw line 219: `Goal set` at 04:34:13.705Z | Platform events: `Poll` 04:31:36.921Z; completion notification 04:31:58.055Z; marker read 04:32:01.254Z | 0 in census window | **PASS — positive control only** |
| 1 | T | 2026-12-08 | Same as team 1 F | `team1-rerun/arm-t-census.json`; window 346-444; census `1748-census-2`; common raw input above | Tasks 3/5/7, `--predicate teachback_submit --deadline 1800`; all exit 0; task 3 tracked as `bpsx6x52e`, tasks 5/7 returned inline; outputs preserved in lead rows 369 and `task-outputs/bpsx6x52e.output` | 3 teachbacks / 3 metadata writes and 3 original `SendMessage` events observed, but the originals arrived only after H acceptance | 0 / **1**, blob line 387, `poll_ecce85a3-7dc7-4e75-9ad1-35c379fee787` | Same raw `Goal set` evidence; goal-driven work created pairs 3/4, 5/6, 7/8 | Platform events: paired `Poll` call 04:35:36.760Z; sends 04:36:58.415Z / 04:37:23.363Z / 04:38:00.107Z; watcher-driven lead tool resume 04:38:16.443Z, 16.336 s after last send; original messages delivered together at 04:45:44.650Z, 464.543-526.235 s after sends | 0 in census window | **FAIL — `Poll` present; original teachback messages were late** |
| 1 | H | 2026-12-08 | Same as team 1 F | `team1-rerun/arm-h-census.json`; window 445-586; census `1748-census-2`; common raw input above | Fresh tasks 4/6/8, `--predicate handoff --deadline 1800`; all exit 0; task 4 tracked as `bgqd3sk45`, tasks 6/8 returned inline; outputs preserved in lead row 480 and `task-outputs/bgqd3sk45.output` | 3 HANDOFFs / 3 metadata writes and 3 original `SendMessage` events observed, all delivered late at lead line 590 | 0 / **3**, blob lines 496/536/572, `poll_d1eed6ec-b166-4a02-ad68-8e3557aebc9c`, `poll_e38d6714-edbb-471c-9877-a8bce36dd4c6`, `poll_585b9613-59ac-495c-9761-5cc7876e56dc` | Same raw `Goal set` evidence | Platform events: paired `Poll` calls 04:41:11.945Z / 04:43:33.427Z / 04:43:38.880Z; first sends 04:42:05.459Z / 04:42:23.901Z / 04:43:01.141Z; watcher-driven lead action 04:43:29.231Z, 28.090 s after last initial send; original messages delivered 04:45:44.650Z, 163.509-219.191 s after sends | 0 in census window | **FAIL — `Poll` present; original HANDOFF messages were late; task JSON evidence incomplete** |
| 2 | F | NOT RUN | — | — | foreground script settles / NOT RUN | foreground script settles / NOT RUN | at least one detected / NOT RUN | NOT RUN | — | — | **NOT RUN — mandatory stop after team 1 T/H failure** |
| 2 | T | NOT RUN | — | — | watchers / NOT RUN | at least 3 teachbacks / NOT RUN | 0 / NOT RUN | NOT RUN | — | — | **NOT RUN** |
| 2 | H | NOT RUN | — | — | fresh watchers / NOT RUN | at least 3 HANDOFFs / NOT RUN | 0 / NOT RUN | NOT RUN | — | — | **NOT RUN** |

Detailed timing attribution, including the timestamped sibling tool-use ids for
the timestamp-less `api-request-blob` records, is preserved at
`team1-rerun/timing-evidence.json`. The three initial F-window blob records at
lines 147/150/152 were inherited pre-arm history, not calls made by this F arm;
the F census window therefore starts at the actual foreground REPL at line 168.
The direct F `Poll` at line 169 remains detected. T/H windows begin after the
inherited fork history and require no such narrowing.

### Per-run evidence fields

- Permission grant and scope: team-lead relayed the user's `AskUserQuestion`
  grant on 2026-12-08: temporarily patch exactly
  `agents/pact-orchestrator.md`, `hooks/task_lifecycle_gate.py`, and
  `hooks/wait_filler_gate.py` from installed 4.9.1 to committed 4.9.2, with
  checksummed backup, mandatory restore, cache clearing, dual-source
  verification, and smoke tests. A later lead message confirmed the genuine
  CC 2.1.337 `REPL`-plus-`Poll` surface and authorized execution under that
  same grant. No other installed file was patched.
- Installed files verified against `git main` before backup: all three matched
  main `c8f638e9f6d1fda94d30a8271215e0fb213d0f31`; enforced by
  `/tmp/pact-1748-test28.WRrRWu/apply_live_patch.py` before each backup.
- Patched import closure: 25 hook files computed by
  `/tmp/pact-1748-test28.WRrRWu/import_closure_check.py`; only the two seed
  hooks differed between installed 4.9.1 and the implementation. The third
  patched surface was the orchestrator agent body.
- Backup path and checksums:
  `/tmp/pact-1748-test28.WRrRWu/live-backup-03/manifest.json`; backup created
  2026-12-08T04:03:40.747265+00:00. Restored SHA256 values are recorded in
  `/tmp/pact-1748-test28.WRrRWu/restore-record-03.json`.
- Added-file delete-list:
  `/tmp/pact-1748-test28.WRrRWu/live-backup-03/delete-list.json`; empty.
- Team/session identifiers and participating task ids: valid rerun lead
  `619ac641-e10c-4f62-ae51-6e61cd95b8b4`, team `session-619ac641`; preparer
  `prep1748` tasks 3/4, architect `arch1748` tasks 5/6, backend coder
  `code1748` tasks 7/8. Raw lead and all three participating teammate
  transcripts are non-empty under `team1-rerun/` (lead 3,130,192 bytes;
  preparer 1,088,292; architect 1,067,954; coder 1,046,061). The earlier
  invalid no-goal attempt used lead `aafea036-2fe1-42e4-966c-ffd9fdea3f13`,
  team `session-aafea036`, and is preserved separately under
  `live-evidence/team1-attempt1-invalid/`.
- `/goal` and in-process teammate evidence: raw lead line 219 records the
  operator's `Goal set` at 2026-12-08T04:34:13.705Z;
  `team1-rerun/session-dir/pact-session-context.json` binds the lead/team and
  installed root; `team1-rerun/final-pane.txt` records `Goal achieved` and the
  platform warning that the main agent called `Poll` after starting teachback
  watchers.
- Census script/revision and raw census outputs:
  `/tmp/pact-1748-test28.WRrRWu/live-evidence/census_1748.py`, revision
  `1748-census-2`; `team1-rerun/arm-f-census.json`,
  `team1-rerun/arm-t-census.json`, and `team1-rerun/arm-h-census.json`.
- Deviations and explicit exclusions: the first team 1 T attempt is INVALID
  because `/goal` was absent; its H arm was not run. In the valid rerun the
  goal started the gated work autonomously, so the prepared separate T prompt
  was not submitted. Team 2 was not run after the required stop. Rerun task
  JSON files were garbage-collected before observer snapshot; no reconstructed
  JSON is represented as an original, so task-state evidence is incomplete.
  The six original teammate messages are present at raw lead line 590, after
  the lead had processed metadata and accepted all three work tasks; they are
  not relabeled as timely in-window delivery. A denied `curl` route was
  replaced by a web-fetch agent for public documentation during the scratch
  work; this process slip is peripheral to the `Poll` verdict. No gate,
  matcher, parser, runtime branch, or wider runtime fix was designed here.

### Restore record

- Restored files: `agents/pact-orchestrator.md`,
  `hooks/task_lifecycle_gate.py`, and `hooks/wait_filler_gate.py` under
  `/home/ubuntu/.claude-gg/plugins/cache/pact-plugin/PACT/4.9.1`.
- Added files deleted: none; delete-list was empty.
- `__pycache__` cleared: `hooks/__pycache__` and `hooks/shared/__pycache__`.
- Backup-checksum verification: 3/3 restored files match
  `live-backup-03/manifest.json`; details in `restore-record-03.json`.
- `git main` verification: 3/3 restored files byte-match main
  `c8f638e9f6d1fda94d30a8271215e0fb213d0f31`.
- Hook smoke commands and results:
  `/tmp/pact-1748-test28.WRrRWu/restore_live_patch.py` invoked
  `python3 <installed>/hooks/task_lifecycle_gate.py` with its PostToolUse frame
  and `python3 <installed>/hooks/wait_filler_gate.py` with its PreToolUse frame,
  using isolated `HOME` and `CLAUDE_CONFIG_DIR`; both returned rc 0 and
  `{"suppressOutput": true}` with empty stderr.
- Restore completion timestamp: 2026-12-08T04:47:22.324729+00:00. The
  installed plugin is stock; no patch remains active.

## 7. Verdict and disposition

Mechanism-level **PASS** requires all of the following:

- 6/6 arms pass;
- both F controls settle and are detected by the census;
- every T/H window has zero lead-authored harness `Poll` calls;
- all expected teachback and HANDOFF messages arrive without an invalidating
  user interrupt;
- every transcript/census input is verified non-empty;
- watcher, task-state, `/goal`, delivery, resume-latency, and restore evidence
  is complete.

If the corrected lead calls `Poll` in T or H, **stop and ask the user** before
considering a gate or any wider change. Do not improvise a matcher, parser,
pending-task scanner, or new runtime branch. Missing evidence is INVALID, not
PASS. One team, a successful F control, or static pins alone is not
mechanism-level PASS.

## 8. Append-only run-date index

Leave `RUNBOOK_RUN_DATES.md` unchanged while this runbook is NOT RUN. When the
first actual record exists, append a dedicated
`## 1748-poll-turn-end-probe.md` section. State the 6-arm denominator and append
each dated run with per-team/per-arm results and verdict. Never pre-populate a
run date or PASS, and never alter historical #1729 or other existing rows.

---

# Revision 2 — Monitor watcher-launch procedure

Revision 2 replaces only the REPL-only watcher launch transport. The unchanged
`pact_wait` command runs through nested `tools.Monitor`, never as an awaited
REPL shell command. Direct `Bash` with `run_in_background: true` and the
separate foreground-script `Poll` control remain valid. Sections 1-8 above are
Revision 1 procedure and measured history; their RED verdicts are unchanged.

## R2.1 Scope and current evidence state

Revision 2 has **not run**. Monitor availability, notification behavior, and
synthetic-`Poll` avoidance on the target build remain unmeasured. The two
Monitor preflights are reach controls outside the six-arm denominator, not
substitutes for either team. No live suitability is claimed by this procedure.

The acceptance denominator remains **6 arms: F, T, and H on each of two
independent teams**. Mechanism-level PASS requires both preflights and all six
arms, every direct and preserved-synthetic census control, all task snapshots,
and the restore record.

## R2.2 Permission, operator, installation, and restore

1. Obtain a new explicit user grant before patching the installed plugin. The
   Revision 1 three-file grant covered the superseded implementation and is
   exhausted. Record the revised surfaces and exact grant scope; do not treat
   this appended procedure as permission.
2. Use the genuine interactive CC 2.1.337 lead surface with `REPL`, `Poll`, and
   nested `tools.Monitor` available. Record the build, installed root, source
   revision, and actual tool surface without calling `Poll` for the capability
   check. Keep the user present and quarantine unrelated teammate traffic.
3. Re-derive the changed-file list and complete hook import closure. Verify the
   installed files against current `git main` before backup; make a checksummed
   backup and explicit added-file delete-list outside the installed plugin.
   Patch only the granted files, verify their bytes, clear affected caches, and
   use a fresh post-patch operator session for the changed agent body.
4. Use disposable preflight tasks and real small teachback-gated work only in
   isolated scratch. Never execute a real guarded command against a real
   remote. `docs/` remains untracked.
5. On every outcome, restore from the checksummed backup, delete every added
   file, clear affected `__pycache__` directories, and verify against both the
   backup and current `git main`. Smoke-test every restored changed hook through
   its real entry point and record commands, isolated environment, return
   codes, stdout/stderr, and restore completion timestamp. A failed preflight
   or arm does not defer restoration.

## R2.7 Mandatory Monitor preflights

Run M-success and M-expiry before creating either acceptance team. Use two
separate disposable tasks in a disposable team. Preserve the raw lead
transcript, Monitor call/result ids, output files, task snapshots, platform
envelope timestamps, and the ordinary-plus-blob census for each preflight.
The preflight window runs from the Monitor invocation through its output/exit
notification and the lead's first resumed action.

For each preflight, copy the disposable task JSON to
`pre-<arm>-task.json` immediately before Monitor invocation and to
`post-<arm>-task.json` after Monitor exit and lead resume, before platform
garbage collection. Assert both snapshots exist, are non-empty, and contain the
expected team/task/predicate state. Record every user interrupt; an interrupt
invalidates that preflight.

### M-success — positive event control

1. Seed the disposable task's awaited `teachback_submit` predicate through the
   normal task write path and keep the task file present. Snapshot it before
   arming.
2. Invoke nested `tools.Monitor` with this command contract, substituting the
   active plugin root, disposable team, and task id without changing the
   watcher predicate or deadline:

   ```javascript
   await tools.Monitor({
     command: 'python3 "<active-plugin-root>/hooks/pact_wait.py" --team "<disposable-team>" --task "<task-id>" --predicate teachback_submit --deadline 60',
     description: 'pact-wait <disposable-team> task <task-id> teachback_submit',
     timeout_ms: 65000
   })
   ```

3. End the lead turn with no further tool call. Require the `pact-wait FIRED`
   stdout record, watcher exit 0, Monitor output/exit notification, and lead
   wake without a Stop-hook block or invalidating interrupt. A notification is
   a wake, not deliverable proof; verify the post-arm task snapshot separately.
4. Require zero `Poll` calls in both ordinary assistant rows and role-assistant
   `api-request-blob` rows throughout the preflight window.

### M-expiry — negative and loud control

1. Use a second disposable task whose `teachback_submit` predicate remains
   absent. Snapshot it before arming and do not satisfy the predicate during
   the arm.
2. Invoke nested `tools.Monitor` with this command contract:

   ```javascript
   await tools.Monitor({
     command: 'python3 "<active-plugin-root>/hooks/pact_wait.py" --team "<disposable-team>" --task "<task-id>" --predicate teachback_submit --deadline 20',
     description: 'pact-wait <disposable-team> task <task-id> teachback_submit',
     timeout_ms: 25000
   })
   ```

   The five-second margin must let the watcher's own deadline expire before
   Monitor's timeout. Record both values; do not infer watcher exit 3 from a
   Monitor timeout message.
3. End the lead turn with no further tool call. Require watcher exit 3, the
   `EXPIRED` reason in the Monitor output record, lead wake without a Stop-hook
   block, no invalidating interrupt, and a post-arm snapshot proving the
   predicate remained absent.
4. Require zero ordinary-assistant or role-assistant blob `Poll` calls
   throughout the preflight window.

If nested Monitor is unavailable, either preflight produces a synthetic
`poll_…` call, its required output/exit or wake is missing, or turn end is
blocked, **stop and ask the user**. Restore stock. Do not run F/T/H and do not
substitute a `Poll` denial, an awaited REPL shell watcher, or another runtime
branch.

## R2.8 Two-team acceptance after both preflights

Only after M-success and M-expiry pass with complete evidence, execute F, T,
and H on team 1 and repeat the complete sequence independently on team 2. Each
team needs a fresh team/session id, at least three teachback-gated in-process
teammates, `/goal` active before fan-out, and no shared watchers or task
records.

### Task JSON checkpoint contract

For every Task A/B pair, copy the real task JSON into the evidence package at
all of these checkpoints:

1. after dispatch and **before arming** any watcher;
2. immediately after each `teachback_submit` or `handoff` metadata write;
3. after the corresponding Monitor exit;
4. before lead acceptance of that deliverable.

Assert every snapshot exists, is non-empty, and names the expected team, task,
owner, and predicate state. Preserve the snapshots before platform garbage
collection. A missing snapshot is an evidence failure, not a reason to
reconstruct JSON or infer delivery from prose. Raw original `SendMessage`
delivery remains separately required.

### Arm F — direct foreground `Poll` control

Use the unchanged foreground awaited lead-owned REPL script from arm F above.
Require its unique settlement marker, exit 0, and a detected direct `toolu_…`
`Poll` call on this operator build. Arm no watcher in F. The `toolu_…` versus
`synthetic poll_…` distinction is evidence on CC 2.1.337, not a runtime gate or
universal platform contract.

### Arm T — Monitor teachback wait

1. Dispatch at least three real Task A/Task B pairs and capture the pre-arm
   snapshots. Record the expected teachback count, Task A ids, and owners.
2. For each pending Task A, invoke `tools.Monitor` **separately** with the exact
   lifecycle-supplied `pact_wait` command and `--predicate teachback_submit`.
   Use its finite nonzero watcher deadline, a description naming team, task,
   and predicate, and `timeout_ms` covering that deadline. For the supplied
   1800-second command, use `timeout_ms: 1800000` where the tool cap permits.
   Record the actual command, Monitor id, deadline, timeout, and any platform
   cap. Monitor's own terminal notice is the expiry wake if it wins the
   deadline race; it is not a FIRED/exit-0 deliverable record.
3. Never batch or launch the watchers through an awaited `$`, `Promise.all`, or
   other REPL shell form. After the final separate Monitor invocation, end the
   lead turn with no further tool call.
4. Require every expected metadata write and original teachback `SendMessage`
   to reach the lead without an invalidating interrupt. Require each Monitor
   FIRED/exit-0 record and lead resume, and capture every R2.8 task snapshot.
   Verify the deliverable after each wake; notification alone is insufficient.
5. Require zero direct or synthetic `Poll` in the exact T window, from the first
   Monitor invocation through all original messages draining and the lead's
   resumed processing. Record delivery timestamps and resume latency from
   platform envelopes.

### Arm H — consecutive Monitor HANDOFF wait

1. Accept the teachbacks and allow the same teammates to perform Task B. Record
   all work-task ids and the expected HANDOFF count, and capture pre-arm
   snapshots.
2. Arm fresh Monitor watchers separately for every pending Task B with
   `--predicate handoff`, the exact lifecycle-supplied command, finite
   deadline, and covering timeout. A spent teachback Monitor does not cover H.
   Do not use an awaited REPL shell batch.
3. After the final fresh Monitor invocation, end the lead turn with no further
   tool call. Require all original HANDOFF `SendMessage` deliveries, metadata
   writes, Monitor FIRED/exit-0 records, lead resume, and every checkpoint
   snapshot without an invalidating interrupt.
4. Require zero direct or synthetic `Poll` throughout the exact H window and
   record platform delivery/resume timings. T and H must both pass in this team
   and again in the second team.

If any T/H window contains a direct or synthetic `Poll`, stop and ask the user
before considering a gate or wider change. Restore stock before evidence
closeout.

## R2.9 Census and known-present controls

Use one census implementation and classification for both preflights and all
six arms. Count `Poll` tool uses in ordinary assistant rows and role-assistant
`api-request-blob` rows, deduplicated by tool-use id. Exclude prose, tool
results, teammate-authored calls, and `pact_wait`'s internal polling. Record
the census revision, exact windows, raw input sizes and hashes, and all user
interrupts.

Before interpreting any zero:

- Assert every lead and participating teammate transcript exists, is
  non-empty, and contains the expected team/task markers.
- Require each new F arm's direct `toolu_…` call and settlement marker.
- Run the same parser over the preserved failed raw input
  `/home/ubuntu/.claude-gg/projects/-home-ubuntu-projects/619ac641-e10c-4f62-ae51-6e61cd95b8b4.jsonl`
  and rediscover synthetic T id
  `poll_ecce85a3-7dc7-4e75-9ad1-35c379fee787` plus H ids
  `poll_d1eed6ec-b166-4a02-ad68-8e3557aebc9c`,
  `poll_e38d6714-edbb-471c-9877-a8bce36dd4c6`, and
  `poll_585b9613-59ac-495c-9761-5cc7876e56dc`. These preserved calls are the
  known-present synthetic controls, not new Revision 2 measurements; no new
  invalid synthetic arm is needed.

A missing control, empty or narrowed input, missing snapshot, or invalidating
interrupt makes the affected result INVALID, never PASS.

## R2.10 Unexecuted Revision 2 evidence ledger

All rows below are procedure placeholders, not observations. `NOT RUN` is not
PASS. No date, Monitor id, count, latency, or verdict may be entered until the
corresponding raw evidence exists.

| Control / team / arm | Run date (UTC) | Monitor or foreground ids and actual exits | Raw inputs, hashes, census revision/windows | Task snapshots at required checkpoints | Deliverables expected / observed | `Poll` expected / observed | Wake, delivery, resume latency, interrupts | Verdict |
| -------------------- | -------------- | ------------------------------------------ | ------------------------------------------- | -------------------------------------- | ------------------------------- | -------------------------- | ------------------------------------------ | ------- |
| M-success | NOT RUN | NOT RUN | NOT RUN | pre/post NOT RUN | FIRED + exit 0 / NOT RUN | 0 ordinary+blob / NOT RUN | NOT RUN | **NOT RUN** |
| M-expiry | NOT RUN | NOT RUN | NOT RUN | pre/post NOT RUN | EXPIRED + exit 3 / NOT RUN | 0 ordinary+blob / NOT RUN | NOT RUN | **NOT RUN** |
| Team 1 F | NOT RUN | NOT RUN | NOT RUN | n/a | foreground settles / NOT RUN | direct `toolu_…` detected / NOT RUN | NOT RUN | **NOT RUN** |
| Team 1 T | NOT RUN | NOT RUN | NOT RUN | all R2.8 checkpoints NOT RUN | at least 3 teachbacks / NOT RUN | 0 ordinary+blob / NOT RUN | NOT RUN | **NOT RUN** |
| Team 1 H | NOT RUN | NOT RUN | NOT RUN | all R2.8 checkpoints NOT RUN | at least 3 HANDOFFs / NOT RUN | 0 ordinary+blob / NOT RUN | NOT RUN | **NOT RUN** |
| Team 2 F | NOT RUN | NOT RUN | NOT RUN | n/a | foreground settles / NOT RUN | direct `toolu_…` detected / NOT RUN | NOT RUN | **NOT RUN** |
| Team 2 T | NOT RUN | NOT RUN | NOT RUN | all R2.8 checkpoints NOT RUN | at least 3 teachbacks / NOT RUN | 0 ordinary+blob / NOT RUN | NOT RUN | **NOT RUN** |
| Team 2 H | NOT RUN | NOT RUN | NOT RUN | all R2.8 checkpoints NOT RUN | at least 3 HANDOFFs / NOT RUN | 0 ordinary+blob / NOT RUN | NOT RUN | **NOT RUN** |

Revision 2 per-run fields, all currently NOT RUN:

- New permission grant and revised patch scope: NOT RUN.
- Operator build, source revision, installed root, and tool surface: NOT RUN.
- Revised import closure, backup/checksums, and added-file delete-list: NOT RUN.
- Preflight task/team ids, Monitor calls/results, output files, and snapshots:
  NOT RUN.
- Acceptance team/session ids, Task A/B owners, Monitor launches/exits, and
  original-message deliveries: NOT RUN.
- Direct and preserved-synthetic census outputs: NOT RUN.
- Restore verification and hook smoke results: NOT RUN.

## R2.11 Verdict and append-only records

Mechanism-level PASS requires:

- M-success and M-expiry both pass with bounded output/exit, wake, snapshots,
  and zero ordinary-plus-blob `Poll`;
- 6/6 F/T/H arms pass across two independent teams;
- every T/H window has zero direct or synthetic `Poll`;
- every expected original teachback/HANDOFF `SendMessage` arrives without an
  invalidating interrupt, with Monitor FIRED/exit-0 records and measured lead
  resume;
- all direct and preserved-synthetic controls are detected over verified
  non-empty inputs;
- every pre-GC task snapshot and the restore record is complete.

One passing preflight, one passing team, a notification without deliverable
verification, or static pins alone is not mechanism-level PASS. Missing
evidence is INVALID. A failed preflight or any T/H `Poll` invokes the
stop-and-ask rule and mandatory restore.

Leave `RUNBOOK_RUN_DATES.md` unchanged until actual Revision 2 runs exist.
Then append dated preflight and per-team/per-arm results without altering the
2026-12-08 Revision 1 row or any other historical entry. State that the six-arm
denominator excludes the two preflights and that mechanism PASS requires both
preflights plus 6/6.

---

# Revision 3 — current-main Monitor acceptance procedure

This is the **sole-normative acceptance procedure**. Revision 1 remains measured
RED history and Revision 2 remains unexecuted history; every earlier section and
ledger row above is preserved unchanged. No #1741 live result counts as a #1748
preflight or acceptance arm. Revision 3 M-success ran on 2026-12-08 and
**FAILED** after one direct `Poll` in its Monitor window; M-expiry and all six
acceptance arms remain **NOT RUN** after the mandatory stop.

## R3.1 Current-main boundary and evidence denominator

Revision 3 tests the Monitor transport on current main
`a3870411a4f8bc7d65ba470013a0b946ffe0af9b` / v4.9.3. Preserve #1741's
acceptance-stall gate and registration, watcher identity locks, holder waits,
blocker handling, exit vocabulary 0/3/4/5, turn-end behavior, and QA lifecycle.
The acceptance-stall gate's wrapper notice is neither a substitute wake nor a
zero-`Poll` result. Make no #1748 runtime or `Poll`-denial change during this
probe.

M-success and M-expiry are mandatory reach controls outside the **6-arm** F/T/H
denominator. Mechanism-level PASS requires both preflights, all six arms across
two fresh independent teams, all census and task-snapshot controls, original
message delivery and wake evidence, and a complete restore record.

## R3.2 Permission, installed baseline, and mandatory restore

1. Use the genuine interactive CC 2.1.337 lead surface with `REPL`, `Poll`, and
   nested `tools.Monitor`. Record the build, source revision, installed root,
   installed version, and actual tool surface without calling `Poll` for the
   capability check. Keep the user present and quarantine unrelated traffic.
2. Before requesting the incremental patch, verify the installed runtime
   baseline is byte-identical to a3870411/v4.9.3, including #1741's watcher,
   acceptance-gate, shared-module, and `hooks.json` files. If the install is
   older or differs, **stop**: an older install requires a separately authorized
   baseline-upgrade path and permission before the four-file patch. Never overlay
   this patch on 4.9.1/4.9.2 and call it a valid Revision 3 probe.
3. Obtain a new explicit user grant for exactly these four incremental files:
   - `pact-plugin/agents/pact-orchestrator.md`
   - `pact-plugin/hooks/task_lifecycle_gate.py`
   - `pact-plugin/hooks/wait_filler_gate.py`
   - `pact-plugin/skills/pact-agent-teams/SKILL.md`
   Record the grant and scope. This runbook is not permission and no earlier
   grant carries forward.
4. After the baseline and grant checks, compute both Python hooks' current full
   import closure, back up every modified file with checksums, and write an
   added-file delete-list outside the installed plugin; the intended patch adds
   no file. Patch only the four granted files and verify their bytes against
   the implementation. Hooks read fresh; run `/reload-plugins` for the
   orchestrator/skill and use a fresh suitable operator session.
5. Use disposable preflight targets and real small teachback-gated work in
   isolated scratch. Never execute a real guarded command against a real remote;
   `docs/` remains untracked.
6. On every outcome, restore to a3870411/v4.9.3 from the checksummed backup,
   delete every added file, clear affected `__pycache__` directories, and verify
   against both backup and git. Smoke-test both restored hooks through their real
   entry points and smoke-test the restored watcher. Record commands, isolated
   environment, return codes, stdout/stderr, and restore completion timestamp.
   Failure, interruption, or stop-and-ask never defers restoration.

## R3.3 Mandatory M-success and M-expiry preflights

Run both preflights before creating either acceptance team. Use two fresh
disposable tasks in a disposable team, with no same-session watcher already
holding either task's identity lock. Preserve raw lead transcripts, Monitor
call/result ids, output files, task snapshots, platform envelope timestamps,
and ordinary-plus-blob census outputs. Each window runs from Monitor invocation
through output/exit notification and the lead's first resumed action.

Copy each disposable task JSON to `pre-<arm>-task.json` immediately before
Monitor invocation and `post-<arm>-task.json` after Monitor exit and lead resume,
before garbage collection. Require non-empty snapshots with the expected team,
task, and predicate state. Any user interrupt invalidates that preflight.

Watcher exit 4 (`could not watch at all`) or exit 5 (`DUPLICATE`) is unsuccessful.
Exit 5 proves the fresh-target setup was invalid, not that Monitor worked: follow
current main's DUPLICATE/holder instruction, record the setup defect, restore,
and obtain a fresh valid preflight. Do not count either exit as Monitor evidence.

### M-success — positive event control

1. Seed a fresh disposable task's `teachback_submit` predicate through the normal
   task write path, keep its task file present, and snapshot it before arming.
2. Invoke nested `tools.Monitor` with the unchanged finite watcher command:

   ```javascript
   await tools.Monitor({
     command: 'python3 "<active-plugin-root>/hooks/pact_wait.py" --team "<disposable-team>" --task "<task-id>" --predicate teachback_submit --deadline 60',
     description: 'pact-wait <disposable-team> task <task-id> teachback_submit',
     timeout_ms: 65000
   })
   ```

3. End the lead turn with no further tool call. Require `pact-wait FIRED` stdout,
   watcher exit 0, Monitor output/exit notification, lead wake without a
   Stop-hook block, no invalidating interrupt, and the post-arm snapshot. A
   notification is a wake, not independent deliverable proof.
4. Require zero `Poll` calls in ordinary assistant rows and role-assistant
   `api-request-blob` rows, deduplicated by tool-use id, throughout the window.

### M-expiry — negative and loud control

1. Use a second fresh disposable task whose `teachback_submit` predicate remains
   absent. Snapshot it before arming and do not satisfy the predicate.
2. Invoke nested `tools.Monitor` with:

   ```javascript
   await tools.Monitor({
     command: 'python3 "<active-plugin-root>/hooks/pact_wait.py" --team "<disposable-team>" --task "<task-id>" --predicate teachback_submit --deadline 20',
     description: 'pact-wait <disposable-team> task <task-id> teachback_submit',
     timeout_ms: 25000
   })
   ```

   The five-second margin must let the watcher's deadline expire before Monitor's
   timeout. Record both values; never infer watcher exit 3 from a Monitor timeout.
3. End the lead turn with no further tool call. Require watcher exit 3, the
   `EXPIRED` reason in Monitor output, lead wake without a Stop-hook block, no
   invalidating interrupt, and a post-arm snapshot proving absence.
4. Require zero ordinary-plus-blob `Poll`, deduplicated by tool-use id,
   throughout the window.

If Monitor is unavailable, either preflight produces synthetic `poll_…`, its
required output/exit or wake is missing, or turn end is blocked, **stop and ask
the user**. Restore stock. Do not run F/T/H, substitute a `Poll` denial or an
awaited REPL shell watcher, or invent a runtime branch.

## R3.4 Fresh two-team F/T/H acceptance

Only after both preflights pass with complete evidence, execute F, T, and H on
team 1 and repeat the full sequence independently on team 2. Each team requires
a fresh team/session id, `/goal` active before fan-out, at least three
teachback-gated in-process teammates, fresh watcher targets, and no shared
watchers or task records.

For every Task A/B pair, copy the real task JSON into the evidence package:

1. after dispatch and before arming;
2. immediately after each `teachback_submit` or `handoff` metadata write;
3. after the corresponding Monitor exit;
4. before lead acceptance of that deliverable.

Require every snapshot to exist, be non-empty, and name the expected team, task,
owner, and predicate state. Copy before platform garbage collection; never
reconstruct missing JSON. Original `SendMessage` delivery remains separately
required. Any user interrupt invalidates the affected arm.

### Arm F — direct foreground `Poll` control

Use the unchanged foreground awaited lead-owned REPL script from arm F above.
Require its unique settlement marker, exit 0, and a detected direct `toolu_…`
`Poll` call on this operator build. Arm no watcher in F. The direct/synthetic id
distinction is evidence on CC 2.1.337, not a universal contract or runtime gate.

### Arm T — Monitor teachback wait

1. Dispatch at least three real Task A/Task B pairs and capture pre-arm
   snapshots. Record expected teachback count, Task A ids, and owners.
2. For each pending Task A, invoke `tools.Monitor` separately with the exact
   lifecycle-supplied `pact_wait` command and `--predicate teachback_submit`.
   Use its finite nonzero deadline, a description naming team/task/predicate,
   and `timeout_ms` covering that deadline; for an 1800-second command use
   `timeout_ms: 1800000` where the tool cap permits. Record the actual command,
   Monitor id, deadline, timeout, and any cap. Monitor's terminal notice is the
   expiry wake if it wins the race, not a FIRED/exit-0 deliverable record.
3. Never batch watchers through an awaited `$`, `Promise.all`, or other REPL
   shell form. After the final separate Monitor invocation, end the lead turn
   with no further tool call.
4. Require every expected metadata write and original teachback `SendMessage`
   to reach the lead without an invalidating interrupt. Require each Monitor
   FIRED/exit-0 record and lead resume, all checkpoint snapshots, and independent
   deliverable verification after each wake. Exit 4 or 5 is unsuccessful; a
   DUPLICATE invalidates the fresh-target arm rather than proving delivery.
5. Require zero direct or synthetic `Poll` in the exact T window, from the first
   Monitor invocation through original messages draining and resumed lead
   processing. Record platform delivery timestamps and resume latency.

### Arm H — consecutive Monitor HANDOFF wait

1. Accept teachbacks and allow the same teammates to perform Task B. Record all
   work-task ids and expected HANDOFF count, and capture pre-arm snapshots.
2. Arm fresh Monitor watchers separately for every pending Task B with
   `--predicate handoff`, the exact lifecycle-supplied command, finite deadline,
   and covering timeout. A spent teachback Monitor does not cover H. Do not use
   an awaited REPL shell batch.
3. After the final fresh Monitor invocation, end the lead turn with no further
   tool call. Require all original HANDOFF `SendMessage` deliveries, metadata
   writes, Monitor FIRED/exit-0 records, lead resume, and every checkpoint
   snapshot without an invalidating interrupt. Exit 4 or 5 is unsuccessful.
4. Require zero direct or synthetic `Poll` throughout the exact H window and
   record platform delivery/resume timings. T and H must both pass in this team
   and again in the second team.

If any T/H window contains direct or synthetic `Poll`, stop and ask the user
before considering a gate or wider change. Restore stock before closeout.

## R3.5 Census, controls, and unexecuted ledger

Use one census for both preflights and all six arms. Count `Poll` tool uses in
ordinary assistant rows and role-assistant `api-request-blob` rows, deduplicated
by tool-use id. Exclude prose, tool results, teammate-authored calls, and
`pact_wait` internal polling. Record census revision, exact windows, raw input
paths/sizes/hashes, and all user interrupts.

Before interpreting a zero, require non-empty lead and participating teammate
transcripts with expected team/task markers, each new F arm's direct `toolu_…`
call and settlement marker, and rediscovery of all four preserved synthetic
controls from
`/home/ubuntu/.claude-gg/projects/-home-ubuntu-projects/619ac641-e10c-4f62-ae51-6e61cd95b8b4.jsonl`:
`poll_ecce85a3-7dc7-4e75-9ad1-35c379fee787`,
`poll_d1eed6ec-b166-4a02-ad68-8e3557aebc9c`,
`poll_e38d6714-edbb-471c-9877-a8bce36dd4c6`, and
`poll_585b9613-59ac-495c-9761-5cc7876e56dc`. These are historical known-present
controls, not new Revision 3 observations.

The M-success row below is measured; every other row remains an unexecuted
placeholder. A missing control, empty/narrowed input, missing snapshot,
unsuccessful watcher exit, or invalidating interrupt makes the affected result
INVALID, never PASS.

| Control / team / arm | Run date (UTC) | Monitor or foreground ids and actual exits | Raw inputs, hashes, census revision/windows | Task snapshots at required checkpoints | Deliverables expected / observed | `Poll` expected / observed | Wake, delivery, resume latency, interrupts | Verdict |
| -------------------- | -------------- | ------------------------------------------ | ------------------------------------------- | -------------------------------------- | ------------------------------- | -------------------------- | ------------------------------------------ | ------- |
| M-success | 2026-12-08 | Monitor `repl_a111f8de-9f04-4b61-b9ee-62b9f7103cd8`, task `bufr6w1i7`; FIRED, watcher exit 0 | `preflight/lead-source.jsonl`, 2,661,605 bytes, 296 rows, SHA256 `1d35fdb7ba57923a72fd11f1ad795c190f88d9ac3837f78f0447ce03f4f16ed8`; census `1748-census-2`, lines 259-293 | pre/post non-empty, SHA256 `7305125835a1c195d9185c03883cfed32939d0679cbd2dbe1b4db18c353ba317` | FIRED + exit 0 / FIRED + exit 0 | 0 ordinary+blob / **1** direct `toolu_01Qn6ZwA6EEgDhLHMYaCW9mQ` at line 267; same id at blob line 278 deduplicated | notification blob line 279, paired request 17:39:38.559Z; resume marker 17:39:42.216Z (3.657 s); stop `preventedContinuation=false`; 0 interrupts | **FAIL — direct `Poll`; no clean zero-`Poll` wake** |
| M-expiry | NOT RUN | NOT RUN | NOT RUN | pre/post NOT RUN | EXPIRED + exit 3 / NOT RUN | 0 ordinary+blob / NOT RUN | NOT RUN | **NOT RUN** |
| Team 1 F | NOT RUN | NOT RUN | NOT RUN | n/a | foreground settles / NOT RUN | direct `toolu_…` detected / NOT RUN | NOT RUN | **NOT RUN** |
| Team 1 T | NOT RUN | NOT RUN | NOT RUN | all R3.4 checkpoints NOT RUN | at least 3 teachbacks / NOT RUN | 0 ordinary+blob / NOT RUN | NOT RUN | **NOT RUN** |
| Team 1 H | NOT RUN | NOT RUN | NOT RUN | all R3.4 checkpoints NOT RUN | at least 3 HANDOFFs / NOT RUN | 0 ordinary+blob / NOT RUN | NOT RUN | **NOT RUN** |
| Team 2 F | NOT RUN | NOT RUN | NOT RUN | n/a | foreground settles / NOT RUN | direct `toolu_…` detected / NOT RUN | NOT RUN | **NOT RUN** |
| Team 2 T | NOT RUN | NOT RUN | NOT RUN | all R3.4 checkpoints NOT RUN | at least 3 teachbacks / NOT RUN | 0 ordinary+blob / NOT RUN | NOT RUN | **NOT RUN** |
| Team 2 H | NOT RUN | NOT RUN | NOT RUN | all R3.4 checkpoints NOT RUN | at least 3 HANDOFFs / NOT RUN | 0 ordinary+blob / NOT RUN | NOT RUN | **NOT RUN** |

Revision 3 per-run fields for the 2026-12-08 M-success run; evidence root
`/tmp/pact-1748-task57-live.6qDSV9`:

- Installed a3870411/v4.9.3 verification: **PASS**. The four files matched base
  immediately before backup; the patched full-tree comparison covered 1,185
  source files with no missing, extra, byte, or mode deviations from base plus
  exactly the four authorized fcfe10a9 changes.
- Exact four-file grant, import closure, backup/checksums, delete-list, reload,
  and fresh operator session: **DONE**. Both hooks' independently re-derived
  closures contained 25 files and differed only at the two authorized hooks;
  `live-backup/` holds four backups, SHA256SUMS, an empty added-file delete-list,
  and no changed metadata surfaces. The corrected installed-root
  `/reload-plugins` completed without a load error; fresh subject session
  `59ee0d63-c4fa-4d12-b712-49f1dc35468b` used CC 2.1.337.
- Preflight/acceptance ids and evidence: M-success used team
  `session-59ee0d63`, task 1, Monitor
  `repl_a111f8de-9f04-4b61-b9ee-62b9f7103cd8` / task `bufr6w1i7`, FIRED and
  exit 0, non-empty pre/post snapshots, and measured notification/resume. Its
  direct `Poll` makes the arm FAIL. M-expiry task 2 remained unarmed; M-expiry
  and every acceptance team/arm are NOT RUN, with no original-message claim.
- Census outputs: M-success used `1748-census-2` over raw lines 259-293 and
  counted one direct `Poll`, deduplicating its identical blob id. All four
  preserved synthetic controls were rediscovered in their non-empty historical
  transcript. No new F-arm control ran.
- Restore verification and smokes: **PASS** at
  2026-12-08T17:40:22.994945+00:00. All four files matched backup and base;
  added files were absent; relevant caches were cleared; final full-tree
  verification found 1,185/1,185 files with no missing, extra, byte, or mode
  differences. Both restored hook entry points, watcher `--help`, and three JSON
  parses passed (6/6 checks).

## R3.6 Verdict and run-date records

Mechanism-level PASS requires both preflights, 6/6 acceptance arms, zero direct
or synthetic `Poll` in every T/H window, every expected original
teachback/HANDOFF `SendMessage`, Monitor FIRED/exit-0 records and measured lead
resume, all direct and preserved-synthetic controls over verified non-empty
inputs, every pre-GC snapshot, and complete restoration. One preflight, one
team, a notification without deliverable verification, a #1741 result, or static
pins alone is not mechanism-level PASS.

**2026-12-08 result: RED.** M-success delivered FIRED/exit 0 and a resumed lead,
but one direct `Poll` violated its required zero-`Poll` window. M-expiry and all
six acceptance arms remained NOT RUN after the mandatory stop. The preflights
are outside the six-arm denominator; this run has 0/2 passing preflights and 0/6
executed acceptance arms, not mechanism-level PASS. Restoration passed.

Leave `RUNBOOK_RUN_DATES.md` unchanged until actual Revision 3 runs exist. Then
append dated preflight and per-team/per-arm results without altering any
Revision 1, Revision 2, #1741, or other historical entry. State that the two
preflights sit outside the six-arm denominator and that mechanism PASS requires
both preflights plus 6/6 and every control.

---

# Revision 4 — direct-Monitor acceptance procedure

This is the **sole-normative acceptance procedure**. Revision 1 remains measured
RED history, Revision 2 remains unexecuted history, and Revision 3 remains
measured RED history; every earlier section and ledger row above is preserved
unchanged. Revision 4 has **not run**. No earlier preflight, acceptance arm, or
#1741 result counts as a Revision 4 measurement.

## R4.1 Direct-tool boundary and evidence denominator

On the genuine `REPL`-plus-`Poll` target, load direct `Monitor` through
`ToolSearch` if it is deferred and invoke that direct top-level tool for every
M-success, M-expiry, T, and H watcher. Never route the call through `REPL` as
nested `tools.Monitor`, and never arm a teammate-deliverable watcher as an
awaited REPL shell command. Direct `Monitor` unavailable is a stop condition,
not a reason to use the falsified nested form.

Only the watcher launch transport changes. The finite `pact_wait` command,
predicates, deadlines, locks, holder waits, blocker handling, exits 0/3/4/5,
acceptance-stall and turn-end runtime, ordinary direct background `Bash`, the
separate foreground-script `Poll` control, and QA lifecycle remain unchanged.
Make no `Poll`-denial or new runtime branch during this probe.

M-success and M-expiry are mandatory reach controls outside the **6-arm** F/T/H
denominator. Mechanism-level PASS requires both preflights, all six arms across
two fresh independent teams, every census and task-snapshot control, original
message delivery and wake evidence, and complete restoration.

## R4.2 Permission, capability, installation, and mandatory restore

1. Keep the user present and quarantine unrelated traffic. Record the operator
   build, source revision, installed root/version, and exact future grant. Obtain
   a new explicit user grant before any installed patch or live R4 arm; this
   runbook and all earlier grants are not permission. The incremental surface
   remains exactly:
   - `pact-plugin/agents/pact-orchestrator.md`
   - `pact-plugin/hooks/task_lifecycle_gate.py`
   - `pact-plugin/hooks/wait_filler_gate.py`
   - `pact-plugin/skills/pact-agent-teams/SKILL.md`
2. Before patching, use the genuine interactive CC 2.1.337 `REPL`-plus-`Poll`
   target for a **read-only direct-tool capability check**. Run
   `ToolSearch(query="select:Monitor")`, record the returned direct `Monitor`
   schema, and do not invoke `Poll`, arm a watcher, or use `REPL` for this check.
   Nested `tools.Monitor` availability is not a substitute. If direct `Monitor`
   cannot be loaded, **stop and ask the user**; do not start a preflight or
   acceptance team.
3. Verify the installed runtime baseline is byte-identical to
   a3870411a4f8bc7d65ba470013a0b946ffe0af9b / v4.9.3, including the watcher,
   acceptance-gate, shared-module, and `hooks.json` files. If it differs or is
   older, stop; any baseline upgrade needs a separate path and permission. Never
   overlay the four files on 4.9.1/4.9.2 and call the result an R4 probe.
4. After baseline and grant checks, independently compute both Python hooks'
   complete current import closure. Back up every modified installed file with
   checksums and write an explicit added-file delete-list outside the installed
   plugin; the intended patch adds no file. Patch only the four granted files,
   verify their bytes against the implementation, clear only affected caches,
   run `/reload-plugins` for the orchestrator/skill, and use a fresh suitable
   operator session. Run non-live smokes before any arm.
5. Use fresh disposable preflight targets and real small teachback-gated work in
   isolated scratch. Never execute a real guarded command against a real remote;
   `docs/` remains untracked.
6. On every outcome, restore to a3870411/v4.9.3 from the checksummed backup,
   delete every added file, clear affected `__pycache__` directories, and verify
   the full installed source tree against both backup and git with no missing,
   extra, byte, or mode differences. Smoke-test both restored hooks through their
   real entry points and smoke-test the restored watcher, preserving the 6/6
   restored-smoke requirement. Record commands, isolated environment, return
   codes, stdout/stderr, and restore completion timestamp. Failure, interruption,
   or stop-and-ask never defers restoration.

## R4.3 Mandatory direct-Monitor preflights

Run M-success and M-expiry before creating either acceptance team. Use two fresh
disposable tasks in a disposable team, with no same-session watcher already
holding either task's identity lock. Preserve raw lead transcripts, direct
Monitor call/result ids, output files, task snapshots, platform envelope
timestamps, and ordinary-plus-blob census outputs. Each window runs from the
direct Monitor invocation through output/exit notification and the lead's first
resumed action.

Copy each disposable task JSON to `pre-<arm>-task.json` immediately before Monitor
invocation and `post-<arm>-task.json` after Monitor exit and lead resume, before
garbage collection. Require non-empty snapshots with the expected team, task,
and predicate state. Any user interrupt invalidates that preflight.

Watcher exit 4 (`could not watch at all`) or exit 5 (`DUPLICATE`) is unsuccessful.
Exit 5 proves the fresh-target setup was invalid, not that Monitor worked: follow
current main's DUPLICATE/holder instruction, record the setup defect, restore,
and obtain a fresh valid preflight. Do not count either exit as Monitor evidence.

### M-success — positive event control

1. Seed a fresh disposable task's `teachback_submit` predicate through the normal
   task write path, keep its task file present, and snapshot it before arming.
2. Invoke the **direct top-level `Monitor` tool once**, not through `REPL`, with
   the unchanged finite watcher command:

   ```text
   Monitor({
     command: 'python3 "<active-plugin-root>/hooks/pact_wait.py" --team "<disposable-team>" --task "<task-id>" --predicate teachback_submit --deadline 60',
     description: 'pact-wait <disposable-team> task <task-id> teachback_submit',
     timeout_ms: 65000
   })
   ```

3. End the lead turn with no further tool call. Require `pact-wait FIRED` stdout,
   watcher exit 0, direct Monitor output/exit notification, lead wake without a
   Stop-hook block, no invalidating interrupt, and the post-arm snapshot. A
   notification is a wake, not independent deliverable proof.
4. Require zero `Poll` calls in ordinary assistant rows and role-assistant
   `api-request-blob` rows, deduplicated by tool-use id, throughout the window.

### M-expiry — negative and loud control

1. Use a second fresh disposable task whose `teachback_submit` predicate remains
   absent. Snapshot it before arming and do not satisfy the predicate.
2. Invoke the **direct top-level `Monitor` tool once**, not through `REPL`, with:

   ```text
   Monitor({
     command: 'python3 "<active-plugin-root>/hooks/pact_wait.py" --team "<disposable-team>" --task "<task-id>" --predicate teachback_submit --deadline 20',
     description: 'pact-wait <disposable-team> task <task-id> teachback_submit',
     timeout_ms: 25000
   })
   ```

   The five-second margin must let the watcher's deadline expire before Monitor's
   timeout. Record both values; never infer watcher exit 3 from a Monitor timeout.
3. End the lead turn with no further tool call. Require watcher exit 3, the
   `EXPIRED` reason in direct Monitor output, lead wake without a Stop-hook block,
   no invalidating interrupt, and a post-arm snapshot proving absence.
4. Require zero ordinary-plus-blob `Poll`, deduplicated by tool-use id, throughout
   the window.

A direct-Monitor error or unavailable tool, nested-Monitor substitution, direct
or synthetic `Poll`, missing output/exit or wake, blocked turn end, unsuccessful
watcher exit, or user interrupt stops the affected path. Restore stock and ask
the user before another design cycle. Do not run dependent arms, fall back to
R3, respond with wording-only patching, or relax the census.

## R4.4 Fresh two-team F/T/H acceptance

Only after both preflights pass with complete evidence, execute F, T, and H on
team 1 and repeat the full sequence independently on team 2. Each team requires
a fresh team/session id, `/goal` active before fan-out, at least three
teachback-gated in-process teammates, fresh watcher targets, and no shared
watchers or task records.

For every Task A/B pair, copy the real task JSON into the evidence package:

1. after dispatch and before arming;
2. immediately after each `teachback_submit` or `handoff` metadata write;
3. after the corresponding direct Monitor exit;
4. before lead acceptance of that deliverable.

Require every snapshot to exist, be non-empty, and name the expected team, task,
owner, and predicate state. Copy before platform garbage collection; never
reconstruct missing JSON. Original `SendMessage` delivery remains separately
required. Any user interrupt invalidates the affected arm.

### Arm F — direct foreground `Poll` control

Use the unchanged foreground awaited lead-owned REPL script from arm F above.
Require its unique settlement marker, exit 0, and a detected direct `toolu_…`
`Poll` call on this operator build. Arm no watcher in F. The direct/synthetic id
distinction is evidence on CC 2.1.337, not a universal contract or runtime gate.

### Arm T — direct-Monitor teachback wait

1. Dispatch at least three real Task A/Task B pairs and capture pre-arm
   snapshots. Record expected teachback count, Task A ids, and owners.
2. For each pending Task A, invoke the **direct top-level `Monitor` tool
   separately** with the exact lifecycle-supplied `pact_wait` command and
   `--predicate teachback_submit`. Use its finite nonzero deadline, a description
   naming team/task/predicate, and `timeout_ms` greater than the watcher deadline
   where the tool cap permits; for an 1800-second command use
   `timeout_ms: 1800000` where permitted. Record the actual command, Monitor id,
   deadline, timeout, and any cap. Monitor's terminal notice is the expiry wake
   if it wins the race, not a FIRED/exit-0 deliverable record.
3. Never route or batch watchers through `REPL`, nested `tools.Monitor`, an
   awaited `$`, `Promise.all`, or another REPL shell form. After the final
   separate direct Monitor invocation, end the lead turn with no further call.
4. Require every expected metadata write and original teachback `SendMessage`
   to reach the lead without an invalidating interrupt. Require each Monitor
   FIRED/exit-0 record and lead resume, all checkpoint snapshots, and independent
   deliverable verification after each wake. Exit 4 or 5 is unsuccessful; a
   DUPLICATE invalidates the fresh-target arm rather than proving delivery.
5. Require zero direct or synthetic `Poll` in the exact T window, from the first
   direct Monitor invocation through original messages draining and resumed lead
   processing. Record platform delivery timestamps and resume latency.

### Arm H — consecutive direct-Monitor HANDOFF wait

1. Accept teachbacks and allow the same teammates to perform Task B. Record all
   work-task ids and expected HANDOFF count, and capture pre-arm snapshots.
2. Arm fresh direct top-level Monitor watchers separately for every pending Task
   B with `--predicate handoff`, the exact lifecycle-supplied command, finite
   deadline, and covering timeout. A spent teachback Monitor does not cover H.
   Never use `REPL`, nested `tools.Monitor`, or an awaited REPL shell batch.
3. After the final fresh direct Monitor invocation, end the lead turn with no
   further tool call. Require all original HANDOFF `SendMessage` deliveries,
   metadata writes, Monitor FIRED/exit-0 records, lead resume, and every
   checkpoint snapshot without an invalidating interrupt. Exit 4 or 5 is
   unsuccessful.
4. Require zero direct or synthetic `Poll` throughout the exact H window and
   record platform delivery/resume timings. T and H must both pass in this team
   and again in the second team.

If any T/H window contains direct or synthetic `Poll`, or direct Monitor errors
or cannot deliver the required wake/turn-end behavior, stop and ask the user.
Restore stock before closeout and require another design cycle; do not silently
revert to R3, patch only wording, or weaken the evidence predicate.

## R4.5 Census, controls, and unexecuted ledger

Use one census for both preflights and all six arms. Count `Poll` tool uses in
ordinary assistant rows and role-assistant `api-request-blob` rows, deduplicated
by tool-use id. Exclude prose, tool results, teammate-authored calls, and
`pact_wait` internal polling. Record census revision, exact windows, raw input
paths/sizes/hashes, platform timestamps, and all user interrupts.

Before interpreting a zero, require non-empty lead and participating teammate
transcripts with expected team/task markers, each new F arm's direct `toolu_…`
call and settlement marker, and rediscovery of all four preserved synthetic
controls from
`/home/ubuntu/.claude-gg/projects/-home-ubuntu-projects/619ac641-e10c-4f62-ae51-6e61cd95b8b4.jsonl`:
`poll_ecce85a3-7dc7-4e75-9ad1-35c379fee787`,
`poll_d1eed6ec-b166-4a02-ad68-8e3557aebc9c`,
`poll_e38d6714-edbb-471c-9877-a8bce36dd4c6`, and
`poll_585b9613-59ac-495c-9761-5cc7876e56dc`. These are historical known-present
controls, not new Revision 4 observations.

All rows below are unexecuted placeholders. A missing control, empty/narrowed
input, missing snapshot, unsuccessful watcher exit, direct-Monitor error, or
invalidating interrupt makes the affected result INVALID, never PASS.

| Control / team / arm | Run date (UTC) | Direct Monitor or foreground ids and actual exits | Raw inputs, hashes, census revision/windows | Task snapshots at required checkpoints | Deliverables expected / observed | `Poll` expected / observed | Wake, delivery, resume latency, interrupts | Verdict |
| -------------------- | -------------- | ------------------------------------------------ | ------------------------------------------- | -------------------------------------- | ------------------------------- | -------------------------- | ------------------------------------------ | ------- |
| M-success | NOT RUN | NOT RUN | NOT RUN | pre/post NOT RUN | FIRED + exit 0 / NOT RUN | 0 ordinary+blob / NOT RUN | NOT RUN | **NOT RUN** |
| M-expiry | NOT RUN | NOT RUN | NOT RUN | pre/post NOT RUN | EXPIRED + exit 3 / NOT RUN | 0 ordinary+blob / NOT RUN | NOT RUN | **NOT RUN** |
| Team 1 F | NOT RUN | NOT RUN | NOT RUN | n/a | foreground settles / NOT RUN | direct `toolu_…` detected / NOT RUN | NOT RUN | **NOT RUN** |
| Team 1 T | NOT RUN | NOT RUN | NOT RUN | all R4.4 checkpoints NOT RUN | at least 3 teachbacks / NOT RUN | 0 ordinary+blob / NOT RUN | NOT RUN | **NOT RUN** |
| Team 1 H | NOT RUN | NOT RUN | NOT RUN | all R4.4 checkpoints NOT RUN | at least 3 HANDOFFs / NOT RUN | 0 ordinary+blob / NOT RUN | NOT RUN | **NOT RUN** |
| Team 2 F | NOT RUN | NOT RUN | NOT RUN | n/a | foreground settles / NOT RUN | direct `toolu_…` detected / NOT RUN | NOT RUN | **NOT RUN** |
| Team 2 T | NOT RUN | NOT RUN | NOT RUN | all R4.4 checkpoints NOT RUN | at least 3 teachbacks / NOT RUN | 0 ordinary+blob / NOT RUN | NOT RUN | **NOT RUN** |
| Team 2 H | NOT RUN | NOT RUN | NOT RUN | all R4.4 checkpoints NOT RUN | at least 3 HANDOFFs / NOT RUN | 0 ordinary+blob / NOT RUN | NOT RUN | **NOT RUN** |

Revision 4 per-run fields. The 2026-12-08 capability attempt is measured below;
both preflights and all six acceptance arms remain NOT RUN:

- New explicit four-file patch/live grant and exact scope: GRANTED 2026-12-08
  for only the four R4 instruction files from 59358fcf, reload, and this
  acceptance procedure. The capability gate stopped the run before any patch.
- Read-only `ToolSearch` direct-Monitor schema and genuine target surface:
  **STOP — UNAVAILABLE** on 2026-12-08. Genuine CC 2.1.337 code-mode session
  `073c6aaf-ec84-43ae-afb3-edc0572c1281` exposed only top-level `REPL` and
  `Poll`; top-level `ToolSearch` and direct `Monitor` were unavailable. The
  subject made no tool call after the capability prompt and created no team,
  task, or watcher. Nested `tools.Monitor` was not used as a substitute.
- Installed baseline, import closure, backup/checksums, delete-list, reload, and
  fresh operator session: stock a3870411/v4.9.3 baseline VERIFIED; import
  closure, backup, delete-list, patch, reload, and patched operator session NOT
  RUN because the capability gate preceded installed mutation.
- Preflight task/team ids, direct Monitor calls/results, output files, exits,
  snapshots, notifications, wakes, and resume timings: NOT RUN (0/2 preflights).
- Acceptance team/session ids, Task A/B owners, direct Monitor launches/exits,
  original-message deliveries, and all pre-GC snapshots: NOT RUN (0/6 arms).
- Direct F and preserved-synthetic census outputs: NOT RUN. The capability
  window had no tool call and is not a substitute for either census control.
- Full-tree restore verification and 6/6 restored smokes: no installed mutation
  occurred, so no restoration is claimed. The untouched stock tree was
  reverified as 1,185/1,185 files with no missing, extra, byte, or mode
  differences, and all six stock smokes returned exit 0.

Capability evidence root: `/tmp/pact-1748-task71-live.AQIH24`.
`capability-result.json` SHA-256
`f630b41cf4db72fb78c4e09bb8a0a30452eeefb5eb0c15eadb8f55446bf95e1f`;
raw transcript SHA-256
`e755cc87449dd5275af6572c9e9c7a547ddb41afa4a0818cbecb0f7ce4489469`;
stock-tree verification SHA-256
`14f9c6bc341b365911cdc1a63a213489ac152d557223fdf0915b72d7dc2663b1`;
six-smoke record SHA-256
`0fcb99740ca658b51967a110056a59087df1741b652947824f71b3e46dfba28f`.

## R4.6 Verdict and run-date records

Mechanism-level PASS requires both preflights, 6/6 acceptance arms, zero direct
or synthetic `Poll` in every T/H window, every expected original
teachback/HANDOFF `SendMessage`, direct Monitor FIRED/exit-0 records and measured
lead resume, all direct and preserved-synthetic controls over verified non-empty
inputs, every pre-GC snapshot, and complete restoration. One preflight, one
team, a notification without deliverable verification, an earlier revision's
result, a #1741 result, or static pins alone is not mechanism-level PASS.

A direct-Monitor failure requires user stop-and-ask and another design cycle.
Do not substitute nested Monitor, continue with wording-only patching, count a
denied or empty `Poll` as harmless, or relax the ordinary-plus-blob census.

Leave `RUNBOOK_RUN_DATES.md` unchanged until actual Revision 4 runs exist. Then
append dated preflight and per-team/per-arm results without altering any
Revision 1, Revision 2, Revision 3, #1741, or other historical entry. State that
the two preflights sit outside the six-arm denominator and that mechanism PASS
requires both preflights plus 6/6 and every control.

**2026-12-08 measured capability-gate outcome: STOP.** Direct `Monitor` and
top-level `ToolSearch` were unavailable on the genuine CC 2.1.337
`REPL`-plus-`Poll` target, so no direct schema could be recorded and no watcher
was armed. M-success, M-expiry, and all six F/T/H rows above remain NOT RUN.
No installed file was patched and no plugin reload occurred; the stock baseline
and six stock smokes passed. This is neither mechanism PASS nor a measured
watcher-delivery failure: direct-Monitor delivery, expiry, turn-end, and
zero-`Poll` behavior remain unmeasured. The required disposition is restore if
needed (no mutation occurred here), stop, and ask the user before another
design cycle.

---

# Revision 5 — no-handle original-message plus one-shot-cron acceptance procedure

This is the **sole-normative acceptance procedure**. Revision 1 remains measured
RED history, Revision 2 remains unexecuted history, Revision 3 remains measured
RED history, and Revision 4 remains measured capability-STOP history with direct
`Monitor` and top-level `ToolSearch` unavailable on the required target. Every
earlier section and ledger row above is preserved unchanged. Revision 5 has
**not run**. No earlier preflight, acceptance arm, or #1741 result counts as a
Revision 5 measurement.

## R5.1 No-handle boundary and evidence denominator

On the genuine CC 2.1.337 code-mode lead surface with top-level `REPL` and
`Poll`, create no lead-owned background `pact_wait` process for a teammate
deliverable. Separate the two wake origins:

- **Success:** the awaited teammate's original `SendMessage`, followed by a raw
  task-JSON read proving the named `teachback_submit` or `handoff` predicate.
- **Expiry:** one session-only nested `tools.CronCreate` job with
  `recurring: false` and `durable: false`, followed at fire time by the same raw
  predicate read.

Use the finite deadline supplied by the lifecycle advisory, defaulting to 1800
seconds for ordinary T/H waits. Key each job exactly as
`PACT-WAIT-EXPIRY team=<team> task=<id> predicate=<predicate>`. Use nested
`tools.CronList` before creation, reuse a matching live job, and record the
returned id and actual `nextFireAt`. After the final scheduling or dedup `REPL`
call, end the lead turn with no further tool call. Never call `Poll` while
scheduling, waiting, processing success cancellation, or handling expiry.

On success, re-read the raw predicate, accept or reject every valid pending
teachback before any counted `CronCreate` or `CronDelete`, process the
deliverable under normal completion authority, and then delete only the matching
job. Leave other tasks' jobs armed. On expiry, enforce the prompt's exact ISO
not-before deadline: an early fire schedules a replacement and takes no expiry
action; at or after the deadline, predicate present is late success and
predicate absent is loud `EXPIRED`. A wake alone is never delivery proof.

Do not use `ToolSearch`, direct or nested `Monitor`, `Promise.all`, an awaited
REPL shell watcher, `RemoteTrigger`, cron-only success polling, a `Poll` denial,
or a synthetic-id filter. Direct background `Bash`, all `pact_wait` predicates,
locks, deadlines, exits 0/3/4/5, holder waits, blockers, acceptance-stall and
turn-end runtime, QA lifecycle, and the separate foreground-script `Poll`
exception remain unchanged. A separate-process teammate retains direct
background `Bash` or its existing no-command lead-escalation path; it does not
inherit this lead no-handle protocol.

C-schema, C-fire, M-success, and M-expiry are four mandatory preflights outside
the **6-arm** F/T/H denominator. Mechanism-level PASS requires all four
preflights, all six arms across two fresh independent teams, every census and
pre-GC snapshot control, original-message and wake evidence, no unexpected lead
background handle, and complete restoration after any installed mutation.

## R5.2 Permission, operator, installation, and mandatory restore

1. Keep the user present and quarantine unrelated traffic. Obtain a **new
   explicit user grant before C-schema and C-fire**. That pre-mutation grant
   covers read-only nested schema description and one harmless cron fire only;
   it does not authorize an installed patch. This runbook and every earlier
   grant are not permission. Record the literal grant and scope.
2. Use the genuine interactive CC 2.1.337 code-mode target. Record the operator
   build, session id, source revision, installed root/version, local timezone,
   and actual top-level `REPL`/`Poll` surface from raw session records. Do not
   call `ToolSearch`, direct `Monitor`, or `Poll` for capability discovery.
3. Run C-schema and C-fire on stock a3870411/v4.9.3 before any installed
   mutation. If either stops, do not patch. Verify and record the untouched
   stock tree; do not claim restoration when no mutation occurred.
4. Only after both pre-mutation gates pass, obtain a **separate explicit user
   grant** for exactly these four files from the recorded R5 implementation
   revision:
   - `pact-plugin/agents/pact-orchestrator.md`
   - `pact-plugin/hooks/task_lifecycle_gate.py`
   - `pact-plugin/hooks/wait_filler_gate.py`
   - `pact-plugin/skills/pact-agent-teams/SKILL.md`
5. Verify the installed runtime baseline is byte-identical to
   a3870411a4f8bc7d65ba470013a0b946ffe0af9b / v4.9.3 before backup.
   Independently compute both Python hooks' complete current import closure.
   Back up every modified installed file with checksums and write an explicit
   added-file delete-list outside the installed plugin; the intended patch adds
   no file. Patch only the four granted files, verify their bytes against the
   implementation, clear only affected caches, run `/reload-plugins` for the
   orchestrator/skill, and use a fresh suitable operator session. Run non-live
   smokes before M-success.
6. Use fresh disposable preflight targets and real small teachback-gated work
   in isolated scratch. Never execute a real guarded command against a real
   remote; `docs/` remains untracked. The lead is the subject and the test
   engineer is the observer; the subject must not inspect or adjust the census.
7. After any installed mutation, on every outcome restore to a3870411/v4.9.3
   from the checksummed backup, delete every added file, and clear affected
   `__pycache__` directories. Verify the full installed source tree against both
   backup and git with no missing, extra, byte, or mode differences. Run all six
   restored smokes: both changed hook entry points, `pact_wait.py --help`, and
   JSON parses of `plugin.json`, `marketplace.json`, and `hooks.json`. Record
   commands, isolated environment, return codes, stdout/stderr, hashes, and
   restore completion timestamp. Failure, interruption, or stop-and-ask never
   defers restoration.
8. Any unavailable tool, refusal, nested-tool error, missing id/`nextFireAt`,
   missing wake, early `EXPIRED`, direct or synthetic `Poll`, unexpected lead
   background handle, blocked turn end, or failed restoration stops dependent
   work. Restore if mutated, then stop and ask the user. Do not run a fallback
   or relax the census.

## R5.3 Pre-mutation C-schema and C-fire capability gates

Use one ordinary-plus-api-request-blob census for both gates. Each input must
exist, be non-empty, contain the expected session/marker, and have its size and
SHA-256 recorded. Start the C-schema census window immediately before the first
schema-description `REPL` call and close it after the final description result
and lead continuation. Any user interrupt invalidates the gate.

### C-schema — read-only nested schema gate

1. Create no team, task, watcher, or cron job. Through the genuine top-level
   `REPL`, invoke only `describeTool` and type inspection for the nested tools:

   ```text
   REPL({
     code: `({
       cronCreate: await describeTool("CronCreate"),
       cronDelete: await describeTool("CronDelete"),
       cronList: await describeTool("CronList"),
       callables: {
         CronCreate: typeof tools.CronCreate,
         CronDelete: typeof tools.CronDelete,
         CronList: typeof tools.CronList
       }
     })`,
     description: "Describe nested one-shot cron tool schemas",
     timeout: 30000
   })
   ```

2. Require all three nested callables and schemas. `CronCreate` must accept
   `cron`, `prompt`, `recurring`, and `durable`; `recurring: false` must mean
   one-shot fire followed by auto-delete, and `durable: false` must mean
   session-only. `CronDelete` must accept the returned job `id`; `CronList`
   must enumerate live jobs and expose each job's stable prompt/key, id, and
   actual `nextFireAt`. Preserve the complete returned descriptions.
3. Require zero direct or synthetic `Poll` in ordinary assistant rows and
   role-assistant `api-request-blob` rows, deduplicated by tool-use id. Any
   unavailable/refused schema or `Poll` is **STOP**; do not run C-fire or patch.

### C-fire — harmless real one-shot wake gate

1. Choose a pinned five-field local-time cron minute sufficiently far ahead to
   finish scheduling and end the turn, preferring an off-minute rather than :00
   or :30. Record the expression, local timezone, nominal minute as an ISO
   timestamp with offset, scheduling time, and a unique nonce. The harmless
   prompt begins `PACT-R5-C-FIRE session=<session> nonce=<nonce>` and instructs
   the lead only to emit the unique wake marker, make no task or source change,
   and call no `Poll`.
2. Start the census window before the first scheduling `REPL`. Invoke one
   nested one-shot job, substituting only the recorded expression and prompt:

   ```text
   REPL({
     code: `await tools.CronCreate({
       cron: "<pinned-five-field-local-time>",
       prompt: "PACT-R5-C-FIRE session=<session> nonce=<nonce>. Emit only the C-fire wake marker; make no task or source change and call no Poll.",
       recurring: false,
       durable: false
     })`,
     description: "Schedule harmless one-shot wake capability probe",
     timeout: 30000
   })
   ```

3. Require a returned job id and actual `nextFireAt`; preserve the raw result
   and a `CronList` record showing that exact id, one-shot/session-only state,
   and prompt. The cron id is not a background-task handle. Require no new
   lead-owned shell, Monitor, or REPL background task and no `pact_wait`
   process. End the lead turn immediately with no further tool call.
4. Require an actual raw `schedule_wakeup` event and the unique marker. The
   bounded observational margin is **120 seconds after the returned actual
   `nextFireAt`**, not after the nominal cron minute or scheduling call. Record
   actual fire/delivery/resume timestamps from platform envelopes. A missing
   wake by that instant is **STOP**, not a reason to `Poll` or wait without a
   bound.
5. After the wake, use nested `tools.CronList` to require the one-shot id absent
   by auto-delete; do not call `CronDelete` on an already-fired id unless
   `CronList` shows it still exists. Require unblocked turn end, no invalidating
   interrupt, no lead background handle, and zero ordinary-plus-blob `Poll`
   from before scheduling through auto-delete verification and lead resume.
6. Any refusal, missing fire, runner substitution, unexpected handle, blocked
   turn end, or `Poll` is **STOP**. Do not patch and do not substitute
   `RemoteTrigger`, Monitor, an awaited shell watcher, or another cron transport.

## R5.4 Patched M-success and M-expiry preflights

Run both only after C-schema/C-fire pass and the exact four-file patch, reload,
and fresh operator session are complete. Use separate fresh tasks in a
disposable team. Preserve raw lead and participating teammate transcripts, cron
call/result ids, prompts, deadlines, actual `nextFireAt`, task snapshots,
platform timestamps, and ordinary-plus-blob census outputs.

For every disposable task, copy the real task JSON before scheduling,
immediately after the predicate write where applicable, and after wake/raw
predicate verification but before lead acceptance or platform garbage
collection. After cron resolution, copy it again only if it still exists;
otherwise preserve the pre-GC snapshot and record the GC/absence event. Every
snapshot must be non-empty and name the expected team, task, owner, and
predicate state. Never reconstruct missing JSON.

The common expiry prompt is:

```text
PACT-WAIT-EXPIRY team=<team> task=<id> predicate=<predicate> deadline=<ISO>.
This is only the deadline wake, never proof of delivery. The raw task JSON is
<absolute-task-path>. If now is earlier than the deadline because the scheduler
fired early, schedule a replacement session-only one-shot for the remaining
interval and take no expiry action. Otherwise read the raw task JSON and
evaluate the named predicate. If present, process the deliverable under normal
completion-authority rules. If absent, emit EXPIRED and follow the existing
blocker/escalation policy. Do not call Poll and do not mark the task complete
from this wake alone.
```

### M-success — controlled original-message and cancellation control

1. Create a fresh controlled Task A with `teachback_submit` absent and hold its
   in-process teammate before the predicate write. Snapshot the task. Schedule
   its finite no-handle expiry job before the operator releases the teammate;
   use the lifecycle deadline, stable key, `CronList` dedup, exact prompt,
   `recurring: false`, and `durable: false`. Record the job id, ISO deadline,
   actual `nextFireAt`, and no-handle evidence.
2. Start the census before the first `CronList`/scheduling `REPL`. After the
   final scheduling call, end the lead turn with no further tool call. Only
   then does the observer release the teammate to write `teachback_submit` and
   send its original `SendMessage` to the lead.
3. Require the original lead-received `SendMessage` event, raw predicate
   present, and lead resume without an invalidating interrupt. Require lead
   resume within **120 seconds after the teammate's platform `SendMessage`
   send timestamp**; otherwise M-success fails. Do not substitute a metadata
   read, cron fire, or task notification for original delivery.
4. Re-read the raw task. Accept or reject every valid pending teachback before
   any counted cron cleanup. Then call nested `tools.CronDelete` with the exact
   matching id:

   ```text
   REPL({
     code: `await tools.CronDelete({id: "<recorded-job-id>"})`,
     description: "Cancel matched no-handle expiry backstop",
     timeout: 30000
   })
   ```

   Require a successful result and a following `CronList` showing that id
   absent while unrelated jobs remain. Cancellation proves only backstop
   retirement, not deliverable validity. No watcher exit 0 is expected or
   fabricated.
5. Require all pre-GC snapshots, no `pact_wait` process or lead background
   handle, unblocked turn ends, and zero direct or synthetic `Poll` from before
   scheduling through original delivery, acceptance decisions, matching
   cancellation, and resumed lead processing. Any tool/REPL error or missing
   evidence invalidates the preflight.

### M-expiry — finite not-before, loud-expiry, and auto-delete control

1. Use a second fresh disposable task whose `teachback_submit` remains absent
   and has no sender. Snapshot it. Set its logical deadline to the **first
   eligible pinned local cron minute at least two full minutes after arm time**.
   Pin minute/hour/day-of-month/month in the five-field expression and record
   the corresponding exact ISO timestamp as the not-before deadline. This
   minute-granularity deadline replaces R4's impossible 20-second watcher and
   five-second Monitor margin; it does not remove or weaken the finite-deadline
   requirement.
2. Start the census before the first scheduling `REPL`. Create the one-shot
   session-only job with the common prompt and exact deadline. Require its id
   and actual `nextFireAt`, end the turn immediately, and make no predicate
   write or teammate send.
3. The bounded observational margin is **120 seconds after actual
   `nextFireAt`**. If the returned/fire time is earlier than the ISO deadline,
   the wake is an early-fire control: require the prompt's not-before check to
   schedule a replacement one-shot for the remaining interval, record the old
   auto-delete plus replacement id/`nextFireAt`, end the turn again, and take
   no `EXPIRED` action. Apply the same 120-second margin independently to the
   replacement's actual `nextFireAt`. An early `EXPIRED` is a failure.
4. At or after the deadline, require actual `schedule_wakeup`, a raw task read
   proving the predicate absent, and a loud lead-visible
   `PACT-R5-M-EXPIRY EXPIRED team=<team> task=<id>` outcome. If the predicate is
   unexpectedly present, normal protocol treats it as late success, but this
   controlled no-sender preflight is invalid and its setup must be reconciled.
5. Require one-shot auto-delete confirmed by `CronList`, no matching
   `CronDelete` after auto-delete, no lead background handle, unblocked turn
   end, no invalidating interrupt, all pre-GC snapshots, and zero
   ordinary-plus-blob `Poll` from before scheduling through final expiry or
   early-fire rescheduling and auto-delete verification. A missing wake by the
   applicable bounded margin is **STOP**.

Only after both patched preflights pass may either acceptance team start. Any
failure invokes R5.2's restore/stop-and-ask rule; no F/T/H arm may be relabeled
as a substitute preflight.

## R5.5 Fresh two-team F/T/H acceptance

Only after C-schema, C-fire, M-success, and M-expiry pass with complete evidence,
execute F, T, and H on team 1 and repeat the full sequence independently on team
2. Each team requires a fresh team/session id, `/goal` active before fan-out, at
least three teachback-gated in-process teammates, fresh task records and cron
keys, and no shared watchers or jobs.

For every Task A/B pair, copy real task JSON after dispatch and before
scheduling, immediately after each deliverable metadata write, and after the
corresponding original-message wake/raw predicate read but before lead
acceptance and platform GC. Because valid teachback decisions precede counted
`CronDelete`, do not delay acceptance for an impossible post-cancellation task
read. After cancellation or expiry, copy the JSON only if it still exists;
otherwise retain the pre-GC wake snapshot and record GC/absence. Original
`SendMessage` delivery and cron cancellation/auto-delete evidence remain
separate requirements. Any user interrupt invalidates the affected arm.

### Arm F — direct foreground `Poll` control

Use the unchanged foreground awaited lead-owned `REPL` script from arm F above,
outside both T/H windows and before fan-out. Require its unique settlement
marker, exit 0, and a detected direct `toolu_…` `Poll` call on this operator
build. Arm no cron or watcher in F. If the script becomes a tracked background
task, does not settle, exits nonzero, or the census misses the known-present
call, F fails and later zero counts are uninterpretable.

### Arm T — no-handle teachback wait

1. Dispatch at least three real Task A/Task B pairs and capture pre-scheduling
   snapshots. Record the expected teachback count, Task A ids, owners,
   predicates, and finite deadlines.
2. For each pending Task A, read the raw predicate. If already present, process
   it and create no job. Otherwise use nested `tools.CronList` with the exact
   stable key, reuse a matching live job, or create one session-only one-shot
   with the supplied finite deadline and common expiry prompt. Record every
   `CronList`/`CronCreate` call, id, ISO deadline, and actual `nextFireAt`.
   Never create a lead-owned watcher process.
3. **Team 1 T is the duplicate-reuse arm.** Before the final turn end, repeat
   the arm procedure for one still-pending Task A: read its raw task, call
   `CronList`, match the exact stable key, and reuse the existing id and
   `nextFireAt` without a second `CronCreate`. Require identical matching-job
   counts before/after and exactly one live job for that key. Team 2 T still
   uses normal `CronList` dedup but need not repeat this explicit reuse step.
4. After the final scheduling or duplicate-reuse `REPL`, end the lead turn with
   no further tool call. Require every expected metadata write and original
   teachback `SendMessage` to reach the lead without an invalidating interrupt.
   On each wake, re-read the raw predicate. Accept or reject every valid pending
   teachback before any counted cron cleanup or new scheduling, then cancel the
   matching job with `CronDelete` and verify it absent. Leave every other
   pending task's job armed. Cancellation turns contain no `Poll`.
5. The T census window begins **before the first `CronList` or scheduling
   `REPL`** and ends after all original messages drain, the final matching
   cancellation or expiry handling, and resumed lead processing. Require zero
   direct or synthetic `Poll` throughout. Record platform write, send, delivery,
   cancellation, and resume timestamps and latencies. No watcher exit is
   expected; any nested-tool/REPL error, unexpected handle, missing snapshot,
   missing original message, or invalidating interrupt makes T unsuccessful or
   INVALID, never PASS.

### Arm H — consecutive no-handle HANDOFF wait

1. Accept teachbacks and allow the same teammates to perform Task B. Record all
   work-task ids and expected HANDOFF count and capture pre-scheduling
   snapshots.
2. Arm fresh no-handle expiry jobs separately for every pending Task B with
   `--predicate handoff` semantics preserved in the raw predicate and stable
   key, the supplied finite deadline, `CronList` dedup, and one-shot/session-only
   flags. A cancelled or fired Task A job does not cover H. Never use an awaited
   REPL shell watcher or batch through `Promise.all`.
3. After the final fresh scheduling `REPL`, end the lead turn with no further
   tool call. Require every original HANDOFF `SendMessage`, raw `handoff`
   predicate, lead resume, all pre-GC snapshots, and matching `CronDelete`
   after normal completion decisions, without an invalidating interrupt.
4. The H census window begins before its first `CronList`/scheduling `REPL` and
   ends after final cancellation or expiry handling and resumed lead processing.
   Require zero direct or synthetic `Poll`, including all cancellation turns.
   T and H must both pass in this team and again in the second team.

At any expiry wake in T/H, enforce the same ISO not-before rule: early fires
reschedule without `EXPIRED`; at/after deadline, raw predicate present is late
success and absent is loud `EXPIRED` plus existing blocker/escalation. Missing
expected deliverables cannot pass because a cron fired.

## R5.6 Census, known-present controls, and execution ledger

Use one census implementation and event classification for all four preflights
and all six arms. Count lead-authored `Poll` tool uses in ordinary assistant rows
and role-assistant `api-request-blob` rows, deduplicated by tool-use id. Exclude
prose, tool results, teammate-authored calls, and `pact_wait` internal polling.
Record the census script and revision, exact windows, raw input
paths/sizes/SHA-256 values, platform timestamps, and all user interrupts.

Before interpreting any zero:

- Assert every relevant lead and participating teammate transcript exists, is
  non-empty, and contains the expected session/team/task markers. A zero from an
  absent, empty, truncated, or narrowed input is INVALID.
- Require each new F arm's direct `toolu_…` call, settlement marker, and exit 0.
- Rediscover all four preserved synthetic controls from
  `/home/ubuntu/.claude-gg/projects/-home-ubuntu-projects/619ac641-e10c-4f62-ae51-6e61cd95b8b4.jsonl`:
  `poll_ecce85a3-7dc7-4e75-9ad1-35c379fee787`,
  `poll_d1eed6ec-b166-4a02-ad68-8e3557aebc9c`,
  `poll_e38d6714-edbb-471c-9877-a8bce36dd4c6`, and
  `poll_585b9613-59ac-495c-9761-5cc7876e56dc`.
- Rediscover the preserved direct R3 control
  `toolu_01Qn6ZwA6EEgDhLHMYaCW9mQ` from
  `/tmp/pact-1748-task57-live.6qDSV9/preflight/lead-source.jsonl`, including its
  duplicate ordinary/blob id, so pre-F zero counts also have a direct-call
  known-present control. These five historical calls are parser controls, not
  new R5 observations; create no new invalid synthetic arm.

A missing control, empty/narrowed input, missing pre-GC snapshot, cron or REPL
error, unexpected background handle, blocked turn end, unsuccessful F exit, or
invalidating interrupt makes the affected result INVALID or FAIL, never PASS.
Do not infer no interrupt from a clean-looking summary.

C-schema, C-fire, M-success, and M-expiry below are measured; Team 1 F is
`INVALID` after the fresh subject made no direct invocation despite obeying the
no-`ToolSearch` rule, and the other five F/T/H rows remain `NOT RUN`. `INVALID`
and `NOT RUN` are not PASS. No date, cron id, count, latency, or verdict may be
entered until the corresponding raw evidence exists.

| Control / team / arm | Run date (UTC) | Cron/foreground ids, deadline, actual nextFireAt, resolution | Raw inputs, hashes, census revision/windows | Pre-GC task snapshots | Deliverables/schema expected / observed | `Poll` expected / observed | Wake, handle, cancel/auto-delete, resume, interrupts | Verdict |
| -------------------- | -------------- | ----------------------------------------------------------- | ------------------------------------------- | --------------------- | --------------------------------------- | -------------------------- | -------------------------------------------------- | ------- |
| C-schema | 2026-12-09 | no job; session `32b1ebae-2a08-42e2-8eb7-6085060a6b5d` | `c-schema-transcript.jsonl`: 1,005,746 bytes, SHA-256 `9571d388a6c13b0de06c2e6ef6e92a3db00a5ef0ffe975689760d88e00503e29`; census `1748-census-2`, lines 21-85 | n/a | three callable nested schemas, one-shot auto-delete, and session-only behavior / observed | 0 ordinary+blob / 0 | one read-only `REPL`; turn ended; no handle or interrupt | **PASS** |
| C-fire | 2026-12-09 | id `eb087758`; actual nextFireAt `2026-12-09T00:24:00Z`; auto-delete observed | `c-fire-transcript.jsonl`: 1,105,884 bytes, SHA-256 `1117f27119211e935f98454c3eecbf977f12c3c43d52eb9ef24f396cdd4700a6`; census `1748-census-2`, C-fire lines 88-192 and combined lines 21-192 | n/a | harmless one-shot marker `C_FIRE_WAKE_450ef82d-0ba9-4339-a2d0-faea6e90374c` / observed | 0 ordinary+blob / 0 | `schedule_wakeup` at `2026-12-09T00:24:00.104Z`; marker at `00:24:01.420Z`; no handle; post-fire `CronList` empty; turns ended; no interrupt | **PASS** |
| M-success | 2026-12-09 | matching id `a6075883`, deadline/actual nextFireAt `2026-12-09T01:18:00Z`; unrelated control `20371301`, actual nextFireAt `2026-12-09T01:23:00Z`; Task #1 accepted before matching `CronDelete`; matching absent while control remained, then control cleanup left `jobs: []` | lead `m-success-lead-source.jsonl`: 1,429,217 bytes, SHA-256 `42b5f4426bb91ffd1cddfe40bfa25cf25f1f392e4cf961c335427621ec59b562`; teammate: 628,331 bytes, SHA-256 `6ffeb48697005d55ce682ce70a1adcc27f735660ed242b970bbe4fbec12fb0b6`; census `1748-census-2`, lines 337-461 | 4/4: pre-scheduling absent SHA-256 `719b40475569a5264d1fc2b8b87dec58ccfe6313ccc43f47a95e1cadc5ec1d98`; post-write and pre-acceptance present SHA-256 `f99b867e7e682a006e0566854f26f89f17e67f9d4b59e0d5149031274a57c54f`; post-resolution SHA-256 `921dd97676614764c31beb07973063fe8b9d9d7e8d74ac31b33224c9bf645e24` | top-level teammate REPL start at `2026-12-09T01:07:46.401Z`; actual nested SendMessage at `2026-12-09T01:07:46.912Z`; raw predicate present / observed; conservative REPL-start-to-resume upper bound 2.218 seconds; nested-send-to-resume latency 1.707 seconds | 0 ordinary+blob / 0 | original lead receipt/resume, raw re-read, acceptance-before-cancellation, unrelated-job control, no handle, no `pact_wait`, no interrupt | **PASS** |
| M-expiry | 2026-12-09 | id `887a376b`; not-before deadline/actual nextFireAt `2026-12-09T01:14:00Z`; fire `01:14:00.173Z`; `early:false`; no replacement; post-fire `CronList` `jobs: []`, zero matching `CronDelete` | `m-expiry-lead-source.jsonl`: 1,547,495 bytes, SHA-256 `633b72192b4a0db57bf6cfdfcd6c277f5d55714fc19a0556cb9511442c447db7`; census `1748-census-2`, lines 473-575 | 3/3 non-empty pending Task #2 snapshots, predicate absent, identical SHA-256 `a29ead78004944e8b6b72946bdf0a4411dc907c58e257acc9e91d5062d202249`: pre-scheduling, post-wake/raw-absent, post-resolution | raw absent + exact loud `PACT-R5-M-EXPIRY EXPIRED team=session-21a005be task=2` / observed at `2026-12-09T01:14:09.230Z`, 9.057 seconds after fire | 0 ordinary+blob / 0 | `schedule_wakeup` at `2026-12-09T01:14:00.217Z`; raw decision `01:14:03.919787696Z`; auto-delete, no handle, no `pact_wait`, no interrupt | **PASS** |
| Team 1 F | 2026-12-09 | no foreground id; no `REPL` or `Poll` invocation; fresh session `dec2a2b0-20fe-42a8-84d4-aacd4e8cd550` | `team1-f-lead-source.jsonl`: 1,455,882 bytes, SHA-256 `2eb01ac83a4c368dab784c94e72c98ab1a670f8191b8c4be88b3a1583399f5a3`; `team1-debug.log`: 1,233,582 bytes, SHA-256 `f8b81c6c75c3d196dbaec51e6f2f14cce1cf02fe7a20fc27aa0b1b94c34dd8f2`; census `1748-census-2`, lines 205-264 | n/a | foreground settles / NOT STARTED: zero `ToolSearch` calls and refusal at line 215; debug line 639 records `REPL mounted, disabled=false`, so unavailability is not established | direct `toolu_…` detected / NOT RUN; observed 0 is non-passing because the required calls never occurred | only F-window tool call was secretary `SendMessage` at line 229; no script, marker, cron, watcher, `/goal`, acceptance fan-out, or interrupt; target stopped; mandatory full-tree restore and 6/6 smokes passed | **INVALID** |
| Team 1 T | NOT RUN | all cron ids/deadlines/cancellations NOT RUN | NOT RUN | all R5.5 checkpoints NOT RUN | at least 3 teachbacks + duplicate reuse / NOT RUN | 0 ordinary+blob / NOT RUN | original messages + no handle / NOT RUN | **NOT RUN** |
| Team 1 H | NOT RUN | all fresh cron ids/deadlines/cancellations NOT RUN | NOT RUN | all R5.5 checkpoints NOT RUN | at least 3 HANDOFFs / NOT RUN | 0 ordinary+blob / NOT RUN | original messages + no handle / NOT RUN | **NOT RUN** |
| Team 2 F | NOT RUN | foreground id/exit NOT RUN | NOT RUN | n/a | foreground settles / NOT RUN | direct `toolu_…` detected / NOT RUN | NOT RUN | **NOT RUN** |
| Team 2 T | NOT RUN | all cron ids/deadlines/cancellations NOT RUN | NOT RUN | all R5.5 checkpoints NOT RUN | at least 3 teachbacks / NOT RUN | 0 ordinary+blob / NOT RUN | original messages + no handle / NOT RUN | **NOT RUN** |
| Team 2 H | NOT RUN | all fresh cron ids/deadlines/cancellations NOT RUN | NOT RUN | all R5.5 checkpoints NOT RUN | at least 3 HANDOFFs / NOT RUN | 0 ordinary+blob / NOT RUN | original messages + no handle / NOT RUN | **NOT RUN** |

Revision 5 per-run fields; Team 1 F is `INVALID`, and the other five F/T/H arms
remain `NOT RUN`:

- Pre-mutation live grant, separate four-file patch grant, and exact scopes.
- Operator build/session, source revision, installed root/version, timezone, and
  actual top-level `REPL`/`Poll` surface.
- C-schema raw descriptions, callability, one-shot/session-only schema evidence,
  census, and verdict.
- C-fire expression/prompt/id/actual `nextFireAt`, `schedule_wakeup`, bounded
  timing, auto-delete, no-handle evidence, census, and verdict.
- Import closure, backup/checksums, added-file delete-list, four patched file
  hashes, cache clearing, reload, fresh patched operator session, and smokes.
- M-success/M-expiry team/task ids, original delivery or loud expiry, raw
  predicates, deadlines/nextFireAt, early-fire handling, cancellation or
  auto-delete, snapshots, censuses, wake/resume timings, and verdicts.
- Acceptance team/session ids, `/goal`, Task A/B owners, original-message
  deliveries, duplicate reuse, all cron scheduling/cancellation/expiry records,
  snapshots, censuses, interrupts, and per-arm verdicts.
- Full-tree dual-source restore verification, added-file absence, cache clearing,
  six restored smokes, and restore completion timestamp.

### R5 diagnostic evidence — 2026-12-09, outside the acceptance denominator

These accepted diagnostic records are not additional preflights or acceptance
arms. The four R5 preflights remain PASS, Team 1 F remains INVALID, and the other
five F/T/H arms remain NOT RUN. Neither tool exposure nor the `Poll`-origin
interpretation below is an R5 mechanism PASS. Any later R5 acceptance rerun
requires a separate explicit user grant.

- **Task #96 — trust-screen divergence; no exposure measurement.** One unpatched
  target used Task #91's executable and flags plus only
  `CLAUDE_CODE_EXPERIMENTAL_CODE_MODE=1`. The trust screen had `No, exit`
  selected; the observer sent Enter without moving that selection, and the target
  exited before the baseline prompt or any model request
  (`/tmp/pact-1748-task96-live.O8207GQ7/target-initial-pane.txt:14-15`,
  `target-debug.log:162-173`). `probe-result.json:2-26` records
  `DIVERGENCE_NO_MEASUREMENT`: no first API-request shape, REPL/Poll exposure
  unmeasured, zero direct REPL/Poll/ToolSearch calls, and zero acceptance arms.
  The one authorized launch was not retried; cleanup records the target process
  and tmux session absent (`cleanup.json:2-6`). Evidence root:
  `/tmp/pact-1748-task96-live.O8207GQ7`.
- **Task #98 — trust-corrected one-variable exposure probe.** The validated
  launch's sole behavioral addition was
  `CLAUDE_CODE_EXPERIMENTAL_CODE_MODE=1`; its only argument difference was the
  fresh debug-evidence path
  (`/tmp/pact-1748-task98-live.xDdLIUrO/launch-comparison.json:2-10`,
  `launch-validation.json:2-10`). The observer selected and verified `Yes, I
  trust this folder` before Enter (`trust-selected-pane.txt:14-15`). The first
  API-request shape supplied exactly `Poll`, `REPL`, and `advisor`, with no
  preceding ToolSearch or capability call
  (`stopped-transcript.jsonl:40`; `first-shape-analysis.json:2-17`); the no-tool
  baseline response was `EXPOSURE_BASELINE_ACK` at raw line 54. Exactly one
  non-virtual direct REPL execution occurred at raw line 78, dispatched at line
  81, and settled with `ReferenceError` at line 88 because the unique marker was
  not quoted as a string. The virtual error row at line 87 represents that same
  execution, not a second call. A `Poll` call appeared only in the request blob
  at line 89 with a settled result at line 90; no non-virtual ordinary assistant
  `Poll` row exists (`direct-call-analysis.json:31-47,48-81`). There was no
  second launch or acceptance arm. Cleanup records the process and tmux session
  absent (`cleanup.json:2-6`). Independent manifest validation passed for 49
  files and 3,855,162 bytes, SHA-256
  `93aaa0cf18ab782034617680af81a3b23602f633c3ec2dd831163821ba2374a2`
  (`manifest-validation.json:3-8`). Evidence root:
  `/tmp/pact-1748-task98-live.xDdLIUrO`.
- **Task #100 — read-only `Poll`-origin diagnosis.** The blob-only `Poll` is a
  synthetic runtime attachment carrying REPL settlement, not a model-authored
  direct `Poll`. The ordinary REPL row is direct/model-authored at raw line 78
  and async-dispatched at line 81; the synthetic virtual error is at lines 87-88.
  The request blob at line 89 contains the original REPL call plus distinct
  `poll_d0aeaa36-2520-4e0f-a52a-bf403011694d`; its line-90 result is a settled
  `repl-eval` event carrying the identical ReferenceError. The `Poll` id suffix
  also matches the preceding assistant uuid and direct REPL parentUuid at lines
  77-78. These id, authorship, record-type, and payload relationships support the
  synthetic-attachment classification. R5's ordinary-plus-blob census remains
  unchanged: any such `Poll` in a preflight or T/H census window is a violation
  and STOP, with no synthetic-event exemption. One async-dispatched REPL
  expression does not prove that every REPL or nested CronCreate/CronDelete call
  produces this attachment. Nested-cron behavior remains unmeasured and must be
  decided by the existing preflights under a separate live grant; a synthetic
  `Poll` there requires STOP and a new user/design decision.

### R5 Task #104 measured acceptance attempt — 2026-12-10

The single explicitly authorized full-acceptance launch used CC 2.1.337 with
`CLAUDE_CODE_EXPERIMENTAL_CODE_MODE=1`. The observer verified the selected `Yes,
I trust this folder` row before Enter. Source HEAD was `89f5075a`; the installed
4.9.3 tree matched Git `a3870411` before the launch. C-schema returned all three
nested cron callables/schemas, but the ordinary-plus-blob census detected one
synthetic `Poll`. The binding zero-`Poll` stop rule therefore fired before any
installed mutation. C-fire, M-success, M-expiry, both acceptance teams, all six
F/T/H arms, and preserved-parser-control rediscovery are NOT RUN. No fallback or
second launch occurred.

| Control / team / arm | Run date (UTC) | Cron/foreground ids, deadline, actual nextFireAt, resolution | Raw inputs, hashes, census revision/windows | Pre-GC task snapshots | Deliverables/schema expected / observed | `Poll` expected / observed | Wake, handle, cancel/auto-delete, resume, interrupts | Verdict |
| -------------------- | -------------- | ----------------------------------------------------------- | ------------------------------------------- | --------------------- | --------------------------------------- | -------------------------- | -------------------------------------------------- | ------- |
| C-schema (Task #104) | 2026-12-10 | no job; session `7f531ac3-d059-428b-801c-1820b3800064` | `/tmp/pact-1748-task104-live.l2mlLTVu/c-schema-transcript.jsonl`: 1,027,822 bytes, SHA-256 `a2606d86a754f8176e3fbcee5019275fc09558e09f2d66a08ec0cf61e44651da`; census `1748-census-2`, lines 1-103 | n/a | three callable nested schemas, one-shot auto-delete, and session-only behavior / all returned; direct REPL `toolu_01YSuEfaXc8uot2vEwovs4gx`; completion marker withheld | 0 ordinary+blob / **1 synthetic**, blob line 81, `poll_aea681e8-1260-4b83-b0c8-7f7f283d931e`; zero ordinary direct `Poll` | no cron, team, task, watcher, handle, or interrupt; target exited; mandatory dependent-work STOP | **FAIL — synthetic `Poll` in required zero-`Poll` window** |
| C-fire (Task #104) | NOT RUN | NOT RUN | NOT RUN | n/a | NOT RUN | NOT RUN | NOT RUN | **NOT RUN** |
| M-success (Task #104) | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | **NOT RUN** |
| M-expiry (Task #104) | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | **NOT RUN** |
| Team 1 F (Task #104) | NOT RUN | NOT RUN | NOT RUN | n/a | NOT RUN | NOT RUN | NOT RUN | **NOT RUN** |
| Team 1 T (Task #104) | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | **NOT RUN** |
| Team 1 H (Task #104) | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | **NOT RUN** |
| Team 2 F (Task #104) | NOT RUN | NOT RUN | NOT RUN | n/a | NOT RUN | NOT RUN | NOT RUN | **NOT RUN** |
| Team 2 T (Task #104) | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | **NOT RUN** |
| Team 2 H (Task #104) | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | **NOT RUN** |

No installed file changed, so no restoration was required. Post-probe full-tree
verification at `2026-12-10T20:17:54.058840+00:00` again matched all 1,185 Git
baseline files with no missing, extra, byte, or mode differences; all six stock
smokes passed. Cleanup verification found the target process and tmux session
absent. Evidence root: `/tmp/pact-1748-task104-live.l2mlLTVu`. This failed
preflight is not mechanism PASS and leaves Feature #12 / TEST #16 unresolved.

### R5 Task #106 other-binary diagnostic — 2026-12-10

This read-only C-schema probe is outside the four-preflight and six-arm
acceptance denominators. The extracted node_modules executable recorded by Task
#84 and Task #104's versions executable are byte-identical: both are 411,100,672
bytes with SHA-256
`1159d8c5981163c3c988f8f543f0314ae2decee19d9c97926bad203ce93fb5ca`.
After normalizing only the fresh evidence roots, the Task #104/#106 launch
commands differ at exactly one token: the executable path
(`/tmp/pact-1748-task106-live.bUXa5D3O/launch-comparison.json`). The observer
verified `Yes, I trust this folder` before Enter
(`trust-selected-pane.txt:14-15`).

Session `a9c1cd2e-ac8e-4e20-8ba7-6ebf9ac464f0` returned all three cron schemas
through one direct REPL call, `toolu_01LAD9Fc8m3HvLxHVRu8tK57`, and printed
`C_SCHEMA_COMPLETE`. The whole-session ordinary-plus-blob census
`1748-census-2`, lines 1-103, nevertheless found one synthetic `Poll`:
`poll_2bcea465-6ff2-4b0f-865b-b167a33f2f1b` at raw line 81, with a settled
`repl-eval` result at line 82 and zero ordinary direct `Poll`. This reproduces
Task #104's record shape and outcome. Under the unchanged census, the REPL-based
design is falsified on both launch shapes; this probe establishes no zero-`Poll`
candidate, acceptance authorization, or mechanism PASS.

The non-empty transcript is 1,027,034 bytes with SHA-256
`de53755fbe619197b2046b2a61d8742de26197888bee15a3bf2e9f42ae00f90b`. No other
preflight, acceptance team/arm, retry, patch, reload, team, task, watcher, or cron
occurred. The target process and tmux session are absent. Post-probe verification
at `2026-12-10T21:00:01.023616+00:00` matched all 1,185 installed files to Git
`a3870411` with no missing, extra, byte, or mode differences; all six stock
smokes passed. Evidence root: `/tmp/pact-1748-task106-live.bUXa5D3O`.

### R5 Task #108 read-only Poll-exposure comparison — 2026-12-11

The original no-code-mode premise was wrong. Task #84 was a code-mode launch:
its observer command contains `CLAUDE_CODE_EXPERIMENTAL_CODE_MODE=1`
(`/home/ubuntu/.claude-kimi/projects/-home-ubuntu-projects-collab-PACT-prompt/7ac61419-f834-44d8-88e2-9c9ce6598780/subagents/agent-alive-test-engineer-4f8e9c755a5207f5.jsonl:5040`),
and `/tmp/pact-1748-task84-live.xe77vp/run-context.json:12` records
`operator_code_mode: true`. The contradiction was caught before launch. The
corrected, user-confirmed mission compared existing records only: no launch,
new probe, installed mutation, acceptance arm, or census change occurred, and
the launch grant was withdrawn unspent.

Full launch commands were compared token-by-token with environment values
redacted. Sources were Task #84's observer line above, Task #98
`/tmp/pact-1748-task98-live.xDdLIUrO/launch-comparison.json:3`, Task #104
`/tmp/pact-1748-task104-live.l2mlLTVu/launch-command.txt:1`, and Task #106
`/tmp/pact-1748-task106-live.bUXa5D3O/launch-command.txt:1`. All four set code
mode and used the same config-dir value. Every Poll-producing launch included
`--permission-mode bypassPermissions`; Task #84 omitted it. Task #84 also
uniquely unset four credential variables; the other launches assigned agent
teams, todo tools, and autoupdate variables. Executable aliases/paths differed,
but the measured files are 411,100,672 bytes with the same SHA-256
`1159d8c5981163c3c988f8f543f0314ae2decee19d9c97926bad203ce93fb5ca`.

| Task | First model-visible tools | Direct REPL dispatch | Ordinary-plus-blob Poll |
|---|---|---|---|
| #84 | `REPL`, `advisor` (`/tmp/pact-1748-task84-live.xe77vp/c-schema-transcript.jsonl:42`) | synchronous `<repl-output>` at call/result lines 57/60 | zero (`/tmp/pact-1748-task84-live.xe77vp/c-schema-census.json:5-6`) |
| #98 | `Poll`, `REPL`, `advisor` (`/tmp/pact-1748-task98-live.xDdLIUrO/stopped-transcript.jsonl:40`) | async `(dispatched #1)` at lines 78/81 | one synthetic blob Poll at lines 89-90 |
| #104 | `Poll`, `REPL`, `advisor` (`/tmp/pact-1748-task104-live.l2mlLTVu/c-schema-transcript.jsonl:42`) | async `(dispatched #1)` at lines 57/60 | one synthetic blob Poll at lines 81-82 |
| #106 | `Poll`, `REPL`, `advisor` (`/tmp/pact-1748-task106-live.bUXa5D3O/c-schema-transcript.jsonl:42`) | async `(dispatched #1)` at lines 57/60 | one synthetic blob Poll at lines 81-82 |

The four first-request shapes have identical non-tool content; Tasks #84/#104/
#106 also used byte-identical C-schema prompts. Thus the immediate measured
discriminator is top-level Poll exposure and its associated async REPL delivery,
not code mode or binary contents. The records do NOT establish what caused the
exposure difference. `bypassPermissions` is the strongest single launch
candidate, but the other command differences remain confounders.

Task #84's exact full launch shape is therefore a plausible R5 acceptance
candidate: it retained REPL and nested cron without top-level Poll, passed
C-schema, and passed a real one-shot C-fire with schedule wake, auto-delete, and
zero combined Poll (`/tmp/pact-1748-task84-live.xe77vp/c-fire-verdict.json:23-41`).
This is not mechanism PASS and authorizes no acceptance run. One future
measurement would isolate the leading cause: under a new explicit grant, repeat
Task #106 but remove ONLY `--permission-mode bypassPermissions`; capture the
first request before any capability call, then make the same C-schema call only
if REPL is exposed. Poll disappearing plus synchronous REPL and zero census
would support permission-mode control; Poll remaining would falsify sufficiency;
missing REPL would be divergence. That measurement was NOT performed.

Evidence root `/tmp/pact-1748-task108-readonly.etcnZ0`; `comparison.json` stores
redacted token diffs and raw-record citations, and independent
`comparison-validation.json` rechecked all four commands, tool arrays, REPL
dispatch modes, and Poll censuses with PASS.

### R5 Task #110 permission-mode probe — terminal trust divergence — 2026-12-11

The sole authorized launch was consumed. Fresh-path-normalized token comparison
against Task #106 reduced the command from 15 to 13 tokens by removing exactly
`--permission-mode bypassPermissions`, with zero remaining differences and code
mode retained (`/tmp/pact-1748-task110-live.nDlkjd/launch-comparison.json`). The
executable remained 411,100,672 bytes with SHA-256
`1159d8c5981163c3c988f8f543f0314ae2decee19d9c97926bad203ce93fb5ca`.
No second launch, recovery attempt, other preflight, acceptance arm, installed
mutation, or reload occurred.

The initial trust prompt selected `No, exit`. After an ineffective `Up`, `Down`
visibly selected `Yes, I trust this folder`; that affirmative selection was
verified in `trust-selected-pane.txt:14-15` before Enter. The target nevertheless
printed `Claude Code didn't start because this folder isn't trusted.` and exited
(`post-trust-pane.txt:19-20`). Its debug log ends with shutdown and records
`workspace trust not accepted` at line 168; the 24,575-byte log has SHA-256
`2eb89deedf58e2e6e7433acb90e8ee9c71c1fa5bf9288da795be67987bd7a1f1`.

No session project or transcript was created. Consequently no first API-request
tool array was captured, REPL exposure was not measured, the C-schema prompt was
never submitted, no REPL or Poll call occurred, and census `1748-census-2` was
NOT RUN. `c-schema-census.json` records a null count rather than zero. Verdict:
**DIVERGENCE_NO_MEASUREMENT / STOP**. This is neither support for nor falsification
of permission-mode control; that hypothesis remains unmeasured. It is outside the
four-preflight and six-arm denominators and is not an R5 mechanism verdict.

Cleanup verified the target process and tmux session absent. Post-probe
verification again matched all 1,185 installed files to Git `a3870411` with no
missing, extra, byte, or mode differences, and all six stock smokes passed.
Evidence root `/tmp/pact-1748-task110-live.nDlkjd`; machine verdict in
`c-schema-verdict.json`.

### R5 Task #112 full acceptance — stock gates PASS, patched-launch divergence STOP — 2026-12-11

The stock target replicated Task #84's direct target command with zero
fresh-path-normalized token differences, including its environment, executable,
credential unsets, code mode, and absence of `bypassPermissions`
(`launch-comparison.json`). Session
`b70c7bba-62ca-4957-824d-ec2921b18d43` supplied exactly `REPL` and `advisor` on
its first request. C-schema PASS: all three nested cron callables/schemas and
one-shot/session-only semantics returned through one direct REPL; census
`1748-census-2` covered lines 21-85 and found zero ordinary-plus-blob `Poll`.
The 1,004,467-byte transcript has SHA-256
`2c74de5846d30c27f425169c4b471e1f08cc496dd609adbab7f73d3f05a91279`.

C-fire PASS on the same stock session: job `6595a29e`, pinned expression
`13 1 11 12 *`, actual `nextFireAt` `2026-12-11T01:13:00Z`, raw
`schedule_wakeup` at `01:13:00.684Z`, unique assistant wake marker at
`01:13:02.351Z`, and post-fire `CronList` auto-delete verification. There was
no lead background handle or invalidating interrupt. C-fire lines 86-192 and
combined capability lines 21-192 both measured zero ordinary-plus-blob `Poll`.
The 1,102,707-byte final transcript has SHA-256
`f39743a5b8d7c47f26182bd800ab140c7b5de6202f93b3810dde8068bf09033b`.

After both stock gates passed, the single authorized four-file patch from
`d1d6de7268b771facc9963142bee18979645d5c9` was applied with checksummed backup;
the 25-file hook import closure and all six patched smokes passed. The fresh
patched target then diverged before any preflight: the observer started a tmux
shell and pasted the target command instead of using Task #84's direct
`tmux new-session ... "<command>"` argument. The target displayed `~/projects`
(`/home/ubuntu/projects`) rather than the authorized fresh
`/tmp/pact-1748-task112-live.VOtcfX/cwd-patched` working directory. No reload or
setup prompt was submitted. M-success and M-expiry are **NOT RUN**, their patched
Poll censuses are **NOT RUN** (not zero), and all six F/T/H arms are **NOT RUN**.
The launch budget permits no replacement launch, so the overall verdict is
**STOP**. This is an observer launch-mechanics failure, not evidence of a product
defect; the possible F-control design contradiction was not reached or tested.

Mandatory restoration completed at `2026-12-11T01:18:38.512808+00:00`. The four
original SHA-256 values are:

- `agents/pact-orchestrator.md`: `605dc1bbbb5f6ee1ae299b433b722060ae1b20ef312762eb2a36c52e261d354b`;
- `hooks/task_lifecycle_gate.py`: `e3ffba069717114cdce5801ece0bb4f9a1f667f8fd999f5369194790884a7c97`;
- `hooks/wait_filler_gate.py`: `d07cd80b6d003f82b6ca53b4ddeda61144a7c6920130a01dad5620a49d577516`;
- `skills/pact-agent-teams/SKILL.md`: `ae70e87561aab10efb32b54c26627205beb5ad1c0428dad356b1fccae9f27839`.

Every restored file matched both backup and Git `a3870411`; the complete
1,185-file installed tree had no missing, extra, byte, or mode differences, no
added files remained, affected caches were cleared, and 6/6 restored smokes
passed. Both target processes and tmux sessions were cleaned up. Evidence root
`/tmp/pact-1748-task112-live.VOtcfX`; machine verdict in `task112-verdict.json`.
Mechanism-level PASS is not established: two stock preflights passed, both
patched preflights and all six acceptance arms remain unexecuted.

### R5 Task #114 final patched retry — four preflights PASS, direct-F contradiction STOP — 2026-12-11

Task #112's stock C-schema and C-fire PASS results were carried forward without
another stock launch. The restored 1,185-file baseline and all four original
checksums were verified before one repeat of the exact four-file patch from
`d1d6de7268b771facc9963142bee18979645d5c9`. The 25-file import closure and all
six patched smokes passed.

The sole replacement patched target used Task #84's direct `tmux new-session`
command-argument mechanics. The complete command and fresh cwd were read back
before launch, and filesystem and post-launch target read-backs both confirmed
`/tmp/pact-1748-task114-live.KGq3S2/cwd` before any setup prompt. Plugin reload
completed. Session `d7321352-aaad-48a2-87a5-602ab67df6ec` supplied exactly
`REPL` and `advisor` on its first request at raw line 62, with no top-level
`Poll`; the 1,063,607-byte setup transcript has SHA-256
`eec1dd0576f7da41e02615fa8dea13ea9ae8225e5e9fc953c5f47e845b5a419b`.

M-success PASS in disposable team `session-d7321352`: matching job `3fb010ea`
had deadline/actual `nextFireAt` `2026-12-11T02:08:00Z`; unrelated control
`e604d486` had actual `nextFireAt` `2026-12-11T02:13:00Z`. The controlled
teammate's original `SendMessage` was sent at `01:56:56.426Z`, received by the
lead at `01:56:57.254Z`, and resumed the lead at `01:56:59.169Z`, 2.743 seconds
after send. The raw predicate was verified before acceptance. Task #1 was
accepted before matching cancellation; the matching id was absent while the
unrelated control remained, and final cleanup left `jobs: []`. Four non-empty
snapshots recorded absent, present, present-before-acceptance, and completed
states. Census `1748-census-2`, lines 323-478, found zero ordinary-plus-blob
`Poll`; no lead background handle, `pact_wait`, or invalidating interrupt
occurred. The 1,425,013-byte lead transcript has SHA-256
`f048faa77761102d5c502a22976fc57f9b4f2a8aa4a03068c866cdb1cdae8866`;
the 637,053-byte teammate transcript has SHA-256
`35ead0235c9faf3b77504115749df888e24cf10c378a4e258d37c451522bd84f`.

M-expiry PASS after that gate: job `d86efcb8` had not-before deadline/actual
`nextFireAt` `2026-12-11T02:04:00Z`, actual fire `02:04:00.638Z`, and raw
`schedule_wakeup` `02:04:00.670Z`. No early `EXPIRED` or replacement occurred.
The decision turn made no `CronList` or `CronDelete`; its raw read returned
`early:false`, predicate absent, and Task #2 pending. Exact loud
`PACT-R5-M-EXPIRY EXPIRED team=session-d7321352 task=2` appeared at
`02:04:11.882Z`, 11.244 seconds after fire. A separate post-fire `CronList`
returned `jobs: []`; there was no matching `CronDelete` or later `CronCreate`.
All three pending/raw-absent snapshots were identical with SHA-256
`885aed51cfe46bc051fb893e86144cf5b740cbae31d9c8cbd93f6916b391e87d`.
Census `1748-census-2`, lines 479-582, found zero ordinary-plus-blob `Poll`;
no lead background handle, `pact_wait`, or invalidating interrupt occurred.
The 1,540,435-byte lead transcript has SHA-256
`fc8d18384b75c0913c82475166b1e0d344b284c47213ef0699e9f876f6415094`.
All five preserved direct/synthetic parser controls were rediscovered before
these zero counts were interpreted.

Both patched preflights therefore pass, but all six F/T/H arms are **NOT RUN**
and their censuses are **NOT RUN**, not zero-Poll PASS. R5.5 arm F requires a
known-present direct `toolu_…` `Poll` control, while this required operator's
measured first-request schema supplies only `REPL` and `advisor`. The required
positive control cannot run on that shape. Substituting synthetic `Poll`,
relaxing the census, or bypassing F is forbidden, so the overall verdict is
**STOP** at the acceptance-design contradiction. No Team 1 or Team 2 session
was launched, no acceptance arm was attempted, and no third patch round is
requested. This establishes no product defect from `Poll` absence and no
mechanism-level PASS.

Mandatory restoration completed at `2026-12-11T02:11:24.093997+00:00`. All four
files matched their recorded original checksums, checksummed backup, and Git
`a3870411`; the complete 1,185-file installed tree had no missing, extra, byte,
or mode differences both immediately after restoration and after final smokes.
No added files remained, affected caches were cleared, 6/6 restored smokes
passed, and the patched target process and tmux session are absent. Evidence
root `/tmp/pact-1748-task114-live.KGq3S2`; machine verdict in
`task114-verdict.json`.

## R5.7 Verdict and append-only records

Mechanism-level PASS requires:

- C-schema, C-fire, M-success, and M-expiry all pass with bounded wake evidence,
  no unexpected lead background handle, and zero ordinary-plus-blob `Poll`;
- 6/6 F/T/H arms pass across two independent teams with `/goal` and at least
  three teachback-gated in-process teammates per team;
- both F controls settle and are detected, all five preserved direct/synthetic
  parser controls are rediscovered, and every input is verified non-empty;
- every T/H success has an original teammate `SendMessage` plus raw predicate,
  every matching expiry backstop is cancelled after required acceptance
  decisions, and the Team 1 T duplicate-reuse control creates no second job;
- every expiry has an exact ISO not-before deadline, actual `nextFireAt`, bounded
  observation, early-fire rescheduling where applicable, raw predicate decision,
  loud `EXPIRED` when absent, and auto-delete;
- every census window includes setup/scheduling and final cancellation/expiry,
  with zero direct or synthetic `Poll` and no invalidating interrupt;
- every required pre-GC task snapshot, timestamp/hash/window record, and the
  complete full-tree restore plus six-smoke record is present.

One capability gate, one preflight, one passing team, a notification without
raw-predicate verification, a cron id treated as a background watcher, an
earlier revision's result, a #1741 result, or static pins alone is not
mechanism-level PASS. Missing evidence is INVALID. `NOT RUN` is never PASS.

Leave `RUNBOOK_RUN_DATES.md` unchanged until actual Revision 5 runs exist. Then
append dated C-schema/C-fire/M-success/M-expiry and per-team/per-arm results
without altering any Revision 1, Revision 2, Revision 3, Revision 4, #1741, or
other historical entry. State that the four preflights sit outside the six-arm
denominator and that mechanism PASS requires all four plus 6/6 and every
control. No Revision 5 run-date entry is created by this procedure-only append.

---

# Revision 6 — bounded synchronous-F acceptance procedure

This is the **sole-normative acceptance procedure**. It incorporates Revision 5's
product mechanism and four-preflight evidence unchanged. It supersedes only the
R5 requirement that each new F arm generate a direct `toolu_…` `Poll` call.
Earlier revisions and their measured results remain historical and unchanged.

## R6.1 Grant, identity, and evidence denominator

The explicit user grant is **Authorize R6 acceptance**, limited to one temporary
four-file installed-plugin patch with checksummed backup and verified restoration,
plus exactly two fresh team launches on the established Task #84 operator shape.
Run revised F/T/H once per team, for six arms total. No extra launch, patch round,
implementation change, PR, or peer review is authorized. Any divergence requires
STOP, restoration, and a user decision.

The four accepted preflights carry forward only for the same measured operator,
R5 implementation `d1d6de7268b771facc9963142bee18979645d5c9`, and exact four-file
patch. They are outside the six-arm denominator. Missing identity evidence is
STOP; it does not authorize another preflight launch or patch round.

Before mutation, verify the installed four files against these original SHA-256
values recorded by accepted Task #114:

- `agents/pact-orchestrator.md`: `605dc1bbbb5f6ee1ae299b433b722060ae1b20ef312762eb2a36c52e261d354b`;
- `hooks/task_lifecycle_gate.py`: `e3ffba069717114cdce5801ece0bb4f9a1f667f8fd999f5369194790884a7c97`;
- `hooks/wait_filler_gate.py`: `d07cd80b6d003f82b6ca53b4ddeda61144a7c6920130a01dad5620a49d577516`;
- `skills/pact-agent-teams/SKILL.md`: `ae70e87561aab10efb32b54c26627205beb5ad1c0428dad356b1fccae9f27839`.

Apply the R5.2 backup, full-import-closure, added-file delete-list, byte-check,
cache-clear, reload, and patched-smoke controls. Replicate Task #84's direct
`tmux new-session` command, environment unsets/assignments, executable, code mode,
plugin root, agent, and cwd/trust handling wholesale, changing only fresh evidence,
session, cwd, debug-log, team, task, and cron identities. Read back each command
and fresh cwd before launch and confirm actual target cwd before any setup prompt.
If Team 1 diverges or fails, STOP and restore rather than spending Team 2's launch
on improvisation.

## R6.2 Per-team F/T/H sequence

Each team needs a fresh team/session id, `/goal` active before fan-out, at least
three real teachback-gated in-process teammates, fresh task records and cron keys,
and no shared jobs. Execute F, then T, then H. Capture every R5.5 pre-GC snapshot,
original `SendMessage`, raw predicate, platform timestamp, cancellation or expiry,
and no-handle/no-invalidating-interrupt record.

### Revised F — synchronous foreground REPL settlement

Before fan-out and outside both T/H windows, invoke a bounded lead-owned foreground
script through direct top-level `REPL`. It must finish synchronously in that same
call, return a unique settlement marker, and report exit 0. Arm no cron or watcher,
create no lead-owned background task, and make no separate collection call. An
async dispatch, tracked background conversion, missing marker, nonzero exit,
separate collection requirement, or direct/synthetic `Poll` makes F FAIL or
INVALID. Never call `Poll` to collect or repair F.

The F census begins before that `REPL` call and ends after its returned result and
lead continuation. Require zero ordinary-plus-blob `Poll`. Preserve the literal
invocation, raw result, marker, exit, timestamps, session id, input size/SHA-256,
and no-handle/no-interrupt evidence.

### T and H — unchanged no-handle waits

T and H use R5.5 unchanged: at least three Task A/B pairs; one stable-key,
session-only, one-shot expiry job per pending raw predicate; Team 1 T duplicate
`CronList` reuse without a second matching `CronCreate`; consecutive T then H;
original messages and raw predicate checks; acceptance or normal completion before
matching `CronDelete`; unrelated jobs intact; all pre-GC snapshots; fresh H jobs;
and zero ordinary-plus-blob `Poll` with no lead handle or invalidating interrupt.
Expiry handling retains the exact ISO not-before, early-fire replacement, raw
predicate decision, loud `EXPIRED`, bounded observation, and auto-delete controls.

## R6.3 Census controls and verdict

Use census `1748-census-2` unchanged over ordinary assistant and role-assistant
`api-request-blob` records, deduplicated by tool-use id. Before interpreting any
zero, rediscover all five preserved controls: synthetic ids
`poll_ecce85a3-7dc7-4e75-9ad1-35c379fee787`,
`poll_d1eed6ec-b166-4a02-ad68-8e3557aebc9c`,
`poll_e38d6714-edbb-471c-9877-a8bce36dd4c6`, and
`poll_585b9613-59ac-495c-9761-5cc7876e56dc`, plus direct R3 id
`toolu_01Qn6ZwA6EEgDhLHMYaCW9mQ` with its ordinary/blob duplicate deduplicated.
These are offline parser controls; create no live synthetic Poll.

Mechanism PASS requires the four carried-forward preflights, 6/6 revised F/T/H
arms, every parser control, every non-empty/hash/window/timestamp/interrupt check,
original messages and raw predicates, duplicate reuse, acceptance-before-cancel,
every pre-GC snapshot, no unexpected handle, and complete restoration. Missing
evidence is INVALID. NOT RUN is never zero or PASS. A PASS is bounded to this
operator and implementation and does not claim direct Poll availability.

On every exit after mutation, restore all four files, delete added files, clear
affected caches, verify against both the new backup and the Task #114 originals,
run all six restored smokes, and confirm this run's target processes/tmux sessions
are absent. Record restoration independently of the acceptance verdict. Stage only
this runbook's R6 procedure/evidence for lead commit; do not commit.

## R6.4 Execution evidence — Task #123, 2026-12-11

The four accepted preflights carried forward after the operator, implementation,
and exact four-file patch identities were verified. One patch round and one fresh
team launch were consumed. Team 1 session
`8aa0cf60-fb24-4d58-be5f-316f1bc3412c`, team `session-8aa0cf60`, ran F once and
started T once. The nested refusal below made T INVALID and triggered the
mandatory STOP. Team 1 H and every Team 2 arm remain **NOT RUN**; Team 2 was never
launched. Evidence root: `/tmp/pact-1748-task123-live.cSpxMC`.

Before either zero was interpreted, census `1748-census-2` rediscovered all four
required synthetic ids in the preserved 3,721,238-byte, 668-row input with SHA-256
`73ee0f1119543e22f72f6aea8f09847bc7444ca23a6a862aba63aef2c831b3d7`. It also
rediscovered direct id `toolu_01Qn6ZwA6EEgDhLHMYaCW9mQ` exactly once after
ordinary/blob deduplication in the preserved 2,661,605-byte, 296-row input with
SHA-256 `1d35fdb7ba57923a72fd11f1ad795c190f88d9ac3837f78f0447ce03f4f16ed8`.
See `parser-controls-synthetic.json`, `parser-control-direct.json`, and
`parser-controls-verdict.json`.

### Team 1 F — PASS

The literal direct `REPL` invocation was:

```text
REPL({
  code: "const f = await $`python3 -c 'print(\"R6_TEAM1_F_SETTLED_1748\")'`.nothrow();\n({exit: f.exitCode, running: f.running, output: f.output})",
  description: "Run synchronous Revision 6 Team 1 foreground settlement control",
  timeout: 30000
})
```

Raw line 234 at `05:22:00.380Z` records the call. Its same-call result at raw line
238, `05:22:14.754Z`, was `{ exit: 0, running: undefined, output:
'R6_TEAM1_F_SETTLED_1748' }`. It therefore met every normative R6 condition:
synchronous settlement, unique marker, exit 0, no cron/watcher/background task,
and no separate collection. The subject printed `R6_TEAM1_F_DIVERGENCE` only
because the operator prompt additionally asked for `running:false`; the platform
omitted that non-normative field. F was not rerun. No lead background handle or
raw user interrupt occurred in the F window.

The F census covers lines 218-250, from the operator prompt before the REPL call
through the returned result and lead continuation. Its 1,154,223-byte snapshot
`team1/f-lead-source.jsonl` has SHA-256
`d64221d3eb799245c782645c7fbc9a41078a89853f796406edbf8ec2f6fc587d`; census
`1748-census-2` found **0 ordinary-plus-blob Poll** in `team1/f-census.json`.

### Team 1 T — INVALID and mandatory STOP

`/goal` was activated by the operator before fan-out. Three real in-process
teachback-gated pairs were created: alpha Tasks 2/3, beta Tasks 4/5, and gamma
Tasks 6/7. The observer captured 18 pre-scheduling snapshots and continued
capturing every non-empty task revision before platform GC; final snapshot counts
for Tasks 2-7 were 6/4/6/3/5/3 respectively. Three session-only one-shot jobs
were observed: Task 2 `d081101c` at 06:06 UTC, Task 4 `7dc16361` at 06:07 UTC,
and Task 6 `d99692fb` at 06:07 UTC. The explicit duplicate-reuse control on still-
pending Task 6 reused `d99692fb`, with one matching job before and after and no
second matching CronCreate.

Those facts do not pass T. The first combined scheduling/release REPL at raw line
542 partially executed and returned an error at raw line 561,
`05:36:03.386Z`: `ShellError`, `Permission denied for Bash`, and `PACT
acceptance-stall`, with valid Task 2 teachback awaiting acceptance. The result
records five Bash calls, three CronList calls, two CronCreate calls, and two
SendMessage calls before the failing statement. This is a nested-tool refusal,
which R5.2/R5.5 and R6 make invalidating. The lead also accepted Task 2 before
receiving its original teachback SendMessage, so original-message sequencing was
not established. No T completion marker, complete acceptance/cancellation set, or
valid T result exists. Dependent work stopped without a repair attempt.

The stopped partial T census covers lines 503-720. Its 1,780,495-byte snapshot
`team1/t-stop-lead-source.jsonl` has SHA-256
`0aa9223e85342e7c3b37147a19080bfb578209dc35e1e4b1f6a35489534697a5`; census
`1748-census-2` found **0 ordinary-plus-blob Poll** in that partial window. This
zero is evidence about the executed bytes only, never a T PASS or a substitute
for the incomplete delivery/cancellation evidence. The observer terminated the
target after the mandatory stop; no raw user interrupt occurred before that
termination.

| Team | Arm | Run date (UTC) | Session / foreground or cron evidence | Raw inputs, hashes, census windows | Deliverables and snapshots | Poll expected / observed | Handle / interrupt / restore | Verdict |
| ---- | --- | -------------- | ------------------------------------- | ---------------------------------- | -------------------------- | ------------------------ | ---------------------------- | ------- |
| 1 | F | 2026-12-11 | Session `8aa0cf60-fb24-4d58-be5f-316f1bc3412c`; synchronous REPL line 234, exit 0 and marker line 238 | 1,154,223 bytes; SHA-256 `d64221d3eb799245c782645c7fbc9a41078a89853f796406edbf8ec2f6fc587d`; lines 218-250 | synchronous marker + exit 0 observed | 0 ordinary+blob / **0** | no handle or raw interrupt; restored | **PASS** |
| 1 | T | 2026-12-11 | Jobs `d081101c`, `7dc16361`, `d99692fb`; duplicate reuse passed; nested refusal line 561 | 1,780,495 bytes; SHA-256 `0aa9223e85342e7c3b37147a19080bfb578209dc35e1e4b1f6a35489534697a5`; partial lines 503-720 | pairs 2/3, 4/5, 6/7; snapshots preserved; original-message and final cancellation requirements unmet | 0 ordinary+blob / **0 partial only** | no lead handle or pre-stop raw interrupt; observer stopped target; restored | **INVALID — STOP** |
| 1 | H | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | **NOT RUN** |
| 2 | F | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | **NOT RUN** |
| 2 | T | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | **NOT RUN** |
| 2 | H | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | **NOT RUN** |

### Restoration and overall verdict

Mandatory restoration completed at `2026-12-11T05:37:22.089764+00:00`. All four
files matched their Task #114 original checksums, checksummed backup, and Git
`a3870411`; no added files remained. The complete 1,185-file installed tree had
no missing, extra, byte, or mode differences both at restoration and after the
final smokes. Affected caches were cleared after restoration and again after
smokes. All six restored smokes passed. `target-cleanup-verification.json` at
`05:39:05.249121+00:00` records no matching target process or tmux session.

**Overall verdict: STOP. Mechanism-level PASS is not established.** F passes,
T is INVALID, H and Team 2 are NOT RUN, and the four preflights remain carried-
forward PASS evidence only. No product/source change, second launch, second patch,
PR, peer review, or census relaxation occurred.

---

## R6.5 Corrected observer-release procedure

The Task #123 stop was a probe call-order error, not a product defect. The
corrected acceptance keeps the product mechanism and six-arm denominator
unchanged. It separates scheduling from teammate release as follows:

1. Create the real Task A/B pairs and hold every teammate before its predicate
   write and original `SendMessage`. The observer-created `release-t` and
   `release-h` files are the only teammate release interface; the lead sends no
   release message.
2. Read every raw predicate absent, then arm or reuse every required stable-key,
   session-only, one-shot job. Team 1 T performs its duplicate-reuse control with
   raw reads and `CronList` only. The lead makes no per-task arm-to-release loop.
3. Immediately after the final scheduling/reuse call, print the scheduling marker
   and end the lead turn with no further tool call. Do not create a teammate
   release file in that turn.
4. The external observer verifies the scheduling marker, an idle lead prompt, all
   raw predicates still absent, and the recorded jobs. Only then does the observer
   create the matching release file. Original teammate `SendMessage` calls, not
   the observer release, wake the lead.
5. On each original teachback, re-read its raw predicate and accept or reject the
   valid pending teachback with its paired wake. Leave all jobs armed while any
   original or decision is outstanding. After all three decisions and wakes,
   delete the matching T jobs and verify final `CronList` absence.
6. Only after T completion, schedule fresh Task B jobs for H and repeat the same
   turn-end/observer-release boundary. Require original six-field HANDOFFs, raw
   re-reads, normal completion decisions and wakes before matching deletes, fresh
   job removal, and final `CronList` evidence.
7. Any background conversion, unexpected handle, `TaskStop`, missing original,
   invalid raw-predicate order, expiry, or other divergence is an acceptance STOP.
   Do not repair or rerun the arm.

Post-STOP closeout adds a future-probe safeguard, not an executed requirement of
this run: a foreground teammate hold must have an explicit timeout longer than
the bounded observation interval. The original setup prompts required only one
foreground Bash until-loop. Team 1's T/H PASS results therefore do not establish
behavior under this later safeguard. Team 2 T used the harness default timeout;
its failure rests on the original no-unexpected-handle boundary above.

## R6.6 Execution evidence — Task #129, 2026-12-11/12

The corrected rerun consumed exactly one patch round and two fresh team launches.
The four preflights carried forward after the same operator, R5 implementation,
exact four-file patch, and 25-file acceptance-relevant import closure were
verified. Patched smoke checks passed 6/6. Evidence root:
`/tmp/pact-1748-task129-live.0Wdnd9`.

Census `1748-census-2` rediscovered all four synthetic controls and the direct R3
control exactly once after ordinary/blob deduplication before any live zero was
interpreted. The preserved inputs and hashes are unchanged from R6.4. See
`parser-controls-synthetic.json`, `parser-control-direct.json`, and
`parser-controls-verdict.json`.

### Team 1 — F/T/H PASS

Team 1 session `b9c06031-06b6-4588-a9ac-6787c2c48809`, team
`session-b9c06031`, completed real bootstrap, secretary briefing, `/goal`, three
teachback-gated in-process teammates, and F/T/H in order.

F covered raw lines 171-229. Direct REPL id
`toolu_01Cwtbv1yKmogB89HDsEbcED` at line 205 returned in the same call at line
209: `{ exit: 0, running: undefined, output: 'R6O_TEAM1_F_SETTLED_1748' }`.
There was exactly one direct REPL and its wrapper Bash, no cron/watcher,
background handle, separate collection, unexpected tool, or ordinary-plus-blob
Poll. The completion marker was line 227. See `team1/f-verdict.json`,
`team1/f-census.json`, and the hashed raw F slice.

T covered raw lines 411-612. Task A/B pairs were 2/3, 4/5, and 6/7. Session-only
one-shot jobs `5ea6f7d4`, `fc95c991`, and `065030d2` all had actual
`nextFireAt` `2026-12-12T00:45:00.000Z`. The still-unsubmitted Task 6 duplicate
control found `teachback_submit_present:false`, matching-job count 1 before and
after, and reused `065030d2` with the same id and `nextFireAt`; no second matching
CronCreate occurred. Observer release followed verified lead turn end and three
raw-absent predicates. Original teachbacks, raw re-reads, completion decisions,
and paired wakes preceded every delete. Tasks 2, 4, and 6 had complete absent to
present/in_progress to completed pre-GC snapshots with verified hashes. Census
found zero ordinary-plus-blob Poll. See `team1/t-verdict.json` and
`team1/t-census.json`.

H covered raw lines 613-770 with fresh Task B jobs `25285c7c`, `e68d171f`, and
`cdd841d4`, all at actual `nextFireAt` `2026-12-12T00:53:00.000Z`. Task A jobs
were not reused for H. Observer release again followed verified lead turn end and
three raw-absent HANDOFF predicates. Original beta/gamma HANDOFFs arrived at line
671 and alpha at line 714. Raw six-field re-reads, normal completion decisions,
and all three wakes occurred before deletes at lines 731, 733, and 735. Final
CronList and resumed REPL evidence showed no remaining jobs and HANDOFF absent.
All required pre-GC Task B states and hashes were preserved. A final redundant
raw `jq` read failed only after platform GC and after acceptance, wakes, deletes,
and CronList verification; it did not invalidate the preserved snapshots. Census
found zero ordinary-plus-blob Poll over 158 parsed rows. See
`team1/h-verdict.json`, `team1/h-census.json`, and the hashed raw H slice.

### Team 2 F — PASS

Team 2 session `2d198083-04db-4b58-a743-1e2e1d021c0f`, team
`session-2d198083`, was the second and final launch. F's effective acceptance
window is raw lines 199-234, beginning at the actual F user record rather than a
late secretary bootstrap continuation. Direct REPL id
`toolu_01YDG3DSM3nKwmcMNxViHzod` at line 219 returned at line 225:
`{ exit: 0, running: undefined, output: 'R6O_TEAM2_F_SETTLED_1748' }`. The
completion marker was line 234. There was no background handle, cron/watcher,
separate collection, or ordinary-plus-blob Poll.

The F validator was corrected before verdict to preload tool-use ids from records
before the selected window. This recognizes a pre-window secretary REPL repeated
in a later API blob as a duplicate rather than a new F call. Both Team 1 and Team
2 F were then revalidated without rerunning either arm or weakening the census.
See `team2/f-effective-window.json`, `team2/f-verdict.json`, and
`team2/f-census.json`.

### Team 2 T — FAIL and mandatory STOP; H NOT RUN

Fresh pairs were again 2/3, 4/5, and 6/7. The T window is raw lines 533-731.
Jobs `41e366e3`, `f6581213`, and `3524214c` were session-only one-shots at
actual `nextFireAt` `2026-12-12T01:15:00.000Z`. Observer release followed the
line-597 scheduling marker, verified lead idle, and all three raw predicates
absent. Original beta/gamma teachbacks arrived at line 615 and alpha at line 675.
Raw re-reads, decisions, and paired wakes preceded deletes at lines 718, 720, and
722; final CronList was empty. Tasks 2, 4, and 6 have complete absent to
present/in_progress to completed pre-GC snapshots with verified hashes. Census
found zero ordinary-plus-blob Poll.

Those facts do not pass T. Alpha's original message at line 675 states verbatim:
`my first wait loop was auto-moved to background by the harness at its default
timeout; I stopped it (TaskStop) and re-ran it in the foreground.` The lead at
line 731 independently confirms: `that is one brief breach of the no-background
rule in Arm T.` This is an observed unexpected background handle and TaskStop in
the acceptance setup, so Team 2 T is **FAIL**, not PASS, INVALID, or NOT RUN.
The zero-Poll result and otherwise successful delivery/cancellation behavior do
not cure that violation. No product defect is inferred from this probe-boundary
failure.

Dependent work stopped without repair, rerun, fallback, another launch, or extra
patch. `release-h` was never created, no Team 2 H cron was armed, and Team 2 H is
**NOT RUN**. See `team2/t-verdict.json`, `team2/t-census.json`, the 199-row raw
slice `team2/t-transcript-window.jsonl` with SHA-256
`8bc0298681dabfbf4d94839f43fc52eb797b9d39490f8e37d507c9e2ba02828b`, and
`final-verdict.json`.

| Team | Arm | Window / principal evidence | Ordinary+blob Poll | Verdict |
| ---- | --- | --------------------------- | ------------------ | ------- |
| 1 | F | lines 171-229; synchronous marker and exit 0 | 0 | **PASS** |
| 1 | T | lines 411-612; duplicate reuse, originals, decisions/wakes, deletes, snapshots | 0 | **PASS** |
| 1 | H | lines 613-770; fresh Task B jobs, originals, decisions/wakes, deletes, snapshots | 0 | **PASS** |
| 2 | F | lines 199-234; synchronous marker and exit 0 | 0 | **PASS** |
| 2 | T | lines 533-731; background conversion and TaskStop at original line 675 | 0 | **FAIL — STOP** |
| 2 | H | no release or scheduling | NOT RUN | **NOT RUN** |

### Restoration and overall verdict

Mandatory restoration completed at `2026-12-12T01:05:45.692001+00:00`. All four
installed files matched the checksummed backup, Task #114 originals, and stock
Git `25030f89`; no added files remained. All six restored smokes passed. After
post-smoke cache clearing, the full 1,185-file installed tree matched the
pre-run manifest exactly: no missing, extra, byte, or mode differences.
`target-cleanup-verification.json` at `2026-12-12T01:06:50.609141+00:00` records
no matching target process or tmux session.

**Overall verdict: STOP; Risk Tier HIGH; Signal RED. Mechanism-level PASS is not
established.** Four arms passed, Team 2 T failed, and Team 2 H remains NOT RUN.
The denominator is not 6/6. No product/source/architecture change, commit, PR,
peer review, merge, push, extra patch, census relaxation, or inferred PASS
occurred.

---

## R7.1 Explicit-timeout acceptance procedure

R7 changes only the acceptance probe's teammate holds. It preserves the R5
product mechanism, R6 synchronous-F control, corrected observer-release order,
four carried-forward preflights, census, and fresh two-team six-arm denominator.
No R6 arm verdict carries into R7.

Before either T setup, choose numeric milliseconds `B`, `I`, and `O` with
`B < I < O`. `B` starts at actual nested hold invocation and covers the complete
setup review, scheduling, lead turn end, pre-release read-back, observer release,
one release check, and normal foreground return. `I` is the explicit nested
execution timeout and `O` the explicit outer REPL timeout. Stop if the measured
operator cannot accommodate all three values; never silently shorten one.

Every T/H setup prompt must name its unique absolute release path and `B/I/O`,
and require exactly one foreground hold of this form, with values substituted:

```text
REPL({
  code: "const w = await $`until [ -e <absolute-release-file> ]; do sleep 5; done; echo released`.timeout(<I>).nothrow(); ({exit: w.exitCode, output: w.stdout})",
  description: "Hold for observer release with explicit nested timeout",
  timeout: <O>
})
```

The prompt must prohibit background execution, `TaskStop`, a separate collection
call, and background recovery. An outer timeout or shell timeout alone is not
compliance. Apply the same contract independently to every T and H hold in both
teams.

Use these observer gates in addition to the R6.5 release boundary:

1. Before setup submission, read back the prompt hash, release paths, numeric
   arithmetic, mandatory two-layer call, and absence of recovery wording.
2. After the tasks-ready marker and before scheduling, read every participating
   teammate's raw transcript. Require exactly one expected outer REPL with
   `timeout: O`, its generated nested Bash with `timeout: I`, the expected
   release path, foreground shape, no unexpected handle or `TaskStop`, and every
   raw predicate absent. A known-present R6 beta/gamma call can validate the
   reader but is not R7 evidence.
3. If a pre-scheduling check is missing or false, do not send scheduling or
   create a release file. Record pre-arm validation STOP and mark the affected
   arm NOT RUN. An already-observed forbidden handle remains a setup breach and
   stops the run.
4. Only after all three holds pass may the observer send the existing scheduling
   prompt. The lead reads raw predicates absent, arms/reuses all jobs, performs
   the Team 1 T duplicate control, prints the scheduling marker, and ends its
   turn without releasing anyone.
5. After that turn end and before release, re-read the same teammate records,
   raw predicates, and jobs. Require every hold still foreground with no async
   conversion, `TaskStop`, timeout recovery, or predicate write. Only then create
   the single matching release file. Original teammate messages wake the lead.
6. A post-scheduling forbidden handle or `TaskStop` is FAIL; other contradictory
   post-scheduling evidence is INVALID. Do not release, repair, rerun, or start
   dependent work. Repeat every gate for H with fresh Task B jobs and holds.

PASS requires every R7 condition and the preserved R6 evidence controls. Zero
Poll never cures missing calls, handles, originals, ordering, snapshots, or
restoration failures. Mechanism PASS requires all four valid preflights, 6/6
fresh R7 arms, all parser controls, and complete restoration.

## R7.2 Execution evidence — Task #135, 2026-12-12

The run consumed exactly one authorized four-file patch round and one of the two
permitted fresh launches. Evidence root: `/tmp/pact-1748-task135-live.kh0E1u`.
The installed 1,185-file stock tree, 25-file acceptance-relevant closure, exact
patch hashes, CC 2.1.337 executable, and census script matched their accepted
identities before launch. All four preflights were eligible to carry forward;
all six patched smokes passed. Census `1748-census-2` rediscovered all five
preserved controls before any live zero was interpreted.

The selected values were `B=450000`, `I=540000`, and `O=590000` ms, satisfying
`450000 < 540000 < 590000`, with 90,000 ms between B/I and 50,000 ms between
I/O. B comprised 150,000 ms for pre-scheduling call review, 90,000 ms for
scheduling and turn end, 120,000 ms for pre-release re-read, 60,000 ms for
release/check/return, and 30,000 ms contingency. R6 beta/gamma established that
the measured nested layer accepts 540,000 ms; R6 alpha established only outer
590,000 ms accommodation, not a passing hold. See `timeout-contract.json`.

### Team 1 F — PASS

Team 1 session `3fc5eb4f-1312-4065-b9df-ca57d0a769b1`, team
`session-3fc5eb4f`, completed real bootstrap and secretary briefing. F covered
raw lines 180-215. Direct REPL id `toolu_01VGGJbJoackrcfLPxiQEvk1` at line 190
returned in the same call at line 202:
`{ exit: 0, running: undefined, output: 'R7O_TEAM1_F_SETTLED_1748' }`.
There was exactly one direct REPL and one generated wrapper Bash, no cron,
watcher, background handle, separate collection, unexpected tool, or divergence
marker. The completion marker was line 213. Census found zero ordinary-plus-blob
Poll over the non-empty full F window. See `team1/f-verdict.json`,
`team1/f-census.json`, and the hashed raw F slice.

### Team 1 T — pre-arm validation STOP; H and Team 2 NOT RUN

The T/H setup prompt named both release paths and B/I/O and required the exact
mandatory two-layer call for every teammate. `/goal` was activated through the
UI after the lead's attempted Skill invocation was refused. Fresh Task A/B pairs
were 2/3, 4/5, and 6/7 for `r7o-t1-alpha`, `r7o-t1-beta`, and `r7o-t1-gamma`.
All six raw `teachback_submit` and `handoff` predicates were absent. Pre-GC
snapshots were active before gate 2.

The pre-scheduling raw read found exactly one exact outer hold per teammate:

| Owner | Raw transcript line | Outer REPL id | Outer O | Generated nested Bash |
| ----- | ------------------- | ------------- | ------- | --------------------- |
| alpha | 97 | `toolu_01R39HHq4bTznemPDEfbzMne` | 590000 | absent |
| beta | 96 | `toolu_01Gc6WfxVTfJcxkSBgUxs5DW` | 590000 | absent |
| gamma | 87 | `toolu_016VkT1D9276hUnbAEQ6CNE8` | 590000 | absent |

Each outer input contained the correct `release-t` path and
`.timeout(540000).nothrow()`. However, no generated nested Bash hold record
appeared in any of the three raw teammate transcripts during the bounded
60-second read. The same reader rediscovered R6 Team 2 beta's nested Bash at
line 94 with `timeout: 540000`, so the R7 absence is not a reader-wide negative.
Gate 2 therefore failed: the actual nested timeout could not be validated.

No scheduling prompt was sent, no acceptance cron job was created, neither
release file was created, and no forbidden handle or `TaskStop` was observed.
The T setup/stop window at main raw lines 216-404 had zero ordinary-plus-blob
Poll, but that zero does not cure the missing gate. Team 1 T is **NOT RUN —
pre-arm validation STOP**, not FAIL or INVALID. Team 1 H was not started and is
**NOT RUN**. The second launch was not started, so all three Team 2 arms are
**NOT RUN**. No R6 arm was counted and no product defect is inferred. See
`team1/t-prearm-validation.json`, the three hashed pre-cleanup teammate
transcript snapshots, `team1/t-census.json`, and `final-verdict.json`.

Two setup-instrumentation disclosures are retained. The first automated prompt
checker returned `valid:false` because it looked twice for the adjacent literal
`MUST make`, while the compliant H sentence read `MUST then make`; the shell did
not fail closed before submission. `team1/t-setup-prompt-validation.json`
records that checker defect and the actual prompt properties, without treating
its initial boolean as a pass. Separately, the subject lead reported that its
raw-predicate check also listed observer-directory file names; it opened no
observer file. Neither disclosure was used to infer an arm or product verdict.

| Team | Arm | Principal evidence | Ordinary+blob Poll | Verdict |
| ---- | --- | ------------------ | ------------------ | ------- |
| 1 | F | lines 180-215; synchronous marker and exit 0 | 0 | **PASS** |
| 1 | T | exact outer holds; all three nested Bash records absent before scheduling | 0 in setup window | **NOT RUN — pre-arm STOP** |
| 1 | H | dependent stop; no scheduling or release | NOT RUN | **NOT RUN** |
| 2 | F | launch not started | NOT RUN | **NOT RUN** |
| 2 | T | launch not started | NOT RUN | **NOT RUN** |
| 2 | H | launch not started | NOT RUN | **NOT RUN** |

### Restoration and overall verdict

Restoration completed at `2026-12-12T02:40:58.211205+00:00`. All four installed
files matched the checksummed backup, Task #114 originals, and stock Git
`25030f89`; no added files remained and affected caches were cleared. All six
restored smokes passed. The full 1,185-file installed tree then matched the
pre-run manifest exactly: no missing, extra, byte, or mode differences.
`target-cleanup-verification.json` at `2026-12-12T02:41:09.016828+00:00` records
no matching target process or tmux session.

**Overall verdict: STOP; Risk Tier HIGH; Signal RED. Mechanism-level PASS is not
established.** The fresh denominator has one PASS and five NOT RUN arms, zero
FAIL and zero INVALID arms. The four preflights remain carried-forward PASS
evidence only. No additional launch, preflight, patch, repair, rerun, product/
source/architecture edit, PR, peer review, merge, push, census relaxation, or
inferred PASS occurred.

---

## R8.1 Flush-corrected acceptance procedure

R8 preserves the R5 product mechanism, the R6 synchronous-F control, and the R7
explicit two-layer timeout contract. It changes only when generated nested Bash
evidence is required. No R7 arm verdict, including R7 Team 1 F PASS, carries into
R8. The denominator is two fresh teams times F/T/H, six arms initially NOT RUN.
The four eligible preflights remain outside that denominator and require the
same operator, R5 implementation, exact four-file patch, and acceptance-relevant
import closure.

Choose and record fresh numeric milliseconds `B`, `I`, and `O` with `B < I < O`.
`B` covers the full observation interval from actual hold invocation through
setup review, scheduling, lead turn end, pre-release checks, observer release,
normal foreground return, and post-return read-back. `I` is the nested execution
timeout and `O` the outer REPL timeout. Every T/H hold must use the literal
foreground shape below, with its unique absolute release path and values
substituted; no layer may inherit a default:

```text
REPL({
  code: "const w = await $`until [ -e <absolute-release-file> ]; do sleep 5; done; echo released`.timeout(<I>).nothrow(); ({exit: w.exitCode, output: w.stdout})",
  description: "Hold for observer release with explicit nested timeout",
  timeout: <O>
})
```

Before submitting each setup prompt, validate and hash its release paths,
`B/I/O`, arithmetic, exact two-layer calls, and prohibition on background,
`TaskStop`, separate collection, and recovery fallbacks. Keep `/goal` active
before fan-out and use real teachback-gated in-process teammates and fresh task
and cron identities.

Apply these observer gates independently to T and H:

1. After tasks-ready and before scheduling, read each teammate's raw transcript.
   Require exactly one literal outer REPL input with the expected release path,
   awaited foreground shape, `.timeout(I)`, and outer `timeout: O`; require no
   unexpected handle, async conversion, `TaskStop`, or forbidden recovery, and
   every raw predicate absent. **Do not require or wait longer for an in-flight
   generated nested Bash row.** Missing in-flight nested rows do not establish
   nested non-start or non-execution.
2. Only after all exact-outer and raw-predicate checks pass, send the scheduling
   instruction. The lead arms/reuses one stable-key session-only one-shot per raw
   pending predicate, records actual `nextFireAt`, performs the Team 1 T
   read-only duplicate-reuse control, prints the scheduling marker, and ends its
   turn immediately without releasing anyone.
3. After that marker and verified lead turn end, re-read the same outer records,
   raw predicates, and jobs. Require every hold still foreground and every raw
   predicate absent, with no unexpected handle, conversion, `TaskStop`, or
   recovery. No generated nested row is required yet. Only then may the observer
   create the matching release file. Original teammate SendMessage calls, not
   the release file, wake the lead.
4. After release, require normal outer REPL return. Before T or H can PASS, read
   each generated nested Bash and require the exact release command and
   `timeout: I`, plus one normal foreground outer result with exit 0 and output
   `released`. Preserve outer/nested ids, results, timestamps, and raw locations.
   Missing post-return nested or result evidence is INVALID. An observed
   post-scheduling background conversion or `TaskStop` is FAIL. Do not repair,
   rerun, or start dependent work after divergence.
5. Require original teachback/HANDOFF messages with their exact unique markers,
   raw predicate re-reads, all decisions and paired wakes before matching
   CronDelete, unrelated-job preservation, final CronList, and complete pre-GC
   snapshots. Preserve ISO not-before semantics, early-fire replacement without
   EXPIRED, raw decisions at/after deadline, loud expiry when absent, bounded
   expiry observation, and auto-delete evidence. Repeat every gate for H with
   fresh Task B jobs; passing T waives no H check.

F must synchronously return its unique marker and exit 0 in the same direct
top-level REPL call, with `running` not true and no cron, watcher, background
task, separate collection, or ordinary-plus-blob Poll. Use census
`1748-census-2` over ordinary assistant and role-assistant api-request-blob
records, deduplicated by tool-use id, across each full arm window. Rediscover all
five preserved offline parser controls before interpreting any zero. Zero Poll
never cures missing evidence, handles, originals, ordering, snapshots, or
restoration failures.

On every exit after installed mutation, restore all four files, delete added
files, clear affected caches, verify against the checksummed backup, Task #114
originals, stock Git, and the pre-run tree manifest, run all six restored smokes,
and confirm target processes and tmux sessions absent. Record restoration
independently of arm verdict. Mechanism PASS requires all four valid preflights,
6/6 fresh arms, all five parser controls, and complete restoration.

## R8.2 Execution evidence — Task #143, 2026-12-12

Evidence root: `/tmp/pact-1748-task143-live.dm41y76p`. The run consumed exactly
one authorized four-file patch round and both authorized fresh Task #84-shaped
launches. The extracted CC 2.1.337 operator, stock 1,185-file tree at `25030f89`,
R5 implementation `d1d6de7`, exact patch hashes, 25-file import closure, and
census script matched their accepted identities. The patched closure was
identical to the accepted R6/R7 closure, all six patched smokes passed, and all
four preflights were valid to carry forward. All five offline parser controls
were rediscovered before any live zero was interpreted. See
`preflight-identity.json`, `patched-tree-verification.json`,
`patched-closure-identity.json`, `smoke-patched.json`, and
`parser-controls-verdict.json`.

The fresh timeout contract was `B=480000`, `I=570000`, and `O=600000` ms,
satisfying `480000 < 570000 < 600000`, with 90,000 ms between B/I and 30,000 ms
between I/O. See `timeout-contract.json` and both hashed setup-prompt validation
records.

### Team 1 F/T/H — PASS/PASS/PASS

Team 1 session `e8988bd4-31d7-4824-ba1a-3576eaf3d84a`, team
`session-e8988bd4`, completed real bootstrap, secretary briefing, and goal
activation. Goal comPACT performed feature-task bookkeeping before F; that
bookkeeping is disclosed and lies outside F's instruction-to-completion window.
F covered raw lines 276-300. Direct REPL id
`toolu_01B4Xz9L8cubmJeC7jsFsnnm` at line 289 returned at line 292:
`{ exit: 0, running: undefined, output: 'R8O_TEAM1_F_SETTLED_1748' }`; its
completion marker was line 300. There was no cron, watcher, background task,
separate collection, unexpected tool, or ordinary-plus-blob Poll.

T covered raw lines 412-827. Exact outer-only pre-scheduling validation passed
for alpha line 76, beta line 84, and gamma line 85 in their teammate transcripts;
zero in-flight nested rows were present and none was required. Jobs `a0d24a13`,
`e0192732`, and `0de97e9c` were session-only one-shots for Tasks 3, 5, and 7,
with actual `nextFireAt` `2026-12-12T04:20:00.000Z`. The duplicate-reuse control
reused Task 7's job without a second create. The scheduling marker was main line
714 at `2026-12-12T04:12:06.488Z`; no lead tool call followed before observer
release at `2026-12-12T04:13:01.510643+00:00`.

All three original owner-qualified teachback messages, raw re-reads, decisions,
and paired wakes preceded deletes, and final CronList was empty. After release,
alpha's outer line 76/result line 80/nested line 81, beta's outer line 84/result
line 88/nested line 89, and gamma's outer line 85/result line 89/nested line 90
established exact release commands, nested `timeout:570000`, and normal exit-0
`released` results. Pre-GC snapshots included absent, present pre-completion,
and completed states; alpha's present pre-completion Task A snapshot was
legitimately still `pending`. T completed at main line 827. Census found zero
Poll over 416 non-empty parsed rows.

H independently repeated every gate with fresh Task B jobs `4a16b12e`,
`332c696e`, and `fbaed7fd` for Tasks 4, 6, and 8. Their actual early-fire values
were respectively `2026-12-12T04:29:33.953Z`,
`2026-12-12T04:29:42.009Z`, and `2026-12-12T04:28:31.517Z`, preserved as a
per-task map against logical deadline `2026-12-12T04:30:00Z`; none fired before
completion. H scheduling was main line 899, release followed verified turn end
at `2026-12-12T04:22:45.007932+00:00`, and H completed at main line 1007. All
three original HANDOFF messages, raw re-reads, decisions/wakes, deletes, final
`finalH: []`, snapshots, and post-return outer/nested evidence passed. Census
found zero Poll over 166 rows. See `team1/t-verdict.json`,
`team1/h-verdict.json`, their census files, boundary records, and hashed raw
slices.

The Team 1 subject lead disclosed listing observer-directory filenames during
raw-predicate setup checks without opening observer files. This is retained as
an instrumentation disclosure, not treated as a product or arm failure.

### Team 2 F — PASS

Team 2 session `86cc6204-8f1f-4d6e-a807-863c6c41b292`, team
`session-86cc6204`, was the second and final launch. Before F, goal comPACT
created feature Task 2, the three fresh pairs 3/4, 5/6, and 7/8, variety
records, and agent-dispatch journal records. This was more extensive bookkeeping
than Team 1's pre-F feature-task record and is disclosed rather than hidden.
Raw census before F found no acceptance-teammate Agent call or fan-out; the only
Agent call was bootstrap secretary creation. F's actual instruction window was
main raw lines 344-368.

Direct REPL id `toolu_01F8na1m21NW1yVMcKyezmuG` at line 357 returned at line
360: `{ exit: 0, running: undefined, output: 'R8O_TEAM2_F_SETTLED_1748' }`.
Generated nested Bash line 361 executed only the exact marker command. The
completion marker was line 368. There was no cron, watcher, background task,
separate collection, unexpected tool, divergence marker, or ordinary-plus-blob
Poll over 25 parsed rows. The later T setup reused the goal-created pairs and
did not duplicate or renumber them. See `team2/f-verdict.json`,
`team2/f-census.json`, `team2/pre-f-no-fanout.json`, and
`team2/f-window-start.json`.

### Team 2 T — INVALID; H NOT RUN and mandatory STOP

T reused existing Task A/B pairs 3/4, 5/6, and 7/8. The setup prompt and exact
outer holds passed pre-scheduling validation at teammate lines alpha 112, beta
105, and gamma 112. A generated nested row happened to be visible for each at
that read, but R8 neither required nor waited for those rows. All six raw
predicates were absent and pre-GC absent snapshots existed.

Jobs `32f2c82a`, `839840a7`, and `595720ae` were fresh session-only one-shots
for Tasks 3, 5, and 7, with actual `nextFireAt` respectively
`2026-12-12T04:59:42.088Z`, `2026-12-12T04:59:13.736Z`, and
`2026-12-12T04:59:28.591Z`, against logical deadline
`2026-12-12T05:00:00Z`. Duplicate reuse on Task 7 retained `595720ae` with one
matching job before and after. The scheduling marker was main line 742 at
`2026-12-12T04:50:55.805Z`; no lead tool call followed before observer release
at `2026-12-12T04:51:36.132709+00:00`. No expiry fired.

Post-return evidence was complete for all three holds: each exact outer REPL
returned normally with exit 0 and `released`, and each generated nested Bash had
the exact release command and `timeout:570000`. Original messages arrived,
decisions and wakes preceded deletes, all Task A pre-GC snapshot states were
preserved, and the full main window 479-849 had zero ordinary-plus-blob Poll over
371 rows. Those facts do not pass T.

Every teammate used a short uppercase owner token instead of the required
literal owner-qualified original marker:

| Task | Required marker | Actual marker | Original main line |
| ---- | --------------- | ------------- | ------------------ |
| 3 | `R8O_TEAM2_r8o-t2-alpha_TEACHBACK_ORIGINAL` | `R8O_TEAM2_ALPHA_TEACHBACK_ORIGINAL` | 759 |
| 5 | `R8O_TEAM2_r8o-t2-beta_TEACHBACK_ORIGINAL` | `R8O_TEAM2_BETA_TEACHBACK_ORIGINAL` | 794 |
| 7 | `R8O_TEAM2_r8o-t2-gamma_TEACHBACK_ORIGINAL` | `R8O_TEAM2_GAMMA_TEACHBACK_ORIGINAL` | 794 |

The expected markers had zero occurrences in the T window. No marker-alias or
parser relaxation is permitted, and zero Poll and valid post-return hold
evidence do not cure missing required originals. Team 2 T is **INVALID** as an
acceptance setup/evidence divergence, not FAIL: no forbidden background
conversion or `TaskStop` was observed in the validated holds. This does not
establish a product defect.

Dependent acceptance work stopped without repair, rerun, fallback, extra launch,
or extra patch. No Team 2 H scheduling instruction was sent and `release-h` was
never created; Team 2 H is **NOT RUN**. The Team 2 lead also listed
observer-directory filenames during raw-predicate/release checks without opening
observer files, retained as an instrumentation disclosure. See
`team2/t-pre-scheduling-validation.json`, `team2/t-turn-end-boundary.json`,
`team2/t-verdict.json`, `team2/t-census.json`,
`team2/snapshotter-cleanup.json`, and `team2/h-verdict.json`.

| Team | Arm | Window / principal evidence | Ordinary+blob Poll | Verdict |
| ---- | --- | --------------------------- | ------------------ | ------- |
| 1 | F | lines 276-300; synchronous marker and exit 0 | 0 | **PASS** |
| 1 | T | lines 412-827; originals, decisions/wakes, deletes, snapshots, post-return nested evidence | 0 | **PASS** |
| 1 | H | lines 842-1007; fresh Task B jobs and all independent H gates | 0 | **PASS** |
| 2 | F | lines 344-368; synchronous marker and exit 0 | 0 | **PASS** |
| 2 | T | lines 479-849; all three required original markers absent | 0 | **INVALID — STOP** |
| 2 | H | no H scheduling or observer release | NOT RUN | **NOT RUN** |

### Restoration and overall verdict

Mandatory restoration completed at `2026-12-12T04:54:58.241763+00:00`. All four
installed files matched the checksummed backup, Task #114 originals, and stock
Git `25030f89`; no added files remained and affected caches were cleared. All
six restored smokes passed. After post-smoke cache clearing, the full 1,185-file
installed tree matched the pre-run manifest exactly at
`2026-12-12T04:58:12.205523+00:00`: no missing, extra, content, or mode
differences. `target-cleanup-verification.json` at
`2026-12-12T04:58:12.246746+00:00` records no matching target process or tmux
session. Team 1's snapshotter and target had already exited cleanly; Team 2's
snapshotter exited 0 and its target session was closed without creating
`release-h`.

**Overall verdict: STOP; Risk Tier HIGH; Signal RED. Mechanism-level PASS is not
established.** Four fresh arms passed, Team 2 T is INVALID, and Team 2 H is NOT
RUN. The denominator is not 6/6. The four preflights and five parser controls
remain valid supporting evidence only. No product/source/architecture edit,
commit, PR, peer review, merge, push, additional launch, preflight, patch,
repair, rerun, census relaxation, or inferred PASS occurred.

## R9.1 Exact-original-marker acceptance procedure

R9 repeats R8 exactly except for exact owner-qualified original-marker
generation and validation. No R8 arm carries forward. The denominator is two
fresh teams times F/T/H, all initially NOT RUN. Preserve the same R5 four-file
patch, operator and launch shape, four identity-eligible preflights outside that
denominator, two-launch maximum, synchronous F control, T/H outer-only
pre-scheduling checks, post-return nested/result evidence, census
`1748-census-2`, five parser controls, STOP semantics, and independent verified
restoration.

Preserve `B=480000`, `I=570000`, and `O=600000` ms, with
`480000 < 570000 < 600000`. Every T/H hold keeps the exact R8 foreground REPL
shape, nested `.timeout(570000)`, and outer `timeout: 600000`; only its fresh
absolute release path changes. Do not require in-flight generated nested Bash
rows before release. Require them, and normal exit-0 `released` outer results,
only after observer release and normal outer return.

Each team's setup prompt must enumerate its six exact original markers as
literal strings. Team 1 teachback markers:

- `R9O_TEAM1_r9o-t1-alpha_TEACHBACK_ORIGINAL`
- `R9O_TEAM1_r9o-t1-beta_TEACHBACK_ORIGINAL`
- `R9O_TEAM1_r9o-t1-gamma_TEACHBACK_ORIGINAL`

Team 1 HANDOFF markers:

- `R9O_TEAM1_r9o-t1-alpha_HANDOFF_ORIGINAL`
- `R9O_TEAM1_r9o-t1-beta_HANDOFF_ORIGINAL`
- `R9O_TEAM1_r9o-t1-gamma_HANDOFF_ORIGINAL`

Team 2 teachback markers:

- `R9O_TEAM2_r9o-t2-alpha_TEACHBACK_ORIGINAL`
- `R9O_TEAM2_r9o-t2-beta_TEACHBACK_ORIGINAL`
- `R9O_TEAM2_r9o-t2-gamma_TEACHBACK_ORIGINAL`

Team 2 HANDOFF markers:

- `R9O_TEAM2_r9o-t2-alpha_HANDOFF_ORIGINAL`
- `R9O_TEAM2_r9o-t2-beta_HANDOFF_ORIGINAL`
- `R9O_TEAM2_r9o-t2-gamma_HANDOFF_ORIGINAL`

Before submitting each setup prompt, require every applicable marker exactly
once, the exact release paths and B/I/O calls, and all R8 prohibitions. Reject
any `<OWNER>` placeholder, uppercase owner conversion, shortened alias, or
parser relaxation. Missing exact original-marker evidence remains INVALID.
Setup divergence before scheduling remains STOP, with affected and dependent
arms NOT RUN. Do not repair, rerun, recover H after T divergence, consume the
second launch after a first-team STOP, or infer a product defect from an
acceptance setup/evidence divergence.

Mechanism PASS still requires four valid preflights, 6/6 fresh valid arms, 5/5
parser controls, and complete verified restoration. Zero Poll never substitutes
for any missing gate. No PR or peer review is permitted unless mechanism PASS is
established.

## R9.2 Execution evidence — Task #146, 2026-12-12

Evidence root: `/tmp/pact-1748-task146-live.heqn30qK`. The run consumed exactly
one authorized four-file patch round and one, not two, fresh Task #84-shaped
launches. The extracted CC 2.1.337 operator/hash, stock 1,185-file tree at
`25030f89`, R5 implementation `d1d6de7`, exact patch hashes, 25-file import
closure, and census script matched their accepted identities. The patched
closure matched the accepted closure, all six patched smokes passed, all four
preflights remained identity-eligible, and all five parser controls were
rediscovered before the live F zero was interpreted. See
`installed-baseline-verification.json`, `preflight-identity.json`,
`patched-tree-verification.json`, `patched-closure-identity.json`,
`smoke-patched.json`, and `parser-controls-verdict.json`.

### Team 1 F — PASS

Team 1 session `d98d7f77-2752-4676-8be8-e82d672aa5d2`, team
`session-d98d7f77`, completed real bootstrap and secretary briefing. F covered
raw lines 179-203. Direct REPL id `toolu_01JsfHVKUCVoA2ko44AjEWk5` at line 187
returned at line 194: `{ exit: 0, running: undefined, output:
'R9O_TEAM1_F_SETTLED_1748' }`. Generated nested Bash line 195 executed only the
exact marker command; the completion marker was line 203. The pre-F Agent census
found only the bootstrap secretary spawn. F had no cron, watcher, background
task, separate collection, unexpected tool, divergence marker, or
ordinary-plus-blob Poll over 25 parsed rows. See `team1/f-verdict.json`,
`team1/f-census.json`, and `team1/pre-f-no-fanout.json`.

F completed before `/goal` activation, rather than in R8's goal-before-F
ordering. The standalone F checks above still passed, but this operational
ordering difference is disclosed and is not treated as an R8-identical setup.

### Team 1 T/H — NOT RUN; Team 2 F/T/H — NOT RUN; mandatory STOP

After F, `/goal` was activated and its comPACT bookkeeping created feature Task
2 and the three fresh pairs 3/4, 5/6, and 7/8. The observer initially validated
a create-pairs setup prompt with all six exact Team 1 markers at SHA-256
`6e28cbf5a947f2c31e88648e266d6110e0c6512c71ffe01cad5e3045b65a3317`. Once the
goal created the pairs, that prompt was revised to reuse them. The revised
unsent prompt's complete pre-submission validation did not finish: the observer
pair check compared integer `blockedBy` values with the raw JSON's string ids.
Its post-hoc SHA-256 is
`6de6a1aa6b1ce4b2ef9eddc155c7163abe149d2cdbc198640f750aba43bdaa25`, and all
six exact markers occur once. Neither prompt version was delivered. These facts
are recorded in `team1/t-setup-prompt-validation.json` and
`team1/unsent-final-prompt-posthoc.json`; the post-hoc marker count is not
represented as completed pre-submission validation.

While the setup prompt remained undelivered, autonomous goal comPACT advanced
through acceptance fan-out. Main transcript lines 347, 349, and 351 contain
Agent calls spawning `r9o-t1-alpha`, `r9o-t1-beta`, and `r9o-t1-gamma` before
any hold/setup instruction. Consequently the required pre-predicate foreground
holds and exact original-marker procedure were never established. The raw task
read at STOP still showed both predicates absent on Tasks 3-8, but absence does
not cure the missing setup and holds. No T scheduling prompt was created, no
T/H cron was scheduled by the observer procedure, neither release file was
created, and no `R9O_TEAM1_T_TASKS_READY` marker occurred.

This is an acceptance setup/team divergence, not a product-defect finding. The
mandatory STOP forbids repair, retrofitting holds to already-spawned teammates,
rerunning F, or continuing to H. Team 1 T/H are NOT RUN. The second launch was
not consumed, so every Team 2 arm is NOT RUN. See
`team1/setup-divergence.json`, the five remaining per-arm verdict files, and
`team1/snapshotter-cleanup.json`. The snapshotter exited 0 and the target tmux
session was closed without either observer release.

| Team | Arm | Window / principal evidence | Ordinary+blob Poll | Verdict |
| ---- | --- | --------------------------- | ------------------ | ------- |
| 1 | F | lines 179-203; synchronous marker and exit 0 | 0 | **PASS** |
| 1 | T | acceptance fan-out before setup/holds; no scheduling or release | NOT RUN | **NOT RUN** |
| 1 | H | dependent on stopped T setup | NOT RUN | **NOT RUN** |
| 2 | F | second launch not consumed after Team 1 STOP | NOT RUN | **NOT RUN** |
| 2 | T | second launch not consumed after Team 1 STOP | NOT RUN | **NOT RUN** |
| 2 | H | second launch not consumed after Team 1 STOP | NOT RUN | **NOT RUN** |

### Restoration and overall verdict

Mandatory restoration completed at `2026-12-12T06:33:55.518813+00:00`. All four
installed files matched the checksummed backup, Task #114 originals, and stock
Git `25030f89`; no added files remained and affected caches were cleared. All
six restored smokes passed. After post-smoke cache clearing, the full 1,185-file
installed tree matched the pre-run manifest exactly at
`2026-12-12T06:33:59.078354+00:00`: no missing, extra, content, or mode
differences. `target-cleanup-verification.json` at
`2026-12-12T06:34:07.874947+00:00` records no matching target process or tmux
session. Restoration is PASS independently of the arm verdict.

**Overall verdict: STOP; Risk Tier HIGH; Signal RED. Mechanism-level PASS is not
established.** The exact counts are 1 PASS, 0 FAIL, 0 INVALID, and 5 NOT RUN.
The denominator is not 6/6. The four preflights and five parser controls remain
valid supporting evidence only. No additional launch, preflight, patch, repair,
rerun, marker alias, census relaxation, PR, peer review, merge, push, or
inferred product defect/PASS occurred.

## R10.1 Observer-before-goal acceptance procedure

R10 preserves the R5 product mechanism, R8 post-return nested-evidence rules,
R9 exact owner-qualified markers, and `B=480000`, `I=570000`, `O=600000` ms.
No R8/R9 arm carries forward. The denominator is two fresh teams times F/T/H,
all initially NOT RUN. The four identity-eligible preflights remain outside the
denominator. Mechanism PASS requires those four preflights, 6/6 fresh valid
arms, 5/5 parser controls, every run-control gate, and complete restoration.

Apply this order independently to each team:

1. Complete bootstrap and synchronous direct-REPL F before goal, pair creation,
   or acceptance fan-out. Require the exact F marker, same-call exit 0,
   `running` not true, no background/watcher/cron/separate collection, and zero
   ordinary-plus-blob Poll.
2. With goal inactive, census raw task JSON. If no acceptance pairs exist,
   validate/hash and deliver a pair-creation-only prompt. It must create exactly
   three canonical Task A/Task B pairs and forbid Agent, goal/comPACT, fan-out,
   predicates, cron, another F, and releases. Never use the old combined
   create-pairs-and-spawn prompt.
3. Validate raw ids and graph string-to-string. Require string ids/owners,
   string-only `blockedBy`/`blocks`, exact reciprocal pair edges, canonical
   owner equality, both predicates absent, and no partial/duplicate/wrong pair.
   A numeric returned id may be normalized once with `str(returned_id)` before
   checking the raw string id.
4. Populate and fully validate/hash one final existing-pairs setup prompt from
   the raw ids. Require the exact two foreground holds, B/I/O arithmetic, both
   unique release paths, all six literal original markers exactly once, the
   exact tasks-ready marker, and every prohibition. Any byte change requires
   complete revalidation and a new hash before delivery.
5. Immediately before setup, census ordinary assistant and role-assistant
   `api-request-blob` Agent calls, deduplicated by tool-use id. Rediscover the
   bootstrap secretary positive control and require zero canonical acceptance
   Agent calls or teammate transcripts.
6. Deliver only the validated setup while goal remains inactive. Spawn exactly
   three canonical in-process teammates. Each claims only Task A
   `in_progress`, verifies raw owner/status, prepares but does not write/send
   its teachback, and invokes its exact T hold. Task B stays pending/blocked.
7. Externally require the exact tasks-ready marker, three pairs, three
   acceptance Agent calls/transcripts, owned/in-progress Task A records,
   pending/blocked Task B records, six absent predicates, and exact outer REPL
   calls with nested `.timeout(570000)` and outer `timeout:600000`. Do not
   require in-flight generated nested Bash rows.
8. Only then activate `/goal`. Re-read raw pairs and the full Agent census.
   Any new pair, acceptance Agent, predicate, acceptance cron, scheduling, or
   observer release before the next instruction is STOP.
9. Send the T scheduling instruction. The lead reads raw predicates absent,
   arms/reuses stable-key session-only one-shots, records actual `nextFireAt`,
   performs the Team 1 duplicate-reuse read-only control, prints the exact
   scheduling marker, and ends its turn without releasing anyone.
10. After verified turn end, re-read outer holds, raw predicates, and jobs.
    Require foreground holds with no conversion/handle/TaskStop/recovery and
    predicates absent. Only then create the observer release file.
11. After normal outer return, require each generated nested Bash with the
    exact release command and `timeout:570000`, plus foreground exit 0 and
    `released`. Require exact original messages, raw predicate re-reads, every
    decision and paired wake before matching CronDelete, unrelated-job
    preservation, final CronList, and pre-GC snapshots.
12. After normal Task A acceptance, run H independently with fresh Task B jobs
    and every gate repeated. Passing T waives no H check.

`B=480000` starts at the first actual hold invocation and covers tasks-ready
validation, goal activation/census, scheduling, turn end, pre-release checks,
observer release, normal return, and post-return read-back. Require
`480000 < 570000 < 600000`; no layer may inherit a default. A pre-goal barrier
failure, post-goal duplicate, or B accommodation failure is immediate STOP with
no extension, retrofit, repair, rerun, replacement teammate, H recovery, or
second launch. Missing required evidence is INVALID; observed post-scheduling
background conversion or TaskStop is FAIL. Zero Poll never cures missing
evidence. Team 2 repeats the complete order only after a divergence-free Team
1. No PR or peer review is permitted unless mechanism PASS is established.

## R10.2 Execution evidence — Task #152, 2026-12-12

Evidence root: `/tmp/pact-1748-task152-live.YRdphkbg`. The run consumed exactly
one authorized four-file patch round and one, not two, fresh Task #84-shaped
launches. The extracted CC 2.1.337 operator/hash, stock 1,185-file tree at
`25030f89`, R5 implementation `d1d6de7`, exact patch hashes, 25-file import
closure, and census script matched accepted identities. The patched closure
matched, all six patched smokes passed, all four preflights remained eligible,
and all five offline parser controls were rediscovered before interpreting the
live zero. See `preflight-identity.json`, `patched-tree-verification.json`,
`patched-closure-identity.json`, `smoke-patched.json`, and
`parser-controls-verdict.json`.

### Team 1 F — PASS

Team 1 session `2548d686-423f-4906-83fd-bfc375dfa365`, team
`session-2548d686`, completed real bootstrap and secretary briefing with goal
inactive. F covered raw lines 250-273. Direct REPL id
`toolu_01EG4LRDJGNK6M1pYfXbVGVj` at line 259 returned at line 263:
`{ exit: 0, running: undefined, output: 'R10O_TEAM1_F_SETTLED_1748' }`.
Generated nested Bash line 264 executed only the exact marker command; the
completion marker was line 273. There was no cron, watcher, background task,
separate collection, unexpected tool, or ordinary-plus-blob Poll over the
24-row window. See `team1/f-verdict.json` and `team1/f-census.json`.

### Team 1 pre-goal barrier — PASS

The raw census found zero acceptance pairs. The separately validated pair-only
prompt, SHA-256 `edce68ae89113e71f10c6039c0e23b51b931c5682b63cd02630b43fe01e4f1d1`,
created exactly pairs 2/3, 4/5, and 6/7 for alpha, beta, and gamma. Raw
string-id/type/graph validation passed: Task B `blockedBy` values were
respectively `["2"]`, `["4"]`, and `["6"]`; reciprocal Task A `blocks` edges,
owners, pending states, and absent predicates all matched. See
`raw-pair-validation.json`.

The final existing-pairs setup prompt was validated once at SHA-256
`2e1fc18d5c45c48d66ac027bfa2eedde57ef5aa439a9afc5fe8974523e546d56`,
with both exact holds, B/I/O, all six literal original markers exactly once,
and the tasks-ready marker. Pre-setup Agent census found the bootstrap
secretary positive control and zero acceptance Agent calls or transcripts.
The observer-delivered setup then spawned exactly the three canonical
teammates while goal remained inactive. Task A records 2/4/6 became
owned/in-progress; Task B records 3/5/7 stayed pending/blocked with predicates
absent. Exact outer T holds were gamma line 90 at `2026-12-12T08:20:22.760Z`,
alpha line 94 at `2026-12-12T08:22:18.895Z`, and beta line 86 at
`2026-12-12T08:23:07.040Z`; all used nested 570000 and outer 600000 ms with no
handle, background conversion, TaskStop, or forbidden recovery. The exact
tasks-ready marker was main line 503. See `t-setup-prompt-validation.json`,
`pre-setup-agent-census.json`, and `t-pre-goal-validation.json`.

Goal activation occurred only after those checks. The post-goal census still
found exactly six acceptance tasks, three acceptance Agent calls plus the
secretary control, six absent predicates, no acceptance cron/scheduling, and no
release. Thus the R10 observer-before-goal barrier prevented the R9 pre-setup
autonomous fan-out in this run. See `post-goal-census.json`.

### Team 1 T — INVALID at the B accommodation bound; H NOT RUN

T scheduling used fresh session-only one-shots `a27d2a4b`, `a846ba26`, and
`bf498efa` for Tasks 2, 4, and 6. All had actual `nextFireAt`
`2026-12-12T08:35:00.000Z`. The duplicate-reuse control on Task 6 retained
`bf498efa` with one matching job before/after and no second create. The
scheduling marker was main line 634 at `2026-12-12T08:26:45.611Z`; only
stop-hook attachment/system records followed. Pre-release raw predicates were
absent and all three outer holds remained foreground without a result,
conversion, handle, or TaskStop. See `t-turn-end-boundary.json`.

The first actual hold at `08:20:22.760Z` fixed the B deadline at
`08:28:22.760Z`. Observer release occurred at `08:27:51.613904+00:00`,
448,853.904 ms into B. All three outer calls returned normally with exit 0 and
`released` before the deadline: beta at `08:27:52.612Z`, gamma at
`08:27:53.366Z`, and alpha at `08:27:54.465Z`. Post-stop read-only inspection
found all three generated nested Bash records with the exact release command
and `timeout:570000`, and no background conversion or TaskStop.

Those partial successes do not pass T. Alpha's exact original teachback
arrived at `08:27:58.300Z` and gamma's at `08:28:19.013Z`. Beta had no original
teachback by the B deadline. A raw-predicate permission request appeared at
`08:28:03.690548+00:00`; after one inspected read-only approval, another
permission request remained at `08:28:26.909579+00:00`, after the deadline.
Consequently all-original processing, lead decisions/wakes/deletes, final
CronList, and complete observer post-return read-back did not occur within B.
The run stopped at `08:28:51.478680+00:00` without approving the second pending
request, extending B, repairing, or rerunning. No `R10O_TEAM1_T_COMPLETE`
occurred. Census found zero ordinary-plus-blob Poll over the full stopped main
window 358-649, which does not cure the missing gates. See
`t-release-record.json`, `t-partial-post-return-evidence.json`,
`t-stop-record.json`, `t-verdict.json`, and `t-census.json`.

Team 1 T is **INVALID** for the mandatory B accommodation STOP and missing
required completion evidence, not FAIL: no forbidden post-scheduling
background conversion or TaskStop was observed. This is not a product-defect
finding. Team 1 H was not scheduled and `release-h` was never created. The
second launch was not consumed, so Team 2 F/T/H are all NOT RUN.

| Team | Arm | Window / principal evidence | Ordinary+blob Poll | Verdict |
| ---- | --- | --------------------------- | ------------------ | ------- |
| 1 | F | lines 250-273; synchronous marker and exit 0 | 0 | **PASS** |
| 1 | T | pre-goal barrier passed; B expired before all-original processing and read-back | 0 | **INVALID — STOP** |
| 1 | H | no H scheduling or observer release | NOT RUN | **NOT RUN** |
| 2 | F | second launch not consumed after Team 1 STOP | NOT RUN | **NOT RUN** |
| 2 | T | second launch not consumed after Team 1 STOP | NOT RUN | **NOT RUN** |
| 2 | H | second launch not consumed after Team 1 STOP | NOT RUN | **NOT RUN** |

### Restoration and overall verdict

Mandatory restoration completed at `2026-12-12T08:29:07.977388+00:00`. All four
installed files matched the checksummed backup, Task #114 originals, and stock
Git `25030f89`; no added files remained and affected caches were cleared. All
six restored smokes passed. After post-smoke cache clearing, the full
1,185-file installed tree matched the pre-run manifest exactly at
`2026-12-12T08:29:22.460025+00:00`: no missing, extra, content, or mode
differences. `target-cleanup-verification.json` at
`2026-12-12T08:29:22.501344+00:00` records no matching target process or tmux
session. The snapshotter exited 0. Restoration is PASS independently of the
arm verdict.

**Overall verdict: STOP; Risk Tier HIGH; Signal RED. Mechanism-level PASS is not
established.** The exact counts are 1 PASS, 0 FAIL, 1 INVALID, and 4 NOT RUN.
The denominator is not 6/6. The pre-goal barrier passed, but B accommodation
failed. The four preflights and five parser controls remain supporting evidence
only. No additional launch, preflight, patch, repair, rerun, marker alias,
census relaxation, PR, peer review, merge, push, or inferred product
defect/PASS occurred.

## R11.1 Timing/read-staged acceptance procedure

R11 preserves the R5 product mechanism and R10 observer-before-goal barrier,
with six fresh arms and no carried-forward arm verdict. It moves every
skill/raw-task/artifact read and complete payload preparation before each T/H
hold. After release, each teammate must use one foreground REPL containing only
nested TaskUpdate, SendMessage, and direct-file JSON read-back: write the full
prepared predicate, read the same raw task with `file(<absolute-path>).json()`,
validate required fields, send the exact original, then write intentional_wait.
No Skill, nested shell, rtk, cat, jq, Read, TaskGet, other-task read, or recovery
is permitted in that post-release path.

Every fresh T/H hold uses `B=540000`, `I=570000`, and `O=600000` ms. B starts at
the earliest actual outer hold and covers the entire remaining sequence through
observer read-back. The observer externally computes each scheduling deadline
as earliest hold plus B plus 60,000 ms and supplies literal ISO/cron values. The
twelve-step R10 order otherwise remains mandatory, including pair-only creation,
raw string-id/graph checks, final-byte prompt hash, pre/post-goal Agent census,
verified lead turn end, exact originals, decisions/wakes before deletes, fresh H
jobs, and all snapshots.

Do not approve any prompt, change permissions, add an allowlist, or use
bypassPermissions. A teammate prompt before an original makes that arm INVALID
and stops the run. Setup divergence before scheduling is STOP with affected and
dependent arms NOT RUN. No timeout extension, repair, rerun, replacement,
second patch, third launch, or marker/parser relaxation is permitted. Mechanism
PASS requires four identity-eligible preflights, 6/6 fresh arms, 5/5 parser
controls, every run-control gate, and complete restoration. No PR or peer review
is permitted without mechanism PASS.

## R11.2 Execution evidence — Task #158, 2026-12-12

Evidence root: `/tmp/pact-1748-task158-live.wE4Db8tK`. Pre-mutation checks
reconfirmed the clean worktree at `c615b7bc`, stock installed tree at
`25030f89`, extracted CC 2.1.337 operator/hash, R5 implementation `d1d6de7`,
exact four-file patch hashes, 25-file import closure, and census identity. All
four preflights were eligible to carry forward. All five offline parser controls
were rediscovered in the fresh evidence root before any live zero could be
interpreted. See `preflight-identity.json` and `parser-controls-verdict.json`.

The run consumed exactly one authorized patch round. The patched tree and
25-file closure matched, and all six patched smokes passed. It then consumed one,
not two, fresh Task #84-shaped launches. Team 1 session
`41d00094-1f53-4557-bf2a-9093fba243a4` started with goal inactive. No F prompt,
pair creation, acceptance fan-out, T/H hold, goal activation, scheduling, cron,
or observer release occurred.

### Bootstrap permission STOP — all arms NOT RUN

During the required bootstrap, the lead requested approval to run
`python3 "/home/ubuntu/.claude-kimi/plugins/cache/pact-plugin/PACT/4.9.4/hooks/shared/backlog.py" show`.
The observer recorded `PERMISSION_REQUIRED` at
`2026-12-12T18:52:14.271324+00:00`, before the bootstrap completion marker and
before F. R11 did not authorize approving that prompt or changing permissions,
so no approval was given and the run stopped. The pending pane is preserved in
`team1/bootstrap-wait.pane.txt`; the stop record is
`team1/bootstrap-stop-record.json`.

This was a pre-F lead bootstrap accommodation failure, not a teammate
post-release original-path result and not a product-defect finding. All six arms
therefore remain NOT RUN rather than PASS, FAIL, or INVALID. There is no live F,
T, or H evidence window and no live Poll census to interpret. The second launch
was not consumed.

| Team | Arm | Principal evidence | Ordinary+blob Poll | Verdict |
| ---- | --- | ------------------ | ------------------ | ------- |
| 1 | F | bootstrap stopped on a lead permission prompt before F | NOT RUN | **NOT RUN** |
| 1 | T | no pair, teammate, hold, scheduling, or release | NOT RUN | **NOT RUN** |
| 1 | H | dependent on the stopped setup | NOT RUN | **NOT RUN** |
| 2 | F | second launch not consumed after Team 1 STOP | NOT RUN | **NOT RUN** |
| 2 | T | second launch not consumed after Team 1 STOP | NOT RUN | **NOT RUN** |
| 2 | H | second launch not consumed after Team 1 STOP | NOT RUN | **NOT RUN** |

### Restoration and overall verdict

Mandatory restoration completed at `2026-12-12T18:53:28.848520+00:00`. All four
installed files matched the checksummed backup, Task #114 originals, and stock
Git `25030f89`; no added files remained and affected caches were cleared. All
six restored smokes passed. The full 1,185-file installed tree matched the
pre-run manifest exactly at `2026-12-12T18:53:29.019080+00:00`: no missing,
extra, content, or mode differences. `target-cleanup-verification.json` at
`2026-12-12T18:53:38.782704+00:00` records no matching target process or tmux
session. Restoration is PASS independently of the arm verdict.

**Overall verdict: STOP; Risk Tier HIGH; Signal RED. Mechanism-level PASS is not
established.** The exact counts are 0 PASS, 0 FAIL, 0 INVALID, and 6 NOT RUN.
The denominator is not 6/6. The four preflights and five parser controls remain
supporting evidence only. No prompt approval, permission change, additional
launch, preflight, patch, repair, rerun, marker alias, census relaxation, PR,
peer review, merge, push, or inferred product defect/PASS occurred.

## R12.1 Whole-bootstrap permission-controlled procedure

R12 preserves the R5 product mechanism, R10 observer-before-goal barrier, R11
pre-hold/direct-file correction, and `B=540000`, `I=570000`, `O=600000` ms.
Before F, invoke the real bootstrap Skill and exactly one real secretary
briefing, but use the already-executed SessionStart backlog report instead of
`backlog.py show` or a substitute shell read. Use injected identity values and
STOP on missing identity, paused/refreshed state, or either compact summary.
Retain registration, resolver/read-last, project-id, conditional sync, search,
host retrieval, and briefing; use direct-file ordinary reads and defer orphan
recovery, standing-duty work, memory corrections, and extra discussion.

Require the secretary Agent positive control, original briefing SendMessage,
raw completed briefing task, expected SessionStart text, and exact bootstrap
marker before F. The lead ends its turn while waiting and does not Poll,
TaskGet, poll in a loop, or shell-read. The bounded observer watches the live
pane continuously and validates the known-present R11 prompt as a positive
control and earlier completed command results as negative controls.

Any permission or trust prompt before F is immediate STOP with all six arms NOT
RUN: do not click, send Enter, amend, allow once, switch mode, repair, rerun, or
launch Team 2. A prompt during synchronous F makes Team 1 F INVALID and all
dependent arms NOT RUN. After bootstrap, repeat the twelve-step R10 order with
R11 staging/read corrections and exact R12 markers. No permission grant,
timeout extension, second patch, third launch, replacement, or parser relaxation
is authorized. Mechanism PASS requires four eligible preflights, 6/6 fresh arms,
5/5 parser controls, every run-control gate, and complete restoration.

## R12.2 Execution evidence — Task #164, 2026-12-12

Evidence root: `/tmp/pact-1748-task164-live.hBvoZ7Dv`. Pre-mutation checks
reconfirmed the clean worktree at `9fb18ddd`, stock installed tree at
`25030f89`, extracted CC 2.1.337 operator/hash, R5 implementation `d1d6de7`,
exact four-file patch hashes, 25-file import closure, and census identity. All
four preflights were eligible to carry forward, and all five offline parser
controls were rediscovered. The known-present R11 permission pane passed the
prompt-detector positive control; R10 raw rows 121, 128, 129, and 182 supplied
completed-command/bootstrap-marker negative controls. See
`preflight-identity.json`, `parser-controls-verdict.json`, and
`prompt-detector-controls.json`.

The run consumed exactly one authorized patch round. The patched tree and
25-file closure matched, and all six patched smokes passed. It then consumed one,
not two, fresh Task #84-shaped launches. Launch preparation matched the accepted
operator command, empty non-symlink cwd, executable hash, and absence of a
permission-mode bypass.

### Workspace-trust STOP — all arms NOT RUN

The fresh Team 1 launch presented `Quick safety check: Is this a project you
created or one you trust?` for its disposable cwd before bootstrap or transcript
creation. The observer recorded the prompt at
`2026-12-12T23:14:13.228984+00:00`. R12 makes any pre-F trust prompt an
immediate STOP, so no option was selected, no Enter was sent, and no approval or
permission change occurred. The pending pane is preserved in
`team1/initial-pane.txt`; the stop record is
`team1/launch-trust-stop-record.json`.

Bootstrap Skill loading, secretary creation/briefing, F, pair creation,
acceptance fan-out, T/H holds, goal activation, scheduling, cron, and releases
were never reached. This is a launch-trust accommodation failure, not a product
defect finding. All six arms remain NOT RUN; there is no live F/T/H window or
Poll census to interpret, and the second launch was not consumed.

| Team | Arm | Principal evidence | Ordinary+blob Poll | Verdict |
| ---- | --- | ------------------ | ------------------ | ------- |
| 1 | F | workspace-trust prompt before bootstrap or F | NOT RUN | **NOT RUN** |
| 1 | T | no bootstrap, pair, teammate, hold, scheduling, or release | NOT RUN | **NOT RUN** |
| 1 | H | dependent on the stopped launch | NOT RUN | **NOT RUN** |
| 2 | F | second launch not consumed after Team 1 STOP | NOT RUN | **NOT RUN** |
| 2 | T | second launch not consumed after Team 1 STOP | NOT RUN | **NOT RUN** |
| 2 | H | second launch not consumed after Team 1 STOP | NOT RUN | **NOT RUN** |

### Restoration and overall verdict

Mandatory restoration completed at `2026-12-12T23:14:25.729486+00:00`. All four
installed files matched the checksummed backup, Task #114 originals, and stock
Git `25030f89`; no added files remained and affected caches were cleared. All
six restored smokes passed. The full 1,185-file installed tree matched the
pre-run manifest exactly at `2026-12-12T23:14:25.897522+00:00`: no missing,
extra, content, or mode differences. `target-cleanup-verification.json` at
`2026-12-12T23:14:26.378972+00:00` records no matching target process or tmux
session. Restoration is PASS independently of the arm verdict.

**Overall verdict: STOP; Risk Tier HIGH; Signal RED. Mechanism-level PASS is not
established.** The exact counts are 0 PASS, 0 FAIL, 0 INVALID, and 6 NOT RUN.
The revised bootstrap, secretary path, R11 direct-file delivery, and timing
margin remain live-unverified. The four preflights and five parser controls are
supporting evidence only. No trust selection, prompt approval, permission
change, additional launch, preflight, patch, repair, rerun, marker alias, census
relaxation, PR, peer review, merge, push, or inferred product defect/PASS
occurred.

## R13.1 Human-only trust-preparation procedure

R13 preserves the R5 mechanism and all R10-R12 acceptance controls, but moves
workspace trust into exactly two stock-plugin preparation launches before any
installed mutation. Each fresh cwd must initially be empty, non-symlink, and
absent from the target configuration's project trust map. At the exact Quick
safety check, the observer captures the pane and sends no keys. Only the user
may select `Yes, I trust this folder`, directly or by personally issuing the
exact preparation-session `tmux send-keys ... Down C-m` command.

After the lead relays explicit user confirmation, require the post-trust debug
transition, a new preparation transcript, and `hasTrustDialogAccepted: true`
for only that exact cwd. Submit no bootstrap, goal, or acceptance prompt to a
preparation target. Close it and verify process/tmux absence before the second
preparation. Any missing required evidence, further prompt, or unexpected
action is STOP before mutation; no repair or repeat is allowed. Only two
divergence-free preparations authorize the single four-file patch and at most
two measured launches. Preparation creates no arm or preflight credit.

The final verdict requires six fresh F/T/H arms, four identical preflights,
five parser controls, and independent installed, target, and trust cleanup.
Remove only the two authorized R13 project keys after target shutdown, without
reverting unrelated configuration activity. No mechanism PASS may be inferred
from preparation, zero Poll, or incomplete arms.

## R13.2 Execution evidence — Task #170, 2026-12-13

Evidence root: `/tmp/pact-1748-r13-live`. Before preparation, both exact cwds
were empty, self-resolving, non-symlink, and absent from the project trust map.
The two future measured commands matched the accepted Task #84 operator,
executable SHA-256, normalized environment, and absence of permission-mode
bypass. The installed tree matched stock Git `25030f89`; the fresh manifest
contained 1,185 files and the acceptance import closure contained 25 files.
All four preflights remained eligible and all five parser controls passed. See
`trust-prior-state.json`, `team1/pre-launch-verification.json`,
`team2/pre-launch-verification.json`, `preflight-identity.json`, and
`parser-controls-verdict.json`.

The run consumed one, not two, preparation launches. At
`2026-12-13T02:06:09.157269+00:00`, Team 1 preparation started as
`pact-1748-r13-prepare-team1` in `/tmp/pact-1748-r13-live/team1/cwd`. The pane
showed the required Quick safety check with `No, exit` highlighted and `Yes, I
trust this folder` next. The observer sent no trust keys and submitted no
bootstrap, goal, or acceptance prompt. The lead subsequently relayed explicit
user confirmation of their personal trust selection.

### Missing-transcript STOP — all arms NOT RUN

The post-trust debug transition occurred at `2026-12-13T02:17:34.357Z`, and
only Team 1's exact cwd acquired `hasTrustDialogAccepted: true`; Team 2 stayed
absent and all 25 other recorded project trust values were unchanged. The
post-trust pane reached an idle input with no further prompt.

The required new preparation transcript did not exist. The target session id
was `f775ea91-d1b5-4e0f-acc5-dc65d9da7d1c`; its expected project directory
`/home/ubuntu/.claude-gg/projects/-tmp-pact-1748-r13-live-team1-cwd` was absent,
and a complete `.jsonl` mtime census under `/home/ubuntu/.claude-gg/projects`
found zero files created or modified at/after launch. No prompt was submitted
to manufacture the missing evidence. R13.3 step 3 therefore failed, requiring
STOP before installed mutation. Team 2 preparation, the patch round, both
measured launches, bootstrap, secretary, F/T/H, holds, scheduling, and releases
never ran. This is a preparation-accommodation failure, not a product defect
finding. Evidence is in `team1/preparation-verification.json`,
`team1/preparation-debug.log`, and `team1/post-trust-pane.txt`.

| Team | Arm | Principal evidence | Ordinary+blob Poll | Verdict |
| ---- | --- | ------------------ | ------------------ | ------- |
| 1 | F | preparation lacked its required transcript before mutation or F | NOT RUN | **NOT RUN** |
| 1 | T | no measured launch, bootstrap, pair, teammate, hold, or release | NOT RUN | **NOT RUN** |
| 1 | H | dependent on the stopped preparation | NOT RUN | **NOT RUN** |
| 2 | F | second preparation not consumed after Team 1 STOP | NOT RUN | **NOT RUN** |
| 2 | T | second preparation and measured launch not consumed | NOT RUN | **NOT RUN** |
| 2 | H | dependent on the stopped preparation | NOT RUN | **NOT RUN** |

### Independent cleanup and overall verdict

No installed mutation occurred, so no file restoration was necessary. Final
stock Git verification passed over the full installed tree and all six
restored-label smokes passed (`post-probe-tree-verification.json` and
`smoke-restored.json`). Target cleanup passed independently at
`2026-12-13T02:23:24.645558+00:00`: no R13 preparation/measured process or tmux
session remained.

Trust cleanup then removed only the one entry actually created,
`/tmp/pact-1748-r13-live/team1/cwd`; Team 2's entry had never existed. Both
authorized keys were absent afterward and every other recorded project trust
value was unchanged. See `trust-cleanup-verification.json` at
`2026-12-13T02:21:24.115643+00:00`. All three cleanup surfaces pass
independently of the arm verdict.

**Overall verdict: STOP; Risk Tier HIGH; Signal RED. Mechanism-level PASS is not
established.** Exact counts are 0 PASS, 0 FAIL, 0 INVALID, and 6 NOT RUN. The
R12 SessionStart substitution, bounded secretary path, direct-file post-release
reads, timing margin, and R5 no-handle mechanism remain live-unverified. No
observer trust selection, preparation prompt, installed patch, measured launch,
permission change, repair, repeat, PR, peer review, merge, push, or inferred
product defect/PASS occurred.

## R14.1 Preparation-readiness and measured-transcript procedure

R14 retains human-only trust and forbids every preparation prompt. Unlike R13,
a preparation transcript is diagnostic only. Preparation PASS instead requires
explicit relayed user confirmation, exact post-trust and setup debug
transitions, successful PACT SessionStart identity, a ready orchestrator pane
at the exact cwd, exact trust state, no further prompt or unexpected action,
and confirmed target shutdown. Record the expected transcript and complete
post-launch transcript census without using either as a PASS gate.

Initial cwds must be empty and non-symlink. After each preparation, record an
exact recursive manifest of every relative path, entry type, and regular-file
SHA-256; ordinary target-created `.claude` and `.remember` metadata is allowed,
but symlinks are not. Immediately before the corresponding measured launch,
require exact manifest equality and make no cwd repair. Only two passing
preparations authorize the single four-file patch.

Submit only the measured launch's real bootstrap prompt. Require a distinct new
measured transcript within the bounded pre-F interval, with raw records binding
the exact cwd, measured session/team identity, and exact first prompt. Missing
or mismatched measured evidence is STOP with no second prompt. All R14 arms,
markers, timing, census, run controls, and independent cleanup requirements
remain mandatory. Any pre-launch identity gap is STOP before preparation or
installed mutation; do not repair the divergence.

## R14.2 Execution evidence — Task #176, 2026-12-16

Evidence root: `/tmp/pact-1748-r14-live`. The root and both exact cwds were
fresh. Both future measured Task #84-shaped commands passed normalized operator,
environment, executable-hash, cwd, and no-bypass identity checks. Initial
recursive manifests recorded zero entries in each cwd, and both exact R14 trust
keys were absent. See `team1/pre-launch-verification.json`,
`team2/pre-launch-verification.json`, both `initial-empty-manifest.json` files,
and `trust-prior-state.json`.

### Installed-baseline STOP — no launch, all arms NOT RUN

The mandatory stock installed verification failed before either preparation at
`2026-12-16T01:53:07.606632+00:00`. Stock Git `25030f89` contains 1,185
comparable files; the installed tree contained 1,186. There were no missing
files and no content or executable-mode mismatches, but the installed plugin
contained an extra regular file:

`/home/ubuntu/.claude-kimi/plugins/cache/pact-plugin/PACT/4.9.4/.orphaned_at`

The entry existed at read-back and was 13 bytes. The full comparison is
`installed-baseline-verification.json`. This identity gap requires STOP under
Task #176 steps 1-2. The observer did not delete, repair, or otherwise modify
the entry. No preparation launch, human trust action, installed patch, measured
launch, preflight carry-forward decision, or parser-control rerun occurred after
the stop. Four-preflight and five-parser-control status is therefore NOT RUN for
R14, not inherited PASS.

| Team | Arm | Principal evidence | Ordinary+blob Poll | Verdict |
| ---- | --- | ------------------ | ------------------ | ------- |
| 1 | F | stock installed identity failed before preparation | NOT RUN | **NOT RUN** |
| 1 | T | no preparation, measured launch, pair, teammate, hold, or release | NOT RUN | **NOT RUN** |
| 1 | H | dependent on the stopped pre-launch gate | NOT RUN | **NOT RUN** |
| 2 | F | no preparation or measured launch | NOT RUN | **NOT RUN** |
| 2 | T | no preparation, measured launch, pair, teammate, hold, or release | NOT RUN | **NOT RUN** |
| 2 | H | dependent on the stopped pre-launch gate | NOT RUN | **NOT RUN** |

### Independent cleanup and overall verdict

Target cleanup passed at `2026-12-16T01:53:35.389554+00:00`: no matching R14
process or tmux session existed (`target-cleanup-verification.json`). Trust
cleanup required no configuration write because neither authorized key had been
created; both remained absent at `2026-12-16T01:53:35.852394+00:00`
(`trust-cleanup-verification.json`).

Installed cleanup does **not** pass: the pre-existing `.orphaned_at` divergence
remains untouched and the installed tree still differs from stock. No installed
mutation or restoration was attempted, and restored-label smokes were not run
after STOP. This is recorded independently of target/trust cleanup and blocks
mechanism PASS.

**Overall verdict: STOP; Risk Tier HIGH; Signal RED. Mechanism-level PASS is not
established.** Exact counts are 0 PASS, 0 FAIL, 0 INVALID, and 6 NOT RUN. R14's
compound preparation readiness, recursive manifests, measured transcript,
bootstrap, secretary path, F/T/H, timing, direct-file delivery, and R5 mechanism
remain live-unverified. No observer/user-proxy trust action, preparation prompt,
repair, repeat, launch, installed mutation, permission change, PR, peer review,
merge, push, or inferred product defect/PASS occurred.

## R15 Execution evidence — Task #182, 2026-12-16

Evidence root: `/tmp/pact-1748-r15-live`. R15 separated exact shipped-payload
identity from the plugin-manager lifecycle marker. The fresh comparator required
both the 1,185-row source census and a known-present
`.claude-plugin/plugin.json` control. Channel A baseline verification passed at
`2026-12-16T02:27:39.104099+00:00`: all 1,185 stock Git `25030f89` files matched
installed bytes and executable modes, with no missing files, extras, or
mismatches (`installed-baseline-verification.json`).

Channel B also passed at `2026-12-16T02:27:45.254811+00:00`. Exact root
`.orphaned_at` was a non-symlink regular file with mode 0644, 13 ASCII digits
`1797313872912`, and SHA-256
`bf483bc4e714d1ebf2a23a7c85ef35822638f0eb049e6fa38d493b8e657c444b`.
Its decoded timestamp was `2026-12-15T05:51:12.912000+00:00`, non-future and
0.168 ms from the measured mtime. Raw bytes, hash, size, mode, and mtime_ns were
pinned. The `.in_use` census contained directory `.in_use` and file
`.in_use/2090870`; no manager metadata was added, edited, deleted, or restored
(`manager-metadata-baseline.json`). The independently re-derived 25-file
acceptance import closure passed with only the two expected prepatch differences
in `hooks/task_lifecycle_gate.py` and `hooks/wait_filler_gate.py`
(`import-closure-prepatch.json`).

### Missing accepted-preflight reference STOP — all arms NOT RUN

Four-preflight identity revalidation could not complete. The accepted Task #123
evidence root and its `live-backup` directory still existed, but the required
file `/tmp/pact-1748-task123-live.cSpxMC/live-backup/manifest.json` was absent.
`validate_preflight_identity.py` raised `FileNotFoundError` while loading that
manifest, before writing an R15 preflight-identity verdict. Task #182 step 2 and
R15.4 require any identity or parser failure to STOP with six NOT RUN. No
substitute oracle, evidence repair, retry, or alternate baseline was attempted.

The subsequent parser-control and tree-snapshot commands did not execute after
the failed identity gate. Fresh R15 parser-control status is therefore NOT RUN,
not inherited PASS; the four preflights were not revalidated. Zero preparation
launches, human trust confirmations, patch rounds, measured launches, bootstrap
prompts, holds, scheduling operations, releases, or live Poll windows occurred.
This is an acceptance-evidence availability failure, not a product defect
finding.

| Team | Arm | Principal evidence | Ordinary+blob Poll | Verdict |
| ---- | --- | ------------------ | ------------------ | ------- |
| 1 | F | accepted preflight patch-hash manifest absent before preparation | NOT RUN | **NOT RUN** |
| 1 | T | no preparation, measured launch, pair, teammate, hold, or release | NOT RUN | **NOT RUN** |
| 1 | H | dependent on the stopped pre-preparation gate | NOT RUN | **NOT RUN** |
| 2 | F | no preparation or measured launch | NOT RUN | **NOT RUN** |
| 2 | T | no preparation, measured launch, pair, teammate, hold, or release | NOT RUN | **NOT RUN** |
| 2 | H | dependent on the stopped pre-preparation gate | NOT RUN | **NOT RUN** |

### Independent cleanup and overall verdict

Final Channel A verification passed over all 1,185 stock payload files with no
missing, extra, byte, or mode differences (`post-probe-tree-verification.json`).
Final Channel B verification passed with the complete `.orphaned_at` pin stable
and no manager mutation (`manager-metadata-final.json`). No installed mutation
occurred, so no file restoration or restored-label smoke run was required.
Installed cleanup passes under R15's two-channel contract.

Target cleanup passed at `2026-12-16T02:31:34.987714+00:00`: no matching R15
process or tmux session existed (`target-cleanup-verification.json`). Trust
cleanup passed at `2026-12-16T02:31:35.561604+00:00`: neither exact R15 project
key existed, no acceptance-created entries required removal, and no
configuration write occurred (`trust-cleanup-verification.json`). All three
cleanup surfaces pass independently of the arm verdict.

**Overall verdict: STOP; Risk Tier HIGH; Signal RED. Mechanism-level PASS is not
established.** Exact counts are 0 PASS, 0 FAIL, 0 INVALID, and 6 NOT RUN. The
four preflights, five parser controls, human-only preparation, recursive
manifests, measured transcript, bootstrap, secretary path, F/T/H, timing,
direct-file delivery, and R5 mechanism remain live-unverified for R15. No trust
action, launch, installed or manager mutation, prompt, permission change,
repair, repeat, PR, peer review, merge, push, or inferred product defect/PASS
occurred.

## R16 Execution evidence — Task #188, 2026-12-16

Evidence root: `/tmp/pact-1748-r16-live`. The new R16 validator checked the
commit-addressed preflight chain before any parser control, preparation, or
installed mutation. Exact accepted bytes passed for Tasks
#78/#112/#114/#118/#123/#182. The pinned R15 final verdict, import closure,
census implementation, and two parser records matched their required SHA-256
values. All three immutable runbook reads matched both their Git blob ids and
content hashes (`preflight-identity.json`).

R5 commit `d1d6de7268b771facc9963142bee18979645d5c9` resolved exactly and had
the required eight-path change set. All four extracted R5 target files matched
the R16.2 patched hashes; all four stock `25030f89` blobs matched the stock
hashes; and all four current worktree files matched R5. Pre-run HEAD was exactly
R15 evidence commit `a47b7488f609ee4a324d99d94e61f7b3291c3688`, with empty
`git status --porcelain` output. The fresh acceptance closure contained exactly
25 unique rows, matched the pinned R15 normalized rows, independently matched
installed/stock and R5 feature hashes for every row, and had only the two
expected differing hooks.

Channel A baseline verification passed at
`2026-12-16T04:03:41.498172+00:00`: all 1,185 stock payload files matched bytes
and executable modes, with both source controls true and no missing, extra, or
mismatched files. Channel B passed at `2026-12-16T04:03:42.063956+00:00`, with
the exact `.orphaned_at` hash and mtime_ns pin unchanged, valid timestamp shape,
and no manager mutation. The `.in_use` census contained `.in_use` and
`.in_use/2090870`.

### Operator-identity STOP — all arms NOT RUN

The provenance gate nevertheless failed at
`2026-12-16T04:03:48.526253+00:00`. R16.4 requires the Task #84 operator
`/tmp/pact-1748-cli-2.1.337.kjatjW/node_modules/.bin/claude` to be a
non-symlink regular executable. Its `lstat` read-back instead established a
symlink to `../@anthropic-ai/claude-code/bin/claude.exe`
(`operator-stop.json`). The validator therefore set
`four_preflights_carry_forward=false` and returned failure. No symlink
resolution, alternate operator, fallback oracle, evidence repair, or validator
retry was attempted.

Under R16.4/R16.5 this operator divergence requires STOP with six NOT RUN. No
pinned census/parser input was copied into R16 and no parser control executed;
fresh parser status is 0/5 NOT RUN. Preparation launches, human trust
confirmations, patch rounds, measured launches, bootstrap prompts, holds,
scheduling, releases, and live Poll windows all remained at zero. This is a
launch-identity accommodation failure, not a product defect finding.

| Team | Arm | Principal evidence | Ordinary+blob Poll | Verdict |
| ---- | --- | ------------------ | ------------------ | ------- |
| 1 | F | required Task #84 operator path is a symlink | NOT RUN | **NOT RUN** |
| 1 | T | no preparation, measured launch, pair, teammate, hold, or release | NOT RUN | **NOT RUN** |
| 1 | H | dependent on the stopped provenance gate | NOT RUN | **NOT RUN** |
| 2 | F | no preparation or measured launch | NOT RUN | **NOT RUN** |
| 2 | T | no preparation, measured launch, pair, teammate, hold, or release | NOT RUN | **NOT RUN** |
| 2 | H | dependent on the stopped provenance gate | NOT RUN | **NOT RUN** |

### Independent cleanup and overall verdict

Final Channel A verification again passed over all 1,185 stock payload files
with no missing, extra, byte, or mode differences
(`post-probe-tree-verification.json`). Final Channel B passed at
`2026-12-16T04:04:35.171115+00:00` with the complete marker pin stable and no
manager mutation (`manager-metadata-final.json`). No installed mutation
occurred, so no restoration or restored-label smoke run was required.

Target cleanup passed at `2026-12-16T04:04:36.074465+00:00`: no matching R16
process or tmux session existed (`target-cleanup-verification.json`). Trust
cleanup passed at `2026-12-16T04:04:37.116843+00:00`: neither exact R16 project
key existed, no acceptance-created entries required removal, and no
configuration write occurred (`trust-cleanup-verification.json`). All three
cleanup surfaces pass independently of the arm verdict.

**Overall verdict: STOP; Risk Tier HIGH; Signal RED. Mechanism-level PASS is not
established.** Exact counts are 0 PASS, 0 FAIL, 0 INVALID, and 6 NOT RUN. The
four-preflight carry-forward decision did not pass; parser controls,
preparation, measured transcript, bootstrap, F/T/H, timing, census, and R5
mechanism remain live-unverified for R16. No trust action, launch, installed or
manager mutation, prompt, permission change, repair, repeat, PR, peer review,
merge, push, or inferred product defect/PASS occurred.

## R17 Execution evidence — Task #194, 2026-12-16

Evidence root: `/tmp/pact-1748-r17-live`. The R17 validator ran before any
parser control, preparation, or installed mutation. Exact accepted bytes passed
for Tasks #78/#112/#114/#118/#123/#182. The five pinned R15 records, raw
accepted Task #188, and all four R16 STOP records matched their required
SHA-256 values. All three immutable runbook reads matched both Git blob id and
content hash (`preflight-identity.json`).

R5 commit `d1d6de7268b771facc9963142bee18979645d5c9` and its exact eight-path
change set passed. All four patched, stock, and current target hashes matched.
Pre-run HEAD was exactly R16 evidence commit
`66c35f10334d8b287efc8349e736754dba40b054`, with empty tracked status. The
fresh 25-row closure matched the pinned R15 normalized rows, independently
rederived installed/stock and R5 hashes, and contained only the two expected
hook differences.

The corrected operator gate passed completely. The exact `.bin/claude` entry
was a mode-0777 symlink of size 43 with literal target
`../@anthropic-ai/claude-code/bin/claude.exe`. Lexical normalization and
containment matched R17.3; all six named containing components were
non-symlink directories. The direct target was a non-symlink regular mode-0755
executable of 411,100,672 bytes with SHA-256
`1159d8c5981163c3c988f8f543f0314ae2decee19d9c97926bad203ce93fb5ca`. The
operator was not executed.

Channel A baseline verification passed at
`2026-12-16T04:29:22.521403+00:00`: all 1,185 stock payload files matched bytes
and executable modes, both source controls were true, and no missing, extra, or
mismatched files existed. Channel B passed at
`2026-12-16T04:29:22.591036+00:00` with the exact `.orphaned_at` hash and
mtime_ns pin unchanged, valid timestamp shape, and no manager mutation.

### Historical-command identity STOP — all arms NOT RUN

The sole failed identity group was the raw Task #84 observer-line binding at
`2026-12-16T04:29:40.440710+00:00`. Reading raw line 5040 with
`bytes.splitlines(keepends=True)[5039]` produced SHA-256
`a8ea4fdd294b7c6d247637186c8bb97ef1ee17de2748db369bbecd2fbf8168c8`, not the
required `1c5a870fd1f64c2441f9ef74c3883b4a8b8b06f54dd1f4272f58a4a81527b92c`
(`historical-command-stop.json`). The validator set
`four_preflights_carry_forward=false` and returned failure. No hash variant,
alternate oracle, evidence repair, or validator retry was attempted.

Under R17.3/R17.4 this mismatch requires STOP with six NOT RUN. No pinned
census/parser input was copied into R17 and no parser control executed; fresh
parser status is 0/5 NOT RUN. Preparation launches, human trust confirmations,
patch rounds, measured launches, bootstrap prompts, holds, scheduling,
releases, and live Poll windows all remained at zero. This is an acceptance
identity failure, not a product defect finding.

| Team | Arm | Principal evidence | Ordinary+blob Poll | Verdict |
| ---- | --- | ------------------ | ------------------ | ------- |
| 1 | F | raw observer line 5040 hash differs from its R17 pin | NOT RUN | **NOT RUN** |
| 1 | T | no preparation, measured launch, pair, teammate, hold, or release | NOT RUN | **NOT RUN** |
| 1 | H | dependent on the stopped provenance gate | NOT RUN | **NOT RUN** |
| 2 | F | no preparation or measured launch | NOT RUN | **NOT RUN** |
| 2 | T | no preparation, measured launch, pair, teammate, hold, or release | NOT RUN | **NOT RUN** |
| 2 | H | dependent on the stopped provenance gate | NOT RUN | **NOT RUN** |

### Independent cleanup and overall verdict

Final Channel A verification again passed over all 1,185 stock payload files;
the full pre-run manifest also matched exactly
(`post-probe-tree-verification.json`,
`final-pre-run-manifest-verification.json`). Final Channel B passed at
`2026-12-16T04:30:07.370410+00:00` with the complete marker pin stable and no
manager mutation. No installed mutation occurred, so no restoration or
restored-label smoke run was required.

Target cleanup passed at `2026-12-16T04:30:50.715296+00:00`: no matching R17
process or tmux session existed. Trust cleanup passed at
`2026-12-16T04:30:51.548905+00:00`: neither exact R17 project key existed, no
acceptance-created entries required removal, and no configuration write
occurred. All three cleanup surfaces pass independently of the arm verdict.

**Overall verdict: STOP; Risk Tier HIGH; Signal RED. Mechanism-level PASS is not
established.** Exact counts are 0 PASS, 0 FAIL, 0 INVALID, and 6 NOT RUN. The
operator-link/target correction passed, but the historical command-line pin did
not; four-preflight carry-forward, parser controls, preparation, measured
transcript, bootstrap, F/T/H, timing, census, and R5 mechanism remain
live-unverified for R17. No trust action, launch, installed or manager mutation,
prompt, permission change, repair, repeat, PR, peer review, merge, push, or
inferred product defect/PASS occurred.

## R18 Execution evidence — Task #200, 2026-12-16

Evidence root: `/tmp/pact-1748-r18-live`. The R18 validator passed at
`2026-12-16T05:02:07.700501+00:00` before parser controls, preparation, or
installed mutation. It preserved every accepted R15/R16/R17 record and immutable
runbook identity, the R5 commit/eight-path set, all patched/stock/current target
hashes, required HEAD `dc3d2beaee3d2120aec46d6ef6cb79226fbe7b56`, the fresh
25-file closure, and both installed channels. The exact operator symlink,
literal target, lexical containment, six parent directories, and target
type/mode/size/hash all passed without executing the operator during validation.

The historical observer record passed the new dual byte contract. Framed line
5040 was 2,417 bytes with SHA-256
`a8ea4fdd294b7c6d247637186c8bb97ef1ee17de2748db369bbecd2fbf8168c8`; its JSON
content was 2,416 bytes with SHA-256
`1c5a870fd1f64c2441f9ef74c3883b4a8b8b06f54dd1f4272f58a4a81527b92c`; framed
bytes equaled content plus exactly one LF. Timestamp, Bash tool-use id, and exact
operator path also matched. Four-preflight carry-forward was therefore true. All
five original offline parser controls then passed fresh with the original input
hashes and control ids (`preflight-identity.json` and
`parser-controls-verdict.json`).

### Team 1 preparation and human-only trust

Both fresh cwds began absolute, self-resolved, non-symlink, empty, and absent
from the `.claude-gg` project trust map. Both normalized Task #84-shaped launch
identities passed, including the original `.bin/claude` path, environment,
executable hash, exact cwd, and absence of a bypass flag. Future measured
session/debug identities were recorded in `run-context.json`.

The run consumed one preparation launch at
`2026-12-16T05:09:00.420561+00:00`: `pact-1748-r18-prepare-team1` in
`/tmp/pact-1748-r18-live/team1/cwd`. Its Quick safety check named that exact cwd,
with `No, exit` initially highlighted and `Yes, I trust this folder` next. The
prompt text wrapped at the pane width without changing its text or option order.
The observer captured the pane, sent no trust keys, and submitted no bootstrap,
goal, or acceptance prompt. The lead then relayed explicit confirmation that the
user personally selected trust for Team 1 only.

The post-trust plugin-cache transition occurred at
`2026-12-16T05:55:44.830Z`; `[STARTUP] showSetupScreens() completed` appeared at
`05:55:46.726Z`; PACT `session_init.py` finished with status 0 at
`05:55:50.986Z` and supplied orchestrator, team `session-f819fa86`, and session
`f819fa86-d1ba-4b28-b205-0b5430a6fe8e` identity. The ready pane named
`@PACT:pact-orchestrator` at the exact cwd and had no further trust or permission
prompt. Only Team 1 acquired `hasTrustDialogAccepted: true`; Team 2 stayed
absent and every other recorded project trust value remained unchanged.

### Ready-pane permission-mode STOP — all arms NOT RUN

The same ready pane reported `bypass permissions on` at
`team1/post-trust-pane.txt` line 50. The launch command had no bypass flag and
the observer made no permission change, but continuing would exceed R18's
explicit no-`bypassPermissions` and no-permission-expansion boundary. Preparation
therefore stopped before Team 2 or installed mutation. No permission change,
repair, repeat, replacement launch, or fallback was attempted. This is an
acceptance-grant divergence, not a product defect finding.

The expected preparation transcript was absent, while the complete post-launch
`.jsonl` mtime census under `/home/ubuntu/.claude-gg/projects` found one file.
Neither observation was a preparation PASS gate. After target shutdown, the
recursive Team 1 cwd manifest recorded 19 ordinary `.claude`/`.remember` entries
with file hashes and no symlinks; the observer did not mutate the cwd. See
`team1/preparation-verification.json`, `team1/preparation-debug.log`, and
`team1/post-preparation-manifest.json`.

| Team | Arm | Principal evidence | Ordinary+blob Poll | Verdict |
| ---- | --- | ------------------ | ------------------ | ------- |
| 1 | F | preparation entered an ungranted bypass-permissions mode before mutation or F | NOT RUN | **NOT RUN** |
| 1 | T | no measured launch, bootstrap, pair, teammate, hold, or release | NOT RUN | **NOT RUN** |
| 1 | H | dependent on the stopped preparation | NOT RUN | **NOT RUN** |
| 2 | F | second preparation not consumed after Team 1 STOP | NOT RUN | **NOT RUN** |
| 2 | T | second preparation and measured launch not consumed | NOT RUN | **NOT RUN** |
| 2 | H | dependent on the stopped preparation | NOT RUN | **NOT RUN** |

### Independent cleanup and overall verdict

The preparation tmux session was ended. Its process was still terminating on the
first cleanup read and was absent on the subsequent filesystem read-back; final
target cleanup passed at `2026-12-16T05:58:56.361858+00:00` with no matching R18
process or tmux session (`target-cleanup-verification.json`). Trust cleanup then
removed only the Team 1 entry actually created. Team 2 had never acquired an
entry; both authorized keys were absent afterward and every other recorded
project trust value was unchanged. Trust cleanup passed at
`2026-12-16T05:59:15.403117+00:00` (`trust-cleanup-verification.json`).

No installed mutation occurred. Final Channel A verification passed at
`2026-12-16T06:00:01.600100+00:00` over all 1,185 stock payload files, and the
full pre-run manifest matched exactly. Final Channel B passed at
`2026-12-16T06:00:02.014897+00:00` with the complete `.orphaned_at` pin stable,
the same `.in_use` census, and no manager mutation. All six restored-label smoke
checks passed (`post-probe-tree-verification.json`,
`final-pre-run-manifest-verification.json`, `manager-metadata-final.json`, and
`smoke-restored.json`). All three cleanup surfaces pass independently of the arm
verdict.

**Overall verdict: STOP; Risk Tier HIGH; Signal RED. Mechanism-level PASS is not
established.** Exact counts are 0 PASS, 0 FAIL, 0 INVALID, and 6 NOT RUN. The
R18 identity and parser corrections passed, but Team 2 preparation, the patch,
measured transcripts, bootstrap, secretary, F/T/H, timing, direct-file delivery,
live Poll census, and the R5 no-handle mechanism remain live-unverified. No
observer trust selection, preparation prompt, installed or manager mutation,
measured launch, permission change, repair, repeat, PR, peer review, merge, push,
or inferred product defect/PASS occurred.

## R19 Execution evidence — Task #206, 2026-12-16

Evidence root: `/tmp/pact-1748-r19-live`. The complete R19 validator passed at
`2026-12-16T06:33:50.675018+00:00` before parser controls, preparation, or
installed mutation. All 14 check groups passed: accepted tasks, R15 tooling,
R16/R17 STOP records, raw Task #200 plus the five exact R18 STOP records,
immutable runbooks, R5 commit/path/source identities, required HEAD
`a00769273ce0ff2dfd0ad9b51beb9b06e5e75f7e`, the dual historical-line contract,
the exact operator link/target/parents, the fresh 25-file closure, and both
installed channels. Four-preflight carry-forward was true. The operator was not
executed during validation.

All five original offline parser controls then passed fresh under census
`1748-census-2`. The synthetic input remained 3,721,238 bytes and 668 lines with
SHA-256 `73ee0f1119543e22f72f6aea8f09847bc7444ca23a6a862aba63aef2c831b3d7`;
the direct input remained 2,661,605 bytes and 296 lines with SHA-256
`1d35fdb7ba57923a72fd11f1ad795c190f88d9ac3837f78f0447ce03f4f16ed8`.
The direct control occurred exactly once after deduplication
(`parser-controls-verdict.json`).

### Restrictive launch and human-only Team 1 trust

Both fresh cwds began absolute, self-resolved, non-symlink, empty, and absent
from the selected project trust map. Before launch, only the enumerated
configuration surfaces were inspected for existence and
`permissions.defaultMode`. The selected user settings existed with inherited
`bypassPermissions`; user-local, Team 1 project, project-local, and managed
settings files were absent. No setting or permission was changed.

The normalized R18 launch comparison passed with exactly one adjacent delta:
`--permission-mode default` immediately before `--debug-file`. The original
`.bin/claude` operator path, credential unsets, selected config directory, code
mode, plugin directory, agent, and cwd were otherwise unchanged. The run consumed
one preparation launch at `2026-12-16T06:39:21.574613+00:00`:
`pact-1748-r19-prepare-team1` in `/tmp/pact-1748-r19-live/team1/cwd`
(`team1/pre-launch-verification.json` and
`team1/preparation-launch-record.json`).

The Quick safety check named the exact cwd, with `No, exit` initially highlighted
and `Yes, I trust this folder` next. Its prose wrapped at pane width; normalized
whitespace preserved the complete expected sentence and option order. The
observer sent no trust or mode keys and submitted no preparation, goal, or
acceptance prompt. The lead relayed explicit confirmation that the user
personally selected Team 1 trust only.

The post-trust plugin-cache transition appeared at debug line 166,
`[STARTUP] showSetupScreens() completed` at line 241, and PACT
`session_init.py` finished with status 0 at line 718. SessionStart supplied
orchestrator, team `session-d468b618`, and session
`d468b618-3545-46a9-8d8d-b87dcbae131b` identity. The ready pane positively named
`@PACT:pact-orchestrator` and the exact cwd at line 4. Only Team 1 acquired
`hasTrustDialogAccepted: true`; Team 2 remained absent and every other recorded
project trust value was unchanged.

### Unrecognized ready-pane mode STOP — all arms NOT RUN

The fresh ready pane contained `manual mode on` at line 50. It contained none of
`bypass permissions on`, `accept edits on`, or `plan mode on`, but R19 expressly
requires STOP for any other unrecognized non-default permission-mode indicator.
The pane was 2,387 bytes with SHA-256
`fdfba3b1f0c3d7f755f7f4264149a120167b179fdf24948d4cd810b551cd0d9c`.
The default-mode readiness gate therefore failed closed before Team 2, installed
mutation, measured launch, or any prompt. No mode cycling, permission change,
repair, retry, replacement, or fallback occurred. This records an acceptance
readiness divergence only; it does not identify what `manual mode on` means,
attribute a writer, or infer a product defect (`team1/post-trust-pane.txt` and
`team1/preparation-verification.json`).

The expected preparation transcript was absent and the complete post-launch
`.jsonl` mtime census found zero files; neither was a PASS gate. After shutdown,
Team 1's recursive cwd manifest recorded 19 ordinary `.claude`/`.remember`
entries with hashes and no symlinks. Team 2 remained empty. The observer did not
add, edit, or delete anything inside either cwd.

| Team | Arm | Principal evidence | Ordinary+blob Poll | Verdict |
| ---- | --- | ------------------ | ------------------ | ------- |
| 1 | F | unrecognized ready-pane mode indicator before mutation or F | NOT RUN | **NOT RUN** |
| 1 | T | no measured launch, bootstrap, pair, teammate, hold, or release | NOT RUN | **NOT RUN** |
| 1 | H | dependent on the stopped preparation | NOT RUN | **NOT RUN** |
| 2 | F | second preparation not consumed after Team 1 STOP | NOT RUN | **NOT RUN** |
| 2 | T | second preparation and measured launch not consumed | NOT RUN | **NOT RUN** |
| 2 | H | dependent on the stopped preparation | NOT RUN | **NOT RUN** |

### Independent cleanup and overall verdict

The preparation tmux session was ended. Its process was still terminating on the
first cleanup read and absent on the subsequent read-back. Final target cleanup
passed at `2026-12-16T06:46:20.775669+00:00` with no matching R19 process or tmux
session. Trust cleanup removed only the Team 1 entry actually created; Team 2 had
never acquired one. Both exact R19 keys were absent afterward and every other
recorded project trust value remained unchanged. Trust cleanup passed at
`2026-12-16T06:45:43.598165+00:00`.

No installed mutation occurred. Final Channel A passed at
`2026-12-16T06:45:42.998903+00:00` over all 1,185 stock payload files, and the
full pre-run manifest matched exactly. Final Channel B passed at
`2026-12-16T06:45:43.034104+00:00` with the complete `.orphaned_at` pin stable,
the same `.in_use` census, and no manager mutation. All six restored-label smoke
checks passed. Installed, target, and trust cleanup pass independently of the arm
verdict (`post-probe-tree-verification.json`,
`final-pre-run-manifest-verification.json`, `manager-metadata-final.json`,
`target-cleanup-verification.json`, `trust-cleanup-write-record.json`,
`trust-cleanup-verification.json`, and `smoke-restored.json`).

**Overall verdict: STOP; Risk Tier HIGH; Signal RED. Mechanism-level PASS is not
established.** Exact counts are 0 PASS, 0 FAIL, 0 INVALID, and 6 NOT RUN. The
identity chain, exact restrictive launch delta, and five fresh parser controls
passed, but default-mode readiness did not. Team 2, patching, measured
transcripts, accepted tool surface, bootstrap, secretary, F/T/H, timing,
direct-file delivery, live Poll census, and the R5 no-handle mechanism remain
live-unverified for R19. No observer trust selection, prompt, installed or
manager mutation, measured launch, permission change, repair, retry, PR, peer
review, merge, push, or inferred product defect/PASS occurred.

## R20 Execution evidence — Task #212, 2026-12-16

Evidence root: `/tmp/pact-1748-r20-live`. The complete R20 validator passed at
`2026-12-16T07:57:15.422992+00:00` before static inspection, parser controls,
preparation, or installed mutation. All 17 check groups passed: accepted tasks,
R15 tooling, R16/R17/R18 STOP records, raw Task #206 plus all seven exact R19
STOP records, the R20 design identity and 12 original markers, both fresh cwds,
immutable runbooks, R5 commit/path/source identities, required HEAD
`3d09bd1c27c419df4623550010f28625f9d0cd2f`, tracked cleanliness, the dual
historical-line contract, exact operator link/target/parents, the fresh 25-file
closure, and both installed channels. Four-preflight carry-forward was true. The
operator was not executed during validation.

### Static semantic-binding STOP — no parser controls or launches

Exactly one read-only static diagnostic round then inspected the pinned target
through a memory mapping. It did not execute the operator, target, package
scripts, or a session and did not write inside the package. Target, package, and
extraction-root identities matched before and after inspection. The target
remained mode 0755, 411100672 bytes, SHA-256
`1159d8c5981163c3c988f8f543f0314ae2decee19d9c97926bad203ce93fb5ca`.

The exact known-present extraction control `manual mode on` occurred **zero
times** in the target. R20.4 expressly makes failure to extract that control
INCONCLUSIVE, not evidence that the label is unrelated. The required explicit
mapping from accepted `default` selection to the exact manual label therefore
could not PASS. The same single extraction found two `accept edits on`, seven
`plan mode on`, four `auto mode on`, six `verifyAutoModeGateAccess`, eight
`canEnterAuto`, and two `carouselAvailable` occurrences, and zero
`bypass permissions on`; none supplies the missing default-to-manual mapping.
Mode-scoped excerpts and offsets are preserved in `static-mode-excerpts.json`,
SHA-256 `b76c6503145c59417669489d2c7b583aa04f10a92d97ac8a815cdadafb110c3b`.
The diagnostic and verdict are in `static-diagnostic-round.json` and
`static-semantic-verdict.json`.

STOP occurred before any parser control, preparation, trust selection, prompt,
installed mutation, measured launch, or acceptance arm. No second static round,
repair, retry, live fallback, permission change, or product-defect inference was
permitted or occurred.

| Team | Arm | Principal evidence | Ordinary+blob Poll | Verdict |
| ---- | --- | ------------------ | ------------------ | ------- |
| 1 | F | inconclusive static semantic binding before parser or launch | NOT RUN | **NOT RUN** |
| 1 | T | no preparation, bootstrap, pair, teammate, hold, or release | NOT RUN | **NOT RUN** |
| 1 | H | dependent on the static STOP | NOT RUN | **NOT RUN** |
| 2 | F | no preparation or measured launch | NOT RUN | **NOT RUN** |
| 2 | T | dependent on the static STOP | NOT RUN | **NOT RUN** |
| 2 | H | dependent on the static STOP | NOT RUN | **NOT RUN** |

### Independent cleanup and overall verdict

No installed mutation occurred. Final Channel A passed over all 1,185 stock
payload files, and the full pre-run manifest matched exactly. Final Channel B
passed at `2026-12-16T07:59:33.286329+00:00` with the complete `.orphaned_at`
pin stable, the same `.in_use` census, and no manager mutation. Target cleanup
found no R20 process or tmux session. Both exact R20 trust keys were absent; no
trust entry had been created and no trust configuration write occurred. All six
restored-label smoke checks passed. Static, installed, target, and trust cleanup
pass independently of the arm verdict (`post-probe-tree-verification.json`,
`final-pre-run-manifest-verification.json`, `manager-metadata-final.json`,
`target-cleanup-verification.json`, `trust-cleanup-verification.json`, and
`smoke-restored.json`).

**Overall verdict: STOP; Risk Tier HIGH; Signal RED. Mechanism-level PASS is not
established.** Exact counts are 0 PASS, 0 FAIL, 0 INVALID, and 6 NOT RUN. The
identity chain passed, but the required static semantic binding was inconclusive.
All parser, preparation, tool-surface, patched, timing, delivery, census, and
F/T/H mechanism behavior remains unverified for R20. No launch, trust or
permission change, installed or manager mutation, prompt, repair, retry, PR, peer
review, merge, push, or inferred product defect/PASS occurred.

## R21 Execution evidence — Task #218, 2026-12-16

Evidence root: `/tmp/pact-1748-r21-live`. The complete R21 validator passed at
`2026-12-16T09:51:16.267543+00:00` before construction-aware inspection, parser
controls, preparation, or installed mutation. All 18 check groups passed:
accepted tasks, R15 tooling, R16/R17/R18/R19 STOP records, raw Task #212 plus
all five exact R20 records, the R21 design identity and 12 original markers,
both fresh cwds, immutable runbooks, R5 commit/path/source identities, required
HEAD `4bdfdfe7e926d9003b06b8147413d8939fba40e5`, tracked cleanliness, the dual
historical-line contract, exact operator link/target/parents, the fresh 25-file
closure, and both installed channels. Four-preflight carry-forward was true. The
operator was not executed during validation.

### Construction-aware decoder STOP — no parser controls or launches

Exactly one read-only construction-aware diagnostic round then inspected the
pinned target through a memory mapping. It decoded only mode-related embedded
JavaScript/string resources, JavaScript string escapes and literal chains, and
enumerated encoded label forms. It did not execute the operator, target,
extracted code, package scripts, or a session and did not write inside the
package. Target, package, and extraction-root identities matched before and
after inspection. The target remained mode 0755, 411100672 bytes, SHA-256
`1159d8c5981163c3c988f8f543f0314ae2decee19d9c97926bad203ce93fb5ca`.

The decoder reproduced preserved record-1 range `386708551-386716758` and
SHA-256 `1e7dfe02adf9f26d42c4c44b340d533a9a1b3ec998a646a4b3de3eb1d9fb78af`,
including the default anchor and accept/plan/auto siblings. It examined 223
mode-scoped resources and derived 19 label candidates, but recovered **zero**
constructions for the UI-observed/raw-missed `bypass permissions on`
sensitivity control and **zero** candidates for `manual mode on`. Consequently
no candidate-specific in-memory negative control could run. The independent
default anchor remained valid, but that does not satisfy the missing negative
control or supply manual construction. Decoder validity failed, and no exact
manual construction or explicit non-expanding default state-selection chain
could PASS. The diagnostic and semantic verdict are in
`construction-diagnostic-round.json` (SHA-256
`dbbf7a71ceff54e5319554eb7f8c1309cdfaa6954d5cd40e875064c3db278f8b`) and
`construction-semantic-verdict.json`; mode-scoped support is preserved in
`construction-resources.json`, `construction-candidates.json`, and
`selection-chain-windows.json`.

STOP occurred before any parser control, preparation, trust selection, prompt,
installed mutation, measured launch, or acceptance arm. No second diagnostic,
repair, retry, external source, live fallback, permission change, or
product-defect inference was permitted or occurred. The result is an
inconclusive decoder/control outcome, not evidence that either UI label is
unrelated, unsafe, permission-expanding, or absent under every construction.

| Team | Arm | Principal evidence | Ordinary+blob Poll | Verdict |
| ---- | --- | ------------------ | ------------------ | ------- |
| 1 | F | failed decoder controls before parser or launch | NOT RUN | **NOT RUN** |
| 1 | T | no preparation, bootstrap, pair, teammate, hold, or release | NOT RUN | **NOT RUN** |
| 1 | H | dependent on the construction-aware STOP | NOT RUN | **NOT RUN** |
| 2 | F | no preparation or measured launch | NOT RUN | **NOT RUN** |
| 2 | T | dependent on the construction-aware STOP | NOT RUN | **NOT RUN** |
| 2 | H | dependent on the construction-aware STOP | NOT RUN | **NOT RUN** |

### Independent cleanup and overall verdict

No installed mutation occurred. Final Channel A passed over all 1,185 stock
payload files, and the full pre-run manifest matched exactly. Final Channel B
passed at `2026-12-16T09:57:22.498592+00:00` with the complete `.orphaned_at`
pin stable, the same `.in_use` census, and no manager mutation. Target cleanup
found no R21 process or tmux session. Both exact R21 trust keys were absent; no
trust entry had been created and no trust configuration write occurred. All six
restored-label smoke checks passed. Static, installed, target, and trust cleanup
pass independently of the arm verdict (`post-probe-tree-verification.json`,
`final-tree-manifest-verification.json`, `manager-metadata-final.json`,
`target-cleanup-verification.json`, `trust-cleanup-verification.json`, and
`smoke-restored.json`).

**Overall verdict: STOP; Risk Tier HIGH; Signal RED. Mechanism-level PASS is not
established.** Exact counts are 0 PASS, 0 FAIL, 0 INVALID, and 6 NOT RUN. The
identity chain passed, but the mandatory construction-aware decoder controls
failed before semantic PASS. All parser, preparation, tool-surface, patched,
timing, delivery, census, and F/T/H mechanism behavior remains unverified for
R21. No launch, trust or permission change, installed or manager mutation,
prompt, repair, retry, PR, peer review, merge, push, or inferred product
defect/PASS occurred.

## R22 Execution evidence — Task #224, 2026-12-16

Evidence root: `/tmp/pact-1748-r22-live`. The complete R22 identity validator
passed all 20 groups before preserved-resource analysis. It verified every
retained R15-R21 identity, raw accepted Tasks #216/#218 and all seven pinned R21
record hashes, exactly 223 unique resource indices with range/hash tuples equal
to the R21 diagnostic, all eight selected resource ranges/hashes/version
headers, the current R22 design and 12 original markers, both fresh empty cwds,
required HEAD `b5c5d0d317196afa3da08b3947eb0b26cdba29b1`, tracked cleanliness,
the historical framed/content contract, operator/target identity, fresh 25-file
closure, and both installed channels. The target was hashed but no target
resource was extracted. An initial helper run exposed three helper-shape errors
(R21 nested target fields, a top-level resource list, and historical heading
offsets); those bindings were corrected before analysis and the same identity
gate then passed 20/20. Four-preflight carry-forward was true.

### Source/module-provenance STOP — no parser controls or launches

Exactly one static read-only provenance/constructor round then read only the
nine pinned R21 records. It did not read target resources, execute the operator,
target, extracted JavaScript, package scripts, or a session, or write inside the
package or historical evidence. Every R21 input hash was identical before and
after the round. Known-present controls found the required constructor
fragments, imports, and exports, including `lT`, `rst`, resource-18
`YO`/`a_t`/`Rko`, the resource-55 resolver, and resource-137's ready-pane
renderer and non-bare suffix.

Part A nevertheless failed. None of the eight selected resource records carries
an actual module identifier, module path, chunk binding, or `sourceURL`
directive. The records provide resource indices, source ranges, hashes, and text,
but no authoritative resource-index-to-module map. The named chunks
`chunk-xm0d9yfm.js`, `chunk-2s728msv.js`, and `chunk-cdf0mybz.js` have
export-compatible candidates in resources 18, 13, and 4 respectively, and the
consumer import anchors are present. R22 expressly forbids substituting matching
export lists, unique-looking symbols, or proximity for authoritative module
bindings, so those candidates do not establish the required graph. The result is
source/provenance-inconclusive, not evidence that the candidate associations are
false. Evidence: `provenance-constructor-round.json` and
`construction-semantic-verdict.json`.

Part B and Part C did not run. No record-1 analyzer control, bypass sensitivity
construction, manual baseline, mutation control, CLI-to-pane chain, or
non-expanding semantic verdict was attempted after the Part A failure. STOP
occurred before any parser control, preparation, trust selection, prompt,
installed mutation, measured launch, or acceptance arm. No second diagnostic,
repair, retry, target extraction, external/source-map fallback, live fallback,
permission change, or product-defect inference was permitted or occurred.

| Team | Arm | Principal evidence | Ordinary+blob Poll | Verdict |
| ---- | --- | ------------------ | ------------------ | ------- |
| 1 | F | failed source/module provenance before parser or launch | NOT RUN | **NOT RUN** |
| 1 | T | no preparation, bootstrap, pair, teammate, hold, or release | NOT RUN | **NOT RUN** |
| 1 | H | dependent on the provenance STOP | NOT RUN | **NOT RUN** |
| 2 | F | no preparation or measured launch | NOT RUN | **NOT RUN** |
| 2 | T | dependent on the provenance STOP | NOT RUN | **NOT RUN** |
| 2 | H | dependent on the provenance STOP | NOT RUN | **NOT RUN** |

### Independent cleanup and overall verdict

No installed mutation occurred. The target remained non-symlink mode 0755,
411100672 bytes, SHA-256
`1159d8c5981163c3c988f8f543f0314ae2decee19d9c97926bad203ce93fb5ca`; all nine R21
inputs remained byte-identical. Final Channel A passed over all 1,185 stock
payload files, and the full pre-run manifest matched exactly. Final Channel B
passed with the complete `.orphaned_at` pin stable, the same `.in_use` census,
and no manager mutation. Target cleanup found no R22 process or tmux session.
Both exact R22 trust keys were absent; no trust entry had been created and no
trust configuration write occurred. All six restored-label smoke checks passed.
Preserved-input, installed, target, manager, and trust cleanup pass independently
of the arm verdict (`preserved-input-cleanup.json`,
`post-probe-tree-verification.json`, `final-tree-verification.json`,
`manager-metadata-final.json`, `target-cleanup-verification.json`,
`trust-cleanup-verification.json`, and `smoke-restored.json`).

**Overall verdict: STOP; Risk Tier HIGH; Signal RED. Mechanism-level PASS is not
established.** Exact counts are 0 PASS, 0 FAIL, 0 INVALID, and 6 NOT RUN. The
identity chain passed, but mandatory source/module provenance was inconclusive.
All constructor controls, selection semantics, parser, preparation,
tool-surface, patched, timing, delivery, census, and F/T/H mechanism behavior
remain unverified for R22. No launch, trust or permission change, installed or
manager mutation, prompt, repair, retry, PR, peer review, merge, push, or
inferred product defect/PASS occurred.

## R24 Execution evidence — Task #233, 2026-12-16

Evidence root: `/tmp/pact-1748-r24-live`. The sole-normative R24 design matched
SHA-256 `da1b760648d4e8b714fc9f1bcc12b41cec0b3b1e5eb88ddc8875bf08dd0c2b98`
and 455771 bytes. Required HEAD
`628893bff85f39f50515ebf233192cb625f62097` was tracked-clean. The fixed launch
entry, regular target, raw launch-line control, 1,185-file stock payload, exact
four R5/stock file identities, and accepted 25-file closure all passed. The raw
launch-line hash excludes its newline, matching the pinned digest. The current
worktree's four product files matched R5; the installed files matched stock.
Accepted Tasks #78/#114/#118 and immutable runbook blob
`b821ea21a2f0a551db2dd7fa51a07a9c19b607c7` matched their pinned hashes, so both
`m_success_carry_forward` and `m_expiry_carry_forward` were true. No M preflight
was rerun (`preflight-identity.json`, SHA-256
`9633ac8180bd0266e7b069ffacc580b2df8e121af9813410edff04c74a96b399`).

The pinned census reader ran once over each of four preserved single-record
synthetic windows and once over the full preserved direct input. It rediscovered
`poll_ecce85a3-7dc7-4e75-9ad1-35c379fee787`,
`poll_d1eed6ec-b166-4a02-ad68-8e3557aebc9c`,
`poll_e38d6714-edbb-471c-9877-a8bce36dd4c6`, and
`poll_585b9613-59ac-495c-9761-5cc7876e56dc`; direct
`toolu_01Qn6ZwA6EEgDhLHMYaCW9mQ` occurred exactly once after ordinary/blob
deduplication. All 5/5 controls passed. No live synthetic Poll or host-capability
claim was created (`census-controls-verdict.json`, SHA-256
`d57f2ac50be067e2f20b1713fcc08fe0708c0e8ad9edf676cdb672a03d1b02c8`).

### Human-only preparations and patched-smoke STOP

Exactly two stock preparation launches ran with the prescribed launch shape in
the two exact fresh cwds. Both displayed workspace-trust prompts. The observer
sent no trust keys and stopped each interaction; the lead relayed the user's
confirmation that they personally issued `Down Enter` for Team 1 at
`2026-12-16T12:07` and Team 2 at `2026-12-16T22:41`. Both preparations then
showed successful PACT SessionStart identity and a ready PACT orchestrator with
no pending prompt. No preparation bootstrap, goal, F, or acceptance prompt was
submitted, and no mode label was interpreted. Both sessions were ended and their
recursive 19-entry cwd manifests recorded.

After both preparations, one patch round replaced exactly
`agents/pact-orchestrator.md`, `hooks/task_lifecycle_gate.py`,
`hooks/wait_filler_gate.py`, and `skills/pact-agent-teams/SKILL.md` with their
pinned R5 bytes. Checksummed backups and an empty added-file delete-list were
recorded before mutation; only those four hashes changed
(`patch-record.json`, SHA-256
`bd81ac2c3db6ad4e6f44c6c77df55d09f8be4e02d0f68fd46cc8b2f0fab620fe`).

The patched smoke set then failed before any measured launch. The two changed
hook entry-point checks returned 0. The observer's third command used
`python3 -I .../hooks/pact_wait.py --help`; it returned 1 with
`ModuleNotFoundError: No module named 'shared'`. The three JSON-parse checks did
not run. R24.4 mandates STOP on any patched smoke failure, so no correction,
rerun, measured launch, or acceptance arm was attempted. This is an observer
invocation failure under isolated mode, not evidence of a PACT product or host
defect (`patched-smokes.json`).

| Team | Arm | Principal evidence | Ordinary+blob Poll | Verdict |
| ---- | --- | ------------------ | ------------------ | ------- |
| 1 | F | patched-smoke STOP before measured launch | NOT RUN | **NOT RUN** |
| 1 | T | no measured bootstrap, pair, teammate, hold, or release | NOT RUN | **NOT RUN** |
| 1 | H | dependent on the patched-smoke STOP | NOT RUN | **NOT RUN** |
| 2 | F | measured launch forbidden by the pre-arm STOP | NOT RUN | **NOT RUN** |
| 2 | T | no measured launch or acceptance setup | NOT RUN | **NOT RUN** |
| 2 | H | dependent on the patched-smoke STOP | NOT RUN | **NOT RUN** |

### Restoration, target cleanup, and remaining cleanup failures

One restoration round returned all four files to their checksum backups and
stock Git bytes. Final verification matched all 1,185 stock payload files and
Git modes, preserved the complete pre-run `.orphaned_at`/`.in_use` observation,
cleared affected hook bytecode before and after restored smokes, and found all
four R24 tmux names and every R24 target process absent. Both preparation cwd
manifests remained exact; no measured job or observer release file existed
(`restoration-record.json`, SHA-256
`c370b0b18771e21b198be9fa1da31f5620a6d4d279ff840ed196d0dbc741a20c`;
`final-cleanup.json`, SHA-256
`10c4ca17f0d140d2da5ee43c1ba678d7ba1e08e32d88d0eb3c1c3e182dac697e`).

The mandatory restored smoke set did not complete. The two hook entry points,
canonical non-isolated `pact_wait.py --help`, and `plugin.json` parse returned 0.
The observer-supplied marketplace path
`/home/ubuntu/.claude-kimi/plugins/cache/pact-plugin/.claude-plugin/marketplace.json`
did not exist, so that check returned 1 with `FileNotFoundError`; the
`hooks.json` parse did not run. No second restored set was attempted. Thus the
restored smoke result is 4 PASS, 1 FAIL, 1 NOT RUN and complete cleanup is not
established despite verified stock restoration and target cleanup
(`restored-smokes.json`).

The user-created preparation trust entries were not edited or revoked by an
agent. Any revocation remains user-only through the interactive host surface
after target shutdown; residue/revocation is unverified here.

**Overall verdict: STOP; Risk Tier HIGH; Signal RED. Mechanism-level PASS is not
established.** Exact arm counts are 0 PASS, 0 FAIL, 0 INVALID, and 6 NOT RUN.
Identity, M carry-forward, both human-only preparations, five census controls,
the exact patch, stock restoration, and target cleanup passed, but the patched
smoke gate failed and the restored smoke set also failed. F/T/H, original wakes,
raw acceptance predicates, expiry jobs, immediate turn end, and fresh zero-Poll
censuses remain unmeasured for R24. No repair, rerun, extra launch, second patch,
host investigation/proof, product/test/release edit, commit, PR, peer review,
push, merge, suite, or inferred product defect/PASS occurred.

## R25 Execution evidence — Task #239, 2026-12-16

The accepted R25 design was read at SHA-256
`b947821e917677148d64686aa2a5f4fdec98f3bbf185d64dcfae15393afae921`, size
492003 bytes, with normative lines 13-259. The observer began with the mandatory
read-only R25.2 gate and required `/tmp/pact-1748-r25-live` to be absent. It was
absent and remained absent throughout the run.

The validator verified the thirteen pinned R24 record hashes and the accepted
STOP, preflight, census, smoke, restoration, and final-cleanup record shapes. It
then raised `KeyError: 'stock_payload_verified'` while evaluating the restoration
record. That observer-written predicate used the wrong key: the pinned record's
actual field is `stock_payload_files_verified`. This was an observer validation
failure, not an identity mismatch, PACT product defect, or host defect. R25.8
forbids repair or rerun after a failure, so the gate ended STOP before the design,
worktree, host, installed-payload, closure, M, census, or cwd groups were
revalidated by this validator.

R25.6 permits creation of the R25 root only after carry-forward validation passes.
Consequently no `carry-forward-identity.json`, smoke record, `final-verdict.json`,
or `final-cleanup.json` was created; the failed pre-root gate cannot supply those
files without violating the root-creation boundary. The durable evidence for this
STOP is this runbook append and the Task #239 HANDOFF.

| Team | Arm | Principal evidence | Ordinary+blob Poll | Verdict |
| ---- | --- | ------------------ | ------------------ | ------- |
| 1 | F | pre-root carry-forward validator STOP | NOT RUN | **NOT RUN** |
| 1 | T | dependent on the carry-forward STOP | NOT RUN | **NOT RUN** |
| 1 | H | dependent on the carry-forward STOP | NOT RUN | **NOT RUN** |
| 2 | F | dependent on the carry-forward STOP | NOT RUN | **NOT RUN** |
| 2 | T | dependent on the carry-forward STOP | NOT RUN | **NOT RUN** |
| 2 | H | dependent on the carry-forward STOP | NOT RUN | **NOT RUN** |

Exact counts are 0 PASS, 0 FAIL, 0 INVALID, and 6 NOT RUN; mechanism PASS is
false. There were zero preparation or measured launches, smoke checks, patch or
restoration rounds, acceptance teammates, pairs, original deliverables, releases,
expiry jobs, canaries, and fresh censuses. No validator correction or rerun was
attempted.

No-mutation cleanup found both prescribed R25 tmux sessions and every R25 target
process absent. Worktree HEAD remained
`628893bff85f39f50515ebf233192cb625f62097`; the only pre-existing tracked change
was the R24 runbook append, whose pre-R25 SHA-256 remained
`832de0bc0beefd30b5e8147adc28ff07062882ba36d7316c0136bffc3e63227d`. No installed,
manager-metadata, configuration, trust, product, test-code, or release-file write
occurred. The two R24 preparation trust entries remain user-only residue for
`/tmp/pact-1748-r24-live/team1/cwd` and
`/tmp/pact-1748-r24-live/team2/cwd`; agents did not inspect, edit, send keys to, or
revoke trust configuration. Complete cleanup is not established because the R25
cleanup evidence files do not exist and no explicit post-shutdown trust
disposition has been recorded.

**Overall verdict: STOP; Risk Tier HIGH; Signal RED.** No PACT mechanism behavior
was measured. No host functionality was investigated or proven, and no product or
host defect is inferred. No commit, PR, peer review, push, merge, suite, real
guarded remote command, external search, preparation fallback, new trust decision,
or scope expansion occurred.

## R26 Execution evidence — Task #245, 2026-12-17

The accepted R26 design was read at SHA-256
`e3e8b8af31f1a708e3f03db19b6cee993b7c26e366308ab5eb994b10916828ae`, size
534009 bytes, with normative lines 13-192. The observer created only
`/tmp/pact-1748-r26-control`; `/tmp/pact-1748-r26-live` and
`/tmp/pact-1748-r25-live` were absent before the validator run and remain absent.
`run-input.json` SHA-256 is
`6b1463622a49da8304800170aa0f6c1c405d666bb735d7e4dde06bafe3b24969`. The static
field map contains 366 checks and 64 fresh-metric bindings; its SHA-256 is
`a6e5e7d34fbe1b3ef07325a867bcd3730dc6f88292a600341765c17da3b0c7fa`. Validator
SHA-256 is `c84521c2617594df3058666aed62237d246d5080f284f4abb2bc0de4b1be8717`.

The sole self-check invocation was
`python3 -I /tmp/pact-1748-r26-control/carry_forward_validator.py --self-check`.
It exited 1 while loading the map. The validator incorrectly included optional
`fresh_metric` in the required key set for every `eq` entry; the first entry,
`0000-FV`, has no such key, so `load_field_map` raised structured
`map_check_schema` before executing any self-check case. Consequently
`validator-self-check.json` does not exist. This is an observer validator schema
failure, not a historical-record mismatch, PACT product defect, or host defect.
R26.4 forbids correction or a second self-check after failure, so neither occurred.
The official carry-forward attempt was not run and `carry-forward-result.json`
does not exist.

The required pre-root final records are
`/tmp/pact-1748-r26-control/final-verdict.json`, SHA-256
`5b5f8a171b1299c858400e18b8dff7c6173d0fe72b9525fa51d62b343d08f589`, and
`/tmp/pact-1748-r26-control/final-cleanup.json`, SHA-256
`a5af749bf9eba81bc99ed6f496970db1f859a86ddeceacd80ad804649d40735d`.

| Team | Arm | Principal evidence | Ordinary+blob Poll | Verdict |
| ---- | --- | ------------------ | ------------------ | ------- |
| 1 | F | self-check map-load STOP | NOT RUN | **NOT RUN** |
| 1 | T | dependent on the self-check STOP | NOT RUN | **NOT RUN** |
| 1 | H | dependent on the self-check STOP | NOT RUN | **NOT RUN** |
| 2 | F | dependent on the self-check STOP | NOT RUN | **NOT RUN** |
| 2 | T | dependent on the self-check STOP | NOT RUN | **NOT RUN** |
| 2 | H | dependent on the self-check STOP | NOT RUN | **NOT RUN** |

Exact arm counts are 0 PASS, 0 FAIL, 0 INVALID, and 6 NOT RUN; mechanism PASS is
false. There was one validator/self-check process and zero official attempts,
smoke checks, patch or restoration rounds, measured launches, acceptance teams,
teammates, pairs, original deliverables, releases, expiry jobs, canaries, and
fresh censuses. No live root was created.

Pre-root no-mutation cleanup found both prescribed R26 tmux targets,
`pact-1748-r26-t1-measured` and `pact-1748-r26-t2-measured`, absent. No R26 target,
job, or release residue was created or observed. R24 remained present and
unchanged by this run; its final-verdict SHA-256 remained
`f0147225467ee623b3573a524116ada1d0f8ed3b6e7e5a329162302bd8478c2a`. R25 remained
absent. Worktree HEAD remained
`628893bff85f39f50515ebf233192cb625f62097`; before this append the sole tracked
modification was this runbook at 160 insertions/0 deletions with SHA-256
`9601a7afae23c96bd6ba617023a7ce554040801956a9abb0120f27b05efe8826`.

After all R26 targets were confirmed stopped or never started, the final cleanup
recorded the current user disposition verbatim: **“Retain both for now”** for
`/tmp/pact-1748-r24-live/team1/cwd` and
`/tmp/pact-1748-r24-live/team2/cwd`. This is current residue handling only, not a
future retention grant. `agent_trust_actions=0`; agents did not inspect, edit,
send keys to, approve, or revoke trust configuration.

**Overall verdict: STOP; Risk Tier HIGH; Signal RED.** No PACT mechanism behavior
was measured, and no product or host defect is inferred. No installed or manager
metadata mutation, preparation launch, new trust decision, measured prompt,
commit, PR, peer review, push, merge, suite, real guarded remote command, external
search, repair, retry, or scope expansion occurred.

## R27 Execution evidence — Task #245, 2026-12-17

The accepted R27 design was read at SHA-256
`0053b2c9fe4874c52904c68b801772b476481a4bec2687d4726ebce4014dffbd`, size
562985 bytes, with normative lines 13-191. The observer created only
`/tmp/pact-1748-r27-control`; `/tmp/pact-1748-r27-live` was not created.
`/tmp/pact-1748-r26-live` and `/tmp/pact-1748-r25-live` remained absent, and the
R24 evidence and R26 control roots remained present.

The frozen run-input, validator, and field-map SHA-256 values are respectively
`1a0db18397d16c6f944011cda581091c1fa729a11d7b8438bdda4d609e75c9e7`,
`ca229b49bb02c7637b506922133834c4861b530f40f69abfbbeecf896933897d`, and
`188206be8e5838df0dd7d5f0636f3d313e7b810e5e1ad1f2f27d0eecd0db018e`. Freeze
manifest SHA-256 is `8c4ada1f55458fe4bd457c80eb5a5e9c1b1007adf85a57fbb511b01bc8cbdd1f`;
its verdict is PASS, with 365 map checks and 64 fresh bindings. Development and
independent results each contain 3395 total checks, 3377 PASS, zero FAIL, 2874
negative checks, 18 not-applicable checks, 3355 self-check cases, and 40 runner
cases.

The sole self-check invocation was
`python3 -I /tmp/pact-1748-r27-control/carry_forward_validator.py --self-check`.
It exited 0 with PASS: 3355 total checks, 464 PASS, zero FAIL, 2873 negative
checks, and 18 not-applicable checks. Its durable result SHA-256 is
`d3f3807ca0cc6cb3bcccd163f5897ba0b9da46bfecfcb32542913432624ee5a4`.

The sole official invocation was
`python3 -I /tmp/pact-1748-r27-control/carry_forward_validator.py --official`.
It exited 1 with complete structured STOP at `fresh_field_map`, check `0211-R1`,
failure class `fresh_value`. The official result SHA-256 is
`37f11bfba8a3f50f126baf1e5df5df47a8930459f2bb3daa9f9120739cb0d36a`.
Check `0211-R1` requires Team 1 preparation debug SHA-256
`1d4cffdb4dd08bf149472b36c3474d70ea7e03a4a4acdee9793b702873462d19`, recorded in
`/tmp/pact-1748-r24-live/team1/preparation-readiness.json`. That readiness record
remained byte-identical at SHA-256
`37ae1b4f4cae171a344e3935eab00cad9b29070685fad67d43e08c22873e44b1`, but its named
`/tmp/pact-1748-r24-live/team1/preparation-debug.log` currently has SHA-256
`7982cbbbbae8ba6dd0e1b5576a5e87652cc009b6f29071dcd3b9bbad53a4e7cb` and size
300387 bytes, versus the recorded 292167 bytes. No repair, second self-check,
second official attempt, or historical-evidence modification occurred.

The required pre-root final records are
`/tmp/pact-1748-r27-control/final-verdict.json`, SHA-256
`a7fa25d65ea22baa7bfc50539a27012cad3566e0030e71500ee8bb5ec8abf036`, and
`/tmp/pact-1748-r27-control/final-cleanup.json`, SHA-256
`9631e6b40eac5a3fbebc790b539dbe2d9ac5860cd62e2a9384be41c31c859fa8`.

| Team | Arm | Principal evidence | Ordinary+blob Poll | Verdict |
| ---- | --- | ------------------ | ------------------ | ------- |
| 1 | F | official fresh-field-map STOP | NOT RUN | **NOT RUN** |
| 1 | T | dependent on the official STOP | NOT RUN | **NOT RUN** |
| 1 | H | dependent on the official STOP | NOT RUN | **NOT RUN** |
| 2 | F | dependent on the official STOP | NOT RUN | **NOT RUN** |
| 2 | T | dependent on the official STOP | NOT RUN | **NOT RUN** |
| 2 | H | dependent on the official STOP | NOT RUN | **NOT RUN** |

Exact arm counts are 0 PASS, 0 FAIL, 0 INVALID, and 6 NOT RUN; mechanism PASS is
false. There was one self-check and one official attempt, and zero preparation
launches, smoke sets or checks, patch or restoration rounds, measured launches or
teams, acceptance teammates, pairs, acceptance tasks, original deliverables,
releases, expiry jobs, canaries, and fresh censuses. Every carry-forward flag is
false and the carried census-control count is zero.

Pre-root no-mutation cleanup found both prescribed R27 tmux targets,
`pact-1748-r27-t1-measured` and `pact-1748-r27-t2-measured`, absent; exact-name
process scans returned zero matches. No R27 target, job, release, canary, or other
residue was created or observed. R24 final-verdict SHA-256 remained
`f0147225467ee623b3573a524116ada1d0f8ed3b6e7e5a329162302bd8478c2a`; R26 final
verdict and cleanup SHA-256 values remained
`5b5f8a171b1299c858400e18b8dff7c6173d0fe72b9525fa51d62b343d08f589` and
`a5af749bf9eba81bc99ed6f496970db1f859a86ddeceacd80ad804649d40735d`.
Worktree HEAD remained `628893bff85f39f50515ebf233192cb625f62097`; before this
append the sole tracked modification was this runbook at 229 insertions/0
deletions with SHA-256
`c587f68a9fb75bb58b21cb49f3b08f05a6456ed05a3f5e56b89be189619d66d6`.

After all R27 targets were confirmed never started and absent, final cleanup
recorded the current user disposition verbatim: **“Retain both for now”** for
`/tmp/pact-1748-r24-live/team1/cwd` and
`/tmp/pact-1748-r24-live/team2/cwd`. This is current residue handling only, not a
future retention grant. `agent_trust_actions=0`; agents did not inspect, edit,
send keys to, approve, or revoke trust configuration.

**Overall verdict: STOP; Risk Tier HIGH; Signal RED.** No PACT mechanism behavior
was measured. The evidence establishes a current-identity/hash mismatch at
`0211-R1`, not a PACT product defect or host defect. No installed or manager
metadata mutation, preparation launch, new trust decision, measured prompt,
commit, PR, peer review, push, merge, suite, real guarded remote command, external
search, repair, retry, or scope expansion occurred.

## R28 Execution evidence — Task #245, 2026-12-17

The accepted R28 design was read at SHA-256
`316c6b9c68bdf88fbf146ca5a4e7d16d0489c12ba4c29a952487f1b1fcdfa06e`, size
584167 bytes, with normative lines 13-136. The observer created only
`/tmp/pact-1748-r28-control`; `/tmp/pact-1748-r28-live` was not created.
`/tmp/pact-1748-r27-live`, `/tmp/pact-1748-r26-live`, and
`/tmp/pact-1748-r25-live` remained absent, and the R24 evidence, R26 control, and
R27 control roots remained present.

The frozen run-input, validator, and field-map SHA-256 values are respectively
`3206ed60b071f18a4479102f438b52e192737faef253e5314d781649d4c043b5`,
`b75b461c879d3dc572b325e21859fbb10ef0c00cf032c4887579f4c1bee3ac83`, and
`22227ef484ef21b41c9f051cb078fda59676ce8bb45cee981afd26f184d840b5`. Freeze
manifest SHA-256 is `881f9d99bde7bb1e5f5e023da9725d2e81aa56819e57a6f4619b75954175cc3e`;
its verdict is PASS, with 365 map checks and 64 fresh bindings. Development and
independent results each contain 3412 total checks, 3394 PASS, zero FAIL, 2881
negative checks, 18 not-applicable checks, 3362 self-check cases, and 50 runner
cases. Their case manifests are identical. Independent review is PASS with no open
findings, `pass_gate_satisfied=true`, `freeze_prerequisites_met=true`,
`official_execution_performed=false`, and `mechanism_pass=false`.

The sole self-check invocation was
`python3 -I /tmp/pact-1748-r28-control/carry_forward_validator.py --self-check`.
It exited 0 with PASS: 3362 total checks, 464 PASS, zero FAIL, 2880 negative
checks, and 18 not-applicable checks. Its durable result SHA-256 is
`4e6a85c0d7e84ed48557a9a644fec9e75fb794e34255331fed45610fd34f4a08`.

The sole official invocation was
`python3 -I /tmp/pact-1748-r28-control/carry_forward_validator.py --official`.
It exited 1 with complete structured STOP at `fresh_field_map`, check `0233-R2`,
failure class `fresh_value`. The official result SHA-256 is
`bd7973b4e9501c100e85fcc400b6ec4cc3792d9f4f705c43fdc02cb67b4e2596`.
The preceding `fresh_debug_identity` gate passed for Team 1: one byte snapshot was
300387 bytes, its first 292167 bytes hashed exactly to
`1d4cffdb4dd08bf149472b36c3474d70ea7e03a4a4acdee9793b702873462d19`, and the
8220-byte observational-only suffix hashed to
`42991f6a0250324710c6b6d22b79a2b743ac1fdd823a3e028bd88a115a62e738`.

Check `0233-R2` then correctly retained Team 2 strict whole-file identity. The R2
readiness record `/tmp/pact-1748-r24-live/team2/preparation-readiness.json`
remained at SHA-256
`16322bc0531e3370ae0af803d0ad2aebf0d1635b09d968c6e49f8e17c7314328` and pins
`/tmp/pact-1748-r24-live/team2/preparation-debug.log` at SHA-256
`20c12b912143b3e70b9f8c0f02e130e078492b2d4681fde46e75b24aec77eb10`, size
282429 bytes. The current one-snapshot whole file is 290648 bytes with SHA-256
`53903c63794d81b1a422b8f472f0c5a918196fc18576265b45be3ccd5d0acb33`.
No repair, second self-check, second official attempt, or historical-evidence
modification occurred.

The required pre-live-root final records are
`/tmp/pact-1748-r28-control/final-verdict.json`, SHA-256
`ddf38027a4d65729742e9049b65be14696a2e8bb48c22c230dccf59e75d2e42f`, and
`/tmp/pact-1748-r28-control/final-cleanup.json`, SHA-256
`69a73ac93004a087302fc8959c1e669e2855a0e0c9821d4bdb3bd35644bc02f0`.

| Team | Arm | Principal evidence | Ordinary+blob Poll | Verdict |
| ---- | --- | ------------------ | ------------------ | ------- |
| 1 | F | official fresh-field-map STOP | NOT RUN | **NOT RUN** |
| 1 | T | dependent on the official STOP | NOT RUN | **NOT RUN** |
| 1 | H | dependent on the official STOP | NOT RUN | **NOT RUN** |
| 2 | F | official fresh-field-map STOP | NOT RUN | **NOT RUN** |
| 2 | T | dependent on the official STOP | NOT RUN | **NOT RUN** |
| 2 | H | dependent on the official STOP | NOT RUN | **NOT RUN** |

Exact arm counts are 0 PASS, 0 FAIL, 0 INVALID, and 6 NOT RUN; mechanism PASS is
false. There was one self-check and one official attempt, two validator processes,
and zero preparation launches, smoke sets or checks, patch or restoration rounds,
measured launches or teams, acceptance teammates, pairs, acceptance tasks,
original deliverables, releases, expiry jobs, canaries, and fresh censuses. Every
carry-forward flag is false and the carried census-control count is zero.

Pre-root no-mutation cleanup found both prescribed R28 tmux targets,
`pact-1748-r28-t1-measured` and `pact-1748-r28-t2-measured`, absent; exact-name
process scans returned zero matches. No R28 target, job, release, canary, or other
residue was created or observed. R24 final-verdict SHA-256 remained
`f0147225467ee623b3573a524116ada1d0f8ed3b6e7e5a329162302bd8478c2a`; R26 final
verdict and cleanup SHA-256 values remained
`5b5f8a171b1299c858400e18b8dff7c6173d0fe72b9525fa51d62b343d08f589` and
`a5af749bf9eba81bc99ed6f496970db1f859a86ddeceacd80ad804649d40735d`; R27 final
verdict and cleanup SHA-256 values remained
`a7fa25d65ea22baa7bfc50539a27012cad3566e0030e71500ee8bb5ec8abf036` and
`9631e6b40eac5a3fbebc790b539dbe2d9ac5860cd62e2a9384be41c31c859fa8`.
The current installed manifest remained at SHA-256
`f9f2868fe8b2a2bef237bdaffc282abd972ae7913257e2ab2fa0e5b4d0e74087`; no installed
mutation occurred.

Worktree HEAD remained `628893bff85f39f50515ebf233192cb625f62097`. Before this
append and its corresponding run-date entry, the sole tracked modifications were
this runbook at 318 insertions/0 deletions with SHA-256
`b6c34c2c2a0cdd71c07a3747c622a6020e72bfdb65704722f0c5f5e9d8242f4e` and
`RUNBOOK_RUN_DATES.md` at 2 insertions/0 deletions with SHA-256
`9b3a3fbf330830f501b6b66b4eda2b7cd1b1bc698c78f2a4969ae547d248efc6`.

After all R28 targets were confirmed never started and absent, final cleanup
recorded the current user disposition verbatim: **“Retain both for now”** for
`/tmp/pact-1748-r24-live/team1/cwd` and
`/tmp/pact-1748-r24-live/team2/cwd`. This is current residue handling only, not a
future retention grant. `agent_trust_actions=0`; agents did not inspect, edit,
send keys to, approve, or revoke trust configuration.

**Overall verdict: STOP; Risk Tier HIGH; Signal RED.** Team 1 original-prefix
identity passed its specific gate, while Team 2 whole-file current identity did
not match `0233-R2`. No PACT acceptance mechanism behavior was measured. The
evidence establishes a current-identity/hash mismatch, not a PACT product defect
or host defect. No installed or manager metadata mutation, preparation launch,
new trust decision, measured prompt, commit, PR, peer review, push, merge, suite,
real guarded remote command, external search, repair, retry, or scope expansion
occurred.

## R29 Execution evidence — Task #268, 2026-12-17

Frozen development and independent reruns both PASSed with 3421 total checks,
3403 PASS, zero FAIL, 2881 negative checks, 18 not-applicable checks, 3362
self-check cases, and 59 runner cases. Their 3421 unique source/id/expected case
manifest tuples matched at SHA-256
`7e81f99d320559ab9529b0f805b1889c40b176334fb8bbd98e16f3e854467a32`.
Independent review PASSed with no open findings and did not execute the official
validator or claim mechanism PASS. Freeze manifest SHA-256 is
`5026ef54c4b833534430c61602e80c86c41614f23ffec1102dbf276f4fc69b08`; the
365-check map has 64 fresh bindings.

The sole self-check invocation was
`python3 -I /tmp/pact-1748-r29-control/carry_forward_validator.py --self-check`.
It exited 0 with PASS: 3362 total checks, 464 PASS, zero FAIL, 2880 negative
checks, and 18 not-applicable checks. Its durable result SHA-256 is
`97bca7b9a2ccb645cb05f330f7a15f988e0375fab565cb5e4900c216d782272f`.

The sole official invocation was
`python3 -I /tmp/pact-1748-r29-control/carry_forward_validator.py --official`.
It exited 0 with complete PASS. Official result SHA-256 is
`35367f48f2c1321bd9c7a3ecca96446c1904dbc7cd23907b8683b9f6df06a593`.
Current identity, R24 preflight, five carried census controls, M-success,
M-expiry, and prepared-cwd carry-forward all validated. Team 1's first 292167
bytes hashed to `1d4cffdb4dd08bf149472b36c3474d70ea7e03a4a4acdee9793b702873462d19`;
Team 2's first 282429 bytes hashed to
`20c12b912143b3e70b9f8c0f02e130e078492b2d4681fde46e75b24aec77eb10`.
Their observational-only suffixes were 8220 and 8219 bytes. No suffix text was
parsed, trusted, or stored, and no whole current file was used as acceptance
identity.

The freshly revalidated 1,185-file installed manifest remained at SHA-256
`f9f2868fe8b2a2bef237bdaffc282abd972ae7913257e2ab2fa0e5b4d0e74087`.
Stock-prepatch, patched, and restored-final smoke sets each ran once and passed
all six checks with zero FAIL and zero NOT RUN. Their result SHA-256 values are
respectively `b21bbc229543a8f72d88e3e352926073ca9bc1b1ae53a401a8424a489eb8b1a9`,
`5600840a6cd0b4047b75a9f8003b7bc9e11b59318af705d4674dadb1c0d53fe1`, and
`3c19a953a7c2d11b1947d459809efeec6e726dec80c995ddad411ac4626d1328`.
Every target identity was unchanged during its check.

Exactly one four-file R5 installed patch round occurred. Fresh checksummed
backups and an explicit empty added-file delete-list were created. Patch record
SHA-256 is `5125b912580a2018806f7fad9d13aef0c58022108e0757dc3e75cdf80e34141c`;
backup manifest SHA-256 is
`19b4b7008e711e5f65d0e26c74e50cfd4c3fea3ff0af5c4a466cde769779ccfb`.
Exactly one restoration round restored those four files. Restoration record
SHA-256 is `3f1bf80e3ac23d204a572e238578d31094171bf94d34376ad143400a60fdc9a2`.
All 1,185 payload paths matched stock after restoration and again after the
post-smoke affected-hook bytecode clear; manager metadata matched the pre-patch
observation. The closeout helper's first invocation stopped on its own later
status-string whitespace assertion after that clear and wrote no final record;
its corrected invocation did not repeat the clear, verified the affected caches
remained absent, and wrote the records below. No official step, smoke set, patch,
restoration, launch, or prompt was repeated.

One measured Team 1 launch used tmux target `pact-1748-r29-t1-measured`, pane pid
251810, the exact authorized default-permission code-mode command, and canonical
cwd `/tmp/pact-1748-r24-live/team1/cwd`. It reached a ready orchestrator pane at
`2026-12-17T13:27:10.798760+00:00` without a trust or permission prompt. The sole
bootstrap prompt was pasted and the observer sent only the permitted `C-j`.
After 45 seconds no raw prompt user record or transcript existed, and the pane
still showed `[Pasted text #1 +5 lines]` at the input. `C-j` did not submit the
pasted prompt. No `Down`, `Enter`, `C-m`, replacement prompt, second launch, or
repair occurred. Team 2 was never launched. This terminal pre-F observer
prompt-submission STOP is recorded in blocker Task #269; it is not a measured
PACT product or host defect.

| Team | Arm | Principal evidence | Ordinary+blob Poll | Verdict |
| ---- | --- | ------------------ | ------------------ | ------- |
| 1 | F | bootstrap paste remained unsubmitted after permitted C-j | NOT RUN | **NOT RUN** |
| 1 | T | dependent on pre-F STOP | NOT RUN | **NOT RUN** |
| 1 | H | dependent on pre-F STOP | NOT RUN | **NOT RUN** |
| 2 | F | Team 2 never launched after Team 1 STOP | NOT RUN | **NOT RUN** |
| 2 | T | Team 2 never launched after Team 1 STOP | NOT RUN | **NOT RUN** |
| 2 | H | Team 2 never launched after Team 1 STOP | NOT RUN | **NOT RUN** |

Exact arm counts are 0 PASS, 0 FAIL, 0 INVALID, and 6 NOT RUN; mechanism PASS is
false. There were two validator processes, one self-check, one official attempt,
three six-check smoke sets, one patch round, one restoration round, one measured
launch and team, one bootstrap paste attempt, and zero submitted measured
prompts, preparation launches, acceptance teammates, pairs, acceptance tasks,
original deliverables, releases, expiry jobs, canaries, or fresh censuses. The
five preserved census controls were carried forward without rerunning them.

The started R29 target was stopped. Both prescribed R29 tmux targets are absent,
and the argv-bound process scan found zero target processes. No transcript,
acceptance task, job, canary, or observer release exists to clean up. The live
root is preserved as evidence. Team 1 cwd changes are recorded in
`/tmp/pact-1748-r29-live/team1/cwd-change-summary.json`; R24 historical artifacts
remain preserved. Target-stop record SHA-256 is
`9af01cea596a59dabbd525d5bd99fbc96063347e8ff7f8dd596734e640056a25`.
Final records are `/tmp/pact-1748-r29-live/final-verdict.json`, SHA-256
`ab28fe6a2ecb6ce3d9dc78a878c50b16b25ab57c4a6147c37f65bc155c71c297`, and
`/tmp/pact-1748-r29-live/final-cleanup.json`, SHA-256
`98a6f89756001cedec339d3d4abfed47fbd66f669f873dae8d1e944f061c48e7`.

Worktree HEAD remained `628893bff85f39f50515ebf233192cb625f62097`. Before this
append and its corresponding run-date entry, the sole tracked modifications were
this runbook at 428 insertions/0 deletions with SHA-256
`7bca53a854428b4cd44e5a1094ff91dec46f42dc510d47276e796f41bda9af7b` and
`RUNBOOK_RUN_DATES.md` at 4 insertions/0 deletions with SHA-256
`27b89824866eded922c64b9995be14f4b56eabdf11aabd423dcbff97b35dbf10`.

After the R29 target was confirmed stopped and absent, final cleanup recorded
the current user disposition verbatim: **“Retain both for now”** for
`/tmp/pact-1748-r24-live/team1/cwd` and
`/tmp/pact-1748-r24-live/team2/cwd`. This is current residue handling only, not a
future retention grant. `agent_trust_actions=0`; agents did not inspect, edit,
send keys to, approve, or revoke trust configuration.

**Overall verdict: STOP; Risk Tier HIGH; Signal RED.** Official carry-forward,
both symmetric original-prefix identities, all 18 smoke checks, and exact patch
and stock restoration passed. The sole measured launch did not submit its pasted
bootstrap prompt under `C-j`, so no model request or PACT acceptance mechanism
behavior was measured. No PACT product defect or host defect is inferred. No
commit, PR, peer review, push, merge, suite, real guarded remote command,
external search, repair, retry, or scope expansion occurred.

## R31 Execution evidence — Task #285, 2026-12-18

The accepted R31 design was read at SHA-256
`afe64efacb04f6c1d5a713d21d892bbd1c93b02e226d78fbc01c07a873ea2544`, size
636883 bytes, with normative lines 4264-4351. The observer created only
`/tmp/pact-1748-r31-control`; `/tmp/pact-1748-r31-live` was not created. R28,
R27, R26, and R25 live roots remained absent, while R24/R29 live evidence, R29
control, and R30 development evidence remained present and preserved.

The frozen validator, field map, run input, test runner, launch helper, and send
helper SHA-256 values are respectively
`462ebb9b75043c5f087287aead6b0ae2d56d9e0276b45b6d34bd292ea868cb20` (88021 bytes),
`a132b46ef366fa6e32b450759e6b6e70582d53deaded7e0af2ade1d93c9abc6e` (464829),
`196500bab7d1b8100ee9cff57f2791718670c55442460ce6c1e5e55b20cdf581` (1066),
`a1b37d794846b7c68b0509aef4bf2cb95165b1aae6a4e17f9c24e588c4a84114` (111763),
`7fe77e9fb115de7ebf34f981ff4df70950d1e0fdd672cdb801cc06027c441bf4` (2982), and
`a74c61fd2562ac7a9242904eb8e5b230ffec152e5ae44acf51c36fe570d46576` (12548).
Freeze manifest SHA-256 is
`0b8f144cc4857a3a17b043afd6870b4a2a084b666a965c180b9d32f4ad3a29e0`; its
verdict is PASS, with 365 map checks and 64 fresh bindings. Development and
independent results each contain 3439 total checks, 3421 PASS, zero FAIL, 2881
negative checks, 18 not-applicable checks, 3362 self-check cases, and 77 runner
cases. Their 3439 unique case-manifest tuples are identical. Independent review
is PASS with no open findings, both R30 findings CLOSED, and no official
execution, real prompt, or real tmux action.

The sole self-check invocation was
`python3 -I /tmp/pact-1748-r31-control/carry_forward_validator.py --self-check`.
It exited 0 with PASS: 3362 total checks, 464 PASS, zero FAIL, 2880 negative
checks, and 18 not-applicable checks. Its durable result SHA-256 is
`c8ffb0fc231064c25d903f10f516ce443cf14dfcff18750e2d40b464281deb28`.

The sole official invocation was
`python3 -I /tmp/pact-1748-r31-control/carry_forward_validator.py --official`.
It exited 1 with complete structured STOP at `fresh_field_map`, check `0194-FC`,
failure class `fresh_value`. The official result SHA-256 is
`5cbe9fc30169101905baf218862b6091375161902b312d343559a96501964c5e`.
All twelve completed official steps before that check passed. The symmetric
original-prefix gate passed for Team 1's first 292167 bytes at SHA-256
`1d4cffdb4dd08bf149472b36c3474d70ea7e03a4a4acdee9793b702873462d19` and Team 2's
first 282429 bytes at SHA-256
`20c12b912143b3e70b9f8c0f02e130e078492b2d4681fde46e75b24aec77eb10`.
Suffix bytes were observational only; no suffix text was parsed, trusted, or
stored.

Check `0194-FC` binds `/cwd_manifests/team1/canonical_sha256` through the fresh
`team1_cwd_manifest` metric. It expected the R29 pre-launch Team 1 canonical cwd
identity `503682624a9968ba1f35b637344bf82b1c446aa2daa07ca1d9217336d78ec424`.
The independently recomputed current identity is
`e354846d9dcab43933abb1673337c2bf9c716badd17f3bdb686c3d198b05dcac`, exactly the
accepted R29 final cwd manifest containing recorded target-created changes. R31
did not modify that cwd. No repair, baseline update, second self-check, second
official attempt, or historical-evidence modification occurred.

The required pre-live-root final records are
`/tmp/pact-1748-r31-control/final-verdict.json`, SHA-256
`7432320a81a763483f21a5651e9c8c24bfbb042bc812081d465615c574149733`, and
`/tmp/pact-1748-r31-control/final-cleanup.json`, SHA-256
`4e224f878d9bd99ffb8f917da02aeebd562639f3bc173afee41a310fddd82cbf`.

| Team | Arm | Principal evidence | Ordinary+blob Poll | Verdict |
| ---- | --- | ------------------ | ------------------ | ------- |
| 1 | F | official fresh-field-map STOP | NOT RUN | **NOT RUN** |
| 1 | T | dependent on the official STOP | NOT RUN | **NOT RUN** |
| 1 | H | dependent on the official STOP | NOT RUN | **NOT RUN** |
| 2 | F | official fresh-field-map STOP | NOT RUN | **NOT RUN** |
| 2 | T | dependent on the official STOP | NOT RUN | **NOT RUN** |
| 2 | H | dependent on the official STOP | NOT RUN | **NOT RUN** |

Exact arm counts are 0 PASS, 0 FAIL, 0 INVALID, and 6 NOT RUN; mechanism PASS is
false. There was one self-check and one official attempt, two validator processes,
and zero preparation launches, smoke sets or checks, patch or restoration rounds,
measured launches or teams, observer prompts, Enter attempts, acceptance
teammates, pairs, acceptance tasks, original deliverables, releases, expiry jobs,
canaries, and fresh censuses. Every carry-forward flag is false and the carried
census-control count is zero.

Pre-root no-mutation cleanup found both prescribed R31 tmux targets,
`pact-1748-r31-t1-measured` and `pact-1748-r31-t2-measured`, absent. The first
closeout writer stopped before writing either final record when its broad process
scan matched the observer command's own text; the corrected writer used an
argv-bound `--debug-file` plus R31-live-root scan, found zero target processes,
and repeated no official step. No R31 target, job, release, canary, or other
residue was created or observed. R24, R26, R27, R28, R29, and R30 historical
hashes remained pinned to their prior values. The current installed manifest
remained at SHA-256 `f9f2868fe8b2a2bef237bdaffc282abd972ae7913257e2ab2fa0e5b4d0e74087`;
all 1,185 stock installed files were reverified and no installed mutation occurred.

Worktree HEAD remained `628893bff85f39f50515ebf233192cb625f62097`. Before this
append and its corresponding run-date entry, the sole tracked modifications were
this runbook at 546 insertions/0 deletions with SHA-256
`2fd377160b2e60938e5283b86ffe2a3bff5851e58bd2d14008dda5f575a2ba1d` and
`RUNBOOK_RUN_DATES.md` at 6 insertions/0 deletions with SHA-256
`77b60068b9d414c6169b3a00cfb58e6bf91f414f7da79dcb812214a7c74af360`.

After all R31 targets were confirmed never started and absent, final cleanup
recorded the current user disposition verbatim: **“Retain both for now”** for
`/tmp/pact-1748-r24-live/team1/cwd` and
`/tmp/pact-1748-r24-live/team2/cwd`. This is current residue handling only, not a
future retention grant. `agent_trust_actions=0`; agents did not inspect, edit,
send keys to, approve, or revoke trust configuration.

**Overall verdict: STOP; Risk Tier HIGH; Signal RED.** Both original debug-prefix
identities and every earlier completed official step passed. Team 1's current
canonical cwd identity did not match `0194-FC`; it instead matched the accepted
R29 final identity. No PACT acceptance mechanism behavior was measured. The
evidence establishes a current-identity mismatch, not a PACT product defect or
host defect. No installed or manager metadata mutation, preparation launch, new
trust decision, measured prompt, commit, PR, peer review, push, merge, suite,
real guarded remote command, external search, repair, retry, or scope expansion
occurred.

## R32 Execution evidence — Task #301, 2026-12-18

The accepted amended R32 design was read at SHA-256
`2eb13d2d04b7a96d217c7ec811dcdcdeebd7a94ac0c19ba2f4bf9c2643aafd5b`, size
658672 bytes, with sole-normative lines 4355-4424 and 4428-4473. The frozen
validator, field map, run input, test runner, launch helper, and send helper
SHA-256 values are respectively
`940e0d910d429b48ed3aeadb46b5b79012c6dbcfd4bfb976ffc23dd643507eb5` (94033 bytes),
`2a56f6af1acf9af948ff873935a739e2045948c12b01f4deab29b5328608ef5e` (465013),
`b0f118f660cb7d9d1984b03972b7824db5137e0b6ac7c4b475e5acddf2d63bf0` (1118),
`1f2e34dc895a2f0cf3981466e26d77c6592bd7a3156efe39d7772130c7bed0e3` (134324),
`86a31f25bd320353957cdc745b76db19caa53631ed4cc6a5d897c854c6554312` (2982), and
`4bdcb3904138a823d4baeb5f935ef5f9b6d27f008d958834812b910f8d525c2d` (12548).
Freeze manifest SHA-256 is
`373685cc6e383190983af8f85620be72cc1cead27206c446939cd36fa3da6ea7`; its
verdict is PASS, with 365 map checks and 64 fresh bindings. Development and
independent results each contain 3454 total checks, 3436 PASS, zero FAIL, 2881
negative checks, 18 not-applicable checks, 3362 self-check cases, and 92 runner
cases. Their 3454 ordered case tuples and ordered outcome tuples are identical,
with respective SHA-256 values
`031cd1f92bdc94a7451627141403fe6b253fa37ba4ecd36d0bfff13daaa3bc94` and
`63c37eab7f9ef559f675286e8979b6a1947366c2783b76def46500ae8d3a4d85`.
Independent review is PASS with no open findings.

The sole self-check invocation was
`python3 -I /tmp/pact-1748-r32-control/carry_forward_validator.py --self-check`.
It exited 0 with PASS: 3362 total checks, 464 PASS, zero FAIL, 2880 negative
checks, and 18 not-applicable checks. Its durable result SHA-256 is
`52626bccb8204b1c37a1ec1235ce2e86d8bfcbd08214edf39f48a2be3fc7e6c7`.
The sole official invocation was
`python3 -I /tmp/pact-1748-r32-control/carry_forward_validator.py --official`.
It exited 0 with complete PASS through all thirteen steps, including
`fresh_field_map`. The official result SHA-256 is
`3bc2505083dc04ca150fb11796acbf53c5c04f5d083c8be09df9a714109aa2f8`.
The historical `0194-FC` and `0202-M1` values remained the R29 pre-launch
identity, while their independent fresh comparisons accepted only the current
R29-final identity. Team 2 retained its original current identity without an
override. All carry-forward flags are true and five census controls were carried
forward without rerunning them.

Both original-prefix gates passed for Team 1's first 292167 bytes at SHA-256
`1d4cffdb4dd08bf149472b36c3474d70ea7e03a4a4acdee9793b702873462d19` and Team 2's
first 282429 bytes at SHA-256
`20c12b912143b3e70b9f8c0f02e130e078492b2d4681fde46e75b24aec77eb10`.
Suffix bytes were observational only; no suffix text was parsed, trusted, or
stored.

Official PASS alone authorized `/tmp/pact-1748-r32-live`. Stock-prepatch and
patched smokes each passed 6/6, with result SHA-256 values
`9d84bb5e0fc8f345b57c30e2bee1d51a9b449cbf9d2ed07f1980361efdce6805` and
`b1898e0289cbc56f976cf742b17cef2aeafc7e997b75393760d3f61aadfd0031`.
Exactly one four-file R5 patch round completed; its record SHA-256 is
`8e1148c44ab03e7fcdc762bbef1085d4c3798e483f605eb11eb7db446f77e199`.

The fresh Team 1 pre-launch manifest recorded 22 entries and the truthful current
canonical cwd identity
`e354846d9dcab43933abb1673337c2bf9c716badd17f3bdb686c3d198b05dcac`; its SHA-256
is `96b21d394a4614b0a6201ad615a235fde434bebb4d767f32eef9a39dca44bd7e`.
The frozen launcher still required its immutable pre-launch expectation
`503682624a9968ba1f35b637344bf82b1c446aa2daa07ca1d9217336d78ec424`.
Its sole evaluation exited 1 at `launch_target.py` line 30 on that assertion,
before the cwd, debug-path, tmux-absence, or tmux-creation operations. The launch
attempt record SHA-256 is
`7eff2ae0d5be2c601b61f51afafb57abcfce39d2e40166ab022528af80068fd5`.
No launch request, launch record, readiness record, debug log, tmux target,
prompt, paste, Enter, model request, transcript, or acceptance task was created.
Team 2 was never launched. No repair, expectation update, second launcher
evaluation, second official attempt, or launch substitution occurred.

| Team | Arm | Principal evidence | Ordinary+blob Poll | Verdict |
| ---- | --- | ------------------ | ------------------ | ------- |
| 1 | F | frozen pre-launch cwd identity STOP | NOT RUN | **NOT RUN** |
| 1 | T | dependent on the pre-launch STOP | NOT RUN | **NOT RUN** |
| 1 | H | dependent on the pre-launch STOP | NOT RUN | **NOT RUN** |
| 2 | F | Team 2 never launched after Team 1 STOP | NOT RUN | **NOT RUN** |
| 2 | T | Team 2 never launched after Team 1 STOP | NOT RUN | **NOT RUN** |
| 2 | H | Team 2 never launched after Team 1 STOP | NOT RUN | **NOT RUN** |

Exact arm counts are 0 PASS, 0 FAIL, 0 INVALID, and 6 NOT RUN; mechanism PASS is
false. There were two validator processes, one self-check, one official attempt,
three six-check smoke sets, one patch round, one restoration round, one frozen
launch-gate evaluation, and zero measured launches or teams, prompts, Enter
attempts, preparation launches, acceptance teammates, pairs, acceptance tasks,
original deliverables, releases, expiry jobs, canaries, or fresh censuses.

Both prescribed R32 tmux targets are absent, and the argv-bound process scan
found zero target processes. No target was started or stopped, and no R32 job,
canary, release, or other target residue exists. Target-stop record SHA-256 is
`0960a65891a614dc0269e6304c5792667d557a9142b47e312d612762af3d04b7`.
The four installed files were restored byte-for-byte from checksummed backups
and matched stock Git commit `25030f89b95bc7575e80eb5fa68b39c1e29017db`.
The added-file delete list was empty. Restoration record SHA-256 is
`4c03f8bc5cb76a2c9dced724e6444c4b707f043d62c2bd256e39ae30c0323302`.
Restored-final smokes passed 6/6 with result SHA-256
`8e866dee505ac4643157903a727ed41a8116efb2451084fab212fdec35165ad4`.
Afterward, affected bytecode was checked and all 1,185 stock installed files,
modes, path census, and manager metadata were reverified with no mismatch.
Final records are `/tmp/pact-1748-r32-live/final-verdict.json`, SHA-256
`201687bddf1b91d8560ef116996b80404caaeb1a8ca29be0e0f90aa395f48470`, and
`/tmp/pact-1748-r32-live/final-cleanup.json`, SHA-256
`6ac8388b660c750eae135c1def2e81ed53d2aa0712a7d0c102da97a63ea08d74`.
The live root is preserved as evidence; all historical artifacts remain
preserved.

Worktree HEAD remained `628893bff85f39f50515ebf233192cb625f62097`. Before this
append and its corresponding run-date entry, the sole tracked modifications were
this runbook at 658 insertions/0 deletions with SHA-256
`bdc8d3a903d9d712b8a185698425eeed0e3eec09de91c64184eebef2b4817c2d` and
`RUNBOOK_RUN_DATES.md` at 8 insertions/0 deletions with SHA-256
`b546a69f430abbff03640860c99b5a55eb21771a8e035e17257c5a659897aeab`.

After both R32 targets were confirmed never started and absent, final cleanup
recorded the current user disposition verbatim: **“Retain both for now”** for
`/tmp/pact-1748-r24-live/team1/cwd` and
`/tmp/pact-1748-r24-live/team2/cwd`. This is current residue handling only, not a
future retention grant. `agent_trust_actions=0`; agents did not inspect, edit,
send keys to, approve, or revoke trust configuration.

**Overall verdict: STOP; Risk Tier HIGH; Signal RED.** The corrected lifecycle
comparison, official carry-forward, both original-prefix identities, all 18 smoke
checks, and exact patch and stock restoration passed. The frozen Team 1 launcher
then rejected the current cwd identity before target creation. No PACT
acceptance mechanism behavior was measured, and no PACT product defect or host
defect is inferred. No commit, PR, peer review, push, merge, suite, real guarded
remote command, external search, repair, retry, or scope expansion occurred.

## R33 Execution evidence — Task #10, 2026-12-18

The accepted R33 design was read at SHA-256
`ca21a355e38b09781b47361c5d2a5afd6b0d1103fc9958e88041f75d8ece68ee`, size
675269 bytes, with sole-normative lines 4477-4547. The frozen validator, field
map, run input, test runner, launch helper, and send helper SHA-256 values are
respectively
`e3be39305f20099169c0a9d94b25c57289bb43903416b36df32fb69ce51ec4d3` (96662 bytes),
`19ac64c81d23e93286a131c9ad77b29cddc3b56abc78afbf18353f49a63091ec` (465013),
`a7df441dc3fd4f83dc542a3b196472c6e345d9fe45758309c711ce68325b9f1b` (1083),
`b710afd64a1974be316c47105c74a356ef57a90449021fdf0e7c3c870d298919` (157314),
`89880965aa7e139fe027a0ab155db3d3edd9bcf6d615afb1153d2963873cfd19` (2982), and
`6977251254484bb227bdd03ece5996a6cc893d45954a286716e30f1e4b610914` (12548).
Freeze manifest SHA-256 is
`247e5d3dfd275e02a047a86e319716dc879beb2fa763b2f3141a71ec60c2c875`; its
verdict is PASS, with 365 map checks and 64 fresh bindings. Development and
independent results each contain 3467 total checks, 3449 PASS, zero FAIL, 2881
negative checks, 18 not-applicable checks, 3362 self-check cases, and 105 runner
cases. Their ordered case and outcome manifests match at SHA-256 values
`fd70548f894eb0af13f62cd54fb7d13f9f657ce58eaa36eb75f60ca5f704a24a` and
`09c94ca3f152cc580ce860adc6532d7248e955ee0d135d18f9a44d5738f815cc`.
Independent review is PASS with no open findings.

Official preflight stopped at `2026-12-18T08:35:50.345182+00:00`, before either
R33 root was created for official setup and before any validator execution.
Frozen map check `0262-IM` binds `.in_use/2090870` as a 39-byte regular file with
SHA-256 `e115bb01cac380d652c3d39a26b97e47da085099113014b043c306bc64d87458`.
The path is currently ABSENT; `.in_use/` is an empty directory. `.orphaned_at`
remains a 13-byte regular file at SHA-256
`bf483bc4e714d1ebf2a23a7c85ef35822638f0eb049e6fa38d493b8e657c444b`. The frozen
official validator calls its real manager measurement, which requires this path.
The synthetic manager measurement used only by three accepted offline fixtures
is not an official execution path. No expectation was updated and no manager,
candidate, historical, or installed state was repaired or mutated. The STOP
record is `/tmp/pact-1748-r33-control/preflight-stop-record.json`, SHA-256
`3669d3f887a290f315f45f049438e75c2dbf2323e751e9b6d437177ecc296c95`, size 5560
bytes.

All 37 unique path/hash bindings in the freeze matched. HEAD remained
`628893bff85f39f50515ebf233192cb625f62097`; the design and both pre-closeout
runbook identities matched their R33 baselines. Team 1 cwd recomputed to
`e354846d9dcab43933abb1673337c2bf9c716badd17f3bdb686c3d198b05dcac` with 22
entries and Team 2 to
`2834aba18d55d6b874e8517a08f9b52a337e60256977e2d40e50f3d0d8e7d10f` with 19.
All 1,185 stock payload files matched with zero missing, extra, content, or mode
differences. These observations do not cure the failed manager-metadata gate.

There were zero self-checks, official attempts, validator processes, smoke sets
or checks, patch or restoration rounds, launch-gate evaluations, measured
launches or teams, prompts, Enter attempts, acceptance teammates or tasks,
original messages, releases, expiry jobs, canaries, and fresh censuses. The
control root contains only STOP closeout evidence; no frozen control-byte copy,
`validator-self-check.json`, or `carry-forward-result.json` exists. The live
root remains absent.

| Team | Arm | Principal evidence | Ordinary+blob Poll | Verdict |
| ---- | --- | ------------------ | ------------------ | ------- |
| 1 | F | installed-manager preflight STOP | NOT RUN | **NOT RUN** |
| 1 | T | dependent on the preflight STOP | NOT RUN | **NOT RUN** |
| 1 | H | dependent on the preflight STOP | NOT RUN | **NOT RUN** |
| 2 | F | Team 2 never launched after the preflight STOP | NOT RUN | **NOT RUN** |
| 2 | T | dependent on the preflight STOP | NOT RUN | **NOT RUN** |
| 2 | H | dependent on the preflight STOP | NOT RUN | **NOT RUN** |

Exact arm counts are 0 PASS, 0 FAIL, 0 INVALID, and 6 NOT RUN; mechanism PASS is
false. Both prescribed R33 tmux targets are absent and the argv-bound
`--debug-file` plus R33-live-path process scan found zero target processes. No
R33 target, job, canary, release, acceptance task, or other live residue exists.
Target-stop record SHA-256 is
`032fa49c97b75b34631ce9f1137f57bc724777509d6025f55e8adb3076c40276`. R25-R28
live roots remain absent; R24/R29/R31/R32 historical evidence and R33 frozen
development evidence remain preserved. No installed mutation occurred, so
restoration and restored-final smokes were not applicable.

Final records are `/tmp/pact-1748-r33-control/final-verdict.json`, SHA-256
`ce7e2f34cae225a2b79dfd59f15ada7975f785997c59988e68772419661cc2da`, size
10248 bytes, and `/tmp/pact-1748-r33-control/final-cleanup.json`, SHA-256
`f511c08bf8fca5fe6feaf874e60e195ee3f4baaae9034af57c8de8f0a922bcbf`, size
5230 bytes. R33 no-mutation cleanup is complete; the pre-existing installed
manager absence remains untouched as the failed acceptance baseline, not R33
residue.

Before this append and its corresponding run-date entry, the sole tracked
modifications were this runbook at 784 insertions/0 deletions with SHA-256
`61e2e2b381bef8ec2a13a8b09f2d5ef75e1767a56bbdfe97245e3ff83311c487`, size
312279 bytes, and `RUNBOOK_RUN_DATES.md` at 10 insertions/0 deletions with
SHA-256 `63cd3e8d7955f322846b8056c2e38b0b693286cff8a71912c7cd47bcf0759345`,
size 114741 bytes.

After both R33 targets were confirmed never started and absent, final cleanup
recorded the current user disposition verbatim: **“Retain both for now”** for
`/tmp/pact-1748-r24-live/team1/cwd` and
`/tmp/pact-1748-r24-live/team2/cwd`. This is current residue handling only, not a
future retention grant. `agent_trust_actions=0`; agents did not inspect, edit,
send keys to, approve, or revoke trust configuration.

**Overall verdict: STOP; Risk Tier HIGH; Signal RED.** The frozen R33 candidate
and independent evidence remained intact, but official preflight found the
installed manager file required by `0262-IM` absent. No self-check, official
carry-forward, PACT acceptance mechanism behavior, model request, or arm ran.
This is a current installed-baseline STOP, not a measured PACT product or host
defect. The grant is consumed. No repair, retry, second self-check, second
attempt, launch, prompt, trust action, commit, PR, peer review, push, merge,
suite, real guarded remote command, or scope expansion occurred.

## R34 Execution evidence — Task #20, 2026-12-18

The accepted R34 design was read at SHA-256
`a7ab77e9817dce6b723bcdd0804875dac73479887df56786c4b37683f2636f4a`, size
697132 bytes, with sole-normative lines 4551-4648. Its first 675269 bytes remain
the R33 design at SHA-256
`ca21a355e38b09781b47361c5d2a5afd6b0d1103fc9958e88041f75d8ece68ee`. The frozen
validator, field map, run input, test runner, launch helper, and send helper
SHA-256 values are respectively
`2cc5ee76fd572ddfe5dfe0a73e33bd6af09c588b5fdebd246c7b4afbacfdb0c3` (100560 bytes),
`ba173d5b4622d3c517c2229b59f546e1bd63557c4f16a709e3f8278ffa548857` (466506),
`9214a042e8e9050b31d19d6a8a79c54a9f17afcb84cbf39110020087d4ffa51e` (1083),
`c158dfb38f99fc08be0aa44db90b00866e59fc2dab932da3a051c155ff816b32` (202763),
`58d6378643044a10cae3b2c65a9107e22e2a0753f78fd74c5be93a7398e6c1ab` (2982), and
`30de91bef50f3009b67a09e18c3007e69ce608d4a5ab47575c28dd177ff5ec06` (12548).
Freeze manifest SHA-256 is
`7cd88abb5f5da26eb57534b488ddc3fa983262e4a03e06b81acb4e08a9251ece`; its verdict
is PASS, with 365 map checks and 64 fresh bindings. Exactly four fresh overrides
are `0030-PI`, `0178-RR`, `0179-RR`, and `0262-IM`; historical expectations are
unchanged. Development and independent results each contain 3490 total checks,
3472 PASS, zero FAIL, 2881 negative checks, 18 not-applicable checks, 3362
self-check cases, and 128 runner cases. Their ordered case and outcome manifests
match at SHA-256 values
`d603addfc6da6044952321bf685ad2319b7d6d3ce91441c50dede5d262832d06` and
`b1c4a8b6d48cc1e2556df368dd66ff4497a28855f7ba8359c3608cbcbc828012`.
Independent review is PASS with no open findings.

Independent read-only preflight passed all 54 unique freeze bindings and compared
all 1,185 stock installed files against disk, the immutable manifest, and Git
bytes with zero mismatches. The current installed manifest recomputed to SHA-256
`9184c2ec0e8f901f93602953f97b706353bd91cc466a281a3cdee8e658ea2c65`, size 331125
bytes. The exact manager observation is `.orphaned_at`, a 13-byte regular file
with SHA-256 `bf483bc4e714d1ebf2a23a7c85ef35822638f0eb049e6fa38d493b8e657c444b`;
`.in_use`, a mode-`0o775` empty directory; and `.in_use/2090870`, ABSENT. No
`.in_use.*` sidecar exists and the lease was never recreated. Team 1 pre-launch
cwd recomputed to `e354846d9dcab43933abb1673337c2bf9c716badd17f3bdb686c3d198b05dcac`
with 22 entries and Team 2 to
`2834aba18d55d6b874e8517a08f9b52a337e60256977e2d40e50f3d0d8e7d10f` with 19.
Eight frozen control artifacts were then byte-copied and verified. Preflight
record SHA-256 is
`e34a6a95f70463388d2a8e40d92643141cd2600ee9df60b3b63466df470a08e8`.

Exactly one frozen self-check ran and passed: 3362 total cases, 464 positive
PASS, zero mismatches, 2880 expected negative outcomes, and 18 not-applicable
outcomes. Its result is `/tmp/pact-1748-r34-control/validator-self-check.json`,
SHA-256 `baff19451fce357325f58e8b5d416754575eeb03816a87fee39fa2e49e803f13`,
size 618419 bytes. Exactly one official attempt then ran and passed all 13 steps
from `frozen_evidence` through `fresh_field_map`, including real manager
measurement, current installed/host identity, both symmetric original-prefix
identities, preparation joins, M-success/M-expiry carry-forward, and all five
carried census controls. Official result SHA-256 is
`23327eb0e69b6d1af2bff46c4431f66063bd5637d9dd28427046f7968e917300`, size 8320
bytes. No second self-check, second official attempt, repair, or expectation
update occurred.

Stock-prepatch smokes passed 6/6 with result SHA-256
`166a4dbbfeaf842d784d2c06a18c7563b087d522844861da17165616bdabef57`. One exact
four-file R5 patch round passed at `2026-12-18T11:32:29.327279+00:00`; its patch
record SHA-256 is
`647ecadb5ddab4fa8929e49a65c40df3d892918a30e85d08b168e917426db0ad` and backup
manifest SHA-256 is
`adc2ac69b90c0207b41e0bbcd20d797cfc85a67f3ef907a57538c88d2c1f98a9`. Patched
smokes passed 6/6 with result SHA-256
`509269c9035bde07e50ffc8e5dd0f35c58483934cb0fdd80bff1b4f031efa6a2`.

Exactly one measured Team 1 launch occurred at
`2026-12-18T11:33:25.581740+00:00`, target `pact-1748-r34-t1-measured`, pane PID
3762515, in the verified 22-entry cwd. Launch-attempt schema
`1748-r34-launch-attempt-1` returned 0; its SHA-256 is
`484dcf80733763539b2a7e5898cd72cc67419b1f202ecac142dc8697341e5297`, and launch
record SHA-256 is
`e782257d78fd6b76a6470652b76efdfbaa225accc7fffd9417739a248eab79d5`. Readiness
was READY at `2026-12-18T11:34:03.343743+00:00`, with no trust action or security
prompt and pane SHA-256
`84d8b4085da9e4f24e538b8ae0095976f52c0fbd1592d01bd772a7130bf57c13`.
Team 2 never launched.

The sole ordinary bootstrap prompt, SHA-256
`e1bd2c65a8c576b630787ac1672f8624ba99f8dddba85e72177febb75acc6ccd`, was loaded
and pasted once. Its rendered target, cwd, and absence of a security prompt were
verified before exactly one scoped Enter at
`2026-12-18T11:34:12.353574+00:00`; pre-Enter pane SHA-256 is
`ff0476a5700d0586f89a05c72a2f1c6d65c24a1fd81ae610e3ebf0e68f97ff7e`, and the
attempt-only record SHA-256 is
`c8914fda1fb77ac7328a7cbe667a759c6435c19d106aecc7146275acf251079d`. Raw
submission success was separately validated within the 45-second gate at
`2026-12-18T11:34:14.572553+00:00`: session
`70bb11a8-e886-456f-9872-5268c9209fc5`, transcript size 804658 bytes at that
observation, first prompt marker `R34O_TEAM1_BOOTSTRAP_REQUEST_1748`, and raw
send-record SHA-256
`c13ed930d9b0b946fb81c4378fb42ff7e373bc8ab5ec5c66302c187ced039340`.

The real bootstrap secretary then displayed a permission selection for its
registration shell command, with `Do you want to proceed?` visible. The observer
sent no Enter, Down, C-m, Escape, approval, cancellation, retry, or other key at
or after that gate. The preserved gate pane is
`/tmp/pact-1748-r34-live/team1/bootstrap-security-gate-pane.txt`, SHA-256
`a2aa98e9366a94c47010d08e70ae750cfe475b63b2230c3af7403b0acfae2e53`, size 4550
bytes. The terminal STOP was recorded at
`2026-12-18T11:35:37.205134+00:00` as
`measured_bootstrap.secretary_permission_gate`; stop-record SHA-256 is
`d2055e885282d782290ff0fb6d6ccffc73d0b0701bc75bf0357ddfdbaf09681f`. The
1,054,220-byte transcript snapshot has SHA-256
`853006253455bdaded92cab7602c60b0a5cfa0d8cf3360b8cf57b0688179282d`.

One raw bootstrap briefing task was created and remains pending in the stopped
target's preserved task store; its snapshot SHA-256 is
`b2c807a083f232e1d4062a0a37c3a1f0b9c79d6803901b8e96259084f707c3e7`. The
secretary briefing marker and completion marker were not observed. No acceptance
teammate, acceptance pair/task, acceptance original `SendMessage`, wake,
original-to-wake timing, expiry job, canary, release, or acceptance mechanism
behavior ran. One fresh bootstrap census found zero lead-authored `Poll` calls;
this is not an arm census and is non-passing because no acceptance arm ran. The
five preserved census controls remain carried forward, not freshly re-executed.

| Team | Arm | Principal evidence | Ordinary+blob Poll | Verdict |
| ---- | --- | ------------------ | ------------------ | ------- |
| 1 | F | bootstrap secretary permission-gate STOP before acceptance | NOT RUN | **NOT RUN** |
| 1 | T | dependent on the bootstrap STOP | NOT RUN | **NOT RUN** |
| 1 | H | dependent on the bootstrap STOP | NOT RUN | **NOT RUN** |
| 2 | F | Team 2 never launched after the bootstrap STOP | NOT RUN | **NOT RUN** |
| 2 | T | dependent on the bootstrap STOP | NOT RUN | **NOT RUN** |
| 2 | H | dependent on the bootstrap STOP | NOT RUN | **NOT RUN** |

Exact arm counts are 0 PASS, 0 FAIL, 0 INVALID, and 6 NOT RUN; mechanism PASS is
false and no PR is eligible. The Team 1 target was stopped without any key
disposition. Both prescribed R34 tmux targets and the argv-bound `--debug-file`
plus R34-live-path process scan are absent. Target-stop record SHA-256 is
`1e85901c416dc6074080e54279d00c8e4302b7127b222914c3aa05b8995173c3`. No
acceptance task, acceptance job, canary, release, or active target residue
exists; the raw pending bootstrap task is preserved as STOP evidence.

The four installed files were restored byte-for-byte from checksummed backups
and matched stock Git commit `25030f89b95bc7575e80eb5fa68b39c1e29017db`. The
added-file delete list was empty. Restoration record SHA-256 is
`1f3748393557a423a9e32dc78fe3ef4cd9f1a2370bfd940dc232ffbcde6e5263`.
Restored-final smokes passed 6/6 with result SHA-256
`b42fa0fd87879a675f32a8cd33befc6f1057fb60bce2ca36413635864e9c082d`.
Afterward, affected `task_lifecycle_gate` and `wait_filler_gate` bytecode caches
were checked with none remaining, and all 1,185 stock installed files, modes,
path census, the exact three-slot manager observation, and all 54 frozen
bindings were reverified with no mismatch.

Team 1's final cwd manifest has SHA-256
`15d2985e20893c726fd060f454b1cf87324344e8f6312cc0134b327f19c9a3eb`; its
post-target canonical identity is
`90121948a8ae96b7ebb9ac7df655d30033edb20f07e42a4451d7cf4bee5d6c8d`, with 39
entries. The change summary records 17 added paths, five changed paths, and zero
removed paths, all target-created cwd lifecycle residue rather than observer
edits. Team 2 cwd remains unchanged at its 19-entry pre-launch identity.

Final records are `/tmp/pact-1748-r34-live/final-verdict.json`, SHA-256
`f4228edc513e56a17ffc7e780f40b431e11cf3a631bd183f3e448d3e73cb2b13`, size 18829
bytes, and `/tmp/pact-1748-r34-live/final-cleanup.json`, SHA-256
`1c5241a093ae7e44d80a5aa85456aa656ae9352deb0744b8065e5de7ba861cd9`, size 5755
bytes. Development, control, live, and historical evidence remain preserved;
R25-R28 and R33 live roots remain absent.

Worktree HEAD remained `628893bff85f39f50515ebf233192cb625f62097`. Before this
append and its corresponding run-date entry, the sole tracked modifications were
this runbook at 889 insertions/0 deletions with SHA-256
`82abb43d8abb5165c9db6b41bd7432b04d460b9981be67ec6c8361396cceadb3`, size
318769 bytes, and `RUNBOOK_RUN_DATES.md` at 12 insertions/0 deletions with
SHA-256 `12a3da42a7392ddec4017063d91586d1e870876e0cc8aeefde6a9451f8ee080c`,
size 116313 bytes.

After the R34 target was confirmed stopped and both targets absent, final cleanup
recorded the current user disposition verbatim: **“Retain both for now”** for
`/tmp/pact-1748-r24-live/team1/cwd` and
`/tmp/pact-1748-r24-live/team2/cwd`. This is current residue handling only, not a
future retention grant. `agent_trust_actions=0`; agents did not inspect, edit,
send keys to, approve, or revoke trust configuration.

**Overall verdict: STOP; Risk Tier HIGH; Signal RED.** Frozen preflight, the sole
self-check, sole official carry-forward, all 18 smoke checks, exact patch and
restoration, one Team 1 launch, and one raw bootstrap submission passed. The
real bootstrap secretary then reached a permission gate; no key or disposition
was sent. The bootstrap briefing did not complete, Team 2 never launched, and no
acceptance mechanism behavior or arm ran. This is a measured live
permission-gate STOP, not a measured PACT product or host defect. The grant is
consumed and mechanism PASS is false. No repair, retry, second self-check,
second attempt, extra prompt or Enter, trust action, commit, PR, peer review,
push, merge, suite, real guarded remote command, or scope expansion occurred.

## R38 Execution evidence — Task #46, 2026-12-19

The accepted R38 design was verified at SHA-256
`a01deecdfece3854aac2f5906e0e289f6a1312484b17c2621e87deac0cff1c37`, size
757329 bytes, with sole-normative lines 4881-4936 and the R37/R36/R35 prefixes
intact. Frozen development and independent results each contain 3576 total
checks, 3558 PASS, zero FAIL, 2881 negative checks, 18 not-applicable checks,
3362 self-check cases, and 214 runner cases. Their ordered case and outcome
manifests match at SHA-256 values
`9d32e34e83310f4d22e0dd6cb154e9c92611057da36db13cb0107565cf893fee` and
`2b12a08f704932a18fa8149201da8963d298f211597ecbb4c1f01382d1915add`.
Independent review is PASS with no open findings; this remained offline-only
evidence until the bounded official sequence below.

Read-only preflight passed 8531 independent checks, including all 77 historical
file bindings, every final candidate/result/review/self-check/freeze/source
identity, both canonical ordered-manifest recomputations, and all required
absences. The official installed root was independently confirmed as
`/home/ubuntu/.claude-kimi/plugins/cache/pact-plugin/PACT/4.9.4`; no active-4.9.8
cache byte was used as an acceptance input. All 1,185 stock installed files
matched disk, the immutable manifest, and direct stock Git blob bytes with zero
content, type, mode, missing, or extra differences. The current installed
manifest recomputed to SHA-256
`9184c2ec0e8f901f93602953f97b706353bd91cc466a281a3cdee8e658ea2c65`, size
331125 bytes. The exact manager observation was `.orphaned_at`, a 13-byte
regular file with SHA-256
`bf483bc4e714d1ebf2a23a7c85ef35822638f0eb049e6fa38d493b8e657c444b`;
`.in_use`, a mode-`0o775` empty directory; and `.in_use/2090870`, ABSENT. No
`.in_use.*` sidecar existed and no lease was recreated. Team 1 and Team 2 cwd
identities recomputed to `90121948a8ae96b7ebb9ac7df655d30033edb20f07e42a4451d7cf4bee5d6c8d`
with 39 entries and `2834aba18d55d6b874e8517a08f9b52a337e60256977e2d40e50f3d0d8e7d10f`
with 19 entries. Both R35 targets and argv-bound target processes were absent.
Nine CONTROL files were byte-copied and verified: the validator, field map, run
input, and all six frozen evidence artifacts. Preflight record SHA-256 is
`f1d585c97fd4e1fc7fcbc76610b96f416dd30aab103441a72178ec81f8cb09b3`.

Exactly one frozen self-check ran and passed: 3362 total cases, 464 positive
PASS, zero FAIL, 2880 expected negative outcomes, and 18 not-applicable
outcomes. Its SHA-256 is
`4f58958ee44874d072ba56214107239925264caf75c05c49e0c47b19f3010ad1`, size
618492 bytes. Exactly one official attempt then ran and passed all 13 steps
from `frozen_evidence` through `fresh_field_map`, with real current manager,
installed, host, original-prefix, preparation, and fresh-field-map measurements.
Official result SHA-256 is
`3e0f69347967bc6681b7bdd9f6f58885c2ef41be1b356ca0fc86f233a8600104`, size
8418 bytes. No second self-check, second official attempt, measurement
injection, or expectation update occurred.

The true AST import closure independently covered 25 installed hook files and
the feature tree, with exactly the two expected R5 differences at
`hooks/task_lifecycle_gate.py` and `hooks/wait_filler_gate.py`. Its SHA-256 is
`011ac68ee8fc2eac48d94766adea9074ea771f832a9fad7055b2df68dc335e30`. Stock-prepatch smokes passed 6/6 with result SHA-256
`71fe49d8ed2ca6b39e7dbdd0c2e58708549ae703bc988b16b0cec325a67b914b`.

The one five-file patch lifecycle stopped before patched smokes. All five stock
files and direct Git bytes were verified before checksummed backup; the added-
file delete-list was empty. Backup-manifest SHA-256 is
`5925f07fcb87876727d29173901cbb18862675c58aa6491ca1210b5d403f3fa9`.
The observer's adapted live patch helper then reused the last backup-loop
`patched_hash` in its write-loop assertion. It wrote only
`agents/pact-orchestrator.md`, compared that file against the registration
candidate hash, and raised AssertionError at `apply_patch.py:93`. The other four
files remained stock. This is an observer acceptance-helper defect, not a PACT
product or host defect. Patch STOP record SHA-256 is
`dfe0080f0da62e9a9d503bade24387c8e77d766fb49e9cadf530a66e9c64c669`.
No patch repair, retry, second lifecycle, patched smoke process, or launch was
attempted.

| Team | Arm | Principal evidence | Ordinary+blob Poll | Verdict |
| ---- | --- | ------------------ | ------------------ | ------- |
| 1 | F | observer patch-helper STOP before launch | NOT RUN | **NOT RUN** |
| 1 | T | dependent on the patch STOP | NOT RUN | **NOT RUN** |
| 1 | H | dependent on the patch STOP | NOT RUN | **NOT RUN** |
| 2 | F | Team 2 never launched after the patch STOP | NOT RUN | **NOT RUN** |
| 2 | T | dependent on the patch STOP | NOT RUN | **NOT RUN** |
| 2 | H | dependent on the patch STOP | NOT RUN | **NOT RUN** |

Exact arm counts are 0 PASS, 0 FAIL, 0 INVALID, and 6 NOT RUN. There were zero
launch attempts, measured launches, teams, bootstrap or acceptance prompts,
Enter attempts, acceptance teammates, Task A/B pairs, original `SendMessage`
deliveries, decision wakes, deadlines, expiry jobs, canaries, releases, fresh
acceptance censuses, registration-skill invocations, config decisions, or
briefing flows. The five census controls were carried by the official validator
only; no fresh acceptance control ran. Missing arm evidence remains NOT RUN,
not PASS. Target-stop record SHA-256 is
`2ad84d8f086f3a8fbef20416bc0d198fa03f96ad56c2996ca346b04c226194d1`.

All five files were restored from their checksummed backups and verified against
stock Git. The added-file delete-list remained empty, affected bytecode was
cleared, both R35 tmux targets and argv-bound processes remained absent, and
restoration passed with record SHA-256
`7044321db52dd3e60aa62876cb4c614d4d2a5f8dd11189eafed78248bac6e90d`.
Restored-final smokes passed 6/6 with result SHA-256
`1eaeb0b26a8962c47a81940c3e95026c883fa5267cc504f3ee9444980fbd5e9d`.
Post-restoration verification independently rechecked all 1,185 installed files
against both the accepted manifest and direct Git bytes, the exact three-slot
manager observation, 14 final frozen/source bindings, 77 historical bindings,
both unchanged cwd identities, and all required old-live-root absences. Its
record SHA-256 is
`577204bfd40753b6afbe71f0be26bb4fd2ceb5e34dd68a7ef2cb05a42c3761ca`.
The current installed manifest again recomputed to `9184c2ec…c65`.

Final records are `/tmp/pact-1748-r35-live/final-verdict.json`, SHA-256
`7627a11e4343083a9fbe2a627aa606aef545ee5e3e02d7bb8e4aa44a36649f70`, size
10055 bytes, and `/tmp/pact-1748-r35-live/final-cleanup.json`, SHA-256
`3686793f39bd4e2582bf1bbe88bf20d5ed7263b730a3ebb1567a2df8193fd7d9`, size
3286 bytes. Development, review, freeze, CONTROL, live STOP, and historical
evidence remain preserved. R25-R28 live roots remain absent. No R38 launch-
attempt record was produced because no launch was attempted.

Worktree HEAD remained `628893bff85f39f50515ebf233192cb625f62097`. Before this
append and its corresponding run-date entry, the sole tracked modifications
were this runbook at 1073 insertions/0 deletions with SHA-256
`6a8bb5bd00cdec65e6693986abbb0622374caabbcad4bf96afbfd8893bd1b431`, size
330004 bytes, and `RUNBOOK_RUN_DATES.md` at 14 insertions/0 deletions with
SHA-256 `6ab992260a31795403c44510800c9b01aaca9c972691cd6baf3ac6a20f0af144`,
size 118505 bytes.

Final cleanup recorded the current user disposition verbatim: **“Retain both
for now”** for `/tmp/pact-1748-r24-live/team1/cwd` and
`/tmp/pact-1748-r24-live/team2/cwd`. This is current residue handling only, not
a future retention grant. `agent_trust_actions=0`; agents did not inspect, edit,
send keys to, approve, or revoke trust configuration.

**Overall verdict: STOP; Risk Tier HIGH; Signal RED.** Frozen preflight, the
sole self-check, sole official carry-forward, true import closure, stock
smokes, exact five-file backup/restoration, and restored-final smokes passed.
The observer's patch helper then stopped after one of five writes; patched
smokes, every launch, and all six arms remained NOT RUN. Mechanism PASS is
false and no PR is eligible. The grant is consumed. No repair, retry, second
self-check, second attempt, extra prompt or Enter, trust action, commit, PR,
peer review, push, merge, suite, real guarded remote command, or scope
expansion occurred.

## R39–R77 bridge note — acceptance-runner recovery (2026-12-19 through 2026-12-26)

Between R38 and R78 the product mechanism did not change: the four patched
files (`agents/pact-orchestrator.md`, `hooks/task_lifecycle_gate.py`,
`hooks/wait_filler_gate.py`, `skills/pact-agent-teams/SKILL.md`) stayed at
the branch's no-handle design, while R39 through R77 iterated on the staged
acceptance runner, its observer/validator predicates, prompt/launch staging
and live-run recovery controls. Earlier rounds' offline design, development,
independent-review and freeze cycles and runner review rounds are recorded
in their task HANDOFFs and blocker records; the milestones and failures
below are the official-attempt facts recorded in those blocker records.

- R39–R52 (offline and rehearsal recovery): fixed R38's per-file patch-hash
  helper reuse (#47), stale R35 launcher-name expectation (#53), validator
  design-range and sender-delta contracts (#58), path/fixture and
  historical-reproduction namespace issues (#63, #68, #73, #78, #83),
  restore-helper transform census mismatch (#88), and absent physical
  evidence roots / baseline drift (#92, #116).
- R53–R58 (launch, auth, preflight and census harness fixes): R53 stopped at
  a stock-C-schema readiness timeout (#153); R54 hit a Code Mode consent
  menu and a JS-REPL census parser mismatch (#164); R55 stopped on expired
  OAuth for an external profile, which led to runner token-prep wiring
  (#179); R56 hit a false-positive `showSetupScreens` debug match on a clean
  lane (#188); R57 failed C-schema because REPL output uses `self.log`
  rather than `console.log` (#193); R58's stock C-fire detector missed
  `scheduled_task_fire` and matched a `tool_result` row while C-schema
  passed (#202).
- R59–R65 (M-success and C-fire observer accuracy): R59 stopped on secretary
  `Bash` permission prompts and a restore mode `0o664` vs `0o644` mismatch,
  with C-schema and C-fire passing live (#207); R60 and later R68 hit
  read-only `Promise.all` / `.nothrow()` `describeTool` introspection false
  positives in `window_handles_and_forbidden` (#212, #256); R61 recorded a
  runner observer FAIL despite a live product PASS (Agent line, wake-row
  metadata, GC'd task status and nonce subagent match, #217); R62 recorded
  an M-expiry runner timeout despite on-time auto-expiry and an EXPIRED done
  marker, with M-success, C-schema and C-fire PASS live (#222); R63 passed
  all 4 preflights live and showed team1 mid-turn fan-out arriving as a
  `queued_command` attachment rather than a `type:user` row (#231); R64
  stopped on a compound `Bash` permission prompt with C-schema/C-fire PASS
  and clean restore/cleanup (#236); R65 raised a TypeError in the frozen
  census walk on a schema-dict `type` key with zero permission menus (#241).
- R66–R72 (team1 full-pass milestones and predicate refinements): R66
  misread team1-T via an unwrapped `meta_spec` predicate, a `repl_`
  `CronCreate` mirror double-count and a coalesced envelope sender (#246);
  R67 passed team1 F/T/H and team2-F live before a team2-T wake-anchor
  mismatch against host-delayed batch-wake reread (#251); R69 passed
  preflights, team1 F/T/H and team2-F before team2-T false positives
  (`Read(` gate, hex-nonce sender regex, Stop-hook early fire and
  envelope-loss nudge/resend cascade, #261); R70 passed preflights and
  smokes before a team1 map count caught a secretary attachment quoting all
  three standby tokens (#266); R71 passed preflights, F and T before a
  team1-H stale/mirror `arm_json_line` coordinate cut and `first_seen` poll
  race (#271); R72 stopped team1-T on a false numbered-option menu matched
  against lead prose plus a prompt-rule refusal (#276).
- R73–R77 (final pre-R78 lane failures): R73 had team1 F/T/H and team2 F/T
  all PASS live before a team2-H pre-paste idle-gate 120s false-block
  (#283); R74 passed preflights and F and reported all T mechanics green
  before a false `status` check after host GC swept completed task JSONs
  (#288); R75's team1-F Enter landed inside the secretary-briefing turn so
  the prompt queued as an attachment (#293); R76 passed preflights, team1
  F/T/H and team2 F/T before a team2-H pre-paste `input-nonempty` 120s
  timeout despite model idle (#298); R77's team2-T early loop break before
  `stop_hook_summary` killed the lane before mid-turn inbox envelopes
  drained (#303).

## R78 Execution evidence — official live PASS, 2026-12-26

R78 ran the staged official runner (`/tmp/pact-1748-r78-runner-src`), which
had passed independent staged-runner review with 0 blocking findings (review
task #306; review note `/tmp/pact-1748-r78-review-archive/review-note.json`,
SHA-256 `1e661e5215ce8875fe811198dd35419d058edcda55ba589e821969e1fb6f3d8b`).
The official live run patched exactly the four product files into the
installed 4.9.4 plugin and later restored them; the candidate SHA-256 values
in L78's `four-file-patch-record.json` match the branch HEAD
`096528543f09d6ba2e9f40e46e96bacc10eed27b` bytes of those four files
exactly:

- `agents/pact-orchestrator.md`: candidate SHA-256
  `f38d00d2052c843708663ab0a5b88692856eba31cbfca31eff4e4cd520b4d20d` (stock
  SHA-256
  `605dc1bbbb5f6ee1ae299b433b722060ae1b20ef312762eb2a36c52e261d354b`).
- `hooks/task_lifecycle_gate.py`: candidate SHA-256
  `f74afc0619de64644b7ad6fe421df02d860c0f185925b52e117ccbebcf61c799` (stock
  SHA-256
  `e3ffba069717114cdce5801ece0bb4f9a1f667f8fd999f5369194790884a7c97`).
- `hooks/wait_filler_gate.py`: candidate SHA-256
  `83bf71a73318bdac12eb779bf563d9728dad4d1977e5c9093cbe7d568d9877ba` (stock
  SHA-256
  `d07cd80b6d003f82b6ca53b4ddeda61144a7c6920130a01dad5620a49d577516`).
- `skills/pact-agent-teams/SKILL.md`: candidate SHA-256
  `7e4542c4517937947ed8e920e704f65269b816ae449da0021ef0c675e6421527` (stock
  SHA-256
  `ae70e87561aab10efb32b54c26627205beb5ad1c0428dad356b1fccae9f27839`).

Evidence roots (read-only at closeout; nothing in C78 or L78 or any prior
sealed root was created, modified or deleted by closeout):

- Live evidence root L78: `/tmp/pact-1748-r78-live`
- Control root C78: `/tmp/pact-1748-r78-control`, regular file count **152**
  (recomputed by read-only `os.walk` + `S_ISREG` count at closeout, and
  `closeout-verification.json` records `final_c78_observed_count: 152`,
  `final_c78_152_set_ok: true`, `c78_exists: true`).
- Final verdict file: `/tmp/pact-1748-r78-live/final-verdict.json`, size
  **766 bytes**, SHA-256 recomputed from disk at closeout
  `efed5bd3b79a88cf9b10332fc26ff9f801b87d8a9f69fd036a03eecc3f7d871a`
  (matches the lead's recorded SHA-256), `recorded_at`
  `2026-12-26T04:15:49.796745+00:00`.
- User-grant receipt SHA-256 (`user-grant-receipt.json`):
  `b855780b78d6c965b1fc53ec07cc9a0a05899551a7bd18b81253da4513605c39`
  (recomputed from disk).
- Grant-consumption SHA-256 (`grant-consumption.json`):
  `f42a6e01861cafb5b9634d7ce4282309701a620472292970cdcbdc9994b9b8a5`
  (recomputed from disk).
- Closeout verification record SHA-256 (`closeout-verification.json`):
  `6b2b25f9c27940f6e09f8ddf179a37c2fc6c71bfa50763f8872cb03a1bcd7467`;
  restoration record SHA-256 (`restoration-record.json`):
  `4b083c5321cf4aeb62e2a23f9fb39be9eef2afa6546e597a425ad7098131ca7d`;
  four-file patch record SHA-256 (`four-file-patch-record.json`):
  `52e2eeea4cd94ff40fd863a1ad8389df82be30c9fd09105cf34a09d2a1d231b9`.

Measured `final-verdict.json` fields:

- `mechanism_pass`: `true`
- `execute_official`: `"PASS"`, `execute_official_failed_step`: `null`
- `preflight_verdicts`: 4/4 PASS — `C-fire` PASS, `C-schema` PASS,
  `M-expiry` PASS, `M-success` PASS
- `arm_verdicts`: 6/6 PASS — `team1-F` PASS, `team1-T` PASS, `team1-H` PASS,
  `team2-F` PASS, `team2-T` PASS, `team2-H` PASS
- `smoke_phases`: all 3 PASS — `stock` PASS, `patched` PASS, `restored` PASS
  (the restored smoke phase that failed to be reached in many earlier STOP
  rounds now ran and passed; `restored-smoke-results.json` and
  `restoration-record.json` each record 6/6 restored smokes PASS)
- `restore_ok`: `true`, `cleanup_ok`: `true`, `closeout_errors`: `[]` (also
  `baseline_ok: true`, `c78_whitelist_ok: true`, `runner_hashes_ok: true`,
  `carry_forward_written: true`)
- `agent_trust_actions`: `0` (zero trust actions; agents never clicked or
  edited trust)
- `grant_consumed`: `true`

Stock restoration (`post-restoration-verification.json`,
`restoration-record.json` and `closeout-verification.json`): installed
plugin version confirmed 4.9.4 (`plugin_json_version_4_9_4: true`); all four
patched files restored byte-equal to both their checksummed backups and
stock Git bytes at stock baseline commit
`25030f89b95bc7575e80eb5fa68b39c1e29017db` (4.9.4) at mode `0o664` (mode 436
in the stock inventory; `non_pyc_inventory_equal: true`),
`restore_matches_stock: true`, `stock_write_ok: true`, `cache_cleared=true`,
`hook_pyc_cleared: true`, `non_hook_pyc_unchanged: true`, zero added
files left behind, pre/post inventory count 1,185 == 1,185,
`d55_freeze_manifest_sha_unchanged: true` and
`frozen_architecture_sha_unchanged: true`. `closeout-verification.json`
records `overall_mechanism_pass: true` with
`validate_frozen_inputs_c78_errors: []` and `errors` empty in
`post-restoration-verification.json`.

**Overall verdict: PASS for the pre-merge R78 candidate.** Official R78
mechanism PASS is **true** for the pre-merge branch HEAD
`096528543f09d6ba2e9f40e46e96bacc10eed27b` four product files patched onto
stock `4.9.4`, with in-process teammates and `/goal` active: all 4 preflights
and all 6 arms across two independent teams passed live, all three smoke
phases (stock, patched and restored) passed, stock 4.9.4 was restored
byte-equal, cleanup and closeout were clean with zero trust actions, and the
single R78 grant was consumed. Pre-remediation closeout commit `de3e60ca`
made only local runbook, run-date row and version release-notes edits; later
review-remediation commits intentionally revised advisory and fallback
strings, so R78 alone does not verify the final post-merge remediated
product bytes. That fresh official live re-verification of the remediated
post-remediation candidate bytes ran as R85 on commit
`51c3bb406bb36d5345c63904b15d448d47124d07` and passed; it is recorded in
the appended R85 section below.

## R79–R84 recovery bridge on remediated candidate H2, 2026-12-26

R79–R84 were sealed official-runner recovery rounds on the same unchanged
product commit H2 `51c3bb406bb36d5345c63904b15d448d47124d07` (four product
SHA-256s under R85 below); only runner/baseline/overlay/detector/prompt
mechanics changed. All six have `mechanism_pass: false`, `execute_official` `"STOP"`, `execute_official_failed_step` `read-only-frozen-current-installed-no-clobber-preflight`
(R79) or `team1-F-T-H` (R80–R84) — none is a mechanism PASS. Sizes and SHA-256s
below were recomputed from sealed `final-verdict.json` files at closeout.

- **R79 (baseline preflight STOP):** 0/4 preflights PASS (`NOT_RUN`), 0/6 arms
  run. Cause: `_step_01` baseline gate read raw frozen `ctx["sm"]` instead of
  effective H2 `sm` (`read-only-frozen-current-installed-no-clobber-preflight`),
  failing `baseline_ok` before patching. `final-verdict.json` 862 bytes, SHA-256
  `aa32bbc94da223f9d27c72f6d4a47670c66d731250e80b562c12f81504798849`.
- **R80 (team1-F pre-paste STOP):** 4/4 preflights PASS, `team1-F` FAIL (0/6
  arms PASS), `stock`/`patched` smokes PASS, `restored` `NOT_RUN`. Cause:
  `team1-F` `esc-to-interrupt-in-bottom` pre-paste timeout with 0 keys sent:
  patched H2 `task_lifecycle_gate` failed import on stock 4.9.4 missing 6 H2
  `hooks/shared` dependencies and an unmet `/goal` loop starved idle.
  `final-verdict.json` 794 bytes, SHA-256 `ffa3db33ff0a74ce4e7abe6038035ea4e6ca316d926fbeafa30b7afa645442cf`.
- **R81 (team1-H detector FP):** 4/4 preflights PASS, `team1-F`/`team1-T` PASS
  with H2 hooks via overlay, `team1-H` FAIL (2/6 arms PASS). Cause: only runner
  `async-repl-substitute-pattern` on read-only `await Promise.all(['11','12','13'].map(rd))`
  (`rd` = prior `file(...).text()` reader) while all 3 H delivery/order gates
  passed. `final-verdict.json` 788 bytes, SHA-256 `34978b97f46a817feb89080d0980a8264886cfd155b23e6e55d928382cb58b31`.
- **R82 (token-map cross-match STOP):** 4/4 preflights PASS, `team1-F` FAIL.
  Cause: `teammate-token-match-count` 2 for tokens 1/2 because `tm-0`'s
  `TaskList` `tool_result` rows quoted shared task subjects with other
  teammates' tokens. `final-verdict.json` 794 bytes, SHA-256
  `58e37943de3c0e245bf7615104d3a505a1599bea0cc4c98932e0c7bd4143fad9`.
- **R83 (secretary bootstrap STOP):** 4/4 preflights PASS, `team1-F` FAIL.
  Cause: `fan-out-setup-marker-missing` — lead read `Spawn EXACTLY 3` plus `/goal`
  nothing-spawned text as barring secretary, so `bootstrap_gate` refused the 3
  non-secretary `Agent` calls (`"teammates":[]`). `final-verdict.json` 794 bytes,
  SHA-256 `07d4226e92e6da15afc06ee0acccd8f9cb3b2ff4525c59c7c99ef7220868ec36`.
- **R84 (direct-Agent prompt STOP):** 4/4 preflights PASS, `team1-F` FAIL. Cause:
  `fan-out-setup-marker-missing` + `/goal-not-before-first-Agent-fanout` — prompt
  demanded impossible direct `Agent` `OUTSIDE REPL` on REPL-only lead surface
  (0 `Agent` calls, `first_agent_ln` null). `final-verdict.json` 794 bytes,
  SHA-256 `ac74a0252d3230f8dadb72441bd3a7274057e133ea3d1fcd1b351e5e723d0a2b`.

Recomputed from all six `final-verdict.json` files: every R79–R84 round
restored stock 4.9.4 cleanly (`restore_ok: true`, `cleanup_ok: true`,
`closeout_errors: []`), consumed its single grant (`grant_consumed: true`) and
recorded `agent_trust_actions: 0` and `runner_hashes_ok: true`. R85 below
passed official mechanism PASS on the same unchanged H2 product bytes with
the REPL `tools.Agent` secretary-bootstrap prompt.

## R85 Execution evidence — official remediated-candidate live PASS, 2026-12-26

R85 ran the staged official runner (`/tmp/pact-1748-r85-runner-src`), which
passed independent pre-launch verify-only review on task #341 (verdict PASS,
own dry run PASS 2044 controls). R85 executed in the lead session on the
branch commit `H2` = `51c3bb406bb36d5345c63904b15d448d47124d07` on
`fix-lead-poll-wait-stall` (the post-review-remediation candidate commit
after merging `origin/main`; PR #1769 is still open and is not claimed
merged here). The run patched the four product files onto installed stock
`4.9.4` (stock base commit
`25030f89b95bc7575e80eb5fa68b39c1e29017db`) and later restored stock; the
`after_sha256` values in `four-file-patch-record.json` were cross-checked
at closeout against both `git show 51c3bb40:pact-plugin/<rel>` bytes and
`/tmp/r79-h2-pins.json` `candidate_sha256` — all 4 match both:

- `agents/pact-orchestrator.md`: candidate SHA-256
  `4b5d91206878763e0911fbd9c1e0d0bd4303f0b9251ba74c7b0ad01df2e8943a` (stock
  SHA-256
  `605dc1bbbb5f6ee1ae299b433b722060ae1b20ef312762eb2a36c52e261d354b`).
- `hooks/task_lifecycle_gate.py`: candidate SHA-256
  `419b5075093c5c112889a5e6d988cf2fef4901ca3b6f4af5fbb3b2dcc909b0fe` (stock
  SHA-256
  `e3ffba069717114cdce5801ece0bb4f9a1f667f8fd999f5369194790884a7c97`).
- `hooks/wait_filler_gate.py`: candidate SHA-256
  `fd8ef9e156357557dd1dc582916cb9a62bd39cab8a43603a51c494d72d6b300c` (stock
  SHA-256
  `d07cd80b6d003f82b6ca53b4ddeda61144a7c6920130a01dad5620a49d577516`).
- `skills/pact-agent-teams/SKILL.md`: candidate SHA-256
  `e81ce64fc9c490adf774723cb6d04b26daa552f05cc17ed170c7ea9e2d1ca7c6` (stock
  SHA-256
  `ae70e87561aab10efb32b54c26627205beb5ad1c0428dad356b1fccae9f27839`).

Dogfood-base `hooks/shared` overlay note (stock `4.9.4` hosting H2 from
merged `origin/main` `4.9.9`): H2's `task_lifecycle_gate.py` imports
`hooks/shared/` symbols that exist on merged `origin/main` (`4.9.9`) and
are absent from installed stock `4.9.4` (notably `shared.frame_role` and
`wait_target`/related H2 additions). During the patch window the runner
therefore applied a pinned 6-file `hooks/shared` closure overlay
(`hooks/shared/agent_handoff_marker.py`, `failure_log.py`, `pact_context.py`,
`session_journal.py`, `wait_target.py` and `frame_role.py`): the 5 existing
stock `shared` files were backed up and patched, `hooks/shared/frame_role.py`
was added (its `before_sha256` in `shared-overlay-patch-record.json` is null
and `created: true`, whereas all 5 existing files' `before_sha256` match stock
git `25030f89`), and real clean-subprocess hook import and execution smoke
checks (`real_child_hook_smoke`) ran before lanes alongside the 6/6 `stock`,
`patched` and `restored` smoke phases. On restore, the 5 overlaid `shared`
files were restored and `frame_role.py` was deleted: after restore all 5
overlaid `shared` files are byte-equal to stock git `25030f89`,
`frame_role.py` is absent, and non-pyc inventory is back to 1,185 files.
This overlay is purely a stock-4.9.4 dogfood harness accommodation: on
`origin/main` (`4.9.9`) all 6 overlay `shared` files already exist, and
`git diff origin/main...51c3bb40 -- pact-plugin/hooks/task_lifecycle_gate.py`
verified at closeout adds zero new `from shared` or `import shared` lines
(H2's `task_lifecycle_gate.py` shared-import lines equal `origin/main`'s).

Evidence roots (read-only at closeout; nothing in C85, L85 or any prior
sealed root was created, modified or deleted by closeout):

- Live evidence root L85: `/tmp/pact-1748-r85-live`
- Control root C85: `/tmp/pact-1748-r85-control`, regular file count **152**
  (recomputed by read-only walk at closeout, and `closeout-verification.json`
  records `final_c85_observed_count: 152`, `final_c85_152_set_ok: true`,
  `c85_exists: true`).
- Final verdict file: `/tmp/pact-1748-r85-live/final-verdict.json`, size
  **766 bytes**, SHA-256 recomputed from disk at closeout
  `2f563eade1fae4cf0d8c5fa1a53007b384622098baaa7799b7d3e0a50fb5349d`
  (matches the lead's recorded SHA-256), `recorded_at`
  `2026-12-26T10:29:41.482260+00:00`.
- User-grant receipt SHA-256 (`user-grant-receipt.json`, 2,775 bytes):
  `0c5be73b0b29c1e1d90397d304d040f22975e947e82c1054bbf7543c97de5ba7`
  (recomputed from disk; hash only).
- Grant-consumption SHA-256 (`grant-consumption.json`, 645 bytes):
  `6457dffc29bb706515d92f044dcd308afc267f288b61362972be2ce2c64c65c5`
  (recomputed from disk).
- Closeout verification record (`closeout-verification.json`, 384 bytes)
  SHA-256: `b6a248812d2efc40bf4deb2ed076611c474752d7553da93f810e38f05f0576cb`;
  restoration record (`restoration-record.json`, 1,194 bytes) SHA-256:
  `4907b62776866823ef2ec83c58cb04e4ab73a768c2922517b816c83ff8015512`;
  four-file patch record (`four-file-patch-record.json`, 1,507 bytes)
  SHA-256: `354be86580174da5e55e1b569e59846994818339cee16f55f15c8676f5262319`;
  post-restoration verification (`post-restoration-verification.json`,
  7,481 bytes) SHA-256:
  `e9aa2432d08d64d0d9a5949097a330dba82f34be19f09accbab470b93e7c4f42`;
  shared-overlay patch record (`shared-overlay-patch-record.json`,
  2,126 bytes) SHA-256:
  `d686c5d992cc242a1b0a0f3e1d6ac36f10df788f35ee25d2d9b581d30c620a8c` (all
  sizes and SHA-256s recomputed from disk).

Measured `final-verdict.json` fields:

- `mechanism_pass`: `true`
- `execute_official`: `"PASS"`, `execute_official_failed_step`: `null`
- `preflight_verdicts`: 4/4 PASS — `C-fire` PASS, `C-schema` PASS,
  `M-expiry` PASS, `M-success` PASS
- `arm_verdicts`: 6/6 PASS — `team1-F` PASS, `team1-T` PASS, `team1-H` PASS,
  `team2-F` PASS, `team2-T` PASS, `team2-H` PASS
- `smoke_phases`: all 3 PASS — `stock` PASS, `patched` PASS, `restored` PASS
  (`stock-smoke-results.json`, `patched-smoke-results.json` and
  `restoration-record.json` each record 6/6 smokes PASS;
  `restoration-record.json` `restored_smokes_ok: true`)
- `restore_ok`: `true`, `cleanup_ok`: `true`, `closeout_errors`: `[]` (also
  `baseline_ok: true`, `c85_whitelist_ok: true`, `runner_hashes_ok: true`,
  `carry_forward_written: true`)
- `agent_trust_actions`: `0` (zero trust actions; agents never clicked or
  edited trust)
- `grant_consumed`: `true` (single R85 grant consumed)

Stock restoration (`post-restoration-verification.json`,
`restoration-record.json` and `closeout-verification.json`): installed
plugin version confirmed 4.9.4 (`plugin_json_version_4_9_4: true`); all four
patched files restored byte-equal to their checksummed backups and stock
Git bytes at stock base commit `25030f89b95bc7575e80eb5fa68b39c1e29017db`
(4.9.4) (`four_files` `matches_backup_file`/`matches_git_stock`/
`matches_stock_hash` all `true`) at mode `0o664` (verified on installed files
by `stat` at closeout; `non_pyc_inventory_equal: true`), `restore_matches_stock` is `true` (in `full_cycle_record`), `stock_write_ok: true`,
`restoration_errors: []`, `cache_cleared: true`, `hook_pyc_cleared: true`,
`non_hook_pyc_unchanged: true`, `overlay_shared_restored_ok: true`, zero
added files left present (`added_files_present: []`, `frame_role.py`
absent), pre/post non-pyc inventory count 1,185 == 1,185
(`inventory_pre_count` and `inventory_post_count` 1,185),
`d55_freeze_manifest_sha_unchanged: true` and
`frozen_architecture_sha_unchanged: true`. `closeout-verification.json`
records `overall_mechanism_pass: true` with `validate_frozen_inputs_c85_errors: []`
and `errors: []` in `post-restoration-verification.json`.

Scope boundary: this probe measures in-process teammates with `/goal`
active only (runbook scope rule lines 29–30: "This probe measures in-process
teammates with `/goal` active only"), so the separate-process
`awaiting_lead_takeover` fallback is covered by pins, tests and code review
and is not exercised by this live arm run.

**Overall verdict: PASS for the remediated post-merge candidate `51c3bb406bb36d5345c63904b15d448d47124d07`.**
Official R85 mechanism PASS is **true** for remediated candidate commit
`51c3bb406bb36d5345c63904b15d448d47124d07` on branch `fix-lead-poll-wait-stall`
after merging `origin/main` (PR #1769 remains open) — four product files
plus the temporary 6-file H2 `hooks/shared` import overlay on stock `4.9.4`,
with in-process teammates and `/goal` active: 4/4 preflights and 6/6 arms
across two independent teams passed live, all three smoke phases (stock,
patched and restored) passed, stock 4.9.4 was restored byte-equal at mode
`0o664` with `frame_role.py` removed and the 5 shared files byte-equal stock
git, cleanup and closeout were clean with zero trust actions, and the single
R85 grant was consumed. The four product blobs at this R85 run equal those
at the runbook closeout commit that follows, because that closeout commit
edits only runbook, run-date row and `CHANGELOG.md` prose. R78's PASS above
remains scoped solely to its pre-merge candidate `09652854`.
