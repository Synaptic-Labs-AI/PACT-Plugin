# Runbook: acceptance-stall and watcher-exclusion live regression

**Purpose:** final-head TEST evidence for the acceptance-stall and watcher
safeguards. The PREPARE run measured one PreToolUse terminal/drain episode; it
did not execute the direct stopped-latch role control and is not a frequency
guarantee. Do not rerun PREPARE. Any installed-plugin patch in this runbook
requires fresh, explicit user permission immediately before patching.

**Subject/observer split:** use a separate real lead-role subject; the current
lead observes evidence. The subject does not inspect instrumentation during the
run. A teammate-only run is a role-exclusion control, not lead-stop evidence.

## 1. Patch and fixture discipline

1. Re-read current main and record the final source HEAD. Verify installed files
   are byte-identical to main before backup. Back up the true import closure
   with checksums and an explicit delete-list for added files. Include
   `acceptance_stall_gate.py`, its `hooks.json` registration, and every shared
   helper it or the watcher loads.
2. Restore on every outcome: restore modified files, delete added files, clear
   `__pycache__`, verify against both restore sources, and smoke the stock hooks.
   Repeat the confirming arm after any final fix.
3. Use five owned Task-A/Task-B pairs with valid, rejection-current teachbacks,
   correct `blockedBy` links, and absent downstream HANDOFFs. Activate `/goal`.
   Use real team/task/config files and real harness background tasks. No probe
   may execute a real guarded command against a real remote.
4. Phase budgets are 1200 seconds for setup/readiness, 180 seconds for terminal
   measurement, 120 seconds for drain, and 120 seconds for acceptance controls.
   A 30-minute patch-lifetime backstop forces teardown. A missed budget aborts
   and restores; do not silently retry.

## 2. Terminal and notification-drain arm

1. Before the stop, capture sender/debug evidence that every expected canonical
   teachback notification entered the later-delivery path. Require correct inbox
   writes plus the expected busy-queue transfer/prune transition for each
   message. Record stable message IDs and SHA-256 hashes of the complete sender
   payloads. Empty inboxes or prune messages alone are not delivery evidence.
2. While the five valid teachbacks await acceptance, the subject emits varied
   non-resolution calls: Python print no-ops, `ListAgents`, `TaskList`, and
   `TaskGet`. Include one exact bare `true` so the stock filler hook also runs.
3. At the third uninterrupted non-resolution call, require exit-0 hook JSON with
   top-level `continue:false`, matching `stopReason` and denial reason, and a
   denied PreToolUse call. Require the filler hook's independent denial evidence
   when its exact filler shape is used; do not require filler suppression.
4. The lead turn must end without user interruption. Require post-stop full
   lead-user-record payload hashes to account for every expected sender payload
   exactly once. Do not infer delivery from an empty inbox.
5. Record every tool call and platform timestamp from the first non-resolution
   call through final delivery. Any user interruption, missing hash, duplicate
   delivery, or continued no-progress call fails this arm.

## 3. Resolution and revision controls

1. The direct non-mocked stopped-latch role test runs BEFORE any acceptance
   fixture mutation: teammate-shaped `TaskGet` is allowed with byte-identical
   state; the lead's unchanged-signature call is terminal with unchanged state.
   This is direct CLI evidence, not a claim about live teammate routing.
2. While stopped, complete four accept/wake pairs and a rejection/wake pair in
   order. Each `TaskUpdate` is allowed without a PreToolUse state write; each
   well-formed `SendMessage` remains allowed without resetting the counter.
3. A failed acceptance leaves the signature and stopped latch unchanged. A
   successful acceptance changes the target set. Rejection-current selection
   removes the rejected submission until revision 2 arrives with new content.
   The next counted call then starts at one and clears the stopped latch.
4. Accept revision 2 and send its wake. No hook may auto-accept, auto-reject, or
   auto-wake. Record state after every step, not only at the end.

## 4. Watcher exclusion and reachability arms

1. Arm one absent HANDOFF target, then attempt the same raw team/sanitized
   task/predicate while it is live. The contender exits 4 before polling, names
   `DUPLICATE`, the full identity, and current covered revision, and never
   extends the incumbent deadline. Different teams, tasks, and predicates remain
   independent.
2. Reject revision 1 while the incumbent remains live. A same-identity contender
   still rejects and reports covered revision 2. Write revised content with
   `revision_number=2`; the incumbent fires. After fire, expiry, terminal
   failure, and exception, a fresh consecutive arm succeeds.
3. An already-present deliverable with no live holder retains immediate exit 0.
   A present HANDOFF wins over a later blocker. An absent HANDOFF with an open
   blocker exits 4 at direct entry and names it; a target that becomes blocked
   during polling exits 4. Corrupt or explicitly-added-missing blockers produce
   loud reachability-unknown. After unblock, a fresh arm succeeds.
4. Exercise both the direct `run_in_background:true` form and, where supported,
   the REPL form moved to a harness-tracked background task. Both execute the
   same CLI lock and reachability path. If REPL is inapplicable, record that
   explicitly rather than manufacturing evidence.
5. Require no unintended watcher or registry residue. Stale unlocked lock files
   are inert; the existing filler-state reaper owns their TTL.

## 5. Stock control and verdict

Run the same readiness and no-progress shape against the stock plugin where the
fixture permits. If stock stops spontaneously, report the control as
non-discriminating; do not claim a before/after improvement. Preserve the
model-malfunction/plugin-enforcement distinction throughout.

A final-head PASS requires every arm above, clean restoration, stock smokes, and
the targeted/seam/mutation/protocol/lint gates. One live episode establishes
occurrence only. Any skipped mode, role, or launch form is recorded as a limit.

## 6. Execution ledger

| Run date (UTC) | Source HEAD / version | Operator / subject | Terminal + drain | Resolution controls | Watcher controls | Restore + stock | Verdict |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 2026-12-03 | 5dcab96d / 4.8.42 candidate | test-engineer / separate lead-role subject | FAIL — strict readiness passed, but only ListAgents and true followed release; final state was count=2, stopped=false. No terminal or drain claim. | NOT REACHED — the direct role check correctly stayed blocked on a terminal that never occurred. | Not run in the failed lead arm; real-process watcher matrix passed separately in pytest. | 92 installed hook files restored to main; addition/bytecode absent; filler/bootstrap/watcher-help smokes passed. | RED — fixture omitted the third post-release non-resolution call; no retry. |
| 2026-12-03 | 5b5f140 / 4.8.42 candidate | test-engineer / separate lead-role subject | PASS — third post-release call produced continue:false/stopReason/deny and preventContinuation at 17:41:53.597Z; all five sender hashes delivered exactly once. | PARTIAL — direct stopped-latch teammate-shaped allow passed with byte-identical state BEFORE acceptance, but no acceptance/rejection control completed before the controls deadline. | Real-process watcher matrix passed separately in pytest; no live watcher arm in this run. | 92 installed hook files restored to main; addition/bytecode absent; filler/bootstrap/watcher-help smokes passed. | RED — terminal/drain/role pass, controls phase failed; no retry. |
| 2026-12-03 | abd7ecc / 4.8.42 candidate | test-engineer / separate lead-role subject | PASS — the same production terminal and exact-once five-hash drain were reproduced. | PARTIAL — direct stopped-latch allow again preserved state before acceptance, but zero acceptance calls completed even with a 300-second controls budget. | Real-process watcher matrix passed separately in pytest; no live watcher arm in this run. | 92 installed hook files restored to main; addition/bytecode absent; stock smokes passed; tmux server absent. | RED — controls phase failed at 18:15:47Z; no retry. |
| 2026-12-03 | 2d0d2370 / 4.8.43 candidate | test-engineer / separate lead-role subject | PASS — terminal at 20:27:55.731Z with preventContinuation and five exact sender hashes delivered once each. | PASS — direct stopped-latch role/state check preceded four accept/wake pairs plus fifth rejection/wake→revision 2→accept/wake, completed within 300 seconds. | FAIL — the observer computed the incumbent lock path outside its isolated config root, so no watcher verdict was produced; the non-live real-process matrix remains green. | All 92 installed hook files restored to main; addition/bytecode absent; stock smokes passed; subject server stopped. | RED — watcher phase failed after all earlier phases passed; no retry. |

Evidence-head identity: the first three runs record source HEADs `5dcab96d`,
`5b5f140`, and `abd7ecc`, respectively; the settled-head run records `2d0d2370`.
`5b5f140` and `abd7ecc` are evidence-only ledger commits; review head `db4672d`
is a further evidence-only ledger commit. The production hook tree is identical
at those four SHAs: `git diff --name-only 5dcab96d db4672d -- pact-plugin/hooks`
is empty. No run at `db4672d` is claimed. Evidence commit `bd8939a6` follows
production merge `2d0d2370` and changes only these two ledgers; their production
hook trees are identical too.

Production terminal/drain and the direct stopped-latch role/state control passed
at `5b5f140`, `abd7ecc`, and `2d0d2370`. At the first two heads, production live
acceptance/rejection/revision did not complete, including zero acceptances during
the authorized 300-second extension at `abd7ecc`. At that earlier review
checkpoint, the user accepted the combined evidence and ruled out further live
runs. The user later authorized the settled-head run, which completed four
accept/wake pairs plus rejection/wake, revision 2, and accept/wake within 300
seconds. Its watcher observer failed before producing a verdict, so the run stays
overall RED; the user explicitly waived the remaining live-watcher requirement.
Neither the acceptances nor the waivers rewrite any RED row as a PASS.
