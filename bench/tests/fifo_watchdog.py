"""A test whose guard keeps a call from blocking on a FIFO fails, never hangs, when the guard
is removed: no per-test timeout plugin runs here, so a hang would surface only as the CI job's
timeout with no test named."""
from __future__ import annotations

import contextlib
import errno
import os
import threading
import time
from collections.abc import Iterator
from pathlib import Path

# Far above what a guarded (non-blocking or timed-out) call takes, even under load.
RELEASE_AFTER = 10.0


def _release(fifo: Path) -> None:
    """Open both ends of fifo without blocking and close them: a reader blocked in open() or
    read() sees EOF, and a writer blocked in open() gets its reader."""
    for flags in (os.O_RDONLY | os.O_NONBLOCK, os.O_WRONLY | os.O_NONBLOCK):
        try:
            fd = os.open(fifo, flags)
        except OSError as exc:
            if exc.errno not in (errno.ENXIO, errno.ENOENT):
                raise
        else:
            os.close(fd)


@contextlib.contextmanager
def fifo_watchdog(fifo: Path, after: float = RELEASE_AFTER) -> Iterator[None]:
    """Run the body. If it is still running after `after` seconds, keep opening fifo until it
    returns, then fail: the body blocked on the FIFO and came back only because this opened it."""
    done = threading.Event()
    fired = threading.Event()

    def watch() -> None:
        if done.wait(after):
            return
        fired.set()
        while not done.is_set():
            with contextlib.suppress(OSError):
                _release(fifo)
            time.sleep(0.05)

    thread = threading.Thread(target=watch, name=f"fifo-watchdog:{fifo.name}", daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join(5)
    assert not fired.is_set(), f"blocked on {fifo} for {after:g}s; it returned only when the watchdog opened the FIFO"
