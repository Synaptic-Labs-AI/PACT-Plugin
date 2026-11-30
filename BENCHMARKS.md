# PACT benchmarks

Append-only tracking for external PACT evaluations. Each row is matched to
a committed summary under bench/results/<version>/<run-id>/ by version and plugin
SHA, so the file holds one row per version and SHA. Track A summaries are
assembled by hand from the raw runs and bench/tests/test_results.py checks each
row against its summary; Track B aggregates are written by bench/runner (a live
run by track_b.py, the 4.8.38 baseline by reverify.py from its retained rows) and
bench/tests/test_track_b_results.py checks those artifacts and their row. These are model-specific diagnostics, not certification or merge gates.

| Version | Plugin SHA | Date | P1 internal suite | Track A native eval | PluginEval selected | Orchestration smoke | Spawn tokens | Track B |
|---|---|---|---|---|---|---|---|---|
| 4.8.38 | 1befafb3 | 2026-11-25 | green | blocked: sandbox confinement; bridge path fixed | pact-agent-teams 49.65; pact-handoff-harvest 54.44; pact-memory 74.50 | pass: exit 0, 3/3 HANDOFFs valid | median 69,359 (n=2) | 6 tasks validated out of tree; fixtures in a follow-up PR; not executed |

Track B n=3 outcome results are tracked separately in bench/track-b/BENCHMARKS.md;
the row above records the original Track A baseline only.

## Reading the row

- P1 is the internal suite at the evaluated SHA, from CI evidence.
- The eval Bash bridge path-length bug is fixed at the harness level, but
  native eval remains blocked for shell-dependent PACT cases by sandbox
  confinement. No native score is claimed.
- PluginEval scores are experimental and Anthropic-labeled. Token counts are
  real; USD is not DeepSeek billing.
- Track B is the outcome benchmark. The row's Track B cell records the state
  when the row was written: the six tasks had been validated out of tree and
  Track B had not run, so the row makes no coding-outcome claim. The task
  fixtures are now committed under bench/tasks/, so their validation is
  reproducible from the tree. A separate n=3 PACT-vs-solo matrix is recorded in
  bench/track-b/BENCHMARKS.md; it is not differentially clean (see its report).
- Spawn tokens are first-request subagent usage, n=2; not a statistical result.
  Where those runs were started is not recorded, so they may include project
  CLAUDE.md text (see the report's caveats).

## Run

See bench/README.md and bench/external/README.md. Raw runs stay under
bench/.runs/ and are gitignored.
