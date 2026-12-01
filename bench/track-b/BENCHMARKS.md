# Track B benchmarks

Append-only outcome results. Track B is separate from the Track A harness
ledger in the repository root; these are interactive PTY PACT-vs-solo runs, not
Track A diagnostics.

| Version | Plugin SHA | Date | Mode | Samples | PACT outcome | Solo outcome | PACT mean | Solo mean | PACT tokens | Solo tokens |
|---|---|---|---|---|---|---|---|---|---|---|
| 4.8.38 | 1befafb3 | 2026-11-26 | interactive PTY | 3 | 18/18 | 18/18 | 1,103 s | 233 s | 32.4M | 1.7M |

Full report: bench/track-b/results/4.8.38/track-b-n3-2026-11-26b/report.md.

Outcomes come from re-verifying all 36 retained workspaces under the shipped
verifier (bench/runner/reverify.py), after each passed integrity checks. The
original scorer was an earlier runner revision that scored on exit code alone
with a 120 s verifier cap; one verdict changed under re-verification
(job-queue-retries, solo, sample 3), and the scorecard lists it under
`derivation.changed_verdicts`. Token counts are recomputed from the retained
transcripts, counting each API response once.

PACT completion was 15/18; three runs hit the session cap but hidden-passed.
The cap is not recorded in the raw rows and is derived at about 1,800 s from
their elapsed times. The shipped runner would cap those runs at their tasks'
own 2,100 s (jwt-auth) and 2,700 s (job-queue-retries), so 15/18 is not
reproducible like-for-like with its defaults. The mean times are the
elapsed_seconds the earlier runner recorded, copied unchanged; the span it
timed was not recorded, and the three capped runs make PACT's mean time and
tokens lower bounds.

The comparison is not differentially clean. All 36 runs received 53,944
characters (~54 KB) of ancestor CLAUDE.md. Every PACT workspace holds the
640-645-character .claude/CLAUDE.md that PACT writes, and 4 of 18 PACT runs
auto-loaded it; no solo workspace has one. Runs also shared host /tmp: six
solo runs used Python environments built in other runs, four of them by PACT
runs. The time and token gap cannot be attributed to the plugin and cannot be
read as favouring solo either. See the report.

No statistical superiority claim is made at n=3.
