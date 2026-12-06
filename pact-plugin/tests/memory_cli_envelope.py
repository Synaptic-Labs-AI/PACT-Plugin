"""
Location: pact-plugin/tests/memory_cli_envelope.py
Summary: Runs the memory CLI in process and returns its exit code and parsed
JSON envelope, for the identity and rekey tests.
Used by: tests that drive `scripts.cli.main` and read its envelope. Kept out
of tests/helpers.py, which nearly every test module imports, so importing
helpers does not pull the memory scripts into a module's import closure.
"""

import json


def cli_envelope(argv, capfd):
    """Run the memory CLI in process; return (exit code, parsed JSON
    envelope), read from stdout on success and from stderr's last line on
    failure."""
    import pytest
    from scripts.cli import main

    with pytest.raises(SystemExit) as exit_info:
        main(argv)
    captured = capfd.readouterr()
    if exit_info.value.code == 0:
        return 0, json.loads(captured.out)
    # The envelope is stderr's last line; a warning logged before it is not
    # part of it.
    lines = [line for line in captured.err.splitlines() if line.strip()]
    assert lines, "the CLI failed with nothing on stderr"
    return exit_info.value.code, json.loads(lines[-1])

