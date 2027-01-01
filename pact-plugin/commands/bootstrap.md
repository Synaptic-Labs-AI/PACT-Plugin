---
description: PACT session-start ritual — identify the session team (platform-provisioned), secretary spawn, paused-state surface, bootstrap marker
---

# Session-Start Ritual

The persona body's §2 Session-Start Ritual is your invocation contract; this command holds the mechanical detail. Execute the steps below in order, substituting Session Placeholder Variables from your context.

---

## Step 1 — Identify the session team

Read `team_name` from the **Current Session** block of the project memory file: the path on the `Project memory file:` line of the SessionStart context; if there is no such line, the path printed by `python3 "{plugin_root}/skills/pact-memory/scripts/cli.py" project-file` (the block that records `{plugin_root}` is the one you are looking for, so here take `{plugin_root}` from the SessionStart context, else from the last-resort fallback under Session Placeholder Variables); if either source says the file is unavailable, there is no Current Session block to read: take `team_name` from the session context only; if that command fails to run, `$CLAUDE_PROJECT_DIR/.claude/CLAUDE.md`, else `$CLAUDE_PROJECT_DIR/CLAUDE.md`. The `session_init` hook writes this block at session start.

The platform manages exactly one team per session, named `{team_name}` — it is provisioned automatically; you do not create it (the `TeamCreate`/`TeamDelete` tools no longer exist). Use `{team_name}` for every specialist dispatch.

**Team-config expectations (bidirectional)**: on resume, a PRESENT team config is reused — never re-create it. An ABSENT config is the NORM after a clean session end — the platform provisions the session team; both states are normal, neither is corruption. The exception: when a notice, a SessionStart line or a refused spawn names a team split, follow the team-split recovery in `pact-state-recovery.md` before spawning any specialist, and when it says PACT cannot tell which team is this session's, spawn no one, the secretary included, until that recovery's realign command succeeds. **Ghost-detection**: if a spawn or send fails with a team-not-found error, do NOT blind-retry `Agent()` — the platform spawn is non-atomic and the process may already be running. Check for inbound messages from the "failed" agent name first; re-spawn only if it stays silent.

## Step 2 — Spawn `pact-secretary`

Spawn the session secretary using single-task dispatch — the `pact-secretary` agentType is exempt from the teachback gate. No Task A teachback round-trip.

**Run the journal check at the end of this step first, on every run of this ritual, the first one included. Do steps 1 to 3 only when it says respawn.**

1. `TaskCreate(subject="secretary: deliver session briefing", description="<full mission: deliver session briefing on spawn, answer memory queries during the session, process HANDOFFs at workflow boundaries; CONTEXT / MISSION / INSTRUCTIONS / GUIDELINES per the orchestrator persona §13 Recommended Agent Prompting Structure>")` — single work task. The subject names a **discrete deliverable** (the briefing), NOT the secretary's standing role; the standing duties (memory queries, HANDOFF harvest) live in the description as mission context and are tracked by their own later tasks.
2. `TaskUpdate(task_id, owner="secretary")` — assign to the secretary; no `addBlockedBy` (no teachback gate)
3. `Agent(name="secretary", team_name="{team_name}", subagent_type="pact-secretary", description="Spawn session secretary", run_in_background: false, prompt="YOUR PACT ROLE: teammate (secretary).\n\nYou are joining team {team_name}. Send messages for your lead to `{lead_address}`. Team config: {team_config_path}. As your FIRST action, Invoke Skill(\"PACT:pact-team-registration\") to record your identity. If the Task tools are deferred, load them with ToolSearch \"select:TaskCreate,TaskUpdate,TaskList,TaskGet,SendMessage\". Then check `TaskList` for tasks assigned to you.")` Pass `run_in_background: false` when the live `Agent` schema has this parameter, otherwise leave it out.
    - **Use `subagent_type="pact-secretary"` and the canonical `name="secretary"` — the literal name is load-bearing**.
    - Fill `{team_config_path}` with the team config path from the orchestrator persona's §2, never hardcoded; the secretary's inbox drain reads that path's directory. When no team config exists, drop the `Team config: {team_config_path}.` sentence.

The secretary delivers the session briefing at spawn, answers memory queries during the session, and processes HANDOFFs at workflow boundaries. The briefing task is a discrete deliverable: the secretary MUST self-complete it (`TaskUpdate(status="completed")`) as the final act of delivering the briefing — you do NOT complete it, and you MUST NOT expect to. One exception: when the secretary still lacks Task tools and branch G of the persona's First-spawn verification applies, complete the briefing task yourself once the briefing arrives. Completing the task does NOT end the secretary's role; it continues as memory consultant and HANDOFF harvester for the rest of the session. Memory queries from any other agent are blocked until the secretary is alive.

Spawn the secretary **only once per session** and reuse it for every memory query and HANDOFF harvest, unless this check, or branch F of the persona's First-spawn verification, or its Agent Shutdown Guidance, calls for a respawn. The journal check:

```bash
grep -oE '^."v":1,"type":"(session_start".*"source":"(resume|startup|unknown|fork)"|(session_refreshed|teammates_stopped)"|dispatch_decision","decision":"(ALLOW|WARN|DENY","rule":"name_not_unique)".*"subagent_type":"(PACT:)?pact-secretary","name":"secretary")' "{session_dir}/session-journal.jsonl" | tail -1
```

Take the first case that applies:

1. A team config exists without a `secretary` entry in its `members[]`: respawn. A missing config does not count.
2. The command prints a `pact-secretary` line: reuse, also when a refreshed-workstream prompt says to respawn.
3. It prints any other line, or the SessionStart context carries a refreshed-workstream prompt or the sentence "No teammate of the earlier session is still running.": respawn.
4. It prints nothing or an error: reuse a secretary that owns an `in_progress` task; if there is none, respawn.

Never message the secretary to find out whether it still runs.

To respawn, first stop the old secretary by name with `TaskStop`; not found or not running counts as stopped. Then do steps 1 to 3 above, with the same name, before any `SendMessage` to that name: a send to a stopped name resurrects its stale transcript. After every respawn, do the refresh consumption write in Step 3.

If the spawn is refused because the name is in use, do not pick another name: `SendMessage` the listed secretary, name its briefing task and ask for the briefing. This is the one exception to the rule against a message to a stopped name, whether `TaskStop` succeeded or answered not found. If it cannot be reached, report that to the user. On any other error, correct the call and spawn again; for a team-not-found error, do what Step 1 says first.

## Step 3 — Surface paused state

Paused state is surfaced **automatically** by the `session_init` hook: when the previous session ran `/PACT:pause` — or ran `/PACT:wrap-up` and took its branch for a PR that exists but is not merged, which writes the same event — it wrote a `session_paused` event to the session journal, and `session_init` reads that event on resume and injects the paused-work prompt into the SessionStart context. There is **no `paused-state.json` file** — do not attempt to read one (nothing writes it). Watch the SessionStart context for a "Paused work detected" line. If it appears, **do not silently resume.** Surface it to the user and ask whether to continue the paused workflow or start fresh; their choice drives next-step dispatch.

**Refreshed state**: also watch the SessionStart context for a refreshed-workstream prompt (a "Refreshed workstream detected" line carrying a `refresh_ts=` key). If present, this is a DECLARED CONTINUATION, not a fresh start: surface the mid-flight state to the user (feature, next phase, worktrees, any HALT line) and AUTO-PROCEED to respawn the specialists the named next phase needs. Ask the user ONLY on inconsistency: the prompt's HALT line has no matching live blocker task in `TaskList` (or live blockers exist the prompt doesn't mention), a listed worktree path does not exist on disk, or the prompt's `team_name` (when present) does not match the `team_name` in the **Current Session** block. A HALT line always surfaces to the user regardless.

**Consumption write (fire-once)**: retire a refresh prompt by writing the consumption event, in each of these cases:

- A refresh prompt surfaced: write it immediately after confirming resumption (secretary running, mid-flight state surfaced), with the `refresh_ts=` value copied VERBATIM from the prompt.
- You respawned the secretary, whether or not a prompt appeared: run `python3 "{plugin_root}/hooks/shared/session_journal.py" read-last --session-dir '{session_dir}' --type session_refreshed`. If it prints an event, write the consumption event with that event's `ts` copied VERBATIM; if it prints `null`, there is nothing to write.

When both give the same value, write it once:

```bash
python3 "{plugin_root}/hooks/shared/session_journal.py" write \
  --type session_refresh_consumed --session-dir '{session_dir}' --stdin <<'JSON' &&
{"refresh_ts": "{refresh_ts}"}
JSON
python3 -I "{plugin_root}/hooks/shared/session_journal.py" verify-last --stdin <<'JSON' || { rc=$?; echo "[JOURNAL WRITE FAILED] bootstrap.md: write or read-back failed, exit=$rc" >&2; exit $rc; }
{"session_dir":"{session_dir}","exact":{"type":"session_refresh_consumed","refresh_ts":"{refresh_ts}"}}
JSON
```

If a journal block fails at a write or its read-back, read the last few lines of `{session_dir}/session-journal.jsonl`: if the expected event is there, the write landed, so do not write it again; otherwise re-run only that write and its read-back, once. Then run, in order, each write that follows it in the block, each with its read-back.

If the prompt said `refresh_ts=UNAVAILABLE`, skip the write (the prompt may re-surface once; its staleness downgrade bounds the repetition). In no other case write a refresh consumption event.

**Paused-state consumption write (fire-once)**: the paused prompt carries a `pause_ts=` key the same way, but it is triggered differently and the difference is the point. Write it as soon as the paused prompt has SURFACED and you have put the choice to the user — before their answer, and whichever way they answer. Substitute the `pause_ts=` value copied VERBATIM from the surfaced prompt:

```bash
python3 "{plugin_root}/hooks/shared/session_journal.py" write \
  --type session_pause_consumed --session-dir '{session_dir}' --stdin <<'JSON' &&
{"pause_ts": "{pause_ts}"}
JSON
python3 -I "{plugin_root}/hooks/shared/session_journal.py" verify-last --stdin <<'JSON' || { rc=$?; echo "[JOURNAL WRITE FAILED] bootstrap.md: write or read-back failed, exit=$rc" >&2; exit $rc; }
{"session_dir":"{session_dir}","exact":{"type":"session_pause_consumed","pause_ts":"{pause_ts}"}}
JSON
```

Three conditions apply: skip the write if the prompt said `pause_ts=UNAVAILABLE`, never write a consumption event when no paused prompt surfaced, and expect the event in the NEW session's journal on a quit-then-new-session resume. Write it for EVERY paused prompt that surfaces — a stale one, one reporting a merged or closed PR, one mentioned only as the losing claim beside a newer refreshed one, and **one the user answers by starting fresh rather than resuming**. Surfacing is the whole trigger. Do NOT gate this write on the user choosing to continue the paused workflow: that choice decides your next-step dispatch and decides nothing about this write.

Normally a consumption write follows a confirmed resumption, as the refresh write does. This one follows surfacing alone, because a paused claim left unretired surfaces again in later sessions and keeps each of them from rebuilding Working Memory.

A claim is read from the previous session, or from the session before it when the previous one did nothing, up to three sessions back. On a quit-then-new-session resume the consumption event lands in the new session's journal, and it is what stops a later session from finding the same claim again. Write it for every paused or refreshed prompt that surfaces.

## Step 4 — Plugin banner

Surface the plugin banner — a single line beginning `PACT plugin: ` — in the bootstrap-confirmation reply. The banner is pre-rendered by the `format_plugin_banner()` helper in `hooks/shared/plugin_manifest.py` (reading the live version from `plugin.json`) and delivered through the `session_init` SessionStart system reminder; no manual composition is needed — echo what the hook already produced. If the session-start system reminder has been dropped (post-compaction), fall back in order: (a) read the `- Plugin root:` line in CLAUDE.md's Current Session block (the path embeds the version), then (b) read `plugin.json["version"]` directly.

## Step 5 — Report the backlog

Run the backlog report unconditionally:

```bash
python3 "{plugin_root}/hooks/shared/backlog.py" show
```

This is a CALL SITE, not a boundary write: nothing has finished at session start, so
there is no witnessed transition and no status to set here. Report only the drift
FLAGS. Do NOT re-print the item list — the session-start block already showed it, and
a bookend that repeats what the reader just saw stops being read. If there are no
flags, say nothing at all: the block already proves the backlog was read. If the
report does not run, say so and carry on — never run `repair` here.

---

## Session Placeholder Variables

Command files use `{team_name}`, `{session_dir}`, `{plugin_root}`, `{lead_address}`, `{config_dir}`, and `{team_config_path}` as literal brace-wrapped placeholders. **Substitution is manual textual replacement** performed by the orchestrator before invoking shell commands — there is no template engine.

`{config_dir}` is this session's Claude config root — the value of `$CLAUDE_CONFIG_DIR` when set and non-empty, otherwise `$HOME/.claude`. Take it from `{session_dir}`, which is `{config_dir}/pact-sessions/<project>/<session id>`, by dropping its last three path segments, rather than shelling out for the variable. If `{session_dir}` is unavailable, read it with one `Bash` call, `echo "${CLAUDE_CONFIG_DIR:-$HOME/.claude}"`, and use the path it prints. Substitute it before running any command; never assume `~/.claude`. It is env-derived, so it has no CLAUDE.md line and no context-JSON key in the table below.

`{team_config_path}` is the team config path from the orchestrator persona's §2, built from `{config_dir}` and `{team_name}`. It exists only when a team config exists; when none does, drop every sentence that uses it. It is derived, so it has no CLAUDE.md line and no context-JSON key.

| Placeholder | CLAUDE.md line | Context JSON key | Description |
|-------------|---------------|-----------------|-------------|
| `{team_name}` | `- Team:` | `team_name` | Session team name |
| `{session_dir}` | `- Session dir:` | derived from `session_id` + `project_dir` | Session journal directory |
| `{plugin_root}` | `- Plugin root:` | `plugin_root` | Installed plugin root for CLI paths |
| `{lead_address}` | — | `lead_address` | Lead's `SendMessage` address (`team-lead` / `main`) |
| `{team_config_path}` | — | — | Team config path from the orchestrator persona's §2; present only when a team config exists |

**Source precedence**: when the `session_init` hook delivers substitution instructions inline (in the SessionStart system reminder at the top of the session), **those hook-delivered values are authoritative** and take precedence over the Current Session block in the project memory file (Step 1). That block is the fallback source, used only when the hook context has been lost (e.g., after compaction drops the initial system reminder). One exception: when the hook names `{plugin_root}` as unavailable, resolve it through the fallbacks below, ending with the last-resort fallback; a team name or session dir the hook names as unavailable stays unavailable until the next clean start.

**Per-field fallback**: if an individual variable is missing from the Current Session block (e.g., a session block written by an older `session_init` that didn't record `- Plugin root:`), fall back to `pact-session-context.json` in the current session directory for that one variable. Do not re-read the whole set from JSON when a single field is missing. Treat a fallback `{plugin_root}` that is not an absolute path, or that contains `$`, `` ` ``, `"`, `\`, `!` or a line break, as unusable and move to the next fallback; skip a Current Session block the hook has reported as stale the same way. `{lead_address}` has no CLAUDE.md line: if the hook sentence is lost, read `lead_address` from `pact-session-context.json`; if that is absent, use `team-lead` in a local session and `main` in a cloud session.

**Last-resort fallback for `{plugin_root}`**: if both the Current Session block and `pact-session-context.json` are unavailable, first read `<config dir>`: the absolute path in `$CLAUDE_CONFIG_DIR` when it is set and not empty, and otherwise the absolute path of the `.claude` folder in your home folder, never a path that starts with `~`. No injected path carries `<config dir>` in this case, so read it with one `Bash` call, `echo "${CLAUDE_CONFIG_DIR:-$HOME/.claude}"`, and use the path it prints. Then check the plugin's protocols link with `Glob`, `path` `<config dir>/protocols/pact-plugin` and `pattern` `./pact-protocols.md`. Give the link itself as `path`: `Glob` follows neither a link inside `pattern` nor a `..` after a link in `path`. If `Glob` returns the file, use `<config dir>/protocols/pact-plugin/../` (symlink traversal), with `<config dir>` the path the `echo` printed, as `{plugin_root}`. On zero matches or a `Glob` error, stop and report the issue to the user rather than continuing with a broken path.

---

## Marker (hook-managed)

The bootstrap-complete marker at `<session_dir>/bootstrap-complete` is written by the `bootstrap_marker_writer.py` UserPromptSubmit hook once the ritual's pre-conditions are observable on disk: team config exists AND `secretary` is in `members[]`. The marker self-installs on the next user prompt after Steps 1-2 complete. No LLM action is required for the marker.

If a `bootstrap_gate` PreToolUse refusal indicates the marker is missing after the ritual, see the `bootstrap_marker_writer.py` source for the pre-condition checks; the most likely cause is a delayed secretary spawn that hasn't yet propagated to `{config_dir}/teams/{team_name}/config.json`. The `{team_name}` segment is the realigned team name — read it from `pact-session-context.json` (`team_name` field).
