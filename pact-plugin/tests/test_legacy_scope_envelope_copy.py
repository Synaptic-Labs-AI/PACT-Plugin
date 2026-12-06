"""
Location: pact-plugin/tests/test_legacy_scope_envelope_copy.py
Summary: The legacy_scope record a caller gets from save's project scope and
from get_status is a copy: editing it does not change the instance's state,
which the read-scope cache shares.
Used by: the test suite; no production code imports it.
"""

from fixtures.identity_git import assert_outside_repository, make_repo


def _memory(tmp_path, monkeypatch):
    from scripts.memory_api import PACTMemory

    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    repo = make_repo(tmp_path / "widget", remote="https://github.com/acme/widget.git")
    monkeypatch.chdir(repo)
    return PACTMemory(session_id="s", db_path=tmp_path / "m.db")


def _poke(record):
    """Change the record at every depth: each list grows and each dict gains
    a key, so a copy that shares any nested value is seen."""
    if isinstance(record, dict):
        for value in list(record.values()):
            _poke(value)
        record["candidate"] = "poked"
    elif isinstance(record, list):
        for value in list(record):
            _poke(value)
        record.append("poked")


def test_status_and_save_hand_out_copies(tmp_path, monkeypatch):
    """RED WHEN an envelope returns the instance's own dict."""
    memory = _memory(tmp_path, monkeypatch)
    memory.save({"context": "c"})
    scope = memory.last_project_scope["legacy_scope"]
    assert scope is not None
    before = repr(memory._legacy_scope_state)
    _poke(scope)
    assert repr(memory._legacy_scope_state) == before
    status = memory.get_status()["legacy_scope"]
    assert status is not None  # or the second copy check pokes nothing
    before = repr(memory._legacy_scope_state)
    _poke(status)
    assert repr(memory._legacy_scope_state) == before
