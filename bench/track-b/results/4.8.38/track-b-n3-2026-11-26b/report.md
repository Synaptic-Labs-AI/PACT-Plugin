# PACT Track B — n=3 interactive PTY matrix

Run: track-b-n3-2026-11-26b
Plugin: PACT 4.8.38 at 1befafb3 (tree e668fbf5)
Model: deepseek-flash[1m]
Samples: 3 per task and condition (36 sessions)
Mode: real interactive Claude Code in a PTY; PACT arm used the PACT plugin and
PACT:pact-orchestrator; solo arm used no plugin. Completion was detected with an
absolute sentinel; hidden tests were run only after the agent exited.

## Superseded figures

This report replaces the first version committed with the 4.8.38 baseline. That
version published solo 18/18 and said both arms passed every hidden-test
outcome. Those figures are withdrawn: one solo run's recorded pass has no
retained evidence (see "The excluded pass"), and the committed aggregates had
been hand-normalized rather than produced from the retained rows. Every number
here is re-derived from the raw row file, and the scorecard records how.

## Headline

PACT passed 18/18 hidden-test outcomes; solo passed 17/18. At n=3 that is one
failure in eighteen, not outcome separation.

| Metric | PACT | Solo |
|---|---:|---:|
| Hidden-test outcomes | 18/18 | 17/18 |
| Sentinel/exit completion | 15/18 | 18/18 |
| Mean wall time | 1,103 s | 233 s |
| Mean tokens (main + subagents) | 74.1M | 4.2M |
| Timeouts | 3 | 0 |

PACT was about 4.7x slower and 17.6x more token-heavy. Three PACT runs hit the
session cap and still passed the hidden tests; their elapsed times (1,812.9,
1,811.7 and 1,811.0 s) are the evidence for a cap near 1,800 s. Because the cap
censored those runs, their wall times and token counts are lower bounds, and the
completion rate is a lower bound on what those sessions would have finished.

The cap is derived, not recorded: no raw row carries a session-cap field. The
task configs allow 1,200 s (invoice-rounding-bug), 1,500 s (notes-api-crud),
2,100 s (jwt-auth and discount-strategy-refactor) and 2,700 s
(job-queue-retries and oauth-pkce-flow); four of the six allow more than
1,800 s, so the published completion rate is shorter-capped than those configs
permit.

## The excluded pass

One solo row is not published as a pass: job-queue-retries, sample 3.

- The authoritative raw row (`results.jsonl`) records `status: hidden_fail`,
  `hidden.rc: null`, `hidden.passed: false`, and an output tail of
  `TimeoutExpired: Command '['<venv>/bin/python', '-m', 'pytest', '-q', 'hidden_tests']' timed out after 120 seconds`
  (the absolute venv path is elided here; the retained row carries it).
- The per-run `run.json` in the same retained directory disagrees with that row:
  it says `hidden.passed: true`, `hidden.rc: 0`, `hidden.rerun: true`, and adds a
  hand-typed `rerun_output_tail` of `12 passed in 7.69s after 120s verifier
  timeout under load`. That file's modification time is 47 minutes after the
  run's `pty.log`.
- No second-attempt evidence is retained: no rc, JUnit report, command or
  timestamp for a rerun exists in the run directory. A pass with no retained
  evidence is not published.

Disposition: the row counts as a hidden failure, so solo is 17/18. It is named
in `scorecard.json` under `derivation.excluded_runs` with the same evidence.

## Provenance: what "re-derived" means

- Source: `bench/.runs/track-b/n3-2026-11-26b/results.jsonl`, 36 rows. All 36
  rows were compared field-for-field against their per-run `run.json`; exactly
  one disagrees, the row above, and the other 35 agree field-for-field. That
  `run.json`'s modification time is 47 minutes after its `pty.log`.
- The raw rows were produced by an earlier runner revision than the one in this
  tree: the verifier cap was 120 s (the shipped runner now uses 300 s), the rows
  carry no `attempts` or `attempt_records` field, and no row records a session
  cap. The aggregates are therefore re-derived from the retained rows, not
  reproduced by this code.
- Fields normalised to the fixed runner's definitions: `outcome_pass =
  hidden.passed`, `completed = sentinel`, `verifier_timeout_seconds = 120`.
- Both caps are recorded in the artifacts: the verifier cap is 120 s, evidenced
  by the retained timeout text; the session cap is not recorded and is stated as
  derived (~1,800 s) everywhere it appears.

## Per-task results

| Task | Class | PACT outcome | Solo outcome | PACT mean time | Solo mean time | PACT mean tokens | Solo mean tokens | PACT HANDOFFs |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| discount-strategy-refactor | medium | 3/3 | 3/3 | 1,200 s | 198 s | 93.8M | 3.9M | 4.67 |
| invoice-rounding-bug | low | 3/3 | 3/3 | 657 s | 170 s | 43.7M | 2.6M | 2.67 |
| job-queue-retries | high | 3/3 | 2/3 | 1,748 s | 334 s | 116.4M | 5.3M | 5.33 |
| jwt-auth | medium | 3/3 | 3/3 | 1,544 s | 348 s | 87.1M | 6.7M | 3.33 |
| notes-api-crud | low | 3/3 | 3/3 | 450 s | 147 s | 22.6M | 2.6M | 0.67 |
| oauth-pkce-flow | high | 3/3 | 3/3 | 1,021 s | 203 s | 81.1M | 4.0M | 3.67 |

## True-team evidence

All PACT task groups show teammate task tools in subagent transcripts:
TaskGet, TaskList, and TaskUpdate. PACT averaged 0.67-5.33 HANDOFFs per task
depending on task, computed from the journal in each run. The pilot and matrix
teammate transcripts also show teachback and task assignment; this is not the
relay-only headless path.

## Environment caveat: both arms inherited operator memory

The measured sessions were not clean with respect to ancestor instructions. Each
arm's first request carried the same three `CLAUDE.md` files:

| File | Characters |
|---|---:|
| user-level `~/.claude/CLAUDE.md` | 28,184 |
| `~/projects/.claude/CLAUDE.md` | 461 |
| this repository's `CLAUDE.md` | 25,299-31,810 |

That is at least 53,944 characters (~54 KB) per session. The repository file's
size varies across runs (25,299-31,810 characters). The PACT arm additionally
received a workspace `.claude/CLAUDE.md` of 2,288-4,927 characters, written by
the plugin's own session start.

The two arms were therefore not differentially clean: both inherited the same
three ancestor files (53,944-60,455 characters in total across runs), and the
asymmetry ran toward MORE injected text for PACT. The time and token gap in this
report therefore cannot be attributed to the PACT plugin's design, and cannot be
read as favouring solo either. A future baseline must run under the shipped runner, which
sets `CLAUDE_CODE_DISABLE_CLAUDE_MDS=1` and refuses a workspace with a memory
file above it.

## Reproduction

This report cannot be reproduced by running the shipped runner: these rows came
from an earlier revision, and a live run needs a provider and PTYs. What can be
checked is the derivation from the retained rows.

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
  hidden-test outcomes at n=3 (18/18 vs 17/18 is not separation).
- PACT's coordination overhead is substantial in wall time and tokens. The large
  token figure includes the main session and all teammate transcripts.
- The PACT arm is not merely a wrapper: true teammates used task tools and
  emitted HANDOFFs in every task group. The cost is the price of that process,
  measured under the contaminated environment above.
- Three PACT runs hit the derived ~1,800 s cap and had hidden-passing code. This
  is a completion/harness finding, not evidence that the code was wrong.
- One solo run's verifier hit its 120 s cap under load; without a retained
  second attempt the run stays a failure in this artifact.

## Limits

- n=3 per task and condition; no confidence interval, no significance claim.
- Both arms received at least ~54 KB of ancestor `CLAUDE.md`; the comparison is
  not differentially clean.
- The raw rows predate the shipped runner revision, so their caps and attempt
  records are weaker than a new run's.
- Token counts are self-reported by the agent runtime; treat them as
  diagnostics, not as the primary outcome.
- The verifier imports subject code in-process; a hostile subject could tamper
  with its own verdict. See the runner README for that residual.
- The artifacts are checked for internal consistency and for agreement across
  the scorecard, summary, report and ledger row; their derivation from the raw
  rows can only be re-verified by someone holding `bench/.runs/`, which is not
  committed.
