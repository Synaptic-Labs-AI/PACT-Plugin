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
    "derivation",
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


def test_every_committed_run_has_the_expected_identity_and_files() -> None:
    runs = _runs()
    assert runs, "no committed Track B runs found"
    for run in runs:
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
        derivation = scorecard["derivation"]
        assert not [key for key in DERIVATION_KEYS if key not in derivation], f"{run}: missing derivation keys"
        assert derivation["source"] and derivation["producer"] and derivation["raw_runner_revision"]
        # The caps are both recorded in the artifact; an unrecorded session cap is
        # stated as derived rather than published as a measured field.
        assert derivation["caps"]["verifier"]["recorded"] is True
        assert derivation["caps"]["session"]["recorded"] is False
        assert derivation["caps"]["session"]["derived_seconds"] > 0
        assert isinstance(scorecard["session_timeout_seconds"], list)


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


def test_every_excluded_run_is_named_and_not_counted_as_a_pass() -> None:
    for run in _runs():
        scorecard = _scorecard(run)
        excluded = scorecard["derivation"]["excluded_runs"]
        by_row = _by_task_condition(scorecard["rows"])
        for item in excluded:
            row = by_row[(item["task"], item["condition"])]
            assert item["raw_status"] != "success", f"{run}: an excluded run claims a raw success"
            assert item["raw_hidden"]["passed"] is False
            assert item["disposition"], f"{run}: excluded run has no disposition"
            assert item.get("reconciliation"), f"{run}: excluded run has no reconciliation record"
            # The excluded sample stays in the denominator and is not a pass.
            assert row["outcome_passes"] <= row["n"] - 1
        # Every missing pass must have a named reason: a row below n with no
        # exclusion entry means a run vanished from the count without evidence.
        for row in scorecard["rows"]:
            if row["outcome_passes"] < row["n"]:
                assert any(
                    item["task"] == row["task"] and item["condition"] == row["condition"]
                    for item in excluded
                ), f"{run}: {row['task']} {row['condition']} is below n with no named exclusion"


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
