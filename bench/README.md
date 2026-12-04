# PACT evaluation harness

Operational docs for the external PACT evaluation. This directory is dev-only:
it is outside pact-plugin/, is not shipped to plugin users, and does not change
plugin runtime behavior.

## Layout

- external/ - native claude plugin eval cases, PluginEval skill selection,
  eval-bench prompts, and the isolated prepare/run wrapper.
- tests/ - hermetic harness tests: external tools are replaced by fakes, so
  they make no model or provider calls. Run them with
  `bench/.venv/bin/python -m pytest -q bench/tests` and the CI lint with
  `ruff check --select F401,F821 --target-version py312 bench/ bench/pact-bench`.
- results/ - committed Track A per-run summaries, assembled by hand from the raw
  runs under .runs/; tests/test_results.py checks them against BENCHMARKS.md.
- track-b/ - committed Track B outcome results under
  track-b/results/<version>/<run-id>/, written by runner/ (the 4.8.38 baseline
  re-derived from its retained raw rows by runner/reverify.py);
  tests/test_track_b_results.py checks each scorecard, summary, report and the
  track-b/BENCHMARKS.md row.
- runner/ - the Track B PTY runner, which discovers tasks/, drives the PACT and
  solo sessions and writes scorecard.json and summary.json; see runner/README.md.
- plans/ - track-b.json, which documents the Track B run and mirrors the runner's
  defaults. The runner does not read it; the shipped defaults live in the
  runner's command-line parser, and bench/tests/test_plans.py keeps the two equal.
- .runs/ - gitignored scratch homes, configs, plugin copies, transcripts, and
  the retained raw Track B rows.
- tasks/ - the six Track B task fixtures, their specs and the validator; see
  tasks/README.md.

## Provider setup

The harness copies keys from the env block of ~/.claude-deepseek/settings.json
into a scratch config only when the name has an allowed prefix (ANTHROPIC_,
CLAUDE_CODE_, DISABLE_, ENABLE_, MAX_, MCP_) or is one of four named timeouts
and limits (API_TIMEOUT_MS and three BASH_* keys), is not credential-shaped
(TOKEN, KEY, SECRET, PASSWORD, HEADER, CREDENTIAL, AUTH, BEARER or COOKIE,
except token-count tuning keys matching ^(CLAUDE_CODE_)?MAX_[A-Z0-9_]*TOKENS$
with a whole-number value), is not a live
session id, does not point at live host state (for example *_DIR, *_PATH or a
PROXY or SHELL name), and the value is a string, number or boolean that is not
a host path and has no URL userinfo or credential-shaped URL query parameter; manifest.json lists the dropped key names
in settings.dropped_env_keys. It points
CLAUDE_CONFIG_DIR at the scratch directory. It keeps the live teammateMode
(in-process), sets permissions.additionalDirectories to the scratch teams,
tasks and pact-sessions directories only, and does not copy live
enabledPlugins or the PACT orchestrator agent setting.

The child process gets PATH, LANG, TERM and LC_* from the live environment and
nothing else, then the scratch settings env, then:

- ANTHROPIC_BASE_URL=https://api.deepseek.com/anthropic
- ANTHROPIC_AUTH_TOKEN from ~/.claude-keys/deepseek
- scratch HOME, TMPDIR and CLAUDE_CONFIG_DIR

prepare writes ANTHROPIC_BASE_URL (--base-url) and the model (--model) into the
scratch settings env, so the settings and the child agree; native-eval takes no
--model and uses the prepared model. The harness itself writes the token to no
file, and the manifest, prepare's stdout and its error messages carry no child output or
child-reported string, but files
that hold child output (provider-check.json, kept transcripts) can contain it: keep --out under bench/.runs/,
which is gitignored. prepare warns when --out is inside the repository but
outside bench/.runs/.

The harness starts each claude child (prepare --verify, native-eval) from a
fresh directory under --temp-root (default /tmp). Its real path must be outside
the repository with no CLAUDE.md, CLAUDE.local.md, .claude/CLAUDE.md,
.claude/settings.json, .claude/settings.local.json or non-empty .claude/rules
directory in it or any parent. Sessions that claude plugin eval starts in its own scaffolds choose
their own directories.

## Inspect-only first step

    bench/bootstrap.sh
    bench/.venv/bin/python bench/pact-bench prepare --out bench/.runs/external/probe --verify

Run pact-bench with the bench venv: native-eval needs its PyYAML.

That checks its inputs before writing anything, copies the current pact-plugin/
(tracked and untracked-not-ignored files, without tests/ and caches at any
depth), creates the scratch config, and runs a trivial headless provider check. Inspect
bench/.runs/external/probe/manifest.json and provider-check.json.

## Native eval and external tools

See bench/external/README.md for the coverage map, case inventory, PluginEval
commands, eval-bench prompts, and the current tool caveats.

## Result schema (pact-bench/result/1)

A committed result is bench/results/<plugin version>/<run id>/summary.json with
a report.md beside it, both written by hand from the raw runs. The summary is a
JSON object with:

- schema: "pact-bench/result/1".
- run_id: the directory name; created_at: ISO-8601 UTC.
- assembly: how the file was produced (by hand, from which raw runs).
- plugin: name, version (the parent directory name), sha, tree_sha, source,
  dirty_paths.
- p1: the internal suite at that SHA: status and the check runs it came from.
- environment: model, judge model, provider URL, tool versions and pins.
- track_a: one object per external check (native_eval, plugin_eval,
  eval_bench, evolve, token_snapshot, orchestration_smoke); each has a status
  except token_snapshot, which carries its samples and median.
- track_b: status, and the tasks when there are any.
- limitations: what the run does not show.

Optional keys: coverage_map (the map version the run used), recommendations
and review.

bench/tests/test_results.py requires these keys and checks that the
BENCHMARKS.md row and report.md carry the summary's numbers: SHA, run id, date,
P1 status, the native-eval blocked/pass verdict, the PluginEval status and
composites, the spawn-token median and the smoke result; it checks the Track B column only when track_b.status is
"authored_out_of_tree". It also checks the probe case rows, Track B task rows,
the tree SHA, the token min/max, the whole-plugin composite and the smoke
counts in report.md, and scans BENCHMARKS.md and every file under bench/results
for token shapes (sk-, eyJ, gh*_, Bearer) and /home or /Users paths.

## Track B result schema

A committed Track B run is
bench/track-b/results/<plugin version>/<run id>/ holding scorecard.json
(`pact-bench/track-b-scorecard/1`), summary.json
(`pact-bench/track-b-result/1`) and report.md. The producer is
bench/runner/track_b.py; its aggregation functions build both JSON files.
summary.json carries a relative `scorecard` pointer to its sibling
scorecard.json, and the validator resolves that pointer, so a reader of the
summary alone can reach the derived facts. A re-derived SCORECARD keeps that
shape and adds a `derivation` block naming the retained raw source, the fields
normalised to the producer's definitions, the verifier and session caps, the
integrity checks of a re-verification, and every row whose verdict changed from
the original scorer's (`changed_verdicts`); a live run's scorecard has no derivation
block, and the validator checks derivation keys only when the block is present.
A live run's scorecard and summary must carry `harness` (repository HEAD,
dirty flags for the runner's code and `bench/tasks`, the `bench/tasks` tree, the
git object id of every runner path (`runner_objects`), the Claude Code version and
the verifier's pytest version); the validator requires it when there is no derivation
block. The tree and object ids are what identifies the code after a squash merge,
which discards the branch commit `repo_head` names.
`scorecard.json` and `summary.json` share `run_id`, `overall`, `rows`,
`timeouts` and `verifier_reruns`; the run id is the directory name and the
parent directory is the plugin version. The summary's `derived_from` is null for a
live run and names a re-derivation's `method` and `source`, so the summary alone
says which kind it is; it also repeats the scorecard's `harness_rows` and
`plugin_rows`.

`bench/tests/test_track_b_results.py` checks those invariants, checks that each
aggregate row is consistent with its own counts, that the report and
bench/track-b/BENCHMARKS.md carry the committed numbers, and scans the Track B
artifacts for token shapes and host paths.

## Limits

- Native eval and PluginEval are external behavior/quality diagnostics; they do
  not measure coding outcomes. Track B is the outcome benchmark.
- PluginEval labels its models with Anthropic names and reports list-price USD
  over a DeepSeek connection; use token counts, not USD, and treat judge scores
  as experimental.
- The PACT internal suite remains the first line of defense. Track A cases are
  chosen only for external gaps recorded in the coverage map.
