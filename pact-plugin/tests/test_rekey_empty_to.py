"""
Location: pact-plugin/tests/test_rekey_empty_to.py
Summary: `project-id rekey --to=` with an empty value (an unset shell
variable) is refused as bad input, never read as an omitted `--to` that
would default the target.
Used by: the test suite; no production code imports it.
"""

import json

import pytest
from scripts.database import db_connection, ensure_initialized


def _cli(argv, capfd):
    from scripts.cli import main

    with pytest.raises(SystemExit) as exit_info:
        main(argv)
    captured = capfd.readouterr()
    stream = captured.out if exit_info.value.code == 0 else captured.err
    return exit_info.value.code, json.loads(stream)


@pytest.mark.parametrize("value", ["", "  "])
def test_an_empty_to_is_refused(tmp_path, capfd, value):
    """RED WHEN an empty --to is read as no --to."""
    store = tmp_path / "m.db"
    with db_connection(store) as conn:
        ensure_initialized(conn)
    code, envelope = _cli(
        ["project-id", "rekey", "--from=widget", f"--to={value}", "--db-path", str(store)], capfd
    )
    assert code == 2 and envelope["error"] == "INVALID_INPUT", envelope
    assert "--to is empty" in envelope["message"], envelope
