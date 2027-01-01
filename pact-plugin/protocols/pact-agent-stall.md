## Agent Stall Detection

**Stalled indicators** (Agent Teams model):
- TeammateIdle event received but no completion message or blocker was sent via `SendMessage`
- Task status in `TaskList` shows `in_progress` but no `SendMessage` activity from the teammate
- Teammate process terminated without sending a completion message or blocker via `SendMessage`, and its task carries no `intentional_wait`, stale or not

Detection is event-driven: check at signal monitoring points (after dispatch, on TeammateIdle events, on `SendMessage` receipt). If a teammate goes idle without sending a completion message or blocker, treat as
stalled immediately — UNLESS the idle crosses a directive you just sent in
either order (a tick whose timestamp predates your send is a straggler from
prior-turn state; a tick that postdates it may simply not have been acted on
yet), or the task carries an `intentional_wait`, stale or not: those idles are
delivery-ordering artifacts, not stalls. Discriminate by direction in
[pact-completion-authority.md](pact-completion-authority.md#crossed-wake-idles-discriminate-by-timestamp-direction)
— a predating tick takes no action, a postdating tick gets the
one-redundant-confirm rule — and escalate to stall diagnosis only on
task-file-mtime plus sustained-silence evidence.
A run that ended with a report is not a stall either when its task carries an
`intentional_wait`, stale or not: the teammate is waiting, and your next
`SendMessage` resumes it. If you can resolve the wait, do so, stale or not. If you
cannot and the wait is stale, ask once whether the teammate still waits. A reply or a
new wait report is an answer: do not ask again about that wait. Go on to stall
diagnosis only when neither comes.

**Relationship to agent state model**: Stall detection is the binary endpoint (active vs. stalled). For finer-grained mid-execution assessment (converging/exploring/stuck), see the agent state model in [pact-variety.md](pact-variety.md#agent-state-model). An agent assessed as "stuck" via progress signals may stall if not intervened upon.

### Recovery Protocol

1. Check the teammate's `TaskList` status and any partial task metadata or `SendMessage` output for context on what happened
2. Mark the stalled agent task as `completed` with `metadata={"stalled": true, "reason": "{what happened}"}`
3. Assess: Is the work partially done? Can it be continued from where it stopped?
4. Create a new agent task and spawn a new teammate to retry or continue the work, passing any partial output as context
5. If stall persists after 1 retry, emit an **ALERT** algedonic signal (META-BLOCK category)

### Prevention

Include in agent prompts: "If you encounter an error that prevents completion, send a message via `SendMessage` describing what you completed and store a partial HANDOFF in task metadata rather than silently failing."

### Non-Happy-Path Task Termination

When an agent cannot complete normally (stall, failure, or unresolvable blocker), mark its task as `completed` with descriptive metadata:

Metadata: `{"stalled": true, "reason": "..."}` | `{"failed": true, "reason": "..."}` | `{"blocked": true, "blocker_task": "..."}`

**Convention**: All non-happy-path terminations use `completed` with metadata — no `failed` status exists. This preserves the `pending → in_progress → completed` lifecycle.

---
