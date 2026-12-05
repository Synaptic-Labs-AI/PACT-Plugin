"""
Location: pact-plugin/tests/test_slashless_id_fold.py
Summary: A supplied id with no '/' is a folder name, never a GitHub id, so the
         GitHub fold returns it unchanged even when it spells a GitHub host.
         A GitHub id holding a control character is refused, never cut at it.
Used by: pytest; no files, no network.
"""

from __future__ import annotations

import pytest

from scripts.database import GITHUB_ID_RULE, folded_github_id


@pytest.mark.parametrize("value", [
    "github.com", "www.github.com", "ssh.github.com", "GitHub.com", "github.com:443",
])
def test_a_folder_named_like_a_github_host_is_kept(value):
    """RED WHEN a slash-less value is judged as a GitHub repository id."""
    assert folded_github_id(value, "project_id") == value


def test_control_a_github_id_with_a_path_is_still_folded_or_refused():
    assert folded_github_id("GitHub.com/Acme/Widget", "project_id") == "github.com/acme/widget"
    with pytest.raises(ValueError) as refused:
        folded_github_id("github.com/acme", "project_id")
    assert GITHUB_ID_RULE in str(refused.value)


@pytest.mark.parametrize("value", [
    "github.com/Acme/Widget\nx",
    "github.com/o/r\t",
    "github.com/o/r\r",
    "GitHub.com/o/r\x00x",
    "github.com/o/\udc80",
    "github.com:443/o/r\x7f",
], ids=["newline", "tab", "carriage-return", "nul", "lone-surrogate", "delete"])
def test_a_github_id_holding_a_control_character_is_refused_not_cut(value):
    """RED WHEN the fold reads the value as a pin file reads its first line
    and returns the part before the control character as the id."""
    with pytest.raises(ValueError) as refused:
        folded_github_id(value, "--to")
    message = str(refused.value)
    assert message.startswith("--to ") and "control character" in message, message
    assert value not in message
