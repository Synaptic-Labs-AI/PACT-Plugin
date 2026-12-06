"""
Integration tests for #453 session_consolidated detection.

These tests exercise the full journal write → journal read → detector
decision chain without mocking `read_events`. Unlike the isolated-unit
tests in test_session_end.py::TestCheckUnpausedPr (which patch
`session_end.read_events` with synthetic event lists), these tests write
real events to a tmp-path journal via append_event and let the detector
read them back. This pins the plumbing end-to-end so a regression that
corrupts the journal path, the event serialization, or the event-type
filter — any of which would pass the unit tests — is caught here.

Coverage:

T23 regression (session 9097e100 scenario):
 1. /PACT:wrap-up after PR merged mid-session → no warning
 2. /PACT:pause with consolidation → no warning (pause-path symmetry)
 3. Multiple /PACT:wrap-up runs in one session (idempotent, N events) → no warning

Ordering invariants:
 4. A consolidation older than the latest review_dispatch covers an earlier
    PR, not this one, so it does not short-circuit
 6. Multiple review_dispatch events + one later session_consolidated → no warning

AC#4 (no-network) end-to-end guarantee:
 7. When session_consolidated is present, check_pr_state MUST NOT be called
    (pin via subprocess.run patch that would flake if invoked against a
    fixture PR number)

AC#2 end-to-end (Fix A defense-in-depth):
 8. review_dispatch present, no session_consolidated, gh reports MERGED → warns
    that /PACT:wrap-up did not run, unless a wrap-up session_end (source
    "wrap-up") at or after the latest review_dispatch covers it
 9. review_dispatch present, no session_consolidated, gh reports CLOSED → no warning
10. review_dispatch present, no session_consolidated, gh reports OPEN → warning fires

AC#3 true-positive preservation:
11. review_dispatch present, no session_consolidated, no pause, gh fails → warning fires
12. Legacy pause-covers-review path still works with no session_consolidated event
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from clock_shift.clock_shift_env import carry_clock_shift
from helpers import CHILD_PYTHON

# Absolute path to session_journal.py for subprocess-level bash tests. Computed
# here so the bash-template tests (TestPauseBashConditionalEmission,
# TestUnsubstitutedPlaceholderFailureMode) do not need to re-derive it.
_PACT_PLUGIN_DIR = Path(__file__).parent.parent
_SESSION_JOURNAL_PY = str(_PACT_PLUGIN_DIR / "hooks" / "shared" / "session_journal.py")


# ---------------------------------------------------------------------------
# Fixtures — real journal writes into tmp_path
# ---------------------------------------------------------------------------


@pytest.fixture
def session_dir(tmp_path):
    """Return a concrete session-directory path (string, not yet created)."""
    return str(tmp_path / ".claude" / "pact-sessions" / "test-project" / "test-session-id")


@pytest.fixture(autouse=True)
def _redirect_journal_path(monkeypatch, session_dir):
    """Point both write and read paths at the tmp session_dir.

    session_journal._get_session_dir() is the single hook the journal
    uses to resolve the implicit journal path (via _journal_path ->
    session_dir + "session-journal.jsonl"). Monkeypatching it for the
    module under test routes append_event + read_events at the tmp
    path without needing a full pact_context initialization dance.
    """
    import shared.session_journal as sj
    monkeypatch.setattr(sj, "_get_session_dir", lambda: session_dir)


@pytest.fixture(autouse=True)
def _default_check_pr_state():
    """Default: fake gh as OPEN so tests that do NOT patch it explicitly
    (i.e. the "session_consolidated present → short-circuit" cases) do
    not shell out to real gh against fixture PR numbers.

    Individual tests that exercise the Fix A MERGED/CLOSED/OPEN branches
    patch session_end.check_pr_state with their own return_value (inner
    patch wins over the fixture).
    """
    with patch("session_end.check_pr_state", return_value="OPEN"):
        yield


def _write_event(event_type, **fields):
    """Helper: construct + append a real journal event.

    Uses make_event + append_event so the test exercises the real
    serializer, schema validator, and atomic write path — not a bare
    file write. This catches regressions in the write path (e.g. a
    schema change that silently drops an event) that a synthetic
    read_events mock would hide.
    """
    from shared.session_journal import append_event, make_event

    event = make_event(event_type, **fields)
    assert append_event(event) is True, (
        f"append_event failed for {event_type!r} — test fixture setup "
        f"is broken, not the detector under test."
    )
    return event


# ---------------------------------------------------------------------------
# T23 regression: session 9097e100 scenario end-to-end
# ---------------------------------------------------------------------------


class TestSessionConsolidatedRegression:
    """End-to-end pins for the canonical #453 false-positive scenarios.

    Session 9097e100 (2026-04-17) was the originating case for #453:
    PR #447 was merged mid-session, /PACT:wrap-up ran, SessionEnd still
    surfaced the "PR is open but pause-mode was not run" warning. These
    tests reproduce the event sequence with real journal writes.
    """

    def test_wrap_up_after_pr_merged_mid_session(self, session_dir):
        """T23 canonical regression: wrap-up after PR merged → no warning.

        Event sequence matches session 9097e100's wrap-up run:
        1. review_dispatch for PR #447 (user dispatched review earlier)
        2. session_end (wrap-up step 5 drain-before-close)
        3. session_consolidated (wrap-up step 5 new write — the #453 fix)
        4. SessionEnd hook fires check_unpaused_pr
        """
        from session_end import check_unpaused_pr

        _write_event(
            "review_dispatch",
            pr_number=447,
            pr_url="https://github.com/org/repo/pull/447",
            reviewers=["backend-coder"],
        )
        _write_event("session_end", source="wrap-up", pr_state="MERGED", pr_number=447)
        _write_event("session_consolidated", **{"pass": 2, "task_count": 7, "memories_saved": 3})

        with patch("session_end.check_pr_state", return_value="MERGED"):
            warning = check_unpaused_pr(tasks=None, project_slug="test-project")

        assert warning is None, (
            f"T23 regression: wrap-up after merged PR must not warn. "
            f"Got: {warning!r}"
        )

    def test_pause_with_consolidation(self, session_dir):
        """Pause-path symmetry: /PACT:pause with consolidation → no warning.

        Pins that Fix B covers the pause path as well as the wrap-up
        path — a session that paused after consolidating must not warn
        regardless of the review_dispatch / session_paused timestamp
        ordering.
        """
        from session_end import check_unpaused_pr

        _write_event(
            "review_dispatch",
            pr_number=100,
            pr_url="https://github.com/org/repo/pull/100",
            reviewers=["backend-coder"],
        )
        _write_event("session_consolidated", **{"pass": 2, "task_count": 3, "memories_saved": 1})
        _write_event(
            "session_paused",
            pr_number=100,
            pr_url="https://github.com/org/repo/pull/100",
            branch="feat/test",
            worktree_path="/tmp/wt",
            consolidation_completed=True,
        )

        warning = check_unpaused_pr(tasks=None, project_slug="test-project")

        assert warning is None

    def test_multiple_wrap_up_runs_in_one_session(self, session_dir):
        """Multiple session_consolidated events (N-run wrap-up) → no warning.

        A session that ran /PACT:wrap-up more than once (e.g. user
        cancelled the first attempt, ran it again after fixing a
        blocker) will have N session_consolidated events in the
        journal. The detector's `if read_events(...)` falsy-check is
        a truthy list → still short-circuits.
        """
        from session_end import check_unpaused_pr

        _write_event(
            "review_dispatch",
            pr_number=200,
            pr_url="https://github.com/org/repo/pull/200",
            reviewers=["backend-coder"],
        )
        _write_event("session_consolidated", **{"pass": 2, "task_count": 1})
        _write_event("session_consolidated", **{"pass": 2, "task_count": 5})
        _write_event("session_consolidated", **{"pass": 2, "task_count": 7})

        warning = check_unpaused_pr(tasks=None, project_slug="test-project")

        assert warning is None


# ---------------------------------------------------------------------------
# Adversarial D5 ordering invariants
# ---------------------------------------------------------------------------


class TestSessionConsolidatedOrderingInvariants:
    """Pin that the Fix B short-circuit is scoped to the latest PR.

    A consolidation short-circuits only when it is at or after the latest
    review_dispatch (or when no PR was dispatched for review at all). An
    earlier wrap-up's consolidation says nothing about a PR dispatched
    after it.
    """

    def test_stale_session_consolidated_does_not_short_circuit(self, session_dir):
        """session_consolidated ts < review_dispatch ts → the new PR still warns.

        Simulates a session where an earlier wrap-up ran (leaving a
        stale session_consolidated event), and a later review_dispatch
        fired for a new PR that was never paused or wrapped up.
        """
        from session_end import check_unpaused_pr

        # Stale consolidated event (older timestamp).
        _write_event(
            "session_consolidated",
            ts="2026-01-01T00:00:00Z",
            **{"pass": 2, "task_count": 1},
        )
        # Newer review dispatch.
        _write_event(
            "review_dispatch",
            ts="2026-04-17T12:00:00Z",
            pr_number=555,
            pr_url="https://github.com/org/repo/pull/555",
            reviewers=["backend-coder"],
        )

        warning = check_unpaused_pr(tasks=None, project_slug="test-project")

        assert warning is not None and "PR #555" in warning, (
            f"A consolidation older than the latest review must not cover "
            f"it. Got: {warning!r}"
        )

    def test_a_consolidation_with_no_review_dispatch_short_circuits(self, session_dir):
        """SE9: no review_dispatch, any session_consolidated → None, even
        for a merged PR found through task metadata."""
        from session_end import check_unpaused_pr

        _write_event("session_consolidated", **{"pass": 2})
        tasks = [{"metadata": {"pr_number": 812}}]

        with patch("session_end.check_pr_state", return_value="MERGED"):
            warning = check_unpaused_pr(tasks=tasks, project_slug="test-project")

        assert warning is None

    def test_multiple_review_dispatches_with_one_consolidated(self, session_dir):
        """Multiple review_dispatch events + one session_consolidated → no warning.

        Pins that a session with multiple PR dispatches where
        consolidation ran (even once) is treated as consolidated
        overall. Regression guard against a bad fix that tried to
        "match" consolidated events to specific review events by PR
        number.
        """
        from session_end import check_unpaused_pr

        _write_event(
            "review_dispatch",
            pr_number=101,
            pr_url="https://github.com/org/repo/pull/101",
            reviewers=["backend-coder"],
        )
        _write_event(
            "review_dispatch",
            pr_number=202,
            pr_url="https://github.com/org/repo/pull/202",
            reviewers=["backend-coder"],
        )
        _write_event(
            "review_dispatch",
            pr_number=303,
            pr_url="https://github.com/org/repo/pull/303",
            reviewers=["backend-coder"],
        )
        _write_event("session_consolidated", **{"pass": 2})

        warning = check_unpaused_pr(tasks=None, project_slug="test-project")

        assert warning is None


# ---------------------------------------------------------------------------
# AC#4 end-to-end (no network for wrap-up path)
# ---------------------------------------------------------------------------


class TestSessionConsolidatedNoNetworkGuarantee:
    """End-to-end pin of AC#4: wrap-up path invokes zero gh subprocess calls.

    Architectural guarantee: when session_consolidated is in the
    journal, check_pr_state is never reached because the short-circuit
    runs first. These tests patch subprocess.run in the real gh_helpers
    module and assert zero invocations — catching a regression that
    re-ordered the short-circuit after the gh call.
    """

    def test_wrap_up_path_invokes_zero_gh_calls(self, session_dir):
        """AC#4 end-to-end: session_consolidated present → subprocess.run NOT called.

        Patches shared.gh_helpers.subprocess.run (the real source of
        gh invocations) and asserts it was never called. The autouse
        _default_check_pr_state fixture normally intercepts at the
        session_end.check_pr_state boundary; this test drops that mock
        by overriding with a real pass-through so we can observe what
        the native code would have done.

        A regression that moved the check_pr_state call above the
        session_consolidated short-circuit (or deleted the short-
        circuit) would surface here as subprocess.run being called.
        """
        from session_end import check_unpaused_pr

        _write_event(
            "review_dispatch",
            pr_number=777,
            pr_url="https://github.com/org/repo/pull/777",
            reviewers=["backend-coder"],
        )
        # What wrap-up step 5 writes: its session_end, then the consolidation.
        _write_event("session_end", source="wrap-up", pr_state="MERGED", pr_number=777)
        _write_event("session_consolidated", **{"pass": 2})

        # Override the autouse check_pr_state mock with the REAL
        # gh_helpers.check_pr_state import so we can patch the
        # underlying subprocess.run and assert zero calls.
        from shared.gh_helpers import check_pr_state as real_check_pr_state

        with patch("session_end.check_pr_state", real_check_pr_state), \
             patch("shared.gh_helpers.subprocess.run") as mock_run:
            mock_run.side_effect = AssertionError(
                "AC#4 violation: subprocess.run was called despite "
                "session_consolidated being in the journal"
            )
            warning = check_unpaused_pr(
                tasks=None,
                project_slug="test-project",
            )

        assert warning is None
        assert mock_run.call_count == 0, (
            f"AC#4 violation: subprocess.run called {mock_run.call_count} "
            f"times when it should have been skipped by the short-circuit."
        )


# ---------------------------------------------------------------------------
# AC#2 end-to-end (Fix A defense-in-depth)
# ---------------------------------------------------------------------------


class TestLivePrStateFixAEndToEnd:
    """End-to-end Fix A: live gh check catches merged/closed PRs with no wrap-up.

    These tests cover the scenario where neither Fix B (no
    session_consolidated in journal) nor the legacy pause-vs-review
    path caught the merged/closed state, and the last-line-of-defense
    gh call must make the correct decision.
    """

    def test_merged_pr_no_wrap_up_warns(self, session_dir):
        """SE1: review dispatched, no consolidation, no wrap-up, gh says
        MERGED (e.g. merged on the web UI) → warns that wrap-up did not run."""
        from session_end import check_unpaused_pr

        _write_event(
            "review_dispatch",
            pr_number=447,
            pr_url="https://github.com/org/repo/pull/447",
            reviewers=["backend-coder"],
        )
        # Note: NO session_consolidated, NO session_paused.

        with patch("session_end.check_pr_state", return_value="MERGED"):
            warning = check_unpaused_pr(
                tasks=None,
                project_slug="test-project",
            )

        assert warning is not None
        assert "PR #447 was merged" in warning
        assert "/PACT:wrap-up" in warning

    @pytest.mark.parametrize("session_end_ts,source,warns", [
        pytest.param("2026-04-17T13:00:00Z", "wrap-up", False, id="SE2-wrap-up-after-review"),
        pytest.param("2026-04-17T12:00:00Z", "wrap-up", False, id="SE2-wrap-up-same-second"),
        pytest.param("2026-04-17T11:00:00Z", "wrap-up", True, id="SE3-wrap-up-before-review"),
        pytest.param("2026-04-17T13:00:00Z", None, True, id="SE10-hook-session-end-no-source"),
        # Any source other than wrap-up proves nothing: a check that counted
        # every sourced session_end would pass the no-source arm above.
        pytest.param("2026-04-17T13:00:00Z", "pause", True, id="SE11-pause-source-after-review"),
        pytest.param("2026-04-17T13:00:00Z", "Wrap-up", True, id="SE11-source-is-case-exact"),
    ])
    def test_merged_pr_and_a_session_end(self, session_dir, session_end_ts, source, warns):
        """Only a session_end with source "wrap-up", at or after the latest
        review_dispatch, proves wrap-up ran for the merged PR."""
        from session_end import check_unpaused_pr

        _write_event(
            "review_dispatch",
            ts="2026-04-17T12:00:00Z",
            pr_number=450,
            pr_url="https://github.com/org/repo/pull/450",
            reviewers=["backend-coder"],
        )
        fields = {"source": source, "pr_state": "MERGED", "pr_number": 450} if source else {}
        _write_event("session_end", ts=session_end_ts, **fields)

        with patch("session_end.check_pr_state", return_value="MERGED"):
            warning = check_unpaused_pr(tasks=None, project_slug="test-project")

        if warns:
            assert warning is not None and "PR #450 was merged" in warning
        else:
            assert warning is None

    @pytest.mark.parametrize("fields", [
        pytest.param({"pr_state": "OPEN", "pr_number": 454}, id="N1-open-state"),
        pytest.param({"pr_state": "NONE"}, id="none-state"),
        pytest.param({"pr_state": "UNKNOWN"}, id="unknown-state"),
        pytest.param({"pr_state": "MERGED", "pr_number": 999}, id="other-pr"),
        pytest.param({}, id="no-state"),
    ])
    def test_a_wrap_up_that_did_not_record_this_pr_merged_does_not_silence(
        self, session_dir, fields
    ):
        """N1: wrap-up silences the merged warning only when it recorded THIS
        PR as MERGED. A wrap-up that saw the PR OPEN and then the PR merged
        on the web UI still warns."""
        from session_end import check_unpaused_pr

        _write_event(
            "review_dispatch",
            ts="2026-04-17T12:00:00Z",
            pr_number=454,
            pr_url="https://github.com/org/repo/pull/454",
            reviewers=["backend-coder"],
        )
        _write_event("session_end", ts="2026-04-17T13:00:00Z", source="wrap-up", **fields)

        with patch("session_end.check_pr_state", return_value="MERGED"):
            warning = check_unpaused_pr(tasks=None, project_slug="test-project")

        assert warning is not None and "PR #454 was merged" in warning

    def test_a_digit_string_task_pr_matches_an_int_wrap_up_record(self, session_dir):
        """The task-metadata fallback may carry the PR as a string; the reader
        converts it before matching. No gh call."""
        from session_end import check_unpaused_pr

        _write_event("session_end", source="wrap-up", pr_state="MERGED", pr_number=455)
        tasks = [{"metadata": {"pr_number": "455"}}]

        with patch("session_end.check_pr_state") as gh:
            warning = check_unpaused_pr(tasks=tasks, project_slug="test-project")

        assert warning is None
        gh.assert_not_called()

    @pytest.mark.parametrize("wrap_up,warns", [
        pytest.param(False, True, id="SE8-no-wrap-up-warns"),
        pytest.param(True, False, id="SE8-wrap-up-silences"),
    ])
    def test_merged_pr_with_no_review_dispatch(self, session_dir, wrap_up, warns):
        """SE8: the PR is found through task metadata, no review_dispatch."""
        from session_end import check_unpaused_pr

        if wrap_up:
            _write_event("session_end", source="wrap-up", pr_state="MERGED", pr_number=451)
        tasks = [{"metadata": {"pr_number": 451}}]

        with patch("session_end.check_pr_state", return_value="MERGED"):
            warning = check_unpaused_pr(tasks=tasks, project_slug="test-project")

        if warns:
            assert warning is not None and "PR #451 was merged" in warning
        else:
            assert warning is None

    @staticmethod
    def _cover_after_review(kind):
        """A review at 12:00, then a pause or a consolidation at 13:00."""
        _write_event(
            "review_dispatch",
            ts="2026-04-17T12:00:00Z",
            pr_number=452,
            pr_url="https://github.com/org/repo/pull/452",
            reviewers=["backend-coder"],
        )
        if kind == "pause":
            _write_event(
                "session_paused",
                ts="2026-04-17T13:00:00Z",
                pr_number=452,
                pr_url="https://github.com/org/repo/pull/452",
                branch="feat/test",
                worktree_path="/tmp/wt",
                consolidation_completed=True,
            )
        else:
            _write_event("session_consolidated", ts="2026-04-17T13:00:00Z", **{"pass": 2})

    @pytest.mark.parametrize("kind", ["pause", "consolidation"])
    def test_a_pause_or_consolidation_after_review_does_not_silence_a_merge(
        self, session_dir, kind
    ):
        """Only wrap-up's session_end proves wrap-up ran. A pause (or its
        consolidation) after the review covers an OPEN PR, not a MERGED one."""
        from session_end import check_unpaused_pr

        self._cover_after_review(kind)
        with patch("session_end.check_pr_state", return_value="MERGED") as gh:
            warning = check_unpaused_pr(tasks=None, project_slug="test-project")

        assert warning is not None and "PR #452 was merged" in warning
        assert gh.call_count == 1

    @pytest.mark.parametrize("state", ["OPEN", "", "CLOSED"])
    @pytest.mark.parametrize("kind", ["pause", "consolidation"])
    def test_a_pause_or_consolidation_after_review_covers_an_unmerged_pr(
        self, session_dir, kind, state
    ):
        from session_end import check_unpaused_pr

        self._cover_after_review(kind)
        with patch("session_end.check_pr_state", return_value=state):
            warning = check_unpaused_pr(tasks=None, project_slug="test-project")

        assert warning is None

    @pytest.mark.parametrize("bad_ts", [5, "not-a-time", None])
    def test_a_corrupt_ts_never_proves_wrap_up_ran(self, session_dir, bad_ts):
        """B8: a wrap-up session_end whose ts does not parse proves nothing,
        and nothing raises."""
        from session_end import check_unpaused_pr

        _write_event(
            "review_dispatch",
            ts="2026-04-17T12:00:00Z",
            pr_number=453,
            pr_url="https://github.com/org/repo/pull/453",
            reviewers=["backend-coder"],
        )
        _write_event("session_end", source="wrap-up", pr_state="MERGED", pr_number=453)
        _write_event("session_consolidated", **{"pass": 2})
        import shared.session_journal as sj

        events = sj.read_events()
        for ev in events:
            if ev["type"] in ("session_end", "session_consolidated"):
                ev["ts"] = bad_ts
        with patch("session_end.read_events",
                   lambda t=None: [e for e in events if t is None or e["type"] == t]), \
             patch("session_end.check_pr_state", return_value="MERGED"):
            warning = check_unpaused_pr(tasks=None, project_slug="test-project")

        assert warning is not None and "PR #453 was merged" in warning

    def test_closed_pr_no_consolidation_short_circuits(self, session_dir):
        """AC#2 sibling: gh says CLOSED → no warning."""
        from session_end import check_unpaused_pr

        _write_event(
            "review_dispatch",
            pr_number=448,
            pr_url="https://github.com/org/repo/pull/448",
            reviewers=["backend-coder"],
        )

        with patch("session_end.check_pr_state", return_value="CLOSED"):
            warning = check_unpaused_pr(
                tasks=None,
                project_slug="test-project",
            )

        assert warning is None

    def test_open_pr_no_consolidation_warns(self, session_dir):
        """True-positive: gh says OPEN + no consolidation → warning fires."""
        from session_end import check_unpaused_pr

        _write_event(
            "review_dispatch",
            pr_number=449,
            pr_url="https://github.com/org/repo/pull/449",
            reviewers=["backend-coder"],
        )

        with patch("session_end.check_pr_state", return_value="OPEN"):
            warning = check_unpaused_pr(
                tasks=None,
                project_slug="test-project",
            )

        assert warning is not None
        assert "PR #449" in warning

    def test_gh_offline_no_consolidation_conservative_warns(self, session_dir):
        """Fail-open: gh returns "" (offline / missing) → warn conservatively.

        End-to-end pin of the fail-open contract: if we cannot
        distinguish "offline" from "PR actually open," we keep the
        warning. Regression guard against a bad fix that treats the
        empty sentinel as "safe to skip."
        """
        from session_end import check_unpaused_pr

        _write_event(
            "review_dispatch",
            pr_number=500,
            pr_url="https://github.com/org/repo/pull/500",
            reviewers=["backend-coder"],
        )

        with patch("session_end.check_pr_state", return_value=""):
            warning = check_unpaused_pr(
                tasks=None,
                project_slug="test-project",
            )

        assert warning is not None
        assert "PR #500" in warning


class TestMergedPrRealHook:
    """The real SessionEnd hook and the real journal CLI, as subprocesses.

    The only double is `gh`: a script on PATH that prints MERGED. The
    wrap-up arm writes its session_end through the CLI the way wrap-up
    step 5 does, so the hook reads the event exactly as wrap-up writes it."""

    SID = "merged-sid"
    PROJECT = "/merged/project"

    def _world(self, tmp_path):
        from shared.pact_context import project_slug

        sd = tmp_path / "pact-sessions" / project_slug(self.PROJECT) / self.SID
        sd.mkdir(parents=True)
        (sd / "pact-session-context.json").write_text(json.dumps({
            "session_id": self.SID, "project_dir": self.PROJECT, "team_name": "session-merged",
        }))
        bindir = tmp_path / "bin"
        bindir.mkdir()
        gh = bindir / "gh"
        gh.write_text("#!/bin/sh\necho MERGED\n")
        gh.chmod(0o755)
        env = carry_clock_shift({
            "PATH": f"{bindir}:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "CLAUDE_CONFIG_DIR": str(tmp_path),
            "CLAUDE_PROJECT_DIR": self.PROJECT,
        })
        return sd, env

    def _journal(self, sd, env, event_type, payload):
        result = subprocess.run(
            [CHILD_PYTHON, _SESSION_JOURNAL_PY, "write", "--type", event_type,
             "--session-dir", str(sd), "--stdin"],
            input=json.dumps(payload), capture_output=True, text=True, env=env,
            timeout=30, check=False,
        )
        assert result.returncode == 0 and not result.stderr, result.stderr

    def _session_end_warning(self, sd, env):
        result = subprocess.run(
            [CHILD_PYTHON, str(_PACT_PLUGIN_DIR / "hooks" / "session_end.py")],
            input=json.dumps({"hook_event_name": "SessionEnd", "session_id": self.SID,
                              "cwd": self.PROJECT, "reason": "exit"}),
            capture_output=True, text=True, env=env, timeout=60, check=False,
        )
        assert result.returncode == 0, result.stderr
        events = [json.loads(line) for line in
                  (sd / "session-journal.jsonl").read_text().splitlines()]
        hook_ends = [e for e in events if e["type"] == "session_end" and "source" not in e]
        assert len(hook_ends) == 1, events
        return hook_ends[0].get("warning")

    def test_a_merge_with_no_wrap_up_warns(self, tmp_path):
        sd, env = self._world(tmp_path)
        self._journal(sd, env, "review_dispatch", {
            "pr_number": 42, "pr_url": "https://github.com/o/r/pull/42", "reviewers": ["x"]})

        warning = self._session_end_warning(sd, env)

        assert warning is not None and "PR #42 was merged" in warning

    def test_a_wrap_up_session_end_silences_the_merge_warning(self, tmp_path):
        sd, env = self._world(tmp_path)
        self._journal(sd, env, "review_dispatch", {
            "pr_number": 42, "pr_url": "https://github.com/o/r/pull/42", "reviewers": ["x"]})
        self._journal(sd, env, "session_end", {"source": "wrap-up", "pr_state": "MERGED", "pr_number": 42})

        assert self._session_end_warning(sd, env) is None

    def test_a_wrap_up_that_recorded_open_does_not_silence_a_later_merge(self, tmp_path):
        """N1 on the real hook: wrap-up recorded the PR OPEN; the PR merged
        afterwards; the session end still warns."""
        sd, env = self._world(tmp_path)
        self._journal(sd, env, "review_dispatch", {
            "pr_number": 42, "pr_url": "https://github.com/o/r/pull/42", "reviewers": ["x"]})
        self._journal(sd, env, "session_end", {"source": "wrap-up", "pr_state": "OPEN", "pr_number": 42})

        warning = self._session_end_warning(sd, env)

        assert warning is not None and "PR #42 was merged" in warning

    def test_a_pause_after_review_does_not_silence_the_merge_warning(self, tmp_path):
        sd, env = self._world(tmp_path)
        self._journal(sd, env, "review_dispatch", {
            "pr_number": 42, "pr_url": "https://github.com/o/r/pull/42", "reviewers": ["x"]})
        self._journal(sd, env, "session_paused", {
            "pr_number": 42, "pr_url": "https://github.com/o/r/pull/42", "branch": "b",
            "worktree_path": "/tmp/wt", "consolidation_completed": True})
        self._journal(sd, env, "session_consolidated", {"pass": 2})

        warning = self._session_end_warning(sd, env)

        assert warning is not None and "PR #42 was merged" in warning

    def test_a_corrupt_ts_neither_proves_wrap_up_nor_skips_cleanup(self, tmp_path):
        """B8: hand-corrupted timestamps on a real journal. The hook still
        writes its session_end (with the merge warning: nothing proves
        wrap-up) and still runs the cleanup that follows."""
        sd, env = self._world(tmp_path)
        self._journal(sd, env, "review_dispatch", {
            "pr_number": 42, "pr_url": "https://github.com/o/r/pull/42", "reviewers": ["x"]})
        with (sd / "session-journal.jsonl").open("a") as journal:
            journal.write(json.dumps({"v": 1, "type": "session_end", "source": "wrap-up", "pr_state": "MERGED", "pr_number": 42, "ts": 5}) + "\n")
            journal.write(json.dumps({"v": 1, "type": "session_consolidated", "pass": 2, "ts": "garbage"}) + "\n")

        warning = self._session_end_warning(sd, env)

        assert warning is not None and "PR #42 was merged" in warning
        types = [json.loads(line)["type"] for line in
                 (sd / "session-journal.jsonl").read_text().splitlines()]
        assert "cleanup_summary" in types

    def test_a_fault_in_the_pr_check_does_not_skip_the_session_end_or_cleanup(self, tmp_path):
        """A task whose metadata is not an object makes the PR check raise.
        The hook still writes its session_end and runs the cleanup."""
        sd, env = self._world(tmp_path)
        task_dir = tmp_path / "tasks" / "session-merged"
        task_dir.mkdir(parents=True)
        (task_dir / "1.json").write_text(json.dumps({"id": "1", "metadata": "corrupt"}))
        self._journal(sd, env, "session_start", {"session_id": self.SID, "project_dir": self.PROJECT})

        assert self._session_end_warning(sd, env) is None
        types = [json.loads(line)["type"] for line in
                 (sd / "session-journal.jsonl").read_text().splitlines()]
        assert "cleanup_summary" in types


class TestResumeDigestShowsOnlyTheCurrentWarning:
    """The resume digest, read from a real journal: a session_end warning shows
    only while no later session_end supersedes it."""

    def test_two_resumes_do_not_reprint_a_superseded_warning(self, session_dir):
        from shared.session_resume import _build_journal_resume

        merged = (
            "PR #42 was merged but /PACT:wrap-up did not run: the consolidation "
            "and the retrospective were skipped. Run /PACT:wrap-up."
        )
        _write_event("session_start", session_id="s1", project_dir="/p")
        _write_event("review_dispatch", pr_number=42,
                     pr_url="https://github.com/o/r/pull/42", reviewers=["x"])
        _write_event("session_end", warning=merged)

        first = _build_journal_resume(session_dir)
        assert first is not None and merged in first

        # The resumed session runs wrap-up, then ends cleanly.
        _write_event("session_start", session_id="s1", project_dir="/p")
        _write_event("session_end", source="wrap-up")
        _write_event("session_end")

        second = _build_journal_resume(session_dir) or ""
        assert "**Warning**" not in second

    def test_only_the_latest_warning_shows(self, session_dir):
        from shared.session_resume import _build_journal_resume

        _write_event("session_start", session_id="s1", project_dir="/p")
        _write_event("session_end", warning="older open-PR warning")
        _write_event("session_start", session_id="s1", project_dir="/p")
        _write_event("session_end", warning="newer open-PR warning")

        digest = _build_journal_resume(session_dir)

        assert digest is not None
        assert digest.count("**Warning**") == 1
        assert "newer open-PR warning" in digest
        assert "older open-PR warning" not in digest


# ---------------------------------------------------------------------------
# AC#3 true-positive preservation + legacy path preservation
# ---------------------------------------------------------------------------


class TestTruePositivePreservation:
    """Ensure the fix did not swallow genuine warning cases.

    AC#3 (true-positive preservation): a session that dispatched review
    but did NOT run consolidation must still warn. Tests here write
    only the events that existed before the fix and assert the warning
    still fires.
    """

    def test_legacy_pause_covers_review_still_works(self, session_dir):
        """M2 pinned: pause ts >= review ts → legacy no-warning path preserved."""
        from session_end import check_unpaused_pr

        _write_event(
            "review_dispatch",
            ts="2026-04-17T10:00:00Z",
            pr_number=600,
            pr_url="https://github.com/org/repo/pull/600",
            reviewers=["backend-coder"],
        )
        _write_event(
            "session_paused",
            ts="2026-04-17T11:00:00Z",
            pr_number=600,
            pr_url="https://github.com/org/repo/pull/600",
            branch="feat/test",
            worktree_path="/tmp/wt",
            consolidation_completed=True,
        )

        # Default check_pr_state autouse returns OPEN; this path
        # should never reach Fix A because the pause covers the review.
        warning = check_unpaused_pr(tasks=None, project_slug="test-project")

        assert warning is None

    def test_review_dispatch_without_consolidation_or_pause_warns(self, session_dir):
        """AC#3: pure true-positive case — dispatched review, quit without anything else."""
        from session_end import check_unpaused_pr

        _write_event(
            "review_dispatch",
            pr_number=700,
            pr_url="https://github.com/org/repo/pull/700",
            reviewers=["backend-coder"],
        )
        # No session_consolidated, no session_paused. Autouse check_pr_state is OPEN.

        warning = check_unpaused_pr(tasks=None, project_slug="test-project")

        assert warning is not None
        assert "PR #700" in warning


# ---------------------------------------------------------------------------
# Pre-existing journal compatibility
# ---------------------------------------------------------------------------


class TestPreExistingJournalCompat:
    """Journals written before the #453 fix must continue to validate.

    Architect's risk table: "Old journals without session_consolidated
    cause regressions — Likelihood: None (verified)". These tests pin
    that the append-only journal is forward-compatible: a journal
    written by a pre-fix session (zero session_consolidated events)
    produces the same detector output it always did.
    """

    def test_missing_journal_file_is_fail_open(self, session_dir):
        """Non-existent journal → read_events returns [] → legacy path runs.

        Simulates a session_end where the journal was never created
        (e.g. crashed before first append). read_events fail-opens to
        [] on every event_type query, so the detector treats it as "no
        consolidation, no review, no pause" → returns None (no PR to
        warn about).
        """
        from session_end import check_unpaused_pr

        # Do NOT write any events — journal file will not exist.
        warning = check_unpaused_pr(tasks=None, project_slug="test-project")

        assert warning is None

    def test_corrupt_journal_line_is_fail_open(self, session_dir):
        """Malformed JSON line → silently skipped; valid events parse.

        Matches session_journal.py's per-line fail-open contract:
        each event is self-contained; one bad line does not poison
        the scan. A corrupted session_consolidated line surfaces as
        "no consolidation event" which falls through to legacy logic
        — correctly conservative behavior.
        """
        from session_end import check_unpaused_pr

        # Write a valid review_dispatch first.
        _write_event(
            "review_dispatch",
            pr_number=800,
            pr_url="https://github.com/org/repo/pull/800",
            reviewers=["backend-coder"],
        )
        # Append a garbage line to the journal.
        journal_file = Path(session_dir) / "session-journal.jsonl"
        with journal_file.open("a", encoding="utf-8") as f:
            f.write("{this is not valid JSON\n")

        # Autouse check_pr_state returns OPEN. Garbage line skipped;
        # review_dispatch still visible; no session_consolidated →
        # falls through to Fix A → OPEN → warn.
        warning = check_unpaused_pr(tasks=None, project_slug="test-project")

        assert warning is not None
        assert "PR #800" in warning

    def test_pre_existing_journal_with_only_legacy_events_unchanged(self, session_dir):
        """Journal with no session_consolidated events → legacy detector behavior.

        Pins that a session whose journal predates the fix (only has
        the 2023-era events: session_start, agent_handoff,
        review_dispatch, session_paused) produces the same
        check_unpaused_pr output it produced before the fix landed.
        No behavioral regression on upgrade.
        """
        from session_end import check_unpaused_pr

        # Legacy events only — mirrors a journal from before #453.
        _write_event(
            "session_start",
            session_id="legacy-session",
            project_dir="/test/project",
        )
        _write_event(
            "review_dispatch",
            ts="2026-01-01T00:00:00Z",
            pr_number=900,
            pr_url="https://github.com/org/repo/pull/900",
            reviewers=["backend-coder"],
        )
        _write_event(
            "session_paused",
            ts="2026-01-02T00:00:00Z",
            pr_number=900,
            pr_url="https://github.com/org/repo/pull/900",
            branch="feat/legacy",
            worktree_path="/tmp/legacy-wt",
            consolidation_completed=True,
        )

        # Legacy pause-covers-review path: no warning, no gh call needed.
        warning = check_unpaused_pr(tasks=None, project_slug="test-project")

        assert warning is None


# ---------------------------------------------------------------------------
# Review cycle-1 L1: pause.md shell-guarded conditional emission
# ---------------------------------------------------------------------------


def _literal_command_template(filename, marker, *, readback_count, values):
    """Return one current command fence, rendered only with safe test values."""
    text = (_PACT_PLUGIN_DIR / "commands" / filename).read_text(encoding="utf-8")
    blocks = [
        match.group(1)
        for match in re.finditer(r"```bash\n(.*?)\n```", text, re.DOTALL)
        if marker in match.group(1)
    ]
    assert len(blocks) == 1, f"{filename}: expected one literal bash block containing {marker!r}"
    template = blocks[0] + "\n"
    actual_readbacks = template.count("verify-last --stdin <<'JSON'")
    assert actual_readbacks == readback_count, (
        f"{filename}: literal source read-back count {actual_readbacks}, "
        f"expected {readback_count}; refusing to execute a drifted template"
    )
    for token, value in values.items():
        template = template.replace("{" + token + "}", str(value))
    leftovers = re.findall(r"\{[A-Za-z_][A-Za-z0-9_-]*\}", template)
    assert not leftovers, f"{filename}: unrendered placeholders {leftovers}"
    return template


def _inject_wrong_event_before_readback(template, session_dir, ordinal):
    """Put a valid wrong final event immediately before one literal read-back."""
    starts = list(re.finditer(r"^[ \t]*python3 -I .*verify-last --stdin <<'JSON'.*$", template, re.MULTILINE))
    assert 1 <= ordinal <= len(starts)
    wrong_write = (
        f'python3 "{_SESSION_JOURNAL_PY}" write \\\n'
        f"  --type session_refresh_consumed --session-dir '{session_dir}' --stdin <<'JSON'\n"
        '{"refresh_ts":"wrong-final-event"}\n'
        "JSON\n"
    )
    start = starts[ordinal - 1].start()
    return template[:start] + wrong_write + template[start:]


def _run_pause_bash(session_dir, *, true_or_false, wrong_readback=None):
    """Execute pause.md's literal step-5 block against a tmp session_dir."""
    template = _literal_command_template(
        "pause.md",
        "case '{true_or_false}' in",
        readback_count=2,
        values={
            "plugin_root": _PACT_PLUGIN_DIR,
            "session_dir": session_dir,
            "true_or_false": true_or_false,
            "task_count": 7,
            "memories_saved": 3,
            "pr_number": 123,
            "pr_url": "https://github.com/org/repo/pull/123",
            "branch": "feat/test",
            "worktree_path": "/tmp/wt",
            "team_name": "pact-test",
        },
    )
    if wrong_readback is not None:
        template = _inject_wrong_event_before_readback(
            template, session_dir, wrong_readback
        )
    return subprocess.run(
        ["bash", "-c", template],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )


def test_literal_extraction_rejects_missing_source_readback(tmp_path, monkeypatch):
    """A removed command-source read-back fails before the integration run."""
    source = (_PACT_PLUGIN_DIR / "commands" / "pause.md").read_text(encoding="utf-8")
    mutated = source.replace("verify-last --stdin", "verify-last# removed", 1)
    assert mutated != source
    (tmp_path / "commands").mkdir()
    (tmp_path / "commands" / "pause.md").write_text(mutated, encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "_PACT_PLUGIN_DIR", tmp_path)

    with pytest.raises(AssertionError, match="read-back count 1, expected 2"):
        _literal_command_template(
            "pause.md",
            "case '{true_or_false}' in",
            readback_count=2,
            values={},
        )


class TestPauseBashConditionalEmission:
    """Pin the pause.md shell-clamp at the bash-execution layer.

    Review cycle-1 L1 hardened the emission via `if ... then ... fi`;
    cycle-2 M2 tightens that into a three-branch `case/esac` validator
    that additionally fails fast when {true_or_false} is not literally
    `true` or `false`. Before the clamp, prose alone bound the
    contract; an orchestrator copy-pasting the template with an
    accidental typo (e.g. `True`, `TRUE`, `yes`, an empty placeholder)
    would silently take the no-op branch and drop the
    session_consolidated signal without warning.

    These tests execute the real bash template with each of the three
    branches and assert (a) the intended journal events land on the
    valid branches, (b) the invalid branch fails fast with a stderr
    message, non-zero exit, and no journal writes.
    """

    def test_guard_true_emits_both_events(self, tmp_path):
        """{true_or_false}='true' → both session_consolidated AND session_paused written."""
        session_dir = str(tmp_path)

        result = _run_pause_bash(session_dir, true_or_false="true")

        assert result.returncode == 0, (
            f"bash template failed under true branch: "
            f"stdout={result.stdout!r} stderr={result.stderr!r}"
        )

        journal = tmp_path / "session-journal.jsonl"
        assert journal.exists(), "journal file must exist after writes"
        lines = journal.read_text(encoding="utf-8").splitlines()
        types = [line.split('"type":"', 1)[1].split('"', 1)[0] for line in lines if line.strip()]
        assert "session_consolidated" in types, (
            f"true branch MUST emit session_consolidated. Got types: {types}"
        )
        assert "session_paused" in types, (
            f"true branch MUST emit session_paused. Got types: {types}"
        )

    def test_guard_false_emits_only_session_paused(self, tmp_path):
        """{true_or_false}='false' → session_consolidated SKIPPED, session_paused still written.

        Regression pin for review cycle-1 L1: removing the shell-clamp
        (restoring the unconditional write) causes this test to fail
        because session_consolidated would appear in the journal.
        """
        session_dir = str(tmp_path)

        result = _run_pause_bash(session_dir, true_or_false="false")

        assert result.returncode == 0, (
            f"bash template failed under false branch: "
            f"stdout={result.stdout!r} stderr={result.stderr!r}"
        )

        journal = tmp_path / "session-journal.jsonl"
        assert journal.exists(), "session_paused write must create the journal"
        lines = journal.read_text(encoding="utf-8").splitlines()
        types = [line.split('"type":"', 1)[1].split('"', 1)[0] for line in lines if line.strip()]
        assert "session_consolidated" not in types, (
            f"false branch MUST NOT emit session_consolidated. Got types: {types}"
        )
        assert "session_paused" in types, (
            f"false branch MUST still emit session_paused. Got types: {types}"
        )

    @pytest.mark.parametrize("ordinal", [1, 2])
    def test_literal_readback_rejects_wrong_final_event(self, tmp_path, ordinal):
        """Both literal pause read-backs reject a different physical last event."""
        result = _run_pause_bash(
            str(tmp_path), true_or_false="true", wrong_readback=ordinal
        )

        assert result.returncode != 0
        assert "Journal read-back failed" in result.stderr
        assert "session_refresh_consumed" in result.stderr

    def test_guard_invalid_value_fails_fast(self, tmp_path):
        """{true_or_false}='True' → case `*` branch exits 1 with stderr message; no writes.

        Review cycle-2 M2 regression pin: reverting the clamp to the
        two-branch `if/then/fi` form would silently take the implicit
        no-op fall-through on any non-`true` value — including typos
        the orchestrator is most likely to make (`True`, `TRUE`,
        unsubstituted literal `{true_or_false}`, empty string). The
        clamp MUST surface that as a loud failure so the template-
        substitution bug is caught on the spot, not buried in a later
        SessionEnd false-positive.

        Asserts:
        - returncode != 0 (case `*` branch runs `exit 1`)
        - stderr contains `invalid` and identifies the offending value
        - journal file is NOT created (clamp fires BEFORE session_paused
          write, so the clamp's failure also cancels the paused write
          via set -e)
        """
        session_dir = str(tmp_path)

        # Representative invalid value: capitalized 'True', the most
        # common orchestrator typo since Python booleans serialize that
        # way but bash true/false are lowercase.
        result = _run_pause_bash(session_dir, true_or_false="True")

        assert result.returncode != 0, (
            f"invalid flag MUST fail fast; got returncode=0 with "
            f"stdout={result.stdout!r}"
        )
        assert "invalid" in result.stderr.lower(), (
            f"stderr MUST identify the failure class; got: {result.stderr!r}"
        )
        assert "True" in result.stderr, (
            f"stderr MUST echo the offending value for the operator's "
            f"debug trail; got: {result.stderr!r}"
        )

        journal = tmp_path / "session-journal.jsonl"
        assert not journal.exists(), (
            "invalid flag MUST NOT produce a journal file — the clamp "
            "fires before session_paused write, and set -e prevents the "
            "paused write from running after the clamp's exit 1."
        )


# ---------------------------------------------------------------------------
# Review cycle-3 L1: wrap-up.md shell-clamp mirrors pause.md
# ---------------------------------------------------------------------------


# The session_end write in wrap-up.md step 5: the wrap-up record script. The
# helper below runs it and TestWrapUpSessionEndSource pins it against the
# command file, so the two cannot drift apart silently.
_WRAP_UP_RECORD_CALL = (
    'python3 "{plugin_root}/hooks/shared/wrap_up_record.py" --session-dir \'{session_dir}\''
)

# What the stub gh answers for the helper's run: a merged PR 61.
_STUB_GH_MERGED = (
    '{"headRefName":"feat/x","headRepository":{"name":"repo-x"},'
    '"headRepositoryOwner":{"login":"own"},"number":61,"state":"MERGED"}'
)


def _run_wrap_up_bash(session_dir, *, consolidation_ran, wrong_readback=None, divert_to=None):
    """Execute the wrap-up.md step-5 bash template against a tmp session_dir.

    Substitutes the shell-clamp's {consolidation_ran} with the literal
    string argument so the case/esac validator takes the path under test
    (`true` emits, `false` is a no-op, anything else fails fast). The
    session_end write is unconditional in wrap-up.md (unlike pause.md
    which writes session_paused unconditionally); both command files
    share the same shell-envelope pattern.

    Returns the subprocess CompletedProcess so callers can assert on
    returncode, stdout, and stderr. Mirrors _run_pause_bash's structure
    for symmetric coverage.
    """
    template = _literal_command_template(
        "wrap-up.md",
        _WRAP_UP_RECORD_CALL,
        readback_count=1,
        values={
            "plugin_root": _PACT_PLUGIN_DIR,
            "session_dir": session_dir,
            "consolidation_ran": consolidation_ran,
            "task_count": 7,
            "memories_saved": 3,
        },
    )
    if wrong_readback is not None:
        template = _inject_wrong_event_before_readback(
            template, session_dir, wrong_readback
        )
    if divert_to is not None:
        needle = f"--type session_consolidated --session-dir '{session_dir}'"
        assert template.count(needle) == 1
        template = template.replace(needle, f"--type session_consolidated --session-dir '{divert_to}'")
    bindir = Path(session_dir) / "stub-bin"
    bindir.mkdir(parents=True, exist_ok=True)
    gh = bindir / "gh"
    gh.write_text(f"#!/bin/sh\nprintf '%s\\n' '{_STUB_GH_MERGED}'\n")
    gh.chmod(0o755)
    env = {**os.environ, "PATH": f"{bindir}:{os.environ.get('PATH', '/usr/bin:/bin')}"}
    return subprocess.run(
        ["bash", "-c", template],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env=env,
    )


class TestWrapUpBashConditionalEmission:
    """Pin the wrap-up.md shell-clamp at the bash-execution layer.

    Review cycle-3 L1: wrap-up.md was previously emitting
    session_consolidated unconditionally on the assumption that
    /PACT:wrap-up had just run Pass 2. But step 1's prose explicitly
    permits skipping consolidation for trivial sessions, so the
    unconditional emission could surface a false-positive consolidated
    signal on skip. Mirroring pause.md's cycle-2 clamp closes that gap.

    Three-branch case/esac validator: `true` emits, `false` is a no-op,
    anything else (typo, empty string, capitalized `True`) fails fast
    with a stderr message echoing the offending value and non-zero exit.
    """

    def test_consolidation_true_emits_both_events(self, tmp_path):
        """{consolidation_ran}='true' → session_end AND session_consolidated written."""
        session_dir = str(tmp_path)

        result = _run_wrap_up_bash(session_dir, consolidation_ran="true")

        assert result.returncode == 0, (
            f"bash template failed under true branch: "
            f"stdout={result.stdout!r} stderr={result.stderr!r}"
        )

        journal = tmp_path / "session-journal.jsonl"
        assert journal.exists(), "journal file must exist after writes"
        lines = journal.read_text(encoding="utf-8").splitlines()
        types = [line.split('"type":"', 1)[1].split('"', 1)[0] for line in lines if line.strip()]
        assert "session_end" in types, (
            f"true branch MUST emit session_end. Got types: {types}"
        )
        assert "session_consolidated" in types, (
            f"true branch MUST emit session_consolidated. Got types: {types}"
        )

    def test_consolidation_false_emits_only_session_end(self, tmp_path):
        """{consolidation_ran}='false' → session_end written, session_consolidated SKIPPED.

        Regression pin for L1: before the clamp, wrap-up unconditionally
        emitted session_consolidated even when step 1 was skipped per
        the trivial-session rule. Reverting the clamp (removing the
        case/esac validator) would surface that false-positive signal
        here.
        """
        session_dir = str(tmp_path)

        result = _run_wrap_up_bash(session_dir, consolidation_ran="false")

        assert result.returncode == 0, (
            f"bash template failed under false branch: "
            f"stdout={result.stdout!r} stderr={result.stderr!r}"
        )

        journal = tmp_path / "session-journal.jsonl"
        assert journal.exists(), "session_end write must create the journal"
        lines = journal.read_text(encoding="utf-8").splitlines()
        types = [line.split('"type":"', 1)[1].split('"', 1)[0] for line in lines if line.strip()]
        assert "session_end" in types, (
            f"false branch MUST still emit session_end. Got types: {types}"
        )
        assert "session_consolidated" not in types, (
            f"false branch MUST NOT emit session_consolidated. Got types: {types}"
        )

    def test_literal_readback_rejects_wrong_final_event(self, tmp_path):
        """The literal wrap-up read-back rejects a different physical last event."""
        result = _run_wrap_up_bash(
            str(tmp_path), consolidation_ran="true", wrong_readback=1
        )

        assert result.returncode != 0
        assert "Journal read-back failed" in result.stderr
        assert "session_refresh_consumed" in result.stderr

    def test_diverted_write_reaches_readback_and_fails_loud(self, tmp_path):
        """A session_consolidated write sent elsewhere fails the block at the read-back."""
        session_dir = tmp_path / "session"
        decoy = tmp_path / "decoy"
        session_dir.mkdir()
        decoy.mkdir()

        result = _run_wrap_up_bash(
            str(session_dir), consolidation_ran="true", divert_to=str(decoy)
        )

        assert result.returncode != 0, result.stderr
        assert "Journal read-back failed" in result.stderr
        assert "[JOURNAL WRITE FAILED] wrap-up.md" in result.stderr
        types = [
            json.loads(line)["type"]
            for line in (session_dir / "session-journal.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        assert types == ["session_end"], types
        decoy_types = [
            json.loads(line)["type"]
            for line in (decoy / "session-journal.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        assert decoy_types == ["session_consolidated"], decoy_types

    def test_consolidation_invalid_value_fails_fast(self, tmp_path):
        """{consolidation_ran}='True' → case `*` branch exits 1 with stderr; session_end already written.

        Mirrors the pause.md invalid-value pin. One asymmetry: wrap-up.md
        writes session_end BEFORE the case/esac clamp (it's unconditional
        and pairs with the SessionEnd hook's own write), so under the
        invalid branch the journal DOES exist (with just session_end)
        rather than being absent — the clamp fires after the session_end
        write. The key pins are (a) clamp's stderr identifies the
        offending value, (b) session_consolidated is NOT present.
        """
        session_dir = str(tmp_path)

        result = _run_wrap_up_bash(session_dir, consolidation_ran="True")

        assert result.returncode != 0, (
            f"invalid flag MUST fail fast; got returncode=0 with "
            f"stdout={result.stdout!r}"
        )
        assert "invalid" in result.stderr.lower(), (
            f"stderr MUST identify the failure class; got: {result.stderr!r}"
        )
        assert "True" in result.stderr, (
            f"stderr MUST echo the offending value; got: {result.stderr!r}"
        )

        journal = tmp_path / "session-journal.jsonl"
        assert journal.exists(), (
            "session_end write precedes the clamp in wrap-up.md, so the "
            "journal file should exist with just that event after the "
            "clamp fires."
        )
        lines = journal.read_text(encoding="utf-8").splitlines()
        types = [line.split('"type":"', 1)[1].split('"', 1)[0] for line in lines if line.strip()]
        assert "session_consolidated" not in types, (
            f"invalid branch MUST NOT emit session_consolidated. Got types: {types}"
        )


class TestWrapUpSessionEndSource:
    """wrap-up's session_end carries source "wrap-up" and the PR state it
    read: the session hooks read both to tell that a merged PR got its
    wrap-up."""

    def test_the_step_5_block_records_the_merged_pr(self, tmp_path):
        result = _run_wrap_up_bash(str(tmp_path), consolidation_ran="false")

        assert result.returncode == 0, result.stderr
        assert "pr_state=MERGED" in result.stdout.splitlines()
        events = [json.loads(line) for line in
                  (tmp_path / "session-journal.jsonl").read_text().splitlines()]
        ends = [e for e in events if e["type"] == "session_end"]
        assert [(e.get("source"), e.get("pr_state"), e.get("pr_number")) for e in ends] == [
            ("wrap-up", "MERGED", 61)
        ]

    def test_wrap_up_md_carries_the_same_write(self):
        text = (_PACT_PLUGIN_DIR / "commands" / "wrap-up.md").read_text(encoding="utf-8")
        assert text.count(_WRAP_UP_RECORD_CALL) == 1, (
            "wrap-up.md step 5 no longer carries the session_end write this "
            "file runs; update both together"
        )
        assert "--type session_end" not in text, (
            "wrap-up.md writes a second session_end beside the record script"
        )


# ---------------------------------------------------------------------------
# Review cycle-1 Fix 2: unsubstituted-placeholder failure is observable
# ---------------------------------------------------------------------------


class TestUnsubstitutedPlaceholderFailureMode:
    """Pin that unsubstituted {task_count}/{memories_saved} placeholders
    in the pause.md / wrap-up.md bash template produce a loud failure
    (non-zero exit + schema rejection on stderr), NOT a silent success
    or a successfully-written garbage event.

    Rationale: the orchestrator supplies `{task_count}` and
    `{memories_saved}` from the secretary's confirmation message. If
    those substitutions silently fail (e.g. a future refactor that
    swaps the template engine), the JSON body becomes
    `{"pass": 2, "task_count": {task_count}, "memories_saved": {memories_saved}}`
    which is not valid JSON. Under the current session_journal CLI
    contract, invalid stdin JSON triggers an "invalid --stdin JSON"
    stderr line and returncode 1 — set -e + ERR trap then aborts the
    outer bash block.

    These tests bind that observable-failure contract so a future
    change to the CLI that silently tolerated invalid JSON (e.g. a
    well-meaning "try to recover" branch) would be caught here.
    """

    def test_unsubstituted_placeholder_exits_nonzero(self, tmp_path):
        """Literal `{task_count}` in stdin JSON → session_journal write fails fast."""
        session_dir = str(tmp_path)

        # Manually construct the heredoc body with UNSUBSTITUTED placeholders
        # — mirrors what would happen if the orchestrator forgot to render
        # {task_count} / {memories_saved} before pasting the template.
        template = f"""set -e
python3 "{_SESSION_JOURNAL_PY}" write \\
  --type session_consolidated --session-dir '{session_dir}' --stdin <<'JSON'
{{"pass": 2, "task_count": {{task_count}}, "memories_saved": {{memories_saved}}}}
JSON
"""
        result = subprocess.run(
            ["bash", "-c", template],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

        assert result.returncode != 0, (
            f"unsubstituted placeholders MUST cause non-zero exit; "
            f"got returncode=0 with stdout={result.stdout!r}"
        )
        assert "invalid" in result.stderr.lower() or "json" in result.stderr.lower(), (
            f"stderr MUST surface the JSON parse failure; got: {result.stderr!r}"
        )

    def test_unsubstituted_placeholder_writes_no_event(self, tmp_path):
        """Unsubstituted placeholders produce ZERO journal events.

        Complementary assertion to the non-zero exit pin: if a future
        refactor made the CLI silently drop invalid JSON but return 0,
        the prior test would pass spuriously. This test catches that
        failure mode by asserting the journal file is never created
        (the CLI returns before reaching `append_event`'s mkdir).
        """
        session_dir = str(tmp_path)

        template = f"""python3 "{_SESSION_JOURNAL_PY}" write \\
  --type session_consolidated --session-dir '{session_dir}' --stdin <<'JSON'
{{"pass": 2, "task_count": {{task_count}}, "memories_saved": {{memories_saved}}}}
JSON
"""
        result = subprocess.run(
            ["bash", "-c", template],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

        # The write must have RUN and been refused; a shell that never reached
        # the CLI would also leave no journal.
        assert result.returncode != 0, result
        journal = tmp_path / "session-journal.jsonl"
        assert not journal.exists(), (
            "unsubstituted-placeholder write MUST NOT create the journal "
            "file; schema validation or JSON parse must reject before "
            "reaching the filesystem."
        )


# ---------------------------------------------------------------------------
# Review cycle-3 Fix 4: drift pin between pause.md source and test helper
# ---------------------------------------------------------------------------


class TestPauseBashTemplateShapeDriftGuard:
    """Pin the case/esac shape of pause.md's step-5 bash block against silent drift.

    The behavioral tests above (TestPauseBashConditionalEmission) execute a
    literal command block extracted from pause.md. This guard independently
    pins its case/esac shape so a validator redesign fails with a targeted
    diagnostic rather than only changing behavior.

    Review cycle-3 Fix 4 — test-layer pin for the cycle-2 M2 clamp's
    structural invariant.
    """

    def test_pause_md_step_5_is_case_esac_three_branch(self):
        """pause.md step-5 bash block MUST use case/esac with the three branches.

        Extracts the first bash-fenced block under the `### 5.` heading
        of pause.md, then asserts:
        - `case '{true_or_false}' in` opens the validator
        - `true)` branch label present (emission case)
        - `false)` branch label present (no-op case)
        - `*)` branch label present (fail-fast case)
        - `exit 1` present (clamp surfaces non-zero on invalid)
        - `esac` closes the validator

        The regex targets the bash fence after the step-5 heading, not
        the whole file, so other bash examples (if any are added
        elsewhere) can't mask a regression.
        """
        pause_md = Path(__file__).parent.parent / "commands" / "pause.md"
        content = pause_md.read_text(encoding="utf-8")

        # Slice from the step-5 heading to either the step-6 heading or
        # the end of file — whichever comes first. Bounding the search
        # prevents a future unrelated bash block elsewhere in pause.md
        # from spuriously satisfying the assertions.
        step_5_match = re.search(
            r"^###\s*5\.\s+Write\s+Paused\s+State.*?(?=^###\s*6\.|\Z)",
            content,
            re.DOTALL | re.MULTILINE,
        )
        assert step_5_match is not None, (
            "pause.md must have a `### 5. Write Paused State ...` heading; "
            "could not locate it. Drift guard cannot find the scope."
        )
        step_5 = step_5_match.group(0)

        # Grab the first bash fence inside step 5.
        fence_match = re.search(r"```bash\n(.*?)\n```", step_5, re.DOTALL)
        assert fence_match is not None, (
            "pause.md step 5 must contain a ```bash ... ``` fenced block; "
            "could not locate it. The drain template moved or was removed."
        )
        bash_block = fence_match.group(1)

        # Structural assertions — each is its own assert for clear
        # failure attribution rather than one compound check.
        assert "case '{true_or_false}' in" in bash_block, (
            f"pause.md step 5 bash block MUST open the validator with "
            f"`case '{{true_or_false}}' in`. Got:\n{bash_block}"
        )
        assert re.search(r"^\s*true\)", bash_block, re.MULTILINE), (
            f"pause.md step 5 MUST have a `true)` branch. Got:\n{bash_block}"
        )
        assert re.search(r"^\s*false\)", bash_block, re.MULTILINE), (
            f"pause.md step 5 MUST have a `false)` branch. Got:\n{bash_block}"
        )
        assert re.search(r"^\s*\*\)", bash_block, re.MULTILINE), (
            f"pause.md step 5 MUST have a `*)` fail-fast branch. "
            f"Got:\n{bash_block}"
        )
        assert "exit 1" in bash_block, (
            f"pause.md step 5 `*)` branch MUST surface non-zero via "
            f"`exit 1`. Got:\n{bash_block}"
        )
        assert re.search(r"^\s*esac\b", bash_block, re.MULTILINE), (
            f"pause.md step 5 validator MUST close with `esac`. "
            f"Got:\n{bash_block}"
        )
