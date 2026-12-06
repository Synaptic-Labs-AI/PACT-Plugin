"""
Location: pact-plugin/tests/test_rekey_empty_to.py
Summary: `project-id rekey --to=` with an empty value (an unset shell
variable) is refused as bad input, never read as an omitted `--to` that
would default the target.
Used by: the test suite; no production code imports it.
"""

import pytest
from memory_cli_envelope import cli_envelope as _cli
from scripts.database import db_connection, ensure_initialized


@pytest.mark.parametrize("value", ["", "  ", "\t", " \n "])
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


def test_control_the_runner_reads_the_envelope_past_a_logged_line(capfd, monkeypatch):
    """`cli_envelope` parses stderr's last line on a failure, so a warning
    logged before the envelope does not turn the arm into a JSON error.
    RED WHEN the runner parses the whole of stderr."""
    import sys

    from scripts import cli

    def fails(argv):
        print("WARNING: a notice logged first", file=sys.stderr)
        print('{"ok": false, "error": "INVALID_INPUT", "message": "m"}', file=sys.stderr)
        raise SystemExit(2)

    monkeypatch.setattr(cli, "main", fails)
    assert _cli([], capfd) == (2, {"ok": False, "error": "INVALID_INPUT", "message": "m"})
