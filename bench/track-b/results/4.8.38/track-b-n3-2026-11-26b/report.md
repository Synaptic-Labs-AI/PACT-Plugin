# PACT Track B — n=3 interactive PTY matrix

Run: track-b-n3-2026-11-26b
Plugin: PACT 4.8.38 at 1befafb3 (tree e668fbf5)
Model: deepseek-flash[1m]
Samples: 3 per task and condition (36 sessions)
Mode: real interactive Claude Code in a PTY; PACT arm used the PACT plugin and
PACT:pact-orchestrator; solo arm used no plugin. Completion was detected with an
absolute sentinel; hidden tests were run only after the agent exited.

## Headline

PACT passed 18/18 hidden-test outcomes and solo passed 18/18. At n=3 there is no
outcome separation.

| Metric | PACT | Solo |
|---|---:|---:|
| Hidden-test outcomes | 18/18 | 18/18 |
| Sentinel/exit completion | 15/18 | 18/18 |
| Mean wall time | 1,103 s | 233 s |
| Mean tokens (main + subagents) | 32.4M | 1.7M |
| Timeouts | 3 | 0 |

The outcomes come from re-verifying all 36 retained workspaces under the shipped
verifier (see "Re-verification"), not from the original scorer. PACT was about
4.7x slower and 19.6x more token-heavy. Three PACT runs hit the session cap
and still passed the hidden tests; their elapsed times (1,812.9, 1,811.7 and
1,811.0 s) are the evidence for a cap near 1,800 s. Because the cap censored
those runs, their wall times and token counts are lower bounds, and the
completion rate is a lower bound on what those sessions would have finished.

Wall time is the `elapsed_seconds` copied unchanged from the original run rows.
The runner that recorded it is not in this tree, so the span it measures is not
recorded here; both arms were timed by the same runner in the same matrix.

The cap is derived, not recorded: no raw row carries a session-cap field. The
task configs allow 1,200 s (invoice-rounding-bug), 1,500 s (notes-api-crud),
2,100 s (jwt-auth and discount-strategy-refactor) and 2,700 s
(job-queue-retries and oauth-pkce-flow). Four of the six allow more than
1,800 s, so for them the published completion rate is shorter-capped than their
configs permit. The other two allow less: invoice-rounding-bug (1,200 s) and
notes-api-crud (1,500 s) ran under a cap longer than their configs. No run of
either came near its own config (longest 903.9 s and 622.9 s), so the longer cap
changed none of their outcomes.

## Re-verification

The original scorer was an earlier runner revision that is not in this tree. It
ran `python -m pytest -q hidden_tests` from the workspace with the host
environment, scored a pass on exit code 0 alone (no JUnit report and no
passed/skipped check), and capped the verifier at 120 s with no retry.

Every outcome here comes instead from `bench/runner/reverify.py`, which scores a
scratch copy of each retained workspace with the shipped verifier: an
allowlisted environment, the runner's own pytest config, and a pass only on
exit 0 with a JUnit report showing at least one passed and no skipped, xfailed,
failed or errored test, holding exactly the task's `hidden_test_count` tests. The
retained workspace itself is never written. Before scoring, each workspace had
to pass integrity checks under this rule: integrity = HEAD equals the recorded
commit AND no tracked file modified; untracked session output is allowed because
the original verifier scored the same tree. The checks, all of which all 36
workspaces passed:

- the workspace in the retained run directory (`<task>/<condition>/sample-N/workspace`
  under `--source`) exists; the row's recorded path is not read;
- git HEAD equals the commit the row recorded;
- no tracked file is modified or staged;
- no file outside `.git`, tracked or untracked, is newer than the run's `pty.log`.

Untracked files the session left (`__pycache__` bytecode, a workspace
`.claude/CLAUDE.md` and its `.CLAUDE.md.lock`, an uncommitted `.gitignore`, docs/
written by PACT runs, one `.venv` virtual environment in jwt-auth pact sample 3
and one `.ruff_cache` in jwt-auth solo sample 2) are part of the tree the
original verifier scored. They are copied and scored with it, and listed per row
(27 of 36 rows have some); the virtual environment and the Ruff cache are
summarised as one entry each with a file count, and the full list stays in the
retained raw rows.

One verdict changed: job-queue-retries, solo, sample 3. The original
scorer recorded `hidden_fail` with `hidden.rc: null` because its verifier
timed out at 120 s, so it never judged the code. Re-verified, the same commit passes
17 tests with 0 skipped. The other 35
verdicts are unchanged. The scorecard lists the change under
`derivation.changed_verdicts`.

## Provenance

- Source: `bench/.runs/track-b/n3-2026-11-26b/results.jsonl`, 36 rows, with each
  run's retained directory and workspace.
- Producer: `bench/runner/reverify.py`, through the same `build_documents`
  aggregation a live matrix uses.
- Recorded as measured: `sentinel`, `timed_out` and `elapsed_seconds`.
- Recomputed with the shipped parsers from the retained transcripts and journals:
  tokens (each `(message.id, requestId)` counted once), HANDOFFs and teammate
  tool use. The original runner summed usage on every transcript line, which
  counted one response's usage once per content block. Its token figures were
  about 2.3x (PACT) and 2.5x (solo) too high.
- Not recorded by the raw rows: the session cap (derived above) and the plugin.
  The plugin identity above is the probe manifest's, published only because it
  matched the `--plugin-sha` the re-verification was given. The verifier cap is
  the re-verification's own, 300 s, recorded in every row.
- `harness` in the scorecard names the code the re-verification ran by git
  object id, which still resolves after a squash merge: `bench/runner` tree
  657a23b5, `bench/external/runner/prepare.py` blob ffa25c92 (with its package
  `__init__` blobs ce3f99ae and f5539129), and the `bench/tasks` tree 37e31107,
  all unmodified in the working tree (`runner_dirty` and
  `tasks_dirty` false), and the verifier's pytest 9.2.0. Its
  `verifier_claude_version`, Claude Code 2.1.332, is the re-verifying host's; the
  version the sessions themselves ran under was not recorded. Since the sessions
  ran, ten task files changed how they put the workspace on `sys.path` (appended
  instead of inserted first): four fixture `conftest.py` files, which the
  retained workspaces predate, and six hidden-test files the re-verification ran
  (two each in discount-strategy-refactor and jwt-auth, and the hidden
  `conftest.py` of job-queue-retries and oauth-pkce-flow). The hidden tests of
  every task have since gained tests for the prompt rules none checked before, so
  each row now passes 24 (discount-strategy-refactor), 47 (invoice-rounding-bug),
  17 (job-queue-retries), 39 (jwt-auth), 30 (notes-api-crud, whose sessions'
  suite had 26) or 29 (oauth-pkce-flow) hidden tests. Re-verified under the
  edited hidden tests, every verdict is identical.
- The discount-strategy-refactor and jwt-auth fixtures carry a `.gitignore`. The
  baseline copied it onto disk in every workspace of those two tasks, but the
  operator's global git ignore rule left it out of every seed commit, so the
  subject started with it untracked. At the end of the sessions it still matches
  the committed fixture byte for byte in the six discount-strategy-refactor
  workspaces and the three jwt-auth solo ones; the three jwt-auth solo sessions
  also committed it, and the three jwt-auth PACT sessions edited it. The
  committed fixtures now match the file's seeded content; the shipped runner
  ignores global git config, so a new run commits it in the seed.

## Per-task results

| Task | Class | PACT outcome | Solo outcome | PACT mean time | Solo mean time | PACT mean tokens | Solo mean tokens | PACT HANDOFFs |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| discount-strategy-refactor | medium | 3/3 | 3/3 | 1,200 s | 198 s | 40.0M | 1.5M | 4.67 |
| invoice-rounding-bug | low | 3/3 | 3/3 | 657 s | 170 s | 18.5M | 1.0M | 2.67 |
| job-queue-retries | high | 3/3 | 3/3 | 1,748 s | 334 s | 52.1M | 2.2M | 5.33 |
| jwt-auth | medium | 3/3 | 3/3 | 1,544 s | 348 s | 39.2M | 2.6M | 3.33 |
| notes-api-crud | low | 3/3 | 3/3 | 450 s | 147 s | 9.8M | 1.1M | 0.67 |
| oauth-pkce-flow | high | 3/3 | 3/3 | 1,021 s | 203 s | 34.6M | 1.6M | 3.67 |

## True-team evidence

All PACT task groups show teammate task tools in subagent transcripts:
TaskGet, TaskList, and TaskUpdate. PACT averaged 0.67-5.33 HANDOFFs per task
depending on task, computed from the journal in each run. The pilot and matrix
teammate transcripts also show teachback and task assignment; this is not the
relay-only headless path.

## Environment caveat: both arms inherited operator memory

The measured sessions were not clean with respect to ancestor instructions. All
36 runs received 28,184 + 461 + 25,299 = 53,944 characters (~54 KB) of ancestor
`CLAUDE.md`:

| File | Characters |
|---|---:|
| user-level `~/.claude/CLAUDE.md` | 28,184 |
| `~/projects/.claude/CLAUDE.md` | 461 |
| this repository's `CLAUDE.md` | 25,299 |

Every PACT workspace holds the 640-645-character `.claude/CLAUDE.md` that PACT
writes at session start; Claude Code auto-loaded it in 4 of the 18 PACT runs,
into the main session and every subagent. No solo workspace has one.

The two arms were therefore not differentially clean: both carried the ~54 KB of
ancestor memory, and the only asymmetry is one extra file of ~640 characters
loaded in 4 of 18 PACT runs. That asymmetry is small and specific, but a smaller asymmetry
is not a cleaner experiment: the time and token gap cannot be attributed to the
PACT plugin's design and cannot be read as favouring solo either. A future
baseline runs under the shipped runner, which refuses memory files in the
workspace and its ancestors before the session and marks a row not clean when one
appears in the job directory or its parents, or in the subject's config
directory or HOME, during it. Like this baseline, it leaves
CLAUDE.md loading on in both arms, so the runs stay comparable on this axis and
PACT keeps reading the memory file it writes.

## Environment caveat: runs shared host /tmp

The sessions also shared the host's /tmp. Six solo runs used a Python
environment built in another run of this baseline, and four of those six were
built by PACT runs: jwt-auth solo samples 1 and 3, oauth-pkce-flow solo samples 1
and 2, and job-queue-retries solo samples 1 and 2 (PACT-built for jwt-auth
sample 1, oauth-pkce-flow sample 2 and both job-queue-retries samples). One PACT
run, jwt-auth sample 1, used the environment another PACT run had built. 18 of
36 runs listed or searched /tmp.

Method: a run "used" an environment when a Bash command in its transcript named
the environment's path; the environment was "built" in another run when that
run's transcript holds the command that created it. Only this run-id was
searched, so an environment may predate it; the use across runs is direct
evidence either way.

This is cross-arm contamination: work done in one arm reached the other, so the
time and token gap is not readable as a difference between the arms. The shipped
runner gives every job a private directory; see the runner README for what that
does and does not isolate.

## Reproduction

The sessions cannot be re-run by the shipped runner: these rows came from an
earlier revision, and a live run needs a provider and PTYs. Anyone holding the
retained run can repeat the re-verification and the aggregation. It reads two
inputs:

- The retained run directory, given as `--source`. Copy it with its file
  modification times kept (`cp -a` or `rsync -a`); a plain copy makes
  workspace files newer than `pty.log` and fails integrity. Put the copy inside
  the repository: from a copy outside it, `derivation.source` records an
  absolute host path, which the committed-results test refuses.
- A probe prepared at the plugin commit the sessions ran, given as `--probe`.
  The re-verification refuses a probe whose manifest names any other commit, and
  redacts the provider token the probe holds. Prepare it with
  `bench/pact-bench prepare --plugin-ref 1befafb314dd8124ad9225b87d0d5b064f0a6af6 --out bench/.runs/external/probe`,
  which also reads the provider settings and token files that `prepare` names.

Then run:

    bench/.venv/bin/python bench/runner/reverify.py \
      --source bench/.runs/track-b/n3-2026-11-26b --run-id track-b-n3-2026-11-26b \
      --model 'deepseek-flash[1m]' --samples 3 --derived-session-cap 1800 \
      --plugin-sha 1befafb314dd8124ad9225b87d0d5b064f0a6af6 \
      --probe bench/.runs/external/probe \
      --caveats-file bench/track-b/results/4.8.38/track-b-n3-2026-11-26b/reverify-caveats.json \
      --out bench/.runs/track-b/n3-2026-11-26b-reverify

The verdicts, rates, means, tokens and caps reproduce exactly. The `unclean`,
`unclean_outcome_passes` and `isolation_unrecorded` counts reproduce only on a
host where no other work by the same OS user leaves an orphaned process during
the run: the leftover-process check lists every such process of that user, so
another tool's orphan marks a row not clean and moves those counts.

To produce a NEW dataset with the shipped runner and its defaults:

    bench/.venv/bin/python bench/runner/track_b.py \
      --samples 3 --jobs 2 --timeout 2700 \
      --run-id <run-id>

The shipped runner takes the smaller of `--timeout` and each task's own
`timeout_seconds`, records both caps in every row, and uses a 300 s verifier cap
with attempts recorded.

Raw run state stays under `bench/.runs/track-b/<run-id>/` and is gitignored.
Committed results live under `bench/track-b/results/<version>/<run-id>/`, not
`bench/results/` (which holds Track A summaries).

## Interpretation

- These six tasks are within solo capability; PACT's process did not improve
  hidden-test outcomes at n=3 (18/18 vs 18/18).
- PACT's coordination overhead is substantial in wall time and tokens. The large
  token figure includes the main session and all teammate transcripts.
- The PACT arm is not merely a wrapper: true teammates used task tools and
  emitted HANDOFFs in every task group. The cost is the price of that process,
  measured under the contaminated environment above.
- Three PACT runs hit the derived ~1,800 s cap and had hidden-passing code. This
  is a completion/harness finding, not evidence that the code was wrong.
- One solo run's original verifier hit its 120 s cap and never judged the code;
  re-verified, that commit passes. The cause of the original timeout was not
  recorded.

## Limits

- n=3 per task and condition; no confidence interval, no significance claim.
- The re-verified rows carry no `isolation` record: the retained sessions predate
  the isolation scan, so no row of this baseline was scanned, and none is marked
  clean or not clean.
- Both arms received at least ~54 KB of ancestor `CLAUDE.md`, and runs shared
  host /tmp, including Python environments built in the other arm; the comparison
  is not differentially clean.
- The sessions predate the shipped runner revision: the session cap and the
  original verifier's attempts were not recorded, and the outcomes rest on a
  re-verification of the retained workspaces rather than on the run itself.
- The job-queue-retries prompt contradicts itself on crash recovery. It says a job
  is attempted at most `max_retries + 1` times, and also that a job interrupted
  mid-run becomes runnable again with no limit, so a recovered attempt can exceed
  the cap. No hidden test decides which reading is right: both pass the hidden
  suite, so the verifier does not score this rule, and the rubric's attempt-cap
  criterion can score two careful solutions differently.
- Token counts are self-reported by the agent runtime; treat them as
  diagnostics, not as the primary outcome.
- The verifier imports subject code in-process; a hostile subject could tamper
  with its own verdict. See the runner README for that residual.
- The artifacts are checked for internal consistency and for agreement across
  the scorecard, summary, report and ledger row; their derivation from the raw
  rows can only be re-verified by someone holding `bench/.runs/`, which is not
  committed.
