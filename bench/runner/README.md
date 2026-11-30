# Track B PTY runner

Runs the six validated Track B tasks under PACT and solo in real interactive
Claude Code sessions. Interactive PTY is required for true Agent Teams: under
claude -p, PACT teammates are ordinary background subagents and do not receive
TaskCreate/TaskGet/TaskList/TaskUpdate.

## Prerequisites

    bench/bootstrap.sh
    bench/pact-bench prepare --out bench/.runs/external/probe --verify

The runner uses pexpect from bench/.venv and the prepared scratch plugin/config.
The module itself imports without pexpect; only a live session needs it.

The tests that drive the real pexpect library (`bench/tests/test_track_b_pexpect.py`) run
on bench/.venv. `bash bench/run_hermetic.sh` uses that interpreter when bench/.venv exists.
A run on another interpreter without pexpect, such as the repository `.venv` used for
`-n 4` parallel runs, runs each of them on bench/.venv instead, and it passes only if it
passes there with nothing skipped, so they report as passed rather than skipped. Only a checkout with no bench/.venv
leaves them skipped, so build it with `bench/bootstrap.sh` before treating a bench run
as covering the terminal calls.
The hidden-test verifier needs Python 3.11+ for `-P` (the bench venv and CI are
both 3.12; an older interpreter fails the verifier loudly with exit 2).

## Usage

    bench/.venv/bin/python bench/runner/track_b.py \
      --samples 3 --jobs 2 --timeout 2700

It discovers bench/tasks/*/task.json, copies each fixture into a fresh workspace
in a private job directory under `--temp-root` (see Job isolation), git-inits it, starts an
interactive Claude Code session, sends the task prompt verbatim plus an absolute
DONE sentinel path, and runs hidden tests only after the session exits. PACT
uses --plugin-dir and --agent PACT:pact-orchestrator; solo uses no plugin.

Each job's run directory, bench/.runs/track-b/<run-id>/<task>/<condition>/sample-<n>/
(gitignored), keeps run.json, pty.log and verifier/. The session itself runs in the
job directory, never in the repository. After verification the runner archives
the workspace, the child config and the PACT plugin copy into the run directory
as workspace/, config/ and plugin/, and removes the job directory. The runner writes `scorecard.json` and
`summary.json` into the run-id directory. Committed results live under
bench/track-b/results/<version>/<run-id>/.

Each run gets one status, decided in this order:

| Status | Meaning | Measured? |
|---|---|---|
| `error` | the harness raised during the session, or the verifier produced no verdict | no |
| `no_verdict` | every verifier attempt timed out, so the subject was never judged | no |
| `timeout` | the session hit its cap and the verifier judged it, even if the hidden tests passed | yes |
| `success` | the hidden tests passed | yes |
| `hidden_fail` | the agent wrote the sentinel and the hidden tests failed | yes |
| `exited_incomplete` | the session ended without the sentinel and the hidden tests failed | yes |

`n`, the rates and the means in the scorecard cover measured rows only. `error`
and `no_verdict` rows are counted apart per row (`errors`, `no_verdict`) and
listed under `unmeasured`. Beside the rates, which they do not change, each
aggregate row counts the measured rows the isolation scan marked not clean
(`unclean`), how many of those still count as outcome passes
(`unclean_outcome_passes`), and the measured rows whose session carries no
scan (`isolation_unrecorded`; a re-verified row records `session_scanned` false,
so a flag found during its verification makes it unclean and leaves it unrecorded), so a contaminated pass is visible in the published
documents, not only in its run.json. A value a row did not record (a cap, elapsed time or
tokens) is counted as missing, never filled in. That includes a value whose
evidence file the bounded reader refused (a link, a FIFO or device, or a file
over 64 MiB) or that holds a line that is not JSON: the value is missing with an
`EvidenceUnreadable` note, never a total over the files that could be read. Only
a final line cut off mid-write (no newline after it) is skipped, because the
session group is killed. A directory in the evidence tree that cannot be listed
makes its values missing the same way, a PACT run with no session journal has
missing handoffs (its plugin writes one; a solo run's zero is measured), and no
evidence is read from a config tree whose archive move failed part way.

`--retry-errors` re-runs only `error` rows in an existing run-id, and only those
inside this invocation's `--tasks`, `--conditions` and `--samples` (an error row
outside the selection stays in `results.jsonl` and in `unmeasured`); a measured
outcome is never re-run. A `no_verdict` row is never re-run either, though it is
unmeasured: the session finished and only its verifier timed out, and a retry
re-runs the whole session, which would re-roll the subject. It stays listed
under `unmeasured`. The replaced row is appended to `retried.jsonl` before
`results.jsonl` is rewritten, its run directory is moved to
`replaced/<task>/<condition>/sample-N/attempt-K` rather than deleted, and the
scorecard lists it under `retried_attempts`. A scorecard for a resumed run-id
lists every task and condition present in its rows under `tasks` and
`conditions`, and records this invocation's own `--tasks`, `--conditions` and
`--samples` under `requested`.

Every scorecard and summary field that describes the population comes from the
rows (`track_b.population`), never from this invocation's arguments: `samples`
is the highest sample number the rows hold, and this invocation's `--samples` is
`requested.samples`. A `--tasks` id
that names no valid task stops the run before anything is written. A resume
refuses, by file and line, a duplicated row key and any line that is not JSON
(a final line cut off mid-write is skipped with a note, and the file is rewritten
from the rows read before any row is appended, so the next row is never glued
onto it), so no row is counted twice or silently re-run, and the run-id is locked (`.lock`) for the whole run,
so a second invocation on it stops. An interrupt (Ctrl-C or a signal) starts no
queued job, waits for the running ones and records their rows before it exits.
`run.json` is written whole (a temp file renamed over it), and a resume
recovers a sample whose `run.json` is complete but whose row never reached
`results.jsonl` (the runner was killed between the two writes): the row is
appended with `recovered_from_run_json`, never re-run, so a finished attempt
is never archived and re-rolled. A `run.json` whose attempt `--retry-errors`
already moved to `retried.jsonl` is not recovered (an interrupt can stop a retry
before its job starts): that sample is re-run, so the attempt is recorded once,
and a retry cut off between its two writes is finished by the next run. A task whose `task.json` cannot be loaded is
skipped with a note on stderr and listed in `requested.invalid_tasks`.
The exit code is 0 only when this
invocation produced a measured row (or ran nothing and the run-id holds one).
`--dry-run` writes nothing. `--jobs`, `--samples` and `--timeout` must be positive
integers and `--run-id` one plain path component (letters, digits, `.`, `_`,
`-`); each is checked before anything is written.

The scorecard and summary carry `harness`: the repository HEAD, whether
the runner's code (`bench/runner`, plus `bench/external/runner/prepare.py` and its
package `__init__` files) or `bench/tasks` differ from it, the pytest version of the
verifier's interpreter (`bench_pytest_version`), the committed `bench/tasks` tree,
the git object id of each of those runner paths (`runner_objects`: the `bench/runner`
tree and each file's blob, which a squash merge keeps while the branch commit in
`repo_head` may stop resolving), and the Claude Code version. The record is read once per invocation, and every
job then runs from a copy of the tasks taken at that moment (`.tasks-snapshot`
in the run-id directory, or in `--out` for reverify), so an edit to `bench/tasks`
during the run never reaches a row that names the recorded tree. Each task is
hashed before the record is read and again, with its copy, after the copy; an
edit inside that window refuses the run (or the re-verification) by name. Each run row carries the same record, and the
scorecard's `harness_rows` lists each distinct one, so a resumed run-id shows a
mix; a row that records no harness (a crashed job's row records the
invocation's) is listed as `null` beside rows that do. Each row also records the plugin under test (`plugin`); the scorecard's
plugin identity comes from the rows, and `plugin_rows` lists each distinct one (a
mix publishes no single plugin). `elapsed_seconds` runs from spawn until the session is closed and its
processes swept, before verification: it includes the startup screens, up to
15 s of quiet wait, the Ctrl-C and `/exit`, and the post-session process sweep.
`session_seconds` runs from the prompt being sent to the end of the wait.

`bench/runner/reverify.py` re-scores the workspaces of a run recorded before
this runner (the 4.8.38 baseline's) under the shipped verifier. A source row
that carries a `harness`, `isolation`, `plugin` or `model` record was written
by this runner, which already scored it with the shipped verifier; reverify
refuses such a source, naming the row, because its derivation states the
earlier runner's scorer and elapsed span as fact. It scores after integrity checks (recorded HEAD, no modified tracked
file, nothing newer than `pty.log`), and writes a scorecard through the same
producer with a `derivation` block. It reads each row's workspace and `pty.log`
from the run directory inside `--source`, never from the absolute path the row
recorded, so a retained run copied elsewhere re-verifies the same, provided the
copy keeps file modification times (`cp -a` or `rsync -a`; a plain `cp -r`
or `scp` without `-p` resets them, and rows then fail the "newer than
`pty.log`" check). A verifier
raise on one row, or a row whose verification cannot be set up (its task no
longer loads from `--tasks-root`, or its scratch copy cannot be created), is that
row's harness error, never an abort of the whole re-verification, and each row's scratch copy is removed even when it holds
read-only directories (a removal that still fails is recorded as
`scratch_cleanup_error`). After each row's verification it lists, as the runner
does, every process of its uid started since that verification began and
orphaned to pid 1 or an ancestor (`surviving_processes`). It applies the runner's
own not-clean rule (`track_b.dirty_flags`): a row with a survivor, a process its
sweep had to kill (`swept_pids`) or a scratch copy it could not remove keeps its
verdict and is marked not clean (`isolation.clean` false, counted in `unclean`),
and the rows whose verification overlapped a survivor are recorded as candidate owners
(`surviving_processes_window_overlap`). Every re-verified row carries that record,
including a row whose workspace is unusable, which is not clean as in the runner
(`hidden.workspace_unverifiable`). An unflagged re-verified row is
`isolation.clean` null, never true, because its session was never scanned. A re-run into the same `--out` removes each row's
earlier `verify/` tree the same way (the whole `verify/` tree is cleared before
any row runs), and a failure there is that row's error.
It refuses a `--source` with no `results.jsonl`, an `--out` that is, holds or
sits inside `--source`, and a second re-verification into one `--out` (locked
by `.lock`). It exits 0 only when the source held rows, no row failed
integrity (a row integrity could not check, an unusable workspace, is a measured
fail and does not by itself make the exit code 1), the re-verification judged
every one (no `VerifierError` row and no `no_verdict` row), every scratch copy
was removed, every `verify/` file was redacted, and the verifier interpreter
did not change during the run (`derivation.verifier_python_changed`). Its rows name
no plugin, so it takes a required `--plugin-sha` and refuses a probe whose
manifest names another commit. Its outputs are private (files 0600,
directories 0700) and have the provider token redacted, as the runner's are. Its
`harness` names the re-verifying host's CLI as `verifier_claude_version` and has
no `claude_version`: the version the sessions ran under was not recorded. Each
re-verified row carries that harness record (a source row carries none: such a
row is refused), and the source run's `retried.jsonl` becomes the derived
scorecard's `retried_attempts`. The
verdict rule itself lives in `bench/runner/verdict.py`, shared with
`bench/tasks/validate.py`.

## Startup and safety

- The runner handles the first-run bypass warning, security notice, and folder
  trust modal, and records which startup screens it cleared. If none of the
  expected screens appears it writes `startup.error` in run.json instead of
  sending Enter blindly to the deadline.
- The runner auto-approves any "Do you want to proceed?" confirmation with
  option 1 in the disposable benchmark workspace. It does not inspect the
  command being approved, and the child already runs with bypassPermissions.
  Only run trusted fixtures.
- "Only run trusted fixtures" includes executable startup configuration: a
  workspace `.claude/settings.json` with a SessionStart hook runs at child
  startup with the runner's environment (measured), so an untrusted fixture can
  execute code before the task prompt is ever sent.
- Completion is the sentinel: a regular, non-symlink file whose stripped
  content is exactly DONE. Status is timeout-first among judged runs: a run that hit
  its session cap is recorded as `timeout` even when its hidden tests passed,
  while a run the verifier never judged is `no_verdict` or `error` whatever its
  cap; and
  both the session cap used and the verifier timeout are recorded in every row.
  The sentinel is re-read once after the wait loop, so a DONE written between
  the last poll and the deadline is not recorded as incomplete, and a session
  that exited on its own before the deadline is not a timeout however late the
  loop noticed.
- The verifier timeout is 300 s. Only a verifier TIMEOUT is retried, and every
  attempt keeps its own rc, counts and output tail (`hidden.attempt_records`,
  `verifier_reruns`), so an absorbed first-attempt timeout stays visible. A
  completed attempt that did not pass — failing suite, skip-all rc 0, refused
  report — is the subject's result and is not retried.
- Each attempt's output (stdout and stderr) goes to
  `verifier/output-attempt-N.log` in the run directory, never to a pipe held in
  memory, and the row keeps only its last 2,000 characters: subject code decides
  how much it prints, so the runner never holds that output whole.

## Verifier isolation

The hidden-test verifier runs the bench venv's pytest against a fresh copy of
the task's hidden tests inside the subject's workspace. Whatever the subject left
at `workspace/hidden_tests` (file, directory or symlink, a read-only directory
included) is replaced first and recorded as `hidden.replaced_hidden_tests`; a
workspace root the subject left read-only is made writable for the copy and
recorded as `hidden.workspace_made_writable`. If the hidden tests still cannot be
placed because of a permission error inside the workspace, the run is the
subject's measured fail with `hidden.workspace_unverifiable` naming the error,
never a retryable harness error. A workspace holding a symlink (outside .git, or
a .git that is itself a link)
that resolves outside it, or a directory the check cannot list, is graded the
same way, before anything runs: the hidden tests would import through it from a
tree the run never retained. A
virtualenv's bin/python* links are allowed; reverify scores such a workspace
the same way (integrity not checked) rather than copy the link and grade
whatever the host holds at its target. Each of these makes the row not clean, and the
copied hidden tests are removed on every path, including a raise during verifier
setup. It isolates the child as follows:

- The child environment is an allowlist: only PATH (with entries inside the
  repository dropped), LANG, TERM and LC_* from the host, plus scratch
  HOME/TMPDIR, PYTHONDONTWRITEBYTECODE=1, PYTEST_DISABLE_PLUGIN_AUTOLOAD=1,
  GIT_CEILING_DIRECTORIES at the run directory and at the directory holding the
  workspace (the verifier's cwd), and the job's run marker. Host
  PYTEST_ADDOPTS, PYTHONPATH, PYTHONHOME, PYTEST_PLUGINS, GIT_* and provider
  tokens never reach it.
- pytest runs with the runner's own ini (`-c`), `-o addopts=`, a `--confcutdir`
  at the hidden-tests directory, and plugin autoload disabled. A workspace
  conftest.py, pyproject.toml, pytest.ini, tox.ini or plugin cannot change the
  verdict.
- pytest itself is imported before the workspace joins `sys.path`: the verifier
  runs `python -P -c "import sys, pytest; sys.path.append(...); pytest.main(...)"`
  and APPENDS the workspace. `-P` keeps the cwd off `sys.path` while modules
  resolve, so a subject-authored `pytest.py` or `pytest/` package cannot shadow
  the installed pytest, and appending means the workspace cannot shadow any
  module that is already importable. pytest's prepend import mode still puts the
  runner-owned `workspace/hidden_tests` directory first, which is harmless because
  the runner writes that directory.
- A pass requires pytest exit 0 AND a JUnit report with at least one passed and
  no skipped, xfailed, failed or errored tests, AND exactly as many tests as the
  task's `hidden_test_count`, so code that forces exit 0 after a failure does
  not pass, and neither does subject code that calls `pytest.xfail()` on an
  unfinished path or stops the run early (`pytest.exit(returncode=0)`).
  `--collect-only`, an empty suite and skip-all runs score a fail. Code that
  rewrites the report itself is the in-process residual below.
- The verifier runs in its own process group (prepare.run_process_group), and
  run artifacts are created 0600 under a private umask.

Residual, documented rather than claimed closed. Three limits remain, and none
is closable by environment-only isolation:

- The workspace checks (a link at its root, links leaving it) are made by name,
  and pytest and the imports it makes resolve absolute paths by name, so a swap
  of the workspace or a directory in it after the checks is not prevented. Only
  a process that outlived both sweeps can make that swap, and it is recorded
  under `isolation.surviving_processes`, so the row is not clean and a pass
  counts in `unclean_outcome_passes`.

- Module shadowing is narrowed to names that are NOT importable from any earlier
  path — the task's own package and genuinely new module names. Installed
  modules, including ones imported lazily after the workspace joins the path,
  still resolve from site-packages because the workspace is appended, not
  inserted; and the `-P` bootstrap keeps the workspace off the path until pytest
  has loaded, so a workspace `pytest.py` or `pytest/` cannot shadow the scorer.
- The subject runs as the SAME OS user as the harness, and filesystem isolation
  is environment-only: it can open absolute host paths and can write into the
  interpreter and the site-packages that score it. Against a hostile same-user
  subject the verdict is therefore forgeable — the hidden tests also import
  subject code in-process, so monkeypatching pytest or rewriting the JUnit
  report from inside an import is possible. Closing this needs a different OS
  user or out-of-process sandboxing, which this runner does not provide.

## Job isolation

- If job setup fails (seeding, config, environment or plugin copy, or an empty
  provider token file), the runner removes the job directory and writes an error
  row to run.json; the rest of the matrix runs on.
- Each job runs in a private job directory, `<--temp-root>/pb-<random>/` (mode
  0700; `--temp-root` defaults to /tmp, and one containing a space or another
  character the scan splits paths at is refused; reached any other way, the scan
  sets `isolation.reference_check` to `off: ...` and the row is not clean), holding workspace/, home/, tmp/,
  config/, DONE, bin/shell and plugin/. No path the subject is given lies inside
  the repository, and GIT_CEILING_DIRECTORIES stops git discovery at the job
  directory.
- The subject's Bash and hook subprocesses run through a CLAUDE_CODE_SHELL_PREFIX
  wrapper that drops ANTHROPIC_AUTH_TOKEN, ANTHROPIC_API_KEY and
  CLAUDE_CODE_OAUTH_TOKEN. The CLI process keeps them, so the provider auth
  header is unchanged. Processes the CLI starts that are not shell commands (MCP
  or LSP servers; Track B configures none) do not pass through the wrapper.
- Before verification the runner kills every process that carries the job's
  marker or runs inside the job directory, including setsid and nohup
  descendants. A process that drops the marker (`env -i`) and leaves the job
  directory escapes that sweep; after verification the runner lists every process
  of its uid started since the session began that was orphaned to pid 1 or to an
  ancestor of the runner, records it under `isolation.surviving_processes`
  without killing it, and the row is not clean. A process started meanwhile by
  something else under the same ancestor is listed too; under `--jobs` > 1 that
  includes another job's orphan, so the other jobs whose windows overlapped are
  recorded as candidate owners (`isolation.surviving_processes_window_overlap`). A process handed to an
  already running server (`systemd-run --user`, an existing tmux server) is not
  orphaned and is not found, and neither is work handed to a scheduler
  (`crontab`, `at`, a systemd --user timer), which runs later as the operator
  and outlives the run.
- Nothing the runner copies from the probe names a path in the repository or the
  operator's home. The subject's .claude.json keeps only its own workspace under
  `projects`, every copied settings and state file is filtered for such paths,
  and PATH drops entries inside the repository; entries under the operator's
  home (such as ~/.local/bin) are kept. The sweep after verification covers the
  job directory and the run marker only.
- Each row records an `isolation` scan of pty.log, config/, workspace/ and the
  whole job directory, read before the job directory is removed. verifier-home/
  and verifier-tmp/ are scanned in full, because subject code writes there during
  verification; verifier/ (the harness ini and JUnit report) is scanned and
  redacted, but its paths do not count as references; a verifier/ directory the
  subject makes anywhere else is scanned in full. Fields:
  `other_run_refs`, `legacy_tmp_refs` (/tmp/pact-track-b-*),
  `bench_tasks_refs`, `repo_refs`, `reference_check`, `files`, `links` (links kept, not
  followed; each target is checked for other-run, repository and bench/tasks
  paths, and a flagged link makes the row not clean; each path is judged as a whole
  normalised path, compared directory by directory, and is the run's own only
  if it is the run directory or inside it, such as pytest's tmp_path links under
  verifier-tmp/; a sibling such as sample-10 or a path that climbs out with `..`
  is flagged, and a symlink target is judged by where it resolves; a path token
  is judged whole across read chunks, normalised before a trailing period is
  dropped, and backed up by a plain text check for the repository, bench/tasks
  and legacy /tmp paths; a sibling of the repository such as `<repo>-sibling` is
  not a repository reference), `quarantined`, `redacted`, `scan_bytes` (bytes the scan read),
  `budget_exhausted` (null, `over_scan_budget` or `over_scan_time`),
  `overlong_tokens` (files holding a path token still unfinished at a read-chunk
  boundary (chunks of up to 1 MiB) with more than 64 KiB carried, which is dropped unjudged; any
  makes the row not clean; a longer token that ends inside one chunk is judged), `cleanup_error` (the job directory could not be removed, even
  after read-only directories were made writable; makes the row not clean), `swept_pids` (`before_verify` and
  `after_verify`), `ancestor_memory_files`, `archive_error`, `verifier_python_changed` (bench/.venv
  changed during the session, judged by a content hash bounded at 512 MiB of file
  bytes), `verifier_python_window_overlap` (the other jobs whose fingerprint window
  overlapped this one: bench/.venv is shared, so under `--jobs` > 1 a change is
  not pinned on one job, and these are the candidates) and `plugin_copy_changed` (the PACT arm's plugin
  copy changed during the run; null for solo). `clean` is false when nothing was
  read or anything was recorded against the row: a flagged reference or link, a
  quarantined file, a memory file outside the workspace, an archive error, a
  changed bench interpreter, a changed plugin copy, a process either sweep had to
  kill, a hidden-tests path the subject had replaced, a workspace the runner
  had to make writable or could not place the hidden tests in, or a git read of
  the workspace that timed out. Git objects in the archived workspace are not
  decompressed for redaction.
- The verifier also runs under the job marker, and a second sweep after
  verification kills any process it left before the archive and scan. The
  secrets redacted are the ones placed in the subject's environment at setup,
  not the token file read again after the session; their count is
  `isolation.redaction_secrets`, and a row with none is not clean. pty.log is
  also checked with terminal escape sequences and line breaks removed; a secret
  visible only there is redacted by overwriting its characters with `*` where
  they sit in pty.log, line breaks and escape sequences kept
  (`isolation.split_secret_pty_log`), and the row is not clean. Every
  redaction and in-place mask keeps the file's modification time, so a later
  re-verification's "newer than `pty.log`" check still reads the session's times. The pty.log rewrite goes
  through the directory's file descriptor, refusing links, and a rewrite that
  fails deletes pty.log rather than leave the split secret in it. The check also
  removes the padding a terminal puts around a line break (trailing and
  continuation spaces, and box-drawing borders). After its walk, every read,
  rewrite, mask, unlink and tree removal opens each component from the scanned
  root down by file descriptor, refusing links, and every directory chmod changes
  the inode it opened, so a component the subject swaps for a link is refused
  rather than followed. The scan
  reads every file in overlapping chunks, whatever its size, and redacts the
  token, raw and JSON-escaped, in files and in run.json, even across chunk
  boundaries, and also when the reference check is off or the scan fails
  outright. If the scan fails, a fallback redaction masks in place any file it
  cannot rewrite, and deletes and lists in `isolation.redaction_failed` any file
  it cannot mask or read or that names the token in a link. A directory it cannot list is removed and quarantined. It fails
  closed: a file it cannot read or
  redact (unreadable, a FIFO or socket, a link naming the token) is removed from
  the archive and listed in `isolation.quarantined` with its reason, and the row
  is then not clean.
- The scan is bounded. A file over 256 MiB is quarantined as `over_scan_cap`;
  the cap is checked against its size before anything is read (so a sparse file
  is never read) and again against the bytes read. Once a run has scanned 2 GiB
  or spent 300 s, the file being scanned and every file after it are
  quarantined as `over_scan_budget` or `over_scan_time`, and the row is not
  clean. Such a file is first masked for the provider token over its whole
  length, then moved to a 0700 `<run_dir>/quarantine/` instead of deleted; its
  `isolation.quarantined` entry records `kept`, `redacted: true` and `masked`
  (occurrences). A file whose masking cannot finish is deleted and its size
  recorded, so nothing under `quarantine/` holds the token. The scan creates
  that store itself: a quarantine entry already in the run directory is scanned
  like any other entry, and a file is never moved into a store the scan did not
  create or through a link (it is deleted, with its size recorded).
- Every run-level write (run.json, results.jsonl, retried.jsonl, scorecard.json,
  summary.json, pty.log, the run-id `.lock`, and reverify's results and
  documents) goes through a directory fd opened with links refused: a whole-file
  write is an unguessable O_EXCL temp file renamed over its target, and an
  append, pty.log or the lock refuses a link or non-regular file, so a link a
  surviving process plants there is never written through.
- The archive renames workspace/, config/ and plugin/ into the run directory when both
  are on one filesystem; otherwise it copies them, keeping links as links and
  skipping FIFOs and sockets. home/ and tmp/ are not archived.
- Limit: the subject runs as the operator's OS user, so it can still open any
  path that user can: other jobs' pb-* directories while they run, the
  repository if it finds it, the token file and bench/.venv. The token also
  stays readable through /proc/<cli pid>/environ, and the CLI's parent is the
  runner, so /proc/<runner pid>/environ holds the operator's whole host
  environment (GH_TOKEN, cloud keys, SSH_AUTH_SOCK and the rest) for the subject
  to read; only the provider token is redacted afterwards. Launch the runner and
  reverify from a minimal environment (`env -i` with PATH, HOME and the provider
  settings) when that matters. The scan records reach that shows in transcripts,
  the PTY log and the workspace, not reach it cannot see.

## Agent memory and git isolation

- Workspaces are seeded in the job directory, never inside the repository. The
  runner refuses a workspace that has CLAUDE.md, CLAUDE.local.md,
  .claude/CLAUDE.md, .claude/settings*.json or a non-empty .claude/rules in it
  or any parent.
- CLAUDE.md loading is left on in both arms, as Claude Code ships it. Once after
  the session (after the process sweep, before the archive) the runner checks the
  job directory and every parent up to / for the names the pre-session refusal
  uses (CLAUDE.md, CLAUDE.local.md, .claude/CLAUDE.md, .claude/settings*.json, a
  non-empty .claude/rules), the subject's config/ for CLAUDE.md, CLAUDE.local.md
  and a non-empty rules/, and its home/ for CLAUDE.md, CLAUDE.local.md,
  .claude/CLAUDE.md and a non-empty .claude/rules. Each hit is listed, as an
  absolute path, in `isolation.ancestor_memory_files` and makes the row not
  clean. A place the check cannot read (a mode-000 rules directory, say) is
  listed as `unreadable: <path>`, also making the row not clean; the run still
  verifies, archives and cleans up. The runner writes none of these files. Memory files the
  subject writes inside its workspace are allowed; PACT writes one there at
  session start.
- git always runs with every GIT_* variable stripped, GIT_CONFIG_GLOBAL=/dev/null,
  GIT_CONFIG_NOSYSTEM=1, hooks off, gpg signing off and `core.fsmonitor`,
  `core.pager` and `core.sshCommand` neutralised, and the seed refuses a
  `--show-toplevel` that is not the workspace. The harness's dirty flags read the
  repository's status through a git directory the runner builds for that read
  (HEAD, a copy of the index and info/exclude, the objects through an alternates
  entry), so no info/attributes file selects a filter, and a submodule under the
  runner or task paths makes them unknown (null) rather than recursed into. The seed commit and the agent's
  commits both use the fixed `pact-bench` identity, never the operator's.
- Every git command the runner and reverify run is bounded at 60 s: git reads a
  config's `[include]` paths, and one pointed at a FIFO would otherwise block for
  good. A timed-out read of the workspace's branch and commit records both as
  null; the row still verifies, and `isolation.git_read_timed_out` makes it not
  clean.

## Metrics

Token counts are summed assistant usage from the child's transcript tree
(config/projects), counting each API response once (per message id and request
id), never from files the subject wrote in its workspace, and
handoffs are merged across every session journal. They are self-reported by the
agent runtime: treat them as diagnostics, not as the primary outcome.

## Current baseline

bench/track-b/results/4.8.38/track-b-n3-2026-11-26b/ records n=3:
PACT 18/18 hidden outcomes, solo 18/18, re-verified from the retained
workspaces by reverify.py (one solo verdict changed from the original scorer's
120 s verifier timeout; see the scorecard's `derivation.changed_verdicts`); PACT
completion 15/18 (three ~1,800 s caps, the cap itself derived rather than
recorded), mean 1,103 s/32.4M tokens vs solo 233 s/1.7M (times copied from
the earlier runner, whose timed span was not recorded; PACT's means are lower
bounds, and this runner would cap the three capped runs at 2,100 s or 2,700 s). The comparison is not
differentially clean (ancestor CLAUDE.md in both arms, shared host /tmp). See
that report for the per-task table and caveats.

Those sessions ran under an earlier runner revision. Relative to it, this
runner runs each job in a private job directory and archives it, records both
timeout caps, harness provenance and an isolation scan in every row, counts only
measured rows in n, keeps replaced attempts, drops repository entries from the
subject's PATH, emits `summary.json` with schema
`pact-bench/track-b-result/1`, and applies the shared verdict rule above.
