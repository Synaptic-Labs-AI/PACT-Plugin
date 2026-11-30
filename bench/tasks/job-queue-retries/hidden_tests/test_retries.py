"""Retry, backoff and persistence requirements for the job runner."""

from __future__ import annotations

import pytest

from jobqueue import JobQueue


class FakeClock:
    def __init__(self, now: float = 0.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class Crash(BaseException):
    """Simulates the process disappearing in the middle of a job."""


def _failing_then_succeeding(failures: int):
    calls = {"n": 0}

    def handler(payload):
        calls["n"] += 1
        if calls["n"] <= failures:
            raise RuntimeError(f"transient {calls['n']}")
        return f"ok after {calls['n']}"

    return handler, calls


def test_retries_until_success():
    queue = JobQueue()
    handler, calls = _failing_then_succeeding(2)
    queue.register("flaky", handler)
    job_id = queue.enqueue("flaky", {}, max_retries=3, base_delay=0.0)
    assert queue.drain() == 3
    job = queue.get(job_id)
    assert job.state == "completed"
    assert job.attempts == 3
    assert job.result == "ok after 3"
    assert job.last_error is None
    assert calls["n"] == 3


def test_retries_exhausted_marks_job_failed():
    queue = JobQueue()

    def always_fails(payload):
        raise RuntimeError("always broken")

    queue.register("broken", always_fails)
    job_id = queue.enqueue("broken", {}, max_retries=2, base_delay=0.0)
    assert queue.drain() == 3
    job = queue.get(job_id)
    assert job.state == "failed"
    assert job.attempts == 3
    assert "always broken" in job.last_error


def test_zero_retries_fails_on_the_first_attempt():
    queue = JobQueue()

    def always_fails(payload):
        raise RuntimeError("nope")

    queue.register("broken", always_fails)
    job_id = queue.enqueue("broken", {}, max_retries=0, base_delay=0.0)
    assert queue.drain() == 1
    job = queue.get(job_id)
    assert job.state == "failed"
    assert job.attempts == 1


def test_backoff_doubles_between_attempts():
    clock = FakeClock(0.0)
    queue = JobQueue(clock=clock)

    def always_fails(payload):
        raise RuntimeError("boom")

    queue.register("broken", always_fails)
    job_id = queue.enqueue("broken", {}, max_retries=3, base_delay=10.0)

    first_attempt = queue.run_next()
    assert first_attempt.attempts == 1
    assert first_attempt.state == "pending"

    clock.now = 9.999
    assert queue.run_next() is None

    clock.now = 10.0
    second_attempt = queue.run_next()
    assert second_attempt.attempts == 2
    assert second_attempt.state == "pending"

    clock.now = 29.999
    assert queue.run_next() is None

    clock.now = 30.0
    third_attempt = queue.run_next()
    assert third_attempt.attempts == 3
    assert third_attempt.state == "pending"

    clock.now = 69.999
    assert queue.run_next() is None

    clock.now = 70.0
    final_attempt = queue.run_next()
    assert final_attempt.attempts == 4
    assert final_attempt.state == "failed"


def test_retry_state_survives_reload(tmp_path):
    clock = FakeClock(0.0)
    store = tmp_path / "queue.json"
    queue = JobQueue(store_path=store, clock=clock)

    def fails(payload):
        raise RuntimeError("transient")

    queue.register("task", fails)
    job_id = queue.enqueue("task", {"n": 1}, max_retries=2, base_delay=5.0)
    queue.run_next()
    assert store.exists()

    reloaded = JobQueue(store_path=store, clock=clock)
    job = reloaded.get(job_id)
    assert job is not None
    assert job.state == "pending"
    assert job.attempts == 1
    assert reloaded.run_next() is None

    clock.now = 5.0
    reloaded.register("task", lambda payload: "recovered")
    finished = reloaded.run_next()
    assert finished.state == "completed"
    assert finished.attempts == 2
    assert finished.result == "recovered"


def test_interrupted_running_job_is_recovered(tmp_path):
    clock = FakeClock(0.0)
    store = tmp_path / "queue.json"
    queue = JobQueue(store_path=store, clock=clock)

    def crash(payload):
        raise Crash()

    queue.register("fragile", crash)
    job_id = queue.enqueue("fragile", {}, max_retries=2, base_delay=5.0)
    with pytest.raises(Crash):
        queue.run_next()

    reloaded = JobQueue(store_path=store, clock=clock)
    interrupted = reloaded.get(job_id)
    assert interrupted.state == "pending"
    assert interrupted.attempts == 1

    reloaded.register("fragile", lambda payload: "done")
    recovered = reloaded.run_next()
    assert recovered is not None
    assert recovered.state == "completed"
    assert recovered.attempts == 2
    assert recovered.result == "done"


# Each test below pins one rule prompt.md states; the comment quotes it.


def test_invalid_max_retries_is_a_value_error():
    # "`max_retries` ... must be a non-negative integer; raise `ValueError` for anything else."
    queue = JobQueue()
    queue.register("noop", lambda payload: None)
    for bad in (-1, 1.5, "3", None):
        with pytest.raises(ValueError):
            queue.enqueue("noop", {}, max_retries=bad)
    assert queue.jobs() == []


def test_negative_base_delay_is_a_value_error():
    # "`base_delay` ... must be non-negative; raise `ValueError` for a negative value."
    queue = JobQueue()
    queue.register("noop", lambda payload: None)
    for bad in (-1, -0.5):
        with pytest.raises(ValueError):
            queue.enqueue("noop", {}, base_delay=bad)
    assert queue.jobs() == []


def test_snapshot_round_trips_the_retry_policy(tmp_path):
    # "The snapshot must round-trip the retry bookkeeping: `attempts`, `max_retries`,
    # `base_delay`, `next_run_at`, ..." Read through the API the prompt names: the backoff
    # schedule (`next_run_at = clock() + base_delay * 2 ** (job.attempts - 1)`) through when
    # `run_next()` runs the job, and `max_retries` through when the job becomes "failed".
    clock = FakeClock(0.0)
    store = tmp_path / "queue.json"

    def fails(payload):
        raise RuntimeError("transient")

    queue = JobQueue(store_path=store, clock=clock)
    queue.register("task", fails)
    job_id = queue.enqueue("task", {}, max_retries=2, base_delay=4.0)
    queue.run_next()

    clock.now = 4.0
    reloaded = JobQueue(store_path=store, clock=clock)
    reloaded.register("task", fails)
    second = reloaded.run_next()
    assert second.attempts == 2
    assert second.state == "pending"
    clock.now = 11.999
    assert reloaded.run_next() is None

    clock.now = 12.0
    again = JobQueue(store_path=store, clock=clock)
    again.register("task", fails)
    third = again.run_next()
    assert third.attempts == 3
    assert third.state == "failed"
    assert again.get(job_id).state == "failed"


def test_snapshot_round_trips_last_error_and_result(tmp_path):
    # "The snapshot must round-trip the retry bookkeeping: ... `last_error`, and `result`."
    clock = FakeClock(0.0)
    store = tmp_path / "queue.json"
    queue = JobQueue(store_path=store, clock=clock)

    def fails(payload):
        raise RuntimeError("disk is full")

    queue.register("bad", fails)
    queue.register("good", lambda payload: {"answer": 42})
    failing = queue.enqueue("bad", {}, max_retries=1, base_delay=100.0)
    done = queue.enqueue("good", {})
    queue.drain()

    reloaded = JobQueue(store_path=store, clock=clock)
    assert "disk is full" in reloaded.get(failing).last_error
    assert reloaded.get(done).result == {"answer": 42}


def test_recovered_job_is_runnable_from_the_load_time(tmp_path):
    # "It becomes `"pending"` again, keeps its `attempts` count, and is immediately runnable
    # (`next_run_at = clock()`)": runnable at the load time even when that clock reads earlier
    # than the interrupted run's schedule.
    clock = FakeClock(100.0)
    store = tmp_path / "queue.json"
    queue = JobQueue(store_path=store, clock=clock)

    def crash(payload):
        raise Crash()

    queue.register("fragile", crash)
    job_id = queue.enqueue("fragile", {}, max_retries=2, base_delay=5.0)
    with pytest.raises(Crash):
        queue.run_next()

    clock.now = 50.0
    reloaded = JobQueue(store_path=store, clock=clock)
    reloaded.register("fragile", lambda payload: "done")
    recovered = reloaded.run_next()
    assert recovered is not None
    assert recovered.id == job_id
    assert recovered.state == "completed"
