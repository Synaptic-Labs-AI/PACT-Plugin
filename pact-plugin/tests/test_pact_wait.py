"""
Tests for the structural wait mechanism: hooks/pact_wait.py (watcher CLI)
and hooks/shared/wait_target.py (deliverable predicate registry).

Verification-level coverage binding the exit contract (the numbers are the
contract — a crash must never masquerade as EXPIRED):
- predicates: handoff (non-empty `produced` string, or a list holding one;
  a list-typed produced wakes the lead, who corrects the flagged shape),
  teachback_submit (non-empty object); both read absent while a rejection
  record holds the unrevised original (revision_number comparison).
- evaluate_target outcomes: present / not_present / target_invalid (unsafe
  team name or task id) / target_missing / target_unreadable /
  target_corrupt / unknown_predicate.
- wait_for_deliverable: fast-exit on already-present, fires after delayed
  appearance, expires loud at the deadline, terminal on a target missing on
  two consecutive reads, terminal on persistently corrupt file, tolerant of
  one bad read, terminal on unknown predicate.
- main(): usage errors exit 2 (argparse), happy path returns 0.
- one subprocess smoke: the script runs standalone from an arbitrary cwd
  (its shared.* import resolves via the script directory).
- TEST-phase matrix (trailing section): duplicate-watcher re-arm (named
  scenario), corrupt-streak boundary (second consecutive read terminal;
  streak resets on a good read), terminal immediacy, exit-1 crash
  distinctness, empty/traversal task-id containment, and the anti-dark-key
  arm (a recommended-only field never satisfies the handoff predicate).
"""
import argparse
import json
import os
import shlex
import subprocess
import threading
import time
from pathlib import Path

import pytest

import pact_wait
from fixtures.watcher_clock import DrivenWatcherClock
from shared import state_file, wait_target
from helpers import CHILD_PYTHON

HOOKS_DIR = Path(__file__).parent.parent / "hooks"


# --- helpers ---------------------------------------------------------------

def _write_task(tasks_base: Path, team: str, task_id: str, payload: dict) -> Path:
    team_dir = tasks_base / team
    team_dir.mkdir(parents=True, exist_ok=True)
    task_file = team_dir / f"{task_id}.json"
    _atomic_write(task_file, json.dumps(payload))
    return task_file


def _atomic_write(path: Path, text: str) -> None:
    """Write a task file the way a racing watcher must see it: whole or not
    at all. Path.write_text truncates before it writes, so a watcher polling
    inside that window reads an empty file as CORRUPT; a temp file renamed
    over the target never exposes a partial body."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _handoff_task(produced) -> dict:
    return {"metadata": {"handoff": {"produced": produced, "decisions": "d"}}}


# --- exit-contract constants (the test matrix binds the final numbers) -----

def test_exit_class_numbers_are_pinned():
    assert pact_wait.EXIT_FIRED == 0
    assert pact_wait.EXIT_EXPIRED == 3
    assert pact_wait.EXIT_TERMINAL == 4
    # 1 and 2 are owned by crash / usage and must never alias a watch outcome.
    assert pact_wait.EXIT_FIRED != 1 and pact_wait.EXIT_FIRED != 2
    assert pact_wait.EXIT_DUPLICATE == 5
    assert len({
        pact_wait.EXIT_FIRED, pact_wait.EXIT_EXPIRED,
        pact_wait.EXIT_TERMINAL, pact_wait.EXIT_DUPLICATE,
    }) == 4


# --- predicate registry ----------------------------------------------------

def test_registry_ships_exactly_the_two_predicates():
    assert set(wait_target.PREDICATES) == {"handoff", "teachback_submit"}
    assert all(callable(fn) for fn in wait_target.PREDICATES.values())


@pytest.mark.parametrize("produced", ["a summary", ["a summary"], ["", "f.py"]])
def test_handoff_predicate_string_or_non_empty_list_produced_is_present(produced):
    assert wait_target.handoff_present(_handoff_task(produced))


@pytest.mark.parametrize(
    "produced",
    ["", "   ", None, [], [""], ["  ", None], [["nested"]], 0, False, {"a": "b"}],
)
def test_handoff_predicate_non_string_or_empty_produced_is_absent(produced):
    assert not wait_target.handoff_present(_handoff_task(produced))


@pytest.mark.parametrize(
    "task",
    [
        {},
        {"metadata": {}},
        {"metadata": {"handoff": {}}},
        {"metadata": {"handoff": "not-a-dict"}},
        {"metadata": "not-a-dict"},
    ],
)
def test_handoff_predicate_malformed_shapes_are_absent(task):
    assert not wait_target.handoff_present(task)


def test_teachback_predicate():
    present = {"metadata": {"teachback_submit": {"understanding": "u"}}}
    assert wait_target.teachback_submit_present(present)
    assert not wait_target.teachback_submit_present(
        {"metadata": {"teachback_submit": {}}}
    )
    assert not wait_target.teachback_submit_present(
        {"metadata": {"teachback_submit": "not-a-dict"}}
    )
    assert not wait_target.teachback_submit_present({"metadata": {}})


_PREDICATE_REJECTION = [
    ("handoff", "handoff", "handoff_rejection", {"produced": "p", "decisions": "d"}),
    ("teachback_submit", "teachback_submit", "teachback_rejection", {"understanding": "u"}),
]


@pytest.mark.parametrize("predicate,key,rejection_key,deliverable", _PREDICATE_REJECTION)
def test_rejected_deliverable_reads_absent_until_revised(
    predicate, key, rejection_key, deliverable
):
    """The rejected original stays on disk beside its rejection record, so
    presence alone would fire a post-rejection watch on the stale copy.
    The teammate's re-submission raises metadata.revision_number past the
    rejection's; only then does the deliverable count again."""
    check = wait_target.PREDICATES[predicate]
    rejected = {"metadata": {key: deliverable, rejection_key: {"revision_number": 1}}}
    assert not check(rejected)
    rejected["metadata"]["revision_number"] = 1
    assert not check(rejected)
    rejected["metadata"]["revision_number"] = 2
    assert check(rejected)
    # A second rejection of revision 2 holds the watch again until revision 3.
    rejected["metadata"][rejection_key] = {"revision_number": 2}
    assert not check(rejected)
    rejected["metadata"]["revision_number"] = 3
    assert check(rejected)


@pytest.mark.parametrize("predicate,key,rejection_key,deliverable", _PREDICATE_REJECTION)
@pytest.mark.parametrize("bad", [None, "2", True, 0, -1, 1.5])
def test_malformed_revision_numbers_count_as_the_first_submission(
    predicate, key, rejection_key, deliverable, bad
):
    """A revision number that is not a positive int counts as 1 on either
    side: a malformed rejection still holds a watch on the unrevised
    original, and a malformed teammate count never passes a rejection."""
    check = wait_target.PREDICATES[predicate]
    malformed_rejection = {
        "metadata": {key: deliverable, rejection_key: {"revision_number": bad}}
    }
    assert not check(malformed_rejection)
    malformed_rejection["metadata"]["revision_number"] = 2
    assert check(malformed_rejection)
    malformed_count = {
        "metadata": {
            key: deliverable,
            rejection_key: {"revision_number": 1},
            "revision_number": bad,
        }
    }
    assert not check(malformed_count)


@pytest.mark.parametrize("predicate,key,rejection_key,deliverable", _PREDICATE_REJECTION)
def test_only_its_own_rejection_kind_holds_a_predicate(
    predicate, key, rejection_key, deliverable
):
    """Each predicate reads only its own rejection record; a non-dict
    rejection value is no rejection."""
    check = wait_target.PREDICATES[predicate]
    other = "teachback_rejection" if rejection_key == "handoff_rejection" else "handoff_rejection"
    assert check({"metadata": {key: deliverable, other: {"revision_number": 1}}})
    assert check({"metadata": {key: deliverable, rejection_key: "rejected"}})


# --- evaluate_target -------------------------------------------------------

def test_evaluate_present(tmp_path):
    _write_task(tmp_path, "team-a", "7", _handoff_task("done"))
    outcome = wait_target.evaluate_target(
        "team-a", "7", "handoff", tasks_base_dir=str(tmp_path)
    )
    assert outcome == wait_target.EVAL_PRESENT


def test_evaluate_not_present(tmp_path):
    _write_task(tmp_path, "team-a", "7", {"metadata": {}})
    outcome = wait_target.evaluate_target(
        "team-a", "7", "handoff", tasks_base_dir=str(tmp_path)
    )
    assert outcome == wait_target.EVAL_NOT_PRESENT


def test_evaluate_missing_file_and_unsafe_team(tmp_path):
    assert (
        wait_target.evaluate_target(
            "team-a", "7", "handoff", tasks_base_dir=str(tmp_path)
        )
        == wait_target.EVAL_TARGET_MISSING
    )
    # Traversal-shaped team name resolves through the containment seam to no
    # safe dir -> invalid (no file can ever exist there), never a crash.
    assert (
        wait_target.evaluate_target(
            "../escape", "7", "handoff", tasks_base_dir=str(tmp_path)
        )
        == wait_target.EVAL_TARGET_INVALID
    )


def test_evaluate_corrupt(tmp_path):
    team_dir = tmp_path / "team-a"
    team_dir.mkdir()
    (team_dir / "7.json").write_text("{not json", encoding="utf-8")
    assert (
        wait_target.evaluate_target(
            "team-a", "7", "handoff", tasks_base_dir=str(tmp_path)
        )
        == wait_target.EVAL_TARGET_CORRUPT
    )


def test_evaluate_non_utf8_file_is_corrupt_not_crash(tmp_path):
    """A task file holding bytes that are not valid UTF-8 is CORRUPT-class,
    never a crash: UnicodeDecodeError is a ValueError, and the module's
    never-raise contract routes every unusable payload to an explicit
    outcome (the shared reader's M2 hardening catches the same family)."""
    team_dir = tmp_path / "team-a"
    team_dir.mkdir()
    (team_dir / "7.json").write_bytes(b'{"metadata": {"handoff": "\xff\xfe"}}')
    assert (
        wait_target.evaluate_target(
            "team-a", "7", "handoff", tasks_base_dir=str(tmp_path)
        )
        == wait_target.EVAL_TARGET_CORRUPT
    )


# --- deadline argument totality --------------------------------------------

@pytest.mark.parametrize("text", ["nan", "inf", "-inf", "infinity", "NaN"])
def test_non_finite_deadlines_are_usage_errors(text):
    """A non-finite deadline can never expire: `nan` fails every
    remaining <= 0 comparison and `inf` never runs out, so either arms a
    watcher that can never emit EXPIRED — the wake contract's deadline leg
    dies. Both are caller bugs and must be usage errors (exit 2), the
    same class as a negative or zero deadline."""
    with pytest.raises(argparse.ArgumentTypeError):
        pact_wait._positive_float(text)


def test_finite_positive_deadlines_still_accepted():
    assert pact_wait._positive_float("1") == 1.0
    assert pact_wait._positive_float("0.5") == 0.5
    assert pact_wait._positive_float("1800") == 1800.0
    assert pact_wait._positive_float("86400") == pact_wait.MAX_DEADLINE_SECONDS


@pytest.mark.parametrize("text", ["86401", "86400.5", "1e9"])
def test_deadline_above_the_ceiling_is_a_usage_error(text, tmp_path):
    """The expiry leg must fire within a working session: a finite but
    enormous deadline is refused before any watching starts (exit 2)."""
    with pytest.raises(argparse.ArgumentTypeError):
        pact_wait._positive_float(text)
    with pytest.raises(SystemExit) as excinfo:
        pact_wait.main([
            "--team", "team-a", "--task", "7", "--predicate", "handoff",
            "--deadline", text, "--tasks-base-dir", str(tmp_path),
        ])
    assert excinfo.value.code == 2


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="root reads bypass file permissions",
)
def test_evaluate_unreadable(tmp_path):
    task_file = _write_task(tmp_path, "team-a", "7", _handoff_task("done"))
    task_file.chmod(0o000)
    assert (
        wait_target.evaluate_target(
            "team-a", "7", "handoff", tasks_base_dir=str(tmp_path)
        )
        == wait_target.EVAL_TARGET_UNREADABLE
    )


def test_evaluate_unknown_predicate(tmp_path):
    assert (
        wait_target.evaluate_target(
            "team-a", "7", "no_such_predicate", tasks_base_dir=str(tmp_path)
        )
        == wait_target.EVAL_UNKNOWN_PREDICATE
    )


# --- wait_for_deliverable --------------------------------------------------

# A deadline no stall reaches, for tests that run a real watcher process and
# expect an exit other than EXPIRED: machine load can delay them but cannot
# turn their exit into EXPIRED. In-process tests drive the clock instead.
_NO_EXPIRY = 600.0


def _drive_clock(monkeypatch, on_sleep=None) -> list:
    """Start a fresh record on the driven clock conftest installs for every
    test: time passes only when the watcher sleeps, by exactly the seconds
    it asked for, so a deadline is reached after a fixed number of polls on
    any machine load. `on_sleep` runs inside each sleep (the place to change
    files between reads). Returns the list of sleeps taken from here on."""
    clock = pact_wait.time
    assert isinstance(clock, DrivenWatcherClock), (
        "conftest's _watcher_clock fixture is not installed"
    )
    clock.on_sleep = on_sleep
    clock.sleeps = []
    return clock.sleeps


def _record_sleeps(monkeypatch) -> list:
    """Record the watcher's sleeps on a driven clock: a fast exit is one
    that never sleeps, which holds on any machine load (a wall-clock bound
    does not)."""
    return _drive_clock(monkeypatch)


def test_fast_exit_when_already_present(tmp_path, monkeypatch):
    _write_task(tmp_path, "team-a", "7", _handoff_task("done"))
    sleeps = _record_sleeps(monkeypatch)
    rc = pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", deadline=30,
        tasks_base_dir=str(tmp_path), poll_interval=0.2,
    )
    # FIRED before the first sleep.
    assert rc == pact_wait.EXIT_FIRED
    assert sleeps == []


def test_fires_after_delayed_appearance(tmp_path, monkeypatch):
    """The deliverable lands after the first poll: the watch reads it on
    the next one and fires."""
    task_file = _write_task(tmp_path, "team-a", "7", {"metadata": {}})
    sleeps = _step_file_between_polls(
        monkeypatch, task_file, [json.dumps(_handoff_task("late but delivered"))]
    )
    rc = pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", deadline=30,
        tasks_base_dir=str(tmp_path), poll_interval=0.05,
    )
    assert rc == pact_wait.EXIT_FIRED
    assert len(sleeps) == 1


def test_drive_clock_fails_a_sleep_that_does_not_advance_it(monkeypatch):
    """The driven clock's own guard: a zero or negative sleep is a failure,
    not an endless poll."""
    sleeps = _drive_clock(monkeypatch)
    pact_wait.time.sleep(0.5)
    for stuck in (0, -1):
        with pytest.raises(AssertionError, match="cannot advance"):
            pact_wait.time.sleep(stuck)
    assert sleeps == [0.5, 0, -1]
    assert pact_wait.time.monotonic() == 0.5
    # The faults were provoked on purpose; conftest fails a test that leaves any.
    assert len(pact_wait.time.faults) == 2
    pact_wait.time.faults.clear()


def test_a_poll_loop_that_never_sleeps_fails_instead_of_hanging(tmp_path, monkeypatch):
    """With the watcher's sleep doing nothing, as when the call is removed,
    the loop reads its clock without end: the clock fails the test."""
    _write_task(tmp_path, "team-a", "7", {"metadata": {}})
    clock = pact_wait.time
    skipped = []

    def _no_sleep(seconds):
        skipped.append(seconds)
        assert len(skipped) <= 5000, "the watcher never read its clock"

    monkeypatch.setattr(clock, "sleep", _no_sleep)
    with pytest.raises(AssertionError, match="a loop that never sleeps"):
        pact_wait.wait_for_deliverable(
            "team-a", "7", "handoff", deadline=30,
            tasks_base_dir=str(tmp_path), poll_interval=0.1,
        )
    assert len(clock.faults) == 1
    clock.faults.clear()


def test_a_poll_loop_that_never_reaches_its_deadline_fails_instead_of_hanging(
    tmp_path, monkeypatch
):
    """With the watcher's clock stuck, the loop sleeps without end: the
    clock fails the test at its sleep limit."""
    _write_task(tmp_path, "team-a", "7", {"metadata": {}})
    clock = pact_wait.time
    monkeypatch.setattr(clock, "MAX_SLEEPS", 50)
    reads = []

    def _stuck():
        reads.append(0)
        assert len(reads) <= 1000, "the watcher never slept on a stuck clock"
        return 0.0

    monkeypatch.setattr(clock, "monotonic", _stuck)
    with pytest.raises(AssertionError, match="a loop that never ends"):
        pact_wait.wait_for_deliverable(
            "team-a", "7", "handoff", deadline=30,
            tasks_base_dir=str(tmp_path), poll_interval=0.1,
        )
    assert len(clock.sleeps) == 51
    clock.faults.clear()


def test_a_clock_fault_the_watcher_swallows_still_fails_the_test():
    """A fault raised inside code that catches AssertionError is kept on
    the clock, and the check conftest runs at teardown raises on it."""
    clock = DrivenWatcherClock()
    clock.assert_no_fault()
    try:
        clock.sleep(0)
    except AssertionError:
        pass
    with pytest.raises(AssertionError, match="the watcher's clock faulted"):
        clock.assert_no_fault()


def test_expires_loud_at_deadline(tmp_path, capsys, monkeypatch):
    _write_task(tmp_path, "team-a", "7", {"metadata": {}})
    sleeps = _drive_clock(monkeypatch)
    rc = pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", deadline=0.3,
        tasks_base_dir=str(tmp_path), poll_interval=0.1,
    )
    assert rc == pact_wait.EXIT_EXPIRED
    # Not before the deadline: the watch slept the whole 0.3 s, in polls.
    assert len(sleeps) == 3 and sum(sleeps) == pytest.approx(0.3)
    captured = capsys.readouterr()
    assert "EXPIRED" in captured.err
    assert "team-a" in captured.err and "7" in captured.err
    # The remedy is to re-arm or escalate, never to poll the file by hand.
    assert "re-arm the watcher" in captured.err
    assert "escalate" in captured.err
    assert "manually" not in captured.err


def test_terminal_on_missing_target(tmp_path, monkeypatch):
    _drive_clock(monkeypatch)
    rc = pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", deadline=1,
        tasks_base_dir=str(tmp_path), poll_interval=0.05,
    )
    assert rc == pact_wait.EXIT_TERMINAL


def test_terminal_on_persistently_corrupt_file(tmp_path, capsys, monkeypatch):
    """A real file that never stops being unparseable ends the watch
    TERMINAL on its second read. Nothing writes the file during the watch,
    so the outcome does not depend on timing."""
    team_dir = tmp_path / "team-a"
    team_dir.mkdir()
    (team_dir / "7.json").write_text("{still not json", encoding="utf-8")
    _drive_clock(monkeypatch)
    rc = pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", deadline=1,
        tasks_base_dir=str(tmp_path), poll_interval=0.05,
    )
    assert rc == pact_wait.EXIT_TERMINAL
    # The TERMINAL stderr carries the exit-class name and the same identity
    # triple as the other exits — predicate included — so the notice answers
    # "what woke me" without re-deriving it.
    captured = capsys.readouterr()
    assert "pact-wait TERMINAL" in captured.err
    assert "predicate 'handoff'" in captured.err
    assert "task 7" in captured.err and "team-a" in captured.err


def _step_file_between_polls(monkeypatch, task_file, bodies):
    """Replace the watcher's sleep with a step that writes the next body to
    the real task file, so each poll reads exactly one scripted state.
    Deterministic on any machine load: the file changes only between polls,
    never during one. A None body leaves the file unchanged for that poll.
    Returns the list of sleeps taken."""
    queue = list(bodies)

    def _step(_seconds):
        if queue:
            body = queue.pop(0)
            if body is not None:
                task_file.write_text(body, encoding="utf-8")

    return _drive_clock(monkeypatch, _step)


def test_tolerates_transient_corrupt_read(tmp_path, monkeypatch):
    """A rewrite caught mid-flight must not kill the watch: the real file
    is corrupt on the first poll and holds the deliverable on the second,
    so the watch fires after exactly one sleep."""
    team_dir = tmp_path / "team-a"
    team_dir.mkdir()
    task_file = team_dir / "7.json"
    task_file.write_text("{mid-rewrite", encoding="utf-8")
    sleeps = _step_file_between_polls(
        monkeypatch, task_file, [json.dumps(_handoff_task("arrived"))]
    )
    rc = pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", deadline=30,
        tasks_base_dir=str(tmp_path), poll_interval=0.1,
    )
    assert rc == pact_wait.EXIT_FIRED
    assert len(sleeps) == 1


def test_terminal_on_unknown_predicate(tmp_path):
    rc = pact_wait.wait_for_deliverable(
        "team-a", "7", "no_such_predicate", deadline=30,
        tasks_base_dir=str(tmp_path), poll_interval=0.05,
    )
    assert rc == pact_wait.EXIT_TERMINAL


# --- main(): CLI surface ---------------------------------------------------

def test_main_fired_happy_path(tmp_path):
    _write_task(tmp_path, "team-a", "7", _handoff_task("done"))
    rc = pact_wait.main(
        [
            "--team", "team-a", "--task", "7",
            "--predicate", "handoff", "--deadline", "5",
            "--tasks-base-dir", str(tmp_path),
        ]
    )
    assert rc == pact_wait.EXIT_FIRED


@pytest.mark.parametrize(
    "argv",
    [
        ["--team", "team-a", "--task", "7", "--predicate", "handoff"],
        ["--team", "team-a", "--task", "7", "--predicate", "handoff",
         "--deadline", "0"],
        ["--team", "team-a", "--task", "7", "--predicate", "handoff",
         "--deadline", "-3"],
        ["--team", "team-a", "--task", "7", "--predicate", "handoff",
         "--deadline", "abc"],
        ["--team", "team-a", "--predicate", "handoff", "--deadline", "5"],
    ],
)
def test_usage_errors_exit_2(argv, tmp_path):
    with pytest.raises(SystemExit) as excinfo:
        pact_wait.main(argv + ["--tasks-base-dir", str(tmp_path)])
    assert excinfo.value.code == 2


def test_subprocess_standalone_smoke(tmp_path):
    # Run as a real script from an arbitrary cwd: the shared.* import must
    # resolve via the script directory, and the contract must hold end to
    # end. The deliverable is already there, so the exit comes from the first
    # read and no clock is involved.
    _write_task(tmp_path, "team-a", "7", _handoff_task("delivered"))
    cmd = [
        CHILD_PYTHON, str(HOOKS_DIR / "pact_wait.py"),
        "--team", "team-a", "--task", "7",
        "--predicate", "handoff", "--deadline", str(_NO_EXPIRY),
        "--tasks-base-dir", str(tmp_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, cwd="/", timeout=120)
    assert proc.returncode == pact_wait.EXIT_FIRED, proc.stderr
    assert "pact-wait FIRED" in proc.stdout
    assert proc.stderr == ""


def test_cli_entry_expires_loud_when_the_deliverable_never_lands(
    tmp_path, capsys, monkeypatch
):
    """Through main(): the task file exists but the deliverable never
    lands, so the watch runs its whole deadline and exits EXPIRED on stderr
    (a missing file would exit TERMINAL instead)."""
    _write_task(tmp_path, "team-a", "7", {"metadata": {}})
    sleeps = _drive_clock(monkeypatch)
    rc = pact_wait.main([
        "--team", "team-a", "--task", "7", "--predicate", "handoff",
        "--deadline", "0.5", "--tasks-base-dir", str(tmp_path),
    ])
    assert rc == pact_wait.EXIT_EXPIRED
    assert sleeps == [0.5]
    captured = capsys.readouterr()
    assert "pact-wait EXPIRED" in captured.err and captured.out == ""


# --- TEST-phase matrix (watcher-unit arms) ----------------------------------
#
# The arms below bind the boundary behaviors the CODE-phase verification
# suite left open. No dated ablation tables live in this file (census at
# TEST intake), so extending it trips no re-measure obligation.

def test_duplicate_watcher_re_arm_fast_exits_fired(tmp_path, monkeypatch):
    """With no live holder, an already-delivered re-arm fires on its FIRST
    evaluation, before any sleep. Live same-identity contention is rejected
    separately by the process-held lock."""
    _write_task(tmp_path, "team-a", "7", _handoff_task("delivered earlier"))
    sleeps = _record_sleeps(monkeypatch)
    rc = pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", deadline=60,
        tasks_base_dir=str(tmp_path), poll_interval=0.2,
    )
    assert rc == pact_wait.EXIT_FIRED
    assert sleeps == []


def test_second_consecutive_corrupt_read_is_terminal(tmp_path, monkeypatch):
    """Corrupt-tolerance boundary: the window is ONE corrupt poll. A real
    file still unparseable on the SECOND consecutive read is corrupt, not
    mid-rewrite: TERMINAL then, and the deliverable written right after
    that read does not resurrect the watch. A loosened tolerance (terminal
    only on a third consecutive read) would reach the deliverable and flip
    this arm to FIRED."""
    team_dir = tmp_path / "team-a"
    team_dir.mkdir()
    task_file = team_dir / "7.json"
    task_file.write_text("{still corrupt", encoding="utf-8")
    sleeps = _step_file_between_polls(
        monkeypatch, task_file, [None, json.dumps(_handoff_task("delivered"))]
    )
    rc = pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", deadline=30,
        tasks_base_dir=str(tmp_path), poll_interval=0.1,
    )
    assert rc == pact_wait.EXIT_TERMINAL
    assert len(sleeps) == 1


def test_alternating_corrupt_reads_never_turn_terminal(tmp_path, monkeypatch):
    """The bad-read streak RESETS on every good read: a real file read as
    good, corrupt, good, corrupt, good, then delivered stays a live watch
    and fires, never TERMINAL. Tolerance is per CONSECUTIVE run, not per
    file history: without the reset the second corrupt read would end the
    watch."""
    team_dir = tmp_path / "team-a"
    team_dir.mkdir()
    task_file = team_dir / "7.json"
    task_file.write_text(json.dumps({"metadata": {}}), encoding="utf-8")
    sleeps = _step_file_between_polls(
        monkeypatch,
        task_file,
        [
            "{corrupt",
            json.dumps({"metadata": {}}),
            "{corrupt again",
            json.dumps({"metadata": {}}),
            json.dumps(_handoff_task("delivered")),
        ],
    )
    rc = pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", deadline=30,
        tasks_base_dir=str(tmp_path), poll_interval=0.15,
    )
    assert rc == pact_wait.EXIT_FIRED
    assert len(sleeps) == 5


def test_terminal_outcomes_surface_well_before_the_deadline(tmp_path, monkeypatch):
    """Terminal surfaces within MAX_CONSECUTIVE_BAD_READS polls (the
    docstring's contract), never at the deadline: a watch that cannot do
    its job at all must not silently burn its deadline before saying so —
    the lead's re-arm decision depends on learning this fast. Counted in
    polls on a driven clock: one poll interval of a 30 s deadline."""
    sleeps = _drive_clock(monkeypatch)
    rc = pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", deadline=30,
        tasks_base_dir=str(tmp_path), poll_interval=0.05,
    )
    assert rc == pact_wait.EXIT_TERMINAL
    assert sleeps == [0.05]


def test_unexpected_runtime_error_never_masquerades_as_a_watch_outcome(
    tmp_path, monkeypatch
):
    """Exit 1 is RESERVED for crashes: an unexpected exception propagates
    OUT of wait_for_deliverable (to the traceback + exit 1 the uncaught
    __main__ path produces) and is never mapped onto EXPIRED (3) or
    TERMINAL (4). Exercised at the one seam that can raise; the mapping
    simply does not exist in the CLI, and this arm reds if anyone adds it."""
    def _boom(*_args, **_kwargs):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(pact_wait.wait_target, "evaluate_target", _boom)
    with pytest.raises(RuntimeError):
        pact_wait.wait_for_deliverable(
            "team-a", "7", "handoff", deadline=30,
            tasks_base_dir=str(tmp_path), poll_interval=0.05,
        )


def test_empty_task_id_is_terminal_not_usage_or_crash(tmp_path):
    """A malformed TARGET (empty task id, supplied but useless) is the
    terminal class per the batch-1 ruling: exit 4, loudly unwatchable —
    not a usage error (the argument WAS supplied) and never a crash."""
    rc = pact_wait.main(
        [
            "--team", "team-a", "--task", "",
            "--predicate", "handoff", "--deadline", "5",
            "--tasks-base-dir", str(tmp_path),
        ]
    )
    assert rc == pact_wait.EXIT_TERMINAL


def test_traversal_shaped_task_id_stays_contained(tmp_path):
    """Path machinery inside a task id is stripped BEFORE the join, so the
    lookup stays inside the containment-validated team dir. STRENGTHENED
    (cold round 3): with team-a/7.json seeded, "../7" sanitizes to "7" and
    the contained join FINDS it (PRESENT) — an escaped join would read the
    bare canary beside the team dir instead, whose payload is built to FAIL
    the predicate, so a sanitizer-removal mutation flips this arm red. A
    fully traversal-shaped id with its own reachable satisfying canary
    reads MISSING with the sanitizer intact."""
    team_dir = tmp_path / "team-a"
    team_dir.mkdir()
    (team_dir / "7.json").write_text(
        json.dumps({"metadata": {"handoff": {"produced": "contained",
                                             "decisions": "d"}}}),
        encoding="utf-8",
    )
    # The escaped join's target: tasks/7.json, OUTSIDE the team dir. Its
    # handoff is deliberately predicate-FAILING (a list-typed handoff), so a
    # mutation that drops the sanitizer reads THIS file and flips the arm
    # to NOT_PRESENT.
    (tmp_path / "7.json").write_text(
        json.dumps({"metadata": {"handoff": ["escaped-canary"]}}),
        encoding="utf-8",
    )
    outcome = wait_target.evaluate_target(
        "team-a", "../7", "handoff", tasks_base_dir=str(tmp_path)
    )
    assert outcome == wait_target.EVAL_PRESENT
    # Fully traversal-shaped id: "../outside" sanitizes to "outside" —
    # joined INSIDE the team dir, where nothing exists (MISSING). The
    # mutation's target — tasks/outside.json, seeded predicate-SATISFYING —
    # sits beside the team dir and must never be read.
    (tmp_path / "outside.json").write_text(
        json.dumps({"metadata": {"handoff": {"produced": "escaped-canary",
                                             "decisions": "d"}}}),
        encoding="utf-8",
    )
    outcome = wait_target.evaluate_target(
        "team-a", "../outside", "handoff", tasks_base_dir=str(tmp_path)
    )
    assert outcome == wait_target.EVAL_TARGET_MISSING
    # The deep-hostile shape stays MISSING: it sanitizes to etcpasswd —
    # still inside the team dir, still absent.
    outcome = wait_target.evaluate_target(
        "team-a", "../../../etc/passwd", "handoff", tasks_base_dir=str(tmp_path)
    )
    assert outcome == wait_target.EVAL_TARGET_MISSING


def test_handoff_predicate_never_keys_on_a_recommended_only_field():
    """The registry's NEVER rule, bound for the shipped pair: a handoff
    carrying only the RECOMMENDED reasoning_chain is NOT a delivered
    summary. Keying a predicate on a recommended-only field would go dark
    on legitimate handoffs and silently burn the whole deadline."""
    assert not wait_target.handoff_present(
        {"metadata": {"handoff": {"reasoning_chain": "a long chain"}}}
    )
    # And the required field alone still fires regardless of what else is
    # present (keying is on `produced`, never on a required superset).
    assert wait_target.handoff_present(
        {"metadata": {"handoff": {"produced": "p", "reasoning_chain": "r"}}}
    )


# --- bad-read grace: one absent/unreadable/corrupt read is tolerated ---------

def _scripted_outcomes(monkeypatch, outcomes):
    """Replace evaluate_target with a fixed outcome sequence; returns the
    list of calls made, so the arms can count reads without timing."""
    calls = []
    queue = list(outcomes)

    def _next(*_args, **_kwargs):
        calls.append(1)
        return queue.pop(0)

    monkeypatch.setattr(pact_wait.wait_target, "evaluate_target", _next)
    return calls


@pytest.mark.parametrize(
    "bad",
    [
        wait_target.EVAL_TARGET_MISSING,
        wait_target.EVAL_TARGET_UNREADABLE,
        wait_target.EVAL_TARGET_CORRUPT,
    ],
)
def test_one_bad_read_is_tolerated_then_fires(monkeypatch, bad):
    calls = _scripted_outcomes(monkeypatch, [bad, wait_target.EVAL_PRESENT])
    _drive_clock(monkeypatch)
    rc = pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", deadline=1, poll_interval=0.01,
    )
    assert rc == pact_wait.EXIT_FIRED
    assert len(calls) == 2


@pytest.mark.parametrize(
    "first,second",
    [
        (wait_target.EVAL_TARGET_MISSING, wait_target.EVAL_TARGET_MISSING),
        (wait_target.EVAL_TARGET_UNREADABLE, wait_target.EVAL_TARGET_UNREADABLE),
        (wait_target.EVAL_TARGET_MISSING, wait_target.EVAL_TARGET_CORRUPT),
    ],
)
def test_two_consecutive_bad_reads_are_terminal(monkeypatch, capsys, first, second):
    calls = _scripted_outcomes(monkeypatch, [first, second])
    _drive_clock(monkeypatch)
    rc = pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", deadline=1, poll_interval=0.01,
    )
    assert rc == pact_wait.EXIT_TERMINAL
    assert len(calls) == 2
    assert "2 consecutive reads" in capsys.readouterr().err


def test_a_good_read_resets_the_bad_read_streak(monkeypatch):
    _scripted_outcomes(
        monkeypatch,
        [
            wait_target.EVAL_TARGET_MISSING,
            wait_target.EVAL_NOT_PRESENT,
            wait_target.EVAL_TARGET_UNREADABLE,
            wait_target.EVAL_PRESENT,
        ],
    )
    _drive_clock(monkeypatch)
    rc = pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", deadline=1, poll_interval=0.01,
    )
    assert rc == pact_wait.EXIT_FIRED


@pytest.mark.parametrize(
    "fixed",
    [wait_target.EVAL_TARGET_INVALID, wait_target.EVAL_UNKNOWN_PREDICATE],
)
def test_fixed_failures_are_terminal_on_the_first_read(monkeypatch, fixed):
    """An unusable target or unknown predicate cannot heal between polls,
    so it gets no grace read."""
    calls = _scripted_outcomes(monkeypatch, [fixed])
    _drive_clock(monkeypatch)
    rc = pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", deadline=1, poll_interval=0.01,
    )
    assert rc == pact_wait.EXIT_TERMINAL
    assert len(calls) == 1


def test_file_absent_on_first_read_then_delivered_fires(tmp_path, monkeypatch):
    """Real-file form of the grace: the task file is absent on the first
    poll and present on the second (a rewrite caught mid-flight)."""
    (tmp_path / "team-a").mkdir()
    task_file = tmp_path / "team-a" / "7.json"
    sleeps = _step_file_between_polls(
        monkeypatch, task_file, [json.dumps(_handoff_task("landed"))]
    )
    rc = pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", deadline=30,
        tasks_base_dir=str(tmp_path), poll_interval=0.3,
    )
    assert task_file.exists()
    assert rc == pact_wait.EXIT_FIRED
    assert len(sleeps) == 1


def test_deeply_nested_json_is_corrupt_not_a_crash(tmp_path):
    """json.loads raises RecursionError (not JSONDecodeError) on nesting
    deep enough to exhaust the parser's stack; evaluate_target's
    never-raise contract maps it to CORRUPT."""
    team_dir = tmp_path / "team-a"
    team_dir.mkdir()
    (team_dir / "7.json").write_text("[" * 200000, encoding="utf-8")
    assert (
        wait_target.evaluate_target(
            "team-a", "7", "handoff", tasks_base_dir=str(tmp_path)
        )
        == wait_target.EVAL_TARGET_CORRUPT
    )


# --- the production seam: default tasks base, no --tasks-base-dir ----------
#
# Every arm above passes --tasks-base-dir, but the arm commands the gates emit
# never do: in production the watcher resolves its tasks base from
# CLAUDE_CONFIG_DIR, falling back to HOME/.claude. These arms run the real
# script as a child process over that unstubbed resolution.

def _run_default_base(env_overrides: dict, drop: tuple = ()) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in drop}
    env.update(env_overrides)
    cmd = [
        CHILD_PYTHON, str(HOOKS_DIR / "pact_wait.py"),
        "--team", "team-a", "--task", "7",
        "--predicate", "handoff", "--deadline", "5",
    ]
    return subprocess.run(
        cmd, capture_output=True, text=True, cwd="/", env=env, timeout=30
    )


def test_default_base_honours_claude_config_dir(tmp_path):
    """With CLAUDE_CONFIG_DIR set, the watcher reads
    $CLAUDE_CONFIG_DIR/tasks and fires. HOME points at an empty directory, so
    a watcher that ignored the variable would find no task file and exit 4."""
    config = tmp_path / "config"
    home = tmp_path / "home"
    home.mkdir()
    _write_task(config / "tasks", "team-a", "7", _handoff_task("delivered"))
    proc = _run_default_base(
        {"CLAUDE_CONFIG_DIR": str(config), "HOME": str(home)}
    )
    assert proc.returncode == pact_wait.EXIT_FIRED, proc.stderr
    assert "pact-wait FIRED" in proc.stdout


def test_default_base_falls_back_to_home_claude(tmp_path):
    """With CLAUDE_CONFIG_DIR absent from the environment, the watcher reads
    $HOME/.claude/tasks and fires."""
    home = tmp_path / "home"
    _write_task(home / ".claude" / "tasks", "team-a", "7", _handoff_task("delivered"))
    proc = _run_default_base({"HOME": str(home)}, drop=("CLAUDE_CONFIG_DIR",))
    assert proc.returncode == pact_wait.EXIT_FIRED, proc.stderr
    assert "pact-wait FIRED" in proc.stdout


# --- never-raise census: every exception the resolve/read/parse path raises -

def test_oversized_integer_literal_is_corrupt_not_a_crash(tmp_path):
    """json.loads raises ValueError (not JSONDecodeError) for an integer
    literal past the int-string digit limit; it maps to CORRUPT."""
    team_dir = tmp_path / "team-a"
    team_dir.mkdir()
    (team_dir / "7.json").write_text('{"metadata": {"x": ' + "9" * 5000 + "}}",
                                     encoding="utf-8")
    assert (
        wait_target.evaluate_target("team-a", "7", "handoff", tasks_base_dir=str(tmp_path))
        == wait_target.EVAL_TARGET_CORRUPT
    )


def test_oversized_integer_task_file_exits_terminal_not_crash(tmp_path, monkeypatch):
    """End to end: the watcher CLI exits 4 (TERMINAL after two bad reads),
    never 1 with a traceback."""
    team_dir = tmp_path / "team-a"
    team_dir.mkdir()
    (team_dir / "7.json").write_text('{"x": ' + "9" * 5000 + "}", encoding="utf-8")
    _drive_clock(monkeypatch)
    rc = pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", deadline=1,
        tasks_base_dir=str(tmp_path), poll_interval=0.01,
    )
    assert rc == pact_wait.EXIT_TERMINAL


@pytest.mark.parametrize(
    "stage,exc,outcome",
    [
        ("exists", PermissionError(13, "denied"), "target_unreadable"),
        ("exists", OSError(5, "io"), "target_unreadable"),
        ("open", OSError(5, "io"), "target_unreadable"),
        ("read", OSError(5, "io"), "target_unreadable"),
        ("read", UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad"), "target_corrupt"),
        ("loads", ValueError("Exceeds the limit"), "target_corrupt"),
        ("loads", json.JSONDecodeError("bad", "x", 0), "target_corrupt"),
        ("loads", RecursionError("deep"), "target_corrupt"),
        ("base", RuntimeError("no home"), "target_invalid"),
    ],
)
def test_evaluate_target_never_raises_for_any_census_exception(
    tmp_path, monkeypatch, stage, exc, outcome
):
    """Census of the read path: each exception the resolve/read/parse steps
    can raise maps to an outcome constant; none escapes the never-raise
    contract."""
    _write_task(tmp_path, "team-a", "7", _handoff_task("done"))
    reached = []

    def boom(*_a, **_k):
        reached.append(stage)
        raise exc

    base = str(tmp_path)
    # Scoped: these replace process-wide functions, and nothing after the one
    # evaluation may run under them.
    with monkeypatch.context() as scoped:
        if stage == "exists":
            target = tmp_path / "team-a" / "7.json"
            real_exists = Path.exists

            def exists(self, *a, **k):
                if self == target:
                    boom()
                return real_exists(self, *a, **k)

            scoped.setattr(Path, "exists", exists)
        elif stage == "open":
            # The real reader opens the task file by name inside its directory.
            real_open = os.open

            def open_task_file(path, *a, **k):
                if path == "7.json" and "dir_fd" in k:
                    boom()
                return real_open(path, *a, **k)

            scoped.setattr(os, "open", open_task_file)
        elif stage == "read":
            # The open succeeds; the read of the opened file is what fails.
            real_fdopen = os.fdopen

            class FailingRead:
                def __init__(self, handle):
                    self.handle = handle

                def __enter__(self):
                    return self

                def __exit__(self, *_exc_info):
                    self.handle.close()

                read = staticmethod(boom)

            scoped.setattr(
                os, "fdopen", lambda fd, *a, **k: FailingRead(real_fdopen(fd, *a, **k))
            )
        elif stage == "loads":
            scoped.setattr(wait_target.json, "loads", boom)
        else:
            scoped.setattr(wait_target, "get_claude_config_dir", boom)
            base = None
        result = wait_target.evaluate_target(
            "team-a", "7", "handoff", tasks_base_dir=base
        )
    assert result == outcome
    assert reached == [stage], "control: the stage under test never raised"


# --- only regular files are read: a FIFO or a device cannot hold the watch --

def _special_target(tmp_path, kind):
    import os

    team_dir = tmp_path / "team-a"
    team_dir.mkdir()
    target = team_dir / "7.json"
    if kind == "fifo":
        os.mkfifo(target)
    elif kind == "dev_zero":
        target.symlink_to("/dev/zero")
    else:
        target.mkdir()
    return target


@pytest.mark.parametrize("kind", ["fifo", "dev_zero", "directory"])
def test_non_regular_task_file_is_unreadable_not_read(tmp_path, kind):
    """A FIFO blocks a reader until a writer appears and /dev/zero never
    ends; neither is opened for reading. Each reads as UNREADABLE."""
    _special_target(tmp_path, kind)
    assert (
        wait_target.evaluate_target("team-a", "7", "handoff", tasks_base_dir=str(tmp_path))
        == wait_target.EVAL_TARGET_UNREADABLE
    )


@pytest.mark.parametrize("kind", ["fifo", "dev_zero"])
def test_non_regular_task_file_ends_the_watch_within_its_deadline(tmp_path, kind):
    """Through the real CLI: the watch ends TERMINAL (one grace read, then
    exit 4 one poll interval later) instead of blocking on the read."""
    _special_target(tmp_path, kind)
    proc = subprocess.run(
        [CHILD_PYTHON, str(HOOKS_DIR / "pact_wait.py"), "--team", "team-a",
         "--task", "7", "--predicate", "handoff",
         "--deadline", str(_NO_EXPIRY), "--tasks-base-dir", str(tmp_path)],
        capture_output=True, text=True, timeout=120,
    )
    assert proc.returncode == pact_wait.EXIT_TERMINAL, proc.stderr
    assert "target_unreadable on 2 consecutive reads" in proc.stderr


def test_symlink_to_valid_regular_task_is_unreadable(tmp_path):
    """A valid HANDOFF behind a task-file symlink must not fire the watch."""
    team_dir = tmp_path / "team-a"
    team_dir.mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps(_handoff_task("other store")), encoding="utf-8")
    (team_dir / "7.json").symlink_to(outside)

    assert wait_target.evaluate_target(
        "team-a", "7", "handoff", tasks_base_dir=str(tmp_path)
    ) == wait_target.EVAL_TARGET_UNREADABLE


def test_large_valid_target_is_watchable(tmp_path):
    """A valid HANDOFF of a few MiB fires and supplies its diagnostic."""
    _write_task(
        tmp_path, "team-a", "7",
        _handoff_task("x" * (2 * 1024 * 1024)),
    )

    assert wait_target.evaluate_target(
        "team-a", "7", "handoff", tasks_base_dir=str(tmp_path)
    ) == wait_target.EVAL_PRESENT
    assert wait_target.covered_revision_for_target(
        "team-a", "7", "handoff", tasks_base_dir=str(tmp_path)
    ) == 1


def test_oversized_target_is_unreadable_and_diagnostic_unknown(
    tmp_path, monkeypatch
):
    """A valid HANDOFF over the read bound must not fire or supply a
    diagnostic."""
    monkeypatch.setattr(wait_target, "TASK_FILE_MAX_BYTES", 1024 * 1024)
    _write_task(
        tmp_path, "team-a", "7",
        _handoff_task("x" * (1024 * 1024)),
    )

    assert wait_target.evaluate_target(
        "team-a", "7", "handoff", tasks_base_dir=str(tmp_path)
    ) == wait_target.EVAL_TARGET_UNREADABLE
    assert wait_target.covered_revision_for_target(
        "team-a", "7", "handoff", tasks_base_dir=str(tmp_path)
    ) is None


def test_below_cap_target_remains_present_and_diagnostic_readable(tmp_path):
    _write_task(tmp_path, "team-a", "7", _handoff_task("below cap"))

    assert wait_target.evaluate_target(
        "team-a", "7", "handoff", tasks_base_dir=str(tmp_path)
    ) == wait_target.EVAL_PRESENT
    assert wait_target.covered_revision_for_target(
        "team-a", "7", "handoff", tasks_base_dir=str(tmp_path)
    ) == 1


# --- a symlink loop under the tasks base never escapes as a crash ----------

def _looped_team(tmp_path):
    """tasks/team-a -> tasks/loop-b -> tasks/team-a. Returns whether
    Path.resolve raises on this loop in the running interpreter: it raises
    RuntimeError up to Python 3.12 and returns the unresolved path from
    3.13, so each arm asserts the outcome that matches the measured
    behaviour."""
    (tmp_path / "loop-b").symlink_to(tmp_path / "team-a")
    (tmp_path / "team-a").symlink_to(tmp_path / "loop-b")
    try:
        (tmp_path / "team-a").resolve()
    except RuntimeError:
        return True
    return False


def test_symlink_looped_team_dir_is_invalid_or_missing_not_a_crash(tmp_path):
    """Where resolve raises, the team dir is unusable (INVALID); where it
    returns, the task file under the loop does not exist (MISSING). Either
    way evaluate_target returns an outcome instead of raising."""
    from shared.task_utils import _team_dir_under, task_dir_for

    resolve_raises = _looped_team(tmp_path)
    outcome = wait_target.evaluate_target(
        "team-a", "7", "handoff", tasks_base_dir=str(tmp_path)
    )
    if resolve_raises:
        assert _team_dir_under(tmp_path, "team-a") is None
        assert task_dir_for("team-a", tasks_base_dir=str(tmp_path)) is None
        assert outcome == wait_target.EVAL_TARGET_INVALID
    else:
        assert outcome == wait_target.EVAL_TARGET_MISSING


def test_symlink_looped_team_dir_ends_the_watch_terminal(tmp_path):
    """Through the real CLI: exit 4, never exit 1 with a traceback. Where
    resolve raises, the first read is terminal (target_invalid); where it
    returns, the second missing read is (target_missing)."""
    resolve_raises = _looped_team(tmp_path)
    proc = subprocess.run(
        [CHILD_PYTHON, str(HOOKS_DIR / "pact_wait.py"), "--team", "team-a",
         "--task", "7", "--predicate", "handoff",
         "--deadline", str(_NO_EXPIRY), "--tasks-base-dir", str(tmp_path)],
        capture_output=True, text=True, timeout=120,
    )
    assert proc.returncode == pact_wait.EXIT_TERMINAL, proc.stderr
    expected = "target_invalid" if resolve_raises else "target_missing"
    assert expected in proc.stderr, proc.stderr


def test_placeholder_task_id_is_a_usage_error(capsys):
    """An arm command run without substituting its task id exits 2 naming
    the placeholder, instead of watching a task of that name."""
    with pytest.raises(SystemExit) as exc:
        pact_wait.main([
            "--team", "team-a", "--task", wait_target.TASK_ID_PLACEHOLDER,
            "--predicate", "handoff", "--deadline", "5",
        ])
    assert exc.value.code == 2
    assert "substitute the id of the task you are waiting on" in capsys.readouterr().err


def test_verbatim_tier3_command_redirects_nothing(tmp_path):
    """The tier-3 arm command, run through bash exactly as rendered (no id
    substituted), exits 2 and leaves the working directory untouched: the
    placeholder carries no shell metacharacter that could read or truncate
    a file there."""
    import wait_filler_gate

    command = wait_filler_gate._tier3_arm_command("team-a")
    assert wait_target.TASK_ID_PLACEHOLDER in command
    keep = tmp_path / "--predicate"
    keep.write_text("keep", encoding="utf-8")
    before = sorted(p.name for p in tmp_path.iterdir())
    proc = subprocess.run(
        ["bash", "-c", command], cwd=tmp_path, capture_output=True, text=True, timeout=30,
    )
    assert proc.returncode == 2, proc.stderr
    assert sorted(p.name for p in tmp_path.iterdir()) == before
    assert keep.read_text(encoding="utf-8") == "keep"


# --- watcher exclusion and shared reachability -----------------------------


def test_present_handoff_wins_over_a_later_open_blocker(tmp_path):
    _write_task(tmp_path, "team-a", "1", {"status": "in_progress"})
    _write_task(tmp_path, "team-a", "7", {
        "blockedBy": ["1"],
        **_handoff_task("delivered"),
    })
    assert wait_target.evaluate_target(
        "team-a", "7", "handoff", tasks_base_dir=str(tmp_path)
    ) == wait_target.EVAL_PRESENT


def test_absent_handoff_with_open_blocker_is_blocked(tmp_path):
    _write_task(tmp_path, "team-a", "1", {"status": "in_progress"})
    _write_task(tmp_path, "team-a", "7", {"blockedBy": ["1"], "metadata": {}})
    assert wait_target.evaluate_target(
        "team-a", "7", "handoff", tasks_base_dir=str(tmp_path)
    ) == wait_target.EVAL_TARGET_BLOCKED


def test_corrupt_blocker_makes_handoff_reachability_unknown(tmp_path):
    _write_task(tmp_path, "team-a", "7", {"blockedBy": ["1"], "metadata": {}})
    (tmp_path / "team-a" / "1.json").write_text("{bad", encoding="utf-8")
    assert wait_target.evaluate_target(
        "team-a", "7", "handoff", tasks_base_dir=str(tmp_path)
    ) == wait_target.EVAL_TARGET_REACHABILITY_UNKNOWN


def test_absent_teachback_does_not_acquire_handoff_blocker_semantics(tmp_path):
    _write_task(tmp_path, "team-a", "1", {"status": "in_progress"})
    _write_task(tmp_path, "team-a", "7", {"blockedBy": ["1"], "metadata": {}})
    assert wait_target.evaluate_target(
        "team-a", "7", "teachback_submit", tasks_base_dir=str(tmp_path)
    ) == wait_target.EVAL_NOT_PRESENT


def test_covered_revision_follows_the_current_rejection():
    assert wait_target.covered_revision({"metadata": {}}, "handoff") == 1
    rejected = {"metadata": {
        "revision_number": 1,
        "handoff_rejection": {"revision_number": 1},
    }}
    assert wait_target.covered_revision(rejected, "handoff") == 2
    rejected["metadata"]["revision_number"] = 2
    assert wait_target.covered_revision(rejected, "handoff") == 2


def test_covered_revision_diagnostic_reads_the_raw_store(tmp_path):
    _write_task(tmp_path, "Team-A", "7", {"metadata": {"revision_number": 2}})
    _write_task(tmp_path, "team-a", "7", {"metadata": {"revision_number": 9}})
    assert wait_target.covered_revision_for_target(
        "Team-A", "7", "handoff", tasks_base_dir=str(tmp_path)
    ) == 2


def test_same_directory_alias_shares_lock_identity(tmp_path):
    """Directory aliases share exclusion without case-folding the raw read."""
    actual = tmp_path / "Team-A"
    actual.mkdir()
    (tmp_path / "team-alias").symlink_to(actual, target_is_directory=True)

    first = pact_wait._watcher_lock_path(
        "Team-A", "7", "handoff", tasks_base_dir=str(tmp_path)
    )
    alias = pact_wait._watcher_lock_path(
        "team-alias", "7", "handoff", tasks_base_dir=str(tmp_path)
    )

    assert first == alias


def test_second_name_for_one_team_directory_is_a_duplicate(tmp_path, monkeypatch):
    """Two names for one team directory (here a symlink, as a case-spelling
    alias is on a case-insensitive filesystem) collide on a held lock: the
    second arm exits 5 while the first watches."""
    config, tasks_base = tmp_path / "config", tmp_path / "tasks"
    _write_task(tasks_base, "team-a", "7", {"metadata": {}})
    (tasks_base / "team-alias").symlink_to(tasks_base / "team-a", target_is_directory=True)
    env = _launcher_env(config, "session-one", "101")
    incumbent = _watch(tasks_base, env, _NO_EXPIRY, wait=False)
    try:
        _await_incumbent_lock(
            monkeypatch, config, tasks_base, "session-one", "101", proc=incumbent
        )
        second = subprocess.run(
            [
                CHILD_PYTHON, str(HOOKS_DIR / "pact_wait.py"),
                "--team", "team-alias", "--task", "7", "--predicate", "handoff",
                "--tasks-base-dir", str(tasks_base), "--deadline", "0.5",
            ],
            capture_output=True, text=True, env=env, timeout=120, check=False,
        )
        assert second.returncode == pact_wait.EXIT_DUPLICATE, second.stderr
        assert pact_wait._watcher_inode_lock_path(
            "team-alias", "7", "handoff", tasks_base_dir=str(tasks_base)
        ) == pact_wait._watcher_inode_lock_path(
            "team-a", "7", "handoff", tasks_base_dir=str(tasks_base)
        )
    finally:
        incumbent.terminate()
        incumbent.communicate(timeout=60)


def test_distinct_case_sensitive_directories_have_independent_locks(tmp_path):
    (tmp_path / "Team-A").mkdir()
    (tmp_path / "team-a").mkdir()

    upper = pact_wait._watcher_lock_path(
        "Team-A", "7", "handoff", tasks_base_dir=str(tmp_path)
    )
    lower = pact_wait._watcher_lock_path(
        "team-a", "7", "handoff", tasks_base_dir=str(tmp_path)
    )

    assert upper != lower


def test_missing_directory_lock_fallback_preserves_raw_separation(tmp_path):
    upper = pact_wait._watcher_lock_path(
        "Team-A", "7", "handoff", tasks_base_dir=str(tmp_path)
    )
    lower = pact_wait._watcher_lock_path(
        "team-a", "7", "handoff", tasks_base_dir=str(tmp_path)
    )

    assert upper != lower


def test_same_identity_contender_rejects_before_polling_and_revision_two_fires(
    tmp_path, monkeypatch
):
    """Two real watcher processes: the contender rejects while the incumbent's
    positive polling behavior fires it when revision 2 lands."""
    tasks_base = tmp_path / "tasks"
    config = tmp_path / "config"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    _write_task(tasks_base, "team-a", "7", {"metadata": {}})
    command = [
        CHILD_PYTHON, str(HOOKS_DIR / "pact_wait.py"),
        "--team", "team-a", "--task", "7", "--predicate", "handoff",
        "--tasks-base-dir", str(tasks_base),
    ]
    env = dict(os.environ, CLAUDE_CONFIG_DIR=str(config))
    incumbent = subprocess.Popen(
        command + ["--deadline", str(_NO_EXPIRY)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
    )
    try:
        lock_path = pact_wait._watcher_lock_path(
            "team-a", "7", "handoff", tasks_base_dir=str(tasks_base)
        )
        lock_deadline = time.monotonic() + 120
        while True:
            try:
                with state_file.hold_lock_nonblocking(lock_path, config):
                    pass
            except state_file.AlreadyLocked:
                break
            assert incumbent.poll() is None, "incumbent exited before taking its lock"
            if time.monotonic() >= lock_deadline:
                raise AssertionError("incumbent never acquired the watcher lock")
            time.sleep(0.02)

        rejected = _handoff_task("revision one")
        rejected["metadata"].update({
            "handoff_rejection": {"revision_number": 1},
            "revision_number": 1,
        })
        _write_task(tasks_base, "team-a", "7", rejected)
        contender = subprocess.run(
            command + ["--deadline", "1"],
            capture_output=True, text=True, env=env, timeout=120, check=False,
        )
        assert contender.returncode == pact_wait.EXIT_DUPLICATE
        diagnostic = contender.stderr
        assert "DUPLICATE" in diagnostic
        assert "team-a" in diagnostic
        assert "task 7" in diagnostic
        assert "handoff" in diagnostic
        assert "covered_revision=2" in diagnostic

        rejected["metadata"]["revision_number"] = 2
        _write_task(tasks_base, "team-a", "7", rejected)
        stdout, stderr = incumbent.communicate(timeout=120)
        assert incumbent.returncode == pact_wait.EXIT_FIRED, stderr
        assert "pact-wait FIRED" in stdout
    finally:
        if incumbent.poll() is None:
            incumbent.terminate()
            incumbent.communicate(timeout=60)


def test_composite_lock_paths_are_deduplicated(tmp_path, monkeypatch):
    (tmp_path / "team-a").mkdir()
    stable = pact_wait._watcher_lock_path(
        "team-a", "7", "handoff", tasks_base_dir=str(tmp_path)
    )
    monkeypatch.setattr(
        pact_wait, "_watcher_inode_lock_path", lambda *_args, **_kwargs: stable
    )

    paths = pact_wait._watcher_lock_paths(
        "team-a", "7", "handoff", tasks_base_dir=str(tmp_path)
    )

    assert paths == [stable]


def test_second_lock_contention_releases_the_first_lock(tmp_path, monkeypatch):
    config = tmp_path / "config"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    # Undelivered: a delivered target fires before the duplicate answer.
    _write_task(tmp_path, "team-a", "7", {"metadata": {}})
    paths = pact_wait._watcher_lock_paths(
        "team-a", "7", "handoff", tasks_base_dir=str(tmp_path)
    )
    assert len(paths) == 2

    with state_file.hold_lock_nonblocking(paths[1], config):
        assert pact_wait.wait_for_deliverable(
            "team-a", "7", "handoff", 1, tasks_base_dir=str(tmp_path)
        ) == pact_wait.EXIT_DUPLICATE

    with state_file.hold_lock_nonblocking(paths[0], config):
        pass


def test_replacement_directory_contender_rejects_before_polling(tmp_path, monkeypatch):
    """Renaming and recreating the team directory must not evade exclusion."""
    tasks_base = tmp_path / "tasks"
    config = tmp_path / "config"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    _write_task(tasks_base, "team-a", "7", {"metadata": {}})
    command = [
        CHILD_PYTHON, str(HOOKS_DIR / "pact_wait.py"),
        "--team", "team-a", "--task", "7", "--predicate", "handoff",
        "--tasks-base-dir", str(tasks_base),
    ]
    env = dict(os.environ, CLAUDE_CONFIG_DIR=str(config))
    incumbent = subprocess.Popen(
        command + ["--deadline", str(_NO_EXPIRY)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
    )
    try:
        lock_path = pact_wait._watcher_lock_path(
            "team-a", "7", "handoff", tasks_base_dir=str(tasks_base)
        )
        lock_deadline = time.monotonic() + 120
        while True:
            try:
                with state_file.hold_lock_nonblocking(lock_path, config):
                    pass
            except state_file.AlreadyLocked:
                break
            assert incumbent.poll() is None, "incumbent exited before taking its lock"
            if time.monotonic() >= lock_deadline:
                raise AssertionError("incumbent never acquired the watcher lock")
            time.sleep(0.02)

        (tasks_base / "team-a").rename(tasks_base / "team-old")
        _write_task(tasks_base, "team-a", "7", {"metadata": {}})
        contender = subprocess.run(
            command + ["--deadline", "1"],
            capture_output=True, text=True, env=env, timeout=120, check=False,
        )
        assert contender.returncode == pact_wait.EXIT_DUPLICATE, contender.stderr
        assert "DUPLICATE" in contender.stderr
    finally:
        if incumbent.poll() is None:
            incumbent.terminate()
            incumbent.communicate(timeout=60)


def test_exception_releases_the_identity_for_a_consecutive_wait(
    tmp_path, monkeypatch
):
    _lock_world(tmp_path, monkeypatch)
    tasks_base = str(tmp_path / "tasks")
    # Undelivered while held, so the nested arm is a DUPLICATE and not a
    # delivered re-arm; the handoff lands before the crash.
    _write_task(tmp_path / "tasks", "team-a", "7", {"metadata": {}})
    real_evaluate = wait_target.evaluate_target
    while_held = []

    def crash(*_args, **_kwargs):
        # Control: the identity is held at the moment of the crash, so the
        # release asserted below is a release and not a lock never taken.
        with monkeypatch.context() as scoped:
            scoped.setattr(wait_target, "evaluate_target", real_evaluate)
            while_held.append(pact_wait.wait_for_deliverable(
                "team-a", "7", "handoff", 1, tasks_base_dir=tasks_base
            ))
        _write_task(tmp_path / "tasks", "team-a", "7", _handoff_task("next wait"))
        raise RuntimeError("watcher crash")

    # Scoped to the crashing wait only; the config redirect above stays.
    with monkeypatch.context() as scoped:
        scoped.setattr(wait_target, "evaluate_target", crash)
        with pytest.raises(RuntimeError, match="watcher crash"):
            pact_wait.wait_for_deliverable(
                "team-a", "7", "handoff", 1, tasks_base_dir=tasks_base
            )
    assert while_held == [pact_wait.EXIT_DUPLICATE]
    assert pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", 1, tasks_base_dir=tasks_base
    ) == pact_wait.EXIT_FIRED


def test_fire_and_expiry_both_release_the_identity(tmp_path, monkeypatch):
    _drive_clock(monkeypatch)
    _write_task(tmp_path, "team-a", "7", _handoff_task("first"))
    for _ in range(2):
        assert pact_wait.wait_for_deliverable(
            "team-a", "7", "handoff", 1, tasks_base_dir=str(tmp_path)
        ) == pact_wait.EXIT_FIRED

    _write_task(tmp_path, "team-a", "8", {"metadata": {}})
    assert pact_wait.wait_for_deliverable(
        "team-a", "8", "handoff", 0.01,
        tasks_base_dir=str(tmp_path), poll_interval=0.001,
    ) == pact_wait.EXIT_EXPIRED
    _write_task(tmp_path, "team-a", "8", _handoff_task("after expiry"))
    assert pact_wait.wait_for_deliverable(
        "team-a", "8", "handoff", 1, tasks_base_dir=str(tmp_path)
    ) == pact_wait.EXIT_FIRED


def test_blocker_open_on_one_read_then_done_does_not_end_the_watch(
    tmp_path, monkeypatch, capsys
):
    """A watcher armed while the blocker's completion is still landing reads
    it open once: that read is tolerated and the watch runs on."""
    blocker = _write_task(tmp_path, "team-a", "1", {"status": "in_progress"})
    _write_task(tmp_path, "team-a", "7", {"blockedBy": ["1"], "metadata": {}})
    sleeps = _step_file_between_polls(
        monkeypatch, blocker, [json.dumps({"status": "completed"})]
    )
    assert pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", 0.05,
        tasks_base_dir=str(tmp_path), poll_interval=0.01,
    ) == pact_wait.EXIT_EXPIRED
    assert len(sleeps) == 5
    assert "target_blocked" not in capsys.readouterr().err


def test_blocked_diagnostic_reports_the_deciding_read(
    tmp_path, monkeypatch, capsys
):
    """The blocker completes right after the read that ends the watch: the
    line still names what that read saw, not a later state."""
    blocker = _write_task(tmp_path, "team-a", "1", {"status": "in_progress"})
    _write_task(tmp_path, "team-a", "7", {"blockedBy": ["1"], "metadata": {}})
    _drive_clock(monkeypatch)
    real, reads = wait_target.evaluate_target, []

    def _evaluate(*args, **kwargs):
        outcome = real(*args, **kwargs)
        reads.append(outcome)
        if len(reads) == 2:
            blocker.write_text(json.dumps({"status": "completed"}), encoding="utf-8")
        return outcome

    monkeypatch.setattr(wait_target, "evaluate_target", _evaluate)
    assert pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", 5,
        tasks_base_dir=str(tmp_path), poll_interval=0.01,
    ) == pact_wait.EXIT_TERMINAL
    assert reads == [wait_target.EVAL_TARGET_BLOCKED] * 2
    diagnostic = capsys.readouterr().err
    assert "target_blocked on 2 consecutive reads" in diagnostic
    assert "open_ids=['1']" in diagnostic


_CORRUPT = "{"
_OPEN_BLOCKER = json.dumps({"status": "in_progress"})
_DONE_BLOCKER = json.dumps({"status": "completed"})
_BLOCKED_TARGET = json.dumps({"blockedBy": ["1"], "metadata": {}})


@pytest.mark.parametrize(
    "first,steps,expected,said,unsaid",
    [
        # One blocked read after a bad read is one blocked read: tolerated.
        (_CORRUPT, [("7", _BLOCKED_TARGET), ("1", _DONE_BLOCKER)],
         "EXIT_EXPIRED", "pact-wait EXPIRED", "TERMINAL"),
        (None, [("7", _BLOCKED_TARGET), ("1", _DONE_BLOCKER)],
         "EXIT_EXPIRED", "pact-wait EXPIRED", "TERMINAL"),
        (_BLOCKED_TARGET, [("7", _CORRUPT), ("7", _BLOCKED_TARGET), ("1", _DONE_BLOCKER)],
         "EXIT_EXPIRED", "pact-wait EXPIRED", "TERMINAL"),
        # Two blocked reads in a row end the watch whatever came before.
        (_CORRUPT, [("7", _BLOCKED_TARGET), None],
         "EXIT_TERMINAL", "target_blocked on 2 consecutive reads", "target_corrupt"),
        # Two bad reads of different kinds end it, and the line names both.
        (None, [("7", _CORRUPT)],
         "EXIT_TERMINAL",
         "target_missing then target_corrupt on 2 consecutive reads — "
         "persistent, not mid-rewrite",
         "target_blocked"),
    ],
    ids=["corrupt-blocked", "missing-blocked", "blocked-corrupt-blocked",
         "corrupt-blocked-blocked", "missing-corrupt"],
)
def test_mixed_transient_reads_count_blocked_on_its_own_and_say_what_was_read(
    tmp_path, monkeypatch, capsys, first, steps, expected, said, unsaid
):
    """Real files, one scripted state per read: `first` is the target on
    the first read (None: absent), each step rewrites one file before the
    next read."""
    team = tmp_path / "team-a"
    team.mkdir()
    (team / "1.json").write_text(_OPEN_BLOCKER, encoding="utf-8")
    if first is not None:
        (team / "7.json").write_text(first, encoding="utf-8")
    queue = list(steps)

    def _step(_seconds):
        if queue:
            step = queue.pop(0)
            if step is not None:
                (team / f"{step[0]}.json").write_text(step[1], encoding="utf-8")

    sleeps = _drive_clock(monkeypatch, _step)
    assert pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", 0.05,
        tasks_base_dir=str(tmp_path), poll_interval=0.01,
    ) == getattr(pact_wait, expected)
    # Every scripted state was read: the exit came from the reads, on a
    # clock only the watcher's own sleeps move.
    assert not queue
    assert len(sleeps) == (5 if expected == "EXIT_EXPIRED" else len(steps))
    diagnostic = capsys.readouterr().err
    assert said in diagnostic
    assert unsaid not in diagnostic


def _persistent_state(team, outcome):
    """Leave real files that read as `outcome` on every read."""
    target, blocker = team / "7.json", team / "1.json"
    if outcome == wait_target.EVAL_TARGET_CORRUPT:
        target.write_text(_CORRUPT, encoding="utf-8")
    elif outcome == wait_target.EVAL_TARGET_UNREADABLE:
        elsewhere = team / "elsewhere.json"
        elsewhere.write_text(json.dumps(_handoff_task("x")), encoding="utf-8")
        target.symlink_to(elsewhere)
    elif outcome == wait_target.EVAL_TARGET_BLOCKED:
        target.write_text(_BLOCKED_TARGET, encoding="utf-8")
        blocker.write_text(_OPEN_BLOCKER, encoding="utf-8")
    elif outcome == wait_target.EVAL_TARGET_REACHABILITY_UNKNOWN:
        target.write_text(_BLOCKED_TARGET, encoding="utf-8")
        blocker.write_text(_CORRUPT, encoding="utf-8")


@pytest.mark.parametrize("outcome", [
    wait_target.EVAL_TARGET_MISSING,
    wait_target.EVAL_TARGET_CORRUPT,
    wait_target.EVAL_TARGET_UNREADABLE,
    wait_target.EVAL_TARGET_BLOCKED,
    wait_target.EVAL_TARGET_REACHABILITY_UNKNOWN,
])
def test_terminal_line_wording_for_each_tolerated_outcome(
    tmp_path, monkeypatch, capsys, outcome
):
    """The whole clause the reader acts on, for every outcome that is
    tolerated once: which outcome, how many reads, and that it persisted."""
    team = tmp_path / "team-a"
    team.mkdir()
    _persistent_state(team, outcome)
    _drive_clock(monkeypatch)
    assert pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", 5,
        tasks_base_dir=str(tmp_path), poll_interval=0.01,
    ) == pact_wait.EXIT_TERMINAL
    line = capsys.readouterr().err
    assert (
        "pact-wait TERMINAL: cannot watch task 7 (team team-a, predicate "
        f"'handoff'): {outcome} on 2 consecutive reads — persistent, not "
        "mid-rewrite"
    ) in line
    assert ("open_ids=" in line) is (outcome in (
        wait_target.EVAL_TARGET_BLOCKED,
        wait_target.EVAL_TARGET_REACHABILITY_UNKNOWN,
    ))


def test_blocked_on_two_reads_is_terminal_and_unblock_rearm_succeeds(
    tmp_path, monkeypatch, capsys
):
    _write_task(tmp_path, "team-a", "1", {"status": "in_progress"})
    task_file = _write_task(tmp_path, "team-a", "7", {"metadata": {}})
    blocked = json.dumps({"blockedBy": ["1"], "metadata": {}})
    sleeps = _step_file_between_polls(monkeypatch, task_file, [blocked])
    assert pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", 5,
        tasks_base_dir=str(tmp_path), poll_interval=0.1,
    ) == pact_wait.EXIT_TERMINAL
    assert len(sleeps) == 2
    diagnostic = capsys.readouterr().err
    assert "target_blocked on 2 consecutive reads" in diagnostic
    assert "open_ids=['1']" in diagnostic

    _write_task(tmp_path, "team-a", "1", {"status": "completed"})
    _write_task(tmp_path, "team-a", "7", {
        "blockedBy": ["1"], **_handoff_task("after unblock")
    })
    assert pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", 1, tasks_base_dir=str(tmp_path)
    ) == pact_wait.EXIT_FIRED


@pytest.mark.parametrize(
    "blocked_by,open_ids,says_self",
    [
        (["7"], "['7']", True),
        ([7, "1"], "['7', '1']", True),
        ([" 7 "], "['7']", True),
        (["1"], "['1']", False),
    ],
)
def test_a_task_blocked_by_itself_is_reported_blocked_and_the_line_says_so(
    tmp_path, capsys, monkeypatch, blocked_by, open_ids, says_self
):
    """A self-reference in blockedBy is an open blocker no other task
    clears. The watch still ends TERMINAL, every open id is still listed (a
    real blocker beside it is not hidden), and the line names the cause."""
    _write_task(tmp_path, "team-a", "1", {"status": "in_progress"})
    _write_task(tmp_path, "team-a", "7", {"blockedBy": blocked_by, "metadata": {}})
    _drive_clock(monkeypatch)
    assert pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", 60, tasks_base_dir=str(tmp_path)
    ) == pact_wait.EXIT_TERMINAL
    err = capsys.readouterr().err
    assert f"open_ids={open_ids}" in err
    assert ("task 7 lists itself in blockedBy" in err) is says_self
    assert ("create a replacement task with the correct blockers and delete this one"
            in err) is says_self
    assert "remove the self-reference" not in err


def test_a_blocker_in_another_file_is_not_called_a_self_reference(
    tmp_path, capsys, monkeypatch
):
    """The watched task is the file its --task value names. A padded value
    names a different file from the blocker it lists, so that blocker is an
    ordinary open one and the line does not call it a self-reference."""
    _write_task(tmp_path, "team-a", "7", {"status": "in_progress"})
    _write_task(tmp_path, "team-a", " 7", {"blockedBy": ["7"], "metadata": {}})
    _drive_clock(monkeypatch)
    assert pact_wait.wait_for_deliverable(
        "team-a", " 7", "handoff", 60, tasks_base_dir=str(tmp_path)
    ) == pact_wait.EXIT_TERMINAL
    err = capsys.readouterr().err
    assert "target_blocked on 2 consecutive reads" in err
    assert "open_ids=['7']" in err
    assert "lists itself in blockedBy" not in err


def test_direct_cli_blocked_target_names_the_open_blocker(tmp_path):
    _write_task(tmp_path, "team-a", "1", {"status": "in_progress"})
    _write_task(tmp_path, "team-a", "7", {"blockedBy": ["1"], "metadata": {}})
    proc = subprocess.run(
        [CHILD_PYTHON, str(HOOKS_DIR / "pact_wait.py"),
         "--team", "team-a", "--task", "7", "--predicate", "handoff",
         "--deadline", str(_NO_EXPIRY), "--tasks-base-dir", str(tmp_path)],
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert proc.returncode == pact_wait.EXIT_TERMINAL
    assert "target_blocked on 2 consecutive reads" in proc.stderr
    assert "open_ids=['1']" in proc.stderr


def test_blocked_diagnostic_reads_the_raw_store_not_a_folded_sibling(
    tmp_path, capsys, monkeypatch
):
    _write_task(tmp_path, "Team-A", "1", {"status": "in_progress"})
    _write_task(tmp_path, "Team-A", "7", {"blockedBy": ["1"], "metadata": {}})
    _write_task(tmp_path, "team-a", "1", {"status": "completed"})
    _write_task(tmp_path, "team-a", "7", {"metadata": {}})
    sleeps = _drive_clock(monkeypatch)
    assert pact_wait.wait_for_deliverable(
        "Team-A", "7", "handoff", 1,
        tasks_base_dir=str(tmp_path), poll_interval=0.01,
    ) == pact_wait.EXIT_TERMINAL
    assert sleeps == [0.01]
    assert "open_ids=['1']" in capsys.readouterr().err


def test_different_identities_remain_independent_while_one_is_held(
    tmp_path, monkeypatch, capsys
):
    _lock_world(tmp_path, monkeypatch)
    tasks = tmp_path / "tasks"
    # Contenders are undelivered, so only a lock refusal could end them before
    # their deadline: a key that drops the team, task or predicate makes one of
    # them a DUPLICATE (5) instead of an expiry (3).
    _write_task(tasks, "team-a", "8", {"metadata": {}})
    _write_task(tasks, "team-b", "7", {"metadata": {}})
    _write_task(tasks, "team-a", "7", {"metadata": {}})
    held = ("team-a", "7", "handoff")
    entered = threading.Event()
    release = threading.Event()
    real_evaluate = wait_target.evaluate_target

    holder_thread: list = []

    def controlled(team, task, predicate, **kwargs):
        # Only the held watcher's own thread parks; every other read, the
        # refused contender's included, reads the real file under the same
        # config root, so all of them compete for real locks.
        if (team, task, predicate) != held or threading.current_thread() not in holder_thread:
            return real_evaluate(team, task, predicate, **kwargs)
        entered.set()
        assert release.wait(timeout=60)
        # Delivered once released: the held watch ends on this read, FIRED.
        return wait_target.EVAL_PRESENT

    monkeypatch.setattr(wait_target, "evaluate_target", controlled)
    first = threading.Thread(target=lambda: pact_wait.wait_for_deliverable(
        *held, 0.1, tasks_base_dir=str(tasks), poll_interval=0.01,
    ))
    holder_thread.append(first)
    first.start()
    try:
        assert entered.wait(timeout=60)
        # Matched positive: the held identity itself is refused, so the
        # passes below are independence and not an absent lock.
        assert pact_wait.wait_for_deliverable(
            *held, 1, tasks_base_dir=str(tasks)
        ) == pact_wait.EXIT_DUPLICATE
        assert "pact-wait DUPLICATE" in capsys.readouterr().err
        for team, task, predicate in (
            ("team-a", "8", "handoff"),
            ("team-b", "7", "handoff"),
            ("team-a", "7", "teachback_submit"),
        ):
            assert pact_wait.wait_for_deliverable(
                team, task, predicate, 1, tasks_base_dir=str(tasks)
            ) == pact_wait.EXIT_EXPIRED, (team, task, predicate)
            assert "DUPLICATE" not in capsys.readouterr().err, (team, task, predicate)
    finally:
        release.set()
        first.join(timeout=60)
    assert not first.is_alive()


# --- lock faults, holder record, and transient blocker reads -----------------


@pytest.fixture
def keep_lock_files(monkeypatch):
    """The watcher removes its lock file on exit; tests that read the holder
    record or the file after the watch returns keep it."""
    monkeypatch.setattr(pact_wait, "_unlink_if_named", lambda *_args: None)


def _lock_world(tmp_path, monkeypatch):
    """A redirected config root and tasks base for in-process lock arms."""
    config = tmp_path / "config"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    tasks_base = tmp_path / "tasks"
    return config, tasks_base


def test_blocker_caught_mid_rewrite_is_tolerated_for_one_read(tmp_path, monkeypatch):
    """Real files: the blocker record is torn on the first poll and whole on
    the second, so the watch keeps going and fires."""
    _write_task(tmp_path, "team-a", "7", {"blockedBy": ["1"], "metadata": {}})
    blocker = tmp_path / "team-a" / "1.json"
    blocker.write_text('{"status": "comp', encoding="utf-8")
    task_file = tmp_path / "team-a" / "7.json"
    delivered = json.dumps({"blockedBy": ["1"], **_handoff_task("arrived")})
    def _step(_seconds):
        if len(sleeps) == 1:
            blocker.write_text(json.dumps({"status": "completed"}), encoding="utf-8")
        else:
            task_file.write_text(delivered, encoding="utf-8")

    sleeps = _drive_clock(monkeypatch, _step)
    assert pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", deadline=30,
        tasks_base_dir=str(tmp_path), poll_interval=0.1,
    ) == pact_wait.EXIT_FIRED
    assert len(sleeps) == 2


def test_blocker_unreadable_on_two_reads_is_terminal_and_named(
    tmp_path, monkeypatch, capsys
):
    _write_task(tmp_path, "team-a", "7", {"blockedBy": ["1"], "metadata": {}})
    (tmp_path / "team-a" / "1.json").write_text("{bad", encoding="utf-8")
    sleeps = _record_sleeps(monkeypatch)
    assert pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", deadline=30,
        tasks_base_dir=str(tmp_path), poll_interval=0.1,
    ) == pact_wait.EXIT_TERMINAL
    assert len(sleeps) == 1
    diagnostic = capsys.readouterr().err
    assert "target_reachability_unknown on 2 consecutive reads" in diagnostic
    assert "unknown_ids=['1']" in diagnostic


def test_unusable_lock_directory_still_watches_and_says_so(tmp_path):
    """Real process: the lock directory cannot be created (a regular file
    sits at its path), so the watcher reports it once and still fires."""
    config = tmp_path / "config"
    config.mkdir()
    (config / "pact-filler-state").write_text("not a directory", encoding="utf-8")
    tasks_base = tmp_path / "tasks"
    _write_task(tasks_base, "team-a", "7", _handoff_task("delivered"))
    proc = subprocess.run(
        [CHILD_PYTHON, str(HOOKS_DIR / "pact_wait.py"),
         "--team", "team-a", "--task", "7", "--predicate", "handoff",
         "--deadline", "5", "--tasks-base-dir", str(tasks_base)],
        capture_output=True, text=True, timeout=30, check=False,
        env=dict(os.environ, CLAUDE_CONFIG_DIR=str(config)),
    )
    assert proc.returncode == pact_wait.EXIT_FIRED, proc.stderr
    assert "pact-wait FIRED" in proc.stdout
    assert proc.stderr.count("pact-wait LOCK UNAVAILABLE") == 1
    assert "WITHOUT duplicate protection" in proc.stderr
    assert "Traceback" not in proc.stderr


def test_unusable_lock_directory_still_expires_at_the_deadline(
    tmp_path, monkeypatch, capsys
):
    config, tasks_base = _lock_world(tmp_path, monkeypatch)
    config.mkdir()
    (config / "pact-filler-state").write_text("not a directory", encoding="utf-8")
    _write_task(tasks_base, "team-a", "7", {"metadata": {}})
    _drive_clock(monkeypatch)
    assert pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", 0.01,
        tasks_base_dir=str(tasks_base), poll_interval=0.001,
    ) == pact_wait.EXIT_EXPIRED
    assert "LOCK UNAVAILABLE" in capsys.readouterr().err


def test_lock_fault_after_the_path_lock_says_path_protection_remains(
    tmp_path, monkeypatch, capsys
):
    """The path lock is taken and the directory lock then faults: the path
    lock stays held while polling, and the line says that protection is left
    instead of claiming there is none."""
    from contextlib import contextmanager

    config, tasks_base = _lock_world(tmp_path, monkeypatch)
    _write_task(tasks_base, "team-a", "7", {"metadata": {}})
    real_hold = pact_wait._hold_watcher_lock
    taken, released = [], []

    @contextmanager
    def hold(path, root, until=None):
        if taken:
            raise OSError("directory lock refused")
        with real_hold(path, root, until):
            taken.append(path)
            try:
                yield path
            finally:
                released.append(path)

    monkeypatch.setattr(pact_wait, "_hold_watcher_lock", hold)
    held_while_polling = []
    real_poll = pact_wait._poll_deliverable

    def poll(*args):
        held_while_polling.append(bool(taken) and not released)
        return real_poll(*args)

    monkeypatch.setattr(pact_wait, "_poll_deliverable", poll)
    _drive_clock(monkeypatch)
    assert pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", 0.01,
        tasks_base_dir=str(tasks_base), poll_interval=0.001,
    ) == pact_wait.EXIT_EXPIRED
    diagnostic = capsys.readouterr().err
    assert taken == [pact_wait._watcher_lock_path(
        "team-a", "7", "handoff", tasks_base_dir=str(tasks_base)
    )]
    assert held_while_polling == [True]
    assert diagnostic.count("pact-wait LOCK UNAVAILABLE") == 1
    assert (
        "with duplicate protection by path only: a second watcher on this "
        "team directory's real path is still refused, one that reaches the "
        "same directory under another path (after a rename, for example) "
        "is not — OSError: directory lock refused"
    ) in diagnostic
    assert "WITHOUT duplicate protection" not in diagnostic


def test_duplicate_tells_an_in_process_teammate_not_to_run_the_wait(
    tmp_path, monkeypatch, capsys
):
    """The DUPLICATE line gives each reader its own instruction, as the
    agent-teams skill does, and still ends with the holder wait command."""
    config, tasks_base = _lock_world(tmp_path, monkeypatch)
    _write_task(tasks_base, "team-a", "7", {"metadata": {}})
    path = pact_wait._watcher_lock_path(
        "team-a", "7", "handoff", tasks_base_dir=str(tasks_base)
    )
    with pact_wait._hold_watcher_lock(path, config):
        assert pact_wait.wait_for_deliverable(
            "team-a", "7", "handoff", 1, tasks_base_dir=str(tasks_base)
        ) == pact_wait.EXIT_DUPLICATE
    diagnostic = capsys.readouterr().err
    flat = " ".join(diagnostic.split())
    assert (
        "if you armed it, do not arm another; if you did not, its exit will "
        "not wake you. An in-process teammate does not run the command below: "
        "it SETs intentional_wait with expected_resolver naming the lead, "
        "tells the team-lead by SendMessage that the target is already "
        "watched, and ends its turn. A lead or a separate-process teammate "
        "runs the command below as one tracked background task (it returns "
        "when that watcher exits or its deadline passes), ends its turn, and "
        "re-arms when it completes:"
    ) in flat
    assert wait_target.is_holder_wait_command(diagnostic.rstrip("\n").rsplit("\n", 1)[-1])


def test_duplicate_without_a_buildable_holder_wait_still_exits_5(
    tmp_path, monkeypatch, capsys
):
    """When the holder-wait builder refuses, the DUPLICATE line is still
    printed and the exit is still 5; it names the lock path and tells the
    reader to re-arm after the running watcher has ended."""
    config, tasks_base = _lock_world(tmp_path, monkeypatch)
    _write_task(tasks_base, "team-a", "7", {"metadata": {}})
    path = pact_wait._watcher_lock_path(
        "team-a", "7", "handoff", tasks_base_dir=str(tasks_base)
    )

    def refuse(*_args, **_kwargs):
        raise ValueError("refused")

    monkeypatch.setattr(pact_wait.wait_target, "holder_wait_command", refuse)
    with pact_wait._hold_watcher_lock(path, config):
        assert pact_wait.wait_for_deliverable(
            "team-a", "7", "handoff", 1, tasks_base_dir=str(tasks_base)
        ) == pact_wait.EXIT_DUPLICATE
    diagnostic = capsys.readouterr().err
    flat = " ".join(diagnostic.split())
    assert "pact-wait DUPLICATE" in flat
    assert f"No holder-wait command could be built for lock {str(path)!r}." in flat
    assert (
        "A lead or a separate-process teammate re-arms once that watcher has ended."
    ) in flat
    assert "command below" not in flat
    assert not wait_target.is_holder_wait_command(diagnostic.rstrip("\n").rsplit("\n", 1)[-1])


def test_a_rearm_on_a_delivered_target_fires_while_another_watcher_holds_it(
    tmp_path, monkeypatch, capsys
):
    """The deliverable is read before the DUPLICATE answer: with the lock
    held and the handoff landed, a re-arm exits 0 and gets its own wake.
    Matched control: the same held lock on an undelivered target is a
    DUPLICATE, exit 5."""
    config, tasks_base = _lock_world(tmp_path, monkeypatch)
    _write_task(tasks_base, "team-a", "7", {"metadata": {}})
    path = pact_wait._watcher_lock_path(
        "team-a", "7", "handoff", tasks_base_dir=str(tasks_base)
    )
    with pact_wait._hold_watcher_lock(path, config):
        assert pact_wait.wait_for_deliverable(
            "team-a", "7", "handoff", 1, tasks_base_dir=str(tasks_base)
        ) == pact_wait.EXIT_DUPLICATE == 5
        assert "pact-wait DUPLICATE" in capsys.readouterr().err
        _write_task(tasks_base, "team-a", "7", _handoff_task("delivered"))
        assert pact_wait.wait_for_deliverable(
            "team-a", "7", "handoff", 1, tasks_base_dir=str(tasks_base)
        ) == pact_wait.EXIT_FIRED
    captured = capsys.readouterr()
    assert "pact-wait FIRED" in captured.out
    assert "DUPLICATE" not in captured.err


def test_duplicate_names_the_holder_pid_and_lock_time(tmp_path, monkeypatch, capsys):
    """The holder record is written on acquire and echoed to a contender."""
    config, tasks_base = _lock_world(tmp_path, monkeypatch)
    _write_task(tasks_base, "team-a", "7", {"metadata": {}})
    path = pact_wait._watcher_lock_path(
        "team-a", "7", "handoff", tasks_base_dir=str(tasks_base)
    )
    with pact_wait._hold_watcher_lock(path, config):
        record = json.loads(path.read_text(encoding="utf-8"))
        assert record["pid"] == os.getpid()
        assert pact_wait.wait_for_deliverable(
            "team-a", "7", "handoff", 1, tasks_base_dir=str(tasks_base)
        ) == pact_wait.EXIT_DUPLICATE
    diagnostic = capsys.readouterr().err
    assert "DUPLICATE" in diagnostic
    assert f"holder pid {os.getpid()}, lock taken {record['locked_at']}" in diagnostic
    assert "another process" in diagnostic


@pytest.mark.parametrize(
    "content",
    [
        "",
        "{torn",
        json.dumps({"pid": "$(touch pwned)", "locked_at": "2026-01-01T00:00:00+00:00"}),
        json.dumps({"pid": 7, "locked_at": "`id` now"}),
        json.dumps({"pid": True, "locked_at": "2026-01-01T00:00:00+00:00"}),
        json.dumps([1]),
    ],
)
def test_malformed_holder_record_reads_as_unknown(
    tmp_path, monkeypatch, capsys, content
):
    """The lock file's content is echoed only when it is an integer pid and
    a timestamp-shaped string; the flock, not the content, rejects."""
    config, tasks_base = _lock_world(tmp_path, monkeypatch)
    _write_task(tasks_base, "team-a", "7", {"metadata": {}})
    path = pact_wait._watcher_lock_path(
        "team-a", "7", "handoff", tasks_base_dir=str(tasks_base)
    )
    with state_file.hold_lock_nonblocking(path, config):
        path.write_text(content, encoding="utf-8")
        assert pact_wait.wait_for_deliverable(
            "team-a", "7", "handoff", 1, tasks_base_dir=str(tasks_base)
        ) == pact_wait.EXIT_DUPLICATE
    diagnostic = capsys.readouterr().err
    assert "(holder unknown)" in diagnostic
    assert "pwned" not in diagnostic and "`id`" not in diagnostic


def test_lock_file_content_alone_never_rejects_a_watcher(tmp_path, monkeypatch, keep_lock_files):
    """A holder record left by a dead watcher is not a lock: the next arm
    watches normally and replaces the record with its own."""
    config, tasks_base = _lock_world(tmp_path, monkeypatch)
    _write_task(tasks_base, "team-a", "7", _handoff_task("delivered"))
    path = pact_wait._watcher_lock_path(
        "team-a", "7", "handoff", tasks_base_dir=str(tasks_base)
    )
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps({"pid": 1, "locked_at": "2020-01-01T00:00:00+00:00"}),
        encoding="utf-8",
    )
    assert pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", 1, tasks_base_dir=str(tasks_base)
    ) == pact_wait.EXIT_FIRED
    assert json.loads(path.read_text(encoding="utf-8"))["pid"] == os.getpid()


def test_acquiring_a_watcher_lock_renews_its_age_for_the_reaper(
    tmp_path, monkeypatch, keep_lock_files
):
    """A lock file older than the reaper's TTL is fresh again once a watcher
    has taken it, so the reaper leaves it."""
    import session_end

    config, tasks_base = _lock_world(tmp_path, monkeypatch)
    _write_task(tasks_base, "team-a", "7", _handoff_task("delivered"))
    path = pact_wait._watcher_lock_path(
        "team-a", "7", "handoff", tasks_base_dir=str(tasks_base)
    )
    path.parent.mkdir(parents=True)
    path.write_text("", encoding="utf-8")
    stale = time.time() - 40 * 86400
    os.utime(path, (stale, stale))
    assert pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", 1, tasks_base_dir=str(tasks_base)
    ) == pact_wait.EXIT_FIRED
    assert path.stat().st_mtime > time.time() - 60
    assert session_end.cleanup_old_filler_state(
        state_base_dir=str(path.parent)
    ) == (0, 0)
    assert path.exists()


def _unlink_after_first_lock(monkeypatch, times):
    """Make the shared lock helper behave as if the lock file's name were
    removed between the watcher's open and its lock, for the first `times`
    acquisitions. Returns the unpatched helper for a contender to use."""
    from contextlib import contextmanager

    original = state_file.hold_lock_nonblocking
    remaining = [times]

    @contextmanager
    def unlink_then_yield(path, root, **kwargs):
        with original(path, root, **kwargs) as lock_fd:
            if remaining[0] > 0:
                remaining[0] -= 1
                os.unlink(path)
            yield lock_fd

    monkeypatch.setattr(pact_wait.state_file, "hold_lock_nonblocking", unlink_then_yield)
    return original


def test_lock_taken_on_an_unlinked_name_is_retaken_on_the_live_file(
    tmp_path, monkeypatch
):
    """A lock on a file whose name is gone excludes nobody; the watcher
    retakes the lock on the file the name reaches now, so a contender
    opening that name is rejected."""
    config, tasks_base = _lock_world(tmp_path, monkeypatch)
    _write_task(tasks_base, "team-a", "7", {"metadata": {}})
    path = pact_wait._watcher_lock_path(
        "team-a", "7", "handoff", tasks_base_dir=str(tasks_base)
    )
    original = _unlink_after_first_lock(monkeypatch, times=1)
    with pact_wait._hold_watcher_lock(path, config):
        assert path.exists()
        with pytest.raises(state_file.AlreadyLocked):
            with original(path, config):
                raise AssertionError("a contender took the watcher's identity")
    with original(path, config):
        pass


def test_lock_taken_on_a_recreated_name_is_retaken_on_the_live_file(
    tmp_path, monkeypatch
):
    """The name still exists but reaches a different file than the one
    locked: the watcher must end up holding the file the name reaches."""
    from contextlib import contextmanager

    config, tasks_base = _lock_world(tmp_path, monkeypatch)
    _write_task(tasks_base, "team-a", "7", {"metadata": {}})
    path = pact_wait._watcher_lock_path(
        "team-a", "7", "handoff", tasks_base_dir=str(tasks_base)
    )
    original = state_file.hold_lock_nonblocking
    replaced = []

    @contextmanager
    def recreate_then_yield(lock_path, root, **kwargs):
        with original(lock_path, root, **kwargs) as lock_fd:
            if not replaced:
                # A new file under the old name; the old one stays open, so
                # the new one cannot be handed the same inode.
                os.unlink(lock_path)
                Path(lock_path).write_text("", encoding="utf-8")
                replaced.append(os.fstat(lock_fd).st_ino)
            yield lock_fd

    monkeypatch.setattr(
        pact_wait.state_file, "hold_lock_nonblocking", recreate_then_yield
    )
    with pact_wait._hold_watcher_lock(path, config):
        assert replaced and path.stat().st_ino != replaced[0]
        with pytest.raises(state_file.AlreadyLocked):
            with original(path, config):
                raise AssertionError("a contender took the watcher's identity")


def test_holder_record_replaces_a_longer_earlier_record(tmp_path, monkeypatch):
    config, tasks_base = _lock_world(tmp_path, monkeypatch)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    path = pact_wait._watcher_lock_path(
        "team-a", "7", "handoff", tasks_base_dir=str(tasks_base)
    )
    path.parent.mkdir(parents=True)
    path.write_text("x" * 400, encoding="utf-8")
    with pact_wait._hold_watcher_lock(path, config):
        assert set(json.loads(path.read_text(encoding="utf-8"))) == {
            "pid", "locked_at",
        }


def test_holder_record_names_the_launching_session(tmp_path, monkeypatch):
    """The filler gate tells a watcher of this session by this key."""
    config, tasks_base = _lock_world(tmp_path, monkeypatch)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "  session-A_1  ")
    path = pact_wait._watcher_lock_path(
        "team-a", "7", "handoff", tasks_base_dir=str(tasks_base)
    )
    path.parent.mkdir(parents=True)
    with pact_wait._hold_watcher_lock(path, config):
        record = json.loads(path.read_text(encoding="utf-8"))
    assert set(record) == {"pid", "locked_at", "session"}
    assert record["session"] == "session-A_1"


@pytest.mark.parametrize("session", ["a b", "x" * 65, "../x", ""])
def test_holder_record_omits_a_session_id_of_another_shape(
    tmp_path, monkeypatch, session
):
    config, tasks_base = _lock_world(tmp_path, monkeypatch)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", session)
    path = pact_wait._watcher_lock_path(
        "team-a", "7", "handoff", tasks_base_dir=str(tasks_base)
    )
    path.parent.mkdir(parents=True)
    with pact_wait._hold_watcher_lock(path, config):
        assert set(json.loads(path.read_text(encoding="utf-8"))) == {
            "pid", "locked_at",
        }


def test_holder_record_worst_case_fits_the_read_bound(tmp_path, monkeypatch):
    """Widest pid, end second and session id still fit the bytes the
    DUPLICATE diagnostic and the filler gate read back."""
    config, tasks_base = _lock_world(tmp_path, monkeypatch)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s" * 64)
    monkeypatch.setattr(pact_wait.os, "getpid", lambda: 4_294_967_295)
    path = pact_wait._watcher_lock_path(
        "team-a", "7", "handoff", tasks_base_dir=str(tasks_base)
    )
    path.parent.mkdir(parents=True)
    with pact_wait._hold_watcher_lock(path, config, 99_999_999_999):
        size = len(path.read_bytes())
        record = pact_wait._holder_record(path)
    assert size <= pact_wait._HOLDER_RECORD_MAX_BYTES, size
    assert record["session"] == "s" * 64


def _duplicate_bound(tasks_base, capsys) -> int:
    """The bound, in seconds, of the holder wait a DUPLICATE line prints."""
    assert pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", 1, tasks_base_dir=str(tasks_base)
    ) == pact_wait.EXIT_DUPLICATE
    command = capsys.readouterr().err.rstrip("\n").rsplit("\n", 1)[-1]
    assert wait_target.is_holder_wait_command(command), command
    return int(shlex.split(command)[-1])


def test_duplicate_holder_wait_is_bounded_by_the_holders_deadline(
    tmp_path, monkeypatch, capsys
):
    """A watcher records when its watch ends; the holder wait a DUPLICATE
    prints is bounded by what is left of it, so it cannot go on to follow a
    later watcher that takes the lock. A record with no end, or an end that
    cannot be used, bounds it at one day; an end already past, at 1 second."""
    config, tasks_base = _lock_world(tmp_path, monkeypatch)
    _write_task(tasks_base, "team-a", "7", {"metadata": {}})
    path = pact_wait._watcher_lock_path(
        "team-a", "7", "handoff", tasks_base_dir=str(tasks_base)
    )
    with pact_wait._hold_watcher_lock(path, config, time.time() + 600):
        assert 595 <= _duplicate_bound(tasks_base, capsys) <= 601
    for until, bound in (
        (None, 86400), (time.time() - 60, 1), (time.time() + 10**6, 86400),
    ):
        with pact_wait._hold_watcher_lock(path, config, until):
            assert _duplicate_bound(tasks_base, capsys) == bound, until
    for record in ({"until": "soon"}, {"until": True}, {"until": 10**200}):
        with pact_wait._hold_watcher_lock(path, config):
            path.write_text(json.dumps(record), encoding="utf-8")
            assert _duplicate_bound(tasks_base, capsys) == 86400, record


def test_a_watch_records_its_end_in_the_holder_record(tmp_path, monkeypatch):
    """wait_for_deliverable writes the epoch second its deadline ends."""
    config, tasks_base = _lock_world(tmp_path, monkeypatch)
    _write_task(tasks_base, "team-a", "7", {"metadata": {}})
    path = pact_wait._watcher_lock_path(
        "team-a", "7", "handoff", tasks_base_dir=str(tasks_base)
    )
    seen = []

    def read_record_instead_of_polling(*_args, **_kwargs):
        seen.append(json.loads(path.read_text(encoding="utf-8")))
        return pact_wait.EXIT_FIRED

    monkeypatch.setattr(pact_wait, "_poll_deliverable", read_record_instead_of_polling)
    before = time.time()
    pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", 120, tasks_base_dir=str(tasks_base)
    )
    assert before + 120 <= seen[0]["until"] <= time.time() + 121


def test_holder_wait_returns_at_its_bound_while_the_lock_is_still_held(
    tmp_path, monkeypatch
):
    """Run through a shell, the holder wait exits 0 once its bound passes
    even though the watcher lock is still held, and exits 0 at once when
    the holder lets go before its bound."""
    config, tasks_base = _lock_world(tmp_path, monkeypatch)
    path = pact_wait._watcher_lock_path(
        "team-a", "7", "handoff", tasks_base_dir=str(tasks_base)
    )

    def shell(seconds):
        return wait_target.holder_wait_command(path, seconds).replace(
            "python3", shlex.quote(CHILD_PYTHON), 1
        )

    with pact_wait._hold_watcher_lock(path, config):
        started = time.monotonic()
        waiter = subprocess.run(
            shell(1), shell=True, capture_output=True, text=True, timeout=60,
        )
        assert time.monotonic() - started < 30
        assert waiter.returncode == 0, waiter.stderr
        with pytest.raises(state_file.AlreadyLocked):
            with state_file.hold_lock_nonblocking(path, config):
                pass
        released = subprocess.Popen(
            shell(3600), shell=True, stderr=subprocess.PIPE, text=True,
        )
        with pytest.raises(subprocess.TimeoutExpired):
            released.wait(timeout=1.5)
    try:
        assert released.wait(timeout=30) == 0, released.stderr.read()
    finally:
        if released.poll() is None:
            released.terminate()
            released.communicate(timeout=60)


def test_holder_record_is_never_empty_while_it_is_rewritten(tmp_path, monkeypatch, keep_lock_files):
    """A new holder writes its record over the old one and then cuts the
    file to its length, so a reader at any step reads a whole record."""
    config, tasks_base = _lock_world(tmp_path, monkeypatch)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    path = pact_wait._watcher_lock_path(
        "team-a", "7", "handoff", tasks_base_dir=str(tasks_base)
    )
    with pact_wait._hold_watcher_lock(path, config, time.time() + 600):
        pass
    seen = []
    for name in ("pwrite", "ftruncate"):
        real = getattr(os, name)

        def reading_first(*args, _real=real, _name=name):
            seen.append((_name, pact_wait._holder_record(path)))
            return _real(*args)

        monkeypatch.setattr(pact_wait.os, name, reading_first)
    with pact_wait._hold_watcher_lock(path, config):
        pass
    monkeypatch.undo()
    assert [name for name, _ in seen] == ["pwrite", "ftruncate"]
    assert all(record.get("pid") == os.getpid() for _, record in seen), seen
    assert set(json.loads(path.read_text(encoding="utf-8"))) == {"pid", "locked_at"}


def test_holder_record_that_cannot_be_written_does_not_stop_the_watch(
    tmp_path, monkeypatch, capsys
):
    config, tasks_base = _lock_world(tmp_path, monkeypatch)
    _write_task(tasks_base, "team-a", "7", _handoff_task("delivered"))
    refused = []

    def no_space(*_args, **_kwargs):
        refused.append(True)
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as scoped:
        scoped.setattr(os, "ftruncate", no_space)
        assert pact_wait.wait_for_deliverable(
            "team-a", "7", "handoff", 1, tasks_base_dir=str(tasks_base)
        ) == pact_wait.EXIT_FIRED
    assert refused, "control: the record write was never attempted"
    assert "LOCK UNAVAILABLE" not in capsys.readouterr().err


def test_config_root_that_cannot_be_resolved_degrades_to_an_unlocked_watch(
    tmp_path, monkeypatch, capsys
):
    _write_task(tmp_path, "team-a", "7", _handoff_task("delivered"))

    def no_home():
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(pact_wait, "get_claude_config_dir", no_home)
    assert pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", 1, tasks_base_dir=str(tmp_path)
    ) == pact_wait.EXIT_FIRED
    assert "LOCK UNAVAILABLE" in capsys.readouterr().err


def test_target_that_cannot_be_watched_takes_no_lock(tmp_path, monkeypatch, keep_lock_files):
    config, tasks_base = _lock_world(tmp_path, monkeypatch)
    _write_task(tasks_base, "team-a", "7", _handoff_task("delivered"))
    for team, task, predicate in (
        ("team-a", "7", "no-such-predicate"),
        ("team-a", "..", "handoff"),
        ("../team-a", "7", "handoff"),
    ):
        assert pact_wait.wait_for_deliverable(
            team, task, predicate, 1, tasks_base_dir=str(tasks_base)
        ) == pact_wait.EXIT_TERMINAL, (team, task, predicate)
    assert not (config / "pact-filler-state").exists()
    # Control: the same call with a watchable target does take its locks.
    assert pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", 1, tasks_base_dir=str(tasks_base)
    ) == pact_wait.EXIT_FIRED
    assert list((config / "pact-filler-state").iterdir())


def test_task_id_spellings_that_reach_one_file_share_their_locks(tmp_path):
    (tmp_path / "team-a").mkdir()
    plain = pact_wait._watcher_lock_paths(
        "team-a", "7", "handoff", tasks_base_dir=str(tmp_path)
    )
    assert pact_wait._watcher_lock_paths(
        "team-a", "../7", "handoff", tasks_base_dir=str(tmp_path)
    ) == plain
    assert not set(plain) & set(pact_wait._watcher_lock_paths(
        "team-a", "8", "handoff", tasks_base_dir=str(tmp_path)
    ))


def test_lock_replaced_on_all_but_the_last_attempt_is_held(tmp_path, monkeypatch):
    """A name replaced on every attempt but the last: the watcher ends up
    holding the file the name reaches, so a contender is refused."""
    config, tasks_base = _lock_world(tmp_path, monkeypatch)
    path = pact_wait._watcher_lock_path(
        "team-a", "7", "handoff", tasks_base_dir=str(tasks_base)
    )
    pauses = []
    monkeypatch.setattr(pact_wait.time, "sleep", pauses.append)
    original = _unlink_after_first_lock(
        monkeypatch, times=pact_wait._REPLACED_ATTEMPT_LIMIT - 1
    )
    with pact_wait._hold_watcher_lock(path, config):
        assert path.exists()
        with pytest.raises(state_file.AlreadyLocked):
            with original(path, config):
                raise AssertionError("a contender took the watcher's identity")
    assert pauses == [pact_wait._REPLACED_RETRY_PAUSE_SECONDS] * (
        pact_wait._REPLACED_ATTEMPT_LIMIT - 1
    )


def test_lock_replaced_on_every_attempt_is_refused_not_run_unprotected(
    tmp_path, monkeypatch, capsys
):
    """A name replaced on every attempt: the arm is refused as a duplicate
    and never polls without its lock."""
    config, tasks_base = _lock_world(tmp_path, monkeypatch)
    _write_task(tasks_base, "team-a", "7", {"metadata": {}})
    monkeypatch.setattr(pact_wait.time, "sleep", lambda _seconds: None)
    _unlink_after_first_lock(monkeypatch, times=pact_wait._REPLACED_ATTEMPT_LIMIT)
    polled = []
    monkeypatch.setattr(pact_wait, "_poll_deliverable", lambda *args: polled.append(args))
    assert pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", 1, tasks_base_dir=str(tasks_base)
    ) == pact_wait.EXIT_DUPLICATE
    err = capsys.readouterr().err
    assert "DUPLICATE" in err and "LOCK UNAVAILABLE" not in err
    assert polled == []


_TAKE_RACE = """
import os, random, sys, time
import pact_wait
from shared import state_file
from pathlib import Path
base, mine = Path(sys.argv[2]), Path(sys.argv[2]) / "marks" / str(os.getpid())
lock = base / ("wait-sess-1-" + "a" * 64 + ".lock")
pact_wait._CONTENDED_RETRY_PAUSE_SECONDS = 0.0005
overlaps = faults = taken = 0
for _ in range(int(sys.argv[3])):
    try:
        held = pact_wait._take_watcher_lock(lock, base, time.time() + 60)
    except state_file.AlreadyLocked:
        continue
    except OSError:
        faults += 1
        continue
    taken += 1
    mine.touch()
    overlaps += len(os.listdir(mine.parent)) > 1
    time.sleep(random.random() * 0.001)
    mine.unlink()
    held.close()
print(overlaps, faults, taken)
"""


def test_concurrent_arms_never_hold_one_identity_together(tmp_path):
    """Several processes take and release one lock name as fast as they
    can, each removing the name on release: no two ever hold it at once,
    none falls back to an unprotected watch, and the name is gone after."""
    (tmp_path / "marks").mkdir()
    procs = [
        subprocess.Popen(
            [CHILD_PYTHON, "-c", _TAKE_RACE, str(HOOKS_DIR), str(tmp_path), "150"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env=dict(os.environ, PYTHONPATH=str(HOOKS_DIR)),
        )
        for _ in range(4)
    ]
    results = []
    for proc in procs:
        out, err = proc.communicate(timeout=120)
        assert proc.returncode == 0, err
        results.append([int(value) for value in out.split()])
    assert sum(r[0] for r in results) == 0, results
    assert sum(r[1] for r in results) == 0, results
    assert sum(r[2] for r in results) > 0, results
    assert not (tmp_path / ("wait-sess-1-" + "a" * 64 + ".lock")).exists()


def test_symlink_retarget_changes_both_lock_keys(tmp_path):
    """The documented limit of the two keys: a team name that is a symlink
    retargeted to another directory shares neither key with its old target."""
    (tmp_path / "store-one").mkdir()
    (tmp_path / "store-two").mkdir()
    link = tmp_path / "team-link"
    link.symlink_to(tmp_path / "store-one", target_is_directory=True)
    before = pact_wait._watcher_lock_paths(
        "team-link", "7", "handoff", tasks_base_dir=str(tmp_path)
    )
    link.unlink()
    link.symlink_to(tmp_path / "store-two", target_is_directory=True)
    after = pact_wait._watcher_lock_paths(
        "team-link", "7", "handoff", tasks_base_dir=str(tmp_path)
    )
    assert len(before) == 2 and len(after) == 2
    assert not set(before) & set(after)


# --- a momentary holder is not a duplicate ----------------------------------


def _injected_holder(monkeypatch, path, config, *, release, unlink=False):
    """Hold `path`'s lock the way another process would, and replace the
    watcher's pause with a step that (with `release`) lets go of it, as the
    session-end reaper does after its instant on a stale lock file (with
    `unlink`, removing the file as the reaper does). Returns the pauses
    taken and the stack that still holds the lock when not released."""
    from contextlib import ExitStack

    holder = ExitStack()
    holder.enter_context(state_file.hold_lock_nonblocking(path, config))
    pauses = []

    def _pause(seconds):
        pauses.append(seconds)
        assert len(pauses) <= 3, "the watcher keeps retrying a held lock"
        if release:
            if unlink:
                os.unlink(path)
            holder.close()

    monkeypatch.setattr(pact_wait.time, "sleep", _pause)
    return pauses, holder


@pytest.mark.parametrize("unlink", [False, True])
def test_momentary_lock_holder_does_not_refuse_the_watch(
    tmp_path, monkeypatch, capsys, unlink, keep_lock_files
):
    """Real lock file: a holder that lets go within the pause (the reaper's
    instant on a stale lock) is not reported as a duplicate; the watch runs
    and then holds the lock itself."""
    config, tasks_base = _lock_world(tmp_path, monkeypatch)
    _write_task(tasks_base, "team-a", "7", _handoff_task("delivered"))
    path = pact_wait._watcher_lock_path(
        "team-a", "7", "handoff", tasks_base_dir=str(tasks_base)
    )
    pauses, _holder = _injected_holder(
        monkeypatch, path, config, release=True, unlink=unlink
    )
    assert pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", 5, tasks_base_dir=str(tasks_base)
    ) == pact_wait.EXIT_FIRED
    assert pauses == [pact_wait._CONTENDED_RETRY_PAUSE_SECONDS]
    assert "DUPLICATE" not in capsys.readouterr().err
    assert json.loads(path.read_text(encoding="utf-8"))["pid"] == os.getpid()


def test_holder_still_present_after_the_pause_is_a_duplicate(
    tmp_path, monkeypatch, capsys
):
    """Matched control: a holder that keeps the lock through the one pause
    is a duplicate, refused after exactly that pause and no polling."""
    config, tasks_base = _lock_world(tmp_path, monkeypatch)
    _write_task(tasks_base, "team-a", "7", {"metadata": {}})
    path = pact_wait._watcher_lock_path(
        "team-a", "7", "handoff", tasks_base_dir=str(tasks_base)
    )
    pauses, holder = _injected_holder(monkeypatch, path, config, release=False)
    with holder:
        assert pact_wait.wait_for_deliverable(
            "team-a", "7", "handoff", 5, tasks_base_dir=str(tasks_base)
        ) == pact_wait.EXIT_DUPLICATE
    assert pauses == [pact_wait._CONTENDED_RETRY_PAUSE_SECONDS]
    assert pact_wait._CONTENDED_RETRY_PAUSE_SECONDS <= 0.5
    assert "pact-wait DUPLICATE" in capsys.readouterr().err


# --- holder waits released together are not a watcher ------------------------


def _shared_holders(path, count):
    """Hold `path` shared `count` times, each on its own open file, the way
    holder waits released by one watcher's exit hold it for a moment."""
    import fcntl

    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    fds = []
    for _ in range(count):
        fd = os.open(str(path), os.O_RDONLY)
        fcntl.flock(fd, fcntl.LOCK_SH)
        fds.append(fd)
    return fds


def _lock_arm(tmp_path, monkeypatch):
    config, tasks_base = _lock_world(tmp_path, monkeypatch)
    _write_task(tasks_base, "team-a", "7", _handoff_task("delivered"))
    path = pact_wait._watcher_lock_path(
        "team-a", "7", "handoff", tasks_base_dir=str(tasks_base)
    )
    return config, tasks_base, path


@pytest.mark.parametrize("holders", [1, 2, 5])
def test_shared_holders_leaving_one_per_pause_do_not_refuse_the_watch(
    tmp_path, monkeypatch, capsys, holders, keep_lock_files
):
    """No watcher holds the lock, only holder waits that each let go a pause
    apart: a re-arm waits them out and watches, where one pause alone would
    have read the second holder as a live watcher."""
    _config, tasks_base, path = _lock_arm(tmp_path, monkeypatch)
    fds = _shared_holders(path, holders)
    pauses = []

    def _pause(seconds):
        pauses.append(seconds)
        os.close(fds.pop())

    monkeypatch.setattr(pact_wait.time, "sleep", _pause)
    assert pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", 5, tasks_base_dir=str(tasks_base)
    ) == pact_wait.EXIT_FIRED
    assert pauses == [pact_wait._CONTENDED_RETRY_PAUSE_SECONDS] * holders
    assert "DUPLICATE" not in capsys.readouterr().err
    assert json.loads(path.read_text(encoding="utf-8"))["pid"] == os.getpid()


def test_shared_holders_that_never_leave_are_refused_after_a_bounded_wait(
    tmp_path, monkeypatch, capsys
):
    """The wait for shared holders is bounded: a lock held shared through
    every pause is refused, after exactly the limit and no polling."""
    _config, tasks_base, path = _lock_arm(tmp_path, monkeypatch)
    _write_task(tasks_base, "team-a", "7", {"metadata": {}})
    fds = _shared_holders(path, 1)
    pauses = []

    def _pause(seconds):
        pauses.append(seconds)
        assert len(pauses) <= 100, "the watcher keeps retrying a lock held shared"

    monkeypatch.setattr(pact_wait.time, "sleep", _pause)
    try:
        assert pact_wait.wait_for_deliverable(
            "team-a", "7", "handoff", 5, tasks_base_dir=str(tasks_base)
        ) == pact_wait.EXIT_DUPLICATE
    finally:
        os.close(fds.pop())
    limit = pact_wait._SHARED_HOLDER_PAUSE_LIMIT
    assert pauses == [pact_wait._CONTENDED_RETRY_PAUSE_SECONDS] * limit
    assert 2 <= limit and limit * pact_wait._CONTENDED_RETRY_PAUSE_SECONDS <= 5
    assert "pact-wait DUPLICATE" in capsys.readouterr().err


def test_a_watcher_arriving_behind_shared_holders_is_still_a_duplicate(
    tmp_path, monkeypatch, capsys
):
    """The shared holder leaves during the first pause and another watcher
    takes the lock at once: that holder is exclusive, so it gets the one
    pause an exclusive holder gets and is then reported as a duplicate."""
    from contextlib import ExitStack

    config, tasks_base, path = _lock_arm(tmp_path, monkeypatch)
    _write_task(tasks_base, "team-a", "7", {"metadata": {}})
    fds = _shared_holders(path, 1)
    pauses = []
    other = ExitStack()

    def _pause(seconds):
        pauses.append(seconds)
        if fds:
            os.close(fds.pop())
            other.enter_context(state_file.hold_lock_nonblocking(path, config))

    monkeypatch.setattr(pact_wait.time, "sleep", _pause)
    with other:
        assert pact_wait.wait_for_deliverable(
            "team-a", "7", "handoff", 5, tasks_base_dir=str(tasks_base)
        ) == pact_wait.EXIT_DUPLICATE
    assert pauses == [pact_wait._CONTENDED_RETRY_PAUSE_SECONDS] * 2
    assert "pact-wait DUPLICATE" in capsys.readouterr().err


def test_real_reaper_pass_over_a_stale_lock_does_not_refuse_a_watcher(
    tmp_path, monkeypatch, capsys
):
    """The real reaper and the real watcher on one stale lock file: the
    watcher's first try lands while the reaper holds the flock, its pause
    spans the reaper's unlink and release, and it then watches."""
    import session_end
    from contextlib import contextmanager

    config, tasks_base = _lock_world(tmp_path, monkeypatch)
    _write_task(tasks_base, "team-a", "7", _handoff_task("delivered"))
    path = pact_wait._watcher_lock_path(
        "team-a", "7", "handoff", tasks_base_dir=str(tasks_base)
    )
    path.parent.mkdir(parents=True)
    path.write_text("", encoding="utf-8")
    stale = time.time() - 40 * 86400
    os.utime(path, (stale, stale))
    original = state_file.hold_lock_nonblocking
    watcher_pausing = threading.Event()
    reaper_done = threading.Event()
    result = []
    pauses = []

    def _pause(seconds):
        pauses.append(seconds)
        watcher_pausing.set()
        assert reaper_done.wait(timeout=60)

    monkeypatch.setattr(pact_wait.time, "sleep", _pause)
    watcher = threading.Thread(target=lambda: result.append(
        pact_wait.wait_for_deliverable(
            "team-a", "7", "handoff", 5, tasks_base_dir=str(tasks_base)
        )
    ))

    @contextmanager
    def arm_while_reaper_holds(lock_path, base, **kwargs):
        with original(lock_path, base, **kwargs) as lock_fd:
            if kwargs.get("create") is False:
                watcher.start()
                assert watcher_pausing.wait(timeout=60)
            yield lock_fd

    monkeypatch.setattr(state_file, "hold_lock_nonblocking", arm_while_reaper_holds)
    try:
        assert session_end.cleanup_old_filler_state(
            state_base_dir=str(path.parent)
        ) == (1, 0)
    finally:
        reaper_done.set()
        if watcher.ident is not None:
            watcher.join(timeout=60)
    assert result == [pact_wait.EXIT_FIRED]
    assert "DUPLICATE" not in capsys.readouterr().err
    # One pause, and a real one: the reaper's hold lasts an instant, and a
    # zero pause would retry while it is still held.
    assert pauses == [0.2]


# --- exclusion is per launching session -------------------------------------


def _launcher_env(config, session, pid):
    env = {k: v for k, v in os.environ.items() if k not in pact_wait._LAUNCHER_ENV}
    env["CLAUDE_CONFIG_DIR"] = str(config)
    if session is not None:
        env.update(CLAUDE_CODE_SESSION_ID=session, CLAUDE_PID=pid)
    return env


def _watch(tasks_base, env, deadline, *, wait=True):
    command = [
        CHILD_PYTHON, str(HOOKS_DIR / "pact_wait.py"),
        "--team", "team-a", "--task", "7", "--predicate", "handoff",
        "--tasks-base-dir", str(tasks_base), "--deadline", str(deadline),
    ]
    if wait:
        return subprocess.run(
            command, capture_output=True, text=True, env=env, timeout=120, check=False,
        )
    return subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
    )


def _await_incumbent_lock(monkeypatch, config, tasks_base, session, pid, *, proc):
    """Block until the watcher process `proc`, launched with this identity,
    holds its lock; fail at once if it has exited instead."""
    for name in pact_wait._LAUNCHER_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    if session is not None:
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", session)
        monkeypatch.setenv("CLAUDE_PID", pid)
    lock_path = pact_wait._watcher_lock_path(
        "team-a", "7", "handoff", tasks_base_dir=str(tasks_base)
    )
    give_up = time.monotonic() + 120
    while True:
        try:
            with state_file.hold_lock_nonblocking(lock_path, config):
                pass
        except state_file.AlreadyLocked:
            return
        assert proc.poll() is None, "the watcher exited before taking its lock"
        assert time.monotonic() < give_up, "incumbent never took its lock"
        time.sleep(0.02)


@pytest.mark.parametrize(
    "contender,expected,phrase",
    [
        (("session-one", "101"), pact_wait.EXIT_DUPLICATE, "if you armed it, do not arm another"),
        (("session-two", "202"), pact_wait.EXIT_FIRED, "pact-wait FIRED"),
        (("session-one", "303"), pact_wait.EXIT_FIRED, "pact-wait FIRED"),
    ],
    ids=["same-launcher", "other-session", "same-session-new-process"],
)
def test_duplicate_exclusion_is_per_launching_session(
    tmp_path, monkeypatch, contender, expected, phrase
):
    """Real watcher processes on one target: the same launcher's second arm
    is a DUPLICATE on its first read; a different launcher arms its own
    watch beside the incumbent, and the one delivery fires both."""
    config, tasks_base = tmp_path / "config", tmp_path / "tasks"
    _write_task(tasks_base, "team-a", "7", {"metadata": {}})
    duplicate = expected == pact_wait.EXIT_DUPLICATE
    incumbent = _watch(
        tasks_base, _launcher_env(config, "session-one", "101"), _NO_EXPIRY, wait=False
    )
    second = None
    try:
        _await_incumbent_lock(
            monkeypatch, config, tasks_base, "session-one", "101", proc=incumbent
        )
        second = _watch(
            tasks_base, _launcher_env(config, *contender), _NO_EXPIRY, wait=False
        )
        if not duplicate:
            # Its own lock is held while the incumbent's is: both are armed.
            _await_incumbent_lock(
                monkeypatch, config, tasks_base, *contender, proc=second
            )
            assert incumbent.poll() is None and second.poll() is None
            _write_task(tasks_base, "team-a", "7", _handoff_task("delivered"))
        second_out, second_err = second.communicate(timeout=120)
        assert second.returncode == expected, second_err
        assert phrase in second_out + second_err
        assert ("DUPLICATE" in second_err) is duplicate
        _write_task(tasks_base, "team-a", "7", _handoff_task("delivered"))
        stdout, stderr = incumbent.communicate(timeout=120)
        assert incumbent.returncode == pact_wait.EXIT_FIRED, stderr
    finally:
        for proc in (incumbent, second):
            if proc is not None and proc.poll() is None:
                proc.terminate()
                proc.communicate(timeout=60)


def test_unidentified_launchers_share_one_key(tmp_path, monkeypatch):
    """With no session identity in the environment the key carries no
    launcher: a second watcher is refused, and the line tells a reader who
    did not arm the holder what to do."""
    config, tasks_base = tmp_path / "config", tmp_path / "tasks"
    _write_task(tasks_base, "team-a", "7", {"metadata": {}})
    env = _launcher_env(config, None, None)
    incumbent = _watch(tasks_base, env, _NO_EXPIRY, wait=False)
    try:
        _await_incumbent_lock(
            monkeypatch, config, tasks_base, None, None, proc=incumbent
        )
        second = _watch(tasks_base, env, 0.5)
        assert second.returncode == pact_wait.EXIT_DUPLICATE, second.stderr
        assert "DUPLICATE" in second.stderr
        assert "holder pid " in second.stderr
        assert "Its exit notifies only the agent that armed it" in second.stderr
        assert "if you did not, its exit will not wake you" in second.stderr
    finally:
        incumbent.terminate()
        incumbent.communicate(timeout=60)


def test_duplicate_line_ends_with_a_wait_that_returns_when_the_holder_exits(
    tmp_path, monkeypatch
):
    """The last line of a DUPLICATE is a command: run through a shell it is
    still running while the holder watches and returns once the holder has
    exited, so a reader who did not arm the holder gets a wake of its own."""
    config, tasks_base = tmp_path / "config", tmp_path / "tasks"
    _write_task(tasks_base, "team-a", "7", {"metadata": {}})
    env = _launcher_env(config, "session-one", "101")
    incumbent = _watch(tasks_base, env, _NO_EXPIRY, wait=False)
    waiter = None
    try:
        _await_incumbent_lock(
            monkeypatch, config, tasks_base, "session-one", "101", proc=incumbent
        )
        second = _watch(tasks_base, env, 0.5)
        assert second.returncode == pact_wait.EXIT_DUPLICATE, second.stderr
        command = second.stderr.rstrip("\n").rsplit("\n", 1)[-1]
        assert wait_target.is_holder_wait_command(command), second.stderr
        waiter = subprocess.Popen(
            command.replace("python3", shlex.quote(CHILD_PYTHON), 1),
            shell=True, stderr=subprocess.PIPE, text=True,
        )
        with pytest.raises(subprocess.TimeoutExpired):
            waiter.wait(timeout=1.5)
        _write_task(tasks_base, "team-a", "7", _handoff_task("delivered"))
        incumbent.communicate(timeout=120)
        assert incumbent.returncode == pact_wait.EXIT_FIRED
        assert waiter.wait(timeout=120) == 0, waiter.stderr.read()
    finally:
        for proc in (incumbent, waiter):
            if proc is not None and proc.poll() is None:
                proc.terminate()
                proc.communicate(timeout=60)


def test_launcher_identity_reads_only_the_two_session_variables(monkeypatch):
    for name in pact_wait._LAUNCHER_ENV:
        monkeypatch.delenv(name, raising=False)
    assert pact_wait._launcher_identity() is None
    monkeypatch.setenv("CLAUDE_PID", " 42 ")
    assert pact_wait._launcher_identity() == ["", "42"]
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "abc")
    assert pact_wait._launcher_identity() == ["abc", "42"]


# --- the autouse clock fixture fails a test whose watcher swallowed a fault ---

_CLOCK_PROBE = Path(__file__).parent / "fixtures" / "watcher_clock_probe.py"


def _run_clock_probe(name: str) -> subprocess.CompletedProcess:
    """One probe test in a child pytest, under the real conftest fixtures."""
    return subprocess.run(
        [
            CHILD_PYTHON, "-m", "pytest", "-q", "-p", "no:cacheprovider",
            "-p", "no:xdist", "-p", "no:randomly", f"{_CLOCK_PROBE}::{name}",
        ],
        capture_output=True, text=True, timeout=120, cwd=str(_CLOCK_PROBE.parents[2]),
    )


def test_the_autouse_clock_fixture_fails_a_test_that_swallowed_a_fault():
    done = _run_clock_probe("test_probe_swallows_a_clock_fault")
    assert done.returncode == 1, done.stdout + done.stderr
    # The body passed; the failure is the fixture's teardown.
    assert "1 passed, 1 error" in done.stdout, done.stdout
    assert "the watcher's clock faulted" in done.stdout, done.stdout
    # Matched control: a probe that leaves the clock clean passes.
    clean = _run_clock_probe("test_probe_leaves_the_clock_clean")
    assert clean.returncode == 0, clean.stdout + clean.stderr
    assert "1 passed" in clean.stdout and "error" not in clean.stdout, clean.stdout


# --- a lock file that cannot be opened reads as held by a watcher -------------


def test_a_lock_file_that_cannot_be_opened_reads_as_held_exclusively(tmp_path):
    lock = tmp_path / "watcher.lock"
    lock.write_text("")
    link = tmp_path / "link.lock"
    link.symlink_to(lock)
    assert pact_wait._held_exclusively(tmp_path / "absent.lock") is True
    assert pact_wait._held_exclusively(link) is True
    # Matched control: the same file, opened directly and unlocked, is free.
    assert pact_wait._held_exclusively(lock) is False


def test_a_lock_that_cannot_be_opened_is_refused_after_one_pause(tmp_path, monkeypatch):
    """Through the lock taker: holders that cannot be examined get the single
    pause a live watcher gets, not the longer wait shared holders get."""
    sleeps = _drive_clock(monkeypatch)

    def refuse(path, root):
        raise state_file.AlreadyLocked(str(path))

    monkeypatch.setattr(state_file, "hold_lock_nonblocking", refuse)
    with pytest.raises(state_file.AlreadyLocked):
        pact_wait._take_watcher_lock(tmp_path / "absent.lock", tmp_path)
    assert sleeps == [pact_wait._CONTENDED_RETRY_PAUSE_SECONDS]


# --- lock file names and removal on exit ------------------------------------


def test_lock_name_carries_the_launching_session(tmp_path, monkeypatch):
    """wait-<session>-<64 hex>.lock for a usable session id; the old
    wait-<64 hex>.lock when it is unset or unusable in a file name. Both
    lock families follow the same rule."""
    _config, tasks_base = _lock_world(tmp_path, monkeypatch)
    (tasks_base / "team-a").mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-1_A")
    for path in pact_wait._watcher_lock_paths(
        "team-a", "7", "handoff", tasks_base_dir=str(tasks_base)
    ):
        name = path.name
        assert name.startswith("wait-sess-1_A-") and name.endswith(".lock"), name
        assert len(name) == len("wait-sess-1_A-") + 64 + len(".lock"), name
        assert wait_target.is_holder_wait_command(wait_target.holder_wait_command(path, 60))
    for session in (None, "", "has space", "s" * 65, "../x"):
        if session is None:
            monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
        else:
            monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", session)
        path = pact_wait._watcher_lock_path(
            "team-a", "7", "handoff", tasks_base_dir=str(tasks_base)
        )
        assert len(path.name) == len("wait-") + 64 + len(".lock"), (session, path.name)


@pytest.mark.parametrize("session", ["sess-1", None])
def test_a_finished_watch_leaves_no_lock_file(tmp_path, monkeypatch, session):
    """The watcher removes every lock file it took before it lets go."""
    config, tasks_base = _lock_world(tmp_path, monkeypatch)
    if session:
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", session)
    else:
        monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    _write_task(tasks_base, "team-a", "7", _handoff_task("delivered"))
    assert pact_wait.wait_for_deliverable(
        "team-a", "7", "handoff", 1, tasks_base_dir=str(tasks_base)
    ) == pact_wait.EXIT_FIRED
    state = config / "pact-filler-state"
    assert state.is_dir()
    assert list(state.iterdir()) == []


def test_lock_removed_on_exit_is_retaken_by_an_arm_that_opened_it_first(
    tmp_path, monkeypatch
):
    """A holds the lock and removes it on exit. B opened the old file before
    the removal and takes its lock after A lets go: B sees that the name no
    longer reaches that file and re-opens it, so a third arm C finds B and is
    refused. A holder wait blocked on A's file returns when A lets go."""
    config, tasks_base = _lock_world(tmp_path, monkeypatch)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    path = pact_wait._watcher_lock_path(
        "team-a", "7", "handoff", tasks_base_dir=str(tasks_base)
    )
    held_a = pact_wait._take_watcher_lock(path, config, time.time() + 600)
    holder = subprocess.Popen(
        wait_target.holder_wait_command(path, 60), shell=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    time.sleep(0.5)
    assert holder.poll() is None, holder.communicate()
    real_flock = state_file.fcntl.flock
    released = []

    def release_a_first(fd, operation):
        if not released:
            released.append(True)
            held_a.close()
            assert not path.exists()
        return real_flock(fd, operation)

    monkeypatch.setattr(state_file.fcntl, "flock", release_a_first)
    held_b = pact_wait._take_watcher_lock(path, config, time.time() + 600)
    monkeypatch.setattr(state_file.fcntl, "flock", real_flock)
    try:
        assert released
        assert holder.wait(timeout=30) == 0, holder.communicate()
        assert path.exists()
        monkeypatch.setattr(pact_wait.time, "sleep", lambda _seconds: None)
        with pytest.raises(state_file.AlreadyLocked):
            pact_wait._take_watcher_lock(path, config)
    finally:
        held_b.close()
    assert not path.exists()


def test_watcher_exit_never_removes_a_name_it_no_longer_holds(tmp_path, monkeypatch):
    """A's file was removed from outside and B now holds a new file at the
    name: A's exit leaves B's file in place."""
    config, tasks_base = _lock_world(tmp_path, monkeypatch)
    path = pact_wait._watcher_lock_path(
        "team-a", "7", "handoff", tasks_base_dir=str(tasks_base)
    )
    held_a = pact_wait._take_watcher_lock(path, config, time.time() + 600)
    path.unlink()
    held_b = pact_wait._take_watcher_lock(path, config, time.time() + 600)
    try:
        held_a.close()
        assert path.exists()
    finally:
        held_b.close()
    assert not path.exists()


def test_a_stopped_watcher_removes_its_lock_files(tmp_path):
    """SIGTERM (how a background task is stopped) unwinds the watch, so the
    watcher's lock files are gone once it exits."""
    config = tmp_path / "config"
    tasks = tmp_path / "tasks"
    _write_task(tasks, "team-a", "7", {"id": "7", "status": "in_progress", "metadata": {}})
    env = {**os.environ, "CLAUDE_CONFIG_DIR": str(config), "CLAUDE_CODE_SESSION_ID": "sess-1"}
    watcher = subprocess.Popen(
        [CHILD_PYTHON, str(HOOKS_DIR / "pact_wait.py"), "--team", "team-a",
         "--task", "7", "--predicate", "handoff", "--tasks-base-dir", str(tasks),
         "--deadline", "120"],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    state = config / "pact-filler-state"
    try:
        deadline = time.monotonic() + 30
        while not (state.is_dir() and any(
            json.loads(p.read_text() or "{}").get("session") == "sess-1"
            for p in state.glob("wait-sess-1-*.lock")
        )):
            assert watcher.poll() is None, watcher.communicate()
            assert time.monotonic() < deadline, "the watcher never took its lock"
            time.sleep(0.05)
    finally:
        watcher.terminate()
        _out, err = watcher.communicate(timeout=60)
    assert watcher.returncode == 128 + 15, err
    assert list(state.iterdir()) == []


def test_a_stop_while_the_holder_record_is_written_leaves_no_lock_file(tmp_path, monkeypatch):
    config = tmp_path / "config"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    path = pact_wait._watcher_lock_path("team-a", "7", "handoff", str(tmp_path / "tasks"))

    def stopped(*_args):
        assert path.exists(), "precondition: the lock file is there"
        raise SystemExit(143)

    monkeypatch.setattr(pact_wait, "_record_holder", stopped)
    with pytest.raises(SystemExit):
        pact_wait._take_watcher_lock(path, config, time.time() + 600)
    assert not path.exists()


def test_a_sigterm_before_the_watch_owns_its_lock_leaves_no_lock_file(tmp_path, monkeypatch):
    """The signal lands after a lock is taken and before the watch's own stack
    holds it. It is delivered once the stack holds every lock, before any poll."""
    import signal

    config = tmp_path / "config"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    tasks = tmp_path / "tasks"
    _write_task(tasks, "team-a", "7", {"id": "7", "status": "in_progress", "metadata": {}})
    take, taken = pact_wait._take_watcher_lock, []

    def take_then_stop(path, *args):
        held = take(path, *args)
        taken.append(path.exists())
        if len(taken) == 1:
            # To this thread: a thread another test left behind has no mask.
            signal.pthread_kill(threading.get_ident(), signal.SIGTERM)
        return held

    monkeypatch.setattr(pact_wait, "_take_watcher_lock", take_then_stop)
    monkeypatch.setattr(pact_wait, "_poll_deliverable", lambda *_: pytest.fail("the watch polled"))
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, ())
    previous = signal.signal(signal.SIGTERM, pact_wait._stop_on_sigterm)
    try:
        with pytest.raises(SystemExit) as exc:
            pact_wait.wait_for_deliverable("team-a", "7", "handoff", 60, tasks_base_dir=str(tasks))
    finally:
        signal.signal(signal.SIGTERM, previous)
    assert exc.value.code == 128 + signal.SIGTERM
    assert taken == [True, True], "precondition: both locks were taken"
    assert list((config / "pact-filler-state").iterdir()) == []
    assert signal.pthread_sigmask(signal.SIG_BLOCK, ()) == mask


@pytest.mark.parametrize("stopped", [True, False])
def test_a_sigterm_while_a_finished_watch_removes_its_locks_leaves_no_lock_file(
        tmp_path, monkeypatch, stopped):
    """The signal waits until every lock is released, then ends the process with
    143. A watch that is not stopped returns its own code. The mask is as before."""
    import signal

    config = tmp_path / "config"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    tasks = tmp_path / "tasks"
    _write_task(tasks, "team-a", "7", {"id": "7", "status": "in_progress", "metadata": {}})
    unlink, removed = pact_wait._unlink_if_named, []

    def stop_then_unlink(lock_fd, path):
        removed.append(path)
        if stopped and len(removed) == 1:
            signal.pthread_kill(threading.get_ident(), signal.SIGTERM)
        unlink(lock_fd, path)

    monkeypatch.setattr(pact_wait, "_unlink_if_named", stop_then_unlink)
    monkeypatch.setattr(pact_wait, "_poll_deliverable", lambda *_: pact_wait.EXIT_EXPIRED)
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, ())
    previous = signal.signal(signal.SIGTERM, pact_wait._stop_on_sigterm)
    try:
        code = pact_wait.wait_for_deliverable("team-a", "7", "handoff", 60, tasks_base_dir=str(tasks))
    except SystemExit as exc:
        code = exc.code
    finally:
        signal.signal(signal.SIGTERM, previous)
    assert code == (128 + signal.SIGTERM if stopped else pact_wait.EXIT_EXPIRED)
    assert len(removed) == 2, "precondition: both locks were released"
    assert list((config / "pact-filler-state").iterdir()) == []
    assert signal.pthread_sigmask(signal.SIG_BLOCK, ()) == mask


def test_sigterm_handler_ignores_a_second_sigterm_during_cleanup():
    import signal

    previous = signal.getsignal(signal.SIGTERM)
    try:
        with pytest.raises(SystemExit) as exc:
            pact_wait._stop_on_sigterm(signal.SIGTERM, None)
        assert exc.value.code == 128 + signal.SIGTERM
        assert signal.getsignal(signal.SIGTERM) == signal.SIG_IGN
    finally:
        signal.signal(signal.SIGTERM, previous)


def test_holder_wait_on_a_removed_lock_returns_at_once(tmp_path):
    """The watcher has exited and removed its lock: the holder wait exits 0
    straight away, with nothing on stderr."""
    path = tmp_path / ("wait-" + "a" * 64 + ".lock")
    done = subprocess.run(
        wait_target.holder_wait_command(path, 60), shell=True,
        capture_output=True, text=True, timeout=30,
    )
    assert (done.returncode, done.stderr) == (0, "")
