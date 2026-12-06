"""The clock every in-process watcher test runs on, kept out of conftest so
it can be imported and pinned directly.

hooks/pact_wait.py reads `time.monotonic()` and calls `time.sleep()`. On the
real clock a test's outcome can depend on machine load, and a poll loop that
stops sleeping, or stops reaching its deadline, runs until something outside
the test kills it. This object stands in for the `time` name inside
pact_wait for every test (conftest installs it): time passes only when the
watcher sleeps, by exactly the seconds it asked for, and three faults fail
the test at once instead of hanging it:

- a sleep that cannot advance the clock (zero, negative, or not a number);
- more than MAX_READS_WITHOUT_SLEEP clock reads with no sleep between them
  (a loop that never sleeps);
- more than MAX_SLEEPS sleeps in one test (a loop that never ends).

A watcher run as a subprocess keeps the real clock: nothing in this process
reaches it.
"""
import time as _real_time


class DrivenWatcherClock:
    MAX_READS_WITHOUT_SLEEP = 1000
    MAX_SLEEPS = 10000

    def __init__(self):
        self.now = 0.0
        self.sleeps: list = []
        # Runs inside each sleep, after the clock moved: the place for a
        # test to change files between two reads.
        self.on_sleep = None
        # Every fault raised, kept because the code under test may swallow
        # the AssertionError; conftest fails the test on a non-empty list.
        self.faults: list = []
        self._reads_since_sleep = 0

    def monotonic(self) -> float:
        self._reads_since_sleep += 1
        if self._reads_since_sleep > self.MAX_READS_WITHOUT_SLEEP:
            self._fault(
                f"the watcher read its clock {self._reads_since_sleep} times "
                "without sleeping: a loop that never sleeps"
            )
        return self.now

    def sleep(self, seconds) -> None:
        self.sleeps.append(seconds)
        self._reads_since_sleep = 0
        if not seconds > 0:
            self._fault(
                f"the watcher slept {seconds!r}s: its clock cannot advance"
            )
        if len(self.sleeps) > self.MAX_SLEEPS:
            self._fault(
                f"the watcher slept {len(self.sleeps)} times in one test: "
                "a loop that never ends"
            )
        self.now += seconds
        if self.on_sleep is not None:
            self.on_sleep(seconds)

    def assert_no_fault(self) -> None:
        assert not self.faults, f"the watcher's clock faulted: {self.faults}"

    def _fault(self, message: str) -> None:
        self.faults.append(message)
        raise AssertionError(message)

    def __getattr__(self, name):
        # Anything else the watcher may come to use from `time`.
        return getattr(_real_time, name)
