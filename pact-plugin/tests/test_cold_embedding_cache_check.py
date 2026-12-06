"""
Location: pact-plugin/tests/test_cold_embedding_cache_check.py
Summary: A cold embedding-model cache is reported once: the first
         `requires_embedding_backend` test of a process is refused at setup
         with the command that warms it, the marked tests after it are
         skipped, and a warm cache changes nothing.
Used by: pytest. Exercises tests/fixtures/embedding_model_cache.py and its
         wiring in tests/conftest.py `pytest_runtest_setup`.
"""
from __future__ import annotations

import os
from helpers import CHILD_PYTHON
import re
import subprocess
from pathlib import Path

import pytest

from fixtures import embedding_model_cache as cache_check

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
# A module whose marked class holds more than one test, so "the first is
# refused, the rest skip" has a rest.
MARKED_MODULE = "tests/test_memory_layer_composition.py"


def _marked_run(env_changes: dict) -> tuple[int, str]:
    proc = subprocess.run(
        [CHILD_PYTHON, "-m", "pytest", "-q", "-rfEs", "-p", "no:cacheprovider", "-p", "no:randomly",
         "-m", cache_check.MARKER, MARKED_MODULE],
        cwd=PLUGIN_ROOT, env={**os.environ, **env_changes},
        capture_output=True, text=True, timeout=300,
    )
    return proc.returncode, proc.stdout + proc.stderr


def _summary(output: str) -> str:
    lines = [line for line in output.splitlines() if re.search(r" in [0-9.]+s", line)]
    assert len(lines) == 1, output
    return lines[0]


# Skips and one error; pytest prints "N deselected" only when N is not zero.
_COLD_SUMMARY = re.compile(r"[1-9][0-9]* skipped(?:, [0-9]+ deselected)?, 1 error in ")
# The same selection on a warm cache: passes and nothing else.
_WARM_SUMMARY = re.compile(r"[1-9][0-9]* passed(?:, [0-9]+ deselected)? in ")


@pytest.mark.parametrize(("summary", "matches"), [
    ("3 skipped, 40 deselected, 1 error in 2.10s", True),
    ("3 skipped, 1 error in 2.10s", True),
    ("1 passed, 2 skipped, 1 error in 2.10s", False),
    ("3 skipped, 2 errors in 2.10s", False),
])
def test_the_cold_summary_pattern_reads_both_selections(summary, matches):
    """Control for `_COLD_SUMMARY`: a run that deselects nothing prints no
    deselected count, and is the same answer."""
    assert bool(_COLD_SUMMARY.match(summary)) is matches


@pytest.mark.parametrize(("summary", "matches"), [
    ("4 passed, 40 deselected in 2.10s", True),
    ("4 passed in 2.10s", True),
    ("3 passed, 1 skipped, 40 deselected in 2.10s", False),
    ("3 passed, 1 error in 2.10s", False),
])
def test_the_warm_summary_pattern_reads_both_selections(summary, matches):
    """Control for `_WARM_SUMMARY`, as for the cold one."""
    assert bool(_WARM_SUMMARY.match(summary)) is matches


def test_a_cold_cache_refuses_one_test_with_the_warm_command(tmp_path):
    """RED WHEN the marked tests of a cold-cache run each fail on their own
    assertion or fixture (or reach the network): the run must show one
    setup error that carries the command, and skips for the rest."""
    # Both names of the cache: `HF_HUB_CACHE`, where a developer exports it,
    # is read before `HF_HOME`, and would hand the nested run a warm cache.
    rc, output = _marked_run({
        "HF_HOME": str(tmp_path / "hf"),
        "HF_HUB_CACHE": str(tmp_path / "hf" / "hub"),
        "HF_HUB_OFFLINE": "1",
    })

    summary = _summary(output)
    assert _COLD_SUMMARY.match(summary), output
    assert "failed" not in summary and "passed" not in summary, output
    assert rc == 1, output
    assert cache_check.warm_command() in output, output
    skips = [line for line in output.splitlines() if line.startswith("SKIPPED")]
    assert skips and all("embedding model cache is cold" in line for line in skips), output


@pytest.mark.requires_embedding_backend
def test_a_warm_cache_runs_every_marked_test():
    """CONTROL: the same selection on the cache this run uses passes with
    nothing skipped, so the arm above reads the cold cache and not the
    selection."""
    rc, output = _marked_run({})

    assert _WARM_SUMMARY.match(_summary(output)), output
    assert rc == 0, output
    assert cache_check.warm_command() not in output, output


@pytest.fixture
def fresh_check(monkeypatch):
    monkeypatch.setattr(cache_check, "_cached", [])
    monkeypatch.setattr(cache_check, "_reported_by", [])
    readings = []

    def arm(cached: bool):
        monkeypatch.setattr(
            cache_check, "model_is_cached", lambda: readings.append(cached) or cached
        )
        return readings

    return arm


def test_the_first_marked_test_is_refused_and_later_ones_skip_naming_it(fresh_check):
    readings = fresh_check(False)

    with pytest.raises(pytest.fail.Exception) as failed:
        cache_check.refuse_a_cold_cache("tests/a.py::first")
    assert cache_check.warm_command() in str(failed.value)
    for later in ("tests/a.py::second", "tests/b.py::third"):
        with pytest.raises(pytest.skip.Exception) as skipped:
            cache_check.refuse_a_cold_cache(later)
        assert "tests/a.py::first" in str(skipped.value)
    assert readings == [False], "the cache is read once per process"


def test_a_warm_cache_refuses_nothing(fresh_check):
    readings = fresh_check(True)

    assert cache_check.refuse_a_cold_cache("tests/a.py::first") is None
    assert cache_check.refuse_a_cold_cache("tests/a.py::second") is None
    assert readings == [True]


def test_the_warm_command_names_the_services_model_and_is_python():
    """The command is text a person pastes: it must name the model the
    service loads, and its `-c` body must be Python, so a renamed constant
    or a broken quote fails here and not in the reader's shell."""
    from scripts.embeddings import MODEL_NAME

    command = cache_check.warm_command()
    assert command.startswith('python3 -c "') and command.endswith('"'), command
    body = command[len('python3 -c "'):-1]
    assert '"' not in body, body
    assert f"from_pretrained({MODEL_NAME!r})" in body, body
    compile(body, "<warm command>", "exec")
