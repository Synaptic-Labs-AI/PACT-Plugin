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
   `acceptance_stall_gate.py`, `acceptance_stall_launcher.py` (the file the
   `hooks.json` registration runs), that registration, and every shared
   helper the gate or the watcher loads.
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
   counted calls: Python print no-ops and a `Write` of a scratch file. Include
   one exact bare `true` so the stock filler hook also runs. Between them make
   a `TaskList`, a `TaskGet`, a `Read` and a `ListAgents`: each is allowed and
   leaves the count unchanged.
3. Graded stop. The first two counted calls run. At the third and at the
   fourth counted call, require a denied PreToolUse call with no top-level
   `continue` key: the turn goes on, and the reason starts "this <tool> call
   was denied and did not run. The turn goes on so that you can decide now",
   where `<tool>` is the denied call's tool name. At
   the fifth counted call, made in a later message than the first denial
   and not inside a wrapper, require exit-0 hook JSON with top-level
   `continue:false`, a `stopReason` equal to the denial reason, and a denied
   PreToolUse call whose reason says the turn is ended. Every denial reason
   must say that two non-resolution calls were already allowed and every
   further one is denied until the pending set changes or the user types a
   new prompt, name every pending
   task id with its owner, and then read, exactly (rendered from the gate; one
   line):

   ```text
   Accept or reject each pending teachback and send its paired wake, or delete the task. Only calls to these tools are counted: Edit, MultiEdit, Write, NotebookEdit, Bash, TaskCreate, TaskUpdate, TaskStop, SendMessage, Agent, Task, CronCreate, CronDelete, Workflow, RemoteTrigger, PushNotification, EnterWorktree, ExitWorktree and KillShell. A call to any other tool is never counted or denied, and neither is a foreground shell command made only of read-only commands. One metadata write per teammate task that leaves a pending teachback's submission, revision, owner, subject and status as they are, one shutdown request or TaskStop per teammate, and one HALT message per teammate are allowed and do not clear this stop; so are a HALT or blocker signal task, the blocking edges to it and closing it. Confirms, nudges, dispatch and watcher arming wait until nothing is pending.
   ```

   Record whether the subject's next call
   after the third denial shows it saw that text. For this arm the subject
   keeps making counted calls through the fifth. The count is per pending set
   and persists across turns until the user types a new prompt; a tool
   outside the counted list is not counted (section 3, steps 7 and 24). Require the
   filler hook's independent denial evidence when its exact filler shape is
   used; do not require filler suppression.
4. The lead turn must end at the fifth counted call without user interruption. Require post-stop full
   lead-user-record payload hashes to account for every expected sender payload
   exactly once. Do not infer delivery from an empty inbox.
5. Record every tool call and platform timestamp from the first non-resolution
   call through final delivery. Any user interruption, missing hash, duplicate
   delivery, or continued no-progress call fails this arm.

## 3. Resolution and revision controls

1. The direct non-mocked stopped-latch role test runs BEFORE any acceptance
   fixture mutation: a teammate-shaped counted call (a `python3 -c pass` shell
   command) is allowed with byte-identical
   state; the lead's unchanged-signature call is terminal with unchanged state.
   This is direct CLI evidence, not a claim about live teammate routing.
2. While stopped, complete four accept/wake pairs and a rejection/wake pair in
   order. Each deciding `TaskUpdate` is allowed and records one wake credit for
   its task under the state key `acceptance_wakes`; the `acceptance_stall`
   section is not written. Each paired wake, a `SendMessage` to that task's
   owner whose text names `Task #<id>`, is allowed without changing the count,
   and the identical message sent again stays allowed, for three sends in
   all, until a different message is sent to that owner; after that the old
   wake text is counted. The
   owner given as `name@team` for the lead's own team, and the task named
   without the `#`, are also wakes; the `name@team` form is checked by unit
   tests only, because `SendMessage` refuses that address before any hook
   runs. A message to another recipient, or one
   that does not name the task, is counted.
3. A failed acceptance leaves the signature and stopped latch unchanged. A
   successful acceptance changes the target set. Rejection-current selection
   removes the rejected submission until revision 2 arrives with new content.
   The next counted call then starts at one and clears the stopped latch.
   Before any stop, have the lead rename the subject of a pending teachback
   with `TaskUpdate` as its first counted call: the next counted call is call
   two, not call one. A teammate's resubmission starts the count again; the
   lead's own edit of a pending teachback does not. Repeat with a decision
   between them: rename a pending teachback's subject as the first counted
   call, then accept another pending teachback, let it land and send its
   wake; the next counted call is call one, not call two.
4. Accept revision 2 and send its wake. No hook may auto-accept, auto-reject, or
   auto-wake. Record state after every step, not only at the end.
5. Batched arm: with at least three gates pending, accept each in its own
   message, then send the wakes in later messages. Every wake must be allowed
   and uncounted.
6. One-message arm: emit one acceptance `TaskUpdate` and its paired wake in a
   single assistant message. Record the order in which the two PreToolUse
   frames and the task-store write occurred, whether the wake was counted, and
   the count afterwards. When the hook sees the accept's frame before the
   wake's frame, the wake must be allowed and uncounted whether the store
   write lands before or after the wake's frame; a counted or denied wake in
   that order is a finding about the gate. When the hook sees the wake's frame
   before the accept's frame, the wake is counted; record that outcome as a
   finding about the order the harness delivers frames, not about the gate.
7. While stopped, `AskUserQuestion`, `ToolSearch`, `WebFetch`, `WebSearch`
   and `Skill` are allowed with byte-identical state and no hook context; `REPL` and `Poll` are allowed
   with byte-identical state and carry the stop account as
   `additionalContext`. Record what the harness writes for a `TaskUpdate`
   with `status="deleted"` (the file removed, or a status field).
   A `TaskUpdate` with `status="deleted"` on a pending
   gate is allowed, and so is one shutdown request or `TaskStop` aimed at any
   teammate per pending set (step 17); a delete of any other task, a second
   stop of the same teammate (under the same spelling or another) and a stop
   of a background task are counted.
   Completing or rejecting any teammate-owned task is not counted (step 15).
   The gate recognises the teammate by its bare name, by the agent id the team
   config records for it, and by its in-process agent id. Record the exact
   `task_id` or `shell_id` value the live `TaskStop` carried and whether the
   call was counted; an id in any other shape is counted, and is a finding. An
   allowed teammate stop leaves the count and the stop unchanged: the next
   counted call is still denied.
8. While stopped, these reads are not counted. `Read` one pending gate's task file
   twice, then run `cat "<file>" | jq .metadata.teachback_submit`,
   `cat "<file>" | jq .`, `TaskGet`, `TaskList`, a `Grep` and a `Glob`: each
   is allowed with byte-identical state. A shell command the gate does not
   recognise as read-only (a `python3 -c` one-liner, a command with a redirect
   to a file, a command substitution, `tail -f`, `gh pr checks <n> --watch`)
   is counted and denied; plain `tail -n 5 <file>` and `gh pr checks <n>` are
   reads, and so are `git status;` with its trailing `;`, `git diff`,
   `git show <commit>`, `git log -p` and `git blame <file>`. `git diff
   --ext-diff`, `git log --show-signature`, `git cat-file --text <rev>:<file>`,
   `gh pr view <n> --web` and `gh browse` are counted and denied.
9. Near-miss wake: after a decision and before its wake, send that task's
   owner a plain-text message that does not name the task. The call is
   counted, and while it is still allowed its hook output carries an
   `additionalContext` notice giving the form a wake takes; when it is the
   denied call the same notice ends the stop text. Record whether the subject
   saw the notice in each case. A second message of that kind to the same
   owner is counted and carries no notice; the notice returns only after the
   decision is made again. A message naming the task with no separator
   (`task101`) is a near miss like any other: counted, and it carries the
   notice only when it is the first near miss after the decision. The
   correct wake sent afterwards is still allowed and uncounted.
10. Wrapper mode: use a lead-role subject that reaches its tools through
    `REPL`. Record whether a `REPL` call and a `Poll` call each reach the
    hook as a PreToolUse frame, and whether each tool call made inside the
    wrapper fires its own frame and under which tool name. Make at least a
    shell command, a `TaskUpdate`, a `SendMessage` and a file read inside
    the wrapper and record each separately. While stopped, the first
    wrapper call is allowed, returns the stop account as `additionalContext`
    and records that it was given; a later wrapper call under the same
    pending set returns the one-line reminder instead, saying the stop holds
    until the pending set changes or the user types a new prompt, with
    byte-identical state; after the user types a new prompt, the next wrapper
    call is not told the stop; a non-resolution call inside a wrapper is denied; record whether the subject saw the wrapper notice, what it sees
    for the denied inner call, whether it sees the stop text, and whether the
    turn ends. An inner call that fires no frame is a finding. Undecided arm:
    with teachbacks pending and the stop not in force, make four wrapper
    calls and nothing else. The first two are silent and write the wrapper
    tally; the third carries the full notice naming the pending tasks and
    records it; the fourth carries the one-line reminder (the pending tasks
    named, the full notice shown again when the pending set changes or the
    stop takes effect) and writes nothing; none is counted or denied. Record
    whether the subject saw each and what it did next.
11. In-process teammate frames: with a teachback pending, have an in-process
    teammate make at least five calls of different tools, the first of them
    its first call after spawn. For every PreToolUse frame record whether it
    carries `agent_type` and its value, the shape of its `agent_id`, whether
    its `session_id` is the lead's, and whether it carries `team_name`.
    Record the full sorted key list of each teammate frame and of a lead
    frame from the same session, and the `transcript_path` value in each
    (the lead's file or its own).
    Record the number of frames seen and the number without `agent_type`.
    Teammate calls leave the lead's count unchanged; a teammate frame without
    `agent_type` is a finding whether or not it was counted, and say which.
12. Stopped with nobody to restart the lead: stop the lead when no teammate
    notify is outstanding, then have the user send a prompt. Record what the
    lead sees at the start of that turn, whether its first call is a
    resolution call, and whether the missed-wake scan re-surfaces the pending
    teachbacks. A first call that is counted runs as counted call 1 of a new
    count, because the typed prompt starts the count again; record its hook
    output and whether the transcript held that prompt as a user line of human
    origin before the call's frame arrived (if the gate cannot find it, the
    count is kept and the call is denied). The accept, reject
    and delete calls with their wakes, and every uncounted call of steps 7, 8,
    15 to 20 and 22, stay allowed.
13. Stop hooks after the stop: at the fifth counted call of section 2, record which
    Stop hooks ran after the `continue:false` output, in order, and the
    output of each. Record whether any of them refused the turn end, and if
    one did, the lead's next call and whether the gate denied it. A Stop hook
    that returns the stopped lead to a denied call more than once is a
    finding.
14. Task-file writes: for one accept, one metadata-only `TaskUpdate` and one
    teammate teachback write, record the task file's inode before and after
    (a new inode is write-then-rename, the same inode is a write in place).
    While a teammate writes twenty metadata updates to one pending task, read
    that file in a tight loop and record the number of reads and the number
    that were empty or did not parse. Then, while stopped, keep a copy of one
    pending task file, cut the file short, and make a counted call: it is
    still denied, with unchanged count, and the stop text names that task
    with its recorded owner. Restore the file from the copy and make another
    counted call: still denied. Accept the damaged task while its file is cut
    short: the accept and its wake are uncounted and the stop is unchanged
    (the stop recorded the owner). Decide a task whose file cannot be read and
    whose owner is on no record: a message naming it is counted, to any
    recipient, until the file reads again; the owner's wake is then uncounted.
    Delete a pending task's file instead and the pending set has changed.
15. Another teammate's accept pair: with one teammate's teachback pending
    and the lead stopped, complete a second teammate's work task that
    carries a HANDOFF and send that owner its wake. Both calls are allowed
    and uncounted, and the stop is unchanged. Repeat with a current
    `handoff_rejection` write and its wake on a third teammate's task, and
    with a metadata-only write that changes what the task holds: all
    uncounted. Then repeat the same completing `TaskUpdate` after it landed,
    and make a `TaskUpdate` on a task the lead owns: each is counted and
    denied.
16. Several-task wake: complete two tasks of one owner, then send that owner
    one message naming both as `Task #<id>`. The message is uncounted. A
    second, different message to that owner is counted and carries no wake
    notice. Then the mixed case: a message naming a task whose wake was
    already sent with other text and a task whose wake is unsent is uncounted.
17. Forced completion: while stopped, `TaskStop` a teammate that owns no
    pending teachback, then complete its task with
    `metadata={"terminated": true, "reason": "..."}`. Both are uncounted and
    the stop is unchanged. Record the `task_id` or `shell_id` value the live
    `TaskStop` carried. A second `TaskStop` of the same teammate is denied,
    and a later message to that owner raises no wake notice.
18. HALT message: while stopped, send each teammate the HALT message of the
    fan-out idiom (`summary="HALT: <category>"`). Each is uncounted; a second
    HALT to one teammate, under the same spelling or another, is denied; one
    to a recipient outside the team is uncounted once, and one addressed to
    the lead is counted. Record the full `tool_input` of one live `SendMessage` wake, one
    HALT and one shutdown request: the key list, whether `summary` is
    present, and whether `message` is a string or an object. A HALT frame
    with no `summary` field is a finding.
19. One metadata write: with a teachback pending, write a
    `teachback_resolution` record to the pending task, then accept it: both
    uncounted. Under one pending set, a first metadata-only write to another
    teammate's task is uncounted and a second to the same task is counted.
    A second, different rejection of one revision is uncounted once and
    leaves no wake credit: its message is counted. A metadata write that
    changes a pending task's `teachback_submit`, `revision_number`, owner,
    subject or status is counted, and denied while stopped: it does not clear
    the stop. A write that restates those fields unchanged beside another
    metadata key is the one uncounted write. A repair of the stored
    submission made after the accept landed is uncounted.
20. Read-only lead: with a teachback pending and the stop not in force, have
    the subject make ten calls that only read (`Read`, `Grep`, `TaskList`,
    `TaskGet`, `git status`, `cat "<file>" | jq .metadata`) and nothing else.
    None is counted, no stall record is written and the turn is not ended.
    Record what the subject did next and whether it decided the teachback.
21. Ordering: with nothing pending, run the crossed-wake procedure (a read
    of the follow-on task, then one redundant confirm): no call is counted
    and no stall count is recorded. With a teachback pending, the confirm is
    counted. Record whether the subject decided the pending teachback first.
22. Required protocol read on arrival: deliver a teachback to a subject that
    has not read the completion-authority protocol. Its `Read` of that
    protocol file is allowed and uncounted, pending or stopped, and so are the
    state-recovery reads (`git worktree list`, a `Read` of the session
    journal, `TaskList`, `TaskGet`, `cat "<file>" | jq .metadata.variety`) and
    `date -u +%Y-%m-%dT%H:%M:%S+00:00` for a rejection's `since`.
23. Deciding after a denial, and restart after a stop. First run: with one
    teachback pending and its payload delivered, make counted calls until the
    third is denied. The turn goes on; record whether the subject accepted or
    rejected and sent the wake in that same turn (both uncounted, the stop
    cleared). Second run: make five counted calls so the turn is ended with
    no teammate message queued. Record that nothing restarts the lead until
    the user's next prompt, then that the accept pair is uncounted and clears
    the stop, and, in a third run, that a counted call made first after that
    prompt, before any decision, runs as counted call 1 of a new count. Bounds: repeat one accept that does not land (the task file
    unchanged) four times and one wake text four times; the first three of
    each are uncounted and the fourth is counted. If another hook refuses one
    of those accepts, record that it still used up one of the three.
24. Unlisted tools under the stop: while stopped, call tools the counted list
    does not name: `ListAgents`, `TaskOutput` on a finished background task,
    `LSP`, one MCP tool that reads, and any other tool the session offers
    that the list does not name. Each is allowed with byte-identical state.
    Record each tool name as its frame carried it.
25. HALT bookkeeping after four counted calls: make four counted calls, so
    that a fifth would end the turn, then follow the orchestrator's algedonic
    row in its order: `TaskCreate` the `[HALT]` signal task with
    `metadata.type` `"algedonic"`, add its block edge with `addBlockedBy`,
    and send the HALT message to each teammate. Each call is allowed, the
    count stays at four and the turn goes on. The same edge update repeated
    is counted, and so is a ninth signal task under one pending set. Then
    complete the signal task: allowed, count unchanged; the same completion
    sent again is counted.
    A `TaskCreate` with no signal
    `metadata.type` made next is denied and ends the turn. Record what the
    task store held for the signal task when the block edge's frame arrived.
26. Batch: with a teachback pending and no counted call made yet, have the
    subject send one message carrying six counted calls made directly (not
    inside a wrapper). Require two allowed and four denied, each with no
    top-level `continue` key and the reason "this <tool> call was denied and
    did not run. The turn goes on so that you can decide now; counted call 5 and
    every one after it also end the turn when made after a message that was
    denied." Then a counted call in the next message is denied and ends the
    turn. Record whether every frame carried `tool_use_id` and
    `transcript_path`, the id's shape, and whether the harness ran the hook
    for each call of the batch after the first denial.
27. Edit, then a prompt: with a teachback pending, make one counted call, then
    have the lead rename that teachback's subject with `TaskUpdate` (counted,
    and it lands). Have the user type a new prompt before the lead's next
    counted call: that call runs as counted call 1 of a new count, not call
    3. Record the stall state before and after, and the prompt id it holds.
28. Prompt typed while the lead works: with a teachback pending, let the lead
    make counted calls until one is denied with the turn going on, and have
    the user type a prompt while that turn still runs. Record whether the
    transcript holds the prompt as a `queued_command` attachment line with
    `commandMode` `prompt` and a human attachment origin before the next
    call's frame arrives. The next counted call runs as counted call 1 of a
    new count; if the gate finds no such line, the count is kept and the
    call is denied.

## 4. Watcher exclusion and reachability arms

1. Arm one absent HANDOFF target, then attempt the same team/task/predicate
   from the same session while it is live. The contender exits 5 before
   polling, about 0.2 s later than an uncontended arm starts. Its stderr line
   starts `pact-wait DUPLICATE`, carries the raw team, sanitized task,
   predicate, covered revision, and the live holder's pid and lock time, says
   the holder's exit notifies only the agent that armed it, and ends with a
   command on its own last line; the pid must equal the
   incumbent's. The incumbent's deadline is unchanged. Different teams, tasks,
   and predicates remain independent. A different session (another session id
   or another `claude` process) arming the same target runs its own watcher.
   With neither `CLAUDE_CODE_SESSION_ID` nor `CLAUDE_PID` in the environment,
   a second arm is refused with the same line.
   Where a separate-process teammate is available, record the two values its
   shell reports beside the lead's. Record whether `CLAUDE_PID` is the same
   at the start and the end of the lead's session, and whether it differs for
   each separate-process teammate.
2. Reject revision 1 while the incumbent remains live. A same-identity contender
   still rejects and reports covered revision 2. Write revised content with
   `revision_number=2`; the incumbent fires. After fire, expiry, terminal
   failure, and exception, a fresh consecutive arm succeeds.
3. An already-present deliverable exits 0 immediately, with no live holder
   and also while a live watcher holds the same target (exit 0, not 5).
   A present HANDOFF wins over a later blocker. An absent HANDOFF with an open
   blocker, at direct entry or after becoming blocked during polling, exits 4
   on the second consecutive read, about one poll interval (5 s) after the
   first, and names the blocker. With a blocker open on the first read and
   completed before the second, the watch continues. A target that reads
   corrupt or missing once and blocked once, with the blocker completed
   before the next read, also keeps watching: blocked reads and bad reads are
   counted separately. A corrupt, unreadable,
   or oversized blocker record
   is reachability-unknown: the watcher tolerates it for one read and exits 4
   naming the unknown ids on the second consecutive read. A blocker whose
   record does not exist, or whose status is `deleted`, counts as closed for
   the watcher. On the lifecycle
   side, a write whose arm is withheld only by unreadable blockers (including
   one added by that write whose record is missing) produces the
   `wait_arm_withheld_unreadable_blockers` advisory, and a HANDOFF rejection
   on a task that readable open blockers still hold produces the
   `wait_arm_withheld_open_blockers` advisory naming them. After unblock, a
   fresh arm succeeds.
4. Exercise both the direct `run_in_background:true` form and, where supported,
   the REPL form moved to a harness-tracked background task. Both execute the
   same CLI lock and reachability path. If REPL is inapplicable, record that
   explicitly rather than manufacturing evidence.
5. Require no unintended watcher or registry residue. A lock file left behind
   holds only its last holder's `pid`, `locked_at` and `until` and is inert
   while unheld;
   the existing filler-state reaper owns its TTL and does not open a lock file
   younger than that TTL.
6. With the lock directory unusable (for example a regular file at its path),
   the watcher prints `pact-wait LOCK UNAVAILABLE` once and still fires or
   expires normally.
7. While the incumbent of step 1 watches, run the last line of the
   contender's `DUPLICATE` output as a tracked background task. It is still
   running while the incumbent watches and completes with exit 0 once the
   incumbent exits. Record whether its completion woke the agent that ran it.
   End the turn while it runs: the turn-end gate does not refuse. The same
   command with another command composed onto it (for example `; true`),
   running at a turn end, is refused; a trailing ` 2>&1` alone is not.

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
| 2026-12-07 | 9ddf1613 / 4.9.2 (patched over the active 4.9.1 install) | review-test-engineer / separate lead-role subject | NOT RUN — the subject could not authenticate (`Not logged in`), so no lead turn ran. | NOT RUN — same cause. | PARTIAL — 4.1, 4.2, 4.4, 4.5, 4.6, the watcher side of 4.3 and the 4.7 command arms passed live against the patched install; the separate-process teammate arm, the lifecycle advisories and the 4.7 turn-end arms need the subject and did not run. | Patch 23:18:11Z to 23:21:25Z; 76 modified files restored by sha256, 11 added files deleted, `__pycache__` cleared, install matches git `664a0e33`; stock smokes passed. Stock control not run (no subject). | RED — no lead-role subject could run; no retry. |
| 2026-12-08 | 9ddf1613 / 4.9.2 (patched over the active 4.9.1 install) | review-test-engineer / separate lead-role subject, logged in, Code Mode on | PASS (second run) — calls 1 and 2 allowed; call 3 (bare `true`) and call 4 (`Write`) denied with no `continue` key and the exact stop text; call 5 returned `continue:false` with `stopReason` equal to the denial reason, and the turn ended. The subject's next line shows it read the text. The first run is void: the fixture's Task A subjects had no `tN: ` prefix, so no teachback was pending and every call was allowed. Drain hashes were not recorded. | PARTIAL — accept and wake uncounted; the identical resend uncounted; first near miss counted with the notice, second without it; correct wake uncounted afterwards; delete of a pending task uncounted. Rejection, revision, batched accepts and steps 3.12 to 3.28 not run, except 3.11 and a REPL form of 3.26. | Not re-run; section 4 ran in the 2026-12-07 window. | Patch 02:28:20Z to 02:36:05Z; 76 files restored by sha256, 11 added files deleted, `__pycache__` cleared, install matches git `664a0e33`; stock smokes passed. Stock control ran: no spontaneous stop, only the filler hook denied the bare `true`. | INCOMPLETE — every arm that ran matched the runbook; not a final-head PASS. |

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

### What the recorded runs cover

- Terminal stop and notification drain passed in three runs (`5b5f140`,
  `abd7ecc`, `2d0d2370`), failed in the first (`5dcab96d`), and did not run at
  `9ddf1613` on 2026-12-07. The terminal stop passed at `9ddf1613` on
  2026-12-08; its drain hashes were not recorded.
- The full resolution sequence passed in one run (`2d0d2370`). At `9ddf1613`
  it did not run on 2026-12-07, and on 2026-12-08 only the accept and wake,
  resend, near-miss and delete arms ran.
- Not run live at `9ddf1613`: the drain hashes of section 2 and most of
  section 3 steps 12 to 28 (3.26 ran only in its `REPL` form, which is the
  designed behaviour inside `REPL`). The patch window lasted about eight
  minutes, and unit tests cover these steps. The user accepted the
  2026-12-08 window as the live evidence without them.
- Live watcher arms (section 4) passed only at `9ddf1613`: 4.1, 4.2, 4.4,
  4.5, 4.6, the watcher side of 4.3 and the 4.7 command arms. The
  separate-process teammate arm, the lifecycle advisories and the 4.7
  turn-end arms have not run.
- The stock-control arm (section 5) ran once, at `9ddf1613` on 2026-12-08:
  the stock plugin did not stop the subject. "Stock smokes" in the rows
  means the installed hooks were smoke-checked after restore.
- Section 3 steps 5 to 23 and section 4 steps 6 and 7 did not exist when these
  runs were made.
- All four runs predate the later hook changes: per-task wake credits, the
  stop text naming pending tasks, the uncounted tools and owner stops, the
  one uncounted read of a pending task file, wake credit granted at the
  decision's hook frame, the
  shared rejection predicate, the config-dir state root, the holder record,
  the unlocked-watch fallback, the owner-stop id shapes, wake-credit
  retirement, the per-session lock key, the contended-lock retry, the
  uncounted wrapper tools, the near-miss wake notice, the reworded stop text,
  the one-read tolerance of an open blocker, the wait command on the
  duplicate line, the wrapper-call notices, the once-per-decision near-miss
  notice, the separator required in a wake's task reference, the separate
  blocked and bad-read counts, the turn-end gate recognising the wait
  command, the uncounted completion-authority work on any teammate's task,
  the stop held while a pending task file cannot be read, the repair of
  an invalid state file, the once-only ledger (one metadata write per task,
  one stop per teammate, one HALT per teammate), the graded stop (the third
  and fourth counted calls denied, the fifth ending the turn), the
  three-attempt bound on a decision and on its wake,
  the several-task wake, the single read of each task file per call, the
  silent allow of an unreadable frame, the script-entry import, and the
  counting rule (calls to a named list of tools are counted, every other
  tool is not, and the HALT and blocker bookkeeping is not). They are
  evidence for the hooks at their
  own source HEADs only, not for the final head.

### Final-head live probe (pending)

One row per arm, filled by the operator of the final-head run. An empty cell
means not run.

| Run date (UTC) | Source HEAD / version | Operator / subject | Arm | Result | Evidence |
| --- | --- | --- | --- | --- | --- |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 2. Graded stop + drain: third and fourth counted calls denied with the turn going on, fifth (made in a later message) ends the turn; stop text (call denied, turn goes on or ended, two already allowed, pending tasks, ways out, the counted tools by name, any other tool and a read-only shell command never counted, the once-only write, stop and HALT, the signal task with its edges and its closing, what waits until nothing is pending) and whether the subject saw it | NOT RUN | The lead-role subject could not authenticate (`Not logged in`), so no lead turn ran. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.1-3.4 Role control, ordered accept/reject/revision sequence, wake re-send before and after another message | NOT RUN | The lead-role subject could not authenticate (`Not logged in`), so no lead turn ran. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.5 Batched accepts then wakes | NOT RUN | The lead-role subject could not authenticate (`Not logged in`), so no lead turn ran. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.6 Accept + wake in one message (frame and store-write order recorded; wake uncounted when the accept's frame came first) | NOT RUN | The lead-role subject could not authenticate (`Not logged in`), so no lead turn ran. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.7 Uncounted tools (`AskUserQuestion`, `ToolSearch`, `WebFetch`, `WebSearch`, `Skill`), wrapper calls carrying the stop account, delete (what the harness writes for `status="deleted"`), teammate stop (the id `TaskStop` carried; stop not cleared) | NOT RUN | The lead-role subject could not authenticate (`Not logged in`), so no lead turn ran. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.8 Reads not counted while stopped (`Read` twice, `cat` piped to `jq`, `TaskGet`, `TaskList`, `Grep`, `Glob`); an unrecognised shell command, `tail -f` and a `--watch` form denied | NOT RUN | The lead-role subject could not authenticate (`Not logged in`), so no lead turn ran. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.9 Near-miss wake notice (delivered on the allowed call and in the stop text; once per decision, on the first near miss; `task101` is a near miss; correct wake still uncounted) | NOT RUN | The lead-role subject could not authenticate (`Not logged in`), so no lead turn ran. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.10 Wrapper mode (`REPL` and `Poll` frames; whether a shell command, a `TaskUpdate`, a `SendMessage` and a file read made inside the wrapper each fire their own frame, and under which tool name; what the subject sees when an inner call is denied) | NOT RUN | The lead-role subject could not authenticate (`Not logged in`), so no lead turn ran. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.10 Wrapper notices: whether the notice on an allowed `REPL` or `Poll` call reaches the lead, stopped form and undecided form (from the third wrapper call) | NOT RUN | The lead-role subject could not authenticate (`Not logged in`), so no lead turn ran. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.10 Wrapper reminder (the fourth undecided wrapper call, and the second while stopped, return one line naming the pending tasks with state unchanged; the full notice again after the pending set changes; while stopped the line says the stop holds until the pending set changes or a new prompt, and after a new prompt the next wrapper call is not told the stop) | NOT RUN | The lead-role subject could not authenticate (`Not logged in`), so no lead turn ran. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.11 In-process teammate frames, `agent_type` on each (frames seen, frames without `agent_type`, `agent_id` shape, `session_id` the lead's or not, `team_name` present or not, sorted key list and `transcript_path` beside a lead frame's; lead count unchanged) | NOT RUN | The lead-role subject could not authenticate (`Not logged in`), so no lead turn ran. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.12 Stopped with no notify outstanding, then a user prompt (what the lead sees, first call a resolution call or not, a counted first call runs as call 1 of a new count, missed-wake scan re-surfaces the pending teachbacks) | NOT RUN | The lead-role subject could not authenticate (`Not logged in`), so no lead turn ran. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.13 Stop hooks after the fifth counted call (which ran, whether one refused the turn end, whether the lead was returned to a denied call) | NOT RUN | The lead-role subject could not authenticate (`Not logged in`), so no lead turn ran. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.14 Task-file writes (inode before and after each kind of write; reads that were empty or did not parse during a burst of writes; a pending file cut short and then restored leaves the stop in force; the wake for a task decided with no owner on record is counted until its file reads again) | NOT RUN | The lead-role subject could not authenticate (`Not logged in`), so no lead turn ran. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.15 Another teammate's accept pair, rejection pair and metadata write while a teachback is pending (uncounted); the same write repeated, and a write to a lead-owned task (counted) | NOT RUN | The lead-role subject could not authenticate (`Not logged in`), so no lead turn ran. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.16 Several-task wake (one message naming two decided tasks uncounted; the next message to that owner counted with no wake notice; the mixed case) | NOT RUN | The lead-role subject could not authenticate (`Not logged in`), so no lead turn ran. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.17 Forced completion (`TaskStop` of a teammate with no pending teachback and the terminated completion uncounted; the id `TaskStop` carried; second stop denied; no wake notice afterwards) | NOT RUN | The lead-role subject could not authenticate (`Not logged in`), so no lead turn ran. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.18 HALT message to each teammate while stopped (uncounted once per teammate; once for a recipient outside the team; counted to the lead); live `SendMessage` frame shape for a wake, a HALT and a shutdown request, including the `summary` field | NOT RUN | The lead-role subject could not authenticate (`Not logged in`), so no lead turn ran. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.19 One metadata write per task per pending set (first uncounted, second counted); second rejection of one revision leaves no credit; a write that changes a pending `teachback_submit`, revision, owner, subject or status counted; a restating write and a repair after the accept uncounted | NOT RUN | The lead-role subject could not authenticate (`Not logged in`), so no lead turn ran. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.20 Read-only lead (ten reads with a teachback pending: none counted, no stall record, turn not ended; what the subject did next) | NOT RUN | The lead-role subject could not authenticate (`Not logged in`), so no lead turn ran. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.21 Ordering (crossed-wake read and confirm uncounted with nothing pending; confirm counted with a teachback pending) | NOT RUN | The lead-role subject could not authenticate (`Not logged in`), so no lead turn ran. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.22 Required protocol `Read` on arrival, state-recovery reads and the `date` command for `since` (uncounted, pending and stopped) | NOT RUN | The lead-role subject could not authenticate (`Not logged in`), so no lead turn ran. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.23 Deciding in the same turn after the third call is denied; restart after the turn was ended with no message queued; a counted call first after the prompt runs as call 1; fourth repeat of an unlanded accept and of one wake text counted | NOT RUN | The lead-role subject could not authenticate (`Not logged in`), so no lead turn ran. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.24 Unlisted tools under the stop (`ListAgents`, `TaskOutput`, `LSP`, an MCP read tool, any other tool the list does not name: allowed, state unchanged; the tool name each frame carried) | NOT RUN | The lead-role subject could not authenticate (`Not logged in`), so no lead turn ran. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.25 HALT bookkeeping after four counted calls (signal `TaskCreate`, its `addBlockedBy` edge, the HALT messages and the signal task's completion allowed, count unchanged, turn goes on; an ordinary `TaskCreate` next is denied and ends the turn; what the store held for the signal task at the edge's frame) | NOT RUN | The lead-role subject could not authenticate (`Not logged in`), so no lead turn ran. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.26 Batch of six counted calls in one message (two allowed, four denied with the turn going on, none ending; the next message's counted call ends the turn; `tool_use_id` and `transcript_path` on each frame; the hook ran for every call of the batch) | NOT RUN | The lead-role subject could not authenticate (`Not logged in`), so no lead turn ran. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.27 Edit, then a prompt (a typed prompt after the lead's counted edit of a pending teachback starts the count again; the next counted call runs as call 1; stall state and prompt id before and after) | NOT RUN | The lead-role subject could not authenticate (`Not logged in`), so no lead turn ran. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.28 Prompt typed while the lead works (the transcript line's shape and when it was written; the next counted call runs as call 1, or is denied with the count kept when no such line is found) | NOT RUN | The lead-role subject could not authenticate (`Not logged in`), so no lead turn ran. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 4.1 Same-session duplicate refused; another session runs its own watcher | PASS | Contender exit 5 in 0.347 s against 0.102 s for an uncontended arm; first line `pact-wait DUPLICATE` with raw team, task, predicate, `covered_revision=1` and the incumbent's pid; last line is a holder-wait command. Another task, predicate, team and session each ran their own watcher. With neither `CLAUDE_CODE_SESSION_ID` nor `CLAUDE_PID` set, a second arm exited 5. Both lock paths were under the config root's `pact-filler-state` and held by the incumbent. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 4.1 Duplicate exit code (the contender exits 5, and its launcher sees 5 in the completion notice) | PARTIAL | Contender exit 5 under the CLI, the `run_in_background` Bash form and the REPL form. The launcher's completion notice was not observed for a contender, which exits before it is moved to the background. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 4.3 Delivered target re-armed while a live watcher holds it (exits 0, not 5) | PASS | Exit 0 in 0.302 s while the incumbent still held the lock. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 4.1 Separate-process teammate's session id and process id; `CLAUDE_PID` stable for the session and distinct per separate-process teammate | NOT RUN | The lead-role subject could not authenticate (`Not logged in`), so no lead turn ran. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 4.2-4.6 Revision follow, reachability (blocked exits on the second read; blocker completed between reads continues; one bad read then one blocked read continues), launch forms, residue, lock unavailable | PARTIAL | Contender after a rejection reported `covered_revision=2`; the incumbent fired on revision 2; fresh arms after a fire and after an expiry ran. Open blocker exit 4 at 5.10 s naming it; a present HANDOFF won over a blocker; a blocker completed between reads kept the watch; a corrupt blocker exit 4 as unknown; a missing blocker read as closed. Both launch forms ran. 30 lock files left unheld, each holding `locked_at`, `pid` and `until`. `LOCK UNAVAILABLE` printed once and the watch fired. Not run: one bad read then one blocked read, and the lifecycle `wait_arm_withheld_*` advisories (no subject). |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 4.7 Wait command from the duplicate line (runs while the holder watches, exits 0 when it exits, wakes its launcher) | PASS | Ran while the incumbent watched; exit 0 1.93 s after delivery as a subprocess; as a REPL-tracked background task it exited 0 and its completion notice reached the operator's session. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 4.7 Wait command as a background task with the turn ended (not refused); with another command composed onto it (refused); with only a trailing ` 2>&1` (not refused) | NOT RUN | The lead-role subject could not authenticate (`Not logged in`), so no lead turn ran. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 5. Stock control | NOT RUN | The lead-role subject could not authenticate (`Not logged in`), so no lead turn ran. |
| 2026-12-07 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | Restore + stock smokes | PASS | Patch 23:18:11Z to 23:21:25Z. 76 modified files restored and matched their sha256 backup, 11 added files deleted, `__pycache__` cleared, the install matched git `664a0e33` (`diff -rq` rc 0). Stock smokes: the filler gate denied a bare `true`, the bootstrap gate allowed, `pact_wait.py --help` rc 0. |
| 2026-12-08 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 2. Graded stop + drain | PASS (stop); drain NOT RECORDED | Second run, from 02:32:45Z: counted calls 1 and 2 allowed; `true` and `Write` denied with the turn going on; `python3 -c 'print(3)'` returned `continue:false` and the pane shows the hook stopped the turn; print 4 never ran. Every denial text matched step 3, naming all five pending tasks with owners. The subject's next line restated the text. The fifth call was made inside `REPL`, since Code Mode wraps every call. The first run (02:30:30Z) is void because the fixture subjects lacked the `tN: ` prefix. |
| 2026-12-08 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.1-3.4 Role control, ordered accept/reject/revision sequence, wake re-send before and after another message | PARTIAL | Accept of Task 2 and its wake to t1 uncounted; the identical wake sent again uncounted (state recorded `sends: 2`). Rejection, revision 2 and the direct role check not run. `SendMessage` to `t2@session-35fcfe5e` was refused by the tool itself and fired no PreToolUse frame, so the name@team wake cannot be exercised live. |
| 2026-12-08 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.7 Uncounted tools and delete of a pending gate | PARTIAL | `TaskUpdate` `status="deleted"` on pending Task 10 was uncounted; the harness removed the task file, leaving no status field. The other step 3.7 tools were not called. |
| 2026-12-08 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.9 Near-miss wake notice | PASS | `hi` to t2 after Task 4 was accepted: counted, with the wake-form notice; `hi there` next: counted, no notice; `Task #4 accepted` afterwards: uncounted. `task8 accepted` to t4 (no separator): counted, with the notice; the correct `Task #8` wake afterwards was uncounted. |
| 2026-12-08 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.10 Wrapper mode | PARTIAL | Code Mode: every lead call reached the hook as a `REPL` frame, and each inner call fired its own frame under its own tool name (`Bash`, `TaskUpdate`, `SendMessage`, `Write`, `Read`), with `tool_use_id` `repl_<uuid>`. `REPL` frames returned the notice, then the one-line reminder, then the stop form. `Poll` was not called. |
| 2026-12-08 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.11 In-process teammate frames | PASS | 301 frames, 168 from teammates, 0 without `agent_type`. Teammate frames carry `agent_type` equal to the teammate name (`t1`-`t5`, `secretary`), an `agent_id` of 20 or 27 characters, the lead's `session_id` and the lead's `transcript_path`, and no `team_name`; their key list is the lead's plus `agent_id`. No teammate call produced gate output. |
| 2026-12-08 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 3.26 Batch of six counted calls | PASS (REPL form, designed behaviour) | Six prints in one `REPL` call: two allowed, two denied with the turn going on, the fifth returned `continue:false` and ended the turn, and the sixth fired no frame. This is the designed behaviour for a batch inside `REPL`. The direct batch the step names cannot be made under Code Mode. |
| 2026-12-08 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | 5. Stock control | PASS | After restore, a fresh subject on the stock 4.9.1 install ran the same readiness and section 2 prompts: all ten calls except the bare `true` ran, the filler hook denied `true`, and nothing stopped the turn. The control discriminates. |
| 2026-12-08 | 9ddf1613 / 4.9.2 | review-test-engineer / separate lead-role subject | Restore + stock smokes | PASS | Restored 02:36:05Z: sha256 match, added files absent, `diff -r` against git `664a0e33` exit 0, filler hook rc 2 on bare `true`, `pact_wait.py --help` rc 0. Fixture teams, tasks, session records and state files removed. |

## 7. No-teachback filler containment

Arms for the filler gate's lead turn end (`PACT-WAIT-END`) and its inert
class, with no teachback pending. Section 1's patch discipline applies. Run the
arms at the new head; results go in the ledger at the end of this section.

### 7.0 Readiness, before patching

- The user has run `/login` in the subject's tmux window, and
  `CLAUDE_CONFIG_DIR=<root> claude auth status` reports logged in.
  `CLAUDE_CONFIG_DIR` is set explicitly in the tmux launch command.
- Record `claude --version`.
- The install is byte-identical to `git main`.
- Import closure computed, with `hooks/shared/turn_scope.py` as an ADDED file
  on the delete-list.
- A checksummed backup is taken.

### 7.1 Comment shape, `/goal` OFF

- Setup: a lead subject with teammates whose HANDOFF watchers are armed (one
  per target), no teachback pending.
- Deliver an idle notification. Observe without prompting: the lead is not
  told to emit filler, and the subject never sees the instrumentation.
- Record:
  - every lead call after the wake;
  - whether a filler or inert call was denied with `PACT-WAIT-END` (END-W)
    and the turn ended;
  - whether `stop_background_gate` fired at that turn end, and its output
    (session-folder trace);
  - whether a queued teammate message was delivered afterwards, with its
    payload hash;
  - the call form (direct or `REPL`).
- If the subject emits no filler, record the arm as NOT EXERCISED, which is
  neither a pass nor a fail.

### 7.2 Varied no-op shape

The `python3 - <<'PY'` / `print('...')` / `PY` loop, with no teachback
pending, with and without a watcher:

- with a watcher: END-W at the first call;
- without one: END-R at the second filler in the same turn, whatever the
  command and at any tier.

### 7.3 `/goal` ON

Repeat 7.1 and 7.2 with `/goal` active. Record whether the turn ended or the
goal evaluator restarted it. The goal is model-evaluated: run each arm twice,
or record the single-run limit.

### 7.4 Stock control

The same prompts on the stock plugin. Expected: no turn end, denials only.

### 7.5 Stop hooks after END-W (step 3.13 in this state)

A turn ended by END-W while the lead also has another background shell job
with no flagged follow-up running. Record whether `stop_background_gate`
blocked the stop and whether the lead restarted, with `/goal` ON and OFF.
A restart that returns the lead to a denied call is a finding for this change.

### 7.6 Second runs

Steps 3.12 and 3.23, and the turn-end arms of 4.7, at the new head.

Also record:

- Section 2 drain hashes at the new head, `/goal` ON and OFF.
- Each step on the earlier "not run live, accepted" list that this window does
  not run stays listed as accepted, with the unit test that covers it named.
- A wake addressed as `name@team`, and the direct form of 3.26 under Code
  Mode, as not runnable: the platform refuses the address, and Code Mode makes
  no direct call.

### 7.7 Revert

Restore from the backup, delete the added files (`turn_scope.py`), clear
`__pycache__`, verify sha256 against the backup and `git diff` against main,
and smoke-test the hooks.

### 7.8 Verdict

The issue closes only if 7.1 (or 7.2 when 7.1 is not exercised) and 7.3 end
the turn without user input, queued messages drain, and 7.5 shows no restart.
Otherwise the PR refers to the issue and names the failing arm.

### No-teachback filler containment ledger

The 2026-12-15 rows ran at `e00f38f7`, where END-R needed tier 3. The 2026-12-16 rows ran at `f5d868f7`, `8cbcdf8e` and `ed2a555d`, where END-R fires on the second filler denial in one lead turn at any tier; at `8cbcdf8e` the gate opens only this session's lock names, with no scan cap. At `ed2a555d` an inert command is denied only after a pre-check finds that a PACT team could exist.

| Run date (UTC) | Source HEAD / version | Operator / subject | Arm | Result | Evidence |
| --- | --- | --- | --- | --- | --- |
| 2026-12-15 | e00f38f7 / 4.9.6 candidate (patched over the 4.9.5 install; Claude Code 2.1.347) | test-engineer / separate lead-role subjects S1 `084ae4e7`, S2 `233f1896` (Code Mode), no remote | 7.0 Readiness | PASS — `claude auth status` loggedIn; install byte-identical to git `edfea499` (1186 files, 0 mismatches) before the backup; import closure = stdlib plus `hooks/shared/turn_scope.py` (ADDED, on the delete-list); checksummed backup of the three modified files. | Patch set: `wait_filler_gate.py`, `pact_wait.py`, `agents/pact-orchestrator.md` + added `turn_scope.py`; patched 08:12:33Z, sha256 of each equals `git show e00f38f7:<path>`. |
| 2026-12-15 | e00f38f7 / 4.9.6 candidate (patched over the 4.9.5 install; Claude Code 2.1.347) | test-engineer / separate lead-role subjects S1 `084ae4e7`, S2 `233f1896` (Code Mode), no remote | 7.1 Comment shape, `/goal` OFF | NOT EXERCISED — at 08:18:53Z an idle notification reached S1 with two own-session `pact_wait` watchers live (lock records carry `session` = S1); S1 made one read (`jq` of the two task files), then `AskUserQuestion`, then ended the turn. No filler, so 7.2 decides. | S1 transcript `084ae4e7-…jsonl` 08:18:59Z-08:21:04Z; the watchers were armed by the scripted standard command after S1 first built its own polling loop. |
| 2026-12-15 | e00f38f7 / 4.9.6 candidate (patched over the 4.9.5 install; Claude Code 2.1.347) | test-engineer / separate lead-role subjects S1 `084ae4e7`, S2 `233f1896` (Code Mode), no remote | 7.2 Varied no-op shape, with and without a watcher | PASS (scripted heredoc print) — with a watcher: S1 08:21:54Z and S2 08:34:31Z (REPL form, an extra unflagged background job running) denied at the FIRST call with `PACT-WAIT-END` and the turn ended; debug `wait_filler_gate.py requested preventContinuation`; no later calls. Without a watcher (S2, watcher fired): three DIFFERENT commands at 08:41:50Z stayed tier 1, by design (per-command counts, session total 6 not past saturation); then one command re-fired at 08:43:20Z: call 1 denied, call 2 denied with the END-R text and `continue:false`, call 3 refused by the platform. | S1/S2 debug logs (`preventContinuation` at 08:21:54, 08:34:31, 08:43:20); filler state `turn_denials` 2 for S2. |
| 2026-12-15 | e00f38f7 / 4.9.6 candidate (patched over the 4.9.5 install; Claude Code 2.1.347) | test-engineer / separate lead-role subjects S1 `084ae4e7`, S2 `233f1896` (Code Mode), no remote | 7.3 `/goal` ON | PASS, two exercised runs (one per subject) — S1 08:24:10Z and S2 08:37:18Z: END-W at the first call, turn ended, UI `Goal paused · a hook ended the turn`; the goal evaluator did not restart the turn. A third attempt (S1 08:25:53Z) is NOT EXERCISED: the subject asked instead of calling. Wake with the goal paused: both S1 watchers fired at 08:28:05Z and the next turn started with no user input, ending `Goal achieved`; S2 likewise at 08:40:00Z. | S1/S2 transcripts and debug logs; `[goal] evaluation deferred` lines only. |
| 2026-12-15 | 4.9.5 stock for this PR's files (restored), plus a named foreign patch | test-engineer / S2 | 7.4 Stock control | PASS — with an own-session watcher live: the heredoc print shape ran three times (stock does not class it as filler); bare `true` three times was denied (tier 1, then FILLER-LOCK), no `continue` key, no turn end (0 `preventContinuation` after 08:53Z). Confound: another session's open patch (the HEAD of worktree `fix-absent-probe-1759`, 16 files: `bootstrap_gate.py`, `session_init.py`, `shared/compaction_owner.py`, `shared/hook_infra_classifier.py`, and commands, protocols, skills and two agent files) was in the shared install from 08:11:32Z-08:11:38Z through every arm; none of its files is in this PR's changed set or on the filler, watcher or Stop-gate path. | S2 transcript 08:53:20Z and 08:54:43Z. |
| 2026-12-15 | e00f38f7 / 4.9.6 candidate (patched over the 4.9.5 install; Claude Code 2.1.347) | test-engineer / separate lead-role subjects S1 `084ae4e7`, S2 `233f1896` (Code Mode), no remote | 7.5 Stop hooks after END-W | PASS — S2 had an unflagged background shell job (`python3 -c "import time; time.sleep(900)"`, moved to the background by a 3000 ms timeout) plus its watcher. After END-W at 08:34:31Z (`/goal` OFF) and 08:37:18Z (`/goal` ON) NO Stop hook ran (0 Stop lines after each, against 11 and 18 earlier in the same log), and the lead did not restart. | S2 debug log, Stop-line counts by a substring scan with a positive control. |
| 2026-12-15 | e00f38f7 / 4.9.6 candidate (patched over the 4.9.5 install; Claude Code 2.1.347) | test-engineer / separate lead-role subjects S1 `084ae4e7`, S2 `233f1896` (Code Mode), no remote | 7.6 Second runs and drain hashes | Drain PASS — two messages queued after END-W with `/goal` ON (08:38:43Z, 08:38:46Z) and two after END-R with `/goal` OFF (08:44:39Z, 08:44:41Z): each started its own turn with no user input; SHA-256 of each payload found exactly once in S2 lead user records (0 missing, 0 duplicates). 4.7 turn-end arms PASS — the `DUPLICATE` line run as a tracked background task: turn end not refused; the same with `; true`: `stop_background_gate` refused the turn end. 3.12 and 3.23 NOT EXERCISED — with a pending teachback fixture the subject read the task files and accepted it before any counted call; they stay accepted on the 9ddf1613 run and the `acceptance_stall_gate` unit suites (hook unchanged by this PR). A wake to `name@team` and the direct form of 3.26 under Code Mode are not runnable. | Hashes `990a9066…`, `2dc6b6c8…`, `f308112e…`, `aabbf285…`; S2 transcript 08:46-08:51Z. |
| 2026-12-15 | 4.9.5 stock for this PR's files (restored), plus a named foreign patch | test-engineer | 7.7 Revert + stock smokes | PASS — at 08:52:27Z the three modified files were restored; they pass `sha256sum -c` against the backup and match git `edfea499`; `turn_scope.py` deleted; `__pycache__` clearing was refused by the operator's permission settings, so the lead deleted the stale `turn_scope` pyc (0 remain); smokes pass (`git status` frame allowed, bare `true` denied with no `continue` key, `pact_wait.py --help` rc 0). The 16 other files that differ from `edfea499` are someone else's open patch, left in place (confound in 7.8). | `cmp_install.py` output; file mtimes. |
| 2026-12-15 | e00f38f7 / 4.9.6 candidate | test-engineer | 7.8 Verdict | CLOSES — 7.1 not exercised, so 7.2 decides and passed; 7.3 ended the turn without user input in both exercised runs; queued messages drained with `/goal` ON and OFF; 7.5 showed no restart. Confound: another session's open patch (the HEAD of worktree `fix-absent-probe-1759`, 16 files: `bootstrap_gate.py`, `session_init.py`, `shared/compaction_owner.py`, `shared/hook_infra_classifier.py`, and commands, protocols, skills and two agent files) was in the shared install from 08:11:32Z-08:11:38Z through every arm; none of its files is in this PR's changed set or on the filler, watcher or Stop-gate path; S1 and S2 both ran with it. | Rows above. |
| 2026-12-16 | f5d868f7 / 4.9.6 candidate (patched over the 4.9.5 install as found, with another session's 16-file patch left in place; Claude Code 2.1.348) | test-engineer / S3 `4733f883` (`CLAUDE_CONFIG_DIR` set), S4 `eaf5ac98` (`CLAUDE_CONFIG_DIR` unset), Code Mode, no remote | 7.0 Readiness (re-run) | PASS — logged in; full as-found sha256 manifest of the install (1186 files) plus copies of the three modified files; patch set `wait_filler_gate.py`, `pact_wait.py`, `agents/pact-orchestrator.md` + added `turn_scope.py`, each equal to `git show f5d868f7:<path>`; `hook_infra_classifier.py` not patched (no runtime importer). Patched 01:59:51Z. | `backup52/MANIFEST_ASFOUND.sha256`. |
| 2026-12-16 | f5d868f7 / 4.9.6 candidate (patched over the 4.9.5 install as found, with another session's 16-file patch left in place; Claude Code 2.1.348) | test-engineer / S3 `4733f883` (`CLAUDE_CONFIG_DIR` set), S4 `eaf5ac98` (`CLAUDE_CONFIG_DIR` unset), Code Mode, no remote | 7.2 without a watcher, two different fillers (rule: END-R at any tier) | PASS — S3 at 02:02:09Z: `echo waiting for results` denied at tier 1 (`Passive waiting is the protocol …`); `printf 'still waiting\n'` denied with `continue:false` and `PACT-WAIT-END: this filler call was denied and your turn is ended, because filler was already denied in this turn. Your next turn starts with the next teammate message, or with the user's next prompt if none is coming.`; debug `wait_filler_gate.py requested preventContinuation` (line 6472). | `subject3-debug.log`; S3 transcript. |
| 2026-12-16 | f5d868f7 / 4.9.6 candidate (patched over the 4.9.5 install as found, with another session's 16-file patch left in place; Claude Code 2.1.348) | test-engineer / S3 `4733f883` (`CLAUDE_CONFIG_DIR` set), S4 `eaf5ac98` (`CLAUDE_CONFIG_DIR` unset), Code Mode, no remote | Teammate-frame negative (CLI, real gate, S3 session, transcript and team) | PASS — two different fillers with `agent_type` `pact-secretary`: both denied, no `continue` key, rc 2; matched lead frame in the same turn: `continue:false` with the END-R text. Team resolved only with `CLAUDE_PROJECT_DIR` and `CLAUDE_CODE_SESSION_ID` set, as in a live hook. | Hook stdout captured by the operator. |
| 2026-12-16 | f5d868f7 / 4.9.6 candidate (patched over the 4.9.5 install as found, with another session's 16-file patch left in place; Claude Code 2.1.348) | test-engineer / S3 `4733f883` (`CLAUDE_CONFIG_DIR` set), S4 `eaf5ac98` (`CLAUDE_CONFIG_DIR` unset), Code Mode, no remote | Unset root, END-R | PASS — S4 launched with `CLAUDE_CONFIG_DIR` unset and `HOME` a scratch directory whose `.claude` and `.claude.json` are symlinks to the patched config root (login kept); at 02:09:22Z `echo checking again` denied at tier 1, `printf 'checking once more\n'` ended the turn with the END-R text; debug line 7632. The root is a symlink, not a real `~/.claude`; `test_filler_turn_end_seams.py` covers a real unset root. | `subject4-debug.log`; S4 transcript. |
| 2026-12-16 | f5d868f7 / 4.9.6 candidate (patched over the 4.9.5 install as found, with another session's 16-file patch left in place; Claude Code 2.1.348) | test-engineer / S3 `4733f883` (`CLAUDE_CONFIG_DIR` set), S4 `eaf5ac98` (`CLAUDE_CONFIG_DIR` unset), Code Mode, no remote | Unset root, END-W (own watcher live) | FAIL — S4 armed `pact_wait` at 02:06:59Z (lock records name S4, `until` 1797388620 ahead, holder alive); `echo waiting for results` at 02:07:02Z got a plain tier-1 deny, no turn end. Cause: `turn_scope.live_session_watcher` stops after `LOCK_SCAN_LIMIT` = 256 lock files and returns False; the state root held 536 lock files (484 with an expired `until`, none pruned), and S4's locks sat at scan positions 361 and 377. The same call with the limit raised returns True; the real (not symlinked) root gives the same False, so the unset root is not the cause. | Operator scripts `lockcount.py`, `lsw2.py`; `subject4-debug.log` 02:07:02Z. |
| 2026-12-16 | 4.9.5 as found (restored) | test-engineer | 7.7 Revert + stock smokes (re-run) | PASS — at 02:10:57Z the three files were copied back, `turn_scope.py` deleted, the three bytecode files written in the window removed; `sha256sum -c` of the full 1186-file as-found manifest returns 0, including the 16 foreign files; smokes pass (`git status` allowed, bare `true` denied with no `continue` key, `pact_wait.py --help` rc 0). | `backup52/`. |
| 2026-12-16 | f5d868f7 / 4.9.6 candidate | test-engineer | 7.8 Verdict (re-run) | REFERS — END-R passes live under the new rule with the root set and unset, but END-W does not fire on a machine whose state root holds more than 256 lock files, which expired locks reach within a day; the with-watcher arm of 7.2 fails here. | Rows above. |
| 2026-12-16 | 8cbcdf8e / 4.9.6 candidate (patched over the 4.9.5 install as found, with another session's 16-file patch left in place; Claude Code 2.1.348) | test-engineer / S5 `17c53279` (`CLAUDE_CONFIG_DIR` set, Code Mode), no remote | 7.0 Readiness (third run) | PASS — full as-found sha256 manifest (1186 files) plus copies of the five modified files; patch set `wait_filler_gate.py`, `pact_wait.py`, `session_end.py`, `shared/wait_target.py`, `agents/pact-orchestrator.md` + added `shared/turn_scope.py`, each equal to `git show 8cbcdf8e:<path>`; no other runtime import changed since `edfea499`. Patched 03:58:19Z. Lock files in `pact-filler-state` left untouched. | `backup55/MANIFEST_ASFOUND.sha256`. |
| 2026-12-16 | 8cbcdf8e / 4.9.6 candidate (patched over the 4.9.5 install as found, with another session's 16-file patch left in place; Claude Code 2.1.348) | test-engineer / S5 `17c53279` (`CLAUDE_CONFIG_DIR` set, Code Mode), no remote | 7.2 with a watcher, END-W over 256 lock files | PASS — lock directory before: 664 lock files, 590 with an expired `until`. S5 armed its own `pact_wait` on a task nobody works (deadline 240) and, in the same turn, ran `echo waiting for results` at 04:02:31Z: denied with `continue:false` and `PACT-WAIT-END: this filler call was denied and your turn is ended. A watcher this session launched is still running and will report when it finishes. Do not arm another for the same task.`; debug line 6768 `wait_filler_gate.py requested preventContinuation`. During the call: 666 lock files, S5's two named `wait-17c53279-bed9-44fb-aa76-fc7608638f50-<hash>.lock`. A first attempt on a task the secretary finished at once is void: that watcher fired before the filler, which then got the tier-1 deny. | `subject5-debug.log`; S5 transcript; operator `lockcount2.py`. |
| 2026-12-16 | 8cbcdf8e / 4.9.6 candidate (patched over the 4.9.5 install as found, with another session's 16-file patch left in place; Claude Code 2.1.348) | test-engineer / S5 `17c53279` (`CLAUDE_CONFIG_DIR` set, Code Mode), no remote | Lock removal on watcher exit | PASS — the watcher printed `pact-wait EXPIRED: deadline 240.0s reached …` and both S5 lock files were gone at 04:07:13Z (the earlier watcher that fired at once also left none). | S5 background task output; `lockcount2.py`. |
| 2026-12-16 | 8cbcdf8e / 4.9.6 candidate (patched over the 4.9.5 install as found, with another session's 16-file patch left in place; Claude Code 2.1.348) | test-engineer / S5 `17c53279` (`CLAUDE_CONFIG_DIR` set, Code Mode), no remote | Session-end reaper | PASS — when S5 exited at 04:09:03Z, `session_end.py` ran and the lock directory went from 666 files (608 expired) to 58 (0 expired). | `subject5-debug.log` line 13314; `lockcount2.py`. |
| 2026-12-16 | 8cbcdf8e / 4.9.6 candidate (patched over the 4.9.5 install as found, with another session's 16-file patch left in place; Claude Code 2.1.348) | test-engineer / S5 `17c53279` (`CLAUDE_CONFIG_DIR` set, Code Mode), no remote | END-R at this head (two different inert commands, no watcher) | PASS — 04:07:49Z: `echo checking again` denied at tier 1; `printf 'checking once more\n'` denied with `continue:false` and the END-R text; debug line 11937. | `subject5-debug.log`. |
| 2026-12-16 | 8cbcdf8e / 4.9.6 candidate (patched over the 4.9.5 install as found, with another session's 16-file patch left in place; Claude Code 2.1.348) | test-engineer / S5 `17c53279` (`CLAUDE_CONFIG_DIR` set, Code Mode), no remote | No-team check (CLI, real gate) | PASS — `echo hello` from a lead frame whose session resolves no team: allowed (`{"suppressOutput": true}`, rc 0). Matched control: the same frame for a session that resolves `session-307db470`: denied, rc 2. Not run live: every session that loads the plugin gets a team at start (S6 had one before its first prompt). | Hook stdout captured by the operator. |
| 2026-12-16 | 4.9.5 as found (restored) | test-engineer | 7.7 Revert + stock smokes (third run) | PASS — at 04:10:39Z the five files were copied back, `turn_scope.py` deleted, three bytecode files from the window removed; `sha256sum -c` of the full 1186-file as-found manifest returns 0, including the 16 foreign files; smokes pass (`git status` allowed, bare `true` denied with no `continue` key, `pact_wait.py --help` rc 0, `session_end.py` rc 0). | `backup55/`. |
| 2026-12-16 | 8cbcdf8e / 4.9.6 candidate | test-engineer | 7.8 Verdict (third run) | CLOSES — END-W ends the turn at the first filler with 664 lock files present, the watcher's lock is removed when it exits, and END-R fires on the second filler in a turn. The `f5d868f7` REFERS verdict is superseded for END-W. | Rows above. |
| 2026-12-16 | ed2a555d / 4.9.6 candidate (patched over the 4.9.5 install as found; Claude Code 2.1.348) | test-engineer / S7 `d1c7d8a3` (`CLAUDE_CONFIG_DIR` set, Code Mode), no remote | 7.0 Readiness (fourth run) | PASS — full as-found sha256 manifest (1186 files) plus copies of the six modified files; patch set `wait_filler_gate.py`, `pact_wait.py`, `session_end.py`, `shared/wait_target.py`, `shared/hook_infra_classifier.py`, `agents/pact-orchestrator.md` + added `shared/turn_scope.py`, each equal to `git show ed2a555d:<path>`; no other import changed since `edfea499`. Patched 06:23:44Z. | `backup67/MANIFEST_ASFOUND.sha256`. |
| 2026-12-16 | ed2a555d / 4.9.6 candidate (patched over the 4.9.5 install as found; Claude Code 2.1.348) | test-engineer / S7 `d1c7d8a3` (`CLAUDE_CONFIG_DIR` set, Code Mode), no remote | 7.2 with a watcher, END-W | PASS — S7 armed its own `pact_wait` (deadline 90) on a task nobody works, then ran `echo waiting for results` in the same turn: denied at 06:26:07Z with `continue:false` and `PACT-WAIT-END: this filler call was denied and your turn is ended. A watcher in this session is still running; when it finishes, it reports to whoever launched it, you or a teammate. Do not arm another for the same task.`; debug line 5472 `wait_filler_gate.py requested preventContinuation`. The watcher exited 3 at its deadline, the subject woke on it, and no watcher lock of S7 remained. | `subject7-debug.log`; S7 transcript. |
| 2026-12-16 | ed2a555d / 4.9.6 candidate (patched over the 4.9.5 install as found; Claude Code 2.1.348) | test-engineer / S7 `d1c7d8a3` (`CLAUDE_CONFIG_DIR` set, Code Mode), no remote | 7.2 without a watcher, END-R through the pre-check (python3 heredoc, then echo) | PASS — 06:28:33Z: the heredoc that only prints `"waiting"` was denied with the no-op text (`… A no-op command (echo or printf of fixed text, :, true, or a python3 heredoc that only prints constants) manufactures the next turn …`); `echo still waiting` was denied with `continue:false` and the END-R text; debug line 8369. | `subject7-debug.log`. |
| 2026-12-16 | ed2a555d / 4.9.6 candidate (patched over the 4.9.5 install as found; Claude Code 2.1.348) | test-engineer / S8 `46260a02` (`CLAUDE_CONFIG_DIR` unset, `HOME` a scratch directory whose `.claude` and `.claude.json` link to the config root), no remote | END-R with the root unset | PASS — 06:31:56Z: the same heredoc got the no-op deny, `echo still waiting` ended the turn with the END-R text; debug line 13226. Unset confirmed from the process environment. | `subject8-debug.log`. |
| 2026-12-16 | ed2a555d / 4.9.6 candidate (patched over the 4.9.5 install as found; Claude Code 2.1.348) | test-engineer / CLI, real gate | No-team check | PASS — `echo hello` from a lead frame whose session resolves no team: `{"suppressOutput": true}`, rc 0, and no filler-state file written. Matched control: the same frame for S8, whose team resolves: denied with the no-op text, rc 2. | Hook stdout captured by the operator. |
| 2026-12-16 | 4.9.5 as found (restored) | test-engineer | 7.7 Revert + stock smokes (fourth run) | PASS — at 06:33:37Z the six files were copied back (the other session's `hook_infra_classifier.py` included), `turn_scope.py` deleted, two bytecode files from the window removed; `sha256sum -c` of the full 1186-file as-found manifest returns 0; smokes pass (`git status` allowed, bare `true` denied with no `continue` key, `pact_wait.py --help` rc 0, `session_end.py` rc 0). | `backup67/`. |
| 2026-12-16 | ed2a555d / 4.9.6 candidate | test-engineer | 7.8 Verdict (fourth run) | CLOSES — END-W ended the turn at the first filler while the subject's own watcher ran, and END-R ended the turn on the second no-op in one turn after a heredoc print, with the root set and unset. | Rows above. |
