# Track B benchmarks

Append-only outcome results. Track B is separate from the Track A harness
ledger in the repository root; these are interactive PTY PACT-vs-solo runs, not
Track A diagnostics.

| Version | Plugin SHA | Date | Mode | Samples | PACT outcome | Solo outcome | PACT mean | Solo mean | PACT tokens | Solo tokens |
|---|---|---|---|---|---|---|---|---|---|---|
| 4.8.38 | 1befafb3 | 2026-11-26 | interactive PTY | 3 | 18/18 | 17/18 | 1,103 s | 233 s | 74.1M | 4.2M |

Full report: bench/track-b/results/4.8.38/track-b-n3-2026-11-26b/report.md.

Correction: this row first published solo 18/18. It is now 17/18 because one
solo run (job-queue-retries, sample 3) is a hidden failure in the retained raw
row; a later pass claim for it has no retained rc, report, command or
timestamp. The scorecard names the row under `derivation.excluded_runs`.

PACT completion was 15/18; three runs hit the session cap but hidden-passed.
The cap is not recorded in the raw rows and is derived at about 1,800 s from
their elapsed times. The verifier cap was 120 s. The rows came from an earlier
runner revision than this tree, so the aggregates are re-derived from the
retained rows, not reproduced by the shipped code.

All 36 runs received 28,184 + 461 + 25,299 = 53,944 characters (~54 KB) of
ancestor CLAUDE.md. 4 of 18 PACT runs received a further 640-645-character
workspace .claude/CLAUDE.md; no solo run did. Both arms carried the ~54 KB and
were never differentially clean, so the time and token gap cannot be attributed
to the plugin and cannot be read as favouring solo either. See the report.

No statistical superiority claim is made at n=3.
