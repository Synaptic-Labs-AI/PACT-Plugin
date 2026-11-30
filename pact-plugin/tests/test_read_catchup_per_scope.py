"""
Location: pact-plugin/tests/test_read_catchup_per_scope.py
Summary: A process's first memory call can be a read with an empty
catch-up scope (a `get` by full id); a later read with its own scope still
runs that scope's catch-up once, instead of taking the initialized fast
path and embedding nothing.
Used by: the test suite; no production code imports it.
"""

import pytest

from scripts import memory_init
from scripts.config import catchup_projects, catchup_projects_bound, read_only_scope


@pytest.fixture
def init(monkeypatch, tmp_path):
    monkeypatch.setenv("PACT_TEST_MEMORY_DIR", str(tmp_path))
    memory_init.reset_initialization()
    swept = []
    monkeypatch.setattr(memory_init, "check_and_install_dependencies", lambda: {})
    monkeypatch.setattr(memory_init, "maybe_migrate_embeddings", lambda: {"status": "ok", "message": None})
    monkeypatch.setattr(memory_init, "_read_can_catch_up", lambda: True)
    monkeypatch.setattr(
        memory_init, "maybe_embed_pending",
        lambda: swept.append(catchup_projects_bound()) or {"status": "ok", "message": None},
    )
    yield swept
    memory_init.reset_initialization()


def test_a_scoped_read_after_an_empty_scope_still_catches_up(init):
    """RED WHEN the first, empty-scope read's initialization makes every later
    read take the fast path."""
    swept = init
    with read_only_scope(), catchup_projects(()):
        memory_init.ensure_memory_ready()
    with read_only_scope(), catchup_projects(("github.com/o/r",)):
        memory_init.ensure_memory_ready()
    with read_only_scope(), catchup_projects(("github.com/o/r",)):
        memory_init.ensure_memory_ready()
    assert swept == [(), ("github.com/o/r",)], swept
