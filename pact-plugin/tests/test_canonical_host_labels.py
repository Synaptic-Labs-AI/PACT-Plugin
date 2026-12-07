"""
Location: pact-plugin/tests/test_canonical_host_labels.py
Summary: Which dot and hyphen placements the canonical id grammar takes in a
         host, and that the remote parser gives an id for exactly those.
Used by: pytest; no files, no network.
"""

from __future__ import annotations

import pytest

from scripts.database import is_canonical_id
from scripts.project_identity import OUTCOME_CANONICAL, classify_remote_origin


@pytest.mark.parametrize("host, canonical", [
    ("a-b.c", True),
    ("a-.b", True),
    ("a_.b", True),
    ("a._b", True),
    ("a.-b", False),
    ("a..b", False),
    ("a.", False),
    ("-a.b", False),
    (".a.b", False),
], ids=lambda value: repr(value))
def test_the_grammar_and_the_remote_parser_agree_on_host_label_edges(host, canonical):
    """The edges: a label ending in a hyphen or an underscore, one starting
    with either, an empty label, a trailing dot and a leading dot.
    RED WHEN the grammar and the remote parser disagree about a host, so
    a remote gives an id the grammar refuses, or the reverse."""
    assert is_canonical_id(host + "/o/r") is canonical
    outcome, value = classify_remote_origin("https://" + host + "/o/r")
    assert (outcome == OUTCOME_CANONICAL) is canonical, (outcome, value)
    if canonical:
        assert value == host + "/o/r"
