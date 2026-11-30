"""The one hidden-test verdict rule, shared by the Track B runner and the task validator.

WHAT THIS OWNS
  - verifier_command: the pytest argv that scores a subject workspace, and VERIFIER_INI, the
    text of the runner-owned ini it runs with.
  - read_junit: per-testcase JUnit counts plus the report's status (ok, missing, refused,
    unparseable), refusing a report that declares a DTD or entity before parsing.
  - is_pass: rc 0 AND a parsed report with at least one passed and no skipped, xfailed or
    failed test AND, when the task's hidden-test count is given, exactly that many tests in
    the report.
  - read_regular: the one no-follow, non-blocking, size-capped file read, also used by the
    runner's evidence parsers and sentinel check.

USED BY
  bench/runner/track_b.py (run_hidden_tests), bench/runner/reverify.py and
  bench/tasks/validate.py. Standard library only, so the validator does not import the PTY
  runner to reach the rule.
"""
from __future__ import annotations

import os
import stat
import xml.etree.ElementTree as ET
from pathlib import Path

# The workspace is appended only AFTER pytest is imported. `-P` keeps the cwd off sys.path
# while modules resolve, so a subject-authored pytest.py or pytest/ package cannot shadow the
# installed pytest, and appending means the workspace cannot shadow a module that is already
# importable. pytest's prepend import mode still puts the runner-owned workspace/hidden_tests
# directory first while it collects, which is harmless because the runner writes that directory.
VERIFIER_BOOTSTRAP = (
    "import sys, pytest; sys.path.append(sys.argv[1]); raise SystemExit(pytest.main(sys.argv[2:]))"
)

# The runner-owned pytest ini the verifier runs with (-c), shared with bench/tasks/validate.py.
VERIFIER_INI = "[pytest]\naddopts =\n"

REPORT_OK = "ok"
REPORT_MISSING = "missing"
REPORT_REFUSED = "refused_dtd"
REPORT_UNPARSEABLE = "unparseable"
# A symlink, a FIFO or device, or a report larger than the cap: refused without reading it.
REPORT_UNREADABLE = "unreadable"
# The subject's imported code can replace the report, so the read is bounded.
REPORT_READ_LIMIT = 64 * 1024 * 1024


def verifier_command(
    python: Path | str,
    workspace: Path,
    ini: Path,
    hidden: Path,
    report: Path | None = None,
) -> list[str]:
    """The verifier's pytest argv: an explicit ini, no addopts, no randomisation or cache
    plugins, and a confcutdir at the hidden-tests directory."""
    command = [
        str(python),
        "-P",
        "-c",
        VERIFIER_BOOTSTRAP,
        str(workspace),
        "-q",
        "-p",
        "no:randomly",
        "-p",
        "no:cacheprovider",
        "-o",
        "addopts=",
        "-c",
        str(ini),
        f"--confcutdir={hidden}",
    ]
    if report is not None:
        command.append(f"--junitxml={report}")
    command.append(str(hidden))
    return command


def empty_counts() -> dict[str, int]:
    return {"passed": 0, "failed": 0, "skipped": 0, "xfailed": 0}


def tests_run(counts: dict[str, int]) -> int:
    """Every testcase the report holds, whatever its outcome."""
    return sum(counts.get(key, 0) for key in empty_counts())


def junit_report_has_dtd(raw: bytes) -> bool:
    """True when the report declares a DTD or an entity. Checked on DECODED text, not raw
    bytes: expat decodes UTF-16/32, where the ASCII marker is not contiguous in the bytes."""
    candidates = [raw.decode("utf-8", errors="ignore")]
    for encoding in ("utf-16", "utf-16-le", "utf-16-be", "utf-32", "utf-32-le", "utf-32-be"):
        candidates.append(raw.decode(encoding, errors="ignore"))
    return any("<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper() for text in candidates)


def read_junit(report: Path) -> tuple[dict[str, int], str]:
    """(counts, report_status). An xfail is not a skip. A missing, refused or unparseable
    report yields zero counts, so it can never pass; the status says which, so a broken
    report is recorded on its attempt instead of raising out of the verifier."""
    counts = empty_counts()
    if not os.path.lexists(report):
        return counts, REPORT_MISSING
    raw = read_regular(report, REPORT_READ_LIMIT)
    if raw is None:
        return counts, REPORT_UNREADABLE
    # The subject can write this path and ElementTree expands internal entities.
    if junit_report_has_dtd(raw):
        return counts, REPORT_REFUSED
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return counts, REPORT_UNPARSEABLE
    for case in root.iter("testcase"):
        if case.find("failure") is not None or case.find("error") is not None:
            counts["failed"] += 1
        elif (skip := case.find("skipped")) is not None:
            counts["xfailed" if skip.get("type") == "pytest.xfail" else "skipped"] += 1
        else:
            counts["passed"] += 1
    return counts, REPORT_OK


def open_regular(path: Path, dir_fd: int | None = None) -> int:
    """A read-only fd on a regular, non-symlink file (path relative to dir_fd when given).
    O_NOFOLLOW and O_NONBLOCK, so neither a link nor a FIFO is followed or blocks the caller;
    raises OSError, or ValueError for a non-regular file. The one open-and-check, shared by
    read_regular and track_b's scan and redaction."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError("not a regular file")
    return fd


def read_regular(path: Path, limit: int) -> bytes | None:
    """The bytes of a regular, non-symlink file of at most limit bytes, else None."""
    try:
        fd = open_regular(path)
    except (OSError, ValueError):
        return None
    try:
        if os.fstat(fd).st_size > limit:
            return None
        with os.fdopen(fd, "rb", closefd=False) as fh:
            data = fh.read(limit + 1)
        return None if len(data) > limit else data
    finally:
        os.close(fd)


def junit_counts(report: Path) -> dict[str, int]:
    return read_junit(report)[0]


def is_pass(
    rc: int | None, counts: dict[str, int], report_status: str = REPORT_OK, expected_tests: int | None = None
) -> bool:
    """The verdict rule: exit 0, a parsed report, at least one passed, and none skipped, xfailed
    or failed, so --collect-only, an empty suite, a skip-all run and subject code that calls
    pytest.xfail() on an unfinished path cannot pass. The failed count ("failed" holds both
    failures and errors) is checked as well as the exit code, so forcing exit 0 (atexit
    os._exit(0)) after the report recorded a failure is not a pass. With expected_tests (the
    task's hidden_test_count) the report must hold exactly that many tests, so a run that stops
    early with exit 0 (pytest.exit(returncode=0) from subject code, say) is not a pass either.
    Pass expected_tests for every hidden-test verdict; None is only for a report with no task.

    Residual, not closed here: the report is written by a pytest that imported subject code in
    process, so that code can rewrite the report itself (from the same atexit hook) or patch
    pytest. Against a hostile subject the verdict is forgeable; the runner README states this
    limit and RUN_CAVEATS records it in every scorecard."""
    return (
        rc == 0
        and report_status == REPORT_OK
        and counts["passed"] >= 1
        and counts["skipped"] == 0
        and counts["xfailed"] == 0
        and counts["failed"] == 0
        and (expected_tests is None or tests_run(counts) == expected_tests)
    )


def _self_check() -> None:
    assert is_pass(0, {"passed": 1, "failed": 0, "skipped": 0, "xfailed": 0})
    assert not is_pass(0, {"passed": 1, "failed": 0, "skipped": 1, "xfailed": 0})
    assert not is_pass(0, {"passed": 1, "failed": 0, "skipped": 0, "xfailed": 1})
    assert not is_pass(0, empty_counts())
    assert not is_pass(1, {"passed": 1, "failed": 0, "skipped": 0, "xfailed": 0})
    assert not is_pass(0, {"passed": 1, "failed": 0, "skipped": 0, "xfailed": 0}, REPORT_UNPARSEABLE)
    assert not is_pass(0, {"passed": 1, "failed": 1, "skipped": 0, "xfailed": 0})
    assert is_pass(0, {"passed": 2, "failed": 0, "skipped": 0, "xfailed": 0}, expected_tests=2)
    assert not is_pass(0, {"passed": 2, "failed": 0, "skipped": 0, "xfailed": 0}, expected_tests=3)


if __name__ == "__main__":
    _self_check()
