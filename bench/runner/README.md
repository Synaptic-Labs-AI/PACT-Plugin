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
The hidden-test verifier needs Python 3.11+ for `-P` (the bench venv and CI are
both 3.12; an older interpreter fails the verifier loudly with exit 2).

## Usage

    bench/.venv/bin/python bench/runner/track_b.py \
      --samples 3 --jobs 6 --timeout 2700 --temp-root /tmp

It discovers bench/tasks/*/task.json, copies each fixture into a fresh workspace
under `--temp-root` (outside this repository), git-inits it, starts an
interactive Claude Code session, sends the task prompt verbatim plus an absolute
DONE sentinel path, and runs hidden tests only after the session exits. PACT
uses --plugin-dir and --agent PACT:pact-orchestrator; solo uses no plugin.

Raw run state (run.json, pty.log, the child config tree) stays under
bench/.runs/track-b/<run-id>/ and is gitignored. The seeded workspace does NOT
live there: its absolute path is recorded in each run.json, and it is left under
the temp root for post-mortem. The runner writes `scorecard.json` and
`summary.json` into the run directory. Committed results live under
bench/track-b/results/<version>/<run-id>/.

`--retry-errors` re-runs jobs recorded with status "error" in an existing
run-id; the scorecard records both the `requested` population and the
accumulated `n_runs`, so a resumed run cannot silently mix the two.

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
- Completion is the sentinel. Status is timeout-first: a run that hit its
  session cap is recorded as `timeout` even when its hidden tests passed, and
  both the session cap used and the verifier timeout are recorded in every row.
  The sentinel is re-read once after the wait loop, so a DONE written between
  the last poll and the deadline is not recorded as incomplete.
- The verifier timeout is 300 s. Only a verifier TIMEOUT is retried, and every
  attempt keeps its own rc, counts and output tail (`hidden.attempt_records`,
  `verifier_reruns`), so an absorbed first-attempt timeout stays visible. A
  completed attempt that did not pass — failing suite, skip-all rc 0, refused
  report — is the subject's result and is not retried.

## Verifier isolation

The hidden-test verifier runs the bench venv's pytest against a fresh copy of
the task's hidden tests inside the subject's workspace. It isolates the child
as follows:

- The child environment is an allowlist: only PATH, LANG, TERM and LC_* from the
  host, plus scratch HOME/TMPDIR and PYTHONDONTWRITEBYTECODE=1. Host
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
  module that is already importable.
- A pass requires pytest exit 0 AND a JUnit report with at least one passed and
  no skipped tests. `--collect-only`, an empty suite and skip-all runs score a
  fail.
- The verifier runs in its own process group (prepare.run_process_group), and
  run artifacts are created 0600 under a private umask.

Residual, documented rather than claimed closed. Two limits remain, and neither
is closable by environment-only isolation:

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

## Agent memory and git isolation

- Workspaces are seeded under the temp root, never inside the repository. The
  runner refuses a workspace that has CLAUDE.md, CLAUDE.local.md,
  .claude/CLAUDE.md, .claude/settings*.json or a non-empty .claude/rules in it
  or any parent.
- `CLAUDE_CODE_DISABLE_CLAUDE_MDS=1` is set in the child environment, so
  CLAUDE.md discovery is off entirely; the CLI binary carries that symbol. An
  ad-hoc probe on 2026-11-28 found a marker placed in an ancestor
  `.claude/CLAUDE.md` 4 times in the child transcript without the variable and
  0 times with it. That is how the operator's user memory reached the published
  baseline, whose workspaces were ancestors of /home/ubuntu/.claude/CLAUDE.md;
  the observation is one probe on one binary build, not a general measurement.
- git always runs with every GIT_* variable stripped, GIT_CONFIG_GLOBAL=/dev/null,
  GIT_CONFIG_NOSYSTEM=1, hooks off and gpg signing off, and the seed refuses a
  `--show-toplevel` that is not the workspace. The seed commit and the agent's
  commits both use the fixed `pact-bench` identity, never the operator's.

## Metrics

Token counts are summed assistant usage from the child's transcript tree
(config/projects), never from files the subject wrote in its workspace, and
handoffs are merged across every session journal. They are self-reported by the
agent runtime: treat them as diagnostics, not as the primary outcome.

## Current baseline

bench/track-b/results/4.8.38/track-b-n3-2026-11-26b/ records n=3:
PACT 18/18 hidden outcomes, solo 17/18 (one solo run is a named exclusion with
no retained second-attempt evidence; see the scorecard's
`derivation.excluded_runs`); PACT completion 15/18 (three ~1,800 s caps, the cap
itself derived rather than recorded), mean 1,103 s/74.1M tokens vs solo
233 s/4.2M. See that report for the per-task table and caveats.

Relative to that published baseline, this runner records workspaces under the
temp root (so `workspace` paths in run.json differ), writes `n_runs` instead of
`jobs`, records both timeout caps in every row, emits `summary.json` with schema
`pact-bench/track-b-result/1`, and applies the JUnit count gate above.
