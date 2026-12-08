"""
Location: pact-plugin/tests/fixtures/watcher_clock_probe.py
Summary: Two probe tests for the autouse watcher-clock fixture in
         tests/conftest.py. Its name matches no collection pattern, so the
         suite never collects it.
Used by: tests/test_pact_wait.py, which runs each probe in a child pytest and
         reads the outcome the fixture's teardown gives it.
"""
import pact_wait


def test_probe_swallows_a_clock_fault():
    """The body passes: the fault is caught here, as a watcher's catch-all
    would catch it. Only the fixture's teardown can fail this test."""
    try:
        pact_wait.time.sleep(0)
    except AssertionError:
        pass


def test_probe_leaves_the_clock_clean():
    pact_wait.time.sleep(1)
