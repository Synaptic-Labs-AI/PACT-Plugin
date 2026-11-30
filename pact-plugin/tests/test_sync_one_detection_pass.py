"""
Location: pact-plugin/tests/test_sync_one_detection_pass.py
Summary: `PACTMemory.sync` runs its reads in one detection pass, so a
library caller's sync asks each git question and judges each read scope
once, as a CLI command's does.
Used by: the test suite; no production code imports it.
"""

from fixtures.identity_git import assert_outside_repository, make_repo
from scripts.database import db_connection, ensure_initialized
from scripts.memory_api import PACTMemory

from scripts import memory_api, project_identity


def test_every_read_of_a_sync_runs_inside_one_pass(tmp_path, monkeypatch):
    """RED WHEN sync's reads run outside a detection pass."""
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "widget", remote="https://github.com/acme/widget.git")
    store = tmp_path / "store.db"
    with db_connection(store) as conn:
        ensure_initialized(conn)
    monkeypatch.chdir(repo)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.setattr(memory_api, "_ensure_ready", lambda: None)
    memory = PACTMemory(session_id="s", db_path=store)
    passes = []
    real = PACTMemory.list

    def watched(self, *args, **kwargs):
        passes.append(project_identity.DETECTION_ANSWERS.get())
        return real(self, *args, **kwargs)

    monkeypatch.setattr(PACTMemory, "list", watched)
    assert project_identity.DETECTION_ANSWERS.get() is None  # control: no outer pass
    memory.sync(claude_md_root=repo)
    assert passes and all(answers is not None for answers in passes), passes
    assert len({id(answers) for answers in passes}) == 1
