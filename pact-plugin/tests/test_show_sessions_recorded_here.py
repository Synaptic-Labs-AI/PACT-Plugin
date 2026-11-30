"""
Location: pact-plugin/tests/test_show_sessions_recorded_here.py
Summary: `project-id show` names the sessions whose rows of an
`included_unverified` legacy bucket `sync` projects, so the secretary's
calibration count can take that bucket's records from the same sessions;
[] for a bucket in any other state.
Used by: the test suite; no production code imports it.
"""

from types import SimpleNamespace

from scripts import cli


def _memory(state, here):
    return SimpleNamespace(
        _legacy_scope_state=state,
        _sessions_recorded_here=lambda bucket: set(here) if bucket == "legacy" else set(),
    )


def test_an_unverified_bucket_names_its_sessions_recorded_here():
    """RED WHEN show leaves the list empty for an included_unverified bucket."""
    memory = _memory({"candidate": "legacy", "included_unverified": True}, {"s2", "s1"})
    assert cli._unverified_sessions_here(memory) == ["s1", "s2"]


def test_any_other_state_names_none():
    for state in ({"candidate": "legacy", "included_unverified": False, "verified": True}, None, {}):
        assert cli._unverified_sessions_here(_memory(state, {"s1"})) == []
