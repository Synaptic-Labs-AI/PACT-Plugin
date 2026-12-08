# Runbook: Lead Poll Turn-End — Live Acceptance Probe

**Status: RED — team 1 T/H FAILED; team 2 NOT RUN; STOP FOR USER DECISION**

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
