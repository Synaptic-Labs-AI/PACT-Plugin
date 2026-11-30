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
    (home / "tasks" / "t").mkdir(parents=True)
    (home / "tasks" / "t" / "marker").write_text("from ~/tasks\n", encoding="utf-8")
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
    # Rows read their task from the copy of the expanded root taken before the pool.
    assert seen == [home / "out" / track_b.TASKS_SNAPSHOT]
    assert (seen[0] / "t" / "marker").read_text(encoding="utf-8") == "from ~/tasks\n"


def test_reverify_reads_provenance_first_and_every_row_from_one_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # An edit to --tasks-root while rows re-verify must not reach a later row, and the provenance
    # the rows publish is read before any row, from the same moment as the copy.
    (tmp_path / "src").mkdir()
    (tmp_path / "tasks" / "t").mkdir(parents=True)
    hidden = tmp_path / "tasks" / "t" / "test_hidden.py"
    hidden.write_text("v1\n", encoding="utf-8")
    sha = "1befafb314dd8124ad9225b87d0d5b064f0a6af6"
    (tmp_path / "probe").mkdir()
    (tmp_path / "probe" / "manifest.json").write_text(json.dumps({"plugin": {"sha": sha}}), encoding="utf-8")
    rows = [{"task": "t", "condition": "solo", "sample": sample, "status": "success"} for sample in (1, 2)]
    (tmp_path / "src" / "results.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    events: list[str] = []
    monkeypatch.setattr(track_b, "harness_provenance", lambda *args, **kwargs: events.append("provenance") or {})
    calls: list[int] = []

    def capture(row: dict, source: Path, out: Path, tasks_root: Path) -> dict:
        events.append((tasks_root / "t" / "test_hidden.py").read_text(encoding="utf-8"))
        hidden.write_text("edited\n", encoding="utf-8")
        calls.append(1)
        if len(calls) == 2:
            raise _Stop
        return row

    monkeypatch.setattr(reverify, "reverify_row", capture)
    with pytest.raises(_Stop):
        reverify.main([
            "--source", str(tmp_path / "src"), "--out", str(tmp_path / "out"), "--run-id", "r", "--model", "m",
            "--samples", "2", "--probe", str(tmp_path / "probe"), "--tasks-root", str(tmp_path / "tasks"),
            "--plugin-sha", sha, "--jobs", "1",
        ])
    assert events == ["provenance", "v1\n", "v1\n"]


def test_reverify_refuses_a_tasks_edit_between_the_provenance_read_and_the_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "tasks" / "t").mkdir(parents=True)
    hidden = tmp_path / "tasks" / "t" / "test_hidden.py"
    hidden.write_text("v1\n", encoding="utf-8")
    sha = "1befafb314dd8124ad9225b87d0d5b064f0a6af6"
    (tmp_path / "probe").mkdir()
    (tmp_path / "probe" / "manifest.json").write_text(json.dumps({"plugin": {"sha": sha}}), encoding="utf-8")
    row = {"task": "t", "condition": "solo", "sample": 1, "status": "success"}
    (tmp_path / "src" / "results.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    monkeypatch.setattr(track_b, "harness_provenance", lambda *args, **kwargs: hidden.write_text("edited\n") and {})
    rows: list[dict] = []
    monkeypatch.setattr(reverify, "reverify_row", lambda row, *args: rows.append(row) or row)
    with pytest.raises(SystemExit, match="bench tasks changed while the provenance was read and the tasks copied: t"):
        reverify.main([
            "--source", str(tmp_path / "src"), "--out", str(tmp_path / "out"), "--run-id", "r", "--model", "m",
            "--samples", "1", "--probe", str(tmp_path / "probe"), "--tasks-root", str(tmp_path / "tasks"),
            "--plugin-sha", sha, "--jobs", "1",
        ])
    assert rows == [] and not (tmp_path / "out" / "results.jsonl").exists()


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
