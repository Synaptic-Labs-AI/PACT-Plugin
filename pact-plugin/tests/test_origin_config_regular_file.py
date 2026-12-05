"""
Location: pact-plugin/tests/test_origin_config_regular_file.py
Summary: The store's own reader of a checkout's origin url takes it only from
         a config that is a regular file: a config that is a symlink (to
         another checkout's config) gives no url, so that checkout is never
         judged the same owner.
Used by: pytest; real files, no git process, no network.
"""

from __future__ import annotations

import os

from scripts.database import checkout_is_same_owner, origin_url_in_config

OWN_ID = "example.invalid/acme/widget"
URL = "https://example.invalid/acme/widget.git"
CONFIG = f'[remote "origin"]\n\turl = {URL}\n'


def _checkout(root, config_text=None):
    git_dir = root / ".git"
    git_dir.mkdir(parents=True)
    if config_text is not None:
        (git_dir / "config").write_text(config_text, encoding="utf-8")
    return git_dir


def test_control_a_regular_config_gives_its_url(tmp_path):
    git_dir = _checkout(tmp_path / "own", CONFIG)
    assert origin_url_in_config(git_dir / "config") == URL
    assert checkout_is_same_owner(str(tmp_path / "own"), OWN_ID, URL) is True


def test_a_symlinked_config_gives_no_url_and_is_not_the_same_owner(tmp_path):
    """RED WHEN the reader follows the link to another checkout's config."""
    victim = _checkout(tmp_path / "victim", CONFIG)
    hostile = _checkout(tmp_path / "hostile")
    os.symlink(victim / "config", hostile / "config")
    assert origin_url_in_config(hostile / "config") is None
    assert checkout_is_same_owner(str(tmp_path / "hostile"), OWN_ID, URL) is False
