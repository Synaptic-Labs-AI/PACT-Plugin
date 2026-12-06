"""
Location: pact-plugin/tests/test_home_landing_warning_text.py
Summary: The HOME-landing warning shows the home path as a quoted string,
not a Python Path object.
Used by: the test suite; no production code imports it.
"""

import logging
from pathlib import Path

from scripts import memory_api


def test_the_home_path_is_shown_as_a_string(caplog):
    """RED WHEN the warning prints PosixPath('...')."""
    with caplog.at_level(logging.WARNING):
        memory_api._warn_home_landing(Path("/home/u"))
    assert "HOME directory ('/home/u')" in caplog.text, caplog.text
    assert "PosixPath" not in caplog.text, caplog.text
