---
description: Pause the session — consolidate memory, persist state, shut down teammates
---
# PACT Pause Protocol

Pause the current session for later resumption. This is a **memory-critical subset of wrap-up** — it consolidates knowledge and persists session state without cleaning up the worktree or deleting tasks.

> **Cross-reference**: For full end-of-session cleanup (worktree removal, task audit, session decision), see [wrap-up.md](wrap-up.md). Pause is invoked automatically when the user chooses "Pause work for now" in `/PACT:peer-review`, `/PACT:comPACT`, or `/PACT:wrap-up`.

---

## When to Use

- PR is open but not ready to merge
- User wants to pause work and resume later (same or different session)
- End of day / context switch — preserve knowledge before teammates shut down

---

## Steps

> **CRITICAL**: Steps 1-3 (consolidation) MUST complete BEFORE step 6 (teammate shutdown). The secretary needs to be alive to process HANDOFFs.

### 1. Memory Consolidation (Pass 2)

```
TaskCreate(subject="secretary: session consolidation (Pass 2)",
  description="Run Consolidation Harvest for team {team_name}. Follow the Consolidation Harvest workflow in your pact-handoff-harvest skill. Report summary when done.")
TaskUpdate(taskId, owner="secretary")
```

### 2. Documentation Sync

Run `/PACT:pin-memory` (no arguments): Reviews the session for pin-worthy context and pins what matters.

### 3. Orchestration Retrospective

Delegate calibration data save to the secretary:

```
TaskCreate(subject="secretary: save orchestration retrospective",
  description="Save orchestration calibration: context='Orchestration retrospective for {feature}', goal='Calibrate orchestration judgment via second-order observation', decisions=[variety accuracy, specialist fit, phase efficiency], entities=['orchestration_calibration', '{domain}']. Report summary when done.")
TaskUpdate(taskId, owner="secretary")
```

**Skip when**: Session was trivial (single comPACT, no variety assessment performed).

### 4. Task Status Report

Report task summary without deleting any tasks:

```
1. TaskList: Review all session tasks
2. Report: "Session has N tasks (X completed, Y in_progress, Z pending)"
3. Do NOT delete or complete any tasks — they must survive for session resume
```

### 5. Write Paused State to Session Journal

Persist session state as a `session_paused` event in the session journal. The event contains PR number, branch, worktree path, and consolidation status — detected by `session_init.py` on resume. See [pact-state-recovery.md](../protocols/pact-state-recovery.md) for the full recovery protocol.

When consolidation ran successfully (step 3 completed), ALSO emit a `session_consolidated` event BEFORE the `session_paused` write. This is the signal consumed by `check_unpaused_pr` in `session_end.py` so the SessionEnd hook can recognize consolidation-ran sessions uniformly whether they went through wrap-up or pause. The bash template below is **shell-clamped** via a three-branch `case` statement — `true` emits, `false` is a no-op, and anything else (empty string, `True`, `TRUE`, a stray integer, an accidental placeholder) fails fast with a stderr message and non-zero exit. The orchestrator MUST pass the literal string `true` or `false` for `{true_or_false}` (matching `session_paused`'s `consolidation_completed` field type); any other value is treated as a template-substitution bug, not a caller convention.

```bash
set -e
trap 'rc=$?; echo "[JOURNAL WRITE FAILED] pause.md (bash line $LINENO): \"${BASH_COMMAND%%$'\''\n'\''*}\" exit=$rc" >&2; exit $rc' ERR
# Emit session_consolidated only when consolidation actually ran in step 3.
# Shell-clamped via case/esac so the prose contract is enforced mechanically
# — the session_consolidated signal cannot be falsely emitted when
# consolidation did not run, and an invalid flag value fails fast rather
# than silently taking the false branch.
case '{true_or_false}' in
  true)
    python3 "{plugin_root}/hooks/shared/session_journal.py" write \
      --type session_consolidated --session-dir '{session_dir}' --stdin <<'JSON' &&
{"pass": 2, "task_count": {task_count}, "memories_saved": {memories_saved}}
JSON
    python3 -I "{plugin_root}/hooks/shared/session_journal.py" verify-last --stdin <<'JSON' || { rc=$?; echo "[JOURNAL WRITE FAILED] pause.md: write or read-back failed, exit=$rc" >&2; exit $rc; }
{"session_dir":"{session_dir}","exact":{"type":"session_consolidated","pass":2,"task_count":{task_count},"memories_saved":{memories_saved}}}
JSON
    ;;
  false)
    ;;  # intentional no-op
  *)
    echo "[pause.md] invalid {true_or_false} flag: '{true_or_false}' (expected literal 'true' or 'false')" >&2
    exit 1
    ;;
esac
python3 "{plugin_root}/hooks/shared/session_journal.py" write \
  --type session_paused --session-dir '{session_dir}' --stdin <<'JSON' &&
{"pr_number": {pr_number}, "pr_url": "{pr_url}", "branch": "{branch}", "worktree_path": "{worktree_path}", "consolidation_completed": {true_or_false}, "team_name": "{team_name}"}
JSON
python3 -I "{plugin_root}/hooks/shared/session_journal.py" verify-last --stdin <<'JSON' || { rc=$?; echo "[JOURNAL WRITE FAILED] pause.md: write or read-back failed, exit=$rc" >&2; exit $rc; }
{"session_dir":"{session_dir}","exact":{"type":"session_paused","pr_number":{pr_number},"consolidation_completed":{true_or_false},"team_name":"{team_name}"}}
JSON
```

> ⚠️ **Heredoc-stdin contract**: This write uses `--stdin <<'JSON' ... JSON` (quoted delimiter). The quoted delimiter disables bash variable expansion, so an apostrophe in `{branch}` (e.g., `feat/o'connor-fix`) or in `{pr_url}` cannot close the shell quote and silently drop the event. The orchestrator must still produce JSON-valid string content (escape `\"`, `\\`, and control chars when constructing the body). If a journal block fails at a write or its read-back, read the last few lines of `{session_dir}/session-journal.jsonl`: if the expected event is there, the write landed, so do not write it again; otherwise re-run only that write and its read-back, once. Then run, in order, each write that follows it in the block, each with its read-back.

**Event fields**:
| Field | Type | Description |
|-------|------|-------------|
| `pr_number` | integer | GitHub PR number |
| `pr_url` | string | Full URL to the PR |
| `branch` | string | Git branch name |
| `worktree_path` | string | Absolute path to the worktree |
| `consolidation_completed` | boolean | Whether memory consolidation finished successfully |
| `team_name` | string | Session team name (format: `pact-{session_hash}`) |

The timestamp (`ts`) is set automatically by `make_event()`.

### 6. Shut Down Teammates

Shut down each active teammate **by name**, staggered 1 teammate per turn, the secretary last. `TaskStop("{teammate_name}")` is the termination primitive and the only call this loop makes: do NOT send a `shutdown_request` first.

```
For each active teammate except the secretary:
  TaskStop("{teammate_name}")
```

Treat a `TaskStop` not-found / already-exited error as already-stopped success and CONTINUE the loop — never abort mid-iteration; an abort strands later teammates unstopped.

The secretary must have completed consolidation tasks (steps 1 and 3) before it is stopped. Stop it last. Just before that, record its stop, also when it is no longer running, so that `/PACT:bootstrap` respawns it if work goes on:

```bash
python3 "{plugin_root}/hooks/shared/session_journal.py" write \
  --type teammates_stopped --session-dir '{session_dir}' --stdin <<'JSON' &&
{}
JSON
python3 -I "{plugin_root}/hooks/shared/session_journal.py" verify-last --stdin <<'JSON' || { rc=$?; echo "[JOURNAL WRITE FAILED] pause.md: write or read-back failed, exit=$rc" >&2; exit $rc; }
{"session_dir":"{session_dir}","exact":{"type":"teammates_stopped"}}
JSON
```

If this block fails, run it once more; a second copy of the event does no harm. Then stop the secretary at once with `TaskStop("secretary")`, whether or not the block succeeded; a not-found error counts as stopped. If it failed twice and work goes on after the stop, spawn the secretary again without the journal check, with steps 1 to 3 of `/PACT:bootstrap` Step 2, before any message to that name.

EXPECTED post-state: each stop removes that member's roster entry — the config FILE and the team IDENTITY survive; a lead-only roster is the correct post-pause state, not corruption. Do NOT add a synchronous confirmation step — verify by a disk re-read of the team config, or simply proceed. Do NOT message a stopped teammate: a send resurrects its stale transcript and re-adds the member. If work goes on, run `/PACT:bootstrap` first. Do NOT delete the team — it will be garbage-collected or reused on resume.

After the teammate loop, prune review scratch to the newest round: `python3 "{plugin_root}/scripts/review_scratch.py" prune --session 3f2a9c1e --root "${TMPDIR:-/tmp}/pact-review-3f2a9c1e" --keep 1`, with the 8 characters after `session-` in the team name in place of `3f2a9c1e` (or, when the team name carries no `session-` prefix, the first 8 characters of the session id). Run the prune with a shell timeout of at least 10 minutes and never stop it: if it is moved to the background at its shell timeout, wait for that background task to finish. If it ended without finishing (stopped at its shell timeout), run the same prune once more, and if that one also ends without finishing, continue. It was moved to the background when the tool result names a background task in place of the prune's output, and it ended without finishing when the result reports the shell timeout, names no background task, and carries no `review-scratch: prune keep=` summary line. If the prune is refused with `another review-scratch command is working in root`, wait for every review-scratch command of this session still running in the background to finish, then run the same prune once more, and if it is refused the same way again, continue. Report a non-zero exit and every warning line the prune prints, at any exit code, and continue the pause; a leftover path on exit 4 is recorded, not retried. When the prune's `kept=` names a round (anything but `kept=-`), tell the user in one sentence that a session paused for more than about 4 days (the default; it can be as little as a day) can lose its review scratch to another session's cleanup. If the user asks for detail, give it: the age is the orphan age of the session that sweeps that temp directory (its `--orphan-hours` or `PACT_REVIEW_ORPHAN_HOURS`, 96 h by default, and never under 24 h unless it is 0, which turns the sweep off), the loss is that whole review root, its kept round and everything else in it, and writes only to hard-linked files in it (such as git objects a clone shares with another checkout) do not keep it alive. <!-- planning-artifact-exempt: example session tag, not a commit SHA -->

### 7. Report

```
"Session paused. PR #{N} open at {url}. Resume with `/PACT:peer-review`."
```

If Telegram bridge is active, send a notification:
```
telegram_notify("Session paused. PR #{N} open at {url}.")
```
