from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import pytest

from runner import track_b

BENCH = Path(__file__).resolve().parents[1]


def test_plan_json_files_are_valid() -> None:
    # Only a plan a test ties to the runner may sit here: a plan nothing reads or pins drifts
    # without anything failing.
    assert sorted(path.name for path in (BENCH / "plans").glob("*")) == ["track-b.json"]
    plans = sorted((BENCH / "plans").glob("*.json"))
    assert plans, "no plan files found"
    for path in plans:
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["schema"] == "pact-bench/plan/1"
        assert data["id"]
        assert isinstance(data["external"], list)


def test_track_b_plan_lists_the_real_tasks() -> None:
    # The plan is documentation, but a renamed or removed task must not leave it stale.
    plan = json.loads((BENCH / "plans" / "track-b.json").read_text(encoding="utf-8"))
    real = {
        json.loads(path.read_text(encoding="utf-8"))["id"]
        for path in (BENCH / "tasks").glob("*/task.json")
    }
    assert real and set(plan["tasks"]) == real


def _runner_defaults(monkeypatch) -> argparse.Namespace:
    seen: list[argparse.Namespace] = []
    monkeypatch.setattr(track_b, "run_matrix", lambda args: seen.append(args) or 0)
    assert track_b.main([]) == 0
    return seen[0]


def test_track_b_plan_values_are_the_runner_defaults(monkeypatch) -> None:
    # The plan says it mirrors the shipped defaults; a changed default must not leave it stale.
    defaults = _runner_defaults(monkeypatch)
    plan = json.loads((BENCH / "plans" / "track-b.json").read_text(encoding="utf-8"))
    assert (plan["samples"], plan["jobs"], plan["timeout_seconds"]) == (defaults.samples, defaults.jobs, defaults.timeout)
    assert plan["conditions"] == defaults.conditions.split(",")
    flags = f"--samples {defaults.samples} --jobs {defaults.jobs} --timeout {defaults.timeout}"
    assert flags in plan["note"]


def _shown(text: str) -> list[tuple[str, str, str]]:
    return re.findall(r"--samples (\d+) --jobs (\d+) --timeout (\d+)", re.sub(r"\\\n\s*", " ", text))


@pytest.mark.parametrize("doc", ["runner/README.md", "../CHANGELOG.md"])
def test_documented_default_commands_use_the_runner_defaults(monkeypatch, doc: str) -> None:
    # The live documents state today's defaults; another example command may sit beside them.
    defaults = _runner_defaults(monkeypatch)
    shown = _shown((BENCH / doc).read_text(encoding="utf-8"))
    assert (str(defaults.samples), str(defaults.jobs), str(defaults.timeout)) in shown, doc


def test_a_committed_report_names_the_samples_its_run_recorded() -> None:
    # A committed report is history: its commands are checked against its own scorecard, never
    # against the runner's current defaults, which may change after it is published.
    scorecards = sorted((BENCH / "track-b" / "results").glob("*/*/scorecard.json"))
    assert scorecards, "no committed scorecards found"
    for scorecard_path in scorecards:
        scorecard = json.loads(scorecard_path.read_text(encoding="utf-8"))
        text = re.sub(r"\\\n\s*", " ", (scorecard_path.parent / "report.md").read_text(encoding="utf-8"))
        samples = set(re.findall(r"--samples (\d+)", text))
        assert samples == {str(scorecard["samples"])}, scorecard_path.parent