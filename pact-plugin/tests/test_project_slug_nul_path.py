"""
Location: pact-plugin/tests/test_project_slug_nul_path.py
Summary: project_slug keeps its never-raises contract on a path holding a NUL
byte, which no syscall accepts: it falls back to the path's last component.
Used by: the test suite; no production code imports it.
"""

from __future__ import annotations

import shared.pact_context as pact_context


def test_project_slug_of_a_path_holding_nul_is_its_basename():
    assert pact_context.project_slug("/tmp/some\0where/na\0me") == "na\0me"


def test_control_project_slug_of_a_plain_path(tmp_path):
    assert pact_context.project_slug(str(tmp_path)) == tmp_path.resolve().name
