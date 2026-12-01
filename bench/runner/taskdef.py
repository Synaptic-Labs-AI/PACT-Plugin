"""The one task.json definition check, shared by the Track B runner and the task validator.

WHAT THIS OWNS
  - check_task_meta: the schema, the id (one plain path component, equal to the name of the
    directory that holds the task.json), and timeout_seconds and hidden_test_count (positive
    integers, never a bool).
  - TASK_ID: the plain path component a task id (and a run id) must be.

USED BY
  bench/runner/track_b.py (load_task, and every reader of results rows through _row_key) and
  bench/tasks/validate.py (_load_meta). Standard library only, so the validator does not import
  the PTY runner to reach it.
"""
from __future__ import annotations

import re
from typing import Any

TASK_SCHEMA = "pact-bench/task/1"
# Run and verify paths are built from a task id, so it must be one plain path component.
TASK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def check_task_meta(meta: Any, directory_name: str) -> None:
    """Raise ValueError naming the first rule a parsed task.json breaks. The id must equal its
    directory's name because the re-verification and the result checks find a task by the id a
    row recorded."""
    if not isinstance(meta, dict):
        raise ValueError("task.json is not a JSON object")
    if meta.get("schema") != TASK_SCHEMA:
        raise ValueError(f"unsupported schema {meta.get('schema')!r}")
    task_id = meta.get("id")
    if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
        raise ValueError(f"id must be one plain path component (letters, digits, '.', '_', '-'), got {task_id!r}")
    if task_id != directory_name:
        raise ValueError(f"id {task_id!r} is not the name of its directory, {directory_name!r}")
    for field in ("timeout_seconds", "hidden_test_count"):
        value = meta.get(field)
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f"{field} must be a positive integer, got {value!r}")


def _self_check() -> None:
    good = {"schema": TASK_SCHEMA, "id": "t", "timeout_seconds": 60, "hidden_test_count": 1}
    check_task_meta(good, "t")
    for bad, name in (({**good, "id": "../x"}, "t"), (good, "other"), ({**good, "timeout_seconds": True}, "t")):
        try:
            check_task_meta(bad, name)
        except ValueError:
            continue
        raise AssertionError((bad, name))


if __name__ == "__main__":
    _self_check()
