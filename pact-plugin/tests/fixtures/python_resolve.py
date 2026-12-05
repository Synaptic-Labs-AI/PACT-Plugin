"""Path.resolve as each Python runs it on a symlink loop, for loop tests.

Location: pact-plugin/tests/fixtures/python_resolve.py

On a path holding a symlink loop, Python 3.12's Path.resolve raises
RuntimeError, and 3.13's returns the path with every link before the loop
resolved and the loop left as spelled, which is `os.path.realpath`'s
answer. Each helper patches Path.resolve to one of these on any interpreter,
so a test can run both cases wherever the suite runs. Each helper leaves
the Python it names as it is (it changes only the other one's answer), so
on that Python the arm runs the interpreter's own resolve and the other arm
runs a replica. The 3.13 replica was compared with CPython 3.13.18 on a
path with a link before the loop: both give `os.path.realpath`'s answer.
Used by the loop-site
tests (test_hook_symlink_loop_sites.py, test_loop_safe_identity_sites.py,
test_store_loop_safe_names.py, test_identity_resolver.py,
test_backlog_store_resolved_loop.py) and by test_identity_suite_guards.py.
Direct-import helpers, not pytest fixtures.
"""

import errno
import os
from pathlib import Path


def resolve_as_python_3_13(monkeypatch):
    """Path.resolve as 3.13 runs it on a loop: no raise, and every link
    before the loop resolved (`os.path.realpath`'s answer)."""
    real = Path.resolve

    def resolve(self, strict=False):
        try:
            return real(self, strict=strict)
        except RuntimeError:
            return Path(os.path.realpath(self))

    monkeypatch.setattr(Path, "resolve", resolve)


def resolve_as_python_3_12(monkeypatch):
    """Path.resolve as 3.12 runs it on a loop: RuntimeError, on any
    interpreter (a later Python returns the looped path instead)."""
    real = Path.resolve

    def resolve(self, strict=False):
        found = real(self, strict=strict)
        try:
            os.stat(found)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise RuntimeError(f"Symlink loop from {str(self)!r}") from exc
        return found

    monkeypatch.setattr(Path, "resolve", resolve)
