# Runbook: Lead Poll Turn-End — Live Acceptance Probe

**Status: NOT RUN**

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

## 6. Evidence ledger — initially unexecuted

All measurement fields below are intentionally empty. Arm names and expected
values are procedure, not observations. Do not enter a date, count, latency, or
verdict until the corresponding raw evidence exists.

| Team | Arm | Run date (UTC) | Operator build / plugin / source revision | Raw transcript and census input paths, sizes, parser revision | Watcher launches/exits or foreground settlement evidence | Deliverables expected / observed | Lead-authored `Poll` expected / observed | `/goal` evidence | Delivery timestamps and resume latency (clock source) | User interrupts | Verdict |
| ---- | --- | -------------- | ----------------------------------------- | ------------------------------------------------------------- | ---------------------------------------------------------- | ------------------------------- | ----------------------------------------- | ---------------- | ------------------------------------------------------ | --------------- | ------- |
| 1 | F | | | | | foreground script settles / | at least one detected / | | | | |
| 1 | T | | | | | at least 3 teachbacks / | 0 / | | | | |
| 1 | H | | | | | at least 3 HANDOFFs / | 0 / | | | | |
| 2 | F | | | | | foreground script settles / | at least one detected / | | | | |
| 2 | T | | | | | at least 3 teachbacks / | 0 / | | | | |
| 2 | H | | | | | at least 3 HANDOFFs / | 0 / | | | | |

### Per-run evidence fields

- Permission grant and scope:
- Installed files verified against `git main` before backup:
- Patched import closure:
- Backup path and checksums:
- Added-file delete-list:
- Team/session identifiers and participating task ids:
- `/goal` and in-process teammate evidence:
- Census script/revision and raw census outputs:
- Deviations and explicit exclusions:

### Restore record

- Restored files:
- Added files deleted:
- `__pycache__` cleared:
- Backup-checksum verification:
- `git main` verification:
- Hook smoke commands and results:
- Restore completion timestamp:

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
