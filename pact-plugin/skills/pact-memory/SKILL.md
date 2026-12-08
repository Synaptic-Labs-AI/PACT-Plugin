---
name: pact-memory
description: |
  Persistent memory for PACT agents. Save context, goals, lessons learned,
  decisions, and entities. Semantic search across sessions.
  Use when: saving session context, recalling past decisions, searching lessons.
  Triggers: memory, save memory, search memory, lessons learned, remember, recall
---

<!-- planning-artifact-exempt-file: skill body demonstrates memory-entry shape via fictional examples that intentionally include PR/issue refs and version markers; these are example data, not real planning artifacts -->

# PACT Memory Skill

Persistent memory system for PACT framework agents. Store and retrieve context,
goals, lessons learned, decisions, and entities across sessions with semantic search.

## Overview

The PACT Memory skill provides:
- **Rich Memory Objects**: Store context, goals, tasks, lessons, decisions, and entities
- **Semantic Search**: Find relevant memories using natural language queries
- **Graph-Enhanced Retrieval**: Memories linked to files are boosted when working on related files
- **Session Tracking**: Automatic file tracking and session context
- **Cross-Session Learning**: Memories persist across sessions for cumulative knowledge

## Store access: the two routes

<!-- PACT_STORE_BAR_BEGIN -->
**STORE ACCESS.** A memory operation (save, search, get, list, update or
delete a record) goes through the pact-memory CLI. YOU DO NOT SELECT A
STORE. Do not name a store by `--db-path`, by an environment variable, or by
one more route somebody adds later. Let the CLI resolve it. A store you
select is not the store the memory of the team lives in, so a save there is
lost rather than shared. The one exception is a `project-id rekey` command
the CLI prints for you: if you are told to run it, run it exactly as printed, its
`--db-path` included. STORE INSPECTION is different: a row count, a column
audit, or a schema check on the file. To inspect, do not run a CLI verb, do
not import a module below `skills/pact-memory/scripts/`, and do not open the
store read-write. The one CLI verb outside this rule is `project-id show`:
it creates and changes no store. In ONE command, against ONE resolved path,
check that `memory.db-wal` and `memory.db-shm` are both absent by their full
names, then open with `mode=ro` and `immutable=1`. Without `immutable=1` the
open fails. If a sidecar is present, stop and report. The read does not load
the vector extension, so it cannot answer a question about `vec_memories`.
Stop and report rather than take a barred route.
<!-- PACT_STORE_BAR_END -->

The sections below give the detail behind each sentence above.

MORE ON THE BRIGHT LINE, because an agent will look for an exception. THE RULE
IS A POLICY, AND IT IS NOT A CLAIM ABOUT WHAT THE TOOL DOES. An agent does not
select a store. The CLI can tell you to run `setup --db-path <path>`. That
message is correct for the tool and it does not apply to you. You reach it
only after you pass `--db-path`, which this rule forbids. Do not run it.
Report it and ask the user. The danger is NOT that the flag reaches the live
store. The flag binds the store you name, so the danger is that your save
lands in a store nobody reads. For a memory system, a write that goes nowhere
costs as much as a write that goes incorrectly. The one exception is a
`project-id rekey` command the CLI prints for you: its `--db-path` names the
store the CLI resolved, so if you are told to run it, run it exactly as
printed, its `--db-path` included. Never add `--db-path` to a command yourself.

### To inspect the store

1. Check that `memory.db-wal` and `memory.db-shm` are both absent. Name the
   two files in full. Do not use a glob.
2. If one of the two files is present, stop. Report it. Do not read the store.
3. If neither file is present, open the store read-only:
   `sqlite3.connect("file:<path>?mode=ro&immutable=1", uri=True)`

### What you must not do, and why

- Do not run a pact-memory CLI verb to inspect the store: a read can add
  vector rows, move them to a rekeyed id and remove ones whose memory is
  gone, and the first read of an absent default store creates it. A
  CLI run also reaches the same functions an import reaches, so it defeats
  the next rule. The one exception is `project-id show`: it reports the read
  scope and each populated project id with its memory count, and it creates
  and changes no store. Run it when a project returns no memories.
- Do not import a module below `skills/pact-memory/scripts/`. In that package,
  functions create the live store directory as a side result of a path
  resolution, so an import puts each of them one call away. Do not read an
  absent import as a guarantee, because a subprocess reaches those functions
  with no import at all.
- Do not open the store with a plain `sqlite3.connect`. A read-write open
  creates the two sidecar files. That is a write to the store directory, even
  when no SQL runs.
- Do not copy the store with `cp`. A copy taken while commits sit in an
  uncheckpointed WAL is silently short of data, and it passes
  `PRAGMA integrity_check`. If you must have a copy, use `VACUUM INTO`.

### Why the two flags, and why the check comes first

`mode=ro` alone cannot open this store. sqlite must create `memory.db-shm` to
read a WAL database, and `mode=ro` forbids that creation, so the open fails
with `unable to open database file`. `immutable=1` tells sqlite to skip the
WAL and read the main file directly, so the open succeeds and creates nothing.
`immutable=1` is not extra hardening. It is the only flag that opens the file.

The sidecar check is not a writer detector. It is a state selector. When the
two sidecar files are absent, no WAL data is pending, so the main file is the
whole database. That is the state in which `immutable=1` is correct. If a
sidecar is present, committed data can sit outside the main file, and
`immutable=1` then returns an older image and raises no error. One flag makes
the read possible. The check makes the read correct.

### If the check refuses

A refusal is information. In normal operation the CLI closes its connection
and sqlite removes the two sidecar files on that close, so the check passes. A
sidecar that stays is evidence that a writer did not close cleanly.

If a sidecar is present:

1. Report the sidecar by its full name and its size.
2. Do not read the store with `immutable=1`.
3. Do not delete a sidecar. A sidecar can hold committed data that is not
   in the main file at this time.
4. Ask the user before you go further. A recovery needs a write, and a write
   to this store is the user's decision.

### To save a memory

Run the pact-memory CLI `save` command with no `--db-path`. The CLI resolves
the default store. The section "Store access: the two routes" above gives the
cause, and that cause covers a write.

Do not run `python3 setup_memory.py init`. That script runs as a script, it
writes, and it accepts no `--db-path`, so the write reaches the live store and
you cannot steer it away. The pytest refusal in the CLI is keyed on
`PYTEST_CURRENT_TEST`, so it does not cover a run outside pytest.

Do not import a module below `skills/pact-memory/scripts/` to write. Most of
the modules in that package carry writing SQL.

## Quick Start

All commands use the CLI entry point via `${CLAUDE_SKILL_DIR}`:

```bash
# Save a memory
python3 "${CLAUDE_SKILL_DIR}/scripts/cli.py" save '{
  "context": "Implementing user authentication",
  "goal": "Add JWT refresh token support",
  "lessons_learned": [
    "Redis INCR is atomic - perfect for rate limiting",
    "Always validate refresh token rotation"
  ],
  "decisions": [
    {
      "decision": "Use Redis for token blacklist",
      "rationale": "Fast TTL support, distributed access"
    }
  ],
  "reasoning_chains": [
    "Redis chosen because TTL support → needed for token expiry → simpler than DB cleanup"
  ],
  "entities": [
    {"name": "AuthService", "type": "component"},
    {"name": "TokenManager", "type": "class"}
  ]
}'
# See the Memory Structure table below for every field a save payload accepts
# (including agreements_reached and disagreements_resolved). Fields marked
# "never" in that table are read-only and are rejected if you send them.

# Search memories
python3 "${CLAUDE_SKILL_DIR}/scripts/cli.py" search "rate limiting tokens" --limit 30

# Search with graph-enhanced boosting for current file
python3 "${CLAUDE_SKILL_DIR}/scripts/cli.py" search "auth tokens" --current-file src/auth/refresh.ts

# List recent memories
python3 "${CLAUDE_SKILL_DIR}/scripts/cli.py" list --limit 10

# Get a specific memory by full ID or unique prefix (>= 7 chars, case-insensitive)
python3 "${CLAUDE_SKILL_DIR}/scripts/cli.py" get <memory_id_or_prefix>

# Update an existing memory by full ID or unique prefix (scalar fields replace;
# list fields merge additively). Ambiguous prefix is refused.
python3 "${CLAUDE_SKILL_DIR}/scripts/cli.py" update <memory_id_or_prefix> '{"goal": "Updated goal"}'

# Delete a memory by full ID or unique prefix. Ambiguous prefix is refused.
python3 "${CLAUDE_SKILL_DIR}/scripts/cli.py" delete <memory_id_or_prefix>

# Check system status
python3 "${CLAUDE_SKILL_DIR}/scripts/cli.py" status

# Initialize/verify the memory system
python3 "${CLAUDE_SKILL_DIR}/scripts/cli.py" setup
```

All commands output JSON to stdout: `{"ok": true, "result": ...}`.
Errors output JSON to stderr: `{"ok": false, "error": "...", "message": "..."}`.

For large JSON payloads (to avoid shell escaping issues), use `--stdin`:
```bash
echo '{"context": "...", "goal": "..."}' | python3 "${CLAUDE_SKILL_DIR}/scripts/cli.py" save --stdin
```

A bare `-` in place of the JSON argument is a stdin sentinel (Unix convention):
`save -` and `update <id|prefix> -` read the payload from stdin, exactly like
`--stdin`. Empty or whitespace-only input, on stdin or as the argument, exits 2
with a `MISSING_INPUT` error.

## Memory Structure

A memory record has more fields than a `save`/`update` payload accepts. The
**On save** column is the one that governs what you may put in the JSON you
pass to the CLI — a payload key outside that set is REJECTED with exit 2 and
the memory is NOT written.

| Field | Type | On save | Description |
|-------|------|---------|-------------|
| `context` | string | you supply | Current working context description |
| `goal` | string | you supply | What you're trying to achieve |
| `active_tasks` | list | you supply | Tasks with status and priority |
| `lessons_learned` | list | you supply | What worked or didn't work |
| `decisions` | list | you supply | Decisions with rationale and alternatives |
| `entities` | list | you supply | Referenced components, services, modules |
| `reasoning_chains` | list | you supply | How key decisions connect — "X because Y, which required Z" |
| `agreements_reached` | list | you supply | What was verified via teachback or agreement check |
| `disagreements_resolved` | list | you supply | Where agents disagreed and how it was settled |
| `project_id` | string | optional | Accepted in the payload, with leading and trailing spaces stripped; a `github.com` id is folded as a pin is (see Choosing a Project Identity) and refused when it is not owner/repo; auto-detected from the environment when you omit it |
| `session_id` | string | optional | Accepted in the payload; auto-detected from the environment when you omit it |
| `files` | list | **never** | Read-only. Returned by `get`/`search`/`list`; REJECTED as a payload key — see below |

### `files` is read-only — do not put it in a save payload

`files` is part of a memory RECORD, not of a save PAYLOAD. It is stored in a
separate link table and re-attached when a memory is read back, so you will
see it in `get` / `search` / `list` output. Passing it to `save` or `update`
fails with exit 2 and writes nothing.

The CLI has no way to set it: there is no `--files` flag, and the automatic
session-file linking runs off in-process state that a fresh CLI invocation
never has. **For a CLI-created memory, `files` is always empty.** Only a
long-lived in-process caller of the Python API can populate it, via the
separate `files=` parameter of `MemoryAPI.save()` — never a payload key.

To record which files a memory concerns, name them in an entity's `notes`
field instead.

### `save` refuses when no project identity resolves

If no project identity can be resolved, `save` refuses with
`ProjectIdentityUnresolvedError`, a `ProjectScopeDisagreementError`
subclass. The CLI surfaces it as exit 1 with `PROJECT_IDENTITY_UNRESOLVED`
on stderr, and nothing is written. Every other command refused because no
identity resolves (such as `get`, `update` or `delete` given an id prefix)
reports the same `PROJECT_IDENTITY_UNRESOLVED`, exit 1. Only an actual
disagreement between `CLAUDE_PROJECT_DIR` and the session record uses
`SCOPE_DISAGREEMENT`, also exit 1.

To proceed, supply `project_id` explicitly in the payload. A supplied
`project_id` or `session_id`, on `save` or `update`, must be a non-empty
string without C0, DEL, or C1 control characters (`U+0000-U+001F`,
`U+007F-U+009F`) or surrogate code points (`U+D800-U+DFFF`); invalid
values exit 2 and write nothing. Other Unicode, including ordinary
spaces, Cf formatting characters, bidi overrides, zero-width characters
and noncharacters, is accepted by design; the residual is display
spoofing only.

A session whose detected project id is a repository identity, or whose
identity declined at a live repository (not a declared directory that is
gone), never writes into a folder-name bucket: `save` and `update` refuse a payload `project_id` that is
not a canonical `host/owner/repo` id, and `update` refuses a `session_id`
change on a row stored under a folder-name bucket. Both fail with
`LEGACY_BUCKET_WRITE_REFUSED`, exit 1 and write nothing. `get` by its full id, and an
`update` that changes neither `project_id` nor `session_id`, still work on a row in a bucket the
read scope does not cover. To move rows, preview the move with `project-id rekey --from=FOLDER_NAME --to=host/owner/repo`,
with the folder-name bucket and the canonical id filled in, and add `--apply`, with the user's approval, to perform it; to write a
folder-name bucket, save from a folder whose project id is that name
(`project-id show` reports it).

A session whose project id is a folder name (`project-id show` reports its
`source`; for a remote-helper, unusable or loopback origin, `identity_detail`
names the remedy) reads and saves its
same-name bucket, shared with every folder of the same name and every
`--separate-git-dir` repository whose git dir has that name. To give such a
project its own id, add an `origin` remote, or ask the user to write a
canonical id to `<git-common-dir>/pact-project-id`.

A repository with no `origin` whose own `.git/config` holds an `[include]` or
`[includeIf]` section declines with `origin_unrepresentable` and takes no
folder-name id: `save` is refused (`PROJECT_IDENTITY_UNRESOLVED`) and reads
return empty results. To proceed, add an `origin` remote, or ask the user to
write a canonical id to the file `decline_reason.override_path` names.

A `--separate-git-dir` repository without a portable origin has one
folder-name id, its git dir's name without a trailing `.git`, from its main
checkout and every linked worktree. A folder-name id that differs from the
checkout's old folder name (such a repository's) is disclosed in `legacy_scope` like a
canonical id. Move its rows with
`project-id rekey --from=<old> --to=<this folder-name id>` and `--apply`, with
the user's approval; that explicit `--to` is the one non-canonical target a
rekey accepts.

A bare repository without a portable origin has one folder-name id, from the
bare directory and from every worktree: the bare directory's name without one
trailing `.git` (`a` for `repos/a.git`), or, when that leaves nothing, a name
that starts with a dot (`proj/.bare`) or a name that holds a control
character or a byte that is not valid UTF-8, the name of the folder holding
the bare directory (`proj`). A bare directory named `bare.git` gives the id
`bare`, shared with every repository laid out that way: when `project-id show`
reports such an id, ask the user to write a canonical id to
`<git-common-dir>/pact-project-id`.

A `project_id` or `session_id` DETECTED from the environment or the session
context is held to the same rule, and the outcome depends on the operation. A
write that would bind the value is refused at that point, and the message
names its detection source. A read treats an unusable detected `project_id`
as an unresolvable identity: `search`, `search_by_file`, `list` and `sync`
return empty results, `status` returns zeroed counts, and a prefix is refused
exactly as when no identity resolves. A full 32-character ID still resolves.
Supply a usable value in the payload when the detected one is at fault.

When no project identity resolves, `list`, `search`, and `search_by_file`
return empty results, and `status` reports zero project-scoped counts. These
results do not prove that the store has no memories; resolve the project
identity before interpreting them. `list`, `search` and `sync` then carry
`identity_declined` on stdout beside `result`:
`{decline_reason, folder_bucket, memory_count}`. `folder_bucket` is this
checkout's folder-name bucket, which no read sees, and `memory_count` is the
number of memories in it. `folder_bucket` is `null` and `memory_count` is 0
when that bucket holds no memories or when `decline_reason.override_path` is
`null`. `decline_reason` is `null` when no cause was recorded.

For prefixes, the scope also decides discovery: a prefix resolves within the caller's project, so a prefix matching only another project's row is not found, and an `AMBIGUOUS_PREFIX` match list contains no other project's rows or context snippets. A full 32-character ID remains project-blind: `get`, `update` and `delete` accept a full ID stored under any project, which is the by-id capability, not a scoped read.

When the project identity cannot be resolved, a full 32-character ID still resolves, but a prefix is refused with `ProjectIdentityUnresolvedError` (CLI exit 1, `PROJECT_IDENTITY_UNRESOLVED`) instead of listing matches from every project.

Addressing mode, not the verb name, decides scope: `list`, `search` and `search_by_file` select from this project's rows, while `get`, `update` and `delete` act on the row a full ID names, whatever project holds it.

### Task Format
```python
{"task": "Implement token refresh", "status": "in_progress", "priority": "high"}
```

### Decision Format
```python
{
    "decision": "Use Redis for caching",
    "rationale": "Fast, supports TTL natively",
    "alternatives": ["Memcached", "In-memory LRU"]
}
```

### Entity Format
```python
{"name": "AuthService", "type": "component", "notes": "Handles all auth flows"}
```

## CLI Reference

### Commands

| Command | Description | Output |
|---------|-------------|--------|
| `save <json>` | Save a memory object; `--no-sync` leaves CLAUDE.md's Working Memory untouched | `{"memory_id": "<hex>", "sync_status": "..."}` |
| `save --stdin` | Save from piped JSON | `{"memory_id": "<hex>", "sync_status": "..."}` |
| `save -` | Save from piped JSON (`-` = stdin sentinel) | `{"memory_id": "<hex>", "sync_status": "..."}` |
| `search <query>` | Semantic search | `[{"id": "...", "context": "...", ...}, ...]` |
| `search <query> --limit N` | Search with limit | `[...]` (default: 20) |
| `search <query> --current-file <path>` | Search with graph boosting | `[...]` (boosts file-related memories) |
| `list` | List recent memories | `[{"id": "...", "context": "...", ...}, ...]` |
| `list --limit N` | List with limit | `[...]` (default: 20) |
| `get <id\|prefix>` | Get memory by full ID or unique prefix (>= 7 chars, case-insensitive). Ambiguous prefix returns `AMBIGUOUS_PREFIX` with `matches: [...]`, `matches_capped`, `total_matches`; too-short returns `PREFIX_TOO_SHORT` | `{"id": "...", "context": "...", ...}` |
| `update <id\|prefix> <json>` | Update memory fields (list fields merge additively). Same prefix-resolution rules as `get`; ambiguous prefix is refused | `{"memory_id": "<hex>"}` |
| `update <id\|prefix> --stdin` | Update from piped JSON | `{"memory_id": "<hex>"}` |
| `update <id\|prefix> -` | Update from piped JSON (`-` = stdin sentinel) | `{"memory_id": "<hex>"}` |
| `update <id\|prefix> <json> --replace` | Replace list fields wholesale instead of merging | `{"memory_id": "<hex>"}` |
| `delete <id\|prefix>` | Delete a memory. Same prefix-resolution rules as `get`; ambiguous prefix is refused | `{"deleted": true, "memory_id": "<hex>"}` |
| `sync` | Rebuild CLAUDE.md's Working Memory from this project's newest 3 memories (replaces the section; `--claude-md-root` bounds the write). `read_scope` lists every project id the records were read under, and is `[]` when no identity resolves | `{"sync_status": "wrote", "projected": 3, "memory_ids": [...], "project_id": "...", "read_scope": [...]}` |
| `status` | System status. `project_candidates` lists every populated project id in the store with its memory count, as `candidates` does for `project-id show` | `{"memory_count": N, "db_path": "...", ...}` |
| `setup` | Initialize system | `{"status": "ready", "message": "..."}` |
| `project-file` | Print this session's project memory file path, or `unavailable: <reason>` | one line on stdout |
| `project-id show` | Report this session's project id, its read scope and every populated bucket in `candidates`; run it before concluding that a project has no memories. Creates no store. Its fields, then the decline remedies, follow the table | `{"project_id": "...", "source": "origin remote", "read_scope": [...], "decline_reason": null, "identity_detail": null, "legacy_scope": {...}, "sessions_recorded_here": [...], "candidates": [{"id": "...", "memory_count": N, "relation": "legacy_candidate", "rekey": "..."}]}` |
| `project-id rekey --from=<id> [--to=<canonical>] [--dry-run] [--apply] [--into-another-repository] [--from-another-repository] [--only-placed-here]`, or `project-id rekey --candidates` alone | Move an ENTIRE bucket (memories, file rows, graph links and vector partitions) in one transaction. A dry run is the default; `--apply` performs the move. Its rules follow the table | `{"from": "...", "to": "...", "dry_run": true, "memories": N, "vectors_moved": N, "from_bucket_empty": false, "target_defaulted": true, "legacy_verdict": "verified", ...}` |

`project-id show` fields:

- Each candidate row is `{id, memory_count, relation, rekey}`, `relation` one of `current`, `legacy_candidate`, `case_variant`, `earlier_id` or `other`; `rekey` is `null` on a row no move is safe for.
- `id_shape` says what kind of id `project_id` is: `canonical` (a `host/owner/repo` id), `basename` (a folder-name id), or `null` when no id resolved. `status` and the `project_scope` of a `save` report it too, where it is `caller` when the payload supplied the `project_id`.
- `source` says how the id was decided: `origin remote` (this repository's origin), `override file` (the pin at `<git-common-dir>/pact-project-id`), `git root` (the repository's folder name, with no portable origin), `remote helper` (the folder-name id of a remote-helper or ftp origin), `unusable origin` (the folder-name id of an origin git cannot use), `loopback origin` (the folder-name id of an origin whose host is this machine), `CLAUDE_PROJECT_DIR`, `session record` or `worktree identity record` (the declared or recorded project directory), `cwd` (the current folder, when no repository or declaration decided it), `user setting` (the user-scope `project_id` setting), or `unresolved` (no id).
- `repo_root` is the identity root; `process_repo_root` is the root of the process's repository, the main checkout from a linked worktree.
- `sessions_recorded_here` lists the sessions recorded at this checkout that wrote the `legacy_scope` candidate when it is `included_unverified` (the rows `sync` projects from it), and is `[]` otherwise.
- `identity_detail` names the remedy when `source` is `remote helper` (a folder-name id from a remote-helper or ftp origin), `unusable origin` (a folder-name id from an origin git cannot use) or `loopback origin` (a folder-name id from an origin whose host is this machine), or when `source` is `origin remote` and the origin is an ssh or scp url whose host looks like an ssh host alias (no dot, or a name in which `github.com` is followed by a character other than a dot, such as `github.com-work`) or a url (`ssh://`, `https://`, `http://` or `git://`) whose id keeps a port that is not its scheme's default; else `null`.
- `decline_reason` is `{source, reason, override_path}` whenever resolution declined for a named cause, and `null` otherwise: `reason` is one of `origin_unreadable`, `origin_unrepresentable`, `gitfile_redirect`, `broken_git_marker`, `no_working_tree`, `submodule_checkout` or `declaration_unresolved`, and `override_path` is the `<git-common-dir>/pact-project-id` file that remedies it, or `null` in two cases. First, when no override file can remedy the decline: that is the case for `gitfile_redirect`, `no_working_tree`, `broken_git_marker` and `declaration_unresolved`. Second, for any other cause when the checkout's `.git` points at a git directory outside it that is neither a linked worktree's nor a submodule's admin directory.

`project-id rekey` rules:

- An omitted `--to` is accepted only when `--from` is this checkout's own legacy candidate and the bucket is verified (a file row places it here); any other bucket needs an explicit `--to`, or the move is refused with `REKEY_REFUSED`. A verified bucket under the cut-ledger gate (below) is refused an omitted `--to` too, unless `--from-another-repository` is passed.
- A move into this checkout's own id from a bucket excluded here, from a canonical id that is neither this checkout's nor an earlier id of it, or from an earlier id or case variant whose `rekey` is `null`, is refused with `REKEY_REFUSED`, the dry run included, unless `--from-another-repository` is passed. So is a move from a folder-name bucket `project-id show` lists as `other` with no move, such as a renamed folder's old bucket. Other moves the CLI cannot place in this repository are refused the same way, with the cause and the remedy in the message.
- `--only-placed-here`, with `--to` naming this checkout's own id, moves only the memories of `--from` placed in this checkout: every file row in it, or written by a session recorded here with no file row elsewhere; the others stay. `project-id show` and the shared-bucket warning print this command when it would move a memory.
- `vectors_pending` counts the moved memories whose search vector stayed under the old id. When `vectors_unread` is true the vector table could not be opened and the count is an upper bound: some of those memories may never have had a vector. The CLI prints a warning, also in the result's `warnings` list, when the count is above 0. The result has no `warnings` key when there is no warning. When the rekey says that memories in `--from` came from no recorded session, or came from sessions found in no session record while a prune ledger is cut, that sentence is in `warnings` too; review those memories with the user. Semantic search does not find those memories until the next memory command that can open the vector table, which moves the stored vectors. Do not run the rekey again for it.
- `--candidates` lists the buckets as `show` does and takes no other option.
- Exit codes: 0 clean plan or applied move, 1 refused (`REKEY_REFUSED`; `PROJECT_IDENTITY_UNRESOLVED` when no canonical identity resolves; `DB_PATH_NOT_FOUND` when `--db-path` names a store that is not present, and nothing is created), 2 bad input (`INVALID_INPUT`, such as a `--to` that is not a canonical id), 3 operational failure (nothing moved). An `--apply` whose canonical `--to` is not this checkout's own id is refused (`REKEY_REFUSED`, exit 1); a dry run still plans it.

Decline remedies. For `gitfile_redirect`, the CLI prints: "Check that git can answer for this checkout (`git rev-parse --git-dir`, `git worktree list`), or run from the repository the `.git` points at. A `git init --separate-git-dir` layout of your own is a user decision: see the pact-memory skill." For such a layout: it is recovered by a pin at `<dir>/.git/pact-project-id`, in the git directory its `.git` file names, but only the user writes it, after confirming that directory is theirs. An agent never writes this pin and asks the user instead: a forged `.git` file naming another repository's git directory has the same shape, and the pin would re-pin that repository. When `override_path` is null because the checkout's `.git` points at an outside git directory, a pin in that git directory may remedy the decline; only the user writes it, as above. When the remedy names `git worktree repair`, the user runs it, not an agent. When a remedy names `safe.directory`, the user runs it, not an agent. When a remedy names `core.worktree`, the user changes the setting, not an agent.

WHEN A PROJECT RETURNS NO MEMORIES, run `project-id show` before concluding
anything. The rows it offers a command for carry a literal, runnable rekey
command that names its target, interpreter-prefixed
(`python3 <skill>/scripts/cli.py project-id rekey --from=<id> --to=<canonical>`),
with `--db-path=<store>` when the store is not the default one. Each part of
it is shell-quoted only where it needs quoting. Run the
command exactly as printed. Run that command with
`--apply` ONLY with the user's explicit approval, and NEVER for an excluded
bucket or for another repository's canonical id. Before asking to move an `unproven` bucket, tell the user that a different checkout with the same folder name may have written its memories from no recorded session, and that such a checkout gets no notice of the move (the warning shows only in this checkout): its next read finds its folder-name bucket empty and says nothing. The CLI refuses an `--apply`
into another repository's id unless `--into-another-repository` is passed,
which an agent passes only with the user's explicit approval. It refuses a move into this checkout's own id from an excluded bucket, another repository's canonical id, or an earlier id whose `rekey` is `null` unless `--from-another-repository` is passed, which an agent passes only with the user's explicit approval that the rows belong to this repository. Session records sit in `pact-sessions` under the Claude config folder (`CLAUDE_CONFIG_DIR`, or `~/.claude` when it is unset). Once a `pruned-sessions.jsonl.cut` marker sits beside any prune ledger there, any prune ledger there is longer than the part that is read, or that folder cannot be listed, a memory from a session found in no session record counts like one with no recorded session when its bucket's read is decided: a bucket held out only because that session was recorded at another folder is read once the session is found in no session record. A bucket holding such memories gets no defaulted and no whole-bucket move. Before asking to move such a bucket, tell the user its rows may have been written at another folder. This gate covers every project whose sessions are recorded under that config folder, not only the one whose ledger was cut. A marker keeps it set for good; the other two triggers set it only while they hold. Move it only with `--from-another-repository`, on that approval, or move only the rows placed here with `--only-placed-here`. An `update` whose payload `project_id` names another repository's canonical id does move that one row there; only a whole-bucket rekey needs `--into-another-repository`. An `update` that changes `project_id` on a row of a bucket this checkout's reads hide is refused (`LEGACY_BUCKET_WRITE_REFUSED`). The refusal prints a `project-id rekey` dry run only when the update's target is this checkout's own id, and then only the move `project-id show` offers for that bucket; for any other target it prints none, because a rekey moves the whole bucket. The dry run, the default, does not write the store. When the dry run cannot write its temporary copy of the store (no usable temporary folder, or a full one), it fails as `REKEY_FAILED` (exit 3) naming the folder; set `TMPDIR` to a writable folder with room for a copy of the store and run it again. An empty result
never means that records outside this session's read scope do not exist. A full id still
resolves by id, so `get <id>` is a way to check one record when you know it.

Rows read from an `included_unverified` bucket can belong to another checkout
that shares the folder name: review them before treating them as this
repository's.

`legacy_scope` reports this checkout's old folder-name bucket. It is `null` when no identity resolves, when the store does not
exist yet, when the id is supplied, or when this checkout has no old folder
name that differs from its id. Otherwise it is an object, and its `candidate`
is `null` when no bucket in the store matches that old folder name, when the
store could not be checked (`degraded`), or when the candidate is withheld
(`suppressed`, for a submodule checkout). When `candidate` is
set, exactly one of `included`, `excluded` and `unproven` is true:

- `included`: the whole bucket is read. `verified` means a file row places
  it in this repository and nothing places it elsewhere; `included_unverified`
  means no file row places it but a session recorded at the root of this
  repository or of one of its linked worktrees wrote into it
  (`session_evidence` is `true`). A bucket holding memories no recorded
  session wrote (`sessions.unattributed`) is read with a warning
  (`included_unverified`) or an informational line (`verified`), once per
  process. Memories from sessions found in no session record while the
  cut-ledger gate holds count in `sessions.past_ledger_tail`; such a bucket is
  read with a warning and offered no whole-bucket move. `list`, `search` and `sync` put the `legacy_scope` record of an
  `included_unverified` bucket on stdout, beside `result`; a `verified`
  bucket adds no key.
- `excluded`: evidence places it elsewhere and nothing places it here. It is
  not read and no rekey command is printed anywhere.
- `unproven`: it is not read, and it is named once per process with the
  cause and its `rekey`: the whole-bucket command, or, when its rows include
  another checkout's or the cut-ledger gate holds for it, the
  `--only-placed-here` command, or `null` when that would move nothing. That line goes to stderr; `list`, `search` and `sync` also put
  the bucket's `legacy_scope` record on stdout, beside `result`, whenever a
  bucket is left out, and an `earlier_ids` list (`id`, `rekey`) for a bucket
  of this repository under an earlier canonical id. An `update` that changes `project_id` prints none of these lines. A `save` prints none of these lines; its envelope carries the record in `project_scope.legacy_scope`. Its rows move only with that command and `--apply`,
  which needs the user's explicit approval.

### Choosing a Project Identity

- Another clone of this repository whose `origin` is spelled differently
  (ssh against https, with or without `.git`) counts as a different checkout
  when an old folder-name bucket is judged. The remedy is the same pin,
  `.git/pact-project-id` naming this repository's id, in that clone, written
  by the user as below.
- `<git-common-dir>/pact-project-id` is a REPOSITORY-scoped pin, shared by
  every checkout of the repository. Only the user writes it: an agent that
  meets a remedy naming this file asks the user for the id instead of writing
  it. Its first non-blank, non-`#` line is the id, and only a canonical
  `host/owner/repo` id is accepted: a folder-name value is reported as
  `override_ignored` with reason `not_canonical`, and resolution continues
  without it. Write the pin as the id `project-id show` reports for the
  remote (`github.com/owner/repo`, with no `.git`). A `github.com` pin, payload id or remote is folded alike (default ports dropped, `www.github.com` and `ssh.github.com` with no port named `github.com`, owner and repository lower-cased, one trailing `.git` dropped). On any other host a pin is kept as written: a trailing `.git` or a numeric host spelling stays part of the id, so it differs from the id the remote gives. A remote on an endpoint GitHub does not serve (`https://ssh.github.com/...`, `ssh://git@github.com:443/...`, `git://github.com/...`) declines instead.
  These spellings of one repository get different ids, and a pin naming one
  id joins them: an ssh host alias, a git `insteadOf` alias, a url with a
  port that is not its scheme's default, and a plain ssh path written with and
  without `~`. On a host other than `github.com`, a path whose letter case
  differs is another such spelling. On a plain ssh server (not a forge), `alice@box:proj`,
  `bob@box:proj` and `box:/proj` all give `box/proj` though they can be
  three repositories; a pin gives each its own id.
  It must be a regular file: a FIFO or a symlink in that position is refused, and an
  unusable file is reported as `override_ignored` and resolution continues
  without it. The file is never read, so nothing is reported, when git gives no
  working tree for the repository, when the checkout's `.git` names a linked
  worktree's admin directory that does not link back to it, when the checkout
  the session is in is the user's home directory (a linked worktree
  included), when the repository's `core.worktree` names a folder other than
  the one holding its `.git`, or when no git directory is found (a broken `.git` marker or a
  declaration that cannot be resolved).
- `config.json` → `"project_id"` in the user memory directory, the directory
  that holds the default `memory.db` named under Storage, is a USER-scoped
  setting, read there whatever store a command names. It answers ONLY when no
  declaration was present and no repository was found, so a repository pin
  outranks it. Only the user sets it: an agent asks the user instead of
  writing it.

Two spellings of one repository can resolve to two ids, as can an origin
that was renamed or transferred; the bucket under the earlier id is not read.
`project-id show` lists such a bucket as `earlier_id`, with a rekey command
into this checkout's id, when it can place the bucket here; any other is an
`other` row with no command. When one repository shows under two ids,
suggest the pin to the user, which joins them for later reads, and move the
rows already under the earlier id with the row's printed rekey command, run
with `--apply` only with the user's explicit approval. An `other` row, an
`earlier_id` row with a file row in one of this checkout's submodules, an
`earlier_id` row that only sessions recorded at this checkout place (no file
row here), and an `earlier_id` or `case_variant` row while the cut-ledger gate
above holds for one of its memories have `rekey` `null` and no safe move: do not build a rekey command
for them. Tell the user; such a bucket moves only with
`--from-another-repository`, passed only with the user's explicit approval
that its rows are this repository's.

A pin that gives this checkout an id other than the one its own origin names
leaves the bucket under the origin's id out of the read scope. When a file
row here or a session recorded at this checkout places that bucket, a read
lists it as an `earlier_id` with its rekey command; run that command with
`--apply` only with the user's explicit approval. When one of its memories
came from a session found in no session record while the cut-ledger gate above
is set, its `rekey` is `null`: do not build a rekey command for it, and pass
`--from-another-repository` only on the user's explicit approval that the
rows are this repository's. When nothing places it, a
notice names it with no command and `project-id show` lists it as `other`
with `rekey` `null`; `list`, `search` and `sync` carry it on stdout as
`pin_hidden_origin`: `{id, memory_count}`. Another clone of the same origin
may be using it. Do not
build a rekey command for it; tell the user, and pass
`--from-another-repository` only on the user's explicit approval that the
rows are this repository's.

A populated bucket whose id differs from this checkout's only by letter case
is not read. A read names it once on stderr, and `list`, `search` and `sync`
carry it on stdout as `case_variant_ids`: a list of `{id, memory_count}`,
absent when there is none. No rekey command is offered for it; do not build
one. Tell the user: when the two ids are one repository, the user pins every
checkout to one id, or approves a move with `--from-another-repository`.

A user-scope `project_id` setting that is a folder name other than this
folder's own name gives the folder that id, and the folder's own folder-name
bucket is not read. When that bucket holds memories, a read names it once on
stderr, and `list`, `search` and `sync` carry it on stdout as
`setting_hidden_folder`: `{id, memory_count}`. No rekey command is offered
for it; do not build one. Tell the user.

On `update`, an omitted `project_id` leaves the row's project unchanged and an explicit `null` is refused; on `save`, `null` or omission auto-detects. A valid non-empty `project_id` re-keys the row: the memory's file links are re-pointed to a `(path, new project)` file row created on demand, and its vector is re-stored under the new project. A file link whose recorded path cannot be re-tracked stays on the old project, is counted in the `update` envelope's `last_cascade_skipped`, and does not stop the rest of the re-key. The old file row, its `file_relations` included, stays with the old project and still counts in its file total. A `session_id` value changes the row's session only, moving no links or vectors. Supplied identifiers on either verb must satisfy the rule stated under `save` in Memory Structure.

### A Short Search Is Not an Empty Project

`search` returns **at most** `--limit`, not exactly it, and can return fewer,
including none, while matching memories exist. A short or empty search is
**not evidence** that this project has no memories. Check the
read scope and any excluded bucket with the `project-id show` verb, then retry
with a narrower query.

### Exit Codes

| Code | Meaning |
|------|---------|
| 0 | Success |
| 1 | User error or refusal (not found, a too-short or ambiguous prefix, no project identity resolved, a `--db-path` store that is not present; `LEGACY_BUCKET_WRITE_REFUSED`, a repository-identity session's `save` or `update` into a folder-name bucket) |
| 2 | Bad input: a usage error (bad args, or no command); a `save` or `update` with no payload (`MISSING_INPUT`), with text that is not JSON (`INVALID_JSON`) or with a payload that is not a JSON object (`INVALID_INPUT`); a validation error (unknown field name, unknown sub-object key; unusable supplied `project_id` or `session_id` on `save` or `update`), whose envelope includes an `allowed_fields` list; or a missing or invalid `project-id` option |
| 3 | Operational fault on any verb: the store cannot be opened, read or written (the message names the store's remedy when it has one), `setup` failed, a `save` whose read-back found no row, or an unexpected internal error. `project-file`: this session's project memory file is unavailable; the printed line names why. `project-id rekey`: an operational failure; nothing was moved |

### Update Semantics

`update` uses **additive merge with content-hash dedup** for list-valued fields
(`lessons_learned`, `reasoning_chains`, `agreements_reached`, `disagreements_resolved`,
`active_tasks`, `decisions`, `entities`). Scalar fields (`context`, `goal`, etc.) still
replace on update.

- Passing `{"lessons_learned": ["new lesson"]}` **appends** to the existing list;
  duplicate items (by content hash) are silently deduplicated, so repeated saves are
  idempotent.
- Pass `--replace` when you intentionally want to remove items from a list by
  overwriting it wholesale.
- Unknown top-level fields (e.g. `{"foo": 1}`) raise `ValueError` with exit code 2
  instead of silently disappearing. Likewise, unknown sub-object keys (e.g.
  `{"entities": [{"description": "…"}]}` — the field is `notes`, not `description`)
  raise `ValueError`.

This prevents partial-list updates from silently clobbering the entire column.

### Examples

```bash
# Save a memory
python3 "${CLAUDE_SKILL_DIR}/scripts/cli.py" save '{"context": "Bug fix", "lessons_learned": ["Check null values first"]}'

# Search memories
python3 "${CLAUDE_SKILL_DIR}/scripts/cli.py" search "authentication"

# Search with file context for graph-enhanced results
python3 "${CLAUDE_SKILL_DIR}/scripts/cli.py" search "auth patterns" --current-file src/auth/service.py

# List recent memories
python3 "${CLAUDE_SKILL_DIR}/scripts/cli.py" list --limit 5

# Update an existing memory — additive list merge (default)
# This APPENDS "New lesson" to the existing lessons_learned list; any
# existing lessons are preserved. Scalar fields like "goal" still replace.
python3 "${CLAUDE_SKILL_DIR}/scripts/cli.py" update abc123 \
  '{"goal": "Updated goal", "lessons_learned": ["New lesson"]}'

# Update with wholesale list replacement (--replace)
# Use this ONLY when you intentionally want to remove items from a list.
# After this call, lessons_learned contains exactly ["Only lesson that matters"]
# and nothing else.
python3 "${CLAUDE_SKILL_DIR}/scripts/cli.py" update abc123 \
  '{"lessons_learned": ["Only lesson that matters"]}' --replace

# Delete a memory
python3 "${CLAUDE_SKILL_DIR}/scripts/cli.py" delete abc123
```

## Search Capabilities

### Semantic Search
Uses embeddings to find semantically similar memories. Requires both:
- `pysqlite3` — enables SQLite extension loading, which `sqlite-vec` needs
- `model2vec` — the embedding backend (model `minishlab/potion-base-8M`, 256 dimensions)

`model2vec` is the only embedding backend the code implements.

### Graph-Enhanced Search
When searching while working on a file, memories linked to:
- The current file
- Files imported by/importing the current file
- Files modified in the same session

...are boosted in ranking.

### Keyword Fallback
If embeddings are unavailable, falls back to substring matching across
context, goal, lessons_learned, and decisions fields.

## Setup

### Dependencies

These are the three packages the memory system installs and imports:

```bash
# Enables SQLite extension loading — required before sqlite-vec can load
pip install pysqlite3

# Vector storage and similarity search
pip install sqlite-vec

# Embedding backend for semantic search
pip install model2vec
```

Install `pysqlite3`, not `pysqlite3-binary`. The two are different
distributions and only `pysqlite3` publishes artifacts for macOS on arm64.

`setup` installs all three automatically. Run it rather than installing by
hand:

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/cli.py" setup
```

If any of the three is missing, semantic search is unavailable and search
falls back to keyword mode. `status` reports which mode is active.

### Initialize and Check Status

```bash
# Initialize the memory system (creates directories, database schema)
python3 "${CLAUDE_SKILL_DIR}/scripts/cli.py" setup

# Check system status (memory count, capabilities, db path)
python3 "${CLAUDE_SKILL_DIR}/scripts/cli.py" status
```

## Storage

Memories are stored in `~/.claude/pact-memory/memory.db` (matches a default-root pin in code — do not migrate) using SQLite with:
- WAL mode for crash safety
- Vector extensions for semantic search
- Graph tables for file relationships

A read verb never initializes an existing store. In a derived location the first memory operation creates the store directory and schema; a `--db-path` you supply must already exist.

## Command Line Usage

When invoked via `/pact-memory <command> "<args>"`:

### Save Command
```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/cli.py" save '<json>'
```

**IMPORTANT**: The argument is just a hint. You MUST construct a comprehensive memory object with ALL relevant fields. Never just save the raw string. Think of each memory as a detailed journal entry that your future self (or another agent) needs to fully understand what happened, why it mattered, and what was learned.

**Required fields for every save:**

| Field | Minimum Length | What to Include |
|-------|----------------|-----------------|
| `context` | 3-5 sentences (paragraph) | Full background: what you were working on, why, what led to this point, relevant history, the state of things when this memory was created |
| `goal` | 1-2 sentences | The specific objective, including success criteria if applicable |
| `lessons_learned` | 3-5 items | Specific, actionable insights with enough detail to be useful months later. Each lesson should explain the "why" not just the "what" |

**Recommended fields:**
- `decisions`: Key decisions made with full rationale, alternatives considered, and why they were rejected
- `entities`: Components, files, services, APIs involved (enables graph-based retrieval)

**Writing comprehensive context:**

BAD (too sparse):
> "Debugging auth bug"

STILL BAD (single sentence):
> "Debugging authentication failure in the login flow where users were getting 401 errors."

GOOD (comprehensive):
> "Working on the fix/auth-refresh branch to resolve issue #234 where users reported intermittent 401 errors after being logged in for extended periods. The bug was reported by 3 enterprise customers last week and is blocking the v2.1 release. Initial investigation pointed to the token refresh mechanism, specifically a race condition between concurrent API requests. The authentication system uses JWT tokens with 15-minute expiry and a refresh token rotation pattern. This session focused on reproducing the bug locally by simulating high-latency conditions."

**Example transformation:**
```
# Agent is asked to save "figured out the auth bug"

# Construct the full memory object and save:
{
    "context": "Working on the fix/auth-refresh branch to resolve issue #234 where users reported intermittent 401 errors after being logged in for extended periods. The bug was reported by 3 enterprise customers last week and is blocking the v2.1 release. Initial investigation pointed to the token refresh mechanism, specifically a race condition between concurrent API requests. The authentication system uses JWT tokens with 15-minute expiry and a refresh token rotation pattern. This session focused on reproducing the bug locally by simulating high-latency conditions and tracing through the token refresh flow.",
    "goal": "Identify and fix the root cause of intermittent authentication failures that occur after extended user sessions, ensuring the fix doesn't introduce performance regressions.",
    "lessons_learned": [
        "The token refresh mechanism had a race condition: when multiple API requests detected an expired token simultaneously, each would trigger its own refresh, causing token rotation conflicts where subsequent requests used invalidated tokens",
        "Adding a mutex/lock around the token refresh operation prevents concurrent refresh attempts - the first request refreshes while others wait and then use the new token",
        "The bug only manifests under high latency conditions (>500ms API response time) because faster responses complete before the token expiry window, making it hard to reproduce in development",
        "Our existing retry logic actually made the problem worse by immediately retrying with the same stale token instead of waiting for the refresh to complete",
        "Integration tests should include latency simulation to catch timing-dependent bugs like this"
    ],
    "decisions": [
        {
            "decision": "Use mutex pattern for token refresh instead of request queuing",
            "rationale": "Simpler implementation with less state to manage. A mutex ensures only one refresh happens at a time while other requests wait. Our concurrency level (typically <10 concurrent requests) doesn't warrant the complexity of a full request queue.",
            "alternatives": ["Request queue with single refresh - more complex, better for high concurrency", "Optimistic token prefetch - would require predicting refresh timing", "Retry with backoff - doesn't solve the root cause, just masks it"]
        }
    ],
    "entities": [
        {"name": "AuthService", "type": "service", "notes": "Central authentication service handling login, logout, and token management"},
        {"name": "TokenManager", "type": "class", "notes": "Manages JWT token lifecycle including refresh logic"},
        {"name": "src/auth/refresh.ts", "type": "file", "notes": "Contains the token refresh implementation where the bug was fixed"}
    ]
}
```

### Search Command
```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/cli.py" search "<query>"
```
Returns semantically similar memories. Use natural language queries.
Default limit: 20 (matches `list`). A ranked retriever always fills its
window, so a miss below the limit is invisible and indistinguishable from
not-in-store: raise `--limit` (25-50) to find or verify a specific record;
lower it (e.g. 5) to save context on broad scans.

### List Command
```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/cli.py" list --limit 10
```
Shows recent memories (default: 20).

### Sync Command
```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/cli.py" sync
```
The Working Memory section of CLAUDE.md is a derived view of the store. `sync` replaces it with this project's newest 3 memories, each under its own date; to change what the section shows, `update` or `delete` the record, then run `sync` again. A `sync_status` of `empty` means either that no project identity resolved or that the resolved project has no memories; the file was not touched. A resolved project with no memories whose section's every entry names, by its Memory ID, a row of a bucket this read hides for this checkout (the old folder-name bucket when unproven or excluded, a case variant or ambiguous match of it, a submodule's suppressed name, an earlier canonical id of this repository, or the folder's own bucket that a folder-name user setting hides) has the section rewritten with none, and `sync_status` is `wrote`. When such a project's section holds entries that do not all name hidden rows, the section is left as it is and `sync_status` is `kept`. Check the envelope's `project_id` against the project you expected: `null` means no project identity resolved.

## Best Practices

1. **Save at Phase Completion**: Save memories after completing PACT phases
2. **Include Lessons**: Always capture what worked and what didn't
3. **Document Decisions**: Record rationale and alternatives considered
4. **Link Entities**: Reference components for better graph connectivity
5. **Search Before Acting**: Check for relevant past context before starting work
6. **Write Complete Sentences**: Context should be a full description, not a fragment
7. **Be Specific in Lessons**: "X didn't work because Y" is better than "X didn't work"
8. **Check Save Results**: The `save` command verifies persistence by reading back the saved memory. If verification fails (exit code 3, error type `SYSTEM_ERROR`), the save silently failed — retry or check system status

## Memory Layers: pact-memory vs Auto-Memory

The PACT framework operates with multiple memory layers. Understanding their
distinct roles prevents duplication and ensures the right tool is used for the
right purpose.

| Layer | Storage | Content | Who Writes | Auto-Loaded |
|-------|---------|---------|------------|-------------|
| **Auto-memory** (MEMORY.md) | `{config_dir}/projects/{hash}/memory/` | Free-form session learnings, user preferences, general patterns | Platform (automatic) | Yes — head of the index only, under the same limits as agent memory; see the index-upkeep rule in `pact-agent-teams` |
| **pact-memory** (SQLite) | `~/.claude/pact-memory/memory.db` (matches a default-root pin in code — do not migrate) | Structured institutional knowledge: context, goals, decisions, lessons, entities | Agents via this skill | Partially — newest entries only, via Working Memory sync to CLAUDE.md |
| **Agent persistent memory** | Platform-delivered absolute path — the leaf is given, never derived from the type name | Per-agent domain expertise accumulated across sessions | Individual agents (automatic) | Yes — head of the index only; see the index-upkeep rule in `pact-agent-teams` for the enforced limits (per memory directory) |

> `{config_dir}` is this session's Claude config root — the value of `$CLAUDE_CONFIG_DIR` when set and non-empty, otherwise `$HOME/.claude`. Read it off an absolute path the platform already injected into your context — your plugin root is `{config_dir}/plugins/…` — rather than shelling out for the variable. Substitute it before running any command; never assume `~/.claude`.

**pact-memory's unique value**: Structured fields (context, goal, decisions,
lessons_learned, entities) enable semantic search, graph-enhanced retrieval,
and cross-agent knowledge sharing -- capabilities that auto-memory's free-form
markdown does not provide.

**Coexistence model**: Auto-memory captures broad session context automatically.
pact-memory captures deliberate, structured knowledge at PACT phase boundaries.
The Working Memory section in CLAUDE.md shows the most recent pact-memory
entries, capped at 3, then reduced further by a token budget, so it can show
fewer. The newest entry is not compressed and not dropped. Older entries are
compressed to a one-line summary and keep their Memory ID. An entry carries no
Memory ID when the record was saved without one, or when the identifier could
not be written safely. What survives provides structured context that
complements auto-memory's general learnings, and the full history stays
searchable via the `search` command.

## Saving without network access

A save generates an embedding, and generating one loads a model that is fetched
from the HuggingFace Hub the first time it is needed. Once that model is in the
local cache no save contacts the network. Record content is never sent: the
request fetches the model, it does not upload anything.

To guarantee that a save never contacts the network, set `HF_HUB_OFFLINE=1` in
the environment **before starting the process**:

```bash
HF_HUB_OFFLINE=1 python3 scripts/cli.py save '{"context": "...", "goal": "..."}'
```

Set it in the environment rather than from inside a running program — the value
is read once, when the library is first imported, so assigning it later in the
same process has no effect.

With the variable set:

- If the model is already cached, the save embeds normally.
- If it is not cached, the save still succeeds and stores the record, and
  reports `embedding_status` beginning with `degraded:`. The record is kept and
  remains findable by keyword search; only semantic search cannot see it until
  an embedding exists.

Leave the variable unset for normal use. A cached copy that cannot be loaded is
re-fetched once automatically, so a corrupted or half-downloaded cache repairs
itself on the next save rather than degrading permanently — that re-fetch is
skipped when `HF_HUB_OFFLINE=1` is set, which is what keeps the guarantee above
true.

## Integration with PACT

The memory skill integrates with PACT phases:

- **Prepare**: Search for relevant past context before starting
- **Architect**: Record design decisions with rationale
- **Code**: Save lessons learned during implementation
- **Test**: Document test strategies and findings

See `references/memory-patterns.md` for detailed usage patterns.
