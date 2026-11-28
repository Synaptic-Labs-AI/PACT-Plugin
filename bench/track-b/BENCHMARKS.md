# Track B benchmarks

Append-only outcome results. Track B is separate from the Track A harness
ledger in the repository root; these are interactive PTY PACT-vs-solo runs, not
Track A diagnostics.

| Version | Plugin SHA | Date | Mode | Samples | PACT outcome | Solo outcome | PACT mean | Solo mean | PACT tokens | Solo tokens |
|---|---|---|---|---|---|---|---|---|---|---|
| 4.8.38 | 1befafb3 | 2026-11-26 | interactive PTY | 3 | 18/18 | 18/18 | 1,103 s | 233 s | 74.1M | 4.2M |

Full report: bench/track-b/results/4.8.38/track-b-n3-2026-11-26b/report.md.
PACT completion was 15/18; three runs hit the 1,800 s cap but hidden-passed.
No statistical superiority claim is made at n=3.
