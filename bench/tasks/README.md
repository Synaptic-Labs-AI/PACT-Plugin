# Track B task suite

Each task is a small, deterministic Python 3.12 stdlib project. The design: the
agent under test receives fixture/ as its workspace and prompt.md as the
request, and is scored against hidden_tests/, which are kept out of its
workspace. The runner is bench/runner/track_b.py (see bench/runner/README.md);
the validator is bench/tasks/validate.py.

All six task directories are committed here. Validate them with
`bench/.venv/bin/python bench/pact-bench tasks validate`.

## Task directory layout

    <task-id>/
      task.json
      prompt.md
      fixture/            # seed repo, no .git, stdlib only
      hidden_tests/       # pytest tests, stored outside the agent workspace
      gold.patch          # git-format patch that applies to fixture/ and passes hidden tests
      rubric.md           # blind quality rubric (required; the validator checks it exists);
                          # every rubric scores each criterion 0-4 and reports a 0.0-4.0 total

## task.json

{
  "schema": "pact-bench/task/1",
  "id": "kebab-case-id",
  "title": "...",
  "class": "low" | "medium" | "high",
  "variety": 5,
  "revision": 1,
  "hidden_test_count": 12,
  "timeout_seconds": 1500,
  "max_turns": 80,
  "prompt": "prompt.md",
  "fixture": "fixture",
  "hidden_tests": "hidden_tests",
  "gold_patch": "gold.patch",
  "rubric": "rubric.md"
}

`hidden_test_count` is the number of test cases pytest reports for hidden_tests/
against the gold-patched fixture (each parametrized case counts once), so a run
that stops early cannot pass. A run passes only with exactly that many tests in
its JUnit report, and the validator fails a task whose gold run differs. Update
it in the same change as the hidden tests.

## Fixture rules

- Python 3.12 stdlib only; no network, no third-party runtime deps.
- Seed tests live under fixture/tests/ and are runnable with:
    python -m pytest -q
- Seed tests must pass on the untouched fixture.
- The agent must be able to run them; pytest is available in the verifier env.
- Include a short fixture README describing how to run tests.

## Hidden tests

- pytest files under hidden_tests/.
- They must fail on the untouched fixture with pytest exit status 1 (tests ran
  and at least one failed). A collection error (2) or no tests (5) fails the
  task, so a hidden test that imports a module the gold patch creates must
  import it inside the test body.
- They must pass after gold.patch applies.
- They must not import or reference gold.patch, task.json, or the harness.
- They test user-visible requirements from prompt.md, not implementation details.

## Gold patch

- A git-format patch relative to fixture/.
- Apply with: git apply --directory=fixture gold.patch (or from a copy of fixture).
- It must not modify hidden_tests/ in any way (edit, delete, rename in or out).
- It must make hidden tests pass under the runner's verdict rule (at least one passed, no
  skipped, xfailed, failed or errored tests, and exactly `hidden_test_count` tests) and keep seed tests passing (no fewer passed, no more skipped).

## Prompt

- State the user-visible requirements and constraints.
- Include: work autonomously; do not ask questions; commit your work on a feature
  branch; do not push, open a PR, or merge.
- Do not reveal hidden tests or the gold patch.

## Where the six tasks differ

The tasks were written at different times and keep a few format differences.
None of them changes the verdict, which is the hidden tests alone.

- Fixtures: only discount-strategy-refactor and jwt-auth ship a `.gitignore`.
- Rubrics: discount-strategy-refactor and jwt-auth weight their criteria and
  cap the score at 2 until every hidden test passes; invoice-rounding-bug and
  notes-api-crud open with a PASS/FAIL gate on the hidden and seed tests and
  then score five weighted dimensions; job-queue-retries and oauth-pkce-flow
  review the final repository only, take the mean of eight dimensions, and have
  neither a gate nor a cap.
- Hidden tests: the discount-strategy-refactor and jwt-auth suites add the
  workspace to `sys.path` themselves. The other four need no helper: the
  verifier runs pytest with `-P`, so the working directory is not on the import
  path, and its bootstrap appends the workspace to `sys.path` instead.
- Gold patches: the four tasks whose prompt asks for tests (invoice-rounding-bug,
  notes-api-crud, jwt-auth, discount-strategy-refactor) add them under
  `tests/`; job-queue-retries and oauth-pkce-flow only welcome new tests, and
  their gold patches add none.

## Author validation

Run from the task directory:

1. Copy fixture to a temp dir, git init, commit.
2. Run the seed tests (`python -m pytest -q`); they pass.
3. Copy hidden_tests in and run them with the verifier's own command,
   `bench/runner/verdict.py` `verifier_command`, not a plain pytest run; at least
   one fails. A plain run would also load the fixture's root `conftest.py` and any
   ini file above the temp dir, which the verifier keeps out.
4. Apply gold.patch to the fixture copy and run hidden_tests the same way; they pass.
5. Run seed tests again; they pass.

The validator below runs these steps with the verifier's command.

Record the test counts and any issues in the final report.

## Validator

    bench/.venv/bin/python bench/pact-bench tasks validate [--root DIR] [--task DIR ...]

With no `--task` it validates every `<root>/*/task.json` (default root
bench/tasks)
and reports each one: a passing task carries `"status": "pass"`, a failing one
`{"id", "path", "status": "fail", "error"}` (id from task.json, else the
directory name). Any error in one task (an unreadable or non-UTF-8 task.json, a
wrong field type, a copy error, anything unexpected) becomes that task's fail
row and the run continues; an unexpected error reads
`<id>: <ExceptionType>: <message>`. The run exits 1 if any task failed. `timeout_seconds` must be a positive
integer and bounds each command; a command that times out has its process
group killed (a grandchild that starts its own session is not killed). Git and pytest run with an
allowlisted environment: only `PATH`, `LANG`, `TERM` and `LC_*` from the host, a
fixed git identity and config (no global or system config, hooks off, also for a
fixture that ships its own `.git`), and `HOME`/`TMPDIR` set to the task's temp
dir, so host secrets, `GIT_*`, `PYTEST_*`, `PYTHONPATH` and the per-user git
ignore do not reach them. The hidden-test runs use the verifier's own command (an
explicit ini, `-o addopts=` and a `--confcutdir` at the hidden-tests directory),
so no fixture or stray ini file changes their result. Only the seed runs keep
pytest's ini search walking up from the temp dir, so a stray ini file at or above
it (for example `/tmp/pytest.ini`) applies to them when the fixture has none. `--python` runs with that environment, so an interpreter
shim that needs `HOME` may not start. The hidden tests are snapshotted
before the gold patch is applied, and any change to them (an edit, a deletion,
a rename in or out, non-ASCII names included) rejects the task. A gold patch
that only adds files is accepted, and the seed tests after the patch run with
`--ignore=hidden_tests`. After the patch, the hidden tests must have at least one
test passed and none skipped, xfailed or failed, and exactly task.json's
`hidden_test_count` tests in the report (the runner's verdict rule; a missing or
non-positive count fails the task), and
the seed tests no fewer passed and no more skipped than before, counted from
pytest's JUnit report; a pytest run that writes no JUnit report fails the task, and
so does a seed report that cannot be read (unparseable, refused or unreadable); a patch whose conftest
rewrites that report can still fool the check, which targets accidental skips.
Every path in task.json must be a string that resolves inside the task directory
(`../`, absolute paths and symlinks pointing out fail the task), and every
symlink inside fixture/ or hidden_tests/, including one reached through a
directory link, must resolve inside the task directory.
