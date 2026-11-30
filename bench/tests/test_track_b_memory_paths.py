"""Pins for path handling that the other Track B tests reach only with empty input.

Each test drives the real function; deleting the branch it names reds it.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from runner import reverify, track_b


class _Stop(Exception):
    pass


def test_reverify_expands_tasks_root_for_the_rows_it_scores(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # One row, so reverify_row is actually called and receives the tasks root it will load from.
    home = tmp_path / "home"
    (home / "src").mkdir(parents=True)
    (home / "tasks").mkdir()
    sha = "1befafb314dd8124ad9225b87d0d5b064f0a6af6"
    (home / "probe").mkdir()
    (home / "probe" / "manifest.json").write_text(json.dumps({"plugin": {"sha": sha}}), encoding="utf-8")
    row = {"task": "t", "condition": "solo", "sample": 1, "status": "success"}
    (home / "src" / "results.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    seen: list[Path] = []

    def capture(row: dict, source: Path, out: Path, tasks_root: Path) -> dict:
        seen.append(tasks_root)
        raise _Stop

    monkeypatch.setattr(reverify, "reverify_row", capture)
    with pytest.raises(_Stop):
        reverify.main([
            "--source", "~/src", "--out", "~/out", "--run-id", "r", "--model", "m", "--samples", "1",
            "--probe", "~/probe", "--tasks-root", "~/tasks", "--plugin-sha", sha,
        ])
    assert seen == [home / "tasks"]


def _job(tmp_path: Path) -> Path:
    live = tmp_path / "temp" / "pb-own"
    (live / "workspace").mkdir(parents=True)
    (live / "config").mkdir()
    (live / "home").mkdir()
    return live


@pytest.mark.parametrize(
    "relative",
    ["home/CLAUDE.md", "home/CLAUDE.local.md", "home/.claude/CLAUDE.md", "home/.claude/rules/r.md"],
)
def test_memory_written_into_the_subject_home_is_listed(tmp_path: Path, relative: str) -> None:
    # The CLI loads these from HOME; the runner never writes one, so each is listed.
    live = _job(tmp_path)
    planted = live / relative
    planted.parent.mkdir(parents=True, exist_ok=True)
    planted.write_text("planted memory\n", encoding="utf-8")
    listed = planted.parent if relative.startswith("home/.claude/rules/") else planted
    assert track_b.memory_outside_workspace(live) == [str(listed)]


def test_a_clean_home_and_an_empty_rules_directory_list_nothing(tmp_path: Path) -> None:
    live = _job(tmp_path)
    (live / "home" / ".claude" / "rules").mkdir(parents=True)
    (live / "workspace" / "CLAUDE.md").write_text("the subject's own\n", encoding="utf-8")
    assert track_b.memory_outside_workspace(live) == []
