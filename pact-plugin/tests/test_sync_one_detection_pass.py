"""
Location: pact-plugin/tests/test_sync_one_detection_pass.py
Summary: `PACTMemory.sync` runs its reads in one detection pass: every
listing and every store connection of a library caller's sync runs inside
the same pass. The arm asks git nothing (the instance answered its git
questions when it was built) and counts no scope judgment, so "asked once"
and "judged once" are not pinned here.
Used by: the test suite; no production code imports it.
"""

import subprocess

from fixtures.identity_git import assert_outside_repository, make_repo
from scripts.database import db_connection, ensure_initialized
from scripts.database import sqlite3 as db_sqlite3
from scripts.memory_api import PACTMemory

from scripts import memory_api, project_identity


def test_every_read_of_a_sync_runs_inside_one_pass(tmp_path, monkeypatch):
    """RED WHEN a listing or a store connection of sync runs outside the
    one detection pass. A child process is watched as well; this sync starts
    none, so that route reds only once sync asks git a question outside the
    pass."""
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "widget", remote="https://github.com/acme/widget.git")
    store = tmp_path / "store.db"
    with db_connection(store) as conn:
        ensure_initialized(conn)
    monkeypatch.chdir(repo)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.setattr(memory_api, "_ensure_ready", lambda: None)
    memory = PACTMemory(session_id="s", db_path=store)
    passes, seams = [], set()

    def watch(owner, name, seam):
        real = getattr(owner, name)

        def watched(*args, **kwargs):
            passes.append(project_identity.DETECTION_ANSWERS.get())
            seams.add(seam)
            return real(*args, **kwargs)

        monkeypatch.setattr(owner, name, watched)

    # every route a read of sync can take: the method that lists and each
    # store connection, which this sync uses (the control below), and a child
    # process, which it does not (the instance answered its git questions
    # when it was built; a question sync asks later is watched)
    watch(PACTMemory, "list", "list")
    watch(db_sqlite3, "connect", "store")
    watch(subprocess, "run", "git")
    assert project_identity.DETECTION_ANSWERS.get() is None  # control: no outer pass
    memory.sync(claude_md_root=repo)
    assert {"list", "store"} <= seams, seams  # control: both seams were used
    assert all(answers is not None for answers in passes), passes
    assert len({id(answers) for answers in passes}) == 1
