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


# A runner command in a live document that deliberately differs from the defaults says so on
# its own line with this phrase; every other one must state the defaults.
NON_DEFAULT_EXAMPLE = "non-default example"


def _stale_commands(text: str, defaults: tuple[str, str, str]) -> list[str]:
    lines = re.sub(r"\\\n\s*", " ", text).splitlines()
    return [line.strip() for line in lines
            if any(found != defaults for found in _shown(line)) and NON_DEFAULT_EXAMPLE not in line]


@pytest.mark.parametrize("doc", ["runner/README.md", "../CHANGELOG.md"])
def test_documented_default_commands_use_the_runner_defaults(monkeypatch, doc: str) -> None:
    defaults = _runner_defaults(monkeypatch)
    expected = (str(defaults.samples), str(defaults.jobs), str(defaults.timeout))
    text = (BENCH / doc).read_text(encoding="utf-8")
    assert expected in _shown(text), doc
    assert _stale_commands(text, expected) == [], doc


def test_a_stale_command_beside_the_defaults_is_refused_unless_marked() -> None:
    defaults = ("3", "2", "2700")
    current = "run it: track_b.py --samples 3 --jobs 2 --timeout 2700\n"
    stale = "track_b.py --samples 5 --jobs 1 --timeout 1800\n"
    assert _stale_commands(current + stale, defaults) == [stale.strip()]
    # A backslash-continued command is judged as the one line it runs as.
    continued = "track_b.py \\\n    --samples 5 --jobs 1 --timeout 1800\n"
    assert _stale_commands(current + continued, defaults) == ["track_b.py  --samples 5 --jobs 1 --timeout 1800"]
    assert _stale_commands(current + f"{stale.strip()}  ({NON_DEFAULT_EXAMPLE})\n", defaults) == []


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


# Every condition reverify_exit_code (bench/runner/reverify.py) makes a non-zero exit of, as the two
# documents that list them must name it: a reader who sees exit 1 can then find the reason.
REVERIFY_EXIT_CONDITIONS = ("no row failed integrity", "verifier interpreter")


@pytest.mark.parametrize("doc", ["runner/README.md", "../CHANGELOG.md"])
def test_documented_reverify_exit_conditions_match_the_code(doc: str) -> None:
    text = " ".join((BENCH / doc).read_text(encoding="utf-8").split())
    start = text.find("It exits 0 only when the source held rows")
    assert start >= 0, f"{doc}: no reverify exit-0 sentence"
    passage = text[start:start + 900]
    missing = [phrase for phrase in REVERIFY_EXIT_CONDITIONS if phrase not in passage]
    assert not missing, f"{doc}: reverify exit conditions not stated: {missing}"
    # A row integrity could not check is accepted (passed is None), so "every row passed" overstates.
    assert "every row passed integrity" not in passage, f"{doc}: claims every row must pass integrity"


def test_changelog_summary_names_every_place_outside_bench_the_change_touches() -> None:
    """The 4.8.40 summary bounds where the change lives; it must name the root ledger and the
    ignore file, which fit none of bench/, CI or lint configuration, or the version strings."""
    text = " ".join((BENCH / "../CHANGELOG.md").read_text(encoding="utf-8").split())
    start = text.find("Nothing here changes plugin runtime behavior")
    assert start >= 0, "no runtime-behaviour bound in the changelog summary"
    sentence = text[start:text.find(".", text.find("this changelog", start)) + 1]
    for place in ("`BENCHMARKS.md`", "`.gitignore`"):
        assert place in sentence, f"changelog summary bound omits {place}"
