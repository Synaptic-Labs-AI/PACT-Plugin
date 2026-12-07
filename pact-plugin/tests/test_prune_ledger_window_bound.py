"""
Location: pact-plugin/tests/test_prune_ledger_window_bound.py
Summary: The session reaper's ledger trim keeps at least as many bytes as
the memory store's evidence reader reads from the ledger's end, so a trim
never drops a line the reader would see.
Used by: the test suite; no production code imports it.
"""

import session_end

from scripts import memory_api


def test_the_writer_keeps_at_least_the_readers_window():
    """RED WHEN the reader's window grows past what the writer keeps."""
    assert session_end._PRUNE_LEDGER_KEEP_BYTES >= memory_api._PRUNE_LEDGER_TAIL_BYTES
    assert session_end._PRUNE_LEDGER_COMPACT_BYTES > session_end._PRUNE_LEDGER_KEEP_BYTES
