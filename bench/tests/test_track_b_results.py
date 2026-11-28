"""Committed Track B results must match their schema, their raw-derived counts,
their report and the Track B BENCHMARKS.md row.

The raw rows under bench/.runs/ are gitignored. These artifacts are checked for
internal consistency and for agreement across the scorecard, summary, report and
the ledger row; their derivation from the raw rows can only be re-verified by
someone holding bench/.runs, which is not committed. This test cannot and does
not re-derive them.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TRACK_B = ROOT / "bench" / "track-b"
RESULTS = TRACK_B / "results"
BENCHMARKS = TRACK_B / "BENCHMARKS.md"

SCORECARD_KEYS = (
    "schema",
    "run_id",
    "plugin_version",
    "plugin_sha",
    "model",
    "samples",
    "n_runs",
    "tasks",
    "conditions",
    "requested",
    "session_timeout_seconds",
    "verifier_timeout_seconds",
    "status_counts",
    "overall",
    "rows",
    "timeouts",
    "verifier_reruns",
    "caveats",
)
SUMMARY_KEYS = (
    "schema",
    "run_id",
    "scorecard",
    "plugin_version",
    "plugin_sha",
    "model",
    "samples",
    "n_runs",
    "overall",
    "rows",
    "timeouts",
    "verifier_reruns",
    "caveats",
)
DERIVATION_KEYS = (
    "source",
    "producer",
    "raw_runner_revision",
    "fields_normalised_to_the_fixed_runner",
    "caps",
    "excluded_runs",
)


def _runs() -> list[Path]:
    return sorted({path.parent for path in RESULTS.glob("*/*/scorecard.json")})


def _scorecard(run: Path) -> dict:
    return json.loads((run / "scorecard.json").read_text(encoding="utf-8"))


def _summary(run: Path) -> dict:
    return json.loads((run / "summary.json").read_text(encoding="utf-8"))


def _benchmarks_rows() -> list[dict[str, str]]:
    lines = [line for line in BENCHMARKS.read_text(encoding="utf-8").splitlines() if line.startswith("|")]
    assert len(lines) >= 3, "Track B BENCHMARKS.md has no results row"
    header = [cell.strip() for cell in lines[0].strip("|").split("|")]
    rows = []
    for line in lines[2:]:
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        assert len(cells) == len(header), f"malformed BENCHMARKS.md row: {line}"
        rows.append(dict(zip(header, cells)))
    return rows


def _by_task_condition(rows: list[dict]) -> dict[tuple[str, str], dict]:
    return {(row["task"], row["condition"]): row for row in rows}


def check_run_shape(run: Path) -> None:
    """The per-run shape contract, callable on a synthetic run directory so each arm can fail."""
    scorecard = _scorecard(run)
    summary = _summary(run)
    assert (run / "report.md").is_file(), f"{run}: no report.md"
    assert not [key for key in SCORECARD_KEYS if key not in scorecard], f"{run}: missing scorecard keys"
    assert not [key for key in SUMMARY_KEYS if key not in summary], f"{run}: missing summary keys"
    assert scorecard["schema"] == "pact-bench/track-b-scorecard/1"
    assert summary["schema"] == "pact-bench/track-b-result/1"
    assert scorecard["run_id"] == summary["run_id"] == run.name
    assert run.parent.name == scorecard["plugin_version"] == summary["plugin_version"]
    assert scorecard["plugin_sha"].startswith(summary["plugin_sha"])
    assert isinstance(scorecard["session_timeout_seconds"], list)
    # The pointer must RESOLVE, not merely be present: a string nobody follows still strands
    # the reader. It must be relative and name a committed sibling inside the run directory.
    pointer = summary["scorecard"]
    assert isinstance(pointer, str) and not Path(pointer).is_absolute(), f"{run}: pointer must be relative"
    target = (run / pointer).resolve()
    assert target.parent == run.resolve(), f"{run}: pointer must name a sibling, got {pointer}"
    assert target.is_file(), f"{run}: summary points at a missing file: {pointer}"
    # Derivation is present only on a re-derived artifact; a live run has nothing to state.
    derivation = scorecard.get("derivation")
    if derivation is not None:
        assert "raw_runner_revision" in derivation, f"{run}: derivation without raw_runner_revision"
        assert not [key for key in DERIVATION_KEYS if key not in derivation], f"{run}: missing derivation keys"
        assert derivation["source"] and derivation["producer"] and derivation["raw_runner_revision"]
        # A cap that was not recorded must be stated as derived, never published as measured.
        # This holds for a future artifact that records both caps as much as for this one.
        for kind in ("verifier", "session"):
            cap = derivation["caps"][kind]
            if cap["recorded"] is False:
                assert cap.get("derived_seconds", 0) > 0, f"{run}: unrecorded {kind} cap must be derived"


def test_every_committed_run_has_the_expected_identity_and_files() -> None:
    runs = _runs()
    assert runs, "no committed Track B runs found"
    for run in runs:
        check_run_shape(run)


def _producer_scorecard() -> dict:
    """The shape track_b.py writes for a live run: no derivation block."""
    return {
        "schema": "pact-bench/track-b-scorecard/1",
        "run_id": "run-1",
        "plugin_version": "4.8.38",
        "plugin_sha": "abcdef1234567890",
        "model": "m",
        "samples": 1,
        "n_runs": 1,
        "tasks": ["t"],
        "conditions": ["pact"],
        "requested": {"samples": 1, "tasks": ["t"], "conditions": ["pact"]},
        "session_timeout_seconds": [1800],
        "verifier_timeout_seconds": 300,
        "status_counts": {"success": 1},
        "overall": [],
        "rows": [],
        "timeouts": [],
        "verifier_reruns": [],
        "caveats": [],
    }


def _producer_summary() -> dict:
    return {
        "schema": "pact-bench/track-b-result/1",
        "run_id": "run-1",
        "scorecard": "scorecard.json",
        "plugin_version": "4.8.38",
        "plugin_sha": "abcdef12",
        "model": "m",
        "samples": 1,
        "n_runs": 1,
        "overall": [],
        "rows": [],
        "timeouts": [],
        "verifier_reruns": [],
        "caveats": [],
    }


def _synthetic_run(root: Path, scorecard: dict | None = None, summary: dict | None = None) -> Path:
    run = root / "4.8.38" / "run-1"
    run.mkdir(parents=True)
    (run / "report.md").write_text("report\n", encoding="utf-8")
    (run / "scorecard.json").write_text(json.dumps(scorecard or _producer_scorecard()), encoding="utf-8")
    (run / "summary.json").write_text(json.dumps(summary or _producer_summary()), encoding="utf-8")
    return run


def test_producer_shaped_run_passes_the_shape_check(tmp_path: Path) -> None:
    # A live run has no derivation block; the conditional rule must not require one.
    check_run_shape(_synthetic_run(tmp_path))


def test_summary_pointer_must_resolve_to_a_sibling(tmp_path: Path) -> None:
    missing = _producer_summary()
    missing["scorecard"] = "missing.json"
    with pytest.raises(AssertionError):
        check_run_shape(_synthetic_run(tmp_path / "missing", summary=missing))

    # The target EXISTS but is outside the run directory, so only the sibling rule can fail.
    outside = _producer_summary()
    outside["scorecard"] = "../outside.json"
    run = _synthetic_run(tmp_path / "outside", summary=outside)
    (run.parent.parent / "outside.json").write_text("{}", encoding="utf-8")
    with pytest.raises(AssertionError, match="sibling"):
        check_run_shape(run)

    absolute = _producer_summary()
    absolute["scorecard"] = str(tmp_path / "absolute.json")
    with pytest.raises(AssertionError, match="relative"):
        check_run_shape(_synthetic_run(tmp_path / "absolute", summary=absolute))


def test_derivation_block_requires_its_keys(tmp_path: Path) -> None:
    scorecard = _producer_scorecard()
    scorecard["derivation"] = {"raw_runner_revision": "abc"}
    with pytest.raises(AssertionError):
        check_run_shape(_synthetic_run(tmp_path, scorecard=scorecard))


def test_unrecorded_cap_must_be_stated_as_derived(tmp_path: Path) -> None:
    scorecard = _producer_scorecard()
    scorecard["derivation"] = {
        "source": "bench/.runs/track-b/x/results.jsonl",
        "producer": "p",
        "raw_runner_revision": "abc",
        "fields_normalised_to_the_fixed_runner": [],
        "caps": {"verifier": {"recorded": True}, "session": {"recorded": False, "derived_seconds": 0}},
        "excluded_runs": [],
    }
    with pytest.raises(AssertionError, match="derived"):
        check_run_shape(_synthetic_run(tmp_path, scorecard=scorecard))
    # A future artifact that records both caps must also pass: the rule is honesty, not stasis.
    scorecard["derivation"]["caps"] = {"verifier": {"recorded": True}, "session": {"recorded": True}}
    check_run_shape(_synthetic_run(tmp_path / "recorded", scorecard=scorecard))


def test_aggregates_are_internally_consistent() -> None:
    for run in _runs():
        scorecard = _scorecard(run)
        rows = scorecard["rows"]
        assert rows, f"{run}: no aggregate rows"
        assert scorecard["n_runs"] == sum(row["n"] for row in rows)
        assert sum(scorecard["status_counts"].values()) == scorecard["n_runs"]
        assert len(scorecard["timeouts"]) == sum(row["timeouts"] for row in rows)
        for row in rows:
            assert 0 <= row["outcome_passes"] <= row["n"]
            assert 0 <= row["completed"] <= row["n"]
            assert 0 <= row["timeouts"] <= row["n"]
            assert row["outcome_pass_rate"] == row["outcome_passes"] / row["n"]
            assert row["completion_rate"] == row["completed"] / row["n"]
        for overall in scorecard["overall"]:
            condition_rows = [row for row in rows if row["condition"] == overall["condition"]]
            assert condition_rows, f"{run}: overall row with no task rows: {overall['condition']}"
            assert overall["n"] == sum(row["n"] for row in condition_rows)
            assert overall["outcome_passes"] == sum(row["outcome_passes"] for row in condition_rows)
            assert overall["completed"] == sum(row["completed"] for row in condition_rows)
            assert overall["timeouts"] == sum(row["timeouts"] for row in condition_rows)


def test_summary_matches_the_scorecard() -> None:
    for run in _runs():
        scorecard = _scorecard(run)
        summary = _summary(run)
        for key in ("overall", "rows", "timeouts", "verifier_reruns", "caveats"):
            assert summary[key] == scorecard[key], f"{run}: summary.{key} differs from the scorecard"


def check_excluded_runs(scorecard: dict) -> None:
    """An exclusion record is evidence for an OVERRIDE, not for an ordinary failure: a row
    below n is admissible as a plain hidden-test failure, which is exactly what a benchmark
    exists to measure. Every record that IS present must refer to a real row, not claim a
    success, carry a disposition and reconciliation, and leave the sample out of the passes."""
    derivation = scorecard.get("derivation")
    if derivation is None:
        return
    by_row = _by_task_condition(scorecard["rows"])
    for item in derivation["excluded_runs"]:
        row = by_row[(item["task"], item["condition"])]
        assert item["raw_status"] != "success", "an excluded run claims a raw success"
        assert item["raw_hidden"]["passed"] is False
        assert item.get("disposition"), "excluded run has no disposition"
        assert item.get("reconciliation"), "excluded run has no reconciliation record"
        # The excluded sample stays in the denominator and is not a pass.
        assert row["outcome_passes"] <= row["n"] - 1


def test_every_excluded_run_is_named_and_not_counted_as_a_pass() -> None:
    for run in _runs():
        check_excluded_runs(_scorecard(run))


def test_a_plainly_failing_row_needs_no_exclusion_record() -> None:
    scorecard = _producer_scorecard()
    scorecard["rows"] = [{"task": "t", "condition": "pact", "n": 2, "outcome_passes": 1}]
    check_excluded_runs(scorecard)
    scorecard["derivation"] = {"excluded_runs": []}
    check_excluded_runs(scorecard)


def test_an_exclusion_record_must_be_complete() -> None:
    scorecard = _producer_scorecard()
    scorecard["rows"] = [{"task": "t", "condition": "pact", "n": 2, "outcome_passes": 1}]
    scorecard["derivation"] = {
        "excluded_runs": [
            {"task": "t", "condition": "pact", "raw_status": "hidden_fail", "raw_hidden": {"passed": False}}
        ]
    }
    with pytest.raises(AssertionError, match="disposition"):
        check_excluded_runs(scorecard)


def test_benchmarks_row_matches_the_scorecard() -> None:
    rows = _benchmarks_rows()
    assert rows, "Track B BENCHMARKS.md has no rows"
    for run in _runs():
        scorecard = _scorecard(run)
        matches = [
            row
            for row in rows
            if row["Version"] == scorecard["plugin_version"]
            and scorecard["plugin_sha"].startswith(row["Plugin SHA"])
        ]
        assert len(matches) == 1, f"{run}: expected one BENCHMARKS.md row for its version and SHA"
        row = matches[0]
        overall = {item["condition"]: item for item in scorecard["overall"]}
        pact, solo = overall["pact"], overall["solo"]
        assert row["PACT outcome"] == f"{pact['outcome_passes']}/{pact['n']}"
        assert row["Solo outcome"] == f"{solo['outcome_passes']}/{solo['n']}"
        assert row["PACT mean"] == f"{pact['mean_elapsed_seconds']:,.0f} s"
        assert row["Solo mean"] == f"{solo['mean_elapsed_seconds']:,.0f} s"
        assert row["PACT tokens"] == f"{pact['mean_tokens'] / 1e6:.1f}M"
        assert row["Solo tokens"] == f"{solo['mean_tokens'] / 1e6:.1f}M"


def test_report_carries_the_committed_numbers() -> None:
    for run in _runs():
        scorecard = _scorecard(run)
        report = (run / "report.md").read_text(encoding="utf-8")
        overall = {item["condition"]: item for item in scorecard["overall"]}
        pact, solo = overall["pact"], overall["solo"]
        assert f"Run: {scorecard['run_id']}" in report
        assert f"Plugin: PACT {scorecard['plugin_version']} at {scorecard['plugin_sha'][:8]}" in report
        assert (
            f"| Hidden-test outcomes | {pact['outcome_passes']}/{pact['n']} | "
            f"{solo['outcome_passes']}/{solo['n']} |"
        ) in report
        assert (
            f"| Mean wall time | {pact['mean_elapsed_seconds']:,.0f} s | "
            f"{solo['mean_elapsed_seconds']:,.0f} s |"
        ) in report
        assert (
            f"| Mean tokens (main + subagents) | {pact['mean_tokens'] / 1e6:.1f}M | "
            f"{solo['mean_tokens'] / 1e6:.1f}M |"
        ) in report
        table: dict[str, list[str]] = {}
        for line in report.splitlines():
            if not line.startswith("| "):
                continue
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            if cells and cells[0] in scorecard["tasks"]:
                table.setdefault(cells[0], cells)
        for task in scorecard["tasks"]:
            assert task in table, f"{run}: missing per-task rows for {task}"
            cells = table[task]
            assert len(cells) >= 4, f"{run}: malformed per-task row for {task}"
            by_condition = {row["condition"]: row for row in scorecard["rows"] if row["task"] == task}
            assert cells[2] == f"{by_condition['pact']['outcome_passes']}/{by_condition['pact']['n']}"
            assert cells[3] == f"{by_condition['solo']['outcome_passes']}/{by_condition['solo']['n']}"
        for item in scorecard["derivation"]["excluded_runs"]:
            assert f"not published as a pass: {item['task']}, sample {item['sample']}" in report
        # The withdrawn claim must not come back as prose.
        assert "Both arms passed every hidden-test outcome" not in report


LEAK_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    re.compile(r"gh[opsu]_[A-Za-z0-9]{20,}"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{8,}"),
    re.compile(r"(?<![\w.])/(?:home|Users)/[^/\s\"']+"),
)


def test_track_b_artifacts_carry_no_token_or_host_path() -> None:
    files = [BENCHMARKS, *(path for path in TRACK_B.rglob("*") if path.is_file())]
    assert len(files) > 2, "no committed Track B files found"
    for path in files:
        text = path.read_text(encoding="utf-8")
        for pattern in LEAK_PATTERNS:
            match = pattern.search(text)
            assert match is None, f"{path}: {pattern.pattern} matched {match.group(0)[:12]!r}..."
