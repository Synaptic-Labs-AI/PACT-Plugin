"""
Teeth for POLL_INTERVAL_SECONDS (hooks/pact_wait.py) — the live poll
cadence is a real-behavior constant no other test arm reads: a reviewer
teeth pass (2026-11-21, mutation 5.0 -> 500.0) reddened nothing, so the
production interval could silently change by 100x. These arms observe the
interval's BEHAVIORAL EFFECT at the sleep seam: a recorder stands in for
time.sleep and captures the duration the poll loop REQUESTS, so both the
magnitude and the deadline truncation mutate visibly without wall-clock
cost.

The magnitude arm pins the DOCUMENTED 5.0 literally, not via the live
constant: an assertion computed from the pinned constant is self-confirming
(a shrunken constant would flow through min() and equal itself). A second
assertion binds behavior to the declared constant, so the module cannot
drift from its own headline value.

Robustness: the watcher's clock is driven by its own sleeps (time passes
only by the seconds it asks to sleep), and the delivery is written inside
the first sleep, between two polls, so machine load can change neither
what a poll reads nor how long the watcher believes it has left.
"""
import json
from pathlib import Path

import pytest

import pact_wait
from test_pact_wait import _atomic_write, _drive_clock


def _write_task(tasks_base: Path, team: str, task_id: str, payload: dict) -> Path:
    team_dir = tasks_base / team
    team_dir.mkdir(parents=True, exist_ok=True)
    task_file = team_dir / f"{task_id}.json"
    _atomic_write(task_file, json.dumps(payload))
    return task_file


def _handoff_task(produced) -> dict:
    return {"metadata": {"handoff": {"produced": produced, "decisions": "d"}}}


def _no_spin(sleeps: list) -> None:
    """Fail a poll loop that sleeps without end: on the driven clock a
    zero-length sleep never reaches the deadline."""
    assert len(sleeps) <= 50, "the poll loop sleeps without reaching its deadline"


def test_poll_interval_is_the_documented_five_seconds(tmp_path, monkeypatch):
    """The poll loop's real cadence is the documented 5.0s: the first sleep
    request of a default-interval watch (deadline 12 > interval, delivery
    written during that first sleep) must be exactly 5.0 — hardcoded, because min(interval,
    remaining) equals whatever the constant is and would self-confirm —
    AND equal to the module's declared constant, so behavior and headline
    cannot drift apart."""
    assert pact_wait.POLL_INTERVAL_SECONDS == 5.0
    task_file = _write_task(tmp_path, "team-a", "7", {"metadata": {}})
    sleeps = _drive_clock(
        monkeypatch,
        lambda _seconds: _atomic_write(
            task_file, json.dumps(_handoff_task("delivered late"))
        ),
    )
    rc = pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", deadline=12,
        tasks_base_dir=str(tmp_path),
    )
    assert rc == pact_wait.EXIT_FIRED
    assert sleeps == [5.0]
    assert sleeps[0] == pact_wait.POLL_INTERVAL_SECONDS


def test_final_sleep_is_truncated_to_the_remaining_deadline(tmp_path, monkeypatch):
    """The exit contract bounds total watch time at the deadline: every
    sleep request must be min(poll_interval, remaining), so with a 0.3s
    deadline and a 5.0s interval the watch sleeps exactly once, for exactly
    the 0.3s it has left, on a clock only its own sleeps move. Removes the
    min() and the single request is 5.0; shrinks the interval to 0.1 and
    there are three requests; zeroes the sleep and the loop never reaches
    its deadline, which the spin guard reds."""
    _write_task(tmp_path, "team-a", "7", {"metadata": {}})
    sleeps = _drive_clock(monkeypatch, lambda _seconds: _no_spin(sleeps))
    rc = pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", deadline=0.3,
        tasks_base_dir=str(tmp_path),
    )
    assert rc == pact_wait.EXIT_EXPIRED
    assert sleeps == [0.3]


# --- S1-test-side (review cycle 1): the live-probed immortal-watcher class --
#
# A non-finite --deadline armed a watcher that can never emit EXPIRED (nan
# fails every remaining <= 0 comparison; inf never runs out) — and a
# watcher is carve-out-exempt, so the lead idled with a scheduled wake that
# never fires. Measured live on the real CLI pre-fix (2026-11-21): nan and
# inf both hung until externally killed while a --deadline 1 control
# exited 3. f30c7d95 rejects non-finite as a usage error; these arms pin
# that END-TO-END through the real main() entrypoint — the invocation
# shape the probe hung on. The _positive_float unit arms live in
# test_pact_wait.py (fixer lane); the literal-spelling set there does not
# include the overflow-parse route below.

@pytest.mark.parametrize("text", ["nan", "inf", "1e999"])
def test_non_finite_deadline_exits_2_before_any_watching(text):
    """Through the real main(), a non-finite deadline is usage error exit 2
    raised by the argument parser BEFORE the poll loop starts. `1e999` is
    the typo route: it parses to inf without spelling anything non-finite,
    so a rejection keyed on literal spellings instead of isfinite would
    re-open the immortal watcher through exactly this input. Regression
    direction: with the rejection removed the arm reds, never hangs — the
    target below is a team dir that does not exist, so even an unfixed
    parser returns TERMINAL (4) after the one grace read (one poll
    interval later) and the SystemExit assertion fails DID-NOT-RAISE."""
    with pytest.raises(SystemExit) as excinfo:
        pact_wait.main([
            "--team", "no-such-pollteeth-team", "--task", "7",
            "--predicate", "handoff",
            "--deadline", text, "--tasks-base-dir", "/tmp",
        ])
    assert excinfo.value.code == 2


def test_finite_deadline_control_still_runs_the_watch_contract(tmp_path):
    """Finite control for the S1 rejection: a sane deadline parses, the
    watch RUNS, and the exit comes through the watch contract (TERMINAL on
    the target missing on two consecutive reads) — the rejection must not
    over-block finite values."""
    rc = pact_wait.main([
        "--team", "team-a", "--task", "7", "--predicate", "handoff",
        "--deadline", "1", "--tasks-base-dir", str(tmp_path),
    ])
    assert rc == pact_wait.EXIT_TERMINAL
