## Completion Authority

> **Purpose**: Lead-only completion of teammate-owned tasks. Acceptance is a two-call atomic pair (status flip FIRST, then wake-signal `SendMessage`); rejection is dual-channel (metadata write FIRST, then wake-signal `SendMessage`).
>
> **Audience**: PACT team-lead (orchestrator). Teammate-side rules live in [pact-agent-teams §On Completion](../skills/pact-agent-teams/SKILL.md#on-completion--handoff-required) and [pact-agent-teams §On Rejection](../skills/pact-agent-teams/SKILL.md#on-rejection-wake-signal-receipt).

You — the team-lead — are the **only** actor who marks teammate-owned tasks `completed`. Teammates write HANDOFFs to `metadata.handoff`, idle on `intentional_wait{reason=awaiting_lead_completion}`, and wait for your acceptance. The `TaskUpdate(status="completed")` flip is the load-bearing approval action; the paired wake-signal `SendMessage` is the load-bearing wake.

`blockedBy` is pull-only at the platform level — the platform does NOT push a wake on blocker resolution; `blockedBy` is computed at `TaskList` query time. Idle teammates cannot self-wake to re-poll, so the wake-signal `SendMessage` is paired with each metadata or status write that resolves their wait.

### Dispatch recovery

Use this ordered tree for a dispatch or messaging failure. Roles are explicit: the affected teammate self-helps in A and relays in G; the lead owns B–F and the final blocker report. Do not start with a respawn, and do not treat a harness label as proof of the cause.

A. **Load deferred tools.** The actor missing Task tools runs `ToolSearch "select:TaskCreate,TaskUpdate,TaskList,TaskGet,SendMessage"` when it has not already run. If a teammate's tools load, it continues without a respawn. If they remain absent, the teammate reports the exact missing tools and load result to its lead when messaging permits, then stops implementation work and idles while the lead continues below. The lead's own successful ToolSearch proves only the lead's tool surface, never the teammate's.
B. **Check the lead session.** The lead checks its own four Task tools. If they are missing, the lead fixes the session opt-in/settings and must start the required new session. Never respawn a teammate for this cause; the teammate does not restart the session.
C. **Compare the call with the live Agent schema.** The lead compares its dispatch with the live schema. Current teammate creation requires an interactive session, agent teams enabled, and a named, non-fork, non-isolation Agent call. The lead corrects `Task(...)`, a missing `name`, fork/isolation, or non-interactive `-p` usage. Never add a parameter absent from the live schema or substitute subagent-definition frontmatter for an Agent argument; the teammate does not rewrite the lead's call.
D. **Confirm named-teammate creation and addressability.** The lead uses platform spawn, roster, and messaging evidence, including the teammate's exact report. A missing `config.json` alone is not failure in a config-less cloud session. A named `-p` agent is an ordinary subagent, not evidence of team formation; the lead corrects team enablement/registration instead.
E. **Apply display-mode inheritance.** The lead checks the actual teammate display mode. In-process teammates follow the lead session. For split-pane, the lead checks `--tools`/deny rules and environment forwarding through `--settings`, then corrects launch configuration before replacement; the teammate does not change it.
<!-- planning-artifact-exempt: historical issue reference for the measured legacy runtime -->
F. **Use the legacy-only branch only after A–E.** For an older non-TTY runtime exhibiting the #1658 symptom, only the lead follows the single operational legacy note in `pact-plugin/README.md`; the teammate never applies legacy dispatch. Do not copy its dispatch template into current guidance or treat schema presence alone as lifecycle evidence.
G. **Relay residual structured content.** If Task tools remain absent but `SendMessage` reaches `team-lead` or `main`, the teammate relays the teachback/HANDOFF content and the lead writes metadata. Acceptance/rejection ordering is unchanged; no hook suppression logic or relay marker is involved, and no respawn loop follows.
H. **Stop on messaging failure.** If `SendMessage` is also unavailable or unreachable, the teammate cannot relay and stops/idles. The lead reports the team-formation/messaging blocker with the evidence gathered above.

### Acceptance — two-call atomic pair (BOTH required, `TaskUpdate` FIRST)

1. `TaskUpdate(taskId, status="completed")` — status flip; auto-unblocks any tasks with `blockedBy=[<id>]`
2. `SendMessage(to="<teammate>", "[team-lead→<teammate>] Task #<id> accepted. Work complete.", summary="Task accepted")` — wakes the idle teammate so they can claim the next task

Both calls are **required**, `TaskUpdate` FIRST — the wake-signal `SendMessage` is the last call. If the `TaskUpdate` succeeds and the `SendMessage` errors, retry the send on the tool error; a teammate left gate-open with no wake is recovered only when something wakes them (the retried send, a peer message, your next dispatch) — their disk-first re-read then resolves the open gate. Skipping the `SendMessage` entirely strands the teammate idle on `awaiting_lead_completion` until something else (peer message, your next dispatch) wakes them; `blockedBy` resolution is invisible without the wake.

An acceptance-stall stop never accepts, rejects, or sends a wake for you; its stop text names each pending task and its owner, and the ways out. The gate counts only calls to these tools, each of which changes something or messages someone: `Edit`, `MultiEdit`, `Write`, `NotebookEdit`, `Bash`, `TaskCreate`, `TaskUpdate`, `TaskStop`, `SendMessage`, `Agent`, `Task`, `CronCreate`, `CronDelete`, `Workflow`, `RemoteTrigger`, `PushNotification`, `EnterWorktree`, `ExitWorktree` and `KillShell`. A call to any other tool is never counted or denied. A `Bash` call is not counted when it is a read-only shell command, which is a foreground command made only of readers (`cat`, `jq`, `ls`, `grep`, `stat`, `date`, `test`, and the `git` and `gh` reads named next) joined by `|`, `&&`, `||`, `;` or a line break, with no redirect to a file and no command substitution; any other shell command is counted. The `git` reads are `status`, `log`, `diff`, `show`, `rev-parse`, `ls-files`, `ls-tree`, `blame`, `describe`, `merge-base`, `rev-list`, `cat-file`, `grep`, `show-ref`, `for-each-ref`, `shortlog`, `name-rev`, `check-ignore`, `count-objects`, `cherry`, `range-diff` and `version`, also after `-C <dir>` or `--no-pager`; `worktree list`, also with `--porcelain`, `-v`, `--verbose`, `-z`, `--expire` or the negation of one, and `stash list` and `stash show`; `config` with `--get`, `--get-all`, `--get-regexp`, `--list` or `-l`, as `config get` or `config list`, or with one key alone, beside read options only (`--global`, `--system`, `--local`, `--worktree`, `--file`, `-f`, `--blob`, `--show-origin`, `--show-scope`, `--name-only`, `-z`, `--null`, `--includes`, `--no-includes`, `--all`, `--regexp`, `--fixed-value`, `--type`, `--default`, `--value`, `--url`, `--bool`, `--int`, `--bool-or-int`, `--bool-or-str`, `--path`, `--expiry-date` or `--show-names`, or, after get or list, the negation of one); `branch` and `tag` alone or with listing flags (`branch` with `--list`, `-l`, `--all`, `-a`, `--remotes`, `-r`, `-v`, `-vv` or `--show-current`, `tag -l` or `tag --list`), a filter (`--contains`, `--no-contains`, `--with`, `--without`, `--merged`, `--no-merged`, `--points-at` or `--forked`), `tag -n`, `--sort` or any other option that neither writes nor cancels listing, with a pattern only beside `-l`, `--list`, a filter or `tag -n`; `remote` alone, `remote -v` or `remote --verbose`; `remote get-url` with one name, also with `--push` or `--all`; `ls-remote`; `notes`, also after `--ref`, `--no-ref` or an abbreviation of them, as `notes list`, `notes show` or `notes get-ref`; `reflog`, as `reflog show`, `reflog list` or `reflog exists`, or with a ref or an option first; `symbolic-ref` with one name and no option but `-q`, `--quiet`, `--short`, `--recurse`, the negation of any of them or of `--delete`, or an abbreviation of these; `fsck`; and `var -l` or `var` with one name. Every other `git` command is counted, including `git -c`, `git fetch`, `git help`, `branch` or `tag` given a name and no listing flag, filter or `-n`, `branch` or `tag` with an option that writes, such as `--delete` or `--move`, or that cancels listing, `--no-list` or `--no-points-at`, a `config` value or write option, `git worktree add`, a `notes` or `reflog` subcommand that writes, and `symbolic-ref` with two names, `-d` or `-m`. A `git` read is counted when it asks for a program itself, with `--ext-diff`, `--textconv`, `--exec`, `--show-signature`, a `%G` format, a `%(signature)` format or a sort by signature on `for-each-ref`, `branch` or `tag`, `git grep -O`, `git ls-remote --upload-pack` or `git cat-file --filters`, or writes a file with `--output` or `git fsck --lost-found`; a program the repository's own configuration runs, such as a textconv filter, a diff driver or `core.fsmonitor`, does not make a read counted, so `git diff`, `git log -p` and `git status` are reads. The `gh` reads are `pr view`, `pr list`, `pr checks`, `pr diff`, `pr status`, `issue view`, `issue list`, `issue status`, `run view`, `run list`, `release view`, `release list`, `repo view`, `repo list`, `auth status`, `workflow view`, `workflow list`, `label list`, `search issues`, `search prs`, `search repos`, `search code`, `search commits`, `gist view`, `gist list`, `cache list`, `variable get`, `variable list`, `secret list`, `ruleset view`, `ruleset list`, `org list`, `project view`, `project list`, `codespace view`, `codespace list`, `extension list`, and `gh api` with none of `-X`, `--method`, `-f`, `-F`, `--field`, `--raw-field` or `--input`; `gh api` with `-X` or `--method` set to `GET` or `HEAD`, in any case, is a read too, and so is `gh api graphql` given one `query` field that, after any `#` comment lines, opens with `{` or `query` and names no `mutation` or `subscription` anywhere, with no `--input` and no `@` file; `gh status` is a read too, and so is each read under gh's own aliases (`ls` for `list`, and `rs`, `cs`, `ext` or `extensions` for its group); any of them with `--web` or `-w` is counted, except `-w` on `run list`, where it is `--workflow`, and so is every other `gh` command, `gh browse` included. A `REPL` or `Poll` wrapper call is not counted, and each tool call made inside a wrapper is judged as listed here. The first two counted calls run. The third and fourth are denied and the turn goes on; the fifth and each later one are denied and end the turn. The exception is a call sent directly, not inside a `REPL` or `Poll` wrapper, in the same message as the first denial: it is denied and the turn goes on, unless a call made inside a wrapper, or one the gate could not find in the session transcript, was already denied. These stay available throughout and are not counted: a `TaskUpdate` on any teammate-owned task that completes it or rejects its current revision, and one that deletes (`status="deleted"`) a pending teachback task; one further `TaskUpdate` per teammate-owned task that changes its metadata (your review record, a re-stamp; on a pending teachback task a write that changes the submission, its revision, or the task's owner, subject or status is counted); the paired wake for each decided task, which is a `SendMessage` to that task's owner whose text names `Task #<id>`, sent after its `TaskUpdate` succeeds, and one message may name several decided tasks of that owner; one shutdown request or `TaskStop` for each teammate, named by its name or its agent id, which does not clear the stop; one HALT message to each teammate; and, for a HALT or a blocker report, a `TaskCreate` of the signal task (`metadata.type` `"blocker"` or `"algedonic"`), one `TaskUpdate` per task that only adds `blockedBy` or `blocks` edges to or from a signal task, and one `TaskUpdate` that completes each signal task. When a `REPL` or `Poll` call returns an acceptance-stall notice, decide the pending tasks it names before anything else. Each decided task carries its own wake, so several decisions followed by their wakes all stay available; retry a failed wake with identical text before you send that owner anything else — a different message to that owner retires the wake, and the retry then counts. A decision that does not land, including one another hook refuses, and its wake are each uncounted three times; a fourth attempt is counted. Any other `SendMessage` counts as non-resolution. While a teachback awaits your decision, decide it before any other counted call, including work described here for another teammate: the redundant confirm, a nudge, a dispatch, and arming a watcher all wait until no teachback is pending. A HALT and a blocker report do not wait: the HALT messages, the signal task, its block edges and closing it are not counted. A denied call did not run. A denial can name a task before its teammate's notify message reaches you: read that task's file, which is never counted, and decide from it. After the first denial, use the delivered payload and perform the normal accept/reject-then-wake pair in the same turn. If a payload is no longer in your context, read that task's file; otherwise keep the raw read for the deferred audit after the decision. Only an observed change in the pending target, revision, or submission content, or a new prompt the user typed, including one typed while you are working and one typed after your own edit of a pending teachback, resets the stopped latch; a failed resolution, an owner shutdown, an unrelated message, or a task file that cannot be read does not. A pending task whose file cannot be read stays pending: deciding it does not release the stop until its file reads again or is removed.

### Rejection — two-call atomic pair (BOTH required, `TaskUpdate` FIRST)

1. `TaskUpdate(taskId, metadata={"teachback_rejection": {...}})` (Task A) OR `TaskUpdate(taskId, metadata={"handoff_rejection": {...}})` (Task B) — payload `{reason, corrections, since, revision_number}`; for `since`, write the current UTC time to the second, as `date -u +%Y-%m-%dT%H:%M:%S+00:00` prints it
2. `SendMessage(to="<teammate>", "[team-lead→<teammate>] Rejected on Task #<id>. REJECTION-PAYLOAD-BEGIN reason: <one-line summary> corrections: [<correction 1>, <correction 2>, ...] since: <canonical_since() output> revision_number: <the revision being rejected> REJECTION-PAYLOAD-END The payload is a verbatim copy of metadata.{teachback,handoff}_rejection. Revise.", summary="Rejected; revise")` — wakes the teammate; the corrections they act on ride the message

Both calls are **required**, and the ordering matches Acceptance for the same reason: the wake-signal `SendMessage` is what un-idles the teammate, who cannot self-observe the rejection metadata on a pull-only wait. If the `TaskUpdate` succeeds and the `SendMessage` errors, retry the send on the tool error. Skipping the `SendMessage` leaves the teammate idle on stale `awaiting_lead_completion`, never seeing the corrections — symmetric failure to skipping wake on acceptance. The teammate's `intentional_wait` does not auto-clear when you write rejection metadata; only the wake-signal triggers their CLEAR-and-revise flow. **3+ rejection cycles** on the same task is an imPACT META-BLOCK signal.

**Teammate self-completion carve-outs (predicate-witnessed)** — narrow exemptions where the teammate marks `completed` themselves:

| Carve-out | Trigger | Rule |
|---|---|---|
| Signal-tasks | `metadata.completion_type == "signal"` AND `metadata.type ∈ {"blocker", "algedonic"}` | Blocker- and algedonic-signal tasks self-complete; the task IS the signal, no HANDOFF to judge. Auditor observation tasks carry `completion_type="signal"` with NO `metadata.type`, so this predicate does not witness them — they self-complete as documented practice in the Concurrent Audit Protocol, not as a predicate-witnessed exemption. Do NOT add `metadata.type` to an auditor dispatch to make it fit the predicate; the carve-out set is a policy surface, not a template detail. |
| Secretary session briefing + memory-save | Owner's team-config `agentType` ∈ `SELF_COMPLETE_EXEMPT_AGENT_TYPES` (currently `{pact-secretary}`) or, where no team config exists (cloud sessions), the completing actor's harness-recorded type in that set | Secretary self-completes its session-briefing deliverable (`secretary: deliver session briefing`) as the final act of delivering the briefing, and its memory-save tasks; team-lead has no acceptance criteria for the secretary's own briefing or memory bookkeeping. Self-completion does not end the secretary's role (it stays alive as consultant + harvester). Resolved via team-config lookup on `member.agentType`, or in cloud sessions via the completing actor's harness-recorded type (hook frame and the platform's subagent `meta.json`), so the carve-out applies regardless of spawn name (`session-secretary`, etc.). |

The canonical predicate `is_self_complete_exempt(task, team_name)` in `shared/intentional_wait.py` witnesses ONLY these two surfaces. For surface 1 it checks the owner's team-config `agentType` or, where no team config exists (cloud sessions), the completing actor's harness-recorded type: the gate passes it as `actor_agent_type` / `actor_name`, resolved from the hook frame and the platform's subagent `meta.json` (in cloud sessions PACT's cloud roster, the records the lead's own `Agent` calls leave, also supplies the actor's NAME from a confirmed spawn record and cross-checks the `meta.json` name against it; it never supplies the type), never from the task. Where no team config exists, the claim and ordering gates, which ask about the task's owner rather than the completing actor, look the owner's type up in that cloud roster. When the completing actor's name is known, either check exempts only if that actor is the owner. It is a pure function read by the PostToolUse advisory gate `task_lifecycle_gate.py` (advisory-only — it cannot DENY; when a non-lead completes a non-exempt task it emits a `completion_disputed` writeback + an advisory: `self_completion` when the actor is the owner, `non_lead_completion` otherwise) as well as by your own inspection of the task file and audit tooling. No hook BLOCKS on it; the exemption is not enforced (nothing forces an exempt teammate to self-complete — that remains instruction-level). Pass `team_name` (read from session context) to get accurate exemption signal for surface 1; surface 2 is independent of `team_name`.

**Related (dispatch surface)**: `member.agentType="pact-secretary"` also gets a dispatch carve-out — no TEACHBACK (single-task dispatch). Second agentType-keyed carve-out, parallel to `SELF_COMPLETE_EXEMPT_AGENT_TYPES` (completion, above); two frozensets, two behavioral surfaces, fully decoupled. See `agents/pact-orchestrator.md` §11 + `commands/bootstrap.md`.

**Lead-driven force-completion (separate path, not predicate-witnessed)**:

| Path | Trigger | Rule |
|---|---|---|
| imPACT termination | `metadata.terminated == true` | You force-complete an unrecoverable agent's task via `TaskStop` + `TaskUpdate(status="completed", metadata={"terminated": true, "reason": "..."})`. See [imPACT.md](../commands/imPACT.md). The `terminated` marker is recognized directly by audit/inspection; `is_self_complete_exempt` does NOT cover this surface (the team-lead writes status=completed directly). |

**`TaskGet` metadata-blindness reminder**: `TaskGet` does NOT surface metadata. Read directly (the `{team_name}` path segment is the realigned team name — `pact-session-context.json`, `team_name` field):

```
cat "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/tasks/{team_name}/{taskId}.json" | jq .metadata.handoff
```

Accept or reject on the payload carried by the teammate's notify `SendMessage` — its arrival is demonstrable; it is the wake. The raw metadata read is a DEFERRED audit: run it at your next turn boundary, before acting on that teammate's next submission. A disk copy that is missing or diverges from the message copy is a data-integrity finding — record it per the Read-Trigger Precondition's deferred-audit point and, when the disk copy is absent, repair it by re-writing the payload to metadata from the message copy while it is still in your context, in one `TaskUpdate` with the finding, after your decision on that task has landed: a repair written while the teachback is still pending changes the submission and is a counted call. It is never a basis for rejecting a submission you have already acted on.

### Crossed-Wake Idles: Discriminate by Timestamp Direction

Your wake-signal `SendMessage` races the teammate's turn-end idle notification: inbox
files are written asynchronously on delivery, so a teammate's idle notification can
reach you AFTER your directive send while the teammate has not yet seen the wake. This
happens at every wait-resolution seam — teachback acceptance, HANDOFF acceptance,
commit confirmation, rejection — and identically under in-process and tmux
teammateMode: the race is delivery-ordering, not mode-specific. The
teachback-acceptance seam named here is this delivery-ordering race — your wake
crossing the teammate's idle notification — not the disk-read stranding race the
TaskUpdate-first pair ordering removed. The idle
notification alone cannot distinguish "idle because my wake has not landed yet"
from "idle because the teammate stalled".

Discriminate by direction — the race crosses your directive in BOTH orders.
An idle notification from a teammate you have just directed (any wake,
confirm, or other send that resolves the teammate's wait) either predates
your directive send or postdates it, and the two cases get different
handling:

- **A notification that predates your directive send is a straggler.** The
  idle event fires at the end of the teammate's turn, so a tick generated
  before your directive was sent is a late delivery of prior-turn state.
  Take no action and proceed — it is not a stall signal at all.
- **On ambiguous timestamps, one durable read settles it.** Take the durable
  read of step 1 below (raw JSON — `TaskGet` is metadata-blind) and apply its
  predicate: a claim present means the teammate is proceeding on the
  directive; a claim absent falls through to the postdating procedure (one
  redundant confirm, then stop).
- **Two idle ticks before any stall diagnosis.** A single tick is never
  evidence, and a tick that predates your directive send never counts —
  count only ticks that postdate the send or remain ambiguous. Escalate
  only on task-file-mtime plus sustained-silence
  evidence (see [pact-agent-stall.md](pact-agent-stall.md)).
- **Never accelerate nudging in response to idle ticks.** Patience is the
  counter: faster sends produce the crossed-message rhythm, they do not
  resolve it.

When the notification postdates your directive send, the teammate may not
have acted on it yet — apply the redundant-confirm procedure. Decide any
pending teachback first: the confirm below is counted while one is pending.

1. **On an idle notification that postdates your directive send**, take a durable read
   of the teammate's task (raw JSON — `TaskGet` is metadata-blind). If the read
   shows the wait resolved AND acted on (e.g., the follow-on task claimed), do
   nothing: the wake landed.
2. **If the durable read shows the wait resolved but not yet acted on (or
   unresolved)**, send exactly ONE redundant confirm naming the actionable durable
   state (e.g., "your teachback on Task A was accepted and A is completed on disk;
   Task B is claimable now"). Name the state,
   not "checking in" — the confirm must let the teammate act from it alone, because
   it may render before your original wake.
3. **Further idle ticks are NOT stalls.** After the one redundant confirm, send no
   further confirms and do not read subsequent idle notifications as stall
   evidence. Escalate to stall diagnosis (see [pact-agent-stall.md](pact-agent-stall.md))
   only on task-file-mtime plus sustained-silence evidence: the task file unchanged
   AND no inbound `SendMessage` from the teammate across multiple idle cycles well
   past your directive send.

**Non-goal — no synchronous SEND-SIDE wake detection.** Do not attempt to close this race with a
synchronous hook on the lead's send path, and reject future proposals to reintroduce one: `SendMessage`
does fire `PreToolUse`, but that hook runs before delivery, so it cannot observe
the wake; `PostToolUse` remains unmeasured, not refuted; inbox files are written
asynchronously on delivery; ordinary `TeammateIdle` notifications fire at turn-end regardless of what has just
landed in the recipient's inbox. Synchronous SEND-SIDE wake/send detection is therefore
dead-by-construction and historically produced near-100% false positives.

**Receive-side exception.** The non-goal covers the lead's send path only: a `TeammateIdle` hook may
briefly delay an in-process teammate's idle so a message arriving meanwhile can be delivered before the idle is announced.
Crossings still occur, so apply the redundant-confirm procedure above unchanged.

The receive-side hold supplements, and does not replace, the existing mitigation layer: redundant-by-design wake handling on both sides (this rule
plus the teammate-side disk-first re-read in
[pact-agent-teams §On Wake](../skills/pact-agent-teams/SKILL.md#on-wake-disk-first-re-read-seam-agnostic))
plus the duration-keyed `missed_wake_scan` hook that re-surfaces stale
`awaiting_lead_completion` waits at your next user prompt or session start. Deferred-audit content comparison remains a non-goal: the delivered message drains from disk on recipient consumption and survives only in the recipient's conversation context, so no hook running at a later turn boundary can read the message bytes — the deferred disk-vs-message audit is instruction-layer by necessity; reject future proposals to mechanize it. The
two-call atomic pairs above are unchanged by this rule — TaskUpdate-first ordering
stays load-bearing.

---

## Teachback Review

The Task A + Task B dispatch shape gates implementation work behind teachback approval. When dispatching, you create:

- **Task A**: `subject="<role>: TEACHBACK for <feature>"`, owner = teammate. Description states: "Submit TEACHBACK via `metadata.teachback_submit`. SET `intentional_wait{reason=awaiting_lead_completion}`. Do NOT begin Task B."
- **Task B**: `subject="<role>: <primary mission>"`, owner = teammate, `blockedBy=[<Task A id>]`.

Both tasks are created at dispatch time; the teammate receives both in their initial `TaskList` view, with B greyed out by `blockedBy`. **Create Task A FIRST**, before Task B, so the teachback gate gets the LOWER id (creating B first inverts the intuitive "lower id = earlier" reading). Task A's description must NOT name Task B by id — point the teammate at Task B by its subject pattern so A is creatable before B exists. Canonical create sequence: `agents/pact-orchestrator.md` §11 + the command dispatch templates' [Teachback-Gated Dispatch](../commands/orchestrate.md#teachback-gated-dispatch).

**Reviewing the TEACHBACK**:

Decide from the `metadata.teachback_submit` payload the teammate's notify `SendMessage` carries. The raw read below is the deferred audit: run it after the accept-or-reject pair. Read first only when the payload is no longer in your context; the acceptance-stall gate does not count `Read` or the command below (the `{team_name}` path segment is the realigned team name — `pact-session-context.json`, `team_name` field):

```
cat "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/tasks/{team_name}/{A_id}.json" | jq .metadata.teachback_submit
```

### Read-Trigger Precondition

Before the raw JSON read above is load-bearing, you MUST wait for teammate's wake-signal `SendMessage`. The 4-point rule:

1. **Wake-signal `SendMessage` is the load-bearing content-arrival signal.** The teammate's notify `SendMessage` (sent immediately after their `metadata.teachback_submit` write per [pact-teachback Step 2](../skills/pact-teachback/SKILL.md)) is the only durable signal that the metadata write has landed on disk. Acting on a raw JSON read before that `SendMessage` arrives risks reading empty or stale metadata mid-write.
2. **Raw read MUST follow `SendMessage` receipt, not precede it.** The ordering is: teammate writes `metadata.teachback_submit` → teammate sends notify `SendMessage` → platform poller delivers between-tool-call → your turn opens with the `SendMessage` in context → you decide from the payload it carries and make the accept-or-reject pair → THEN you read `cat "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/tasks/{team_name}/{A_id}.json" | jq .metadata.teachback_submit`. Reversing this order produces false-empty reads that have historically triggered false-positive rejection cycles.
3. **Mitigation for residual race.** If your raw read returns empty `{}`, the metadata write may still be in flight on the platform side. The payload the `SendMessage` carried stays the basis of your decision and the raw read is audit-only. Before you treat an empty read as a missing disk copy under point 4, re-read after a brief 1-2s delay and treat empty as authoritative only if both reads agree. Do NOT reject a teachback or HANDOFF on an empty raw read.
4. **Deferred audit — disk vs message.** After acting on a message-carried payload, compare it field-by-field against a fresh raw read of the task metadata at your next turn boundary, BEFORE acting on that teammate's next submission. A disk copy that is missing or diverges from the message copy is a data-integrity finding regardless of origin (the divergence can be a failed disk write OR sender-side composition drift — the channel is faithful, the composer is fallible): record `metadata.integrity_finding` on the affected task and surface it; never reject an already-acted-on submission for it, and never re-attempt it with a hook — the message copy has no durable on-disk home (the inbox drains on delivery), so no later-turn hook can read the message bytes. `metadata.integrity_finding` is advisory by design — no automated reader consumes it; you record the divergence and act on it. When the disk copy is absent, repair it by re-writing the payload to metadata from the message copy while it is still in your context; write the finding and the repair in one `TaskUpdate`, after your decision on that task has landed.

The symmetric rule applies to HANDOFF inspection (the raw `cat ... | jq .metadata.handoff` read in §Completion Authority above): wait for teammate's wake-signal `SendMessage` there too before treating the raw read as authoritative. The deferred audit of point 4 applies identically to the HANDOFF path.

The same precondition applies symmetrically to the **rejection-receipt path** (see [Rejection Flow](#rejection-flow) below): the teammate must wait for the lead's wake-signal `SendMessage` notifying of `metadata.teachback_rejection` or `metadata.handoff_rejection` BEFORE reading the rejection metadata via raw JSON. The asymmetry on either side produces the same read-after-write race class.

Compare against the dispatched task description. Apply the validation discipline from [Validating Incoming Teachbacks](#validating-incoming-teachbacks) — check for both misstatements AND omissions.

**Optional audit step** — write a `teachback_resolution` record before flipping status:

```
TaskUpdate(A_id, metadata={"teachback_resolution": {
    "conditions_met": true,
    "resolution_comment": "<optional one-line rationale>"
}})
```

This write is optional but recommended for audit. It is NOT one of the required calls below.

**Approving the TEACHBACK — two-call atomic pair (BOTH required, `TaskUpdate` FIRST)**:

```
TaskUpdate(A_id, status="completed")
SendMessage(
    to="<teammate>",
    message=(
        "[team-lead→<teammate>] Teachback accepted on Task #<A_id>. "
        "Task B (#<B_id>) is now claimable."
    ),
    summary="Teachback accepted; Task B claimable"
)
```

The status flip is the load-bearing approval action; the `SendMessage` is the load-bearing wake. Ordering is load-bearing for the same reason as the top-of-file Acceptance pair — `TaskUpdate` first, then the wake-signal `SendMessage` as the last call; if the `TaskUpdate` succeeds and the `SendMessage` errors, retry the send on the tool error.

**Rejecting the TEACHBACK** — see [Rejection Flow](#rejection-flow) below.

> ⚠️ DO NOT mark Task B `completed` and DO NOT mark Task B `pending`. Task B stays `pending` (its initial state) until the teammate claims it (`status=in_progress`) after wake. Your acceptance affects Task A only; Task B's lifecycle is the teammate's to drive (claim → work → submit HANDOFF → idle for your HANDOFF acceptance).

### Validating Incoming Teachbacks

When an agent sends a TEACHBACK, **compare it against the task as you dispatched it — check for both misstatements AND omissions of the objective, constraints, or success criteria**. If you spot a misunderstanding, do NOT accept: write `metadata.teachback_rejection` with the correction and send a correction `SendMessage`. The agent is idling on `awaiting_lead_completion` (blocked, not yet working), so the block holds until you accept — there is no proceed-race; reject and let the agent revise on Task A. Prevents **misunderstanding disguised as agreement** from going undetected until TEST phase. Once decided, follow the [Acceptance or Rejection two-call atomic pair](#completion-authority).

### Directive-Reflection Check

Before acting on ANY teammate protocol-boundary message — a teachback submit, a
HANDOFF notify, a staged-work report you are about to commit, a blocker report —
verify that every directive you sent that teammate MID-TURN (scope amendments,
corrections, re-instructions) is actually reflected in the deliverable the boundary
message describes. Delivery is not processing: a directive delivered while the
teammate was mid-turn does not render in their context until a later turn boundary,
so their boundary message can faithfully describe a deliverable that silently
predates your directive.

- Track outstanding mid-turn directives per teammate (a task-metadata note
  suffices); at each boundary message, tick them off against the reported scope.
  This extends [Validating Incoming Teachbacks](#validating-incoming-teachbacks):
  that check compares the teachback against the task AS DISPATCHED; this check
  compares the deliverable against directives sent AFTER dispatch.
- The staged-work-to-commit boundary is the highest-stakes instance: compare the
  reported stage scope (`git diff --cached --stat`) against every outstanding
  amendment BEFORE committing. A mismatch means hold the commit and re-instruct.
- Teammate-side complement: teammates drain their inbox before composing boundary
  messages and state the drain in the message (see
  [pact-agent-teams §Boundary-Drain Rule](../skills/pact-agent-teams/SKILL.md#boundary-drain-rule)).
  A `boundary-drain: inbox empty` report shifts the residual risk to messages still
  in flight at drain time — your reflection check is the backstop either way, and a
  boundary message with NO drain report is itself a signal to check more carefully.
  The drain report always begins with the literal marker `boundary-drain:`, so its
  presence is mechanically checkable — scan the boundary message text for that
  substring rather than judging from prose whether a drain was reported.

A deliverable that reflects pre-directive scope because your directive crossed it
in flight is a no-fault ordering artifact: reject with corrections naming the
current scope (per [Rejection Flow](#rejection-flow)) — do not treat it as the
teammate misunderstanding the original dispatch.

---

## Rejection Flow

Teachback or HANDOFF inadequate? Reject with **dual-channel delivery** (metadata + `SendMessage`). Same shape for both rejection types:

**Teachback rejection** (`TaskUpdate` FIRST):

```
TaskUpdate(A_id, metadata={"teachback_rejection": {
    "reason": "<one-line summary>",
    "corrections": ["<correction 1>", "<correction 2>", ...],
    "since": "<canonical_since() output>",
    "revision_number": <the revision being rejected: the teammate's current metadata.revision_number, 1 when absent>
}})
SendMessage(
    to="<teammate>",
    message=(
        "[team-lead→<teammate>] Teachback rejected on Task #<A_id>. "
        "REJECTION-PAYLOAD-BEGIN "
        "reason: <one-line summary> "
        "corrections: [<correction 1>, <correction 2>, ...] "
        "since: <canonical_since() output> "
        "revision_number: <the revision being rejected> "
        "REJECTION-PAYLOAD-END "
        "The payload is a verbatim copy of metadata.teachback_rejection. Revise and re-submit. "
        "Task A remains in_progress."
    ),
    summary="Teachback rejected; revise"
)
```

**HANDOFF rejection** (Task B, `TaskUpdate` FIRST):

```
TaskUpdate(B_id, metadata={"handoff_rejection": {
    "reason": "...",
    "corrections": [...],
    "since": "<canonical_since() output>",
    "revision_number": <the revision being rejected: the teammate's current metadata.revision_number, 1 when absent>
}})
SendMessage(
    to="<teammate>",
    message=(
        "[team-lead→<teammate>] HANDOFF rejected on Task #<B_id>. "
        "REJECTION-PAYLOAD-BEGIN "
        "reason: <one-line summary> "
        "corrections: [<correction 1>, <correction 2>, ...] "
        "since: <canonical_since() output> "
        "revision_number: <the revision being rejected> "
        "REJECTION-PAYLOAD-END "
        "The payload is a verbatim copy of metadata.handoff_rejection. Revise."
    ),
    summary="HANDOFF rejected; revise"
)
```

**Why dual-channel**: metadata gives the durable revision spec; the wake-signal `SendMessage` carries that payload verbatim, so the teammate wakes and reads the corrections in the message itself — the disk copy is confirmation, not the primary. Single-channel via metadata only fails because the idle teammate can't self-wake to read it. Single-channel via `SendMessage` only loses durability — the corrections need to survive teammate compaction or agent restart.

**Recovery flow on rejection**:

1. Lead writes rejection metadata + sends wake-signal.
2. Teammate wakes on the message, CLEARs `intentional_wait`, reads the rejection payload the message carries (the disk copy is confirmation).
3. Teammate revises (`metadata.teachback_submit` for A, or revises deliverable + `metadata.handoff` for B).
4. Teammate raises `metadata.revision_number` by one in the same `TaskUpdate` that writes the revised deliverable, sends the notify `SendMessage` carrying the revised payload verbatim, re-SETs `intentional_wait` with a fresh `since` and a `covers_since` equal to it.
5. Lead reviews; either accepts (per [Completion Authority](#completion-authority)) or rejects again, setting `revision_number` to the revision being rejected: the teammate's current `metadata.revision_number`, 1 when absent.

> **Cycle limit**: 3+ rejection cycles on the same task is an imPACT META-BLOCK signal. See [imPACT.md](../commands/imPACT.md).

---
