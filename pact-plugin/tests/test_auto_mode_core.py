"""Pure-decision tests for scripts/auto_mode.py.

Verification-level: main health, motion classification and selection, cap,
parking/answers, lease liveness, glob/diff parsing and the boundary
classifier, gate decision matrix, digest rendering, and the paths resolver.
No subprocess or network is used here; CLI wiring lives in
test_auto_mode_cli.py.
"""

import fcntl
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import auto_mode
from shared.paths import get_auto_mode_dir

T0 = "2026-12-26T12:00:00Z"
T1 = "2026-12-26T12:05:00Z"


def _policy(**overrides):
    doc = {
        "schema_version": 1,
        "motions": ["main-red", "bugs", "security", "backlog", "stack", "climb", "create"],
        "open_pr_cap": 10,
        "trusted_authors": ["michael-wojcik", "cursor[bot]"],
        "checks": [{"name": "lint", "run": "true", "paths": ["src/**"]}],
        "judges": [".pact/auto-mode.toml"],
        "boundary_extra_paths": [],
        "rules": [],
    }
    doc.update(overrides)
    effective, detail = auto_mode.validate_policy(doc)
    assert detail is None, detail
    return effective


def _row(event, **fields):
    row = {"v": 1, "event": event, "at": T0}
    row.update(fields)
    return row


def _job(job_id="j1", item_key="issue:1", motion="bugs", **fields):
    row = _row(
        "job",
        job_id=job_id,
        run_id="r1",
        item_key=item_key,
        motion=motion,
        title="t",
        opens_pr=True,
        stage="planned",
        branch=None,
        worktree=None,
        plan_path=None,
        pr=None,
        head_sha=None,
        base_sha=None,
    )
    row.update(fields)
    return row


def _main_health(state="unknown", tip="tip1", failing=None):
    return {
        "state": state,
        "check_runs": "unknown",
        "local_checks": "unknown",
        "tip": tip,
        "failing_checks": list(failing or []),
    }


def _facts(**overrides):
    facts = {
        "files": [],
        "paths": [],
        "numstat": {},
        "added_lines": {},
        "deleted_lines": {},
        "diff_error": None,
    }
    facts.update(overrides)
    return facts


def _file(path, status="M", old_mode="100644", new_mode="100644", renamed=False):
    return {
        "path": path,
        "old_path": path,
        "old_mode": old_mode,
        "new_mode": new_mode,
        "status": status,
        "renamed": renamed,
    }


def _content_facts(path, old, new, *, old_error=None, new_error=None, status="M"):
    old_mode = "000000" if status == "A" else "100644"
    new_mode = "000000" if status == "D" else "100644"
    return _facts(
        files=[_file(path, status=status, old_mode=old_mode, new_mode=new_mode)],
        paths=[path],
        numstat={path: {"added": 1, "deleted": 1, "binary": False}},
        manifest_contents={
            path: {
                "old": old,
                "new": new,
                "old_error": old_error,
                "new_error": new_error,
            }
        },
    )


# ---------------------------------------------------------------------------
# Main health
# ---------------------------------------------------------------------------


class TestEvaluateMainHealth:
    def test_green_when_latest_completed_runs_all_succeed(self):
        runs = [
            {"name": "ci", "status": "completed", "conclusion": "success", "completed_at": T0, "id": 1},
            {"name": "lint", "status": "completed", "conclusion": "success", "completed_at": T0, "id": 2},
        ]
        result = auto_mode.evaluate_main_health(_policy(), "psha", "tip1", runs, [])
        assert result["check_runs"] == "green"
        assert result["state"] == "green"
        assert result["failing_checks"] == []

    def test_red_on_failing_latest_completed_per_name(self):
        runs = [
            {"name": "release", "status": "completed", "conclusion": "failure", "completed_at": T0, "id": 1},
            {"name": "ci", "status": "completed", "conclusion": "success", "completed_at": T0, "id": 2},
        ]
        result = auto_mode.evaluate_main_health(_policy(), "psha", "tip1", runs, [])
        assert result["state"] == "red"
        assert result["failing_checks"] == ["release"]

    def test_cancelled_and_stale_conclusions_are_red(self):
        for conclusion in ("cancelled", "stale"):
            runs = [
                {"name": "ci", "status": "completed", "conclusion": conclusion, "completed_at": T0, "id": 1},
            ]
            result = auto_mode.evaluate_main_health(_policy(), "psha", "tip1", runs, [])
            assert result["state"] == "red", conclusion
            assert result["failing_checks"] == ["ci"]

    def test_completed_check_run_with_missing_or_unknown_conclusion_is_red(self):
        runs = (
            {"name": "ci", "status": "completed", "completed_at": T0, "id": 1},
            {
                "name": "ci",
                "status": "completed",
                "conclusion": None,
                "completed_at": T0,
                "id": 2,
            },
            {
                "name": "ci",
                "status": "completed",
                "conclusion": "queued",
                "completed_at": T0,
                "id": 3,
            },
        )
        for run in runs:
            result = auto_mode.evaluate_main_health(_policy(), "psha", "tip1", [run], [])
            assert result["check_runs"] == "red", run
            assert result["state"] == "red", run
            assert result["failing_checks"] == ["ci"], run
        for conclusion in ("success", "neutral", "skipped"):
            run = {
                "name": "ci",
                "status": "completed",
                "conclusion": conclusion,
                "completed_at": T0,
                "id": 4,
            }
            result = auto_mode.evaluate_main_health(_policy(), "psha", "tip1", [run], [])
            assert result["check_runs"] == "green", conclusion
            assert result["failing_checks"] == [], conclusion

    def test_latest_completed_run_wins_over_older_failure(self):
        runs = [
            {"name": "ci", "status": "completed", "conclusion": "failure", "completed_at": T0, "id": 1},
            {"name": "ci", "status": "completed", "conclusion": "success", "completed_at": T1, "id": 2},
        ]
        result = auto_mode.evaluate_main_health(_policy(), "psha", "tip1", runs, [])
        assert result["check_runs"] == "green"

    def test_in_progress_failure_is_ignored_so_no_completed_runs_is_unknown(self):
        runs = [
            {"name": "ci", "status": "in_progress", "conclusion": None, "completed_at": None, "id": 1},
        ]
        result = auto_mode.evaluate_main_health(_policy(), "psha", "tip1", runs, [])
        assert result["check_runs"] == "unknown"
        assert result["state"] == "unknown"

    def test_local_fail_turns_red_even_with_green_check_runs(self):
        runs = [{"name": "ci", "status": "completed", "conclusion": "success", "completed_at": T0, "id": 1}]
        main_check = _row(
            "main-check",
            tip_sha="tip1",
            policy_sha="psha",
            checks=[{"name": "lint", "result": "fail", "exit_code": 1, "output_digest": "x"}],
            reasons=["check_failed"],
        )
        result = auto_mode.evaluate_main_health(_policy(), "psha", "tip1", runs, [main_check])
        assert result["local_checks"] == "fail"
        assert result["state"] == "red"
        assert "lint" in result["failing_checks"]

    def test_local_pass_alone_does_not_turn_unknown_green(self):
        main_check = _row(
            "main-check",
            tip_sha="tip1",
            policy_sha="psha",
            checks=[{"name": "lint", "result": "pass", "exit_code": 0, "output_digest": "x"}],
            reasons=[],
        )
        result = auto_mode.evaluate_main_health(_policy(), "psha", "tip1", [], [main_check])
        assert result["local_checks"] == "pass"
        assert result["state"] == "unknown"

    def test_stale_main_check_for_other_tip_or_policy_is_unknown(self):
        main_check = _row(
            "main-check",
            tip_sha="tip0",
            policy_sha="psha",
            checks=[{"name": "lint", "result": "pass", "exit_code": 0, "output_digest": "x"}],
            reasons=[],
        )
        result = auto_mode.evaluate_main_health(_policy(), "psha", "tip1", [], [main_check])
        assert result["local_checks"] == "unknown"

    def test_local_skipped_when_disabled_or_no_checks(self):
        disabled = auto_mode.evaluate_main_health(
            _policy(main_red_local_checks=False), "psha", "tip1", [], []
        )
        assert disabled["local_checks"] == "skipped"
        no_checks = auto_mode.evaluate_main_health(_policy(checks=[]), "psha", "tip1", [], [])
        assert no_checks["local_checks"] == "skipped"

    def test_local_unreadable_reported(self):
        row = _row("main-check", tip_sha="tip1", policy_sha="psha", checks=[], reasons=["unreadable"])
        result = auto_mode.evaluate_main_health(_policy(), "psha", "tip1", [], [row])
        assert result["local_checks"] == "unreadable"


# ---------------------------------------------------------------------------
# Motion classification
# ---------------------------------------------------------------------------


class TestClassifyMotion:
    def test_issue_label_predicates(self):
        policy = _policy()
        assert "bugs" in auto_mode.classify_motion({"kind": "issue", "labels": ["bug"]}, policy)
        assert "security" in auto_mode.classify_motion(
            {"kind": "issue", "labels": ["type: security"]}, policy
        )
        backlog = auto_mode.classify_motion({"kind": "issue", "labels": []}, policy)
        assert backlog == ["backlog"]
        stack = auto_mode.classify_motion({"kind": "issue", "labels": ["dependencies"]}, policy)
        assert stack == ["backlog", "stack"]

    def test_bug_labelled_issue_is_not_backlog(self):
        matches = auto_mode.classify_motion({"kind": "issue", "labels": ["bug"]}, _policy())
        assert "backlog" not in matches

    def test_backlog_label_filter(self):
        policy = _policy(motion_labels={"backlog": ["maybe"]})
        assert "backlog" not in auto_mode.classify_motion({"kind": "issue", "labels": []}, policy)
        assert "backlog" in auto_mode.classify_motion({"kind": "issue", "labels": ["maybe"]}, policy)

    def test_security_source_off_drops_security(self):
        policy = _policy(security_source="off")
        assert "security" not in auto_mode.classify_motion(
            {"kind": "issue", "labels": ["type: security"]}, policy
        )
        assert auto_mode.classify_motion({"kind": "alert"}, policy) == []

    def test_security_source_alerts_matches_alerts(self):
        policy = _policy(security_source="alerts")
        assert auto_mode.classify_motion({"kind": "alert"}, policy) == ["security"]
        assert "security" not in auto_mode.classify_motion(
            {"kind": "issue", "labels": ["type: security"]}, policy
        )

    def test_cargo_and_go_manifests_are_stack_dependency_paths(self):
        policy = _policy()
        base = {"kind": "pr", "labels": [], "owned": False, "author": "michael-wojcik"}
        for path in (
            "Cargo.toml",
            "Cargo.lock",
            "go.mod",
            "go.sum",
            "npm-shrinkwrap.json",
        ):
            assert auto_mode.classify_motion(
                dict(base, files=[path]), policy
            ) == ["stack"], path

    def test_pr_predicates(self):
        policy = _policy()
        base = {"kind": "pr", "labels": [], "owned": False}
        dep = auto_mode.classify_motion(
            dict(base, author="michael-wojcik", files=["pyproject.toml", "constraints-ci.txt"]),
            policy,
        )
        assert dep == ["stack"]
        plain = auto_mode.classify_motion(
            dict(base, author="michael-wojcik", files=["src/app.py"]), policy
        )
        assert plain == ["backlog"]
        untrusted = auto_mode.classify_motion(
            dict(base, author="stranger", files=["pyproject.toml"]), policy
        )
        assert untrusted == []
        owned = auto_mode.classify_motion(
            dict(base, author="michael-wojcik", owned=True, files=["pyproject.toml"]), policy
        )
        assert owned == []
        bot = auto_mode.classify_motion(
            dict(base, author="cursor[bot]", files=["src/app.py"]), policy
        )
        assert bot == ["backlog"]

    def test_bot_is_dependency_update_when_trusted(self):
        policy = _policy(trusted_authors=["dependabot[bot]"])
        matches = auto_mode.classify_motion(
            {"kind": "pr", "author": "dependabot[bot]", "owned": False, "files": ["src/app.py"]},
            policy,
        )
        assert matches == ["stack"]


# ---------------------------------------------------------------------------
# Selection
# ---------------------------------------------------------------------------


class TestSelectNext:
    def test_main_red_before_bugs(self):
        policy = _policy()
        issues = [{"number": 3, "title": "a bug", "labels": ["bug"]}]
        result = auto_mode.select_next(
            policy,
            _main_health(state="red", tip="tip1", failing=["ci"]),
            "tip1",
            issues,
            [],
            [],
            {},
            [],
        )
        assert result["action"] == "start"
        assert result["item"]["motion"] == "main-red"
        assert result["item"]["item_key"] == "main-red:tip1"

    def test_oldest_issue_first_then_prs(self):
        policy = _policy(motions=["backlog"])
        issues = [
            {"number": 7, "title": "later", "labels": []},
            {"number": 2, "title": "first", "labels": []},
        ]
        prs = [{"number": 5, "title": "pr", "author": "michael-wojcik", "labels": []}]
        result = auto_mode.select_next(
            policy, _main_health(), "tip1", issues, prs, [], {}, []
        )
        assert result["item"]["item_key"] == "issue:2"
        assert result["item"]["motion"] == "backlog"

    def test_disabled_motion_never_selected_and_create_ready_false(self):
        policy = _policy(motions=["bugs"])
        result = auto_mode.select_next(
            policy, _main_health(), "tip1", [], [], [], {}, [], proposal="a new idea"
        )
        assert result["action"] == "none"
        assert result["create_ready"] is False
        assert result["reason"] == "nothing_actionable"

    def test_create_ready_when_enabled_and_nothing_actionable(self):
        policy = _policy()
        result = auto_mode.select_next(policy, _main_health(), "tip1", [], [], [], {}, [])
        assert result["action"] == "none"
        assert result["create_ready"] is True

    def test_create_proposal_uses_normalized_title_hash(self):
        policy = _policy(motions=["create"])
        result = auto_mode.select_next(
            policy, _main_health(), "tip1", [], [], [], {}, [], proposal="  Add   widget\nnow "
        )
        assert result["action"] == "start"
        assert result["item"]["motion"] == "create"
        assert result["item"]["title"] == "Add widget now"
        assert result["item"]["item_key"] == auto_mode.create_item_key("Add widget now")

    def test_parked_item_is_skipped_and_reported(self):
        policy = _policy(motions=["bugs"])
        issues = [{"number": 4, "title": "bug", "labels": ["bug"]}]
        ledger = [_row("park", item_key="issue:4", needs="owner", tried="t", recommendation="r")]
        result = auto_mode.select_next(policy, _main_health(), "tip1", issues, [], [], {}, ledger)
        assert result["action"] == "none"
        assert result["reason"] == "parked_skip"
        assert any(s["item_key"] == "issue:4" for s in result["skipped"])

    def test_answer_reenters_parked_item(self):
        policy = _policy(motions=["bugs"])
        issues = [{"number": 4, "title": "bug", "labels": ["bug"]}]
        ledger = [
            _row("park", item_key="issue:4", needs="owner", tried="t", recommendation="r"),
            _row("answer", item_key="issue:4", text="go ahead", at="2026-12-26T12:10:00Z"),
        ]
        result = auto_mode.select_next(policy, _main_health(), "tip1", issues, [], [], {}, ledger)
        assert result["action"] == "start"
        assert result["item"]["item_key"] == "issue:4"
        assert result["item"]["owner_answer"] == {
            "text": "go ahead",
            "at": "2026-12-26T12:10:00Z",
        }

    def test_latest_answer_text_is_exposed_on_select_item(self):
        policy = _policy(motions=["bugs"])
        issues = [{"number": 4, "title": "bug", "labels": ["bug"]}]
        ledger = [
            _row("answer", item_key="issue:4", text="first", at="2026-12-26T12:01:00Z"),
            _row("answer", item_key="issue:4", text="second", at="2026-12-26T12:02:00Z"),
        ]
        result = auto_mode.select_next(policy, _main_health(), "tip1", issues, [], [], {}, ledger)
        assert result["item"]["owner_answer"] == {
            "text": "second",
            "at": "2026-12-26T12:02:00Z",
        }
        no_ledger = auto_mode.select_next(policy, _main_health(), "tip1", issues, [], [], {}, [])
        assert "owner_answer" not in no_ledger["item"]

    def test_started_item_exposes_prior_plan_path(self):
        policy = _policy(motions=["bugs"])
        issues = [{"number": 4, "title": "bug", "labels": ["bug"]}]
        ledger = [
            _job(job_id="j1", item_key="issue:4", plan_path="docs/plans/issue-4.md"),
            _row("job-end", job_id="j1", outcome="parked"),
            _row("answer", item_key="issue:4", text="continue", at="2026-12-26T12:10:00Z"),
        ]
        result = auto_mode.select_next(policy, _main_health(), "tip1", issues, [], [], {}, ledger)
        assert result["action"] == "start"
        assert result["item"]["plan_path"] == "docs/plans/issue-4.md"
        no_plan = auto_mode.select_next(policy, _main_health(), "tip1", issues, [], [], {}, [])
        assert no_plan["item"]["plan_path"] is None

    def test_resume_job_view_carries_owner_answer(self):
        policy = _policy(motions=["bugs"])
        ledger = [
            _job(job_id="j1", item_key="issue:4", stage="implemented"),
            _row("answer", item_key="issue:4", text="use option b", at="2026-12-26T12:10:00Z"),
        ]
        result = auto_mode.select_next(policy, _main_health(), "tip1", [], [], [], {}, ledger)
        assert result["action"] == "resume"
        assert result["job"]["owner_answer"] == {
            "text": "use option b",
            "at": "2026-12-26T12:10:00Z",
        }

    def test_non_default_base_pr_is_not_selectable(self):
        policy = _policy(motions=["backlog"])
        prs = [
            {
                "number": 4,
                "title": "release PR",
                "author": "michael-wojcik",
                "headRefOid": "h" * 40,
                "baseRefName": "release/x",
            },
            {
                "number": 5,
                "title": "main PR",
                "author": "michael-wojcik",
                "headRefOid": "i" * 40,
                "baseRefName": "main",
            },
        ]
        result = auto_mode.select_next(
            policy,
            _main_health(),
            "tip1",
            [],
            prs,
            [],
            {4: ["src/a.py"], 5: ["src/a.py"]},
            [],
            default_branch="main",
        )
        assert result["action"] == "start"
        assert result["item"]["item_key"] == "pr:5"
        only_release = auto_mode.select_next(
            policy,
            _main_health(),
            "tip1",
            [],
            [prs[0]],
            [],
            {4: ["src/a.py"]},
            [],
            default_branch="main",
        )
        assert only_release["action"] == "none"
        assert only_release["skipped"] == [
            {"item_key": "pr:4", "motion": "backlog", "reason": "non_default_base"}
        ]

    def test_missing_or_null_base_ref_name_is_not_selectable(self):
        policy = _policy(motions=["backlog"])
        for extra in (
            {},
            {"baseRefName": None},
            {"baseRefName": ""},
            {"baseRefName": "   "},
        ):
            pr = {
                "number": 4,
                "title": "malformed PR",
                "author": "michael-wojcik",
                "headRefOid": "h" * 40,
                **extra,
            }
            result = auto_mode.select_next(
                policy,
                _main_health(),
                "tip1",
                [],
                [pr],
                [],
                {4: ["src/a.py"]},
                [],
                default_branch="main",
            )
            assert result["action"] == "none", extra
            assert result["skipped"] == [
                {
                    "item_key": "pr:4",
                    "motion": "backlog",
                    "reason": "non_default_base",
                }
            ], extra

    def test_non_default_base_skip_recorded_once_across_motions(self):
        policy = _policy(motions=["backlog", "stack"])
        pr = {
            "number": 4,
            "title": "release PR",
            "author": "michael-wojcik",
            "headRefOid": "h" * 40,
            "baseRefName": "release/x",
        }
        result = auto_mode.select_next(
            policy,
            _main_health(),
            "tip1",
            [],
            [pr],
            [],
            {4: ["src/a.py"]},
            [],
            default_branch="main",
        )
        assert result["action"] == "none"
        assert result["skipped"] == [
            {"item_key": "pr:4", "motion": "backlog", "reason": "non_default_base"}
        ]

    def test_in_flight_job_resumes_before_new_work(self):
        policy = _policy(motions=["bugs"])
        issues = [{"number": 9, "title": "new", "labels": ["bug"]}]
        ledger = [_job(job_id="j1", item_key="issue:4", stage="implemented")]
        result = auto_mode.select_next(policy, _main_health(), "tip1", issues, [], [], {}, ledger)
        assert result["action"] == "resume"
        assert result["job"]["job_id"] == "j1"
        assert result["job"]["stage"] == "implemented"

    def test_cap_reached_stops_selection(self):
        policy = _policy(motions=["create"], open_pr_cap=1)
        prs = [{"number": 5, "title": "open", "author": "michael-wojcik", "labels": []}]
        ledger = [
            _job(job_id="j1", item_key="pr:5", pr=5),
            _row("job-end", job_id="j1", outcome="merge-ready"),
        ]
        result = auto_mode.select_next(policy, _main_health(), "tip1", [], prs, [], {}, ledger)
        assert result["action"] == "none"
        assert result["reason"] == "cap_reached"
        assert result["create_ready"] is False

    def test_zero_cap_blocks_every_item(self):
        policy = _policy(motions=["bugs"], open_pr_cap=0)
        issues = [{"number": 1, "title": "bug", "labels": ["bug"]}]
        result = auto_mode.select_next(policy, _main_health(), "tip1", issues, [], [], {}, [])
        assert result["reason"] == "cap_reached"

    def test_untrusted_author_pr_not_selected(self):
        policy = _policy(motions=["backlog"])
        prs = [{"number": 8, "title": "from stranger", "author": "stranger", "labels": []}]
        result = auto_mode.select_next(policy, _main_health(), "tip1", [], prs, [], {}, [])
        assert result["action"] == "none"
        assert result["item"] is None

    def test_trusted_non_owned_pr_selected_for_backlog(self):
        policy = _policy(motions=["backlog"])
        prs = [{"number": 8, "title": "from owner", "author": "michael-wojcik", "labels": []}]
        result = auto_mode.select_next(policy, _main_health(), "tip1", [], prs, [], {}, [])
        assert result["action"] == "start"
        assert result["item"]["item_key"] == "pr:8"

    def test_owned_untrusted_pr_reported_in_skipped(self):
        policy = _policy(motions=["bugs"])
        prs = [{"number": 8, "title": "owned", "author": "stranger", "labels": []}]
        ledger = [
            _job(job_id="j1", item_key="issue:2", pr=8),
            _row("job-end", job_id="j1", outcome="merge-ready"),
        ]
        result = auto_mode.select_next(policy, _main_health(), "tip1", [], prs, [], {}, ledger)
        assert any(
            entry["item_key"] == "pr:8" and entry["reason"] == "untrusted_author"
            for entry in result["skipped"]
        )

    def test_climb_targets_in_policy_order(self):
        policy = _policy(
            motions=["climb"],
            climb_targets=[{"id": "b", "title": "second"}, {"id": "a", "title": "first"}],
        )
        result = auto_mode.select_next(policy, _main_health(), "tip1", [], [], [], {}, [])
        assert result["item"]["item_key"] == "climb:b"

    def test_parked_climb_target_answered_reselects_with_owner_answer(self):
        policy = _policy(
            motions=["climb"], climb_targets=[{"id": "a", "title": "first"}]
        )
        ledger = [
            _job(job_id="j1", item_key="climb:a", motion="climb"),
            _row("job-end", job_id="j1", outcome="parked"),
            _row("park", item_key="climb:a", needs="owner", tried="t", recommendation="r"),
            _row("answer", item_key="climb:a", text="proceed"),
        ]
        result = auto_mode.select_next(
            policy, _main_health(), "tip1", [], [], [], {}, ledger
        )
        assert result["action"] == "start"
        assert result["item"]["item_key"] == "climb:a"
        assert result["item"]["owner_answer"]["text"] == "proceed"
        assert result["item"]["owner_answer"]["at"]

    def test_parked_climb_target_job_unanswered_is_reported(self):
        policy = _policy(
            motions=["climb"], climb_targets=[{"id": "a", "title": "first"}]
        )
        ledger = [
            _job(job_id="j1", item_key="climb:a", motion="climb"),
            _row("job-end", job_id="j1", outcome="parked"),
            _row("park", item_key="climb:a", needs="owner", tried="t", recommendation="r"),
        ]
        result = auto_mode.select_next(
            policy, _main_health(), "tip1", [], [], [], {}, ledger
        )
        assert result["action"] == "none"
        assert result["reason"] == "parked_skip"
        assert any(
            entry["item_key"] == "climb:a" and entry["reason"] == "parked_skip"
            for entry in result["skipped"]
        )

    def test_merge_ready_climb_target_stays_settled_after_answer(self):
        policy = _policy(
            motions=["climb"],
            climb_targets=[{"id": "a", "title": "first"}, {"id": "b", "title": "second"}],
        )
        ledger = [
            _job(job_id="j1", item_key="climb:a", motion="climb"),
            _row("job-end", job_id="j1", outcome="merge-ready"),
            _row("park", item_key="climb:a", needs="owner", tried="t", recommendation="r"),
            _row("answer", item_key="climb:a", text="proceed"),
        ]
        result = auto_mode.select_next(
            policy, _main_health(), "tip1", [], [], [], {}, ledger
        )
        assert result["action"] == "start"
        assert result["item"]["item_key"] == "climb:b"

    def test_climb_target_skipped_after_any_job_row(self):
        policy = _policy(
            motions=["climb"],
            climb_targets=[{"id": "b", "title": "second"}, {"id": "a", "title": "first"}],
        )
        ledger = [
            {"v": 1, "event": "job", "at": T0, "job_id": "j1", "item_key": "climb:b", "motion": "climb"},
            _row("job-end", job_id="j1", outcome="abandoned"),
        ]
        result = auto_mode.select_next(policy, _main_health(), "tip1", [], [], [], {}, ledger)
        assert result["item"]["item_key"] == "climb:a"

    def test_alert_issue_keys_and_resolution_skip(self):
        policy = _policy(motions=["security"], security_source="alerts")
        alerts = [{"id": "11", "source": "dependabot", "number": 4, "title": "bump"}]
        result = auto_mode.select_next(policy, _main_health(), "tip1", [], [], alerts, {}, [])
        assert result["action"] == "start"
        assert result["item"]["item_key"] == "security:alert:dependabot:4"
        ledger = [
            _row("park", item_key="security:alert:dependabot:4", needs="owner", tried="t", recommendation="r")
        ]
        skipped_result = auto_mode.select_next(policy, _main_health(), "tip1", [], [], alerts, {}, ledger)
        assert skipped_result["action"] == "none"

    def test_merged_pr_is_settled(self):
        policy = _policy(motions=["backlog"])
        # pr:8 recorded in ledger but absent from the live open PR list -> closed/merged
        ledger = [
            _job(job_id="j1", item_key="pr:8", pr=8),
            _row("job-end", job_id="j1", outcome="merge-ready"),
        ]
        result = auto_mode.select_next(policy, _main_health(), "tip1", [], [], [], {}, ledger)
        assert result["action"] == "none"

    def test_stale_merge_ready_owned_pr_is_selectable_for_regate(self):
        policy = _policy(motions=["backlog"])
        head, base, policy_sha = "h" * 40, "b" * 40, "p" * 40
        prs = [
            {"number": 7, "title": "Feature", "author": "michael-wojcik", "headRefOid": head}
        ]
        ledger = [
            _job(job_id="j1", item_key="pr:7", pr=7),
            _row("job-end", job_id="j1", outcome="merge-ready"),
            _row(
                "gate",
                pr=7,
                decision="allow",
                head_sha=head,
                base_sha=base,
                policy_sha=policy_sha,
            ),
        ]
        fresh = auto_mode.select_next(
            policy,
            _main_health(),
            base,
            [],
            prs,
            [],
            {7: ["src/a.py"]},
            ledger,
            policy_sha=policy_sha,
        )
        assert fresh["action"] == "none"
        stale = auto_mode.select_next(
            policy,
            _main_health(),
            "n" * 40,
            [],
            prs,
            [],
            {7: ["src/a.py"]},
            ledger,
            policy_sha=policy_sha,
        )
        assert stale["action"] == "start"
        assert stale["item"]["item_key"] == "pr:7"
        assert stale["item"]["motion"] == "backlog"
        assert stale["item"]["head_sha"] == head

    def test_denied_gate_allow_stale_pr_is_selectable(self):
        policy = _policy(motions=["backlog"])
        head, base, policy_sha = "h" * 40, "b" * 40, "p" * 40
        prs = [
            {
                "number": 7,
                "title": "Feature",
                "author": "michael-wojcik",
                "headRefOid": head,
                "baseRefOid": base,
            }
        ]
        ledger = [
            _job(job_id="j1", item_key="pr:7", pr=7),
            _row("job-end", job_id="j1", outcome="merge-ready"),
            _row("gate", pr=7, decision="allow", head_sha=head, base_sha=base, policy_sha=policy_sha),
            _row("gate", pr=7, decision="deny", head_sha=head, base_sha=base, policy_sha=policy_sha),
        ]
        gate_state = auto_mode.gate_allow_open_prs(ledger, prs, base, policy_sha)
        assert gate_state["fresh"] == []
        assert gate_state["stale"][0]["reasons"] == ["gate_denied"]
        result = auto_mode.select_next(
            policy,
            _main_health(),
            base,
            [],
            prs,
            [],
            {7: ["src/a.py"]},
            ledger,
            policy_sha=policy_sha,
        )
        assert result["action"] == "start"
        assert result["item"]["item_key"] == "pr:7"
        assert result["item"]["motion"] == "backlog"

    def test_stale_owned_pr_reselectable_at_cap(self):
        policy = _policy(motions=["backlog"], open_pr_cap=1)
        head, default_tip, policy_sha = "h" * 40, "n" * 40, "p" * 40
        prs = [
            {
                "number": 7,
                "title": "Feature",
                "author": "michael-wojcik",
                "headRefOid": head,
                "baseRefName": "main",
            }
        ]
        ledger = [
            _job(job_id="j1", item_key="pr:7", pr=7),
            _row("job-end", job_id="j1", outcome="merge-ready"),
            _row(
                "gate",
                pr=7,
                decision="allow",
                head_sha=head,
                base_sha="o" * 40,
                policy_sha=policy_sha,
            ),
        ]
        result = auto_mode.select_next(
            policy,
            _main_health(),
            default_tip,
            [],
            prs,
            [],
            {7: ["src/a.py"]},
            ledger,
            policy_sha=policy_sha,
            default_branch="main",
        )
        assert result["action"] == "start"
        assert result["item"]["item_key"] == "pr:7"
        assert result["item"]["motion"] == "backlog"

    def test_parked_answered_pr_without_gate_row_reselects(self):
        policy = _policy(motions=["backlog"])
        head = "h" * 40
        prs = [
            {
                "number": 12,
                "title": "Feature",
                "author": "michael-wojcik",
                "headRefOid": head,
                "baseRefName": "main",
            }
        ]
        parked = [
            _job(job_id="j1", item_key="pr:12", pr=12),
            _row("job-end", job_id="j1", outcome="parked"),
            _row(
                "park",
                item_key="pr:12",
                needs="boundary",
                tried="checked boundary",
                recommendation="wait for policy",
                at="2026-12-26T12:05:00Z",
            ),
        ]
        unanswered = auto_mode.select_next(
            policy,
            _main_health(),
            "n" * 40,
            [],
            prs,
            [],
            {12: ["src/a.py"]},
            parked,
            default_branch="main",
        )
        assert unanswered["action"] == "none"
        ledger = parked + [
            _row(
                "answer",
                item_key="pr:12",
                text="policy relaxed, retry",
                at="2026-12-26T12:10:00Z",
            )
        ]
        result = auto_mode.select_next(
            policy,
            _main_health(),
            "n" * 40,
            [],
            prs,
            [],
            {12: ["src/a.py"]},
            ledger,
            default_branch="main",
        )
        assert result["action"] == "start"
        assert result["item"]["item_key"] == "pr:12"
        assert result["item"]["motion"] == "backlog"
        assert result["item"]["owner_answer"] == {
            "text": "policy relaxed, retry",
            "at": "2026-12-26T12:10:00Z",
        }

    def test_cap_reached_without_stale_pr_still_blocks(self):
        policy = _policy(motions=["backlog"], open_pr_cap=1)
        head, policy_sha = "h" * 40, "p" * 40
        prs = [
            {
                "number": 7,
                "title": "Feature",
                "author": "michael-wojcik",
                "headRefOid": head,
                "baseRefName": "main",
            }
        ]
        ledger = [
            _job(job_id="j1", item_key="pr:7", pr=7),
            _row("job-end", job_id="j1", outcome="merge-ready"),
            _row(
                "gate",
                pr=7,
                decision="allow",
                head_sha=head,
                base_sha="b" * 40,
                policy_sha=policy_sha,
            ),
        ]
        result = auto_mode.select_next(
            policy,
            _main_health(),
            "b" * 40,
            [],
            prs,
            [],
            {7: ["src/a.py"]},
            ledger,
            policy_sha=policy_sha,
            default_branch="main",
        )
        assert result["action"] == "none"
        assert result["reason"] == "cap_reached"

    def test_cap_full_with_stale_regate_still_blocks_fresh_issue(self):
        policy = _policy(motions=["bugs", "backlog"], open_pr_cap=1)
        head, default_tip, policy_sha = "h" * 40, "n" * 40, "p" * 40
        prs = [
            {
                "number": 7,
                "title": "Feature",
                "author": "michael-wojcik",
                "headRefOid": head,
                "baseRefName": "main",
            }
        ]
        issues = [{"number": 3, "title": "Bug", "labels": ["bug"]}]
        ledger = [
            _job(job_id="j1", item_key="pr:7", pr=7),
            _row("job-end", job_id="j1", outcome="merge-ready"),
            _row(
                "gate",
                pr=7,
                decision="allow",
                head_sha=head,
                base_sha="o" * 40,
                policy_sha=policy_sha,
            ),
        ]
        result = auto_mode.select_next(
            policy,
            _main_health(),
            default_tip,
            issues,
            prs,
            [],
            {7: ["src/a.py"]},
            ledger,
            policy_sha=policy_sha,
            default_branch="main",
        )
        assert result["action"] == "start"
        assert result["item"]["item_key"] == "pr:7"

    def test_cap_full_with_stale_regate_still_blocks_fresh_pr(self):
        policy = _policy(motions=["backlog"], open_pr_cap=1)
        head, default_tip, policy_sha = "h" * 40, "n" * 40, "p" * 40
        prs = [
            {
                "number": 8,
                "title": "Fresh",
                "author": "michael-wojcik",
                "headRefOid": "f" * 40,
                "baseRefName": "main",
            },
            {
                "number": 9,
                "title": "Stale",
                "author": "michael-wojcik",
                "headRefOid": head,
                "baseRefName": "main",
            },
        ]
        ledger = [
            _job(job_id="j1", item_key="pr:9", pr=9),
            _row("job-end", job_id="j1", outcome="merge-ready"),
            _row(
                "gate",
                pr=9,
                decision="allow",
                head_sha=head,
                base_sha="o" * 40,
                policy_sha=policy_sha,
            ),
        ]
        result = auto_mode.select_next(
            policy,
            _main_health(),
            default_tip,
            [],
            prs,
            [],
            {8: ["src/a.py"], 9: ["src/a.py"]},
            ledger,
            policy_sha=policy_sha,
            default_branch="main",
        )
        assert result["action"] == "start"
        assert result["item"]["item_key"] == "pr:9"

    def test_stale_regate_at_cap_excludes_non_default_base(self):
        policy = _policy(motions=["backlog"], open_pr_cap=1)
        head, default_tip, policy_sha = "h" * 40, "n" * 40, "p" * 40
        prs = [
            {
                "number": 7,
                "title": "Release",
                "author": "michael-wojcik",
                "headRefOid": head,
                "baseRefName": "release/x",
            }
        ]
        ledger = [
            _job(job_id="j1", item_key="pr:7", pr=7),
            _row("job-end", job_id="j1", outcome="merge-ready"),
            _row(
                "gate",
                pr=7,
                decision="allow",
                head_sha=head,
                base_sha="o" * 40,
                policy_sha=policy_sha,
            ),
        ]
        result = auto_mode.select_next(
            policy,
            _main_health(),
            default_tip,
            [],
            prs,
            [],
            {7: ["src/a.py"]},
            ledger,
            policy_sha=policy_sha,
            default_branch="main",
        )
        assert result["action"] == "none"
        assert result["reason"] == "cap_reached"
        assert result["skipped"] == []

    def test_stale_regate_at_cap_excludes_parked_unanswered(self):
        policy = _policy(motions=["backlog"], open_pr_cap=1)
        head, default_tip, policy_sha = "h" * 40, "n" * 40, "p" * 40
        prs = [
            {
                "number": 7,
                "title": "Feature",
                "author": "michael-wojcik",
                "headRefOid": head,
                "baseRefName": "main",
            }
        ]
        ledger = [
            _job(job_id="j1", item_key="pr:7", pr=7),
            _row("job-end", job_id="j1", outcome="parked"),
            _row(
                "park",
                item_key="pr:7",
                needs="boundary",
                tried="checked",
                recommendation="wait",
            ),
            _row(
                "gate",
                pr=7,
                decision="allow",
                head_sha=head,
                base_sha="o" * 40,
                policy_sha=policy_sha,
            ),
        ]
        result = auto_mode.select_next(
            policy,
            _main_health(),
            default_tip,
            [],
            prs,
            [],
            {7: ["src/a.py"]},
            ledger,
            policy_sha=policy_sha,
            default_branch="main",
        )
        assert result["action"] == "none"
        assert result["reason"] == "cap_reached"
        assert result["skipped"] == []

    def test_dependency_pr_with_stack_disabled_is_not_backlog(self):
        policy = _policy(motions=["backlog"])
        prs = [
            {"number": 3, "title": "bump", "author": "michael-wojcik", "headRefOid": "h" * 40}
        ]
        result = auto_mode.select_next(
            policy,
            _main_health(),
            "tip1",
            [],
            prs,
            [],
            {3: ["requirements.txt"]},
            [],
        )
        assert result["action"] == "none"
        assert result["reason"] == "nothing_actionable"

    def test_parked_answered_dependency_pr_selects_stack(self):
        policy = _policy(motions=["stack"])
        prs = [
            {
                "number": 12,
                "title": "dep bump",
                "author": "michael-wojcik",
                "headRefOid": "h" * 40,
                "baseRefName": "main",
            }
        ]
        ledger = [
            _job(job_id="j1", item_key="pr:12", pr=12),
            _row("job-end", job_id="j1", outcome="parked"),
            _row(
                "park",
                item_key="pr:12",
                needs="owner",
                tried="t",
                recommendation="r",
                at="2026-12-26T12:05:00Z",
            ),
            _row(
                "answer",
                item_key="pr:12",
                text="retry",
                at="2026-12-26T12:10:00Z",
            ),
        ]
        result = auto_mode.select_next(
            policy,
            _main_health(),
            "n" * 40,
            [],
            prs,
            [],
            {12: ["requirements.txt"]},
            ledger,
            default_branch="main",
        )
        assert result["action"] == "start"
        assert result["item"]["item_key"] == "pr:12"
        assert result["item"]["motion"] == "stack"

    def _parked_issue_ledger(self, answer=False):
        rows = [
            _job(job_id="j1", item_key="issue:1", pr=12),
            _row("job-end", job_id="j1", outcome="parked"),
            _row(
                "gate",
                pr=12,
                decision="deny",
                head_sha="h" * 40,
                base_sha="b" * 40,
                policy_sha="p" * 40,
            ),
            _row(
                "park",
                item_key="issue:1",
                needs="owner",
                tried="t",
                recommendation="r",
                at="2026-12-26T12:05:00Z",
            ),
        ]
        if answer:
            rows.append(
                _row(
                    "answer",
                    item_key="issue:1",
                    text="retry",
                    at="2026-12-26T12:10:00Z",
                )
            )
        return rows

    def test_parked_issue_suppresses_stale_pr_and_answer_returns_pr_number(self):
        policy = _policy(motions=["bugs", "backlog"])
        issues = [{"number": 1, "title": "Bug", "labels": ["bug"]}]
        prs = [
            {
                "number": 12,
                "title": "Feature",
                "author": "michael-wojcik",
                "headRefOid": "h" * 40,
                "baseRefName": "main",
            }
        ]
        parked = auto_mode.select_next(
            policy,
            _main_health(),
            "b" * 40,
            issues,
            prs,
            [],
            {12: ["src/a.py"]},
            self._parked_issue_ledger(),
            policy_sha="p" * 40,
            default_branch="main",
        )
        assert parked["action"] == "none"
        assert parked["reason"] == "parked_skip"
        assert any(
            entry["item_key"] == "pr:12" and entry["reason"] == "parked_skip"
            for entry in parked["skipped"]
        )
        answered = auto_mode.select_next(
            policy,
            _main_health(),
            "b" * 40,
            issues,
            prs,
            [],
            {12: ["src/a.py"]},
            self._parked_issue_ledger(answer=True),
            policy_sha="p" * 40,
            default_branch="main",
        )
        assert answered["action"] == "start"
        assert answered["item"]["item_key"] == "issue:1"
        assert answered["item"]["pr_number"] == 12
        assert answered["item"]["head_sha"] == "h" * 40
        assert answered["item"]["owner_answer"]["text"] == "retry"

    def test_multiple_issue_items_for_one_pr_suppress_when_any_unanswered(self):
        policy = _policy(motions=["backlog"])
        prs = [
            {
                "number": 12,
                "title": "Feature",
                "author": "michael-wojcik",
                "headRefOid": "h" * 40,
                "baseRefName": "main",
            }
        ]
        base_ledger = [
            _job(job_id="j1", item_key="issue:1", pr=12),
            _job(job_id="j2", item_key="issue:2", pr=12),
            _row("job-end", job_id="j1", outcome="parked"),
            _row("job-end", job_id="j2", outcome="abandoned"),
            _row(
                "gate",
                pr=12,
                decision="deny",
                head_sha="h" * 40,
                base_sha="b" * 40,
                policy_sha="p" * 40,
            ),
        ]
        unanswered = base_ledger + [
            _row(
                "park",
                item_key="issue:1",
                needs="owner",
                tried="t",
                recommendation="r",
            )
        ]
        result = auto_mode.select_next(
            policy,
            _main_health(),
            "b" * 40,
            [],
            prs,
            [],
            {12: ["src/a.py"]},
            unanswered,
            policy_sha="p" * 40,
            default_branch="main",
        )
        assert result["action"] == "none"
        assert result["reason"] == "parked_skip"
        answered = unanswered + [
            _row(
                "answer",
                item_key="issue:1",
                text="retry",
                at="2026-12-26T12:10:00Z",
            )
        ]
        result = auto_mode.select_next(
            policy,
            _main_health(),
            "b" * 40,
            [],
            prs,
            [],
            {12: ["src/a.py"]},
            answered,
            policy_sha="p" * 40,
            default_branch="main",
        )
        assert result["action"] == "start"
        assert result["item"]["item_key"] == "pr:12"

    def test_resume_uses_prior_plan_path_when_new_job_has_none(self):
        policy = _policy(motions=["bugs"])
        ledger = [
            _job(job_id="j1", item_key="issue:4", plan_path="docs/plans/issue-4.md"),
            _row("job-end", job_id="j1", outcome="parked"),
            _row(
                "park",
                item_key="issue:4",
                needs="owner",
                tried="t",
                recommendation="r",
            ),
            _row(
                "answer",
                item_key="issue:4",
                text="continue",
                at="2026-12-26T12:10:00Z",
            ),
            _job(job_id="j2", item_key="issue:4", stage="planned"),
        ]
        result = auto_mode.select_next(
            policy, _main_health(), "tip1", [], [], [], {}, ledger
        )
        assert result["action"] == "resume"
        assert result["job"]["job_id"] == "j2"
        assert result["job"]["plan_path"] == "docs/plans/issue-4.md"

    def test_issue_item_head_sha_from_owned_pr_is_lowercased(self):
        policy = _policy(motions=["bugs"])
        issues = [{"number": 1, "title": "Bug", "labels": ["bug"]}]
        head = "AB" * 20
        prs = [
            {
                "number": 12,
                "title": "Feature",
                "author": "michael-wojcik",
                "headRefOid": head,
                "baseRefName": "main",
            }
        ]
        ledger = [
            _job(job_id="j1", item_key="issue:1", pr=12),
            _row("job-end", job_id="j1", outcome="parked"),
        ]
        result = auto_mode.select_next(
            policy,
            _main_health(),
            "b" * 40,
            issues,
            prs,
            [],
            {12: ["src/a.py"]},
            ledger,
            policy_sha="p" * 40,
            default_branch="main",
        )
        assert result["action"] == "start"
        assert result["item"]["item_key"] == "issue:1"
        assert result["item"]["pr_number"] == 12
        assert result["item"]["head_sha"] == head.lower()

    def test_issue_item_with_owned_pr_non_default_base_is_skipped(self):
        policy = _policy(motions=["bugs"])
        issues = [{"number": 1, "title": "Bug", "labels": ["bug"]}]
        prs = [
            {
                "number": 12,
                "title": "Feature",
                "author": "michael-wojcik",
                "headRefOid": "h" * 40,
                "baseRefName": "release/x",
            }
        ]
        ledger = [
            _job(job_id="j1", item_key="issue:1", pr=12),
            _row("job-end", job_id="j1", outcome="parked"),
        ]
        result = auto_mode.select_next(
            policy,
            _main_health(),
            "b" * 40,
            issues,
            prs,
            [],
            {12: ["src/a.py"]},
            ledger,
            policy_sha="p" * 40,
            default_branch="main",
        )
        assert result["action"] == "none"
        assert any(
            entry["item_key"] == "issue:1"
            and entry["reason"] == "non_default_base"
            for entry in result["skipped"]
        )

    def test_issue_item_with_owned_pr_respects_pr_level_park(self):
        policy = _policy(motions=["bugs"])
        issues = [{"number": 1, "title": "Bug", "labels": ["bug"]}]
        prs = [
            {
                "number": 12,
                "title": "Feature",
                "author": "michael-wojcik",
                "headRefOid": "h" * 40,
                "baseRefName": "main",
            }
        ]
        ledger = [
            _job(job_id="j1", item_key="issue:1", pr=12),
            _row("job-end", job_id="j1", outcome="parked"),
            _row(
                "park",
                item_key="pr:12",
                needs="owner",
                tried="t",
                recommendation="r",
                at="2026-12-26T12:05:00Z",
            ),
        ]
        result = auto_mode.select_next(
            policy,
            _main_health(),
            "b" * 40,
            issues,
            prs,
            [],
            {12: ["src/a.py"]},
            ledger,
            policy_sha="p" * 40,
            default_branch="main",
        )
        assert result["action"] == "none"
        assert any(
            entry["item_key"] == "issue:1" and entry["reason"] == "parked_skip"
            for entry in result["skipped"]
        )

    def test_issue_item_with_fresh_merge_ready_owned_pr_is_not_selectable(self):
        policy = _policy(motions=["bugs"])
        issues = [{"number": 1, "title": "Bug", "labels": ["bug"]}]
        prs = [
            {
                "number": 12,
                "title": "Feature",
                "author": "michael-wojcik",
                "headRefOid": "h" * 40,
                "baseRefName": "main",
            }
        ]
        ledger = [
            _job(job_id="j1", item_key="issue:1", pr=12),
            _row("job-end", job_id="j1", outcome="parked"),
            _row(
                "park",
                item_key="issue:1",
                needs="owner",
                tried="t",
                recommendation="r",
                at="2026-12-26T12:05:00Z",
            ),
            _row(
                "answer",
                item_key="issue:1",
                text="retry",
                at="2026-12-26T12:10:00Z",
            ),
            _job(job_id="j2", item_key="issue:2", pr=12),
            _row("job-end", job_id="j2", outcome="merge-ready"),
            _row(
                "gate",
                pr=12,
                decision="allow",
                head_sha="h" * 40,
                base_sha="b" * 40,
                policy_sha="p" * 40,
            ),
        ]
        result = auto_mode.select_next(
            policy,
            _main_health(),
            "b" * 40,
            issues,
            prs,
            [],
            {},
            ledger,
            policy_sha="p" * 40,
            default_branch="main",
        )
        assert result["action"] == "none"
        assert result["item"] is None

    def test_issue_item_with_untrusted_owned_pr_is_skipped(self):
        policy = _policy(motions=["bugs"])
        issues = [{"number": 1, "title": "Bug", "labels": ["bug"]}]
        prs = [
            {
                "number": 12,
                "title": "Feature",
                "author": "mallory",
                "headRefOid": "h" * 40,
                "baseRefName": "main",
            }
        ]
        ledger = [
            _job(job_id="j1", item_key="issue:1", pr=12),
            _row("job-end", job_id="j1", outcome="parked"),
        ]
        result = auto_mode.select_next(
            policy,
            _main_health(),
            "b" * 40,
            issues,
            prs,
            [],
            {},
            ledger,
            policy_sha="p" * 40,
            default_branch="main",
        )
        assert result["action"] == "none"
        assert any(
            entry["item_key"] == "issue:1"
            and entry["reason"] == "untrusted_author"
            for entry in result["skipped"]
        )

    def test_round32_a_parked_origin_pr_re_selection_guards(self):
        pr = {
            "number": 9,
            "title": "PR 9",
            "author": "michael-wojcik",
            "headRefOid": "h" * 40,
            "baseRefName": "main",
        }
        proposal = "New feature"
        create_key = auto_mode.create_item_key(proposal)
        tip = "b" * 40
        main_red_key = f"main-red:{tip}"
        cases = (
            (
                "climb",
                "climb:perf",
                {"motions": ["backlog", "stack", "climb"],
                 "climb_targets": [{"id": "perf", "title": "Perf"}]},
                None,
                _main_health(),
            ),
            (
                "create",
                create_key,
                {"motions": ["backlog", "stack", "create"]},
                proposal,
                _main_health(),
            ),
            (
                "main-red",
                main_red_key,
                {"motions": ["main-red", "backlog", "stack"]},
                None,
                _main_health(state="red", tip=tip, failing=["ci"]),
            ),
        )

        def ledger(item_key, motion, answer):
            rows = [
                _job(
                    job_id="j1",
                    item_key=item_key,
                    motion=motion,
                    pr=9,
                    plan_path="docs/plans/item.md",
                ),
                _row("job-end", job_id="j1", outcome="parked"),
                _row(
                    "gate",
                    pr=9,
                    decision="deny",
                    head_sha="h" * 40,
                    base_sha=tip,
                    policy_sha="p" * 40,
                ),
                _row(
                    "park",
                    item_key=item_key,
                    needs="owner",
                    tried="t",
                    recommendation="r",
                    at="2026-12-26T12:05:00Z",
                ),
            ]
            if answer:
                rows.append(
                    _row(
                        "answer",
                        item_key=item_key,
                        text="proceed",
                        at="2026-12-26T12:10:00Z",
                    )
                )
            return rows

        for motion, item_key, policy_kwargs, proposal_arg, health in cases:
            policy = _policy(**policy_kwargs)
            for answered in (False, True):
                result = auto_mode.select_next(
                    policy,
                    health,
                    tip,
                    [],
                    [pr],
                    [],
                    {9: ["src/a.py"]},
                    ledger(item_key, motion, answered),
                    proposal=proposal_arg,
                    policy_sha="p" * 40,
                    default_branch="main",
                )
                if not answered:
                    assert result["action"] == "none", (
                        motion,
                        result,
                    )
                    assert result["reason"] == "parked_skip", (
                        motion,
                        result,
                    )
                    assert any(
                        entry["item_key"] == "pr:9"
                        and entry["reason"] == "parked_skip"
                        for entry in result["skipped"]
                    ), (motion, result["skipped"])
                else:
                    assert result["action"] == "start", (
                        motion,
                        result,
                    )
                    assert result["item"]["item_key"] == item_key, (
                        motion,
                        result,
                    )
                    assert (
                        result["item"]["plan_path"]
                        == "docs/plans/item.md"
                    ), (motion, result)
                    assert (
                        result["item"]["owner_answer"]["text"]
                        == "proceed"
                    ), (motion, result)

    def test_round32_b_parked_unanswered_open_job_resume_guard(self):
        policy = _policy(motions=["bugs"])
        base_ledger = [
            _job(job_id="j1", item_key="issue:4", motion="bugs"),
            _row(
                "park",
                item_key="issue:4",
                needs="owner",
                tried="t",
                recommendation="r",
            ),
        ]
        blocked = auto_mode.select_next(
            policy, _main_health(), "tip1", [], [], [], {}, base_ledger
        )
        assert blocked["action"] != "resume"
        assert blocked["reason"] == "parked_skip"
        assert any(
            entry["item_key"] == "issue:4"
            and entry["reason"] == "parked_skip"
            for entry in blocked["skipped"]
        )
        answered = auto_mode.select_next(
            policy,
            _main_health(),
            "tip1",
            [],
            [],
            [],
            {},
            base_ledger
            + [
                _row(
                    "answer",
                    item_key="issue:4",
                    text="continue",
                    at="2026-12-26T12:10:00Z",
                )
            ],
        )
        assert answered["action"] == "resume"
        assert answered["job"]["item_key"] == "issue:4"
        assert answered["job"]["owner_answer"]["text"] == "continue"

    def test_round33_f_unselectable_answered_origin_lets_pr_proceed(self):
        pr = {
            "number": 9,
            "title": "PR 9",
            "author": "michael-wojcik",
            "headRefOid": "h" * 40,
            "baseRefName": "main",
        }
        proposal = "New feature"
        create_key = auto_mode.create_item_key(proposal)
        tip = "b" * 40
        main_red_key = f"main-red:{tip}"

        def ledger(item_key, motion):
            return [
                _job(
                    job_id="j1",
                    item_key=item_key,
                    motion=motion,
                    pr=9,
                    plan_path="docs/plans/item.md",
                ),
                _row("job-end", job_id="j1", outcome="parked"),
                _row(
                    "gate",
                    pr=9,
                    decision="deny",
                    head_sha="h" * 40,
                    base_sha=tip,
                    policy_sha="p" * 40,
                ),
                _row(
                    "park",
                    item_key=item_key,
                    needs="owner",
                    tried="t",
                    recommendation="r",
                    at="2026-12-26T12:05:00Z",
                ),
                _row(
                    "answer",
                    item_key=item_key,
                    text="proceed",
                    at="2026-12-26T12:10:00Z",
                ),
            ]

        def select(policy, health, item_key, motion, proposal_arg):
            return auto_mode.select_next(
                policy,
                health,
                tip,
                [],
                [pr],
                [],
                {9: ["src/a.py"]},
                ledger(item_key, motion),
                proposal=proposal_arg,
                policy_sha="p" * 40,
                default_branch="main",
            )

        create_policy = _policy(motions=["backlog", "stack", "create"])
        result = select(
            create_policy, _main_health(), create_key, "create", None
        )
        assert result["action"] == "start"
        assert result["item"]["item_key"] == "pr:9"
        assert not any(
            entry["item_key"] == "pr:9"
            and entry["reason"] == "origin_answered"
            for entry in result["skipped"]
        )
        result = select(
            create_policy,
            _main_health(),
            create_key,
            "create",
            proposal,
        )
        assert result["action"] == "start"
        assert result["item"]["item_key"] == create_key
        assert result["item"]["owner_answer"]["text"] == "proceed"

        main_red_policy = _policy(
            motions=["main-red", "backlog", "stack"]
        )
        result = select(
            main_red_policy,
            _main_health(state="green", tip=tip),
            main_red_key,
            "main-red",
            None,
        )
        assert result["action"] == "start"
        assert result["item"]["item_key"] == "pr:9"
        result = select(
            main_red_policy,
            _main_health(state="red", tip=tip, failing=["ci"]),
            main_red_key,
            "main-red",
            None,
        )
        assert result["action"] == "start"
        assert result["item"]["item_key"] == main_red_key
        assert result["item"]["owner_answer"]["text"] == "proceed"

    def test_round34_e_security_alert_origin_requires_motion_and_alerts_source(self):
        pr = {
            "number": 9,
            "title": "PR 9",
            "author": "michael-wojcik",
            "headRefOid": "h" * 40,
            "baseRefName": "main",
        }
        alert = {"id": "1", "source": "dependabot", "title": "D"}
        item_key = "security:alert:dependabot:1"
        ledger = [
            _job(job_id="j1", item_key=item_key, motion="security", pr=9),
            _row("job-end", job_id="j1", outcome="merge-ready"),
            _row(
                "gate",
                pr=9,
                decision="deny",
                head_sha="h" * 40,
                base_sha="b" * 40,
                policy_sha="p" * 40,
            ),
            _row(
                "park",
                item_key=item_key,
                needs="owner",
                tried="t",
                recommendation="r",
                at="2026-12-26T12:05:00Z",
            ),
            _row(
                "answer",
                item_key=item_key,
                text="proceed",
                at="2026-12-26T12:10:00Z",
            ),
        ]

        def select(policy, alerts):
            return auto_mode.select_next(
                policy,
                _main_health(),
                "b" * 40,
                [],
                [pr],
                alerts,
                {9: ["src/a.py"]},
                ledger,
                policy_sha="p" * 40,
                default_branch="main",
            )

        disabled = select(_policy(motions=["backlog", "stack"]), [alert])
        assert disabled["action"] == "start"
        assert disabled["item"]["item_key"] == "pr:9"
        wrong_source = select(
            _policy(
                motions=["security", "backlog", "stack"],
                security_source="issues",
            ),
            [alert],
        )
        assert wrong_source["action"] == "start"
        assert wrong_source["item"]["item_key"] == "pr:9"
        resolved = select(
            _policy(
                motions=["security", "backlog", "stack"],
                security_source="alerts",
            ),
            [],
        )
        assert resolved["action"] == "start"
        assert resolved["item"]["item_key"] == "pr:9"
        enabled = select(
            _policy(
                motions=["security", "backlog", "stack"],
                security_source="alerts",
            ),
            [alert],
        )
        assert enabled["action"] == "none"
        assert enabled["reason"] == "nothing_actionable"

    def test_round34_h_closed_pr_non_issue_merge_ready_reselectable(self):
        pr = {
            "number": 9,
            "title": "PR 9",
            "author": "michael-wojcik",
            "headRefOid": "h" * 40,
            "baseRefName": "main",
        }
        tip = "b" * 40
        proposal = "New feature"
        create_key = auto_mode.create_item_key(proposal)
        cases = (
            (
                "create",
                create_key,
                {"motions": ["create"]},
                proposal,
                _main_health(),
            ),
            (
                "main-red",
                f"main-red:{tip}",
                {"motions": ["main-red"]},
                None,
                _main_health(state="red", tip=tip, failing=["ci"]),
            ),
            (
                "climb",
                "climb:perf",
                {
                    "motions": ["climb"],
                    "climb_targets": [{"id": "perf", "title": "Perf"}],
                },
                None,
                _main_health(),
            ),
        )
        for motion, item_key, policy_kwargs, proposal_arg, health in cases:
            policy = _policy(**policy_kwargs)
            ledger = [
                _job(job_id="j1", item_key=item_key, motion=motion, pr=9),
                _row("job-end", job_id="j1", outcome="merge-ready"),
            ]

            def select(prs, pr_states=None):
                return auto_mode.select_next(
                    policy,
                    health,
                    tip,
                    [],
                    prs,
                    [],
                    {},
                    ledger,
                    proposal=proposal_arg,
                    pr_states=pr_states,
                    default_branch="main",
                )

            open_result = select([pr])
            assert open_result["action"] == "none", motion
            for state in ("MERGED", "UNKNOWN"):
                held = select([], {9: state})
                assert held["action"] == "none", (motion, state)
            for absent in (None, {}):
                held = select([], absent)
                assert held["action"] == "none", (motion, absent)
            closed = select([], {9: "CLOSED"})
            assert closed["action"] == "start", motion
            assert closed["item"]["item_key"] == item_key, motion
            dict_closed = select([], {9: {"state": "CLOSED"}})
            assert dict_closed["action"] == "start", motion
            assert dict_closed["item"]["item_key"] == item_key, motion
            dict_merged = select(
                [],
                {9: {"state": "CLOSED", "mergedAt": "2026-12-26T12:00:00Z"}},
            )
            assert dict_merged["action"] == "none", motion


class TestBuildObservationRetryablePrFiles:
    def test_parked_answered_owned_dependency_pr_fetches_files(self, monkeypatch):
        calls = []

        class Ctx:
            repo = Path(".")

            def repo_info(self):
                return {
                    "owner": "owner",
                    "repo": "repo",
                    "default_branch": "main",
                    "slug": "owner/repo",
                    "host": "github.com",
                }

        monkeypatch.setattr(auto_mode, "_gh_base_tip", lambda *a, **k: "tip")
        monkeypatch.setattr(auto_mode, "_fetch_check_runs", lambda *a, **k: [])
        monkeypatch.setattr(auto_mode, "_fetch_open_issues", lambda *a, **k: [])
        monkeypatch.setattr(
            auto_mode,
            "_fetch_open_prs",
            lambda *a, **k: [
                {
                    "number": 12,
                    "author": "michael-wojcik",
                    "headRefOid": "h" * 40,
                    "baseRefName": "main",
                }
            ],
        )

        def fake_files(repo, owner, name, number):
            calls.append(number)
            return ["requirements.txt"]

        monkeypatch.setattr(auto_mode, "_fetch_pr_files", fake_files)
        policy = {"effective": _policy(motions=["stack"]), "policy_sha": "p" * 40}
        parked_answered = [
            _job(job_id="j1", item_key="pr:12", pr=12),
            _row("job-end", job_id="j1", outcome="parked"),
            _row(
                "park",
                item_key="pr:12",
                needs="owner",
                tried="t",
                recommendation="r",
                at="2026-12-26T12:05:00Z",
            ),
            _row(
                "answer",
                item_key="pr:12",
                text="retry",
                at="2026-12-26T12:10:00Z",
            ),
        ]
        observation = auto_mode.build_observation(Ctx(), policy, parked_answered)
        assert calls == [12]
        assert observation["pr_files"] == {12: ["requirements.txt"]}

        calls.clear()
        closed_unparked = [
            _job(job_id="j1", item_key="pr:12", pr=12),
            _row("job-end", job_id="j1", outcome="abandoned"),
        ]
        observation = auto_mode.build_observation(Ctx(), policy, closed_unparked)
        assert calls == []
        assert observation["pr_files"] == {}

    def test_missing_base_ref_name_pr_skips_files_and_gate_is_stale(
        self, monkeypatch
    ):
        calls = []

        class Ctx:
            repo = Path(".")

            def repo_info(self):
                return {
                    "owner": "owner",
                    "repo": "repo",
                    "default_branch": "main",
                    "slug": "owner/repo",
                    "host": "github.com",
                }

        prs = [
            {
                "number": 12,
                "author": "michael-wojcik",
                "headRefOid": "h" * 40,
            },
            {
                "number": 13,
                "author": "michael-wojcik",
                "headRefOid": "i" * 40,
                "baseRefName": None,
            },
        ]
        monkeypatch.setattr(auto_mode, "_gh_base_tip", lambda *a, **k: "tip")
        monkeypatch.setattr(auto_mode, "_fetch_check_runs", lambda *a, **k: [])
        monkeypatch.setattr(auto_mode, "_fetch_open_issues", lambda *a, **k: [])
        monkeypatch.setattr(auto_mode, "_fetch_open_prs", lambda *a, **k: prs)
        monkeypatch.setattr(
            auto_mode,
            "_fetch_pr_files",
            lambda *a, **k: calls.append(a) or ["requirements.txt"],
        )
        policy = {"effective": _policy(motions=["stack"]), "policy_sha": "p" * 40}
        ledger = [
            _row(
                "gate",
                pr=12,
                decision="allow",
                head_sha="h" * 40,
                base_sha="b" * 40,
                policy_sha="p" * 40,
            )
        ]
        observation = auto_mode.build_observation(Ctx(), policy, ledger)
        assert calls == []
        assert observation["pr_files"] == {}
        result = auto_mode.gate_allow_open_prs(
            ledger, observation["open_prs"], "b" * 40, "p" * 40, "main"
        )
        assert result["fresh"] == []
        assert [entry["reasons"] for entry in result["stale"]] == [
            ["non_default_base"]
        ]

    def test_round34_h_build_observation_queries_non_issue_merge_ready_state(
        self, monkeypatch
    ):
        class Ctx:
            repo = Path(".")

            def repo_info(self):
                return {
                    "owner": "owner",
                    "repo": "repo",
                    "default_branch": "main",
                    "slug": "owner/repo",
                    "host": "github.com",
                }

        queried = []
        states = {9: "CLOSED", 10: "MERGED", 11: None}

        def fake_pr_view(repo, number, fields, code=None):
            queried.append((number, fields))
            state = states.get(number)
            if state is None:
                raise auto_mode.FactError("gh_unreadable", "boom")
            return {
                "state": state,
                "mergedAt": "2026-12-26T12:00:00Z"
                if state == "MERGED"
                else None,
            }

        monkeypatch.setattr(auto_mode, "_gh_base_tip", lambda *a, **k: "tip")
        monkeypatch.setattr(auto_mode, "_fetch_check_runs", lambda *a, **k: [])
        monkeypatch.setattr(auto_mode, "_fetch_open_issues", lambda *a, **k: [])
        monkeypatch.setattr(auto_mode, "_fetch_open_prs", lambda *a, **k: [])
        monkeypatch.setattr(auto_mode, "_gh_pr_view", fake_pr_view)
        policy = {"effective": _policy(motions=["create"]), "policy_sha": "p" * 40}
        ledger = [
            _job(job_id="j1", item_key="create:one", motion="create", pr=9),
            _row("job-end", job_id="j1", outcome="merge-ready"),
            _job(job_id="j2", item_key="climb:perf", motion="climb", pr=10),
            _row("job-end", job_id="j2", outcome="merge-ready"),
            _job(job_id="j3", item_key="main-red:abc", motion="main-red", pr=11),
            _row("job-end", job_id="j3", outcome="merge-ready"),
        ]
        observation = auto_mode.build_observation(Ctx(), policy, ledger)
        assert observation["pr_states"] == {
            9: "CLOSED",
            10: "MERGED",
            11: "UNKNOWN",
        }
        assert sorted(number for number, _fields in queried) == [9, 10, 11]
        assert all(fields == "state,mergedAt" for _number, fields in queried)
        queried.clear()
        open_pr = {"number": 12, "author": "michael-wojcik"}
        monkeypatch.setattr(
            auto_mode, "_fetch_open_prs", lambda *a, **k: [open_pr]
        )
        ledger2 = [
            _job(job_id="j4", item_key="create:two", motion="create", pr=12),
            _row("job-end", job_id="j4", outcome="merge-ready"),
        ]
        observation = auto_mode.build_observation(Ctx(), policy, ledger2)
        assert observation["pr_states"] == {}
        assert queried == []


class TestCapAndLedgerReaders:
    def test_cap_counts_trusted_open_owned_and_unfinished(self):
        policy = _policy(open_pr_cap=5)
        prs = [
            {"number": 1, "author": "michael-wojcik"},
            {"number": 2, "author": "stranger"},
            {"number": 3, "author": "cursor[bot]"},
        ]
        ledger = [
            _job(job_id="j1", item_key="issue:1", pr=1),
            _job(job_id="j2", item_key="issue:2", pr=2),
            _job(job_id="j3", item_key="issue:3"),  # unfinished, opens_pr, no pr
        ]
        counts = auto_mode.cap_counts(policy, ledger, prs)
        assert counts["open_auto_owned"] == 1
        assert counts["unfinished_jobs"] == 1
        assert counts["remaining"] == 3

    def test_parked_unanswered_and_latest_receipt(self):
        ledger = [
            _row("park", item_key="issue:1"),
            _row("answer", item_key="issue:1", text="yes"),
            _row("receipt", kind="review", pr=4, verdict="changes-requested", head_sha="a", base_sha="b"),
            _row("receipt", kind="review", pr=4, verdict="merge-ready", head_sha="a", base_sha="b"),
        ]
        assert auto_mode.parked_unanswered("issue:1", ledger) is False
        assert auto_mode.latest_receipt(ledger, kind="review", pr=4)["verdict"] == "merge-ready"
        assert auto_mode.known_item("issue:1", ledger) is True
        assert auto_mode.known_item("issue:9", ledger) is False

    def test_gate_allow_open_prs_revalidates_live_pins(self):
        head, base, policy_sha = "h" * 40, "b" * 40, "p" * 40
        ledger = [
            _row("gate", pr=1, decision="allow", head_sha=head, base_sha=base, policy_sha=policy_sha),
            _row("gate", pr=2, decision="allow", head_sha=head, base_sha=base, policy_sha=policy_sha),
            _row("gate", pr=2, decision="deny", head_sha=head, base_sha=base, policy_sha=policy_sha),
            _row("gate", pr=3, decision="allow", head_sha=head, base_sha=base, policy_sha=policy_sha),
        ]
        prs = [
            {"number": 1, "headRefOid": head},
            {"number": 2, "headRefOid": head},
            {"number": 3, "headRefOid": head},
        ]
        result = auto_mode.gate_allow_open_prs(ledger, prs, base, policy_sha)
        assert [entry["pr"] for entry in result["fresh"]] == [1, 3]
        assert [entry["pr"] for entry in result["stale"]] == [2]
        stale = result["stale"][0]
        assert stale["reasons"] == ["gate_denied"]
        assert stale["live_head_sha"] == head
        assert stale["live_base_sha"] == base
        assert stale["live_policy_sha"] == policy_sha
        assert result["fresh"][0]["head_sha"] == head

    def test_gate_allow_open_prs_denied_stale_reports_pin_reasons(self):
        old_head, new_head = "a" * 40, "b" * 40
        gated_base, stale_oid, default_tip = "c" * 40, "d" * 40, "9" * 40
        old_policy, new_policy = "e" * 40, "f" * 40
        ledger = [
            _row(
                "gate",
                pr=4,
                decision="deny",
                head_sha=old_head,
                base_sha=gated_base,
                policy_sha=old_policy,
            )
        ]
        prs = [{"number": 4, "headRefOid": new_head, "baseRefOid": stale_oid}]
        result = auto_mode.gate_allow_open_prs(ledger, prs, default_tip, new_policy)
        assert result["fresh"] == []
        stale = result["stale"][0]
        assert stale["reasons"] == [
            "gate_denied",
            "moved_head",
            "moved_base",
            "policy_changed",
        ]
        assert stale["live_head_sha"] == new_head
        assert stale["live_base_sha"] == default_tip
        assert stale["live_policy_sha"] == new_policy

    def test_gate_allow_open_prs_uses_default_tip_not_base_ref_oid(self):
        head, default_tip, stale_oid, policy_sha = (
            "h" * 40,
            "b" * 40,
            "r" * 40,
            "p" * 40,
        )
        fresh_ledger = [
            _row(
                "gate",
                pr=7,
                decision="allow",
                head_sha=head,
                base_sha=default_tip,
                policy_sha=policy_sha,
            )
        ]
        pr = {
            "number": 7,
            "headRefOid": head,
            "baseRefOid": stale_oid,
            "baseRefName": "main",
        }
        fresh = auto_mode.gate_allow_open_prs(
            fresh_ledger, [pr], default_tip, policy_sha, "main"
        )
        assert [entry["pr"] for entry in fresh["fresh"]] == [7]
        assert fresh["stale"] == []
        assert fresh["fresh"][0]["live_base_sha"] == default_tip

        moved_ledger = [
            _row(
                "gate",
                pr=7,
                decision="allow",
                head_sha=head,
                base_sha=stale_oid,
                policy_sha=policy_sha,
            )
        ]
        moved = auto_mode.gate_allow_open_prs(
            moved_ledger, [pr], default_tip, policy_sha, "main"
        )
        assert moved["fresh"] == []
        assert moved["stale"][0]["reasons"] == ["moved_base"]
        assert moved["stale"][0]["live_base_sha"] == default_tip

    def test_gate_allow_open_prs_non_default_base_is_never_fresh(self):
        head, default_tip, policy_sha = "h" * 40, "b" * 40, "p" * 40
        ledger = [
            _row(
                "gate",
                pr=7,
                decision="allow",
                head_sha=head,
                base_sha=default_tip,
                policy_sha=policy_sha,
            )
        ]
        pr = {"number": 7, "headRefOid": head, "baseRefName": "release/x"}
        result = auto_mode.gate_allow_open_prs(
            ledger, [pr], default_tip, policy_sha, "main"
        )
        assert result["fresh"] == []
        assert result["stale"][0]["reasons"] == ["non_default_base"]

    def test_gate_allow_open_prs_missing_base_ref_name_is_stale(self):
        head, default_tip, policy_sha = "h" * 40, "b" * 40, "p" * 40
        ledger = [
            _row(
                "gate",
                pr=7,
                decision="allow",
                head_sha=head,
                base_sha=default_tip,
                policy_sha=policy_sha,
            )
        ]
        for extra in (
            {},
            {"baseRefName": None},
            {"baseRefName": ""},
            {"baseRefName": "   "},
        ):
            pr = {"number": 7, "headRefOid": head, **extra}
            result = auto_mode.gate_allow_open_prs(
                ledger, [pr], default_tip, policy_sha, "main"
            )
            assert result["fresh"] == [], extra
            assert result["stale"][0]["reasons"] == ["non_default_base"], extra

    def test_fetch_open_prs_rejects_missing_or_null_base_ref_name(
        self, monkeypatch
    ):
        for raw in (
            {"number": 1, "headRefOid": "h" * 40},
            {"number": 1, "headRefOid": "h" * 40, "baseRefName": None},
            {"number": 1, "headRefOid": "h" * 40, "baseRefName": ""},
            {"number": 1, "headRefOid": "h" * 40, "baseRefName": "   "},
        ):
            monkeypatch.setattr(
                auto_mode, "_gh_json", lambda *a, _raw=raw, **k: [_raw]
            )
            with pytest.raises(auto_mode.FactError) as exc:
                auto_mode._fetch_open_prs(Path("."))
            assert exc.value.code == "gh_unreadable", raw
        valid = {"number": 1, "title": "T", "baseRefName": "main"}
        monkeypatch.setattr(auto_mode, "_gh_json", lambda *a, **k: [valid])
        prs = auto_mode._fetch_open_prs(Path("."))
        assert prs[0]["baseRefName"] == "main"

    def test_gate_allow_open_prs_marks_stale_on_moved_pins(self):
        head, base, policy_sha = "h" * 40, "b" * 40, "p" * 40
        ledger = [
            _row("gate", pr=5, decision="allow", head_sha=head, base_sha=base, policy_sha=policy_sha)
        ]
        moved_head = auto_mode.gate_allow_open_prs(
            ledger, [{"number": 5, "headRefOid": "x" * 40}], base, policy_sha
        )
        assert moved_head["fresh"] == []
        assert moved_head["stale"][0]["reasons"] == ["moved_head"]
        assert moved_head["stale"][0]["head_sha"] == head
        assert moved_head["stale"][0]["live_head_sha"] == "x" * 40
        moved_base = auto_mode.gate_allow_open_prs(
            ledger, [{"number": 5, "headRefOid": head}], "c" * 40, policy_sha
        )
        assert moved_base["stale"][0]["reasons"] == ["moved_base"]
        changed_policy = auto_mode.gate_allow_open_prs(
            ledger, [{"number": 5, "headRefOid": head}], base, "q" * 40
        )
        assert changed_policy["stale"][0]["reasons"] == ["policy_changed"]
        all_three = auto_mode.gate_allow_open_prs(
            ledger, [{"number": 5, "headRefOid": "x" * 40}], "c" * 40, "q" * 40
        )
        assert all_three["stale"][0]["reasons"] == ["moved_head", "moved_base", "policy_changed"]

    def test_gate_allow_open_prs_ignores_closed_and_unpinned_prs(self):
        head, base, policy_sha = "h" * 40, "b" * 40, "p" * 40
        ledger = [
            _row("gate", pr=5, decision="allow", head_sha=head, base_sha=base, policy_sha=policy_sha)
        ]
        closed = auto_mode.gate_allow_open_prs(ledger, [], base, policy_sha)
        assert closed == {"fresh": [], "stale": []}
        no_head = auto_mode.gate_allow_open_prs(
            ledger, [{"number": 5, "headRefOid": None}], base, policy_sha
        )
        assert no_head["fresh"] == [] and no_head["stale"][0]["reasons"][0] == "moved_head"


# ---------------------------------------------------------------------------
# Lease, globs, check paths
# ---------------------------------------------------------------------------


class TestLedgerLineRoundTrip:
    def test_unicode_line_separators_round_trip(self, tmp_path):
        rows = [
            _row("job", job_id="j1", title="fix bug\u2028second line"),
            _row("answer", item="issue:1", text="first\u0085second\u2029third"),
        ]
        for row in rows:
            auto_mode._append_ledger_unlocked(tmp_path, row)
        raw = (tmp_path / "ledger.jsonl").read_text(encoding="utf-8")
        assert "\u2028" in raw
        assert "\u0085" in raw
        assert "\u2029" in raw
        assert auto_mode.read_ledger(tmp_path) == rows

    def test_round20_read_ledger_rejects_bool_version(self, tmp_path):
        (tmp_path / "ledger.jsonl").write_text(
            '{"v":true,"event":"job","at":"2026-12-26T12:00:00Z"}\n',
            encoding="utf-8",
        )
        with pytest.raises(auto_mode.FactError) as excinfo:
            auto_mode.read_ledger(tmp_path)
        assert excinfo.value.code == "ledger_corrupt"
        (tmp_path / "ledger.jsonl").write_text(
            '{"v":1,"event":"job","at":"2026-12-26T12:00:00Z"}\n',
            encoding="utf-8",
        )
        assert auto_mode.read_ledger(tmp_path) == [
            {"v": 1, "event": "job", "at": "2026-12-26T12:00:00Z"}
        ]

    def test_empty_ledger_and_trailing_newline(self, tmp_path):
        assert auto_mode.read_ledger(tmp_path) == []
        (tmp_path / "ledger.jsonl").write_text("", encoding="utf-8")
        assert auto_mode.read_ledger(tmp_path) == []
        row = _row("run")
        auto_mode._append_ledger_unlocked(tmp_path, row)
        assert auto_mode.read_ledger(tmp_path) == [row]
        (tmp_path / "ledger.jsonl").write_text(
            '{"v":1,"event":"run","at":"2026-12-26T12:00:00Z"}\n\n',
            encoding="utf-8",
        )
        with pytest.raises(auto_mode.FactError):
            auto_mode.read_ledger(tmp_path)

    def test_unencodable_ledger_row_raises_state_unwritable_without_partial_line(
        self, tmp_path
    ):
        good = _row("answer", item_key="issue:1", text="ok")
        auto_mode._append_ledger_unlocked(tmp_path, good)
        with pytest.raises(auto_mode.FactError) as excinfo:
            auto_mode._append_ledger_unlocked(
                tmp_path, _row("answer", item_key="issue:1", text="bad\udcff")
            )
        assert excinfo.value.code == "state_unwritable"
        assert "encod" in excinfo.value.detail
        assert auto_mode.read_ledger(tmp_path) == [good]


class TestLeaseAndPathsHelpers:
    def test_lease_is_live(self):
        assert auto_mode.lease_is_live(None) is False
        lease = {"expires_at": "2026-12-26T15:00:00Z"}
        assert auto_mode.lease_is_live(lease, auto_mode.parse_iso("2026-12-26T14:00:00Z")) is True
        assert auto_mode.lease_is_live(lease, auto_mode.parse_iso("2026-12-26T16:00:00Z")) is False

    def test_glob_match_double_star_and_braces(self):
        assert auto_mode.glob_match("pact-plugin/tests/**", "pact-plugin/tests/a/b.py")
        assert auto_mode.glob_match("**/CODEOWNERS", "CODEOWNERS")
        assert auto_mode.glob_match("**/*.sql", "deep/dir/x.sql")
        assert auto_mode.glob_match("**/permissions*.{json,yaml}", "a/permissions.json")
        assert auto_mode.glob_match("pact-plugin/skills/*/test_*.py", "pact-plugin/skills/x/test_y.py")
        assert not auto_mode.glob_match("src/**", "lib/x.py")

    def test_apply_check_paths(self):
        checks = [
            {"name": "always", "run": "true", "paths": None},
            {"name": "src", "run": "true", "paths": ["src/**"]},
            {"name": "never", "run": "true", "paths": []},
            {"name": "docs", "run": "true", "paths": ["docs/**"]},
        ]
        applied = auto_mode.apply_check_paths(checks, ["src/app.py"])
        assert [c["name"] for c in applied] == ["always", "src"]

    def test_round21_state_root_lowercases_owner_and_name(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(auto_mode, "get_auto_mode_dir", lambda: tmp_path)
        monkeypatch.setattr(
            auto_mode,
            "_remote_url",
            lambda repo: "git@github.com:Owner/Repo.git",
        )

        class GhCtx:
            state_dir_override = None
            repo = tmp_path

            def repo_info(self):
                return {
                    "host": "github.com",
                    "owner": "Owner",
                    "repo": "Repo",
                }

        class FallbackCtx:
            state_dir_override = None
            repo = tmp_path

            def repo_info(self):
                raise auto_mode.FactError("gh_unreadable", "offline")

        canonical = auto_mode._state_root_for(GhCtx())
        fallback = auto_mode._state_root_for(FallbackCtx())
        assert canonical == fallback
        assert canonical.parts[-3:] == ("github.com", "owner", "repo")
        monkeypatch.setattr(
            auto_mode,
            "_remote_url",
            lambda repo: "https://github.com/owner/repo.git",
        )
        assert auto_mode._state_root_for(FallbackCtx()) == canonical

    def test_round21_lease_refreshed_between_checks(
        self, tmp_path, monkeypatch
    ):
        root = tmp_path / "state"
        old_at = "2026-01-01T00:00:00Z"
        with auto_mode._locked(root):
            auto_mode._write_state_unlocked(
                root,
                {
                    "schema_version": 1,
                    "lease": {
                        "token": "tok",
                        "run_id": "r1",
                        "holder": "h",
                        "started_at": old_at,
                        "updated_at": old_at,
                        "expires_at": "2099-01-01T00:00:00Z",
                    },
                },
            )
        observed = []

        def fake_run(cwd, check, env=None):
            lease = auto_mode._read_state_readonly(root)["lease"]
            observed.append(dict(lease))
            return {
                "name": check["name"],
                "result": "pass",
                "exit_code": 0,
                "output_digest": "digest",
            }

        class Ok:
            returncode = 0
            stdout = b""
            stderr = b""

        monkeypatch.setattr(auto_mode, "_run_policy_check", fake_run)
        monkeypatch.setattr(auto_mode, "_git", lambda *a, **k: Ok())
        monkeypatch.setattr(
            auto_mode, "_main_checkout_root", lambda repo: None
        )

        class Ctx:
            repo = tmp_path

        results = auto_mode._run_checks_in_fresh_worktree(
            Ctx(),
            "a" * 40,
            [
                {"name": "c1", "run": "true", "timeout_seconds": 10},
                {"name": "c2", "run": "true", "timeout_seconds": 10},
            ],
            "b" * 40,
            lease_root=root,
            lease_token="tok",
        )
        assert [entry["name"] for entry in results] == ["c1", "c2"]
        assert observed[0]["updated_at"] != old_at
        assert observed[0]["expires_at"] != "2099-01-01T00:00:00Z"
        assert observed[1]["updated_at"] != old_at
        assert observed[1]["expires_at"] != "2099-01-01T00:00:00Z"
        root_one = tmp_path / "state_one"
        with auto_mode._locked(root_one):
            auto_mode._write_state_unlocked(
                root_one,
                {
                    "schema_version": 1,
                    "lease": {
                        "token": "tok",
                        "run_id": "r1",
                        "holder": "h",
                        "started_at": old_at,
                        "updated_at": old_at,
                        "expires_at": "2099-01-01T00:00:00Z",
                    },
                },
            )
        one_observed = []

        def fake_run_one(cwd, check, env=None):
            one_observed.append(
                dict(auto_mode._read_state_readonly(root_one)["lease"])
            )
            return {
                "name": check["name"],
                "result": "pass",
                "exit_code": 0,
                "output_digest": "digest",
            }

        monkeypatch.setattr(auto_mode, "_run_policy_check", fake_run_one)
        auto_mode._run_checks_in_fresh_worktree(
            Ctx(),
            "a" * 40,
            [{"name": "only", "run": "true", "timeout_seconds": 10}],
            "b" * 40,
            lease_root=root_one,
            lease_token="tok",
        )
        assert one_observed[0]["updated_at"] != old_at
        final_lease = auto_mode._read_state_readonly(root_one)["lease"]
        assert final_lease["updated_at"] != old_at
        assert final_lease["expires_at"] != "2099-01-01T00:00:00Z"

    def test_round21_check_timeout_capped_at_lease_ttl(self):
        doc = {
            "schema_version": 1,
            "motions": [
                "main-red",
                "bugs",
                "security",
                "backlog",
                "stack",
                "climb",
                "create",
            ],
            "open_pr_cap": 10,
            "trusted_authors": ["michael-wojcik"],
            "judges": [".pact/auto-mode.toml"],
            "boundary_extra_paths": [],
            "rules": [],
            "checks": [
                {
                    "name": "c",
                    "run": "true",
                    "timeout_seconds": auto_mode.LEASE_TTL_SECONDS + 1,
                }
            ],
        }
        effective, detail = auto_mode.validate_policy(doc)
        assert effective is None
        assert "timeout_seconds" in detail
        doc["checks"][0]["timeout_seconds"] = auto_mode.LEASE_TTL_SECONDS
        effective, detail = auto_mode.validate_policy(doc)
        assert effective is None and "timeout_seconds" in detail
        max_timeout = (
            auto_mode.LEASE_TTL_SECONDS
            - auto_mode.CHECK_TIMEOUT_HEADROOM_SECONDS
        )
        doc["checks"][0]["timeout_seconds"] = max_timeout + 1
        effective, detail = auto_mode.validate_policy(doc)
        assert effective is None and "timeout_seconds" in detail
        doc["checks"][0]["timeout_seconds"] = max_timeout
        effective, detail = auto_mode.validate_policy(doc)
        assert detail is None and effective is not None
        doc["checks"][0]["timeout_seconds"] = 1800
        assert auto_mode.validate_policy(doc)[1] is None

    def test_round22_lease_refreshed_before_first_check_keeps_receipts(
        self, tmp_path, monkeypatch
    ):
        root = tmp_path / "state"
        t0 = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        with auto_mode._locked(root):
            auto_mode._write_state_unlocked(
                root,
                {
                    "schema_version": 1,
                    "lease": {
                        "token": "tok",
                        "run_id": "r1",
                        "holder": "h",
                        "started_at": auto_mode.iso_z(t0),
                        "updated_at": auto_mode.iso_z(t0),
                        "expires_at": auto_mode.iso_z(
                            t0 + timedelta(minutes=10)
                        ),
                    },
                },
            )
        clock = [t0]

        def fake_utcnow():
            return clock[0]

        def fake_run(cwd, check, env=None):
            # The check runs 15 minutes, past the 10 minutes the lease had.
            clock[0] = t0 + timedelta(minutes=15)
            return {
                "name": check["name"],
                "result": "pass",
                "exit_code": 0,
                "output_digest": "digest",
            }

        class Ok:
            returncode = 0
            stdout = b""
            stderr = b""

        monkeypatch.setattr(auto_mode, "utcnow", fake_utcnow)
        monkeypatch.setattr(auto_mode, "_run_policy_check", fake_run)
        monkeypatch.setattr(auto_mode, "_git", lambda *a, **k: Ok())
        monkeypatch.setattr(auto_mode, "_main_checkout_root", lambda repo: None)

        class Ctx:
            repo = tmp_path

        results = auto_mode._run_checks_in_fresh_worktree(
            Ctx(),
            "a" * 40,
            [{"name": "only", "run": "true", "timeout_seconds": 1800}],
            "b" * 40,
            lease_root=root,
            lease_token="tok",
        )
        assert [entry["name"] for entry in results] == ["only"]
        lease = auto_mode._read_state_readonly(root)["lease"]
        assert lease["expires_at"] == auto_mode.iso_z(
            t0 + timedelta(minutes=15) + timedelta(seconds=auto_mode.LEASE_TTL_SECONDS)
        )
        receipt = {"v": 1, "event": "receipt", "at": auto_mode.iso_z(clock[0])}
        auto_mode._record_rows_with_lease(root, "tok", [receipt])
        assert auto_mode.read_ledger(root) == [receipt]

    def test_round23_timeout_headroom_records_check_failed_not_lease_lost(
        self, tmp_path, monkeypatch
    ):
        root = tmp_path / "state"
        t0 = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        with auto_mode._locked(root):
            auto_mode._write_state_unlocked(
                root,
                {
                    "schema_version": 1,
                    "lease": {
                        "token": "tok",
                        "run_id": "r1",
                        "holder": "h",
                        "started_at": auto_mode.iso_z(t0),
                        "updated_at": auto_mode.iso_z(t0),
                        "expires_at": auto_mode.iso_z(
                            t0 + timedelta(minutes=10)
                        ),
                    },
                },
            )
        max_timeout = (
            auto_mode.LEASE_TTL_SECONDS
            - auto_mode.CHECK_TIMEOUT_HEADROOM_SECONDS
        )
        clock = [t0]
        entry_leases = []

        def fake_utcnow():
            return clock[0]

        def fake_timeout_run(cwd, check, env=None):
            entry_leases.append(
                dict(auto_mode._read_state_readonly(root)["lease"])
            )
            # The check runs to its timeout, then the kill/wait margin fits
            # inside the reserved headroom below the lease TTL.
            clock[0] = t0 + timedelta(seconds=max_timeout + 20)
            return {
                "name": check["name"],
                "result": "fail",
                "exit_code": 124,
                "output_digest": "digest",
            }

        class Ok:
            returncode = 0
            stdout = b""
            stderr = b""

        monkeypatch.setattr(auto_mode, "utcnow", fake_utcnow)
        monkeypatch.setattr(auto_mode, "_run_policy_check", fake_timeout_run)
        monkeypatch.setattr(auto_mode, "_git", lambda *a, **k: Ok())
        monkeypatch.setattr(auto_mode, "_main_checkout_root", lambda repo: None)

        class Ctx:
            repo = tmp_path

        results = auto_mode._run_checks_in_fresh_worktree(
            Ctx(),
            "a" * 40,
            [{"name": "slow", "run": "sleep", "timeout_seconds": max_timeout}],
            "b" * 40,
            lease_root=root,
            lease_token="tok",
        )
        assert len(results) == 1
        assert results[0]["result"] == "fail"
        assert results[0]["exit_code"] == 124
        assert entry_leases[0]["expires_at"] == auto_mode.iso_z(
            t0 + timedelta(seconds=auto_mode.LEASE_TTL_SECONDS)
        )
        lease = auto_mode._read_state_readonly(root)["lease"]
        assert lease["expires_at"] == auto_mode.iso_z(
            t0
            + timedelta(seconds=max_timeout + 20)
            + timedelta(seconds=auto_mode.LEASE_TTL_SECONDS)
        )
        receipt = {
            "v": 1,
            "event": "receipt",
            "at": auto_mode.iso_z(clock[0]),
            "result": "fail",
            "exit_code": 124,
        }
        auto_mode._record_rows_with_lease(root, "tok", [receipt])
        assert auto_mode.read_ledger(root) == [receipt]

    def test_round28_lease_refreshed_before_worktree_add(
        self, tmp_path, monkeypatch
    ):
        root = tmp_path / "state"
        t0 = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        with auto_mode._locked(root):
            auto_mode._write_state_unlocked(
                root,
                {
                    "schema_version": 1,
                    "lease": {
                        "token": "tok",
                        "run_id": "r1",
                        "holder": "h",
                        "started_at": auto_mode.iso_z(t0),
                        "updated_at": auto_mode.iso_z(t0),
                        "expires_at": auto_mode.iso_z(
                            t0 + timedelta(seconds=10)
                        ),
                    },
                },
            )
        clock = [t0]

        def fake_utcnow():
            return clock[0]

        class Ok:
            returncode = 0
            stdout = b""
            stderr = b""

        def fake_git(cwd, args, **kwargs):
            if args[:2] == ["worktree", "add"]:
                clock[0] = t0 + timedelta(seconds=20)
            return Ok()

        def fake_run(cwd, check, env=None):
            return {
                "name": check["name"],
                "result": "pass",
                "exit_code": 0,
                "output_digest": "digest",
            }

        monkeypatch.setattr(auto_mode, "utcnow", fake_utcnow)
        monkeypatch.setattr(auto_mode, "_git", fake_git)
        monkeypatch.setattr(auto_mode, "_run_policy_check", fake_run)
        monkeypatch.setattr(
            auto_mode, "_main_checkout_root", lambda repo: None
        )

        class Ctx:
            repo = tmp_path

        results = auto_mode._run_checks_in_fresh_worktree(
            Ctx(),
            "a" * 40,
            [{"name": "only", "run": "true", "timeout_seconds": 10}],
            "b" * 40,
            lease_root=root,
            lease_token="tok",
        )
        assert [entry["name"] for entry in results] == ["only"]

    def test_round28_main_check_refreshes_before_fetch(
        self, tmp_path, monkeypatch
    ):
        root = tmp_path / "state"
        t0 = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        with auto_mode._locked(root):
            auto_mode._write_state_unlocked(
                root,
                {
                    "schema_version": 1,
                    "lease": {
                        "token": "tok",
                        "run_id": "r1",
                        "holder": "h",
                        "started_at": auto_mode.iso_z(t0),
                        "updated_at": auto_mode.iso_z(t0),
                        "expires_at": auto_mode.iso_z(
                            t0 + timedelta(seconds=10)
                        ),
                    },
                },
            )
        clock = [t0]

        def fake_utcnow():
            return clock[0]

        def fake_tip(repo, owner, name, branch, code=None):
            clock[0] = t0 + timedelta(seconds=20)
            return "a" * 40

        class Ctx:
            repo = tmp_path

            def repo_info(self):
                return {
                    "owner": "o",
                    "repo": "r",
                    "default_branch": "main",
                }

        monkeypatch.setattr(auto_mode, "utcnow", fake_utcnow)
        monkeypatch.setattr(auto_mode, "_gh_base_tip", fake_tip)
        monkeypatch.setattr(
            auto_mode, "_ensure_commit_local", lambda *args, **kwargs: None
        )
        policy = {"effective": {"checks": []}, "policy_sha": "p" * 40}
        payload, exit_code = auto_mode._cmd_check_main(
            Ctx(), policy, root, "tok"
        )
        assert exit_code == 0
        assert payload["reasons"] == []
        rows = [
            row
            for row in auto_mode.read_ledger(root)
            if row.get("event") == "main-check"
        ]
        assert len(rows) == 1

    def test_round32_f_entry_lease_refresh_and_post_fetch_now(
        self, tmp_path, monkeypatch
    ):
        root = tmp_path / "state"
        t0 = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        t1 = t0 + timedelta(seconds=30)
        old_updated = "2026-01-01T00:00:00Z"

        def reset_state():
            with auto_mode._locked(root):
                auto_mode._write_state_unlocked(
                    root,
                    {
                        "schema_version": 1,
                        "lease": {
                            "token": "tok",
                            "run_id": "r1",
                            "holder": "h",
                            "started_at": auto_mode.iso_z(t0),
                            "updated_at": old_updated,
                            "expires_at": auto_mode.iso_z(
                                t0 + timedelta(seconds=10)
                            ),
                        },
                    },
                )
            for name in ("ledger.jsonl",):
                target = root / name
                if target.exists():
                    target.unlink()

        clock = [t0]

        def fake_utcnow():
            return clock[0]

        class Args:
            pass

        class Ctx:
            repo = tmp_path

            def policy(self):
                return {
                    "effective": {
                        "motions": ["bugs"],
                        "open_pr_cap": 10,
                        "trusted_authors": ["michael-wojcik"],
                        "checks": [],
                    },
                    "policy_sha": "p" * 40,
                }

            def state_root(self):
                return root

            def repo_info(self):
                return {
                    "owner": "owner",
                    "repo": "repo",
                    "default_branch": "main",
                }

        seen_leases = []

        def fail_pr_view(*args, **kwargs):
            seen_leases.append(
                dict(auto_mode._read_state_readonly(root)["lease"])
            )
            raise auto_mode.FactError("gh_unreadable", "boom")

        monkeypatch.setattr(auto_mode, "utcnow", fake_utcnow)
        monkeypatch.setattr(auto_mode, "_gh_pr_view", fail_pr_view)
        reset_state()
        gate_args = Args()
        gate_args.pr = 12
        gate_args.token = "tok"
        with pytest.raises(auto_mode.FactError):
            auto_mode.cmd_gate(Ctx(), gate_args)
        assert seen_leases[-1]["expires_at"] == auto_mode.iso_z(
            t0 + timedelta(seconds=auto_mode.LEASE_TTL_SECONDS)
        )

        reset_state()
        seen_leases.clear()
        review_args = Args()
        review_args.pr = 12
        review_args.token = "tok"
        review_args.head = "a" * 40
        review_args.base = "b" * 40
        review_args.verdict = "merge-ready"
        review_args.review_doc = str(tmp_path / "missing.md")
        with pytest.raises(auto_mode.FactError):
            auto_mode.cmd_review(Ctx(), review_args)
        assert seen_leases[-1]["expires_at"] == auto_mode.iso_z(
            t0 + timedelta(seconds=auto_mode.LEASE_TTL_SECONDS)
        )

        reset_state()
        seen_leases.clear()

        def fake_fetch(repo):
            seen_leases.append(
                dict(auto_mode._read_state_readonly(root)["lease"])
            )
            clock[0] = t1
            return []

        monkeypatch.setattr(auto_mode, "_fetch_open_prs", fake_fetch)
        job_args = Args()
        job_args.pr = None
        job_args.opens_pr = True
        job_args.base = None
        job_args.head = None
        job_args.review_doc = None
        job_args.title = "T"
        job_args.branch = None
        job_args.worktree = None
        job_args.plan_path = None
        job_args.stage = None
        job_args.token = "tok"
        job_args.motion = "bugs"
        job_args.item = "issue:4"
        payload, rc = auto_mode.cmd_job(Ctx(), job_args)
        assert rc == 0
        assert seen_leases[-1]["expires_at"] == auto_mode.iso_z(
            t0 + timedelta(seconds=auto_mode.LEASE_TTL_SECONDS)
        )
        rows = [
            row
            for row in auto_mode.read_ledger(root)
            if row.get("event") == "job"
        ]
        assert rows[-1]["at"] == auto_mode.iso_z(t1)
        lease = auto_mode._read_state_readonly(root)["lease"]
        assert lease["expires_at"] == auto_mode.iso_z(
            t1 + timedelta(seconds=auto_mode.LEASE_TTL_SECONDS)
        )

    def test_round33_e_cmd_job_fetches_open_prs_before_state_lock(
        self, tmp_path, monkeypatch
    ):
        root = tmp_path / "state"
        t0 = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        clock = [t0]

        def reset_state():
            with auto_mode._locked(root):
                auto_mode._write_state_unlocked(
                    root,
                    {
                        "schema_version": 1,
                        "lease": {
                            "token": "tok",
                            "run_id": "r1",
                            "holder": "h",
                            "started_at": auto_mode.iso_z(t0),
                            "updated_at": auto_mode.iso_z(t0),
                            "expires_at": auto_mode.iso_z(
                                t0
                                + timedelta(
                                    seconds=auto_mode.LEASE_TTL_SECONDS
                                )
                            ),
                        },
                    },
                )
            ledger_path = root / "ledger.jsonl"
            if ledger_path.exists():
                ledger_path.unlink()

        class Args:
            pass

        class Ctx:
            repo = tmp_path

            def policy(self):
                return {
                    "effective": {
                        "motions": ["bugs"],
                        "open_pr_cap": 1,
                        "trusted_authors": ["michael-wojcik"],
                        "checks": [],
                    },
                    "policy_sha": "p" * 40,
                }

            def state_root(self):
                return root

            def repo_info(self):
                return {
                    "owner": "owner",
                    "repo": "repo",
                    "default_branch": "main",
                }

        def job_args(item, title):
            args = Args()
            args.pr = None
            args.opens_pr = True
            args.base = None
            args.head = None
            args.review_doc = None
            args.title = title
            args.branch = None
            args.worktree = None
            args.plan_path = None
            args.stage = None
            args.token = "tok"
            args.motion = "bugs"
            args.item = item
            return args

        lock_free_during_fetch = []

        def probe_state_lock():
            with open(root / "lock", "r+b") as handle:
                try:
                    fcntl.flock(
                        handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB
                    )
                except OSError:
                    lock_free_during_fetch.append(False)
                else:
                    lock_free_during_fetch.append(True)
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

        def fake_fetch(repo):
            probe_state_lock()
            return []

        monkeypatch.setattr(auto_mode, "utcnow", lambda: clock[0])
        monkeypatch.setattr(auto_mode, "_fetch_open_prs", fake_fetch)
        reset_state()
        payload, rc = auto_mode.cmd_job(
            Ctx(), job_args("issue:4", "T")
        )
        assert rc == 0
        assert lock_free_during_fetch == [True]
        rows = [
            row
            for row in auto_mode.read_ledger(root)
            if row.get("event") == "job"
        ]
        assert len(rows) == 1
        assert rows[0]["item_key"] == "issue:4"

        def mutate_fetch(repo):
            probe_state_lock()
            with open(root / "ledger.jsonl", "a", encoding="utf-8") as fh:
                fh.write(
                    json.dumps(
                        _job(
                            job_id="jother",
                            item_key="issue:9",
                            motion="bugs",
                            opens_pr=True,
                        )
                    )
                    + "\n"
                )
            return []

        monkeypatch.setattr(auto_mode, "_fetch_open_prs", mutate_fetch)
        reset_state()
        lock_free_during_fetch.clear()
        with pytest.raises(auto_mode.DenyError) as excinfo:
            auto_mode.cmd_job(Ctx(), job_args("issue:5", "T2"))
        assert "cap_reached" in excinfo.value.reasons
        assert lock_free_during_fetch == [True]

        def expire_fetch(repo):
            probe_state_lock()
            clock[0] = t0 + timedelta(
                seconds=auto_mode.LEASE_TTL_SECONDS + 1
            )
            return []

        monkeypatch.setattr(auto_mode, "_fetch_open_prs", expire_fetch)
        clock[0] = t0
        reset_state()
        lock_free_during_fetch.clear()
        with pytest.raises(auto_mode.DenyError) as excinfo:
            auto_mode.cmd_job(Ctx(), job_args("issue:6", "T3"))
        assert "lease_lost" in excinfo.value.reasons
        assert lock_free_during_fetch == [True]
        rows = [
            row
            for row in auto_mode.read_ledger(root)
            if row.get("event") == "job"
        ]
        assert rows == []


class TestAutoModeDirResolver:
    def test_home_pinned_resolver(self):
        fake_home = Path("/fake/home")
        assert get_auto_mode_dir(home=fake_home) == fake_home / ".claude" / "pact-auto-mode"
        assert get_auto_mode_dir(home=fake_home) == get_auto_mode_dir(home=fake_home)
        assert not str(get_auto_mode_dir(home=fake_home)).endswith(".claude/pact-backlog")


# ---------------------------------------------------------------------------
# Diff parsing and boundary classifier
# ---------------------------------------------------------------------------


class TestDiffParsing:
    def test_parse_raw_diff_and_changed_paths(self):
        raw = (
            ":100644 100644 "
            + "a" * 40
            + " "
            + "b" * 40
            + " M\0src/a.py\0:000000 100644 "
            + "0" * 40
            + " "
            + "c" * 40
            + " A\0new.txt\0"
        )
        assert auto_mode.changed_paths_from_diff(raw) == ["src/a.py", "new.txt"]
        files = auto_mode.parse_raw_diff(raw)
        assert files[0]["status"] == "M"
        assert files[1]["old_mode"] == "000000"

    def test_parse_raw_diff_rename(self):
        raw = (
            ":100644 100644 "
            + "a" * 40
            + " "
            + "b" * 40
            + " R100\0old.py\0new.py\0"
        )
        files = auto_mode.parse_raw_diff(raw)
        assert files[0]["path"] == "new.py"
        assert files[0]["renamed"] is True

    @pytest.mark.parametrize(
        "raw",
        [
            "garbage\0",
            ":100644 100644 " + "a" * 40 + "\0src/a.py\0",
            ":100644 100644 " + "a" * 40 + " " + "b" * 40 + " M\0",
            ":100644 100644 " + "a" * 40 + " " + "b" * 40 + " R100\0old.py\0",
            ":100644 100644 " + "a" * 40 + " " + "b" * 40 + "  M\0src/a.py\0",
            ":100644 100644 short short M\0src/a.py\0",
            ":100644 100644 " + "a" * 40 + " " + "b" * 40 + " M\0src/a.py\0extra\0",
        ],
    )
    def test_parse_raw_diff_malformed_records_fail_closed(self, raw):
        with pytest.raises(auto_mode.DiffParseError):
            auto_mode.parse_raw_diff(raw)

    def test_parse_numstat_and_binary(self):
        text = "3\t1\tsrc/a.py\x00-\t-\timg.png\x00"
        parsed = auto_mode.parse_numstat(text)
        assert parsed["src/a.py"] == {"added": 3, "deleted": 1, "binary": False}
        assert parsed["img.png"]["binary"] is True

    def test_parse_diff_lines(self):
        diff = "diff --git a/src/a.py b/src/a.py\n--- a/src/a.py\n+++ b/src/a.py\n@@ -1 +1 @@\n-old\n+new\n"
        added, deleted = auto_mode.parse_diff_lines(diff)
        assert added["src/a.py"] == ["new"]
        assert deleted["src/a.py"] == ["old"]

    def test_parse_numstat_preserves_tab_in_path(self):
        parsed = auto_mode.parse_numstat("2\t1\tsrc/a\tb.py\0")
        assert parsed == {"src/a\tb.py": {"added": 2, "deleted": 1, "binary": False}}

    def test_added_content_lines_rendering_as_headers_stay_content(self):
        diff = (
            "diff --git a/src/a.py b/src/a.py\n"
            "--- a/src/a.py\n"
            "+++ b/src/a.py\n"
            "@@ -0,0 +1,4 @@\n"
            "+++ /dev/null\n"
            "+middle\n"
            "+++ b/x\n"
            "+weird\x0brecord\x0cend\n"
        )
        added, deleted = auto_mode.parse_diff_lines(diff)
        assert added == {
            "src/a.py": ["++ /dev/null", "middle", "++ b/x", "weird\x0brecord\x0cend"]
        }
        assert deleted == {"src/a.py": []}

    def test_quoted_non_ascii_test_path_is_unquoted_and_classified(self):
        diff = (
            'diff --git "a/pact-plugin/tests/t\\303\\251st_x.py" '
            '"b/pact-plugin/tests/t\\303\\251st_x.py"\n'
            '--- "a/pact-plugin/tests/t\\303\\251st_x.py"\n'
            '+++ "b/pact-plugin/tests/t\\303\\251st_x.py"\n'
            "@@ -1,3 +1,1 @@\n"
            "-def test_a():\n"
            "-    assert True\n"
            "-def test_b():\n"
            "+def test_a():\n"
        )
        added, deleted = auto_mode.parse_diff_lines(diff)
        path = "pact-plugin/tests/tést_x.py"
        assert added == {path: ["def test_a():"]}
        assert deleted == {path: ["def test_a():", "    assert True", "def test_b():"]}
        facts = _facts(
            files=[_file(path)],
            paths=[path],
            numstat={path: {"added": 1, "deleted": 3, "binary": False}},
            added_lines=added,
            deleted_lines=deleted,
        )
        classes = auto_mode.classify_boundary(facts, _policy())
        assert "fewer_tests" in classes
        assert "unclassified" not in classes

    def test_manifest_under_non_ascii_directory_detects_major_update(self):
        diff = (
            'diff --git "a/p\\303\\244ckage/pyproject.toml" '
            '"b/p\\303\\244ckage/pyproject.toml"\n'
            '--- "a/p\\303\\244ckage/pyproject.toml"\n'
            '+++ "b/p\\303\\244ckage/pyproject.toml"\n'
            "@@ -1 +1 @@\n"
            '-widget = "1.9.0"\n'
            '+widget = "2.0.0"\n'
        )
        path = "päckage/pyproject.toml"
        added, deleted = auto_mode.parse_diff_lines(diff)
        assert added == {path: ['widget = "2.0.0"']}
        facts = _facts(
            files=[_file(path)],
            paths=[path],
            numstat={path: {"added": 1, "deleted": 1, "binary": False}},
            added_lines=added,
            deleted_lines=deleted,
            manifest_contents={
                path: {
                    "old": 'widget = "1.9.0"\n',
                    "new": 'widget = "2.0.0"\n',
                    "old_error": None,
                    "new_error": None,
                }
            },
        )
        classes = auto_mode.classify_boundary(facts, _policy())
        assert "major_updates" in classes
        assert "unclassified" not in classes

    def test_malformed_hunk_accounting_raises_diff_parse_error(self):
        truncated = (
            "diff --git a/src/a.py b/src/a.py\n"
            "--- a/src/a.py\n"
            "+++ b/src/a.py\n"
            "@@ -1,1 +1,2 @@\n"
            "+only one added line\n"
        )
        with pytest.raises(auto_mode.DiffParseError):
            auto_mode.parse_diff_lines(truncated)
        hunk_before_headers = "diff --git a/src/a.py b/src/a.py\n@@ -1 +1 @@\n+a\n"
        with pytest.raises(auto_mode.DiffParseError):
            auto_mode.parse_diff_lines(hunk_before_headers)
        undecodable = (
            "diff --git a/src/a.py b/src/a.py\n"
            '--- "a/src/a.py"\n'
            '+++ "b/src/\\377bad.py"\n'
            "@@ -0,0 +1,1 @@\n+x\n"
        )
        with pytest.raises(auto_mode.DiffParseError):
            auto_mode.parse_diff_lines(undecodable)
        unquoted_bad_prefix = (
            "diff --git a/src/a.py b/src/a.py\n"
            "--- a/src/a.py\n"
            "+++ src/a.py\n"
            "@@ -0,0 +1,1 @@\n+x\n"
        )
        with pytest.raises(auto_mode.DiffParseError):
            auto_mode.parse_diff_lines(unquoted_bad_prefix)


class TestClassifyBoundary:
    def _classify(self, facts, policy=None):
        return auto_mode.classify_boundary(facts, policy or _policy())

    def test_plain_product_file_matches_no_class(self):
        facts = _facts(
            files=[_file("src/app.py")],
            paths=["src/app.py"],
            numstat={"src/app.py": {"added": 1, "deleted": 1, "binary": False}},
            added_lines={"src/app.py": ["print('hi')"]},
            deleted_lines={"src/app.py": ["print('bye')"]},
        )
        assert self._classify(facts) == []

    def test_each_path_class_positive(self):
        cases = {
            "permissions": ".claude/settings.json",
            "data_deletion_or_migration": "db/migrations/001.sql",
            "secrets": ".env",
            "billing": "src/billing/charge.py",
            "releases": "CHANGELOG.md",
            "ci_scripts_instructions": "scripts/verify-local-lint-gate.sh",
        }
        for expected, path in cases.items():
            facts = _facts(
                files=[_file(path, old_mode="000000", new_mode="100644", status="A")],
                paths=[path],
                numstat={path: {"added": 1, "deleted": 0, "binary": False}},
                added_lines={path: ["x"]},
            )
            classes = self._classify(facts)
            assert expected in classes, (expected, classes)

    def test_product_instruction_file_is_not_a_builtin_judge(self):
        facts = _facts(
            files=[_file("pact-plugin/commands/orchestrate.md")],
            paths=["pact-plugin/commands/orchestrate.md"],
            numstat={"pact-plugin/commands/orchestrate.md": {"added": 1, "deleted": 1, "binary": False}},
            added_lines={"pact-plugin/commands/orchestrate.md": ["text"]},
            deleted_lines={"pact-plugin/commands/orchestrate.md": ["old"]},
        )
        assert self._classify(facts) == []
        policy = _policy(judges=["pact-plugin/commands/orchestrate.md"])
        assert "judges" in self._classify(facts, policy)

    def test_policy_file_always_boundary(self):
        facts = _facts(
            files=[_file(".pact/auto-mode.toml")],
            paths=[".pact/auto-mode.toml"],
            numstat={".pact/auto-mode.toml": {"added": 1, "deleted": 1, "binary": False}},
        )
        classes = self._classify(facts)
        assert "ci_scripts_instructions" in classes and "judges" in classes

    def test_policy_extra_paths(self):
        policy = _policy(boundary_extra_paths=["generated/**"])
        facts = _facts(
            files=[_file("generated/out.txt")],
            paths=["generated/out.txt"],
            numstat={"generated/out.txt": {"added": 1, "deleted": 0, "binary": False}},
        )
        assert self._classify(facts, policy) == ["policy_extra"]

    def test_diff_line_secret_and_deletion_predicates(self):
        secret_facts = _facts(
            files=[_file("src/x.py")],
            paths=["src/x.py"],
            numstat={"src/x.py": {"added": 1, "deleted": 0, "binary": False}},
            added_lines={"src/x.py": ['api_key = "abcdefgh1234"']},
        )
        assert "secrets" in self._classify(secret_facts)
        quoted_secret = _facts(
            files=[_file("src/config.json")],
            paths=["src/config.json"],
            numstat={"src/config.json": {"added": 1, "deleted": 0, "binary": False}},
            added_lines={
                "src/config.json": [
                    '"password": "hunter22"',
                    "'access_token': 'abcdefgh123'",
                ]
            },
        )
        assert "secrets" in self._classify(quoted_secret)
        deletion_facts = _facts(
            files=[_file("src/x.py")],
            paths=["src/x.py"],
            numstat={"src/x.py": {"added": 1, "deleted": 0, "binary": False}},
            added_lines={"src/x.py": ["DELETE FROM users"]},
        )
        assert "data_deletion_or_migration" in self._classify(deletion_facts)

    def test_diff_line_predicates_do_not_match_near_misses(self):
        short_secret = _facts(
            files=[_file("src/x.py")],
            paths=["src/x.py"],
            numstat={"src/x.py": {"added": 3, "deleted": 0, "binary": False}},
            added_lines={
                "src/x.py": [
                    'api_key = "short"',
                    "token = 'abc'",
                    "prefix ghp_ is inert",
                ]
            },
        )
        assert "secrets" not in self._classify(short_secret)
        prose = _facts(
            files=[_file("src/x.py")],
            paths=["src/x.py"],
            numstat={"src/x.py": {"added": 2, "deleted": 0, "binary": False}},
            added_lines={
                "src/x.py": [
                    "we delete rows from the cache",
                    "the truncated table docs cover this",
                ]
            },
        )
        assert "data_deletion_or_migration" not in self._classify(prose)

    def test_lowercase_data_deletion_sql_is_boundary(self):
        for line in (
            "delete from users where id = 1",
            "drop table users",
            "truncate table audit_log",
        ):
            facts = _facts(
                files=[_file("src/x.py")],
                paths=["src/x.py"],
                numstat={"src/x.py": {"added": 1, "deleted": 0, "binary": False}},
                added_lines={"src/x.py": [line]},
            )
            assert "data_deletion_or_migration" in self._classify(facts), line

    def test_root_mcp_json_is_ci_script_judge(self):
        facts = _facts(
            files=[_file(".mcp.json")],
            paths=[".mcp.json"],
            numstat={".mcp.json": {"added": 1, "deleted": 0, "binary": False}},
            added_lines={".mcp.json": ["{}"]},
        )
        assert "ci_scripts_instructions" in self._classify(facts)

    def test_nested_secret_paths_and_unquoted_assignments(self):
        for path, line in (
            ("certs/server.key", "MIIEowIBAAKCAQEA"),
            ("sub/.env", "API_KEY=abcdefgh12345"),
            ("src/config.py", "api_key = abcdefgh1234"),
            ("server.key", "MIIEowIBAAKCAQEA"),
            (".env.local", "SECRET=1"),
        ):
            facts = _facts(
                files=[_file(path)],
                paths=[path],
                numstat={path: {"added": 1, "deleted": 0, "binary": False}},
                added_lines={path: [line]},
            )
            assert "secrets" in self._classify(facts), (path, line)

    def test_line_predicates_skip_test_paths_but_keep_path_globs(self):
        for line in ("f.unlink()", 'fake_api_key="abcdefgh1234"'):
            facts = _facts(
                files=[_file("bench/tests/test_new_feature.py")],
                paths=["bench/tests/test_new_feature.py"],
                numstat={
                    "bench/tests/test_new_feature.py": {
                        "added": 1,
                        "deleted": 0,
                        "binary": False,
                    }
                },
                added_lines={"bench/tests/test_new_feature.py": [line]},
            )
            classes = self._classify(facts)
            assert "data_deletion_or_migration" not in classes, line
            assert "secrets" not in classes, line
        non_test = _facts(
            files=[_file("src/x.py")],
            paths=["src/x.py"],
            numstat={"src/x.py": {"added": 1, "deleted": 0, "binary": False}},
            added_lines={"src/x.py": ['fake_api_key="abcdefgh1234"']},
        )
        assert "secrets" in self._classify(non_test)
        secret_path = _facts(
            files=[_file("tests/.env", status="A", old_mode="000000", new_mode="100644")],
            paths=["tests/.env"],
            numstat={"tests/.env": {"added": 1, "deleted": 0, "binary": False}},
            added_lines={"tests/.env": ["X=1"]},
        )
        assert "secrets" in self._classify(secret_path)

    def test_secret_regex_ignores_env_lookups_and_short_values(self):
        facts = _facts(
            files=[_file("src/config.py")],
            paths=["src/config.py"],
            numstat={"src/config.py": {"added": 3, "deleted": 0, "binary": False}},
            added_lines={
                "src/config.py": [
                    'api_key = os.environ.get("API_KEY")',
                    "password = getpassword()",
                    "api_key = abcdef",
                ]
            },
        )
        assert "secrets" not in self._classify(facts)

    def test_secret_regex_identifier_rhs_and_punctuation_leading_values(self):
        identifier_rhs = _facts(
            files=[_file("src/config.py")],
            paths=["src/config.py"],
            numstat={"src/config.py": {"added": 3, "deleted": 0, "binary": False}},
            added_lines={
                "src/config.py": [
                    'password = get_password_hash("x")',
                    'password_hash = generate_password_hash("x")',
                    "api_key = environment_variable",
                ]
            },
        )
        assert "secrets" not in self._classify(identifier_rhs)
        for line in (
            "api_key = !abcdefgh1234",
            "password = $2b$12$abcdefghijklmnop",
            "api_key = +abc123def456",
            "api_key = .abcdefgh1234",
            "api_key = :abcdefgh1234",
        ):
            punctuation_leading = _facts(
                files=[_file("src/config.py")],
                paths=["src/config.py"],
                numstat={"src/config.py": {"added": 1, "deleted": 0, "binary": False}},
                added_lines={"src/config.py": [line]},
            )
            assert "secrets" in self._classify(punctuation_leading), line

    def test_major_update_detected_and_minor_not(self):
        major_facts = _content_facts(
            "pyproject.toml", 'widget = "1.9.0"\n', 'widget = "2.0.0"\n'
        )
        assert "major_updates" in self._classify(major_facts)
        minor_facts = _content_facts(
            "pyproject.toml", 'widget = "1.9.0"\n', 'widget = "1.10.0"\n'
        )
        assert "major_updates" not in self._classify(minor_facts)

    def test_unparseable_manifest_is_unclassified(self):
        bad_spec = _content_facts(
            "package.json",
            '{"dependencies":{"requests":"1.0.0"}}',
            '{"dependencies":{"requests":"not-a-version"}}',
        )
        assert "unclassified" in self._classify(bad_spec)
        bad_pep508 = _content_facts(
            "pyproject.toml",
            '[project]\ndependencies = ["requests>=1.0.0"]\n',
            '[project]\ndependencies = ["requests>=notaversion"]\n',
        )
        assert "unclassified" in self._classify(bad_pep508)
        garbage = _content_facts(
            "package.json",
            '{"dependencies":{"requests":"1.0.0"}}',
            "not a dependency line",
        )
        assert "unclassified" in self._classify(garbage)

    def test_version_spec_variants_parse_and_detect_major(self):
        for old, new in (
            (">= 1.9.0", ">= 2.0.0"),
            ("=1.9.0", "=2.0.0"),
            ("v1.9.0", "v2.0.0"),
            ("npm:other@^1.9.0", "npm:other@^2.0.0"),
        ):
            facts = _content_facts(
                "package.json",
                '{"dependencies":{"requests":"%s"}}' % old,
                '{"dependencies":{"requests":"%s"}}' % new,
            )
            classes = self._classify(facts)
            assert "major_updates" in classes, (old, new)
            assert "unclassified" not in classes, (old, new)

    def test_scoped_package_json_key_is_parsed(self):
        facts = _content_facts(
            "package.json",
            '{"dependencies":{"@scope/widget":"^1.9.0"}}',
            '{"dependencies":{"@scope/widget":"^2.0.0"}}',
        )
        classes = self._classify(facts)
        assert "major_updates" in classes
        assert "unclassified" not in classes

    def test_toml_dependencies_array_parses(self):
        facts = _content_facts(
            "pyproject.toml",
            'dependencies = ["widget>=1.0.0", "other>=1.0"]\n',
            'dependencies = ["widget>=2.0.0", "other>=1.0"]\n',
        )
        classes = self._classify(facts)
        assert "major_updates" in classes
        assert "unclassified" not in classes

    def test_go_mod_parses_require_and_replace(self):
        facts = _facts(
            files=[_file("go.mod")],
            paths=["go.mod"],
            numstat={"go.mod": {"added": 6, "deleted": 3, "binary": False}},
            added_lines={
                "go.mod": [
                    "module example.com/m",
                    "go 1.22",
                    "require (",
                    "\tgithub.com/foo/bar v2.0.0",
                    ")",
                    "replace github.com/a => github.com/b v2.1.0 // indirect",
                ]
            },
            deleted_lines={
                "go.mod": [
                    "require (",
                    "\tgithub.com/foo/bar v1.5.0",
                    ")",
                ]
            },
        )
        classes = self._classify(facts)
        assert "major_updates" in classes
        assert "unclassified" not in classes

    def test_go_sum_parses_module_version_lines(self):
        facts = _facts(
            files=[_file("go.sum")],
            paths=["go.sum"],
            numstat={"go.sum": {"added": 2, "deleted": 2, "binary": False}},
            added_lines={
                "go.sum": [
                    "github.com/foo/bar v2.0.0 h1:abc=",
                    "github.com/foo/bar v2.0.0/go.mod h1:def=",
                ]
            },
            deleted_lines={
                "go.sum": [
                    "github.com/foo/bar v1.5.0 h1:old=",
                    "github.com/foo/bar v1.5.0/go.mod h1:old2=",
                ]
            },
        )
        classes = self._classify(facts)
        assert "major_updates" in classes
        assert "unclassified" not in classes

    def test_yarn_lock_content_parses(self):
        old = (
            "foo@^1.9.0:\n"
            '  version "1.9.0"\n'
            '  resolved "https://registry.example/foo-1.9.0.tgz"\n'
            "  integrity sha512-old\n"
            "  dependencies:\n"
        )
        new = (
            "foo@^2.0.0:\n"
            '  version "2.0.0"\n'
            '  resolved "https://registry.example/foo-2.0.0.tgz"\n'
            "  integrity sha512-abc\n"
            "  dependencies:\n"
        )
        classes = self._classify(_content_facts("yarn.lock", old, new))
        assert "major_updates" in classes
        assert "unclassified" not in classes

    def test_pnpm_lock_content_parses_version_and_resolution(self):
        old = (
            "lockfileVersion: '5.4'\n"
            "packages:\n"
            "  foo@1.9.0:\n"
            "    version: 1.9.0\n"
            "    resolution: {integrity: sha512-old}\n"
            "    engines: {node: '>=18'}\n"
        )
        new = (
            "lockfileVersion: '5.4'\n"
            "packages:\n"
            "  foo@2.0.0:\n"
            "    version: 2.0.0\n"
            "    resolution: {integrity: sha512-abc}\n"
            "    engines: {node: '>=18'}\n"
        )
        classes = self._classify(_content_facts("pnpm-lock.yaml", old, new))
        assert "major_updates" in classes
        assert "unclassified" not in classes

    def test_structured_manifest_tokens_are_not_unparseable(self):
        old = (
            "[project]\n"
            'name = "demo"\n'
            "dependencies = [\n"
            '    "widget>=1.0.0",\n'
            "]\n"
            'requires-python = ">=3.12"\n'
        )
        new = (
            "[project]\n"
            'name = "demo"\n'
            "dependencies = [\n"
            '    "widget>=2.0.0",\n'
            "]\n"
            'requires-python = ">=3.12"\n'
        )
        classes = self._classify(_content_facts("pyproject.toml", old, new))
        assert "major_updates" in classes
        assert "unclassified" not in classes

    def test_numstat_raw_path_mismatch_fails_closed_as_unclassified(self):
        missing_numstat = _facts(files=[_file("src/a.py")], paths=["src/a.py"], numstat={})
        assert "unclassified" in self._classify(missing_numstat)
        extra_numstat = _facts(
            files=[_file("src/a.py")],
            paths=["src/a.py"],
            numstat={
                "src/a.py": {"added": 1, "deleted": 1, "binary": False},
                "src/b.py": {"added": 1, "deleted": 0, "binary": False},
            },
        )
        assert "unclassified" in self._classify(extra_numstat)

    def test_auto_loaded_config_paths_are_boundary_globals(self):
        for path in (
            "conftest.py",
            "pytest.ini",
            "pytest.toml",
            ".pytest.toml",
            ".pytest.ini",
            "ruff.toml",
            ".ruff.toml",
            "setup.cfg",
            "tox.ini",
            "sitecustomize.py",
            "usercustomize.py",
            "auto.pth",
            "pact-plugin/conftest.py",
            "pact-plugin/tests/conftest.py",
            "pact-plugin/pytest.ini",
            "pact-plugin/pytest.toml",
            "pact-plugin/.pytest.toml",
            "pact-plugin/.pytest.ini",
            "pact-plugin/ruff.toml",
            "pact-plugin/.ruff.toml",
            "pact-plugin/tests/.pytest.ini",
            "pact-plugin/tests/.ruff.toml",
            "pact-plugin/pyproject.toml",
            "pact-plugin/setup.cfg",
            "pact-plugin/tox.ini",
            "pact-plugin/sitecustomize.py",
            "pact-plugin/usercustomize.py",
            "pact-plugin/x.pth",
            "pact-plugin/.mcp.json",
        ):
            facts = _facts(
                files=[_file(path, status="A", old_mode="000000", new_mode="100644")],
                paths=[path],
                numstat={path: {"added": 1, "deleted": 0, "binary": False}},
                added_lines={path: ["x"]},
            )
            assert "ci_scripts_instructions" in self._classify(facts), path
        for path in (
            "bench/tasks/t1/fixture/pyproject.toml",
            "pact-plugin/commands/orchestrate.md",
        ):
            facts = _facts(
                files=[_file(path, status="A", old_mode="000000", new_mode="100644")],
                paths=[path],
                numstat={path: {"added": 1, "deleted": 0, "binary": False}},
                added_lines={path: ["x"]},
            )
            assert "ci_scripts_instructions" not in self._classify(facts), path

    def test_bench_fixture_manifest_is_exempt_from_manifest_parsing(self):
        path = "bench/tasks/t1/fixture/pyproject.toml"
        facts = _facts(
            files=[_file(path)],
            paths=[path],
            numstat={path: {"added": 1, "deleted": 1, "binary": False}},
            added_lines={path: ["not a dependency line"]},
            deleted_lines={path: ["old"]},
        )
        assert "unclassified" not in self._classify(facts)

    def test_fewer_tests_deleted_file_and_shrunk_effective_lines(self):
        deleted = _facts(
            files=[_file("pact-plugin/tests/test_x.py", status="D", old_mode="100644", new_mode="000000")],
            paths=["pact-plugin/tests/test_x.py"],
            numstat={"pact-plugin/tests/test_x.py": {"added": 0, "deleted": 5, "binary": False}},
        )
        assert "fewer_tests" in self._classify(deleted)
        assert "unclassified" not in self._classify(deleted)
        shrunk = _facts(
            files=[_file("pact-plugin/tests/test_x.py")],
            paths=["pact-plugin/tests/test_x.py"],
            numstat={"pact-plugin/tests/test_x.py": {"added": 2, "deleted": 5, "binary": False}},
            added_lines={"pact-plugin/tests/test_x.py": ["def test_b():", "    assert True"]},
            deleted_lines={
                "pact-plugin/tests/test_x.py": [
                    "import os",
                    "# old",
                    "",
                    "def test_a():",
                    "    assert True",
                    "def test_c():",
                    "    assert False",
                ]
            },
        )
        classes = self._classify(shrunk)
        assert "fewer_tests" in classes

    def test_comments_and_imports_do_not_count_as_effective_lines(self):
        facts = _facts(
            files=[_file("pact-plugin/tests/test_x.py")],
            paths=["pact-plugin/tests/test_x.py"],
            numstat={"pact-plugin/tests/test_x.py": {"added": 2, "deleted": 4, "binary": False}},
            added_lines={"pact-plugin/tests/test_x.py": ["# c", "import x"]},
            deleted_lines={"pact-plugin/tests/test_x.py": ["", "# old", "from y import z", "def test_a():"]},
        )
        # 4 deleted lines, 1 effective; 2 added lines, 0 effective -> fewer_tests
        assert "fewer_tests" in self._classify(facts)

    def test_fewer_tests_absent_when_only_comments_and_imports_are_deleted(self):
        # Raw deleted (3) > raw added (2), but the deleted lines are all
        # non-effective and the added lines are effective: not fewer_tests.
        facts = _facts(
            files=[_file("pact-plugin/tests/test_x.py")],
            paths=["pact-plugin/tests/test_x.py"],
            numstat={"pact-plugin/tests/test_x.py": {"added": 2, "deleted": 3, "binary": False}},
            added_lines={
                "pact-plugin/tests/test_x.py": ["def test_new():", "    assert True"]
            },
            deleted_lines={
                "pact-plugin/tests/test_x.py": ["# note", "import os", "# old"]
            },
        )
        assert "fewer_tests" not in self._classify(facts)

    def test_fail_closed_extras(self):
        rename = _facts(
            files=[_file("src/new.py", status="R", renamed=True)],
            paths=["src/new.py"],
            numstat={"src/new.py": {"added": 0, "deleted": 0, "binary": False}},
        )
        assert "unclassified" in self._classify(rename)
        mode = _facts(
            files=[_file("scripts/x.sh", old_mode="100644", new_mode="100755")],
            paths=["scripts/x.sh"],
            numstat={"scripts/x.sh": {"added": 0, "deleted": 0, "binary": False}},
        )
        assert "unclassified" in self._classify(mode)
        symlink = _facts(
            files=[_file("link", status="A", old_mode="000000", new_mode="120000")],
            paths=["link"],
            numstat={"link": {"added": 1, "deleted": 0, "binary": False}},
        )
        assert "unclassified" in self._classify(symlink)
        binary = _facts(
            files=[_file("assets/x.bin", status="A", old_mode="000000", new_mode="100644")],
            paths=["assets/x.bin"],
            numstat={"assets/x.bin": {"added": None, "deleted": None, "binary": True}},
        )
        assert "unclassified" in self._classify(binary)
        deleted_non_test = _facts(
            files=[_file("src/old.py", status="D", old_mode="100644", new_mode="000000")],
            paths=["src/old.py"],
            numstat={"src/old.py": {"added": 0, "deleted": 3, "binary": False}},
        )
        assert "unclassified" in self._classify(deleted_non_test)
        error = _facts(diff_error="git diff failed")
        assert "unclassified" in self._classify(error)

    def test_class_order_is_fixed(self):
        facts = _facts(
            files=[
                _file("CHANGELOG.md"),
                _file(".claude/settings.json"),
            ],
            paths=["CHANGELOG.md", ".claude/settings.json"],
            numstat={
                "CHANGELOG.md": {"added": 2, "deleted": 0, "binary": False},
                ".claude/settings.json": {"added": 1, "deleted": 0, "binary": False},
            },
            added_lines={
                "CHANGELOG.md": ["## v1"],
                ".claude/settings.json": ['api_key = "abcdefgh1234"'],
            },
        )
        classes = self._classify(facts)
        # Literal order, deliberately not alphabetical: permissions, secrets,
        # releases, then the CI-script judge class (.claude/**).
        assert classes == [
            "permissions",
            "secrets",
            "releases",
            "ci_scripts_instructions",
        ]


# ---------------------------------------------------------------------------
# Gate decision matrix
# ---------------------------------------------------------------------------


def _receipt(kind="check", **fields):
    row = {
        "v": 1,
        "event": "receipt",
        "kind": kind,
        "pr": 7,
        "head_sha": "h" * 40,
        "base_sha": "b" * 40,
        "policy_sha": "p" * 40,
        "recorded_at": T0,
        "at": T0,
    }
    row.update(fields)
    return row


class TestGateDecision:
    def _decide(self, ledger, *, applicable=None, facts=None, author="michael-wojcik", policy=None):
        return auto_mode.gate_decision(
            7,
            "h" * 40,
            "b" * 40,
            "p" * 40,
            policy or _policy(),
            ledger,
            applicable if applicable is not None else [{"name": "lint"}],
            facts or _facts(),
            author,
        )

    def _passing_ledger(self):
        return [
            _receipt(kind="check", name="lint", result="pass", exit_code=0, output_digest="d"),
            _receipt(kind="review", verdict="merge-ready", output_digest="r"),
        ]

    def test_allow_with_valid_receipts(self):
        result = self._decide(self._passing_ledger())
        assert result["decision"] == "allow"
        assert result["reasons"] == []
        assert result["merge_ready"] is True

    def test_missing_receipts_deny(self):
        result = self._decide([])
        assert result["decision"] == "deny"
        assert "receipt_missing" in result["reasons"]

    def test_review_only_missing_check_needs_no_receipt(self):
        ledger = [_receipt(kind="review", verdict="merge-ready", output_digest="r")]
        result = self._decide(ledger, applicable=[])
        assert result["decision"] == "allow"

    def test_moved_head(self):
        ledger = self._passing_ledger()
        ledger[0]["head_sha"] = "x" * 40
        result = self._decide(ledger)
        assert "moved_head" in result["reasons"]
        assert "moved_base" not in result["reasons"]

    def test_moved_base(self):
        ledger = self._passing_ledger()
        ledger[1]["base_sha"] = "c" * 40
        result = self._decide(ledger)
        assert "moved_base" in result["reasons"]

    def test_job_recorded_base_mismatch_denies_even_when_receipts_match_live(self):
        ledger = self._passing_ledger() + [
            _job(job_id="j1", item_key="issue:1", pr=7, base_sha="c" * 40)
        ]
        result = self._decide(ledger)
        assert result["decision"] == "deny"
        assert result["reasons"] == ["moved_base"]

    def test_job_recorded_base_matching_live_and_receipts_allows(self):
        ledger = self._passing_ledger() + [
            _job(job_id="j1", item_key="issue:1", pr=7, base_sha="b" * 40)
        ]
        assert self._decide(ledger)["decision"] == "allow"

    def test_receipt_base_must_match_live_base_with_recorded_job_base(self):
        # gate_decision's receipt-vs-recorded clause was redundant: a recorded
        # base different from live already adds moved_base, and when they match
        # receipt-vs-recorded is the same test as receipt-vs-live.
        check_mismatch = self._passing_ledger()
        check_mismatch[0]["base_sha"] = "c" * 40
        check_mismatch.append(
            _job(job_id="j1", item_key="issue:1", pr=7, base_sha="b" * 40)
        )
        assert self._decide(check_mismatch)["reasons"] == ["moved_base"]
        review_mismatch = self._passing_ledger()
        review_mismatch[1]["base_sha"] = "c" * 40
        review_mismatch.append(
            _job(job_id="j1", item_key="issue:1", pr=7, base_sha="b" * 40)
        )
        assert self._decide(review_mismatch)["reasons"] == ["moved_base"]

    def test_pr_jobs_without_valid_base_deny_missing_recorded_base(self):
        for bad_job in (
            _job(job_id="j1", item_key="issue:1", pr=7, stage="planned"),
            _job(
                job_id="j1",
                item_key="issue:1",
                pr=7,
                stage="planned",
                base_sha="not-a-sha",
            ),
            _job(job_id="j1", item_key="issue:1", pr=7, stage="reviewed", base_sha=""),
        ):
            ledger = self._passing_ledger() + [bad_job]
            result = self._decide(ledger)
            assert result["decision"] == "deny"
            assert result["reasons"] == ["missing_recorded_base"]

    def test_reviewed_base_wins_over_other_jobs_and_unbased_later_job(self):
        for other_base in (None, "c" * 40):
            ledger = self._passing_ledger() + [
                _job(
                    job_id="j1",
                    item_key="issue:1",
                    pr=7,
                    stage="reviewed",
                    base_sha="b" * 40,
                ),
                _job(
                    job_id="j2",
                    item_key="issue:2",
                    pr=7,
                    stage="planned",
                    base_sha=other_base,
                ),
            ]
            assert self._decide(ledger)["reasons"] == []

    def test_conflicting_pr_job_bases_deny_missing_recorded_base(self):
        for first, second in (
            (
                _job(
                    job_id="j1",
                    item_key="issue:1",
                    pr=7,
                    stage="planned",
                    base_sha="b" * 40,
                ),
                _job(
                    job_id="j2",
                    item_key="issue:2",
                    pr=7,
                    stage="planned",
                    base_sha="c" * 40,
                ),
            ),
            (
                _job(
                    job_id="j1",
                    item_key="issue:1",
                    pr=7,
                    stage="reviewed",
                    base_sha="b" * 40,
                ),
                _job(
                    job_id="j2",
                    item_key="issue:2",
                    pr=7,
                    stage="reviewed",
                    base_sha="c" * 40,
                ),
            ),
        ):
            ledger = self._passing_ledger() + [first, second]
            result = self._decide(ledger)
            assert result["decision"] == "deny"
            assert result["reasons"] == ["missing_recorded_base"]

    def test_pr_base_uses_latest_job_row_not_historical_snapshots(self):
        ledger = self._passing_ledger() + [
            _job(
                job_id="j1",
                item_key="issue:1",
                pr=7,
                stage="planned",
                base_sha="c" * 40,
            ),
            _job(
                job_id="j1",
                item_key="issue:1",
                pr=7,
                stage="reviewed",
                base_sha="b" * 40,
            ),
        ]
        assert self._decide(ledger)["reasons"] == []
        stale = self._passing_ledger() + [
            _job(
                job_id="j1",
                item_key="issue:1",
                pr=7,
                stage="reviewed",
                base_sha="b" * 40,
            ),
            _job(
                job_id="j1",
                item_key="issue:1",
                pr=7,
                stage="planned",
                base_sha=None,
            ),
        ]
        assert self._decide(stale)["reasons"] == ["missing_recorded_base"]

    def test_closed_job_base_does_not_conflict_with_open_reviewed_job(self):
        ledger = self._passing_ledger() + [
            _job(
                job_id="j1",
                item_key="issue:1",
                pr=7,
                stage="reviewed",
                base_sha="c" * 40,
            ),
            _row("job-end", job_id="j1", outcome="merge-ready"),
            _job(
                job_id="j2",
                item_key="pr:7",
                pr=7,
                stage="reviewed",
                base_sha="b" * 40,
            ),
        ]
        assert self._decide(ledger)["reasons"] == []

    def test_closed_job_base_enforced_when_no_open_job(self):
        ledger = self._passing_ledger() + [
            _job(
                job_id="j1",
                item_key="issue:1",
                pr=7,
                stage="reviewed",
                base_sha="c" * 40,
            ),
            _row("job-end", job_id="j1", outcome="merge-ready"),
        ]
        assert self._decide(ledger)["reasons"] == ["moved_base"]

    def test_moved_both_and_policy_changed(self):
        ledger = self._passing_ledger()
        ledger[0]["head_sha"] = "x" * 40
        ledger[0]["policy_sha"] = "q" * 40
        ledger[1]["base_sha"] = "c" * 40
        result = self._decide(ledger)
        assert result["reasons"] == ["moved_head", "moved_base", "policy_changed"]

    def test_check_failed_and_review_not_merge_ready(self):
        ledger = [
            _receipt(kind="check", name="lint", result="fail", exit_code=1, output_digest="d"),
            _receipt(kind="review", verdict="changes-requested", output_digest="r"),
        ]
        result = self._decide(ledger)
        assert result["reasons"] == ["check_failed", "review_not_merge_ready"]

    def test_missing_or_unknown_check_result_denies_as_check_failed(self):
        for result_value in (None, "unknown"):
            ledger = self._passing_ledger()
            if result_value is None:
                ledger[0].pop("result")
            else:
                ledger[0]["result"] = result_value
            result = self._decide(ledger)
            assert result["decision"] == "deny", result_value
            assert result["reasons"] == ["check_failed"], result_value

    def test_boundary_denies_with_passing_receipts(self):
        facts = _facts(
            files=[_file("CHANGELOG.md")],
            paths=["CHANGELOG.md"],
            numstat={"CHANGELOG.md": {"added": 1, "deleted": 0, "binary": False}},
        )
        result = self._decide(self._passing_ledger(), facts=facts)
        assert result["decision"] == "deny"
        assert "boundary:releases" in result["reasons"]

    def test_untrusted_author_denies(self):
        result = self._decide(self._passing_ledger(), author="stranger")
        assert "untrusted_author" in result["reasons"]

    def test_reason_order_is_fixed(self):
        ledger = [
            _receipt(kind="check", name="lint", result="fail", exit_code=1, output_digest="d", head_sha="x" * 40),
            _receipt(kind="review", verdict="changes-requested", output_digest="r", head_sha="x" * 40),
        ]
        facts = _facts(
            files=[_file("CHANGELOG.md")],
            paths=["CHANGELOG.md"],
            numstat={"CHANGELOG.md": {"added": 1, "deleted": 0, "binary": False}},
        )
        reasons = self._decide(ledger, facts=facts)["reasons"]
        assert reasons[0] == "moved_head"
        assert reasons[-1] == "boundary:releases"


class TestPrBaseResolver:
    def test_open_jobs_take_precedence_over_closed_history(self):
        old_base, new_base = "c" * 40, "b" * 40
        closed = [
            _job(
                job_id="j1",
                item_key="issue:1",
                pr=7,
                stage="reviewed",
                base_sha=old_base,
            ),
            _row("job-end", job_id="j1", outcome="merge-ready"),
        ]
        open_reviewed = _job(
            job_id="j2",
            item_key="pr:7",
            pr=7,
            stage="reviewed",
            base_sha=new_base,
        )
        assert auto_mode._resolve_pr_base(closed + [open_reviewed], 7) == (
            new_base,
            None,
        )
        open_planned = _job(
            job_id="j2",
            item_key="pr:7",
            pr=7,
            stage="planned",
            base_sha=new_base,
        )
        assert auto_mode._resolve_pr_base(closed + [open_planned], 7) == (
            new_base,
            None,
        )
        open_unbased = _job(
            job_id="j2",
            item_key="pr:7",
            pr=7,
            stage="reviewed",
            base_sha=None,
        )
        assert auto_mode._resolve_pr_base(closed + [open_unbased], 7) == (
            None,
            "missing_recorded_base",
        )

    def test_no_open_job_uses_most_recent_closed_job(self):
        old_base, new_base = "c" * 40, "b" * 40
        one_closed = [
            _job(
                job_id="j1",
                item_key="issue:1",
                pr=7,
                stage="reviewed",
                base_sha=old_base,
            ),
            _row("job-end", job_id="j1", outcome="merge-ready"),
        ]
        assert auto_mode._resolve_pr_base(one_closed, 7) == (old_base, None)
        two_closed = one_closed + [
            _job(
                job_id="j2",
                item_key="pr:7",
                pr=7,
                stage="reviewed",
                base_sha=new_base,
            ),
            _row("job-end", job_id="j2", outcome="merge-ready"),
        ]
        assert auto_mode._resolve_pr_base(two_closed, 7) == (new_base, None)
        latest_unbased = one_closed + [
            _job(
                job_id="j2",
                item_key="pr:7",
                pr=7,
                stage="planned",
                base_sha=None,
            ),
            _row("job-end", job_id="j2", outcome="merge-ready"),
        ]
        assert auto_mode._resolve_pr_base(latest_unbased, 7) == (
            None,
            "missing_recorded_base",
        )
        assert auto_mode._resolve_pr_base([], 7) == (None, None)

    def test_open_reviewed_preference_and_conflicts(self):
        base_b, base_c = "b" * 40, "c" * 40
        assert auto_mode._resolve_pr_base(
            [
                _job(
                    job_id="j1",
                    item_key="issue:1",
                    pr=7,
                    stage="reviewed",
                    base_sha=base_b,
                ),
                _job(
                    job_id="j2",
                    item_key="issue:2",
                    pr=7,
                    stage="planned",
                    base_sha=base_c,
                ),
            ],
            7,
        ) == (base_b, None)
        assert auto_mode._resolve_pr_base(
            [
                _job(
                    job_id="j1",
                    item_key="issue:1",
                    pr=7,
                    stage="planned",
                    base_sha=base_b,
                ),
                _job(
                    job_id="j2",
                    item_key="issue:2",
                    pr=7,
                    stage="planned",
                    base_sha=base_c,
                ),
            ],
            7,
        ) == (None, "missing_recorded_base")
        assert auto_mode._resolve_pr_base(
            [
                _job(
                    job_id="j1",
                    item_key="issue:1",
                    pr=7,
                    stage="reviewed",
                    base_sha=base_b,
                ),
                _job(
                    job_id="j2",
                    item_key="issue:2",
                    pr=7,
                    stage="reviewed",
                    base_sha=base_c,
                ),
            ],
            7,
        ) == (None, "missing_recorded_base")

    def test_open_reviewed_without_valid_base_mixed_edge(self):
        base_b, base_c = "b" * 40, "c" * 40
        reviewed_unbased = _job(
            job_id="j1",
            item_key="issue:1",
            pr=7,
            stage="reviewed",
            base_sha=None,
        )
        reviewed_invalid = _job(
            job_id="j4",
            item_key="issue:4",
            pr=7,
            stage="reviewed",
            base_sha="not-a-40-hex-sha",
        )
        planned_based = _job(
            job_id="j2",
            item_key="issue:2",
            pr=7,
            stage="planned",
            base_sha=base_b,
        )
        reviewed_based = _job(
            job_id="j3",
            item_key="issue:3",
            pr=7,
            stage="reviewed",
            base_sha=base_c,
        )
        for reviewed in (reviewed_unbased, reviewed_invalid):
            assert auto_mode._resolve_pr_base(
                [reviewed, planned_based], 7
            ) == (base_b, None)
            assert auto_mode._resolve_pr_base(
                [
                    reviewed,
                    planned_based,
                    _job(
                        job_id="j5",
                        item_key="issue:5",
                        pr=7,
                        stage="planned",
                        base_sha=base_c,
                    ),
                ],
                7,
            ) == (None, "missing_recorded_base")
        assert auto_mode._resolve_pr_base(
            [reviewed_based, planned_based], 7
        ) == (base_c, None)


# ---------------------------------------------------------------------------
# Digest rendering
# ---------------------------------------------------------------------------


class TestRenderDigest:
    def test_digest_sections(self):
        data = {
            "generated_at": T0,
            "policy_sha": "a" * 40,
            "policy_tip": "b" * 40,
            "merge_ready": [
                {"pr": 5, "item_key": "issue:1", "title": "Fix", "url": "https://x/pull/5"}
            ],
            "parked_for_other": [
                {"item_key": "issue:2", "needs": "owner", "reason": "boundary:secrets", "tried": "read the diff", "recommendation": "review"}
            ],
            "in_flight": [{"job_id": "j1", "item_key": "issue:3", "motion": "bugs", "stage": "implemented"}],
            "main_health": {"state": "red", "tip": "c" * 40, "failing_checks": ["ci"]},
        }
        text = auto_mode.render_digest(data)
        assert "Merge-ready" in text and "PR #5" in text and "https://x/pull/5" in text
        assert "Parked for another need" in text and "boundary:secrets" in text
        assert "tried: read the diff" in text
        assert "In flight" in text and "issue:3" in text
        assert "Main health" in text and "state: red" in text and "ci" in text
        assert "None." not in text

    def test_digest_empty_lists_render_none(self):
        data = {
            "generated_at": T0,
            "policy_sha": "a" * 40,
            "policy_tip": "b" * 40,
            "merge_ready": [],
            "parked_for_other": [],
            "in_flight": [],
            "main_health": {"state": "green", "tip": "c" * 40, "failing_checks": []},
        }
        text = auto_mode.render_digest(data)
        assert text.count("- None.") == 3
        assert "state: green" in text

    def test_digest_reports_stale_merge_ready_with_gated_shas(self):
        data = {
            "generated_at": T0,
            "policy_sha": "a" * 40,
            "policy_tip": "b" * 40,
            "merge_ready": [],
            "stale_merge_ready": [
                {
                    "pr": 6,
                    "item_key": "issue:2",
                    "title": "Fix",
                    "reasons": ["moved_head"],
                    "gated_head_sha": "h" * 40,
                    "gated_base_sha": "g" * 40,
                    "gated_policy_sha": "p" * 40,
                }
            ],
            "parked_for_other": [],
            "in_flight": [],
            "main_health": {"state": "green", "tip": "c" * 40, "failing_checks": []},
        }
        text = auto_mode.render_digest(data)
        assert "STALE PR #6" in text
        assert "re-gate needed" in text
        assert "h" * 40 in text and "moved_head" in text

    def test_digest_collapses_newlines_and_unicode_separators_in_titles(self):
        data = {
            "generated_at": T0,
            "policy_sha": "a" * 40,
            "policy_tip": "b" * 40,
            "merge_ready": [
                {
                    "pr": 5,
                    "item_key": "issue:1",
                    "title": (
                        "Fix\n- PR #99: injected\r\n"
                        "line\u2028sep\u2029next\u0085end"
                    ),
                    "url": "https://x/pull/5",
                }
            ],
            "stale_merge_ready": [
                {
                    "pr": 6,
                    "item_key": "issue:2",
                    "title": (
                        "Stale\t- PR #98: spoof\n"
                        "- PR #97: spoof\u2028tail"
                    ),
                    "reasons": ["moved_head"],
                    "gated_head_sha": "h" * 40,
                    "gated_base_sha": "g" * 40,
                    "gated_policy_sha": "p" * 40,
                }
            ],
            "parked_for_other": [],
            "in_flight": [],
            "main_health": {
                "state": "green",
                "tip": "c" * 40,
                "failing_checks": [],
            },
        }
        text = auto_mode.render_digest(data)
        assert (
            "- PR #5: Fix - PR #99: injected line sep next end"
            in text
        )
        assert (
            "- STALE PR #6: Stale - PR #98: spoof - PR #97: spoof tail"
            in text
        )
        for char in ("\r", "\u2028", "\u2029", "\u0085"):
            assert char not in text
        lines = text.splitlines()
        assert not any(
            line.startswith(("- PR #99:", "- PR #98:", "- PR #97:"))
            for line in lines
        )


# ---------------------------------------------------------------------------
# R17 resume precedence and motion-classifier edges
# ---------------------------------------------------------------------------


class TestResumePrecedence:
    def test_resume_beats_cap_reached_at_zero_cap(self):
        policy = _policy(motions=["bugs"], open_pr_cap=0)
        issues = [{"number": 1, "title": "bug", "labels": ["bug"]}]
        ledger = [_job(job_id="j1", item_key="issue:4", stage="implemented")]
        result = auto_mode.select_next(
            policy, _main_health(), "tip1", issues, [], [], {}, ledger
        )
        assert result["action"] == "resume"
        assert result["reason"] is None
        assert result["job"]["job_id"] == "j1"

    def test_resume_beats_cap_reached_with_owned_open_pr_and_unfinished_job(self):
        policy = _policy(motions=["bugs"], open_pr_cap=1)
        prs = [{"number": 5, "author": "michael-wojcik"}]
        ledger = [
            _job(job_id="j0", item_key="pr:5", pr=5),
            _row("job-end", job_id="j0", outcome="merge-ready"),
            _job(job_id="j1", item_key="issue:4", stage="planned"),
        ]
        result = auto_mode.select_next(
            policy, _main_health(), "tip1", [], prs, [], {}, ledger
        )
        assert result["action"] == "resume"
        assert result["job"]["job_id"] == "j1"
        assert result["cap"]["open_auto_owned"] == 1
        assert result["cap"]["unfinished_jobs"] == 1

    def test_oldest_open_job_resumes_first(self):
        policy = _policy(motions=["bugs"])
        ledger = [
            _job(job_id="j-old", item_key="issue:2", stage="planned"),
            _job(job_id="j-new", item_key="issue:1", stage="implemented"),
        ]
        result = auto_mode.select_next(
            policy, _main_health(), "tip1", [], [], [], {}, ledger
        )
        assert result["action"] == "resume"
        assert result["job"]["job_id"] == "j-old"


class TestClassifyMotionEdges:
    def test_pr_files_rule_requires_a_nonempty_all_dependency_file_list(self):
        policy = _policy()
        base = {"kind": "pr", "author": "michael-wojcik", "owned": False}
        assert auto_mode.classify_motion(
            dict(base, files=["pyproject.toml", "src/app.py"]), policy
        ) == ["backlog"]
        assert auto_mode.classify_motion(dict(base, files=None), policy) == ["backlog"]
        assert auto_mode.classify_motion(dict(base, files=[]), policy) == ["backlog"]
        assert auto_mode.classify_motion(
            dict(base, files=["src/app.py"]), policy
        ) == ["backlog"]

    def test_renovate_and_dependabot_are_stack_when_trusted(self):
        for bot in ("dependabot[bot]", "renovate[bot]"):
            policy = _policy(trusted_authors=[bot])
            matches = auto_mode.classify_motion(
                {"kind": "pr", "author": bot, "owned": False, "files": ["src/app.py"]},
                policy,
            )
            assert matches == ["stack"], bot

    def test_owned_or_untrusted_pr_never_matches_backlog_or_stack(self):
        policy = _policy()
        for extra in (
            {"author": "michael-wojcik", "owned": True},
            {"author": "stranger", "owned": False},
        ):
            assert auto_mode.classify_motion(
                {"kind": "pr", "files": ["src/app.py"], **extra}, policy
            ) == []


# ---------------------------------------------------------------------------
# Structural diff / numstat parsing hardening matrix
# ---------------------------------------------------------------------------


class TestParserHardeningMatrix:
    def test_no_newline_marker_and_omitted_counts(self):
        diff = (
            "diff --git a/src/a.py b/src/a.py\n"
            "index 1111111..2222222 100644\n"
            "--- a/src/a.py\n"
            "+++ b/src/a.py\n"
            "@@ -1 +1 @@\n"
            "-old\n"
            "\\ No newline at end of file\n"
            "+new\n"
            "\\ No newline at end of file\n"
        )
        added, deleted = auto_mode.parse_diff_lines(diff)
        assert added == {"src/a.py": ["new"]}
        assert deleted == {"src/a.py": ["old"]}

    def test_zero_count_and_deletion_only_hunks(self):
        new_file = (
            "diff --git a/src/new.py b/src/new.py\n"
            "new file mode 100644\n"
            "--- /dev/null\n"
            "+++ b/src/new.py\n"
            "@@ -0,0 +1,2 @@\n"
            "+one\n"
            "+two\n"
        )
        added, deleted = auto_mode.parse_diff_lines(new_file)
        assert added == {"src/new.py": ["one", "two"]}
        assert deleted == {"src/new.py": []}
        gone_file = (
            "diff --git a/src/gone.py b/src/gone.py\n"
            "deleted file mode 100644\n"
            "--- a/src/gone.py\n"
            "+++ /dev/null\n"
            "@@ -1,2 +0,0 @@\n"
            "-one\n"
            "-two\n"
        )
        added, deleted = auto_mode.parse_diff_lines(gone_file)
        assert added == {"src/gone.py": []}
        assert deleted == {"src/gone.py": ["one", "two"]}

    def test_multi_file_diff_splits_each_file_and_keeps_added_headers_as_content(self):
        diff = (
            "diff --git a/src/a.py b/src/a.py\n"
            "--- a/src/a.py\n"
            "+++ b/src/a.py\n"
            "@@ -0,0 +1,2 @@\n"
            "+++ /dev/null\n"
            "+tail\n"
            "diff --git a/src/b.py b/src/b.py\n"
            "--- a/src/b.py\n"
            "+++ b/src/b.py\n"
            "@@ -1 +1 @@\n"
            "-old\n"
            "+new\n"
        )
        added, deleted = auto_mode.parse_diff_lines(diff)
        assert added == {"src/a.py": ["++ /dev/null", "tail"], "src/b.py": ["new"]}
        assert deleted == {"src/a.py": [], "src/b.py": ["old"]}

    def test_unexpected_line_after_completed_hunk_raises(self):
        diff = (
            "diff --git a/src/a.py b/src/a.py\n"
            "--- a/src/a.py\n"
            "+++ b/src/a.py\n"
            "@@ -0,0 +1,1 @@\n"
            "+one\n"
            "+extra\n"
        )
        with pytest.raises(auto_mode.DiffParseError):
            auto_mode.parse_diff_lines(diff)

    def test_quoted_path_escape_decoding_and_refusals(self):
        assert auto_mode._unquote_c_path(r'"a\tb\"c\\d"') == 'a\tb"c\\d'
        assert auto_mode._unquote_c_path(r'"p\303\244th.py"') == "p\u00e4th.py"
        for bad in (r'"a\q"', r'"a\12"', r'"a\377"', '"abc', r'"abc\"'):
            with pytest.raises(auto_mode.DiffParseError):
                auto_mode._unquote_c_path(bad)

    def test_header_path_requires_prefix_and_nonempty_name(self):
        assert auto_mode._header_path("--- /dev/null", "a/") is None
        with pytest.raises(auto_mode.DiffParseError):
            auto_mode._header_path("--- b/x.py", "a/")
        with pytest.raises(auto_mode.DiffParseError):
            auto_mode._header_path("--- a/", "a/")

    def test_numstat_malformed_records_raise(self):
        for bad in ("x", "1\t2\t", "a\tb\tpath"):
            with pytest.raises(ValueError):
                auto_mode.parse_numstat(bad)

    def test_header_path_strips_git_trailing_tab_for_spaced_paths(self):
        assert auto_mode._header_path("--- a/my test.py\t", "a/") == "my test.py"
        assert auto_mode._header_path("+++ b/my test.py\t", "b/") == "my test.py"
        assert (
            auto_mode._header_path('--- "a/a \\"b c.txt"\t', "a/") == 'a "b c.txt'
        )

    def test_spaced_path_diff_lines_keys_match_repo_paths(self):
        diff = (
            "diff --git a/tests/my test.py b/tests/my test.py\n"
            "--- a/tests/my test.py\t\n"
            "+++ b/tests/my test.py\t\n"
            "@@ -1,4 +1,1 @@\n"
            "-def test_a():\n"
            "-    assert 1\n"
            "-    assert 2\n"
            "-    assert 3\n"
            "+def test_a():\n"
        )
        added, deleted = auto_mode.parse_diff_lines(diff)
        assert added == {"tests/my test.py": ["def test_a():"]}
        assert deleted == {"tests/my test.py": ["def test_a():", "    assert 1", "    assert 2", "    assert 3"]}
        facts = _facts(
            files=[_file("tests/my test.py")],
            paths=["tests/my test.py"],
            numstat={"tests/my test.py": {"added": 1, "deleted": 4, "binary": False}},
            added_lines=added,
            deleted_lines=deleted,
        )
        classes = auto_mode.classify_boundary(facts, _policy())
        assert "fewer_tests" in classes
        assert "unclassified" not in classes

    def test_quoted_spaced_path_header_is_unquoted(self):
        diff = (
            'diff --git "a/tests/q \\"uote\\" name.py" "b/tests/q \\"uote\\" name.py"\n'
            '--- "a/tests/q \\"uote\\" name.py"\t\n'
            '+++ "b/tests/q \\"uote\\" name.py"\t\n'
            "@@ -1,2 +1,1 @@\n-a\n-b\n+c\n"
        )
        added, deleted = auto_mode.parse_diff_lines(diff)
        path = 'tests/q "uote" name.py'
        assert added == {path: ["c"]}
        assert deleted == {path: ["a", "b"]}

    def test_multiple_merge_bases_fail_closed_without_diffing(self, tmp_path):
        facts = auto_mode._collect_diff_facts(
            tmp_path, ["a" * 40, "b" * 40], "c" * 40
        )
        assert facts["files"] == []
        assert "2 merge bases" in facts["diff_error"]
        classes = auto_mode.classify_boundary(facts, _policy())
        assert classes == ["unclassified"]


# ---------------------------------------------------------------------------
# Boundary classifier hardening matrix and gate ordering
# ---------------------------------------------------------------------------


class TestBoundaryHardeningMatrix:
    def _classify(self, facts, policy=None):
        return auto_mode.classify_boundary(facts, policy or _policy())

    def test_top_level_module_and_venv_paths_are_boundary(self):
        for path in ("pact-plugin/pytest.py", "pact-plugin/pytest/__init__.py", ".venv/bin/python"):
            facts = _facts(
                files=[_file(path)],
                paths=[path],
                numstat={path: {"added": 1, "deleted": 0, "binary": False}},
                added_lines={path: ["x"]},
            )
            assert "ci_scripts_instructions" in self._classify(facts), path

    def test_root_level_python_and_config_inputs_are_boundary(self):
        for path in (
            "pytest.py",
            "setup.py",
            "pkg/__init__.py",
            "tests/conftest.py",
            "pyrightconfig.json",
        ):
            facts = _facts(
                files=[_file(path, status="A", old_mode="000000", new_mode="100644")],
                paths=[path],
                numstat={path: {"added": 1, "deleted": 0, "binary": False}},
                added_lines={path: ["x"]},
            )
            assert "ci_scripts_instructions" in self._classify(facts), path
        for path in (
            "src/helper.py",
            "pkg/mod.py",
            "tests/helper.py",
            "tools/pyrightconfig.json",
        ):
            facts = _facts(
                files=[_file(path, status="A", old_mode="000000", new_mode="100644")],
                paths=[path],
                numstat={path: {"added": 1, "deleted": 0, "binary": False}},
                added_lines={path: ["x"]},
            )
            assert "ci_scripts_instructions" not in self._classify(facts), path

    def test_round14_nested_conftest_pytest_and_bounded_package_inits(self):
        for path in (
            "tests/unit/conftest.py",
            "tests/unit/pytest.py",
            "tests/unit/__init__.py",
            "pact-plugin/hooks/shared/__init__.py",
        ):
            facts = _facts(
                files=[_file(path, status="A", old_mode="000000", new_mode="100644")],
                paths=[path],
                numstat={path: {"added": 1, "deleted": 0, "binary": False}},
                added_lines={path: ["x"]},
            )
            assert "ci_scripts_instructions" in self._classify(facts), path
        # R15-J: conftest/pytest globs are scoped to root and tests/** so
        # source, docs and bench fixture copies are not over-classified.
        # Documented limit: an arbitrary nested source package init is not
        # classified either; a repo-wide **/__init__.py would flag every
        # package init as boundary. Root */__init__.py and
        # pact-plugin/**/__init__.py cover the trees checks execute in;
        # tests/**/__init__.py covers pytest test packages.
        for path in (
            "sub/conftest.py",
            "sub/pytest.py",
            "src/foo/pytest.py",
            "docs/conftest.py",
            "bench/tasks/x/fixture/conftest.py",
            "bench/tasks/x/fixture/pytest.py",
            "src/pkg/__init__.py",
            "src/helper.py",
            "pkg/mod.py",
            "tests/helper.py",
        ):
            facts = _facts(
                files=[_file(path, status="A", old_mode="000000", new_mode="100644")],
                paths=[path],
                numstat={path: {"added": 1, "deleted": 0, "binary": False}},
                added_lines={path: ["x"]},
            )
            assert "ci_scripts_instructions" not in self._classify(facts), path

    def test_round16_bench_harness_conftests_and_gitattributes_boundary(self):
        for path in (
            "bench/tasks/conftest.py",
            "bench/tests/conftest.py",
            "bench/tests/unit/conftest.py",
            "bench/tasks/job-queue-retries/hidden_tests/conftest.py",
            "bench/tasks/notes-api-crud/hidden_tests/conftest.py",
            "bench/tasks/oauth-pkce-flow/hidden_tests/conftest.py",
            "bench/tasks/x/hidden_tests/nested/conftest.py",
            "bench/tasks/pytest.py",
            "bench/tests/pytest.py",
            "bench/tasks/x/hidden_tests/pytest.py",
            ".gitattributes",
            "sub/.gitattributes",
        ):
            facts = _facts(
                files=[_file(path, status="A", old_mode="000000", new_mode="100644")],
                paths=[path],
                numstat={path: {"added": 1, "deleted": 0, "binary": False}},
                added_lines={path: ["x"]},
            )
            assert "ci_scripts_instructions" in self._classify(facts), path
        for path in (
            "bench/tasks/discount-strategy-refactor/fixture/conftest.py",
            "bench/tasks/jwt-auth/fixture/conftest.py",
            "bench/tasks/notes-api-crud/fixture/tests/conftest.py",
            "bench/tasks/oauth-pkce-flow/fixture/conftest.py",
            "bench/tasks/x/fixture/conftest.py",
            "bench/tasks/x/fixture/pytest.py",
        ):
            facts = _facts(
                files=[_file(path, status="A", old_mode="000000", new_mode="100644")],
                paths=[path],
                numstat={path: {"added": 1, "deleted": 0, "binary": False}},
                added_lines={path: ["x"]},
            )
            assert "ci_scripts_instructions" not in self._classify(facts), path

    def test_round17_ignore_files_boundary_and_hide_scenario(self):
        for path in (
            ".gitignore",
            "sub/.gitignore",
            "deep/sub/.gitignore",
            "pact-plugin/.gitignore",
            ".ignore",
            "sub/.ignore",
            "deep/sub/.ignore",
        ):
            facts = _facts(
                files=[_file(path, status="A", old_mode="000000", new_mode="100644")],
                paths=[path],
                numstat={path: {"added": 1, "deleted": 0, "binary": False}},
                added_lines={path: ["x"]},
            )
            assert "ci_scripts_instructions" in self._classify(facts), path
        hide = _facts(
            files=[
                _file(".gitignore", status="A", old_mode="000000", new_mode="100644"),
                _file(
                    "pact-plugin/tools/bad.py",
                    status="A",
                    old_mode="000000",
                    new_mode="100644",
                ),
            ],
            paths=[".gitignore", "pact-plugin/tools/bad.py"],
            numstat={
                ".gitignore": {"added": 1, "deleted": 0, "binary": False},
                "pact-plugin/tools/bad.py": {"added": 1, "deleted": 0, "binary": False},
            },
            added_lines={
                ".gitignore": ["pact-plugin/tools/bad.py"],
                "pact-plugin/tools/bad.py": ["x = 1"],
            },
        )
        assert "ci_scripts_instructions" in self._classify(hide)
        control = _facts(
            files=[
                _file(
                    "pact-plugin/tools/bad.py",
                    status="A",
                    old_mode="000000",
                    new_mode="100644",
                )
            ],
            paths=["pact-plugin/tools/bad.py"],
            numstat={
                "pact-plugin/tools/bad.py": {"added": 1, "deleted": 0, "binary": False}
            },
            added_lines={"pact-plugin/tools/bad.py": ["x = 1"]},
        )
        assert self._classify(control) == []
        for path in (
            "bench/tasks/x/fixture/conftest.py",
            "bench/tasks/x/fixture/pytest.py",
            "src/helper.py",
            "README.md",
        ):
            facts = _facts(
                files=[_file(path, status="A", old_mode="000000", new_mode="100644")],
                paths=[path],
                numstat={path: {"added": 1, "deleted": 0, "binary": False}},
                added_lines={path: ["x"]},
            )
            assert "ci_scripts_instructions" not in self._classify(facts), path

    def test_round18_exact_venv_boundary(self):
        for path in (".venv", "sub/.venv", "deep/sub/.venv", "pact-plugin/.venv"):
            facts = _facts(
                files=[_file(path, status="A", old_mode="000000", new_mode="100644")],
                paths=[path],
                numstat={path: {"added": 1, "deleted": 0, "binary": False}},
                added_lines={path: ["x"]},
            )
            assert "ci_scripts_instructions" in self._classify(facts), path
        for path in (".venv-notes.txt", "src/venv.py", "src/.venv/readme"):
            facts = _facts(
                files=[_file(path, status="A", old_mode="000000", new_mode="100644")],
                paths=[path],
                numstat={path: {"added": 1, "deleted": 0, "binary": False}},
                added_lines={path: ["x"]},
            )
            assert "ci_scripts_instructions" not in self._classify(facts), path

    def test_added_or_deleted_key_drift_fails_closed_as_unclassified(self):
        drifted = _facts(
            files=[_file("tests/my test.py")],
            paths=["tests/my test.py"],
            numstat={"tests/my test.py": {"added": 1, "deleted": 2, "binary": False}},
            added_lines={"tests/my test.py\t": ["x"]},
            deleted_lines={"tests/my test.py\t": ["a", "b"]},
        )
        assert "unclassified" in self._classify(drifted)

    def test_path_with_control_characters_fails_closed_as_unclassified(self):
        for path in ("pact-plugin/hooks/a\nb.py", "pact-plugin/hooks/a\tb.py"):
            facts = _facts(
                files=[_file(path)],
                paths=[path],
                numstat={path: {"added": 1, "deleted": 0, "binary": False}},
                added_lines={path: ["x"]},
            )
            classes = self._classify(facts)
            assert "unclassified" in classes, path
            assert "ci_scripts_instructions" in classes, path

    def test_submodule_mode_fails_closed_as_unclassified(self):
        path = "vendor/sub"
        facts = _facts(
            files=[_file(path, status="M", old_mode="160000", new_mode="160000")],
            paths=[path],
            numstat={path: {"added": 1, "deleted": 1, "binary": False}},
        )
        assert "unclassified" in self._classify(facts)

    def test_empty_judges_list_cannot_disable_builtin_boundaries(self):
        policy = _policy(judges=[], boundary_extra_paths=[])
        builtin = _facts(
            files=[
                _file(
                    ".claude/settings.json",
                    status="A",
                    old_mode="000000",
                    new_mode="100644",
                )
            ],
            paths=[".claude/settings.json"],
            numstat={
                ".claude/settings.json": {"added": 1, "deleted": 0, "binary": False}
            },
            added_lines={".claude/settings.json": ["{}"]},
        )
        classes = self._classify(builtin, policy)
        assert "permissions" in classes
        assert "ci_scripts_instructions" in classes
        product = _facts(
            files=[_file("pact-plugin/commands/orchestrate.md")],
            paths=["pact-plugin/commands/orchestrate.md"],
            numstat={
                "pact-plugin/commands/orchestrate.md": {
                    "added": 1,
                    "deleted": 1,
                    "binary": False,
                }
            },
            added_lines={"pact-plugin/commands/orchestrate.md": ["text"]},
            deleted_lines={"pact-plugin/commands/orchestrate.md": ["old"]},
        )
        assert self._classify(product, policy) == []

    def test_missing_numstat_for_test_path_fails_closed(self):
        path = "pact-plugin/tests/test_x.py"
        facts = _facts(
            files=[_file(path)],
            paths=[path],
            numstat={},
            added_lines={path: ["def test_a():", "    assert True"]},
            deleted_lines={path: ["def test_a():", "    assert True"]},
        )
        classes = self._classify(facts)
        assert "unclassified" in classes
        assert "fewer_tests" not in classes

    def test_grown_test_file_and_deleted_test_file(self):
        grown = _facts(
            files=[_file("pact-plugin/tests/test_x.py")],
            paths=["pact-plugin/tests/test_x.py"],
            numstat={
                "pact-plugin/tests/test_x.py": {
                    "added": 4,
                    "deleted": 1,
                    "binary": False,
                }
            },
            added_lines={
                "pact-plugin/tests/test_x.py": [
                    "def test_b():",
                    "    assert True",
                    "def test_c():",
                    "    assert True",
                ]
            },
            deleted_lines={"pact-plugin/tests/test_x.py": ["def test_a():"]},
        )
        assert "fewer_tests" not in self._classify(grown)
        deleted = _facts(
            files=[
                _file(
                    "pact-plugin/tests/test_x.py",
                    status="D",
                    old_mode="100644",
                    new_mode="000000",
                )
            ],
            paths=["pact-plugin/tests/test_x.py"],
            numstat={
                "pact-plugin/tests/test_x.py": {
                    "added": 0,
                    "deleted": 4,
                    "binary": False,
                }
            },
        )
        classes = self._classify(deleted)
        assert "fewer_tests" in classes
        assert "ci_scripts_instructions" in classes
        assert "unclassified" not in classes

    def test_major_update_detects_constraints_and_refuses_a_downgrade(self):
        bumped = _facts(
            files=[_file("constraints-ci.txt")],
            paths=["constraints-ci.txt"],
            numstat={"constraints-ci.txt": {"added": 1, "deleted": 1, "binary": False}},
            added_lines={"constraints-ci.txt": ["widget==2.0.0"]},
            deleted_lines={"constraints-ci.txt": ["widget==1.9.0"]},
        )
        assert "major_updates" in self._classify(bumped)
        downgraded = _content_facts(
            "pyproject.toml", 'widget = "2.0.0"\n', 'widget = "1.9.0"\n'
        )
        classes = self._classify(downgraded)
        assert "major_updates" not in classes
        assert "unclassified" not in classes

    def test_combined_paths_report_classes_in_fixed_order(self):
        files = [
            _file(
                ".claude/settings.json",
                status="A",
                old_mode="000000",
                new_mode="100644",
            ),
            _file(".env", status="A", old_mode="000000", new_mode="100644"),
            _file("CHANGELOG.md"),
        ]
        paths = [entry["path"] for entry in files]
        facts = _facts(
            files=files,
            paths=paths,
            numstat={
                ".claude/settings.json": {"added": 1, "deleted": 0, "binary": False},
                ".env": {"added": 1, "deleted": 0, "binary": False},
                "CHANGELOG.md": {"added": 1, "deleted": 1, "binary": False},
            },
            added_lines={
                ".claude/settings.json": ["{}"],
                ".env": ["X=1"],
                "CHANGELOG.md": ["# new"],
            },
            deleted_lines={"CHANGELOG.md": ["# old"]},
        )
        assert self._classify(facts) == [
            "permissions",
            "secrets",
            "releases",
            "ci_scripts_instructions",
        ]


class TestGateDecisionOrdering:
    def test_full_reason_set_is_ordered_fixed_then_boundary_classes(self):
        ledger = [
            _receipt(
                kind="check",
                name="lint",
                result="fail",
                exit_code=1,
                output_digest="d",
                head_sha="x" * 40,
                policy_sha="q" * 40,
            ),
            _receipt(
                kind="review",
                verdict="changes-requested",
                output_digest="r",
                base_sha="c" * 40,
            ),
        ]
        facts = _facts(
            files=[
                _file(
                    ".claude/settings.json",
                    status="A",
                    old_mode="000000",
                    new_mode="100644",
                ),
                _file(".env", status="A", old_mode="000000", new_mode="100644"),
                _file("CHANGELOG.md"),
            ],
            paths=[".claude/settings.json", ".env", "CHANGELOG.md"],
            numstat={
                ".claude/settings.json": {"added": 1, "deleted": 0, "binary": False},
                ".env": {"added": 1, "deleted": 0, "binary": False},
                "CHANGELOG.md": {"added": 1, "deleted": 1, "binary": False},
            },
            added_lines={
                ".claude/settings.json": ["{}"],
                ".env": ["X=1"],
                "CHANGELOG.md": ["# new"],
            },
            deleted_lines={"CHANGELOG.md": ["# old"]},
        )
        result = auto_mode.gate_decision(
            7,
            "h" * 40,
            "b" * 40,
            "p" * 40,
            _policy(),
            ledger,
            [{"name": "lint"}, {"name": "absent"}],
            facts,
            "stranger",
        )
        assert result == {
            "decision": "deny",
            "reasons": [
                "moved_head",
                "moved_base",
                "policy_changed",
                "untrusted_author",
                "receipt_missing",
                "check_failed",
                "review_not_merge_ready",
                "boundary:permissions",
                "boundary:secrets",
                "boundary:releases",
                "boundary:ci_scripts_instructions",
            ],
            "merge_ready": False,
        }

    def test_boundary_denies_even_with_no_applicable_checks(self):
        ledger = [_receipt(kind="review", verdict="merge-ready", output_digest="r")]
        facts = _facts(
            files=[_file("CHANGELOG.md")],
            paths=["CHANGELOG.md"],
            numstat={"CHANGELOG.md": {"added": 1, "deleted": 0, "binary": False}},
        )
        result = auto_mode.gate_decision(
            7,
            "h" * 40,
            "b" * 40,
            "p" * 40,
            _policy(),
            ledger,
            [],
            facts,
            "michael-wojcik",
        )
        assert result["decision"] == "deny"
        assert result["reasons"] == ["boundary:releases"]


class TestLeaseEdgeMatrix:
    def test_expiry_boundary_is_not_live(self):
        lease = {"expires_at": "2026-12-26T12:00:00Z"}
        assert (
            auto_mode.lease_is_live(lease, auto_mode.parse_iso("2026-12-26T12:00:00Z"))
            is False
        )
        assert (
            auto_mode.lease_is_live(lease, auto_mode.parse_iso("2026-12-26T11:59:59Z"))
            is True
        )
        assert (
            auto_mode.lease_is_live(lease, auto_mode.parse_iso("2026-12-26T12:00:01Z"))
            is False
        )

    def test_module_docstring_drops_dirty_tree_and_pins_documentation(self):
        doc = auto_mode.__doc__ or ""
        assert "dirty_tree" not in doc
        decision_block = doc.split("Select outcomes (exit 0):")[0]
        assert "nothing_actionable" not in decision_block
        for value in ("non_default_base", "parked_skip"):
            assert value in decision_block
        select_block = doc.split("Select outcomes (exit 0):", 1)[1].split("Exit-3", 1)[0]
        for value in (
            "non_default_base",
            "nothing_actionable",
            "parked_skip",
            "cap_reached",
            "gate_denied",
        ):
            assert value in select_block
        assert "Callers should pass the live" in auto_mode.select_next.__doc__

    def test_malformed_lease_records_are_not_live(self):
        for lease in ({"expires_at": "not-a-date"}, {}, "lease", None):
            assert auto_mode.lease_is_live(lease) is False

    def test_null_or_non_object_state_is_state_unwritable(self):
        for data in (
            None,
            [],
            "x",
            {"schema_version": 2, "lease": None},
            {"schema_version": True, "lease": None},
            {"schema_version": False, "lease": None},
        ):
            with pytest.raises(auto_mode.FactError) as exc:
                auto_mode._normalize_state(data)
            assert exc.value.code == "state_unwritable"


class TestGlobEdges:
    def test_character_classes_negation_and_single_wildcard(self):
        assert auto_mode.glob_match("src/[ab].py", "src/a.py")
        assert auto_mode.glob_match("src/[ab].py", "src/b.py")
        assert not auto_mode.glob_match("src/[ab].py", "src/c.py")
        assert auto_mode.glob_match("src/[!ab].py", "src/c.py")
        assert not auto_mode.glob_match("src/[!ab].py", "src/a.py")
        assert auto_mode.glob_match("src/?.py", "src/x.py")
        assert not auto_mode.glob_match("src/?.py", "src/xy.py")
        assert not auto_mode.glob_match("src/?.py", "src//x.py")

    def test_unclosed_class_is_literal_and_star_does_not_cross_slash(self):
        assert auto_mode.glob_match("src/[unclosed.py", "src/[unclosed.py")
        assert auto_mode.glob_match("src/*.py", "src/a.py")

    def test_dotall_glob_matches_paths_with_newlines(self):
        assert auto_mode.glob_match("pact-plugin/hooks/**", "pact-plugin/hooks/a\nb.py")
        assert auto_mode.glob_match("**/conftest.py", "dir/a\nb/conftest.py")
        assert not auto_mode.glob_match("src/*.py", "src/deep/a.py")
        assert auto_mode.glob_match("src/**/a.py", "src/deep/a.py")
        assert auto_mode.glob_match("src/**/a.py", "src/a.py")


class TestPolicyGlobValidation:
    def _doc(self):
        return {
            "schema_version": 1,
            "motions": [
                "main-red",
                "bugs",
                "security",
                "backlog",
                "stack",
                "climb",
                "create",
            ],
            "open_pr_cap": 10,
            "trusted_authors": ["michael-wojcik"],
            "checks": [{"name": "c", "run": "true", "paths": ["src/**"]}],
            "judges": [".pact/auto-mode.toml"],
            "boundary_extra_paths": [],
            "rules": [],
        }

    def test_malformed_policy_globs_rejected_at_load(self):
        for pattern in ("docs/[]", "[z-a]", "[\\]", "[\\K]"):
            mutations = (
                lambda d, p=pattern: d.update(judges=[p]),
                lambda d, p=pattern: d.update(boundary_extra_paths=[p]),
                lambda d, p=pattern: d["checks"][0].update(paths=[p]),
            )
            for mutate in mutations:
                doc = self._doc()
                mutate(doc)
                effective, detail = auto_mode.validate_policy(doc)
                assert effective is None, pattern
                assert detail is not None, pattern
                assert pattern in detail and "invalid" in detail, (pattern, detail)

    def test_valid_globs_still_validate_and_match(self):
        doc = self._doc()
        doc["judges"] = ["docs/**", ".pact/auto-mode.toml"]
        doc["boundary_extra_paths"] = ["src/[ab].py", "tests/**/conftest.py"]
        effective, detail = auto_mode.validate_policy(doc)
        assert detail is None
        assert effective["judges"] == ["docs/**", ".pact/auto-mode.toml"]
        assert auto_mode.glob_match("src/[ab].py", "src/a.py")
        assert not auto_mode.glob_match("src/[ab].py", "src/c.py")

    def test_deep_nested_brace_glob_is_policy_malformed_quickly(self):
        pattern = "{a," * 200 + "b" + "}" * 200
        mutations = (
            lambda d, p=pattern: d.update(judges=[p]),
            lambda d, p=pattern: d.update(boundary_extra_paths=[p]),
            lambda d, p=pattern: d["checks"][0].update(paths=[p]),
        )
        started = time.monotonic()
        for mutate in mutations:
            doc = self._doc()
            mutate(doc)
            effective, detail = auto_mode.validate_policy(doc)
            assert effective is None
            assert detail is not None
            assert "brace expansion limit exceeded" in detail
            assert pattern in detail
        assert time.monotonic() - started < 2.0
        doc = self._doc()
        doc["judges"] = ["src/**/*.{py,pyi}"]
        effective, detail = auto_mode.validate_policy(doc)
        assert detail is None
        assert auto_mode.glob_match("src/**/*.{py,pyi}", "src/a/b.py")

    def test_empty_check_paths_list_is_rejected(self):
        doc = self._doc()
        doc["checks"][0]["paths"] = []
        effective, detail = auto_mode.validate_policy(doc)
        assert effective is None
        assert detail is not None and "paths" in detail
        doc["checks"][0].pop("paths")
        effective, detail = auto_mode.validate_policy(doc)
        assert detail is None
        assert effective["checks"][0]["paths"] is None
        assert [
            check["name"]
            for check in auto_mode.apply_check_paths(
                effective["checks"], ["README.md"]
            )
        ] == ["c"]


class TestClassifyMotionEdgesExtra:
    def test_main_red_kind_reads_context_state(self):
        policy = _policy()
        assert auto_mode.classify_motion(
            {"kind": "main_red"}, policy, {"main_health": {"state": "red"}}
        ) == ["main-red"]
        assert auto_mode.classify_motion(
            {"kind": "main_red"}, policy, {"main_health": {"state": "green"}}
        ) == []
        assert auto_mode.classify_motion({"kind": "main_red"}, policy) == []

    def test_alert_kind_follows_security_source(self):
        assert auto_mode.classify_motion(
            {"kind": "alert"}, _policy(security_source="issues")
        ) == []
        assert auto_mode.classify_motion(
            {"kind": "alert"}, _policy(security_source="alerts")
        ) == ["security"]
        assert auto_mode.classify_motion(
            {"kind": "alert"}, _policy(security_source="off")
        ) == []

    def test_issue_matching_bug_and_security_returns_both_in_canonical_order(self):
        matches = auto_mode.classify_motion(
            {"kind": "issue", "labels": ["bug", "type: security"]}, _policy()
        )
        assert matches == ["bugs", "security"]

    def test_climb_target_and_proposal_kinds(self):
        assert auto_mode.classify_motion({"kind": "climb_target"}, _policy()) == ["climb"]
        assert auto_mode.classify_motion({"kind": "proposal"}, _policy()) == ["create"]


class TestParserErrorMatrix:
    def test_context_lines_inside_a_hunk_are_consumed(self):
        diff = (
            "diff --git a/src/a.py b/src/a.py\n"
            "--- a/src/a.py\n"
            "+++ b/src/a.py\n"
            "@@ -1,3 +1,3 @@\n"
            " line1\n"
            "-old\n"
            "+new\n"
            " line3\n"
        )
        added, deleted = auto_mode.parse_diff_lines(diff)
        assert added == {"src/a.py": ["new"]}
        assert deleted == {"src/a.py": ["old"]}

    def test_malformed_hunk_header_raises(self):
        diff = (
            "diff --git a/src/a.py b/src/a.py\n"
            "--- a/src/a.py\n"
            "+++ b/src/a.py\n"
            "@@ -x +1 @@\n"
            "-old\n"
            "+new\n"
        )
        with pytest.raises(auto_mode.DiffParseError):
            auto_mode.parse_diff_lines(diff)

    def test_garbage_line_between_headers_and_hunk_raises(self):
        diff = (
            "diff --git a/src/a.py b/src/a.py\n"
            "--- a/src/a.py\n"
            "+++ b/src/a.py\n"
            "unexpected header noise\n"
            "@@ -1 +1 @@\n"
            "-old\n"
            "+new\n"
        )
        with pytest.raises(auto_mode.DiffParseError):
            auto_mode.parse_diff_lines(diff)

    def test_path_header_structural_errors_fail_closed(self):
        cases = (
            # both headers claim /dev/null
            "diff --git a/x b/x\n--- /dev/null\n+++ /dev/null\n@@ -0,0 +1 @@\n+x\n",
            # duplicate old header
            "diff --git a/x b/x\n--- a/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n",
            # hunk before path headers
            "diff --git a/x b/x\n@@ -1 +1 @@\n-a\n+b\n",
            # dangling old header at end of diff
            "diff --git a/x b/x\n--- a/x\n",
            # dangling old header before the next file
            "diff --git a/x b/x\n--- a/x\ndiff --git a/y b/y\n",
            # duplicate path header after a completed hunk
            "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n--- a/x\n",
        )
        for bad in cases:
            with pytest.raises(auto_mode.DiffParseError):
                auto_mode.parse_diff_lines(bad)


class TestSelectNextSkippedSurfaces:
    def test_parked_main_red_tip_is_skipped(self):
        policy = _policy(motions=["main-red"])
        ledger = [
            _row(
                "park",
                item_key="main-red:tip1",
                needs="owner",
                tried="t",
                recommendation="r",
            )
        ]
        result = auto_mode.select_next(
            policy,
            _main_health(state="red", tip="tip1", failing=["ci"]),
            "tip1",
            [],
            [],
            [],
            {},
            ledger,
        )
        assert result["action"] == "none"
        assert result["reason"] == "parked_skip"

    def test_parked_climb_target_is_skipped_and_reported(self):
        policy = _policy(motions=["climb"], climb_targets=[{"id": "a", "title": "A"}])
        ledger = [
            _row("park", item_key="climb:a", needs="owner", tried="t", recommendation="r")
        ]
        result = auto_mode.select_next(
            policy, _main_health(), "tip1", [], [], [], {}, ledger
        )
        assert result["action"] == "none"
        assert result["reason"] == "parked_skip"
        assert {
            "item_key": "climb:a",
            "motion": "climb",
            "reason": "parked_skip",
        } in result["skipped"]

    def test_parked_create_proposal_is_skipped_and_reported(self):
        policy = _policy(motions=["create"])
        title = "Add widget"
        key = auto_mode.create_item_key(title)
        ledger = [
            _row("park", item_key=key, needs="owner", tried="t", recommendation="r")
        ]
        result = auto_mode.select_next(
            policy, _main_health(), "tip1", [], [], [], {}, ledger, proposal=title
        )
        assert result["action"] == "none"
        assert result["reason"] == "parked_skip"
        assert {
            "item_key": key,
            "motion": "create",
            "reason": "parked_skip",
        } in result["skipped"]

    def test_parked_create_proposal_answered_reselects_with_owner_answer(self):
        policy = _policy(motions=["create"])
        title = "Add widget"
        key = auto_mode.create_item_key(title)
        ledger = [
            _job(job_id="j1", item_key=key, motion="create"),
            _row("job-end", job_id="j1", outcome="parked"),
            _row("park", item_key=key, needs="owner", tried="t", recommendation="r"),
            _row("answer", item_key=key, text="go ahead"),
        ]
        result = auto_mode.select_next(
            policy, _main_health(), "tip1", [], [], [], {}, ledger, proposal=title
        )
        assert result["action"] == "start"
        assert result["item"]["item_key"] == key
        assert result["item"]["owner_answer"]["text"] == "go ahead"
        assert result["item"]["owner_answer"]["at"]

    def test_create_proposal_jobbed_without_park_stays_settled(self):
        policy = _policy(motions=["create"])
        title = "Add widget"
        key = auto_mode.create_item_key(title)
        ledger = [
            _job(job_id="j1", item_key=key, motion="create"),
            _row("job-end", job_id="j1", outcome="abandoned"),
        ]
        result = auto_mode.select_next(
            policy, _main_health(), "tip1", [], [], [], {}, ledger, proposal=title
        )
        assert result["action"] == "none"
        assert result["reason"] == "nothing_actionable"

    def test_merge_ready_create_proposal_stays_settled_after_answer(self):
        policy = _policy(motions=["create"])
        title = "Add widget"
        key = auto_mode.create_item_key(title)
        ledger = [
            _job(job_id="j1", item_key=key, motion="create"),
            _row("job-end", job_id="j1", outcome="merge-ready"),
            _row("park", item_key=key, needs="owner", tried="t", recommendation="r"),
            _row("answer", item_key=key, text="go ahead"),
        ]
        result = auto_mode.select_next(
            policy, _main_health(), "tip1", [], [], [], {}, ledger, proposal=title
        )
        assert result["action"] == "none"
        assert result["reason"] == "nothing_actionable"

    def test_issue_merge_ready_settled_only_while_pr_open_or_merged(self):
        policy = _policy(motions=["bugs"])
        issues = [{"number": 5, "title": "Bug", "labels": ["bug"]}]
        ledger = [
            _job(job_id="j1", item_key="issue:5", pr=9),
            _row("job-end", job_id="j1", outcome="merge-ready"),
        ]
        assert auto_mode.merge_ready_prs_by_item(ledger) == {"issue:5": [9]}
        open_pr = {"number": 9, "title": "PR", "author": "michael-wojcik", "labels": []}
        open_result = auto_mode.select_next(
            policy, _main_health(), "tip1", issues, [open_pr], [], {}, ledger
        )
        assert open_result["action"] == "none"
        merged = auto_mode.select_next(
            policy,
            _main_health(),
            "tip1",
            issues,
            [],
            [],
            {},
            ledger,
            pr_states={9: "MERGED"},
        )
        assert merged["action"] == "none"
        closed = auto_mode.select_next(
            policy,
            _main_health(),
            "tip1",
            issues,
            [],
            [],
            {},
            ledger,
            pr_states={9: "CLOSED"},
        )
        assert closed["action"] == "start"
        assert closed["item"]["item_key"] == "issue:5"
        unknown = auto_mode.select_next(
            policy,
            _main_health(),
            "tip1",
            issues,
            [],
            [],
            {},
            ledger,
            pr_states={9: "UNKNOWN"},
        )
        assert unknown["action"] == "start"
        assert unknown["item"]["item_key"] == "issue:5"

    def test_round16_latest_job_end_outcome_clears_merge_ready(self):
        policy = _policy(motions=["bugs"])
        issues = [{"number": 5, "title": "Bug", "labels": ["bug"]}]
        ledger = [
            _job(job_id="j1", item_key="issue:5", pr=9),
            _row("job-end", job_id="j1", outcome="merge-ready"),
        ]
        assert auto_mode.merge_ready_prs_by_item(ledger) == {"issue:5": [9]}
        ledger.append(_row("job-end", job_id="j1", outcome="parked"))
        assert auto_mode.merge_ready_prs_by_item(ledger) == {}
        result = auto_mode.select_next(
            policy, _main_health(), "tip1", issues, [], [], {}, ledger
        )
        assert result["action"] == "start"
        assert result["item"]["item_key"] == "issue:5"
        ledger.append(_row("job-end", job_id="j1", outcome="merge-ready"))
        assert auto_mode.merge_ready_prs_by_item(ledger) == {"issue:5": [9]}

    def test_alerts_sort_by_source_then_id_and_skip_missing_ids(self):
        policy = _policy(motions=["security"], security_source="alerts")
        alerts = [
            {"id": "11", "source": "dependabot", "title": "D"},
            {"id": "12", "source": "code-scanning", "title": "C"},
            {"source": "dependabot", "title": "no id"},
        ]
        result = auto_mode.select_next(
            policy, _main_health(), "tip1", [], [], alerts, {}, []
        )
        assert result["action"] == "start"
        assert result["item"]["item_key"] == "security:alert:code-scanning:12"
        assert result["item"]["motion"] == "security"
        assert result["item"]["title"] == "C"
        assert result["item"]["target_id"] == "12"

    def test_same_number_alerts_from_two_sources_have_distinct_keys(self):
        policy = _policy(motions=["security"], security_source="alerts")
        alerts = [
            {"id": "1", "source": "dependabot", "number": 1, "title": "D"},
            {"id": "1", "source": "code-scanning", "number": 1, "title": "C"},
        ]
        first = auto_mode.select_next(
            policy, _main_health(), "tip1", [], [], alerts, {}, []
        )
        first_key = first["item"]["item_key"]
        assert first_key == "security:alert:code-scanning:1"
        ledger = [
            _row("job", job_id="j1", item_key=first_key, motion="security", opens_pr=True),
            _row("job-end", job_id="j1", outcome="merge-ready"),
        ]
        second = auto_mode.select_next(
            policy, _main_health(), "tip1", [], [], alerts, {}, ledger
        )
        assert second["action"] == "start"
        assert second["item"]["item_key"] == "security:alert:dependabot:1"

    def test_parked_alert_is_reported_in_skipped(self):
        policy = _policy(motions=["security"], security_source="alerts")
        alerts = [{"id": "11", "source": "dependabot", "title": "D"}]
        ledger = [
            _row(
                "park",
                item_key="security:alert:dependabot:11",
                needs="owner",
                tried="t",
                recommendation="r",
            )
        ]
        result = auto_mode.select_next(
            policy, _main_health(), "tip1", [], [], alerts, {}, ledger
        )
        assert result["action"] == "none"
        assert result["reason"] == "parked_skip"
        assert any(
            entry["item_key"] == "security:alert:dependabot:11"
            and entry["reason"] == "parked_skip"
            for entry in result["skipped"]
        )


class TestRemoteUrlParsing:
    def test_parse_remote_url_forms_and_rejections(self):
        assert auto_mode._parse_remote_url(
            "https://github.com/Owner/Repo.git"
        ) == ("github.com", "Owner", "Repo")
        assert auto_mode._parse_remote_url(
            "git@github.com:Owner/Repo.git"
        ) == ("github.com", "Owner", "Repo")
        assert auto_mode._parse_remote_url(
            "ssh://git@gitlab.example.com/group/repo"
        ) == ("gitlab.example.com", "group", "repo")
        assert auto_mode._parse_remote_url("") is None
        assert auto_mode._parse_remote_url("not-a-url") is None
        assert auto_mode._parse_remote_url("https://github.com/onlyowner") is None


class TestManifestParserBranches:
    """Manifest parser branches: structured content parsing for all manifest
    formats, plus the retained line path for go.mod, go.sum and requirements."""

    def _classify(self, facts):
        return auto_mode.classify_boundary(facts, _policy())

    def _manifest_facts(self, path, added_lines, deleted_lines):
        return _facts(
            files=[_file(path)],
            paths=[path],
            numstat={
                path: {
                    "added": len(added_lines),
                    "deleted": len(deleted_lines),
                    "binary": False,
                }
            },
            added_lines={path: added_lines},
            deleted_lines={path: deleted_lines},
        )

    def test_unclosed_toml_section_fails_closed(self):
        facts = _content_facts("pyproject.toml", 'name = "demo"\n', "[project")
        assert "unclassified" in self._classify(facts)

    def test_pinned_dep_made_versionless_fails_closed_as_major(self):
        old = '{"dependencies":{"requests":"1.9.0"}}'
        for spec in ("*", "latest", "workspace:*", "git:https://example.com/x.git"):
            new = '{"dependencies":{"requests":"%s"}}' % spec
            classes = self._classify(_content_facts("package.json", old, new))
            assert "major_updates" in classes, spec
            assert "unclassified" not in classes, spec

    def test_cargo_table_section_dependency_detects_major(self):
        classes = self._classify(
            _content_facts(
                "Cargo.toml",
                '[dependencies]\nserde = "1.0"\n',
                '[dependencies.serde]\nversion = "2.0"\n',
            )
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes

    def test_cargo_table_section_header_only_is_versionless_major(self):
        classes = self._classify(
            _content_facts(
                "Cargo.toml",
                '[dependencies]\nserde = "1.0"\n',
                "[dependencies.serde]\n",
            )
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes

    def test_cargo_package_version_metadata_is_ignored(self):
        classes = self._classify(
            _content_facts(
                "Cargo.toml",
                '[package]\nname = "x"\nversion = "1.0"\n',
                '[package]\nname = "x"\nversion = "2.0"\n',
            )
        )
        assert "major_updates" not in classes
        assert "unclassified" not in classes

    def test_unpairable_manifest_names_fail_closed(self):
        classes = self._classify(
            _content_facts(
                "package.json",
                '{"dependencies":{"foo":"^1.0.0"}}',
                '{"dependencies":{"bar":"^2.0.0"}}',
            )
        )
        assert "unclassified" in classes

    def test_lockfile_version_minor_bumps_do_not_aggregate(self):
        yarn_old = (
            'foo@^1.0.0:\n  version "1.0.0"\n\n'
            'bar@^2.0.0:\n  version "2.0.0"\n'
        )
        yarn_new = (
            'foo@^1.0.0:\n  version "1.1.0"\n\n'
            'bar@^2.0.0:\n  version "2.1.0"\n'
        )
        yarn_classes = self._classify(_content_facts("yarn.lock", yarn_old, yarn_new))
        assert "major_updates" not in yarn_classes
        assert "unclassified" not in yarn_classes
        cargo_old = (
            'version = 3\n[[package]]\nname = "foo"\nversion = "1.0.0"\n'
            '[[package]]\nname = "bar"\nversion = "2.0.0"\n'
        )
        cargo_new = (
            'version = 3\n[[package]]\nname = "foo"\nversion = "1.1.0"\n'
            '[[package]]\nname = "bar"\nversion = "2.1.0"\n'
        )
        cargo_classes = self._classify(
            _content_facts("Cargo.lock", cargo_old, cargo_new)
        )
        assert "major_updates" not in cargo_classes
        assert "unclassified" not in cargo_classes

    def test_lockfile_single_package_major_bump_still_flags(self):
        classes = self._classify(
            _content_facts(
                "yarn.lock",
                'foo@^1.0.0:\n  version "1.0.0"\n',
                'foo@^2.0.0:\n  version "2.0.0"\n',
            )
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes

    def test_lockfile_version_count_mismatch_fails_closed(self):
        classes = self._classify(
            _content_facts(
                "yarn.lock",
                'foo@^1.0.0:\n  version "1.0.0"\n',
                'foo@^1.0.0:\n  version "1.0.0"\n  version "2.0.0"\n',
            )
        )
        assert "unclassified" in classes

    def test_lockfile_identity_pairing_and_unpaired(self):
        cargo_old = (
            'version = 3\n[[package]]\nname = "aaa"\nversion = "5.0.0"\n'
            '[[package]]\nname = "mmm"\nversion = "1.0.0"\n'
        )
        cargo_new = (
            'version = 3\n[[package]]\nname = "mmm"\nversion = "2.0.0"\n'
            '[[package]]\nname = "zzz"\nversion = "0.5.0"\n'
        )
        classes = self._classify(_content_facts("Cargo.lock", cargo_old, cargo_new))
        assert "major_updates" in classes
        assert "unclassified" not in classes
        unpaired = self._classify(
            _content_facts(
                "Cargo.lock",
                'version = 3\n[[package]]\nname = "aaa"\nversion = "1.0.0"\n',
                'version = 3\n[[package]]\nname = "bbb"\nversion = "2.0.0"\n',
            )
        )
        assert "unclassified" in unpaired
        reordered_old = (
            'version = 3\n[[package]]\nname = "mmm"\nversion = "5.0.0"\n'
            '[[package]]\nname = "aaa"\nversion = "1.0.0"\n'
        )
        reordered_new = (
            'version = 3\n[[package]]\nname = "aaa"\nversion = "1.0.0"\n'
            '[[package]]\nname = "mmm"\nversion = "5.0.0"\n'
        )
        assert "major_updates" not in self._classify(
            _content_facts("Cargo.lock", reordered_old, reordered_new)
        )

    def test_metadata_numeric_values_do_not_trigger_major(self):
        for old, new in (
            (
                '{"description": "Supports v1 API"}',
                '{"description": "Supports v2 API"}',
            ),
            ('{"name": "pkg-1"}', '{"name": "pkg-2"}'),
            ('{"version": "1.0.0"}', '{"version": "2.0.0"}'),
        ):
            classes = self._classify(_content_facts("package.json", old, new))
            assert "major_updates" not in classes, (old, new)
            assert "unclassified" not in classes, (old, new)

    def test_package_json_semver_major_bump_still_flags(self):
        classes = self._classify(
            _content_facts(
                "package.json",
                '{"dependencies":{"foo":"^1.0.0"}}',
                '{"dependencies":{"foo":"^2.0.0"}}',
            )
        )
        assert "major_updates" in classes

    def test_inline_table_dependency_detects_major(self):
        old = (
            '[dependencies]\nrequests = {version = "1.9.0", '
            'features = ["socks", "json"], package = "foo,bar"}\n'
        )
        new = (
            '[dependencies]\nrequests = {version = "2.0.0", '
            'features = ["socks", "json"], package = "foo,bar"}\n'
        )
        classes = self._classify(_content_facts("Cargo.toml", old, new))
        assert "major_updates" in classes
        assert "unclassified" not in classes

    def test_malformed_inline_tables_fail_closed_or_skip(self):
        empty = self._classify(
            _content_facts(
                "Cargo.toml",
                '[dependencies]\nrequests = {version = "1.9.0"}\n',
                "[dependencies]\nrequests = {}\n",
            )
        )
        assert "major_updates" in empty
        assert "unclassified" not in empty
        malformed = self._classify(
            _content_facts(
                "Cargo.toml",
                '[dependencies]\nrequests = {version = "1.9.0"}\n',
                "[dependencies]\nrequests = {not-a-table}\n",
            )
        )
        assert "unclassified" in malformed
        unknown_key = self._classify(
            _content_facts(
                "Cargo.toml",
                '[dependencies]\nrequests = {version = "1.9.0"}\n',
                '[dependencies]\nrequests = {version = "2.0.0", bogus = "x"}\n',
            )
        )
        assert "unclassified" in unknown_key

    def test_go_require_same_line_detects_major(self):
        facts = self._manifest_facts(
            "go.mod",
            ["require github.com/foo/bar v2.0.0"],
            ["require github.com/foo/bar v1.5.0"],
        )
        classes = self._classify(facts)
        assert "major_updates" in classes
        assert "unclassified" not in classes

    def test_go_mod_block_replace_and_retract_parse(self):
        old = (
            "module example.com/m\n"
            "\n"
            "go 1.22\n"
            "\n"
            "replace (\n"
            "\texample.com/a => ../a\n"
            "\texample.com/b v1.0.0 => example.com/fork/b v1.2.0\n"
            ")\n"
            "\n"
            "retract (\n"
            "\tv1.0.0\n"
            ")\n"
        )
        new = (
            "module example.com/m\n"
            "\n"
            "go 1.22\n"
            "\n"
            "replace (\n"
            "\texample.com/a => ../a\n"
            "\texample.com/b v1.0.0 => example.com/fork/b v2.0.0\n"
            ")\n"
            "\n"
            "retract (\n"
            "\tv1.0.0\n"
            "\tv1.1.0\n"
            ")\n"
        )
        classes = self._classify(_content_facts("go.mod", old, new))
        assert "major_updates" in classes
        assert "unclassified" not in classes
        retract_only = self._classify(
            _content_facts(
                "go.mod",
                "module m\n\ngo 1.22\n\nretract (\n\tv1.0.0\n)\n",
                "module m\n\ngo 1.22\n\nretract (\n\tv1.0.0\n\tv1.1.0\n)\n",
            )
        )
        assert "major_updates" not in retract_only
        assert "unclassified" not in retract_only
        local_old = "module m\n\nreplace (\n\texample.com/a => ../a\n)\n"
        local_new = "module m\n\nreplace (\n\texample.com/a => ../b\n)\n"
        for left, right in ((local_old, local_new), (local_new, local_old)):
            local_replace = self._classify(
                _content_facts("go.mod", left, right)
            )
            assert "major_updates" in local_replace
            assert "unclassified" not in local_replace
        malformed = self._classify(
            _content_facts(
                "go.mod",
                "module m\n",
                "module m\n\nreplace (\n\tnot a replace line\n)\n",
            )
        )
        assert "unclassified" in malformed

    def test_round33_a_gomod_replace_provenance(self):
        def gomod(line):
            return (
                "module example.com/m\n"
                "\n"
                "go 1.22\n"
                "\n"
                "replace (\n"
                f"\t{line}\n"
                ")\n"
            )

        major_pairs = (
            ("example.com/a => ../a", "example.com/a => ../b"),
            (
                "example.com/a => example.com/fork v1.2.0",
                "example.com/c => example.com/fork v1.2.0",
            ),
            (
                "example.com/a => example.com/fork v1.2.0",
                "example.com/a => ../local",
            ),
            (
                "example.com/a => ../local",
                "example.com/a => example.com/fork v1.2.0",
            ),
            (
                "example.com/a v1.0.0 => ../a",
                "example.com/a v1.1.0 => ../a",
            ),
            (
                "example.com/a => example.com/fork v1.2.0",
                "example.com/a => example.com/fork v1.2.1",
            ),
        )
        for old_line, new_line in major_pairs:
            old, new = gomod(old_line), gomod(new_line)
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    _content_facts("go.mod", left, right)
                )
                assert "major_updates" in classes, (
                    old_line,
                    new_line,
                    classes,
                )
                assert "unclassified" not in classes, (
                    old_line,
                    new_line,
                    classes,
                )
        bare = "module example.com/m\n"
        replaced = gomod("example.com/a => ../a")
        for left, right in ((bare, replaced), (replaced, bare)):
            removed = self._classify(_content_facts("go.mod", left, right))
            assert "major_updates" in removed
            assert "unclassified" not in removed
        for same in (
            "example.com/a => ../a",
            "example.com/b v1.0.0 => example.com/fork/b v1.2.0",
            "example.com/a => example.com/fork",
        ):
            content = gomod(same)
            assert (
                self._classify(
                    _content_facts("go.mod", content, content)
                )
                == []
            ), same
        for left_line, right_line in (
            ("example.com/a => ../a", "example.com/a => ../a/"),
            ("example.com/a => ./a", "example.com/a => ./a/"),
        ):
            old, new = gomod(left_line), gomod(right_line)
            for left, right in ((old, new), (new, old)):
                assert (
                    self._classify(
                        _content_facts("go.mod", left, right)
                    )
                    == []
                ), (left_line, right_line)
        single_old = "module example.com/m\nreplace example.com/a => ../a\n"
        single_new = "module example.com/m\nreplace example.com/a => ../b\n"
        for left, right in (
            (single_old, single_new),
            (single_new, single_old),
        ):
            classes = self._classify(
                _content_facts("go.mod", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        bad_left = self._classify(
            _content_facts("go.mod", bare, gomod("../a => ../b"))
        )
        assert "unclassified" in bad_left

    def test_malformed_go_sum_and_go_mod_lines_fail_closed(self):
        bad_sum = self._manifest_facts(
            "go.sum",
            ["github.com/foo/bar v2.0.0 garbage"],
            ["github.com/foo/bar v1.5.0 h1:abc="],
        )
        assert "unclassified" in self._classify(bad_sum)
        bad_replace = self._manifest_facts(
            "go.mod",
            ["replace github.com/a v1.0.0 => github.com/b badtoken"],
            ["replace github.com/a v1.0.0 => github.com/b v1.0.0"],
        )
        assert "unclassified" in self._classify(bad_replace)
        garbage = self._manifest_facts(
            "go.mod", ["this is not a go line"], ["require (", ")"]
        )
        assert "unclassified" in self._classify(garbage)

    def test_requirements_operator_semantics(self):
        path = "pact-plugin/telegram/requirements.txt"
        for old, new in (
            ("requests==2.31.0", "requests>=2.31.0"),
            ("requests>=2.31,<3", "requests>=2.31"),
        ):
            classes = self._classify(self._manifest_facts(path, [new], [old]))
            assert "major_updates" in classes, (old, new)
            assert "unclassified" not in classes, (old, new)
        narrowed = self._classify(
            self._manifest_facts(path, ["widget<2"], ["widget==1.5.0"])
        )
        assert "major_updates" not in narrowed
        assert "unclassified" not in narrowed
        pyproject_major = self._classify(
            _content_facts(
                "pyproject.toml",
                '[project]\ndependencies = ["requests==2.31.0"]\n',
                '[project]\ndependencies = ["requests>=2.31.0"]\n',
            )
        )
        assert "major_updates" in pyproject_major
        assert "unclassified" not in pyproject_major
        pyproject_narrowed = self._classify(
            _content_facts(
                "pyproject.toml",
                '[project]\ndependencies = ["widget==1.5.0"]\n',
                '[project]\ndependencies = ["widget<2"]\n',
            )
        )
        assert "major_updates" not in pyproject_narrowed
        assert "unclassified" not in pyproject_narrowed

    def test_single_line_array_with_environment_marker_detects_major(self):
        cases = (
            (
                'dependencies = ["numpy>=2.0; python_version>=\'3.10\'"]\n',
                'dependencies = ["numpy>=1.26; python_version>=\'3.10\'"]\n',
            ),
            (
                'dependencies = ["numpy>=2.0; python_version>=\\"3.10\\""]\n',
                'dependencies = ["numpy>=1.26; python_version>=\\"3.10\\""]\n',
            ),
        )
        for new_line, old_line in cases:
            classes = self._classify(
                _content_facts("pyproject.toml", old_line, new_line)
            )
            assert "major_updates" in classes, (old_line, new_line)
            assert "unclassified" not in classes, (old_line, new_line)

    def test_bare_quoted_multiline_item_with_environment_marker_detects_major(self):
        old = (
            "[project]\n"
            "dependencies = [\n"
            '    "numpy>=1.26; python_version>=3.10",\n'
            "]\n"
        )
        new = (
            "[project]\n"
            "dependencies = [\n"
            '    "numpy>=2.0; python_version>=3.10",\n'
            "]\n"
        )
        classes = self._classify(_content_facts("pyproject.toml", old, new))
        assert "major_updates" in classes
        assert "unclassified" not in classes

    def test_version_from_spec_edges(self):
        assert auto_mode._version_from_spec(None) == (False, None)
        assert auto_mode._version_from_spec("*") == (True, None)
        assert auto_mode._version_from_spec("workspace:*") == (True, None)

    def test_unparseable_structured_manifest_content_fails_closed(self):
        classes = self._classify(
            _content_facts("pyproject.toml", 'name = "demo"\n', "not a manifest line")
        )
        assert "unclassified" in classes

    def test_yarn_version_line_form_outside_lockfiles_fails_closed(self):
        classes = self._classify(
            _content_facts("package.json", '{"name": "x"}', 'version "2.0.0"')
        )
        assert "unclassified" in classes
        assert "major_updates" not in classes


class TestStructuralManifestAnalysis:
    """Full-manifest structural comparison (round 6): package JSON/TOML,
    lockfile identities, range widening, and fail-closed blob errors."""

    def _classify(self, facts):
        return auto_mode.classify_boundary(facts, _policy())

    def _content_facts(
        self,
        path,
        old_content,
        new_content,
        *,
        old_error=None,
        new_error=None,
        status="M",
    ):
        old_mode = "000000" if status == "A" else "100644"
        new_mode = "000000" if status == "D" else "100644"
        return _facts(
            files=[
                _file(path, status=status, old_mode=old_mode, new_mode=new_mode)
            ],
            paths=[path],
            numstat={
                path: {
                    "added": 1,
                    "deleted": 1,
                    "binary": False,
                }
            },
            manifest_contents={
                path: {
                    "old": old_content,
                    "new": new_content,
                    "old_error": old_error,
                    "new_error": new_error,
                }
            },
        )

    def test_cargo_whitespace_dependency_table_headers(self):
        cases = (
            ("[ dependencies.serde ]", "[dependencies]"),
            ("[dependencies . serde]", "[dependencies]"),
            ("[dependencies. serde]", "[dependencies]"),
            ('[dependencies."serde" ]', "[dependencies]"),
            ("[dev-dependencies . serde ]", "[dev-dependencies]"),
        )
        for new_header, old_header in cases:
            old = (
                '[package]\nname = "x"\nversion = "0.1.0"\n\n'
                f"{old_header}\nserde = \"1.0\"\n"
            )
            new = (
                '[package]\nname = "x"\nversion = "0.1.0"\n\n'
                f"{new_header}\nversion = \"2.0\"\n"
            )
            classes = self._classify(self._content_facts("Cargo.toml", old, new))
            assert "major_updates" in classes, new_header
            assert "unclassified" not in classes, new_header

    def test_cargo_target_workspace_and_build_dependency_tables(self):
        cases = (
            (
                '[target.\'cfg(unix)\'.dependencies]\nserde = "2.0"\n',
                '[dependencies]\nserde = "1.0"\n',
            ),
            (
                '[target."cfg(unix)".dev-dependencies.serde]\nversion = "2.0"\n',
                '[dependencies]\nserde = "1.0"\n',
            ),
            (
                '[workspace.dependencies]\nserde = "2.0"\n',
                '[workspace.dependencies]\nserde = "1.0"\n',
            ),
            (
                '[build-dependencies]\ncc = "2.0"\n',
                '[build-dependencies]\ncc = "1.0"\n',
            ),
        )
        for new, old in cases:
            classes = self._classify(self._content_facts("Cargo.toml", old, new))
            assert "major_updates" in classes, new
            assert "unclassified" not in classes, new

    def test_cargo_dependency_shaped_and_unparseable_toml_fail_closed(self):
        old = '[dependencies]\nserde = "1.0"\n'
        deeper = '[dependencies.serde.extra]\nversion = "2.0"\n'
        classes = self._classify(self._content_facts("Cargo.toml", old, deeper))
        assert "unclassified" in classes
        malformed = '[dependencies\nserde = "2.0"\n'
        classes = self._classify(self._content_facts("Cargo.toml", old, malformed))
        assert "unclassified" in classes

    def test_metadata_key_dependency_names_detect_major(self):
        for dep in ("version", "name", "description", "license", "type"):
            old = (
                '{\n  "name": "pkg",\n  "version": "1.0.0",\n'
                f'  "dependencies": {{\n    "{dep}": "^1.0.0"\n  }}\n}}\n'
            )
            new = (
                '{\n  "name": "pkg",\n  "version": "1.0.0",\n'
                f'  "dependencies": {{\n    "{dep}": "^2.0.0"\n  }}\n}}\n'
            )
            classes = self._classify(self._content_facts("package.json", old, new))
            assert "major_updates" in classes, dep
            assert "unclassified" not in classes, dep
        for dep in ("version", "license", "name"):
            old = (
                '[package]\nname = "x"\nversion = "0.1.0"\n\n'
                f'[dependencies]\n{dep} = "1.0"\n'
            )
            new = (
                '[package]\nname = "x"\nversion = "0.1.0"\n\n'
                f'[dependencies]\n{dep} = "2.0"\n'
            )
            classes = self._classify(self._content_facts("Cargo.toml", old, new))
            assert "major_updates" in classes, dep
            assert "unclassified" not in classes, dep
        old_meta = '{"name":"pkg-1","version":"1.0.0","description":"Supports v1 API"}'
        new_meta = '{"name":"pkg-2","version":"2.0.0","description":"Supports v2 API"}'
        classes = self._classify(
            self._content_facts("package.json", old_meta, new_meta)
        )
        assert "major_updates" not in classes
        assert "unclassified" not in classes

    def test_cargo_inline_and_table_dependencies_detect_major(self):
        old_inline = (
            '[dependencies]\n'
            'serde = { version = "1.9", features = ["derive"] }\n'
        )
        new_inline = (
            '[dependencies]\n'
            'serde = { version = "2.0", features = ["derive"] }\n'
        )
        classes = self._classify(
            self._content_facts("Cargo.toml", old_inline, new_inline)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes
        old_flat = '[dependencies]\nserde = "1.0"\n'
        new_table = '[dependencies.serde]\nversion = "2.0"\n'
        classes = self._classify(
            self._content_facts("Cargo.toml", old_flat, new_table)
        )
        assert "major_updates" in classes
        new_header = "[dependencies.serde]\n"
        classes = self._classify(
            self._content_facts("Cargo.toml", old_flat, new_header)
        )
        assert "major_updates" in classes

    def test_lockfile_identity_pairing(self):
        old_cargo = (
            'version = 3\n\n[[package]]\nname = "aaa"\nversion = "5.0.0"\n\n'
            '[[package]]\nname = "mmm"\nversion = "1.0.0"\n'
        )
        new_cargo = (
            'version = 3\n\n[[package]]\nname = "mmm"\nversion = "2.0.0"\n\n'
            '[[package]]\nname = "zzz"\nversion = "0.5.0"\n'
        )
        classes = self._classify(
            self._content_facts("Cargo.lock", old_cargo, new_cargo)
        )
        assert "major_updates" in classes
        reordered_cargo = (
            'version = 3\n\n[[package]]\nname = "mmm"\nversion = "5.0.0"\n\n'
            '[[package]]\nname = "aaa"\nversion = "1.0.0"\n'
        )
        reordered_old = (
            'version = 3\n\n[[package]]\nname = "aaa"\nversion = "1.0.0"\n\n'
            '[[package]]\nname = "mmm"\nversion = "5.0.0"\n'
        )
        classes = self._classify(
            self._content_facts("Cargo.lock", reordered_old, reordered_cargo)
        )
        assert "major_updates" not in classes
        assert "unclassified" not in classes
        old_lock = (
            '{"lockfileVersion":3,"packages":{'
            '"":{"name":"x","version":"1.0.0"},'
            '"node_modules/aaa":{"version":"5.0.0"},'
            '"node_modules/mmm":{"version":"1.0.0"}}}'
        )
        new_lock = (
            '{"lockfileVersion":3,"packages":{'
            '"":{"name":"x","version":"1.0.0"},'
            '"node_modules/mmm":{"version":"2.0.0"},'
            '"node_modules/zzz":{"version":"0.5.0"}}}'
        )
        classes = self._classify(
            self._content_facts("package-lock.json", old_lock, new_lock)
        )
        assert "major_updates" in classes
        classes = self._classify(
            self._content_facts("npm-shrinkwrap.json", old_lock, new_lock)
        )
        assert "major_updates" in classes
        reordered_lock = (
            '{"lockfileVersion":3,"packages":{'
            '"":{"name":"x","version":"1.0.0"},'
            '"node_modules/mmm":{"version":"1.0.0"},'
            '"node_modules/aaa":{"version":"5.0.0"}}}'
        )
        old_reorder_lock = (
            '{"lockfileVersion":3,"packages":{'
            '"":{"name":"x","version":"1.0.0"},'
            '"node_modules/aaa":{"version":"5.0.0"},'
            '"node_modules/mmm":{"version":"1.0.0"}}}'
        )
        classes = self._classify(
            self._content_facts(
                "package-lock.json", old_reorder_lock, reordered_lock
            )
        )
        assert "major_updates" not in classes
        old_v1 = (
            '{"lockfileVersion":1,"dependencies":{'
            '"aaa":{"version":"5.0.0"},"mmm":{"version":"1.0.0"}}}'
        )
        new_v1 = (
            '{"lockfileVersion":1,"dependencies":{'
            '"mmm":{"version":"2.0.0"},"zzz":{"version":"0.5.0"}}}'
        )
        classes = self._classify(
            self._content_facts("package-lock.json", old_v1, new_v1)
        )
        assert "major_updates" in classes
        old_yarn = (
            '# yarn lockfile v1\n\nfoo@^1.0.0:\n  version "1.0.0"\n\n'
            'bar@^5.0.0:\n  version "5.0.0"\n'
        )
        new_yarn = (
            '# yarn lockfile v1\n\nbar@^5.0.0:\n  version "5.0.0"\n\n'
            'foo@^2.0.0:\n  version "2.0.0"\n'
        )
        classes = self._classify(
            self._content_facts("yarn.lock", old_yarn, new_yarn)
        )
        assert "major_updates" in classes
        old_pnpm = (
            "lockfileVersion: '6.0'\npackages:\n"
            "  /foo@1.0.0:\n    resolution: {integrity: foo}\n"
            "  /bar@5.0.0:\n    resolution: {integrity: bar}\n"
        )
        new_pnpm = (
            "lockfileVersion: '6.0'\npackages:\n"
            "  /bar@5.0.0:\n    resolution: {integrity: bar}\n"
            "  /foo@1.0.0:\n    resolution: {integrity: foo}\n"
        )
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", old_pnpm, new_pnpm)
        )
        assert "major_updates" not in classes
        assert "unclassified" not in classes

    def test_lockfile_disjoint_and_unparseable_fail_closed(self):
        disjoint_old = 'version = 3\n\n[[package]]\nname = "aaa"\nversion = "5.0.0"\n'
        disjoint_new = 'version = 3\n\n[[package]]\nname = "zzz"\nversion = "0.5.0"\n'
        classes = self._classify(
            self._content_facts("Cargo.lock", disjoint_old, disjoint_new)
        )
        assert "unclassified" in classes
        bad_lock = '{"packages": {'
        classes = self._classify(
            self._content_facts("package-lock.json", "{}", bad_lock)
        )
        assert "unclassified" in classes
        bad_yarn = "not a yarn lock\n"
        classes = self._classify(
            self._content_facts(
                "yarn.lock",
                '# yarn lockfile v1\n\nfoo@^1.0.0:\n  version "1.0.0"\n',
                bad_yarn,
            )
        )
        assert "unclassified" in classes
        bad_pnpm = "not a pnpm lock\n"
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", "lockfileVersion: '6.0'\n", bad_pnpm)
        )
        assert "unclassified" in classes

    def test_range_loosening_detects_major(self):
        old = '{"dependencies":{"foo":"^1.0.0"}}'
        for spec in (
            "^1.0.0 || ^2.0.0",
            ">=1.0.0 <3.0.0",
            "^1.0.0 || *",
            "1.0.0 || *",
            "* || ^1.0.0",
            "^1.0.0 || x",
            "^1.0.0 || latest",
        ):
            new = '{"dependencies":{"foo":"%s"}}' % spec
            classes = self._classify(self._content_facts("package.json", old, new))
            assert "major_updates" in classes, spec
            assert "unclassified" not in classes, spec
        bounded = '{"dependencies":{"foo":">=1.0.0 <2.0.0"}}'
        classes = self._classify(
            self._content_facts("package.json", old, bounded)
        )
        assert "major_updates" not in classes
        cargo_old = '[dependencies]\nfoo = "1.0"\n'
        cargo_new = '[dependencies]\nfoo = ">=1.0, <3.0"\n'
        classes = self._classify(
            self._content_facts("Cargo.toml", cargo_old, cargo_new)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes
        bad = '{"dependencies":{"foo":"not-a-version"}}'
        classes = self._classify(self._content_facts("package.json", old, bad))
        assert "unclassified" in classes

    def test_pyproject_pep621_dependencies_detect_major(self):
        old = '[project]\nname = "x"\ndependencies = ["widget>=1.0.0", "other>=1.0"]\n'
        new = '[project]\nname = "x"\ndependencies = ["widget>=2.0.0", "other>=1.0"]\n'
        classes = self._classify(
            self._content_facts("pyproject.toml", old, new)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes

    def test_not_equal_only_pep508_specs_flag_major_widening(self):
        requirements = "pact-plugin/telegram/requirements.txt"
        marker = auto_mode._UNBOUNDED_MARKER
        assert auto_mode._version_from_spec("!=1.0") == (True, "1.0" + marker)
        assert auto_mode._version_from_spec("!=1.0,!=2.0") == (
            True,
            "2.0" + marker,
        )
        assert auto_mode._version_from_spec("!=foo") == (True, None)

        def assert_outcomes(pairs, expect_major):
            for old_spec, new_spec in pairs:
                line_facts = _facts(
                    files=[_file(requirements)],
                    paths=[requirements],
                    numstat={
                        requirements: {"added": 1, "deleted": 1, "binary": False}
                    },
                    added_lines={requirements: [new_spec]},
                    deleted_lines={requirements: [old_spec]},
                )
                classes = self._classify(line_facts)
                assert ("major_updates" in classes) == expect_major, (
                    old_spec,
                    new_spec,
                )
                assert "unclassified" not in classes, (old_spec, new_spec)
                old_doc = f'[project]\ndependencies = ["{old_spec}"]\n'
                new_doc = f'[project]\ndependencies = ["{new_spec}"]\n'
                classes = self._classify(
                    self._content_facts("app/pyproject.toml", old_doc, new_doc)
                )
                assert ("major_updates" in classes) == expect_major, (
                    old_spec,
                    new_spec,
                )
                assert "unclassified" not in classes, (old_spec, new_spec)

        assert_outcomes(
            (
                ("widget==1.0", "widget!=1.0"),
                ("widget>=1.0,<2.0", "widget!=1.5"),
                ("widget!=1.0", "widget!=2.0"),
                ("widget!=1.0", "widget==2.0"),
                ("widget!=1.0", "widget>=2.0"),
            ),
            True,
        )
        assert_outcomes(
            (
                ("widget!=1.0", "widget!=1.5"),
                ("widget!=1.0", "widget!=1.0"),
                ("widget!=1.0", "widget==1.0"),
            ),
            False,
        )
        old_ok, old_version = auto_mode._version_from_spec("*")
        new_ok, new_version = auto_mode._version_from_spec("!=1.0")
        assert old_ok and new_ok
        assert (
            auto_mode._versions_have_major_increase(
                [old_version] if old_version is not None else [],
                [new_version] if new_version is not None else [],
            )
            is False
        )

    def test_npm_overrides_resolutions_and_pnpm_overrides(self):
        cases = (
            (
                '{"overrides":{"foo":"1.0.0"}}',
                '{"overrides":{"foo":"2.0.0"}}',
            ),
            (
                '{"overrides":{"foo":{"bar":"1.0.0"}}}',
                '{"overrides":{"foo":{"bar":"2.0.0"}}}',
            ),
            (
                '{"overrides":{"foo":{".": "1.0.0"}}}',
                '{"overrides":{"foo":{".": "2.0.0"}}}',
            ),
            (
                '{"resolutions":{"**/foo":"1.0.0"}}',
                '{"resolutions":{"**/foo":"2.0.0"}}',
            ),
            (
                '{"pnpm":{"overrides":{"foo":"1.0.0"}}}',
                '{"pnpm":{"overrides":{"foo":"2.0.0"}}}',
            ),
        )
        for old, new in cases:
            classes = self._classify(
                self._content_facts("package.json", old, new)
            )
            assert "major_updates" in classes, (old, new)
            assert "unclassified" not in classes, (old, new)
        malformed = '{"dependencies":{"keep":"1.0.0"},"overrides":[]}'
        classes = self._classify(
            self._content_facts(
                "package.json", '{"dependencies":{"keep":"1.0.0"}}', malformed
            )
        )
        assert "unclassified" in classes

    def test_npm_override_dot_parent_attribution_and_dollar_references(self):
        # "." attaches to its parent override name, not a literal "." key.
        parent_old = '{"overrides":{"foo":{".":"1.0.0"}}}'
        parent_new = '{"overrides":{"foo":"2.0.0"}}'
        classes = self._classify(
            self._content_facts("package.json", parent_old, parent_new)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes
        # "$ref" values are versionless references, accepted without a mismatch.
        ref_old = '{"overrides":{"foo":"$bar","bar":"1.0.0"}}'
        ref_new = '{"overrides":{"foo":"$baz","bar":"1.0.0"}}'
        classes = self._classify(
            self._content_facts("package.json", ref_old, ref_new)
        )
        assert "major_updates" not in classes
        assert "unclassified" not in classes
        res_old = '{"resolutions":{"**/foo":"$bar"}}'
        res_new = '{"resolutions":{"**/foo":"$baz"}}'
        classes = self._classify(
            self._content_facts("package.json", res_old, res_new)
        )
        assert "major_updates" not in classes
        assert "unclassified" not in classes
        dot_ref_old = '{"overrides":{"foo":{".":"$bar"}}}'
        dot_ref_new = '{"overrides":{"foo":{".":"$baz"}}}'
        pairs, bad = auto_mode._parse_npm_content(dot_ref_old)
        assert bad is False and pairs.get("foo") == [None]
        classes = self._classify(
            self._content_facts("package.json", dot_ref_old, dot_ref_new)
        )
        assert "unclassified" not in classes

    def test_cargo_patch_and_replace_dependencies(self):
        cases = (
            (
                '[patch.crates-io]\nserde = "1.0"\n',
                '[patch.crates-io]\nserde = "2.0"\n',
            ),
            (
                '[patch.crates-io.serde]\nversion = "1.0"\n',
                '[patch.crates-io.serde]\nversion = "2.0"\n',
            ),
            (
                '[patch."https://github.com/example/index"]\nfoo = "1.0"\n',
                '[patch."https://github.com/example/index"]\nfoo = "2.0"\n',
            ),
            (
                '[replace]\n"foo:1.0.0" = { path = "vendor/foo" }\n',
                '[replace]\n"foo:2.0.0" = { path = "vendor/foo" }\n',
            ),
        )
        for old, new in cases:
            classes = self._classify(self._content_facts("Cargo.toml", old, new))
            assert "major_updates" in classes, (old, new)
            assert "unclassified" not in classes, (old, new)

    def test_nested_pyproject_build_system_requires_detect_major(self):
        old = (
            '[build-system]\nrequires = ["setuptools>=61.0", "wheel"]\n'
            'build-backend = "setuptools.build_meta"\n'
        )
        new = (
            '[build-system]\nrequires = ["setuptools>=70.0", "wheel"]\n'
            'build-backend = "setuptools.build_meta"\n'
        )
        classes = self._classify(
            self._content_facts("nested/pkg/pyproject.toml", old, new)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes

    def test_pnpm_nested_dependency_named_version_does_not_mask_major(self):
        old = (
            "lockfileVersion: '6.0'\npackages:\n"
            "  /foo@1.0.0:\n    dependencies:\n      version: 0.5.0\n"
        )
        new = (
            "lockfileVersion: '6.0'\npackages:\n"
            "  /foo@2.0.0:\n    dependencies:\n      version: 0.5.0\n"
        )
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", old, new)
        )
        assert "major_updates" in classes
        assert "unclassified" in classes
        own_version_old = (
            "lockfileVersion: '6.0'\npackages:\n"
            "  foo@1.0.0:\n    version: 1.0.0\n"
        )
        own_version_new = (
            "lockfileVersion: '6.0'\npackages:\n"
            "  foo@2.0.0:\n    version: 2.0.0\n"
        )
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", own_version_old, own_version_new)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes

    def test_pnpm_header_version_is_canonical_over_direct_version_line(self):
        one_sided_old = (
            "lockfileVersion: '6.0'\npackages:\n"
            "  /foo@1.0.0:\n    version: 1.0.0\n"
        )
        one_sided_new = (
            "lockfileVersion: '6.0'\npackages:\n"
            "  /foo@2.0.0:\n    version: 1.0.0\n"
        )
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", one_sided_old, one_sided_new)
        )
        assert "unclassified" in classes
        old_side_mismatch = self._classify(
            self._content_facts(
                "pnpm-lock.yaml",
                "lockfileVersion: '6.0'\npackages:\n"
                "  /foo@1.0.0:\n    version: 2.0.0\n",
                "lockfileVersion: '6.0'\npackages:\n"
                "  /foo@2.0.0:\n    version: 2.0.0\n",
            )
        )
        assert "unclassified" in old_side_mismatch
        both_sided_old = (
            "lockfileVersion: '6.0'\npackages:\n"
            "  /foo@1.0.0:\n    version: 2.0.0\n"
        )
        both_sided_new = (
            "lockfileVersion: '6.0'\npackages:\n"
            "  /foo@2.0.0:\n    version: 1.0.0\n"
        )
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", both_sided_old, both_sided_new)
        )
        assert "unclassified" in classes
        matching = self._classify(
            self._content_facts(
                "pnpm-lock.yaml",
                "lockfileVersion: '6.0'\npackages:\n"
                "  /foo@1.0.0:\n    version: 1.0.0\n",
                "lockfileVersion: '6.0'\npackages:\n"
                "  /foo@2.0.0:\n    version: 2.0.0\n",
            )
        )
        assert "unclassified" not in matching
        assert "major_updates" in matching
        headerless = self._classify(
            self._content_facts(
                "pnpm-lock.yaml",
                "lockfileVersion: '6.0'\npackages:\n"
                "  foo@link:../foo:\n    version: 1.0.0\n",
                "lockfileVersion: '6.0'\npackages:\n"
                "  foo@link:../foo:\n    version: 2.0.0\n",
            )
        )
        assert "unclassified" not in headerless
        assert "major_updates" in headerless

    def test_pnpm_malformed_slash_header_fails_closed(self):
        old = (
            "lockfileVersion: '6.0'\npackages:\n"
            "  /foo/1.0.0:\n    resolution: {integrity: sha512-old}\n"
            "  /bar/1.0.0:\n    version: 1.0.0\n"
        )
        new = (
            "lockfileVersion: '6.0'\npackages:\n"
            "  /foo/abc:\n    resolution: {integrity: sha512-old}\n"
            "  /bar/1.0.0:\n    version: 1.0.0\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(new)
        assert bad is True
        assert pairs == {"bar": ["1.0.0"]}
        classes = self._classify(self._content_facts("pnpm-lock.yaml", old, new))
        assert "unclassified" in classes

    def test_pnpm_v5_peer_suffix_keys_parse_base_name_and_version(self):
        cases = (
            ("/foo/1.2.3_peer@2.0.0", "/foo/2.0.0_peer@2.0.0"),
            ("/foo@1.2.3_peer@2.0.0", "/foo@2.0.0_peer@2.0.0"),
            ("foo@1.2.3(peer@2.0.0)", "foo@2.0.0(peer@2.0.0)"),
        )
        for old_key, new_key in cases:
            old = (
                "lockfileVersion: 5.4\npackages:\n"
                f"  {old_key}:\n    resolution: {{integrity: old}}\n"
                "  /other/1.0.0:\n    resolution: {integrity: other}\n"
            )
            new = (
                "lockfileVersion: 5.4\npackages:\n"
                f"  {new_key}:\n    resolution: {{integrity: new}}\n"
                "  /other/1.0.0:\n    resolution: {integrity: other}\n"
            )
            pairs, bad = auto_mode._parse_pnpm_content(new)
            assert bad is False, new_key
            assert pairs == {"foo": ["2.0.0"], "other": ["1.0.0"]}, new_key
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", old, new)
            )
            assert "major_updates" in classes, new_key
            assert "unclassified" not in classes, new_key

    def test_pnpm_bare_package_header_with_indented_version_parses(self):
        old = (
            "lockfileVersion: '6.0'\npackages:\n"
            "  foo:\n    version: 1.2.3\n"
            "  other:\n    version: 1.0.0\n"
        )
        new = (
            "lockfileVersion: '6.0'\npackages:\n"
            "  foo:\n    version: 2.0.0\n"
            "  other:\n    version: 1.0.0\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(new)
        assert bad is False
        assert pairs == {"foo": ["2.0.0"], "other": ["1.0.0"]}
        classes = self._classify(self._content_facts("pnpm-lock.yaml", old, new))
        assert "major_updates" in classes
        assert "unclassified" not in classes
        missing_version = (
            "lockfileVersion: '6.0'\npackages:\n"
            "  foo:\n    resolution: {integrity: x}\n"
        )
        _, bad = auto_mode._parse_pnpm_content(missing_version)
        assert bad is True

    def test_indented_yarn_headers_parse_and_flag_bump_or_unclassified(self):
        old = (
            "  foo@^1.0.0:\n    version \"1.2.3\"\n"
            "  other@^1.0.0:\n    version \"1.0.0\"\n"
        )
        new = (
            "  foo@^2.0.0:\n    version \"2.0.0\"\n"
            "  other@^1.0.0:\n    version \"1.0.0\"\n"
        )
        classes = self._classify(self._content_facts("yarn.lock", old, new))
        assert "major_updates" in classes
        assert "unclassified" not in classes
        malformed = "  foo@^2.0.0:\n"
        classes = self._classify(self._content_facts("yarn.lock", old, malformed))
        assert "unclassified" in classes
        assert classes != []

    def test_pnpm_importers_scoped_deps_workspace_keys_and_major_bump(self):
        base = (
            "lockfileVersion: '9.0'\n"
            "importers:\n"
            "  .:\n"
            "    dependencies:\n"
            "      '@babel/core':\n"
            "        specifier: ^7.22.0\n"
            "        version: 7.22.0\n"
            "      lodash:\n"
            "        specifier: ^4.17.21\n"
            "        version: 4.17.21\n"
            "      local-pkg:\n"
            "        specifier: link:../local\n"
            "        version: link:../local\n"
            "  packages/web:\n"
            "    dependencies:\n"
            "      '@babel/core':\n"
            "        specifier: ^7.22.0\n"
            "        version: 7.22.0\n"
            "packages:\n"
            "  '@babel/core@7.22.0':\n"
            "    resolution: {integrity: sha512-abc}\n"
            "  lodash@4.17.21:\n"
            "    resolution: {integrity: sha512-def}\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(base)
        assert bad is False
        assert "@babel" not in pairs
        assert "@babel/core" in pairs and "lodash" in pairs
        assert pairs["local-pkg"] == [None]
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", base, base)
        )
        assert classes == []
        bump = base.replace("7.22.0", "8.0.0")
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", base, bump)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes
        importer_bump = base.replace(
            "        version: 7.22.0\n", "        version: 8.0.0\n", 1
        )
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", base, importer_bump)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes

    def test_pnpm_strict_slash_form_validation(self):
        for key in ("/foo/abc/1.0.0", "/foo/1.0.0/extra", "/foo bar/1.0.0"):
            lock = (
                "lockfileVersion: '6.0'\npackages:\n"
                f"  {key}:\n    resolution: {{integrity: x}}\n"
                "  /other/1.0.0:\n    version: 1.0.0\n"
            )
            pairs, bad = auto_mode._parse_pnpm_content(lock)
            assert bad is True, key
            assert "foo" not in pairs, key
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", lock, lock)
            )
            assert "unclassified" in classes, key
            assert auto_mode._pnpm_package_header(key)[3] is True, key
        assert auto_mode._pnpm_package_header("/foo/1.2.3") == (
            "foo",
            "1.2.3",
            True,
            False,
        )
        assert auto_mode._pnpm_package_header("/@scope/name/1.2.3") == (
            "@scope/name",
            "1.2.3",
            True,
            False,
        )
        assert auto_mode._pnpm_package_header("name@1.2.3") == (
            "name",
            "1.2.3",
            True,
            False,
        )
        assert auto_mode._pnpm_package_header("@scope/name@1.2.3") == (
            "@scope/name",
            "1.2.3",
            True,
            False,
        )

    def test_legal_pep508_requirements_syntax(self):
        path = "pact-plugin/telegram/requirements.txt"
        cases = (
            ("requests>=2.31, <3", "requests>=2.31, <4", True),
            ("requests>=2.31, <3", "requests>=2.31, <3", False),
            ("requests [security]>=2.31", "requests [security]>=3.0", True),
            ("requests==2.31.0  # pinned", "requests==3.0.0  # pinned", True),
            ("requests==2.31.0  # pinned", "requests==2.31.1  # pinned", False),
        )
        for old_line, new_line, expect_major in cases:
            facts = _facts(
                files=[_file(path)],
                paths=[path],
                numstat={path: {"added": 1, "deleted": 1, "binary": False}},
                added_lines={path: [new_line]},
                deleted_lines={path: [old_line]},
            )
            classes = self._classify(facts)
            assert ("major_updates" in classes) == expect_major, (
                old_line,
                new_line,
            )
            assert "unclassified" not in classes, (old_line, new_line)
        pairs, ok = auto_mode._parse_manifest_line(
            "requests>=2.31, <3", "requirements"
        )
        assert ok is True and [name for name, _ in pairs] == ["requests"]
        pairs, ok = auto_mode._parse_manifest_line(
            "requests [security]>=2.31", "requirements"
        )
        assert ok is True and [name for name, _ in pairs] == ["requests"]
        pairs, ok = auto_mode._parse_manifest_line(
            "requests==2.31.0  # pinned", "requirements"
        )
        assert ok is True and pairs == [("requests", "2.31.0")]
        for old_item, new_item in (
            ("requests>=2.31, <3", "requests>=2.31, <4"),
            ("requests [security]>=2.31", "requests [security]>=3.0"),
        ):
            old_doc = f'[project]\ndependencies = ["{old_item}"]\n'
            new_doc = f'[project]\ndependencies = ["{new_item}"]\n'
            classes = self._classify(
                self._content_facts("pyproject.toml", old_doc, new_doc)
            )
            assert "major_updates" in classes, (old_item, new_item)
            assert "unclassified" not in classes, (old_item, new_item)

    def test_round13_pep508_parentheses_and_unspaced_direct_url(self):
        pairs, ok = auto_mode._parse_requirement_item("requests (>=2.0)")
        assert ok is True and [name for name, _ in pairs] == ["requests"]
        pairs, ok = auto_mode._parse_manifest_line("requests (>=2.0)", "requirements")
        assert ok is True and [name for name, _ in pairs] == ["requests"]
        for line in (
            "foo@https://example.com/foo.whl",
            "foo @ https://example.com/foo.whl",
        ):
            pairs, ok = auto_mode._parse_manifest_line(line, "requirements")
            assert ok is True and [name for name, _ in pairs] == ["foo"], line
            pairs, ok = auto_mode._parse_requirement_item(line)
            assert ok is True and [name for name, _ in pairs] == ["foo"], line
        old = '[project]\ndependencies = ["requests (>=2.0)"]\n'
        new = '[project]\ndependencies = ["requests (>=3.0)"]\n'
        classes = self._classify(
            self._content_facts("app/pyproject.toml", old, new)
        )
        assert "major_updates" in classes and "unclassified" not in classes
        assert self._classify(
            self._content_facts("app/pyproject.toml", old, old)
        ) == []
        path = "pact-plugin/telegram/requirements.txt"
        facts = _facts(
            files=[_file(path)],
            paths=[path],
            numstat={path: {"added": 1, "deleted": 1, "binary": False}},
            added_lines={path: ["requests (>=3.0)"]},
            deleted_lines={path: ["requests (>=2.0)"]},
        )
        classes = self._classify(facts)
        assert "major_updates" in classes and "unclassified" not in classes

    def test_poetry_inline_legal_fields_and_unknown_rejection(self):
        old = (
            "[tool.poetry.dependencies]\n"
            'foo = { version = "^1", extras = ["x"], '
            'markers = "python_version >= \'3.8\'", python = "^3.8", '
            "allow-prereleases = true }\n"
        )
        new = old.replace('version = "^1"', 'version = "^2"')
        classes = self._classify(
            self._content_facts("pyproject.toml", old, new)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes
        unknown = (
            "[tool.poetry.dependencies]\n"
            'foo = { version = "^2", extras = ["x"], bogus = "y" }\n'
        )
        classes = self._classify(
            self._content_facts("pyproject.toml", old, unknown)
        )
        assert "unclassified" in classes

    def test_go_mod_godebug_and_tool_directives_do_not_fail(self):
        old = (
            "module example.com/m\n\ngo 1.24\n\n"
            "godebug default=go1.21\n\n"
            "tool example.com/tool\n\n"
            "tool (\n\texample.com/othertool\n)\n\n"
            "require (\n\texample.com/a v1.5.0\n)\n"
        )
        new = old.replace("example.com/a v1.5.0", "example.com/a v2.0.0")
        classes = self._classify(self._content_facts("go.mod", old, new))
        assert "major_updates" in classes
        assert "unclassified" not in classes
        same = self._classify(self._content_facts("go.mod", old, old))
        assert "major_updates" not in same
        assert "unclassified" not in same

    def test_recursive_tool_dependency_tables_and_dynamic_fail_closed(self):
        hatch_old = (
            '[tool.hatch.envs.default]\ndependencies = ["foo>=1.0"]\n'
        )
        hatch_new = (
            '[tool.hatch.envs.default]\ndependencies = ["foo>=2.0"]\n'
        )
        classes = self._classify(
            self._content_facts("pyproject.toml", hatch_old, hatch_new)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes
        group_old = '[tool.poetry.group.dev.dependencies]\nbar = "^1.0"\n'
        group_new = '[tool.poetry.group.dev.dependencies]\nbar = "^2.0"\n'
        classes = self._classify(
            self._content_facts("pyproject.toml", group_old, group_new)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes
        dep_groups_old = (
            '[tool.foo]\ndependency-groups = {dev = ["bar>=1"]}\n'
        )
        dep_groups_new = (
            '[tool.foo]\ndependency-groups = {dev = ["bar>=2"]}\n'
        )
        classes = self._classify(
            self._content_facts("pyproject.toml", dep_groups_old, dep_groups_new)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes
        dynamic = (
            "[tool.setuptools.dynamic]\n"
            'dependencies = {file = ["requirements.txt"]}\n'
        )
        pairs, bad = auto_mode._parse_toml_content(dynamic)
        assert bad is True and pairs == {}
        classes = self._classify(
            self._content_facts("pyproject.toml", dynamic, dynamic)
        )
        assert "unclassified" in classes

    def test_round11_hatch_extra_dependencies_and_pdm_groups(self):
        hatch_old = (
            '[tool.hatch.envs.default]\nextra-dependencies = ["foo>=1.0"]\n'
        )
        hatch_new = (
            '[tool.hatch.envs.default]\nextra-dependencies = ["foo>=2.0"]\n'
        )
        classes = self._classify(
            self._content_facts("app/pyproject.toml", hatch_old, hatch_new)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes
        override_old = (
            "[[tool.hatch.envs.default.overrides]]\n"
            'extra-dependencies = ["foo>=1.0"]\n'
        )
        override_new = (
            "[[tool.hatch.envs.default.overrides]]\n"
            'extra-dependencies = ["foo>=2.0"]\n'
        )
        classes = self._classify(
            self._content_facts("pyproject.toml", override_old, override_new)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes
        pdm_old = '[tool.pdm.dev-dependencies]\ntest = ["bar>=1"]\n'
        pdm_new = '[tool.pdm.dev-dependencies]\ntest = ["bar>=2"]\n'
        classes = self._classify(
            self._content_facts("pyproject.toml", pdm_old, pdm_new)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes
        clean = self._classify(
            self._content_facts("pyproject.toml", pdm_old, pdm_old)
        )
        assert "major_updates" not in clean and "unclassified" not in clean
        dynamic = (
            "[tool.setuptools.dynamic]\n"
            'dependencies = {file = ["requirements.txt"]}\n'
        )
        classes = self._classify(
            self._content_facts("pyproject.toml", dynamic, dynamic)
        )
        assert "unclassified" in classes

    def test_round12_pdm_editable_entries_are_versionless(self):
        table = (
            "[tool.pdm.dev-dependencies]\n"
            "dev = [\n"
            '    "-e file:///${PROJECT_ROOT}/foo",\n'
            '    "-e bar",\n'
            '    "--editable baz",\n'
            '    "--editable=qux",\n'
            '    "pinned==1.0.0",\n'
            "]\n"
        )
        pairs, bad = auto_mode._parse_toml_content(table)
        assert bad is False
        assert pairs["foo"] == [None]
        assert pairs["bar"] == [None]
        assert pairs["baz"] == [None]
        assert pairs["qux"] == [None]
        assert pairs["pinned"] == ["1.0.0"]
        classes = self._classify(
            self._content_facts("app/pyproject.toml", table, table)
        )
        assert classes == []
        bumped = table.replace("pinned==1.0.0", "pinned==2.0.0")
        classes = self._classify(
            self._content_facts("app/pyproject.toml", table, bumped)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes

    def test_round12_hatch_env_dependency_groups_selector_skipped(self):
        selector = (
            '[tool.hatch.envs.default]\ndependency-groups = ["test", "lint"]\n'
        )
        pairs, bad = auto_mode._parse_toml_content(selector)
        assert pairs == {}
        assert bad is False
        classes = self._classify(
            self._content_facts("app/pyproject.toml", selector, selector)
        )
        assert classes == []
        top_old = '[dependency-groups]\ntest = ["foo==1.0.0"]\n'
        top_new = '[dependency-groups]\ntest = ["foo==2.0.0"]\n'
        pairs, bad = auto_mode._parse_toml_content(top_old)
        assert bad is False and pairs == {"foo": ["1.0.0"]}
        classes = self._classify(
            self._content_facts("app/pyproject.toml", top_old, top_new)
        )
        assert "major_updates" in classes and "unclassified" not in classes
        nested_old = '[tool.other]\ndependency-groups = ["bar==1.0.0"]\n'
        nested_new = '[tool.other]\ndependency-groups = ["bar==2.0.0"]\n'
        pairs, bad = auto_mode._parse_toml_content(nested_old)
        assert bad is False and pairs == {"bar": ["1.0.0"]}
        classes = self._classify(
            self._content_facts("app/pyproject.toml", nested_old, nested_new)
        )
        assert "major_updates" in classes and "unclassified" not in classes
        env_deps = '[tool.hatch.envs.default]\ndependencies = ["baz==1.0.0"]\n'
        pairs, bad = auto_mode._parse_toml_content(env_deps)
        assert bad is False and pairs == {"baz": ["1.0.0"]}

    def test_round11_pnpm_specifiers_and_scoped_peer_slash_suffixes(self):
        base = (
            "lockfileVersion: 5.4\n"
            "specifiers:\n"
            "  foo: ^1.0.0\n"
            "packages:\n"
            "  /foo/1.0.0:\n    resolution: {integrity: old}\n"
            "  /other/1.0.0:\n    resolution: {integrity: other}\n"
        )
        bump = base.replace("^1.0.0", "^2.0.0").replace(
            "/foo/1.0.0", "/foo/2.0.0"
        )
        pairs, bad = auto_mode._parse_pnpm_content(bump)
        assert bad is False
        assert pairs == {"foo": ["2.0.0"], "other": ["1.0.0"]}
        classes = self._classify(self._content_facts("pnpm-lock.yaml", base, bump))
        assert "major_updates" in classes and "unclassified" not in classes
        unchanged = self._classify(
            self._content_facts("pnpm-lock.yaml", base, base)
        )
        assert unchanged == []
        for old_key, new_key in (
            ("/foo/1.2.3_@scope/bar@2.0.0", "/foo/2.0.0_@scope/bar@2.0.0"),
            ("/foo/1.2.3(@scope/bar@2.0.0)", "/foo/2.0.0(@scope/bar@2.0.0)"),
        ):
            old = (
                "lockfileVersion: 5.4\npackages:\n"
                f"  {old_key}:\n    resolution: {{integrity: old}}\n"
                "  /other/1.0.0:\n    resolution: {integrity: other}\n"
            )
            new = (
                "lockfileVersion: 5.4\npackages:\n"
                f"  {new_key}:\n    resolution: {{integrity: new}}\n"
                "  /other/1.0.0:\n    resolution: {integrity: other}\n"
            )
            pairs, bad = auto_mode._parse_pnpm_content(new)
            assert bad is False, new_key
            assert pairs == {"foo": ["2.0.0"], "other": ["1.0.0"]}, new_key
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", old, new)
            )
            assert "major_updates" in classes, new_key
            assert "unclassified" not in classes, new_key

    def test_round11_pnpm_importer_flow_map_and_misindent_fail_closed(self):
        block = (
            "lockfileVersion: '9.0'\nimporters:\n  .:\n    dependencies:\n"
            "      foo:\n        specifier: ^1.0.0\n        version: 1.0.0\n"
        )
        flow = (
            "lockfileVersion: '9.0'\nimporters:\n  .:\n"
            "    dependencies: {foo: 2.0.0}\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(flow)
        assert bad is True and pairs == {}
        classes = self._classify(self._content_facts("pnpm-lock.yaml", block, flow))
        assert "unclassified" in classes
        wrong_section = (
            "lockfileVersion: '9.0'\nimporters:\n  .:\n"
            "      dependencies:\n        foo:\n          version: 1.0.0\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(wrong_section)
        assert bad is True and pairs == {}
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", block, wrong_section)
        )
        assert "unclassified" in classes
        wrong_entry = (
            "lockfileVersion: '9.0'\nimporters:\n  .:\n"
            "    dependencies:\n    foo:\n      version: 1.0.0\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(wrong_entry)
        assert bad is True and pairs == {}
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", block, wrong_entry)
        )
        assert "unclassified" in classes
        pairs, bad = auto_mode._parse_pnpm_content(block)
        assert bad is False and pairs == {"foo": ["1.0.0"]}

    def test_round12_pnpm_unrecognised_shapes_fail_closed(self):
        old_packages = (
            "lockfileVersion: '6.0'\npackages:\n"
            "  /foo/1.0.0:\n    resolution: {integrity: old}\n"
        )
        inline_empty = "lockfileVersion: '6.0'\npackages:\n  /foo/2.0.0: {}\n"
        pairs, bad_flag = auto_mode._parse_pnpm_content(inline_empty)
        assert bad_flag is False
        assert pairs == {"foo": ["2.0.0"]}
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", old_packages, inline_empty)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes
        for content in (
            "lockfileVersion: '6.0'\npackages:\n"
            "  foo@2.0.0: {resolution: {integrity: new}}\n",
            "lockfileVersion: '6.0'\npackages:\n  /foo/2.0.0\n",
            "lockfileVersion: '6.0'\npackages:\n  - /foo/2.0.0\n",
            "lockfileVersion: '6.0'\npackages:\n  orphan\n",
        ):
            _, bad_flag = auto_mode._parse_pnpm_content(content)
            assert bad_flag is True, content
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", old_packages, content)
            )
            assert "unclassified" in classes, content
        old_snapshots = (
            "lockfileVersion: '9.0'\nsnapshots:\n"
            "  foo@1.0.0:\n    resolution: {integrity: old}\n"
        )
        inline_snapshot = "lockfileVersion: '9.0'\nsnapshots:\n  foo@2.0.0: {}\n"
        pairs, bad_flag = auto_mode._parse_pnpm_content(inline_snapshot)
        assert bad_flag is False
        assert pairs == {"foo": ["2.0.0"]}
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", old_snapshots, inline_snapshot)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes
        old_v9 = (
            "lockfileVersion: '9.0'\nimporters:\n  .:\n    dependencies:\n"
            "      foo:\n        specifier: ^1.0.0\n        version: 1.0.0\n"
            "packages:\n  foo@1.0.0:\n    resolution: {integrity: old}\n"
        )
        pairs, bad_flag = auto_mode._parse_pnpm_content(old_v9)
        assert bad_flag is False
        assert pairs["foo"] == ["1.0.0", "1.0.0"]
        for content in (
            "lockfileVersion: '9.0'\nimporters:\n"
            "  .: {dependencies: {foo: 2.0.0}}\n",
            "lockfileVersion: '9.0'\nimporters: "
            "{'.': {dependencies: {foo: 2.0.0}}}\n",
            "lockfileVersion: '9.0'\nimporters:\n  .:\n    dependencies:\n"
            "      foo:\n        specifier: ^1.0.0\n        version: 1.0.0\n"
            "  orphan\n",
            "lockfileVersion: '9.0'\nimporters:\n  .:\n    dependencies:\n"
            "      foo:\n        specifier: ^1.0.0\n        version: 1.0.0\n"
            "      bar\n",
            "lockfileVersion: '9.0'\nimporters:\n  .:\n    dependencies:\n"
            "      foo: {specifier: ^1.0.0, version: 2.0.0}\n",
        ):
            _, bad_flag = auto_mode._parse_pnpm_content(content)
            assert bad_flag is True, content
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", old_v9, content)
            )
            assert "unclassified" in classes, content

    def test_round12_scoped_peer_suffix_strip_on_scoped_slash_header(self):
        key = "/@scope/name/1.2.3_@peer/other@2.0.0"
        assert auto_mode._pnpm_package_header(key) == (
            "@scope/name",
            "1.2.3",
            True,
            False,
        )
        old = (
            "lockfileVersion: 5.4\npackages:\n"
            f"  {key}:\n    resolution: {{integrity: old}}\n"
            "  /other/1.0.0:\n    resolution: {integrity: other}\n"
        )
        new = old.replace("1.2.3_@peer/other@2.0.0", "2.0.0_@peer/other@2.0.0")
        pairs, bad = auto_mode._parse_pnpm_content(new)
        assert bad is False
        assert pairs["@scope/name"] == ["2.0.0"]
        classes = self._classify(self._content_facts("pnpm-lock.yaml", old, new))
        assert "major_updates" in classes
        assert "unclassified" not in classes

    def test_round13_pnpm_v6_metadata_inline_and_block_lists_stay_clean(self):
        base = (
            "lockfileVersion: '6.0'\n"
            "dependencies:\n"
            "  foo:\n    specifier: ^1.0.0\n    version: 1.0.0\n"
            "  baz:\n    specifier: ^1.0.0\n    version: 1.0.0\n"
            "packages:\n"
            "  /foo@1.0.0:\n"
            "    resolution: {integrity: sha512-foo}\n"
            "    engines: {node: '>=18'}\n"
            "    os:\n      - linux\n"
            "    cpu: [x64]\n"
            "    bundledDependencies:\n      - bar\n"
            "    transitivePeerDependencies:\n      - supports-color\n"
            "    peerDependencies:\n      react: ^18.0.0\n"
            "    peerDependenciesMeta:\n      react:\n        optional: true\n"
            "  /baz@1.0.0:\n"
            "    resolution: {integrity: sha512-baz}\n"
            "    os: [darwin, linux]\n"
            "    transitivePeerDependencies: [supports-color]\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(base)
        assert bad is False
        assert pairs == {"foo": ["1.0.0"], "baz": ["1.0.0"]}
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", base, base)
        )
        assert classes == []
        minor = base.replace("1.0.0", "1.0.1")
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", base, minor)
        )
        assert "unclassified" not in classes
        assert "major_updates" not in classes
        major = base.replace("1.0.0", "2.0.0")
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", base, major)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes

    def test_round13_pnpm_top_level_and_nested_block_fail_closed(self):
        old_pkg = (
            "lockfileVersion: '6.0'\npackages:\n"
            "  /foo/1.0.0:\n    resolution: {integrity: old}\n"
        )
        for bad_text in (
            "lockfileVersion: '6.0'\nfoo@2.0.0: {}\n",
            "lockfileVersion: '6.0'\n'foo@2.0.0': {}\n",
            "lockfileVersion: '6.0'\n"
            "foo@2.0.0: {resolution: {integrity: new}}\n",
            "lockfileVersion: '6.0'\nmystery: x\n",
            "lockfileVersion: '6.0'\ndependencies: {foo: 2.0.0}\n",
            "lockfileVersion: '6.0'\npackages:\n  /foo@1.0.0:\n"
            "    resolution: {integrity: old}\n    mystery:\n      a: 1\n",
            "lockfileVersion: '6.0'\npackages:\n  /foo@1.0.0:\n"
            "    resolution: {integrity: old}\n      dependencies:\n"
            "        bar: 1.0.0\n",
        ):
            _, bad = auto_mode._parse_pnpm_content(bad_text)
            assert bad is True, bad_text
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", old_pkg, bad_text)
            )
            assert "unclassified" in classes, bad_text
        valid = (
            "lockfileVersion: '6.0'\npackages:\n  /foo@1.0.0:\n"
            "    resolution: {integrity: old}\n"
            "    dependencies:\n      bar: 1.0.0\n"
            "    optionalDependencies:\n      baz: 1.0.0\n"
            "    peerDependencies:\n      react: ^18.0.0\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(valid)
        assert bad is False
        assert pairs == {"foo": ["1.0.0"]}

    def test_round13_pnpm_valid_v9_v5_and_workspace_importers_clean(self):
        complex_v9 = (
            "lockfileVersion: '9.0'\n"
            "settings:\n  autoInstallPeers: true\n"
            "importers:\n  .:\n    dependencies:\n"
            "      foo:\n        specifier: ^1.0.0\n        version: 1.0.0\n"
            "    dependenciesMeta:\n      foo:\n        injected: true\n"
            "packages:\n  foo@1.0.0:\n"
            "    resolution: {integrity: sha512-x}\n"
            "    engines: {node: '>=18'}\n"
            "    peerDependenciesMeta:\n      react:\n        optional: true\n"
            "snapshots:\n  foo@1.0.0: {}\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(complex_v9)
        assert bad is False
        assert self._classify(
            self._content_facts("pnpm-lock.yaml", complex_v9, complex_v9)
        ) == []
        flat = (
            "lockfileVersion: 5.4\n"
            "specifiers:\n  foo: ^1.0.0\n"
            "packages:\n"
            "  /foo/1.0.0:\n    resolution: {integrity: old}\n"
            "  /other/1.0.0:\n    resolution: {integrity: other}\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(flat)
        assert bad is False
        assert pairs == {"foo": ["1.0.0"], "other": ["1.0.0"]}
        workspace = (
            "lockfileVersion: 5.4\n"
            "importers:\n"
            "  .:\n"
            "    specifiers:\n      foo: ^1.0.0\n"
            "    dependencies: {}\n"
            "  packages/a:\n"
            "    specifiers: {}\n"
            "    dependencies: {}\n"
            "packages:\n"
            "  /foo/1.0.0:\n    resolution: {integrity: old}\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(workspace)
        assert bad is False
        assert pairs["foo"] == ["1.0.0"]
        assert self._classify(
            self._content_facts("pnpm-lock.yaml", workspace, workspace)
        ) == []

    def test_round13_patch_peer_qualified_descriptor_uses_package_version(self):
        spec = "patch:foo@npm%3A11.1.0%28react%4018.2.0%29#./foo.patch"
        assert auto_mode._version_from_spec(spec) == (True, "11.1.0")
        old = '{"dependencies":{"foo":"%s"}}' % spec
        new = (
            '{"dependencies":{"foo":'
            '"patch:foo@npm%3A12.0.0%28react%4018.2.0%29#./foo.patch"}}'
        )
        classes = self._classify(self._content_facts("package.json", old, new))
        assert "major_updates" in classes
        assert "unclassified" not in classes
        same = (
            '{"dependencies":{"foo":'
            '"patch:foo@npm%3A11.1.0%28react%4018.2.0%29#./other.patch"}}'
        )
        for left, right in ((old, same), (same, old)):
            classes = self._classify(
                self._content_facts("package.json", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes

    def test_round11_catalog_and_patch_specs(self):
        old = (
            '{\n "dependencies": {\n'
            '  "foo": "catalog:",\n'
            '  "bar": "catalog:default",\n'
            '  "baz": "patch:baz@1.0.0#abc",\n'
            '  "qux": "^1.0.0"\n'
            " }\n}\n"
        )
        new = old.replace('"qux": "^1.0.0"', '"qux": "^1.1.0"')
        pairs, bad = auto_mode._parse_npm_content(new)
        assert bad is False
        assert pairs["foo"] == [None]
        assert pairs["bar"] == [None]
        assert pairs["baz"] == ["1.0.0"]
        classes = self._classify(self._content_facts("package.json", old, new))
        assert "unclassified" not in classes
        assert "major_updates" not in classes
        major = old.replace('"qux": "^1.0.0"', '"qux": "^2.0.0"')
        classes = self._classify(self._content_facts("package.json", old, major))
        assert "major_updates" in classes and "unclassified" not in classes

    def test_round12_patch_specs_parse_descriptor_versions(self):
        old = (
            '{"dependencies":{"left-pad":'
            '"patch:left-pad@1.0.0#./my-patch.patch"}}'
        )
        new = (
            '{"dependencies":{"left-pad":'
            '"patch:left-pad@2.0.0#./my-patch.patch"}}'
        )
        classes = self._classify(self._content_facts("package.json", old, new))
        assert "major_updates" in classes
        assert "unclassified" not in classes
        same = (
            '{"dependencies":{"left-pad":'
            '"patch:left-pad@1.0.0#./other.patch"}}'
        )
        for left, right in ((old, same), (same, old)):
            classes = self._classify(
                self._content_facts("package.json", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        encoded_old = (
            '{"dependencies":{"foo":"patch:foo@npm%3A11.1.0#./foo.patch'
            '::version=11.1.0&hash=old"}}'
        )
        encoded_new = (
            '{"dependencies":{"foo":"patch:foo@npm%3A12.0.0#./foo.patch'
            '::version=12.0.0&hash=new"}}'
        )
        classes = self._classify(
            self._content_facts("package.json", encoded_old, encoded_new)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes
        assert auto_mode._version_from_spec("catalog:") == (True, None)
        assert auto_mode._version_from_spec("catalog:default") == (True, None)
        assert auto_mode._version_from_spec(
            "patch:foo@npm%3A%5E11.1.0#./foo.patch"
        ) == (True, "11.1.0")
        assert auto_mode._version_from_spec("patch:foo#./foo.patch") == (
            True,
            None,
        )

    def test_multiset_comparison_ignores_unchanged_versions(self):
        old = (
            'version = 3\n\n[[package]]\nname = "syn"\nversion = "1.0.109"\n\n'
            '[[package]]\nname = "syn"\nversion = "2.0.50"\n\n'
            '[[package]]\nname = "serde"\nversion = "1.0.1"\n'
        )
        new = (
            'version = 3\n\n[[package]]\nname = "syn"\nversion = "1.0.109"\n\n'
            '[[package]]\nname = "syn"\nversion = "2.0.51"\n\n'
            '[[package]]\nname = "serde"\nversion = "1.0.2"\n'
        )
        classes = self._classify(self._content_facts("Cargo.lock", old, new))
        assert "major_updates" not in classes
        assert "unclassified" not in classes
        reordered = (
            'version = 3\n\n[[package]]\nname = "syn"\nversion = "2.0.50"\n\n'
            '[[package]]\nname = "syn"\nversion = "1.0.109"\n'
        )
        original = (
            'version = 3\n\n[[package]]\nname = "syn"\nversion = "1.0.109"\n\n'
            '[[package]]\nname = "syn"\nversion = "2.0.50"\n'
        )
        classes = self._classify(
            self._content_facts("Cargo.lock", original, reordered)
        )
        assert "major_updates" not in classes
        assert "unclassified" not in classes
        yarn_old = (
            '# yarn lockfile v1\n\nfoo@^1.0.0:\n  version "1.2.0"\n\n'
            'foo@^2.0.0:\n  version "2.0.0"\n'
        )
        yarn_new = (
            '# yarn lockfile v1\n\nfoo@^1.0.0:\n  version "1.2.0"\n\n'
            'foo@^2.0.0:\n  version "2.0.0"\n\nbaz@^1.0.0:\n  version "1.0.0"\n'
        )
        classes = self._classify(
            self._content_facts("yarn.lock", yarn_old, yarn_new)
        )
        assert "major_updates" not in classes
        assert "unclassified" not in classes
        npm_old = (
            '{"dependencies":{"foo":"^1.0.0"},"devDependencies":{"foo":"^5.0.0"},'
            '"version":"1.0.0"}'
        )
        npm_new = (
            '{"dependencies":{"foo":"^1.0.0"},"devDependencies":{"foo":"^5.0.0"},'
            '"version":"1.0.1"}'
        )
        classes = self._classify(
            self._content_facts("package.json", npm_old, npm_new)
        )
        assert "major_updates" not in classes
        assert "unclassified" not in classes

    def test_go_vn_and_hoisted_package_lock_pairings(self):
        go_old = (
            "module m\n\ngo 1.22\n\nrequire (\n"
            "\tgithub.com/a/b v1.2.0\n"
            "\tgithub.com/c/d v1.0.0\n)\n"
        )
        go_new = (
            "module m\n\ngo 1.22\n\nrequire (\n"
            "\tgithub.com/a/b/v2 v2.0.0\n"
            "\tgithub.com/c/d v1.0.0\n)\n"
        )
        classes = self._classify(self._content_facts("go.mod", go_old, go_new))
        assert "major_updates" in classes
        assert "unclassified" not in classes
        lock_old = (
            '{"lockfileVersion":3,"packages":{'
            '"node_modules/a":{"version":"1.0.0"},'
            '"node_modules/b":{"version":"1.0.0"}}}'
        )
        lock_new = (
            '{"lockfileVersion":3,"packages":{'
            '"node_modules/b":{"version":"1.0.0"},'
            '"node_modules/b/node_modules/a":{"version":"2.0.0"}}}'
        )
        classes = self._classify(
            self._content_facts("package-lock.json", lock_old, lock_new)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes

    def test_unpaired_versioned_identity_fails_closed_for_go_and_package_lock(self):
        go_old = (
            "module m\n\ngo 1.22\n\nrequire (\n"
            "\tgithub.com/a/b v1.0.0\n"
            "\tgithub.com/c/d v1.0.0\n)\n"
        )
        go_new = (
            "module m\n\ngo 1.22\n\nrequire (\n"
            "\tgithub.com/x/y v2.0.0\n"
            "\tgithub.com/c/d v1.0.0\n)\n"
        )
        classes = self._classify(self._content_facts("go.mod", go_old, go_new))
        assert "unclassified" in classes
        lock_old = (
            '{"lockfileVersion":3,"packages":{'
            '"node_modules/a":{"version":"1.0.0"},'
            '"node_modules/c":{"version":"1.0.0"}}}'
        )
        lock_new = (
            '{"lockfileVersion":3,"packages":{'
            '"node_modules/b":{"version":"2.0.0"},'
            '"node_modules/c":{"version":"1.0.0"}}}'
        )
        classes = self._classify(
            self._content_facts("package-lock.json", lock_old, lock_new)
        )
        assert "unclassified" in classes
        go_added = (
            "module m\n\ngo 1.22\n\nrequire (\n"
            "\tgithub.com/c/d v1.0.0\n"
            "\tgithub.com/x/y v2.0.0\n)\n"
        )
        go_base = (
            "module m\n\ngo 1.22\n\nrequire (\n"
            "\tgithub.com/c/d v1.0.0\n)\n"
        )
        classes = self._classify(
            self._content_facts("go.mod", go_base, go_added)
        )
        assert "major_updates" not in classes
        assert "unclassified" not in classes
        npm_old = '{"dependencies":{"foo":"^1.0.0","keep":"^1.0.0"}}'
        npm_new = '{"dependencies":{"bar":"^2.0.0","keep":"^1.0.0"}}'
        classes = self._classify(
            self._content_facts("package.json", npm_old, npm_new)
        )
        assert "major_updates" not in classes
        assert "unclassified" not in classes

    def test_unbounded_lower_bound_range_widening(self):
        old = '{"dependencies":{"foo":"^1.0.0"}}'
        for spec in (">=1.0.0", ">1.0.0", ">=1.0", "^1.0.0 || >=2.0.0"):
            new = '{"dependencies":{"foo":"%s"}}' % spec
            classes = self._classify(self._content_facts("package.json", old, new))
            assert "major_updates" in classes, spec
            assert "unclassified" not in classes, spec
        bounded = '{"dependencies":{"foo":">=1.0.0 <2.0.0"}}'
        classes = self._classify(
            self._content_facts("package.json", old, bounded)
        )
        assert "major_updates" not in classes
        assert "unclassified" not in classes
        classes = self._classify(
            self._content_facts(
                "Cargo.toml", '[dependencies]\nfoo = "1.0"\n',
                '[dependencies]\nfoo = ">=1.0"\n',
            )
        )
        assert "major_updates" in classes
        classes = self._classify(
            self._content_facts(
                "package.json",
                '{"dependencies":{"foo":">= 1.9.0"}}',
                '{"dependencies":{"foo":">= 2.0.0"}}',
            )
        )
        assert "major_updates" in classes
        line_equivalent = self._classify(
            self._content_facts(
                "package.json",
                '{"dependencies":{"foo":"^1.0.0"}}',
                '{"dependencies":{"foo":">=1.0.0"}}',
            )
        )
        assert "major_updates" in line_equivalent

    def test_unbounded_old_to_bounded_base_major_comparison(self):
        package_old = '{"dependencies":{"foo":">=1.0.0"}}'
        for spec in ("^5.0.0", "5.0.0", ">=5.0.0 <6.0.0", ">=5.0.0"):
            new = '{"dependencies":{"foo":"%s"}}' % spec
            classes = self._classify(
                self._content_facts("package.json", package_old, new)
            )
            assert "major_updates" in classes, spec
            assert "unclassified" not in classes, spec
        for spec in ("^1.5.0", ">=1.0.0 <2.0.0"):
            new = '{"dependencies":{"foo":"%s"}}' % spec
            classes = self._classify(
                self._content_facts("package.json", package_old, new)
            )
            assert "major_updates" not in classes, spec
            assert "unclassified" not in classes, spec
        cargo_old = '[dependencies]\nfoo = ">=1.0.0"\n'
        for spec in ("^5.0.0", "5.0.0", ">=5.0.0 <6.0.0", ">=5.0.0"):
            classes = self._classify(
                self._content_facts(
                    "Cargo.toml", cargo_old, '[dependencies]\nfoo = "%s"\n' % spec
                )
            )
            assert "major_updates" in classes, spec
            assert "unclassified" not in classes, spec
        for spec in ("^1.5.0", ">=1.0.0 <2.0.0"):
            classes = self._classify(
                self._content_facts(
                    "Cargo.toml", cargo_old, '[dependencies]\nfoo = "%s"\n' % spec
                )
            )
            assert "major_updates" not in classes, spec
            assert "unclassified" not in classes, spec

    def test_structured_manifest_without_contents_fails_closed(self):
        structured = (
            ("package.json", ['"foo": "^2.0.0"'], ['"foo": "^1.0.0"']),
            ("package-lock.json", ['{"lockfileVersion":3}'], ['{"lockfileVersion":3}']),
            ("Cargo.toml", ['serde = "2.0"'], ['serde = "1.0"']),
            ("Cargo.lock", ['version = 3'], ['version = 3']),
            (
                "yarn.lock",
                ['foo@^2.0.0:', '  version "2.0.0"'],
                ['foo@^1.0.0:', '  version "1.0.0"'],
            ),
            ("pnpm-lock.yaml", ["lockfileVersion: '6.0'"], ["lockfileVersion: '6.0'"]),
            ("pyproject.toml", ['name = "demo"'], ['name = "demo"']),
        )
        for basename, added, deleted in structured:
            path = "app/" + basename
            facts = _facts(
                files=[_file(path)],
                paths=[path],
                numstat={
                    path: {
                        "added": len(added),
                        "deleted": len(deleted),
                        "binary": False,
                    }
                },
                added_lines={path: added},
                deleted_lines={path: deleted},
            )
            assert self._classify(facts) == ["unclassified"], basename
        metadata_only = _facts(
            files=[_file("app/package.json")],
            paths=["app/package.json"],
            numstat={"app/package.json": {"added": 0, "deleted": 0, "binary": False}},
        )
        assert self._classify(metadata_only) == ["unclassified"]

    def test_manifest_blob_errors_and_handle_fail_closed(self):
        old = '{"dependencies":{"foo":"^1.0.0"}}'
        new = '{"dependencies":{"foo":"^2.0.0"}}'
        classes = self._classify(
            self._content_facts("package.json", old, new, new_error="unreadable")
        )
        assert "unclassified" in classes
        classes = self._classify(
            self._content_facts("package.json", old, new, old_error="unreadable")
        )
        assert "unclassified" in classes

    def test_round14_pep508_extras_and_direct_url_identity(self):
        url_forms = (
            "requests[socks] @ https://example.com/requests.whl",
            "requests [socks] @ https://example.com/requests.whl",
            "requests[a,b] @ https://example.com/requests.whl",
            "requests [socks]@https://example.com/requests.whl",
            "requests[a,b]@https://example.com/requests.whl",
            "requests [socks] @ https://example.com/requests.whl ; python_version >= '3.8'",
        )
        for line in url_forms:
            pairs, ok = auto_mode._parse_manifest_line(line, "requirements")
            assert ok is True and pairs == [("requests", None)], line
            pairs, ok = auto_mode._parse_requirement_item(line)
            assert ok is True and pairs == [("requests", None)], line
        for line in (
            "requests[socks]==2.31.0",
            "requests [socks] >=2.31, <3",
            "requests[a,b]>=3.0",
        ):
            pairs, ok = auto_mode._parse_manifest_line(line, "requirements")
            assert ok is True and [name for name, _ in pairs] == ["requests"], line
            pairs, ok = auto_mode._parse_requirement_item(line)
            assert ok is True and [name for name, _ in pairs] == ["requests"], line
        for line in (
            "foo@2.0.0",
            "foo/bar==1.0",
            "requests[] @ https://example.com/requests.whl",
        ):
            assert auto_mode._parse_manifest_line(line, "requirements") == ([], False), line
            assert auto_mode._parse_requirement_item(line) == ([], False), line
        old_doc = '[project]\nname = "x"\ndependencies = ["requests==2.31.0"]\n'
        for new_line in url_forms[:5] + ("requests[a,b]>=3.0",):
            new_doc = '[project]\nname = "x"\ndependencies = ["%s"]\n' % new_line
            classes = self._classify(
                self._content_facts("app/pyproject.toml", old_doc, new_doc)
            )
            assert "major_updates" in classes, new_line
            assert "unclassified" not in classes, new_line
        for malformed in ("requests@2.0.0", "requests/extra==2.0.0"):
            new_doc = '[project]\nname = "x"\ndependencies = ["%s"]\n' % malformed
            classes = self._classify(
                self._content_facts("app/pyproject.toml", old_doc, new_doc)
            )
            assert "unclassified" in classes, malformed
        req = "pact-plugin/telegram/requirements.txt"
        for new_line in url_forms[:5]:
            facts = _facts(
                files=[_file(req)],
                paths=[req],
                numstat={req: {"added": 1, "deleted": 1, "binary": False}},
                added_lines={req: [new_line]},
                deleted_lines={req: ["requests==2.31.0"]},
            )
            classes = self._classify(facts)
            assert "major_updates" in classes, new_line
            assert "unclassified" not in classes, new_line
        same_doc = '[project]\nname = "x"\ndependencies = ["%s"]\n' % url_forms[0]
        assert self._classify(
            self._content_facts("app/pyproject.toml", same_doc, same_doc)
        ) == []

    def test_round14_pep508_direct_url_scheme_and_relative_forms(self):
        allowed = (
            "foo @ https://example.com/foo.whl",
            "foo@https://example.com/foo.whl",
            "foo @ http://example.com/foo.whl",
            "foo @ https://user:pass@example.com/foo.whl",
            "foo @ git+https://example.com/foo.git",
            "foo @ git+ssh://git@example.com/foo.git",
            "foo @ ssh://git@example.com/foo",
            "foo @ file:///tmp/foo.whl",
            "foo @ file:./foo.whl",
            "foo @ git+file:///tmp/foo.git",
            "foo @ ./local",
            "foo @ ../local",
            "foo @ wheels/foo.whl",
        )
        for line in allowed:
            pairs, ok = auto_mode._parse_manifest_line(line, "requirements")
            assert ok is True and pairs == [("foo", None)], line
            pairs, ok = auto_mode._parse_requirement_item(line)
            assert ok is True and pairs == [("foo", None)], line
        rejected = (
            "foo@npm:1.0.0",
            "foo@npm:2.0.0",
            "foo@bar:2.0.0",
            "foo @ npm:1.0.0",
            "foo@git+1.0.0",
            "foo @ https:",
            "foo @ local",
            "foo@2.0.0",
        )
        for line in rejected:
            assert auto_mode._parse_manifest_line(line, "requirements") == ([], False), line
            assert auto_mode._parse_requirement_item(line) == ([], False), line
        old_doc = '[project]\nname = "x"\ndependencies = ["foo==1.0.0"]\n'
        npm_doc = '[project]\nname = "x"\ndependencies = ["foo@npm:1.0.0"]\n'
        classes = self._classify(
            self._content_facts("app/pyproject.toml", old_doc, npm_doc)
        )
        assert "unclassified" in classes
        url_old = (
            '[project]\nname = "x"\n'
            'dependencies = ["foo @ https://example.com/foo.whl"]\n'
        )
        local_new = '[project]\nname = "x"\ndependencies = ["foo @ ./local"]\n'
        classes = self._classify(
            self._content_facts("app/pyproject.toml", url_old, local_new)
        )
        assert "unclassified" not in classes
        assert "major_updates" in classes

    def test_round14_semver_hyphen_ranges_unbounded_and_bounded(self):
        marker = auto_mode._UNBOUNDED_MARKER
        old = '{"dependencies":{"foo":"^1.0.0"}}'
        bypasses = (
            "1.0.0 - *",
            "1.0.0 - x",
            "1.0.0 - X",
            "1.0.0 - x.x",
            "1.0.0 - *.*",
            "1.0.0 - x.x.x",
            "1 - *",
            "1.0 - *",
            "1.x - *",
            "v1.0.0 - *",
            "1.0.0 - * || ^1.0.0",
            "^1.0.0 || 1.0.0 - *",
            "^1.0.0 || 1.0.0 - x",
            "^1.0.0 || 1.x - *",
            "1.* - *",
            "1.0.x - *",
            "1.0.0-0 - *",
            "1.0.0 - ",
            "1.0.0 - x.2",
            "1.0.0 - *.*.*",
        )
        for spec in bypasses:
            ok, version = auto_mode._version_from_spec(spec)
            assert ok is True and version.endswith(marker), spec
            new = '{"dependencies":{"foo":"%s"}}' % spec
            classes = self._classify(self._content_facts("package.json", old, new))
            assert "major_updates" in classes, spec
            assert "unclassified" not in classes, spec
        for spec, expect_major in (
            ("1.0.0 - 1.5.0", False),
            ("1.0.0 - 1.5", False),
            ("1.0.0 - 1", False),
            ("1.0.0 - 1.x", False),
            ("1.0.0 - 1.5.x", False),
            ("1.0.0 - 2.0.0", True),
            ("1.0.0 - 2", True),
            ("1.0.0 - 2.x", True),
        ):
            new = '{"dependencies":{"foo":"%s"}}' % spec
            classes = self._classify(self._content_facts("package.json", old, new))
            assert ("major_updates" in classes) == expect_major, spec
            assert "unclassified" not in classes, spec
        bounded = '{"dependencies":{"foo":"1.0.0 - 1.5.0"}}'
        assert self._classify(
            self._content_facts("package.json", bounded, bounded)
        ) == []
        lowers = ("1", "1.0", "1.0.0", "v1.0.0", "1.x")
        uppers = (
            "*",
            "x",
            "X",
            "x.x",
            "*.*",
            "x.x.x",
            "",
            "1",
            "1.5",
            "1.x",
            "1.5.0",
            "2",
            "2.x",
            "2.0.0",
        )
        for lower in lowers:
            for upper in uppers:
                spec = f"{lower} - {upper}"
                upper_major = upper.lstrip("vV").split(".", 1)[0]
                wildcard_upper = upper_major in ("", "*", "x", "X")
                expected = wildcard_upper or (
                    upper_major.isdigit() and int(upper_major) > 1
                )
                ok, version = auto_mode._version_from_spec(spec)
                assert ok is True, spec
                assert version.endswith(marker) == wildcard_upper, spec
                new = '{"dependencies":{"foo":"%s"}}' % spec
                classes = self._classify(self._content_facts("package.json", old, new))
                assert ("major_updates" in classes) == expected, (spec, classes)
                assert "unclassified" not in classes, spec

    def test_round14_pep508_parens_consistency(self):
        accepted = (
            "requests (>=2.0)",
            "requests(>=2.0)",
            "requests ( >=2.0 )",
            "requests (>=2.0, <3)",
            "requests >=2.0, <3",
            "requests==2.31.0",
        )
        for line in accepted:
            pairs, ok = auto_mode._parse_manifest_line(line, "requirements")
            assert ok is True and [name for name, _ in pairs] == ["requests"], line
            pairs, ok = auto_mode._parse_requirement_item(line)
            assert ok is True and [name for name, _ in pairs] == ["requests"], line
        rejected = (
            "requests >=2.0)",
            "requests ((>=2.0))",
            "requests (>=2.0",
            "requests ()",
            "requests ( )",
            "requests (>=2.0), <3",
            "requests (>=2.0)(<3)",
            "requests (>=2.0))",
        )
        for line in rejected:
            assert auto_mode._parse_manifest_line(line, "requirements") == ([], False), line
            assert auto_mode._parse_requirement_item(line) == ([], False), line
        old_doc = '[project]\nname = "x"\ndependencies = ["requests (>=2.0)"]\n'
        for bad_line in ("requests >=2.0)", "requests ((>=2.0))"):
            bad_doc = '[project]\nname = "x"\ndependencies = ["%s"]\n' % bad_line
            classes = self._classify(
                self._content_facts("app/pyproject.toml", old_doc, bad_doc)
            )
            assert "unclassified" in classes, bad_line
        good_new = '[project]\nname = "x"\ndependencies = ["requests (>=3.0)"]\n'
        classes = self._classify(
            self._content_facts("app/pyproject.toml", old_doc, good_new)
        )
        assert "major_updates" in classes and "unclassified" not in classes

    def test_round14_npm_peer_qualified_descriptor(self):
        assert auto_mode._version_from_spec("npm:11.1.0(react@18.2.0)") == (
            True,
            "11.1.0",
        )
        assert auto_mode._version_from_spec(
            "npm:@scope/pkg@11.1.0(react@18.2.0)"
        ) == (True, "11.1.0")
        assert auto_mode._version_from_spec("npm:react@18.2.0") == (True, "18.2.0")
        old = '{"dependencies":{"foo":"npm:11.1.0(react@18.2.0)"}}'
        for spec, expect_major in (
            ("npm:12.0.0(react@18.2.0)", True),
            ("npm:11.1.0(react@19.0.0)", False),
            ("npm:12.0.0(react@19.0.0)", True),
        ):
            new = '{"dependencies":{"foo":"%s"}}' % spec
            classes = self._classify(self._content_facts("package.json", old, new))
            assert ("major_updates" in classes) == expect_major, spec
            assert "unclassified" not in classes, spec

    def test_round14_pnpm_documented_top_level_keys_clean(self):
        base = (
            "lockfileVersion: '9.0'\n"
            "packageExtensionsChecksum: sha256-abc123\n"
            "untrackedPnpmfileReadPackageHook: true\n"
            "ignoredOptionalDependencies: [fsevents]\n"
            "importers:\n  .:\n    dependencies:\n"
            "      foo:\n        specifier: ^1.0.0\n        version: 1.0.0\n"
            "packages:\n  foo@1.0.0:\n    resolution: {integrity: sha512-x}\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(base)
        assert bad is False
        assert pairs == {"foo": ["1.0.0", "1.0.0"]}
        assert self._classify(self._content_facts("pnpm-lock.yaml", base, base)) == []
        minor = base.replace("1.0.0", "1.0.1")
        classes = self._classify(self._content_facts("pnpm-lock.yaml", base, minor))
        assert "major_updates" not in classes and "unclassified" not in classes
        major = base.replace("1.0.0", "2.0.0")
        classes = self._classify(self._content_facts("pnpm-lock.yaml", base, major))
        assert "major_updates" in classes and "unclassified" not in classes
        block_list = base.replace(
            "ignoredOptionalDependencies: [fsevents]\n",
            "ignoredOptionalDependencies:\n  - fsevents\n  - '@scope/opt'\n",
        )
        pairs, bad = auto_mode._parse_pnpm_content(block_list)
        assert bad is False
        assert pairs["foo"] == ["1.0.0", "1.0.0"]
        assert self._classify(
            self._content_facts("pnpm-lock.yaml", block_list, block_list)
        ) == []
        for key in (
            "packageextensionschecksum",
            "untrackedpnpmfilereadpackagehook",
            "ignoredoptionaldependencies",
        ):
            assert key in auto_mode._PNPM_TOP_KEYS
        for bad_text in (
            base.replace(
                "ignoredOptionalDependencies: [fsevents]",
                "ignoredOptionalDependencies: {a: 1}",
            ),
            base.replace(
                "untrackedPnpmfileReadPackageHook: true",
                "untrackedPnpmfileReadPackageHook: [true]",
            ),
            base.replace(
                "packageExtensionsChecksum: sha256-abc123",
                "packageExtensionsChecksum: {a: 1}",
            ),
            "lockfileVersion: '9.0'\nmysteryTopKey: x\npackages:\n  foo@1.0.0: {}\n",
        ):
            _, bad_flag = auto_mode._parse_pnpm_content(bad_text)
            assert bad_flag is True, bad_text

    def test_round14_pnpm_v5_flat_top_dependencies_and_version_consistency(self):
        v5 = (
            "lockfileVersion: 5.4\n"
            "specifiers:\n  foo: ^1.0.0\n"
            "dependencies:\n  foo: 1.0.0\n  bar: 1.0.0\n"
            "devDependencies:\n  devpkg: 1.0.0\n"
            "optionalDependencies:\n  optpkg: 1.0.0\n"
            "packages:\n"
            "  /foo/1.0.0:\n    resolution: {integrity: old}\n"
            "  /bar/1.0.0:\n    resolution: {integrity: old}\n"
            "  /devpkg/1.0.0:\n    resolution: {integrity: old}\n"
            "  /optpkg/1.0.0:\n    resolution: {integrity: old}\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(v5)
        assert bad is False
        assert pairs == {
            "foo": ["1.0.0"],
            "bar": ["1.0.0"],
            "devpkg": ["1.0.0"],
            "optpkg": ["1.0.0"],
        }
        for old_top, new_top in (
            ("  foo: 1.0.0\n", "  foo: 2.0.0\n"),
            ("  bar: 1.0.0\n", "  bar: 2.0.0\n"),
            ("  devpkg: 1.0.0\n", "  devpkg: 2.0.0\n"),
            ("  optpkg: 1.0.0\n", "  optpkg: 2.0.0\n"),
        ):
            new = v5.replace(old_top, new_top, 1)
            pairs, bad = auto_mode._parse_pnpm_content(new)
            assert bad is False, old_top
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", v5, new)
            )
            assert "major_updates" in classes, old_top
            assert "unclassified" not in classes, old_top
        top_only = (
            "lockfileVersion: 5.4\n"
            "dependencies:\n  foo: 1.0.0\n  bar: 2.0.0\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(top_only)
        assert bad is False and pairs == {"foo": ["1.0.0"], "bar": ["2.0.0"]}
        top_only_bump = top_only.replace("foo: 1.0.0", "foo: 2.0.0")
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", top_only, top_only_bump)
        )
        assert "major_updates" in classes and "unclassified" not in classes
        for malformed in (
            "lockfileVersion: 5.4\ndependencies:\n  foo:\n    specifier: ^1.0.0\n",
            "lockfileVersion: 5.4\ndependencies:\n  foo:\n    version: 1.0.0\n"
            "    mystery: x\n",
            "lockfileVersion: 5.4\ndependencies:\n  - foo\n",
            "lockfileVersion: 5.4\ndependencies:\n  foo: not-a-version\n",
            "lockfileVersion: 5.4\ndependencies:\n  foo: {version: 1.0.0}\n",
            "lockfileVersion: 5.4\nspecifiers:\n  foo: ^1.0.0\n"
            "dependencies:\npackages:\n",
        ):
            _, bad = auto_mode._parse_pnpm_content(malformed)
            assert bad is True, malformed
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", v5, malformed)
            )
            assert "unclassified" in classes, malformed
        for stub in ("lockfileVersion: 5.4\n", "lockfileVersion: '9.0'\n"):
            _, bad = auto_mode._parse_pnpm_content(stub)
            assert bad is True, stub
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", v5, stub)
            )
            assert "unclassified" in classes, stub
        as_v9 = v5.replace("lockfileVersion: 5.4", "lockfileVersion: '9.0'")
        _, bad = auto_mode._parse_pnpm_content(as_v9)
        assert bad is True
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", v5, as_v9)
        )
        assert "unclassified" in classes
        v9 = (
            "lockfileVersion: '9.0'\nimporters:\n  .:\n    dependencies:\n"
            "      foo:\n        specifier: ^1.0.0\n        version: 1.0.0\n"
            "packages:\n  foo@1.0.0:\n    resolution: {integrity: x}\n"
            "snapshots:\n  foo@1.0.0: {}\n"
        )
        as_v54 = v9.replace("lockfileVersion: '9.0'", "lockfileVersion: 5.4")
        _, bad = auto_mode._parse_pnpm_content(as_v54)
        assert bad is True
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", v9, as_v54)
        )
        assert "unclassified" in classes

    def test_round14_pnpm_metadata_flow_maps_nested_headers_and_dependencies_meta(self):
        v5 = (
            "lockfileVersion: 5.4\n"
            "specifiers:\n  foo: ^1.0.0\n"
            "packages:\n  /foo/1.0.0:\n    resolution: {integrity: old}\n"
        )
        flow_rewrites = (
            "lockfileVersion: 5.4\nspecifiers: {foo: ^2.0.0}\n"
            "packages:\n  /foo/1.0.0:\n    resolution: {integrity: old}\n",
            "lockfileVersion: 5.4\nspecifiers:\n  foo: ^1.0.0\n"
            "overrides: {foo: 2.0.0}\n"
            "packages:\n  /foo/1.0.0:\n    resolution: {integrity: old}\n",
            "lockfileVersion: 5.4\nspecifiers:\n  foo: ^1.0.0\n"
            "catalogs: {default: {foo: 1.0.0}}\n"
            "packages:\n  /foo/1.0.0:\n    resolution: {integrity: old}\n",
        )
        for content in flow_rewrites:
            _, bad = auto_mode._parse_pnpm_content(content)
            assert bad is True, content
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", v5, content)
            )
            assert "unclassified" in classes, content
        nested_headers = (
            "lockfileVersion: 5.4\nspecifiers:\n  foo:\n    version: 2.0.0\n"
            "packages:\n  /foo/1.0.0:\n    resolution: {integrity: old}\n",
            "lockfileVersion: 5.4\noverrides:\n  foo:\n    bar: 2.0.0\n"
            "packages:\n  /foo/1.0.0:\n    resolution: {integrity: old}\n",
            "lockfileVersion: 5.4\nsettings:\n  foo:\n    bar: true\n"
            "packages:\n  /foo/1.0.0:\n    resolution: {integrity: old}\n",
            "lockfileVersion: 5.4\npatchedDependencies:\n  foo:\n    path: x.patch\n"
            "    mystery: y\n"
            "packages:\n  /foo/1.0.0:\n    resolution: {integrity: old}\n",
        )
        for content in nested_headers:
            _, bad = auto_mode._parse_pnpm_content(content)
            assert bad is True, content
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", v5, content)
            )
            assert "unclassified" in classes, content
        valid_meta = (
            "lockfileVersion: '9.0'\n"
            "overrides:\n  foo: 2.0.0\n  'bar@^1.0.0': 2.0.0\n"
            "catalogs:\n  default:\n    react: ^18.2.0\n  next:\n    vue: ^3.0.0\n"
            "importers:\n  .:\n    dependencies:\n"
            "      foo:\n        specifier: ^1.0.0\n        version: 1.0.0\n"
            "    dependenciesMeta:\n      foo:\n        injected: true\n"
            "packages:\n  foo@1.0.0:\n    resolution: {integrity: sha512-x}\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(valid_meta)
        assert bad is False
        assert pairs["foo"] == ["1.0.0", "1.0.0"]
        assert self._classify(
            self._content_facts("pnpm-lock.yaml", valid_meta, valid_meta)
        ) == []
        renamed = valid_meta.replace(
            "    dependenciesMeta:\n      foo:\n        injected: true",
            "    dependenciesMeta:\n      bar:\n        injected: true",
        )
        _, bad = auto_mode._parse_pnpm_content(renamed)
        assert bad is True
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", valid_meta, renamed)
        )
        assert "unclassified" in classes
        deep_catalog = (
            "lockfileVersion: '9.0'\n"
            "catalogs:\n  default:\n    react:\n      inner: 1.0.0\n"
        )
        _, bad = auto_mode._parse_pnpm_content(deep_catalog)
        assert bad is True

    def test_round14_pnpm_protocol_versionless_package_descriptor_stays_clean(self):
        lock = (
            "lockfileVersion: '9.0'\n"
            "importers:\n  .:\n    dependencies:\n"
            "      pkg:\n        specifier: file:../pkg\n        version: file:../pkg\n"
            "packages:\n  pkg@file:../pkg:\n"
            "    resolution: {directory: ../pkg, type: directory}\n"
            "snapshots:\n  pkg@file:../pkg: {}\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(lock)
        assert bad is False
        assert pairs == {"pkg": [None, None, None]}
        assert self._classify(
            self._content_facts("pnpm-lock.yaml", lock, lock)
        ) == []

    def test_round14_pnpm_package_body_nested_map_headers(self):
        old = (
            "lockfileVersion: '6.0'\npackages:\n  /foo@1.0.0:\n"
            "    resolution: {integrity: old}\n"
        )
        for bad_text in (
            "lockfileVersion: '6.0'\npackages:\n  /foo@1.0.0:\n"
            "    engines:\n      node:\n        version: 20\n",
            "lockfileVersion: '6.0'\npackages:\n  /foo@1.0.0:\n"
            "    peerDependenciesMeta:\n      react:\n        optional:\n"
            "          nested: true\n",
            "lockfileVersion: '6.0'\npackages:\n  /foo@1.0.0:\n"
            "    dependencies:\n      bar:\n        version: 1.0.0\n",
        ):
            _, bad = auto_mode._parse_pnpm_content(bad_text)
            assert bad is True, bad_text
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", old, bad_text)
            )
            assert "unclassified" in classes, bad_text
        valid = (
            "lockfileVersion: '6.0'\npackages:\n  /foo@1.0.0:\n"
            "    resolution: {integrity: old}\n"
            "    engines:\n      node: '>=18'\n"
            "    peerDependenciesMeta:\n      react:\n        optional: true\n"
            "    dependencies:\n      bar: 1.0.0\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(valid)
        assert bad is False
        assert pairs == {"foo": ["1.0.0"]}

    def test_round15_pnpm8_real_lockfile_and_patched_lockfile_clean(self):
        pnpm8 = """lockfileVersion: '6.0'

settings:
  autoInstallPeers: true
  excludeLinksFromLockfile: false

dependencies:
  is-number:
    specifier: ^7.0.0
    version: 7.0.0

packages:

  /is-number@7.0.0:
    resolution: {integrity: sha512-41Cifkg6e8TylSpdtTpeLVMqvSBEVzTttHvERD741+pnZ8ANv0004MRL43QKPDlK9cGvNp6NZWZUBlbGXYxxng==}
    engines: {node: '>=0.12.0'}
    dev: false
"""
        pairs, bad = auto_mode._parse_pnpm_content(pnpm8)
        assert bad is False
        assert pairs == {"is-number": ["7.0.0"]}
        assert self._classify(
            self._content_facts("pnpm-lock.yaml", pnpm8, pnpm8)
        ) == []
        minor = pnpm8.replace("7.0.0", "7.0.1")
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", pnpm8, minor)
        )
        assert "major_updates" not in classes and "unclassified" not in classes
        major = pnpm8.replace("7.0.0", "8.0.0")
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", pnpm8, major)
        )
        assert "major_updates" in classes and "unclassified" not in classes

        pnpm10 = """lockfileVersion: '9.0'

settings:
  autoInstallPeers: true
  excludeLinksFromLockfile: false

patchedDependencies:
  is-number@7.0.0:
    hash: 13281876d719ec16c3c4694bb04ce34c1e5ef5ee83ddef9f8871168b8b11f8d5
    path: patches/is-number@7.0.0.patch

importers:

  .:
    dependencies:
      is-number:
        specifier: ^7.0.0
        version: 7.0.0(patch_hash=13281876d719ec16c3c4694bb04ce34c1e5ef5ee83ddef9f8871168b8b11f8d5)

packages:

  is-number@7.0.0:
    resolution: {integrity: sha512-41Cifkg6e8TylSpdtTpeLVMqvSBEVzTttHvERD741+pnZ8ANv0004MRL43QKPDlK9cGvNp6NZWZUBlbGXYxxng==}
    engines: {node: '>=0.12.0'}

snapshots:

  is-number@7.0.0(patch_hash=13281876d719ec16c3c4694bb04ce34c1e5ef5ee83ddef9f8871168b8b11f8d5): {}
"""
        pairs, bad = auto_mode._parse_pnpm_content(pnpm10)
        assert bad is False
        assert pairs == {"is-number": ["7.0.0", "7.0.0", "7.0.0"]}
        assert self._classify(
            self._content_facts("pnpm-lock.yaml", pnpm10, pnpm10)
        ) == []

        dev_map = (
            "lockfileVersion: '6.0'\n"
            "devDependencies:\n  jest:\n"
            "    specifier: ^29.0.0\n    version: 29.7.0\n"
            "packages:\n  /jest@29.7.0:\n    resolution: {integrity: x}\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(dev_map)
        assert bad is False and pairs == {"jest": ["29.7.0"]}
        major_dev = dev_map.replace("29.7.0", "30.0.0")
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", dev_map, major_dev)
        )
        assert "major_updates" in classes and "unclassified" not in classes

    def test_round15_pnpm_patch_dependencies_scalar_and_nested_validation(self):
        scalar = (
            "lockfileVersion: '9.0'\n"
            "patchedDependencies:\n  foo@1.0.0: patches/foo@1.0.0.patch\n"
            "packages:\n  foo@1.0.0:\n    resolution: {integrity: x}\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(scalar)
        assert bad is False
        assert pairs == {"foo": ["1.0.0"]}
        nested = (
            "lockfileVersion: '9.0'\n"
            "patchedDependencies:\n  foo@1.0.0:\n"
            "    hash: abc123\n    path: patches/foo@1.0.0.patch\n"
            "packages:\n  foo@1.0.0:\n    resolution: {integrity: x}\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(nested)
        assert bad is False
        assert pairs == {"foo": ["1.0.0"]}
        assert self._classify(
            self._content_facts("pnpm-lock.yaml", nested, nested)
        ) == []
        malformed_cases = (
            "lockfileVersion: '9.0'\npatchedDependencies:\n  foo@1.0.0:\n"
            "    hash: abc123\n"
            "packages:\n  foo@1.0.0:\n    resolution: {integrity: x}\n",
            "lockfileVersion: '9.0'\npatchedDependencies:\n  foo@1.0.0:\n"
            "    path: patches/foo.patch\n    url: https://example.com/foo.patch\n"
            "packages:\n  foo@1.0.0:\n    resolution: {integrity: x}\n",
            "lockfileVersion: '9.0'\npatchedDependencies:\n  foo@1.0.0:\n"
            "    path: patches/foo.patch\n    path: patches/other.patch\n"
            "packages:\n  foo@1.0.0:\n    resolution: {integrity: x}\n",
            "lockfileVersion: '9.0'\npatchedDependencies:\n  foo@1.0.0:\n"
            "    path: {a: b}\n"
            "packages:\n  foo@1.0.0:\n    resolution: {integrity: x}\n",
            "lockfileVersion: '9.0'\npatchedDependencies:\n  foo@1.0.0:\n"
            "      path: patches/foo.patch\n"
            "packages:\n  foo@1.0.0:\n    resolution: {integrity: x}\n",
        )
        for content in malformed_cases:
            _, bad_flag = auto_mode._parse_pnpm_content(content)
            assert bad_flag is True, content
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", nested, content)
            )
            assert "unclassified" in classes, content

    def test_round15_pnpm_prepare_field_and_unknown_top_level_block(self):
        base = (
            "lockfileVersion: '9.0'\npackages:\n  foo@1.0.0:\n"
            "    resolution: {integrity: x}\n"
            "    engines: {node: '>=18'}\n"
        )
        prepared = base.replace(
            "    engines: {node: '>=18'}\n",
            "    engines: {node: '>=18'}\n    prepare: true\n",
        )
        pairs, bad = auto_mode._parse_pnpm_content(prepared)
        assert bad is False
        assert pairs == {"foo": ["1.0.0"]}
        assert self._classify(
            self._content_facts("pnpm-lock.yaml", base, prepared)
        ) == []
        unknown = (
            "lockfileVersion: '9.0'\nmysteryTopKey:\n  version: 2.0.0\n"
            "packages:\n  foo@1.0.0:\n    resolution: {integrity: x}\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(unknown)
        assert bad is True
        assert "mysterytopkey" not in pairs
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", base, unknown)
        )
        assert "unclassified" in classes

    def test_round15_pnpm_ignored_optional_globs_and_scalar_importer_meta(self):
        base = (
            "lockfileVersion: '9.0'\n"
            "ignoredOptionalDependencies:\n  - fsevents\n"
            "  - '@esbuild/*'\n  - '!@parcel/watcher'\n"
            "importers:\n  .:\n    dependencies:\n"
            "      foo:\n        specifier: ^1.0.0\n        version: 1.0.0\n"
            "packages:\n  foo@1.0.0:\n    resolution: {integrity: x}\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(base)
        assert bad is False
        assert pairs["foo"] == ["1.0.0", "1.0.0"]
        assert self._classify(
            self._content_facts("pnpm-lock.yaml", base, base)
        ) == []
        inline = base.replace(
            "ignoredOptionalDependencies:\n  - fsevents\n"
            "  - '@esbuild/*'\n  - '!@parcel/watcher'\n",
            "ignoredOptionalDependencies: [fsevents, '@esbuild/*', "
            "'!@parcel/watcher', '{a,b}']\n",
        )
        pairs, bad = auto_mode._parse_pnpm_content(inline)
        assert bad is False
        assert self._classify(
            self._content_facts("pnpm-lock.yaml", inline, inline)
        ) == []
        for bad_val in (
            "ignoredOptionalDependencies: ['']\n",
            "ignoredOptionalDependencies: ['@esbuild/*', 'bad value']\n",
            "ignoredOptionalDependencies:\n  - ''\n",
            "ignoredOptionalDependencies:\n  - '!'\n",
        ):
            content = base.replace(
                "ignoredOptionalDependencies:\n  - fsevents\n"
                "  - '@esbuild/*'\n  - '!@parcel/watcher'\n",
                bad_val,
            )
            _, bad_flag = auto_mode._parse_pnpm_content(content)
            assert bad_flag is True, bad_val

        scalar_meta = (
            "lockfileVersion: 5.4\n"
            "importers:\n  .:\n    dependencies:\n      foo: 1.0.0\n"
            "    dependenciesMeta:\n      foo:\n        injected: true\n"
            "packages:\n  /foo/1.0.0:\n    resolution: {integrity: old}\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(scalar_meta)
        assert bad is False
        assert pairs["foo"] == ["1.0.0", "1.0.0"]
        assert self._classify(
            self._content_facts("pnpm-lock.yaml", scalar_meta, scalar_meta)
        ) == []
        renamed = scalar_meta.replace(
            "      foo:\n        injected: true",
            "      bar:\n        injected: true",
        )
        assert auto_mode._parse_pnpm_content(renamed)[1] is True

    def test_round15_hyphen_upper_comparator_and_build_normalization(self):
        marker = auto_mode._UNBOUNDED_MARKER
        old = '{"dependencies":{"foo":"^1.0.0"}}'
        bypasses = (
            "1.0.0 - =*",
            "1.0.0 - =x",
            "1.0.0 - =X",
            "1.0.0 - ==x",
            "1.0.0 - =*+build",
            "1.0.0 - *+build",
            "1.0.0 - x+build",
            "1.0.0 - X+build",
            "1.0.0 - *+x",
            "1.0.0 - =x.x",
            "1.0.0 - ==*.*",
            "1.0.0 - x.x.x+build.1",
            "^1.0.0 || 1.0.0 - =*",
            "^1.0.0 || 1.0.0 - *+build",
            "^1.0.0 || 1.0.0 - x+build",
            "^1.0.0 || 1.0.0 - =x",
        )
        for spec in bypasses:
            ok, version = auto_mode._version_from_spec(spec)
            assert ok is True and version.endswith(marker), spec
            new = '{"dependencies":{"foo":"%s"}}' % spec
            classes = self._classify(self._content_facts("package.json", old, new))
            assert "major_updates" in classes, spec
            assert "unclassified" not in classes, spec
        for spec in (
            "1.0.0 - 1.5.0",
            "1.0.0 - 1.5.0+build",
            "1.0.0 - 1.5.0-beta",
            "1.0.0 - v1.5.0",
            "1.0.0 - 1.x",
        ):
            ok, version = auto_mode._version_from_spec(spec)
            assert ok is True and not version.endswith(marker), spec
            new = '{"dependencies":{"foo":"%s"}}' % spec
            classes = self._classify(self._content_facts("package.json", old, new))
            assert "major_updates" not in classes, spec
            assert "unclassified" not in classes, spec
        prefixes = ("", "=", "==", "v", "=v", "^", "~", ">=", "<=", ">", "<")
        suffixes = ("", "+build", "-beta", "+build.1", "-beta+b")
        for prefix in prefixes:
            for upper in ("*", "x", "X", "x.x", "*.*", "x.x.x"):
                for suffix in suffixes:
                    spec = f"1.0.0 - {prefix}{upper}{suffix}"
                    ok, version = auto_mode._version_from_spec(spec)
                    assert ok is True and version.endswith(marker), spec

    def test_round15_dependency_files_outside_allowlist_never_silent(self):
        cases = (
            ("requirements.txt", "django==4.2\n", "django==5.0\n"),
            ("app/requirements-dev.txt", "django==4.2\n", "django==5.0\n"),
            ("constraints.txt", "django==4.2\n", "django==5.0\n"),
            (
                "poetry.lock",
                '[[package]]\nname = "django"\nversion = "4.2"\n',
                '[[package]]\nname = "django"\nversion = "5.0"\n',
            ),
            (
                "uv.lock",
                'version = 1\n[[package]]\nname = "django"\nversion = "4.2"\n'
                'source = { registry = "https://pypi.org/simple" }\n',
                'version = 1\n[[package]]\nname = "django"\nversion = "5.0"\n'
                'source = { registry = "https://pypi.org/simple" }\n',
            ),
            (
                "Pipfile.lock",
                '{"default": {"django": {"version": "==4.2"}}, "develop": {}}\n',
                '{"default": {"django": {"version": "==5.0"}}, "develop": {}}\n',
            ),
            (
                "Pipfile",
                '[packages]\ndjango = "==4.2"\n',
                '[packages]\ndjango = "==5.0"\n',
            ),
        )
        for path, old_text, new_text in cases:
            classes = self._classify(
                self._content_facts(path, old_text, new_text)
            )
            assert "major_updates" in classes, (path, classes)
            assert "unclassified" not in classes, path
            assert self._classify(self._content_facts(path, old_text, old_text)) == [], path
        assert (
            self._classify(
                self._content_facts("requirements.txt", "django==4.2\n", "django==4.2.1\n")
            )
            == []
        )
        malformed_cases = (
            ("poetry.lock", '[[package]]\nname="django"\nversion="4.2"\n', '[[package]]\nname="django"\n'),
            ("uv.lock", '[[package]]\nname="django"\nversion="4.2"\n', '[[package]]\nname="django"\nversion="not-a-version"\n'),
            ("Pipfile.lock", '{"default":{"django":{"version":"==4.2"}},"develop":{}}', '{not json'),
            ("Pipfile.lock", '{"default":{"django":{"version":"==4.2"}},"develop":{}}', '{"default":{"django":{"version":5}}}'),
            ("Pipfile", '[packages]\ndjango = "==4.2"\n', '[packages]\ndjango = 5\n'),
        )
        for path, old_text, malformed in malformed_cases:
            classes = self._classify(
                self._content_facts(path, old_text, malformed)
            )
            assert "unclassified" in classes, (path, classes)

    def test_round15_rename_to_versionless_fails_closed(self):
        old_py = '[project]\nname = "x"\ndependencies = ["requests==2.31.0"]\n'
        new_py = (
            '[project]\nname = "x"\n'
            'dependencies = ["evil @ https://example.com/evil.whl"]\n'
        )
        classes = self._classify(
            self._content_facts("app/pyproject.toml", old_py, new_py)
        )
        assert "unclassified" in classes
        old_npm = '{"dependencies":{"requests":"2.31.0"}}'
        new_npm = '{"dependencies":{"evil":"https://example.com/evil.tgz"}}'
        classes = self._classify(
            self._content_facts("package.json", old_npm, new_npm)
        )
        assert "unclassified" in classes
        same_name = (
            '{"dependencies":{"requests":"https://example.com/requests.tgz"}}'
        )
        classes = self._classify(
            self._content_facts("package.json", old_npm, same_name)
        )
        assert "major_updates" in classes and "unclassified" not in classes
        add_only = (
            '{"dependencies":{"requests":"2.31.0",'
            '"evil":"https://example.com/evil.tgz"}}'
        )
        assert self._classify(
            self._content_facts("package.json", old_npm, add_only)
        ) == []

    def test_round15_npm_workspace_v3_fixture_and_versions(self):
        npmws = """{
  "name": "root",
  "version": "0.0.0",
  "lockfileVersion": 3,
  "requires": true,
  "packages": {
    "": {
      "name": "root",
      "version": "0.0.0",
      "workspaces": [
        "packages/*"
      ]
    },
    "node_modules/@scope/a": {
      "resolved": "packages/a",
      "link": true
    },
    "packages/a": {
      "name": "@scope/a",
      "version": "2.0.0"
    }
  }
}
"""
        pairs, bad = auto_mode._parse_npm_lock_content(npmws)
        assert bad is False
        assert pairs == {}
        assert self._classify(
            self._content_facts("package-lock.json", npmws, npmws)
        ) == []
        ws_bump = npmws.replace('"version": "2.0.0"', '"version": "3.0.0"')
        assert self._classify(
            self._content_facts("package-lock.json", npmws, ws_bump)
        ) == []
        with_dep_old = npmws.replace(
            '    "packages/a": {',
            '    "node_modules/lodash": {\n      "version": "4.17.21"\n    },\n'
            '    "packages/a": {',
        )
        pairs, bad = auto_mode._parse_npm_lock_content(with_dep_old)
        assert bad is False
        assert pairs == {"lodash": ["4.17.21"]}
        with_dep_new = with_dep_old.replace(
            '"version": "4.17.21"', '"version": "5.0.0"'
        )
        classes = self._classify(
            self._content_facts("package-lock.json", with_dep_old, with_dep_new)
        )
        assert "major_updates" in classes and "unclassified" not in classes
        swapped_old = (
            '{"lockfileVersion": 3, "packages": {'
            '"node_modules/a": {"resolved": "https://registry/a.tgz", '
            '"integrity": "sha512-a", "version": "4.0.0"}, '
            '"node_modules/@scope/a": {"resolved": "packages/a", "link": true}, '
            '"packages/a": {"name": "@scope/a", "version": "5.0.0"}}}'
        )
        swapped_new = (
            swapped_old.replace('"version": "4.0.0"', '"version": "TEMP"')
            .replace('"version": "5.0.0"', '"version": "4.0.0"')
            .replace('"version": "TEMP"', '"version": "5.0.0"')
        )
        classes = self._classify(
            self._content_facts("package-lock.json", swapped_old, swapped_new)
        )
        assert "major_updates" in classes and "unclassified" not in classes
        named_old = (
            '{"lockfileVersion": 3, "packages": {'
            '"": {"dependencies": {"alias": "npm:real-pkg@^1.2.0"}}, '
            '"node_modules/alias": {"name": "real-pkg", "version": "1.0.0", '
            '"resolved": "x", "integrity": "y"}}}'
        )
        pairs, bad = auto_mode._parse_npm_lock_content(named_old)
        assert bad is False and pairs == {"real-pkg": ["1.0.0"]}
    def test_trailing_newline_rejected_by_sha_slug_and_host_regexes(self):
        assert auto_mode._is_sha("0" * 40) is True
        assert auto_mode._is_sha("0" * 40 + "\n") is False
        assert auto_mode._validate_slug_segments("owner", "repo") is None
        with pytest.raises(auto_mode.FactError):
            auto_mode._validate_slug_segments("evil\n", "repo")
        assert auto_mode.HOST_RE.match("github.com") is not None
        assert auto_mode.HOST_RE.match("github.com\n") is None

    def test_underscore_test_files_outside_tests_are_test_paths(self):
        assert auto_mode._is_test_path("src/foo_test.py") is True
        assert auto_mode._is_test_path("src/foo.py") is False

    def test_npm_shrinkwrap_and_requirements_allowlist_intent(self):
        assert auto_mode._is_major_update_manifest("npm-shrinkwrap.json") is True
        assert auto_mode._is_stack_dependency_path("npm-shrinkwrap.json") is True
        assert auto_mode._is_major_update_manifest("other/requirements.txt") is True
        assert auto_mode._is_stack_dependency_path("other/requirements.txt") is True
        for name in (
            "requirements-dev.txt",
            "constraints.txt",
            "poetry.lock",
            "uv.lock",
            "Pipfile.lock",
            "Pipfile",
        ):
            assert auto_mode._is_major_update_manifest(name) is True, name
            assert auto_mode._is_stack_dependency_path(name) is True, name
        assert (
            auto_mode._is_major_update_manifest("pact-plugin/telegram/requirements.txt")
            is True
        )
        assert (
            auto_mode._is_major_update_manifest(
                "bench/tasks/x/fixture/requirements.txt"
            )
            is False
        )
        assert auto_mode._is_major_update_manifest("constraints-ci.in") is True
        assert auto_mode._is_stack_dependency_path("constraints-ci.in") is True
        policy = _policy(motions=["backlog", "stack"])
        motions = auto_mode.classify_motion(
            {
                "kind": "pr",
                "number": 9,
                "labels": [],
                "author": "michael-wojcik",
                "owned": False,
                "files": ["constraints-ci.in"],
            },
            policy,
        )
        assert motions == ["stack"]


    def test_round16_exclusive_upper_prerelease_bounds_not_collapsed(self):
        old = '{"dependencies":{"widget":"^1.0.0"}}'
        for spec in (
            ">=1.0.0 <2.0.0-alpha",
            ">=1.0.0 <2.0.0-beta",
            ">=1.0.0 <2.0.0-rc.1",
            ">=1.0.0 <2.0.0-beta.1+build",
        ):
            new = '{"dependencies":{"widget":"%s"}}' % spec
            classes = self._classify(
                self._content_facts("package.json", old, new)
            )
            assert "major_updates" in classes, spec
            assert "unclassified" not in classes, spec
        assert auto_mode._adjust_exclusive_upper_bounds("<2.0.0") == "<1.0.0"
        assert (
            auto_mode._adjust_exclusive_upper_bounds("<2.0.0+build")
            == "<1.0.0+build"
        )
        assert (
            auto_mode._adjust_exclusive_upper_bounds("<2.0.0-beta")
            == "<2.0.0-beta"
        )
        bounded = '{"dependencies":{"widget":">=1.0.0 <2.0.0"}}'
        assert (
            "major_updates"
            not in self._classify(self._content_facts("package.json", old, bounded))
        )
        build_bounded = '{"dependencies":{"widget":">=1.0.0 <2.0.0+build"}}'
        assert (
            "major_updates"
            not in self._classify(
                self._content_facts("package.json", old, build_bounded)
            )
        )
        ordinary = '{"dependencies":{"widget":"1.0.0 - 1.5.0"}}'
        assert self._classify(self._content_facts("package.json", old, ordinary)) == []

    def test_round16_poetry_uv_sources_and_empty_schema_fail_closed(self):
        old_poetry = '[[package]]\nname = "django"\nversion = "4.2"\n'
        for bad_doc in ("", "foo = 1\n", "version = 1\n"):
            pairs, bad = auto_mode._parse_poetry_lock_content(bad_doc)
            assert bad is True, bad_doc
            classes = self._classify(
                self._content_facts("poetry.lock", old_poetry, bad_doc)
            )
            assert "unclassified" in classes, bad_doc
        assert auto_mode._parse_poetry_lock_content(old_poetry) == (
            {"django": ["4.2"]},
            False,
        )
        assert auto_mode._parse_poetry_lock_content(
            '[metadata]\nlock-version = "2.0"\n'
        ) == ({}, False)
        metadata_only = '[metadata]\nlock-version = "2.0"\n'
        classes = self._classify(
            self._content_facts("poetry.lock", old_poetry, metadata_only)
        )
        assert classes != []
        assert auto_mode._parse_poetry_lock_content("package = []\n") == ({}, False)
        assert auto_mode._parse_poetry_lock_content("package = []\n", uv=True)[1] is True
        assert auto_mode._parse_poetry_lock_content(
            "version = 1\npackage = []\n", uv=True
        ) == ({}, False)
        old_uv = 'version = 1\n[[package]]\nname = "django"\nversion = "4.2"\n'
        assert auto_mode._parse_poetry_lock_content(old_uv, uv=True) == (
            {"django": ["4.2"]},
            False,
        )

        mixed_source = (
            "version = 1\n[[package]]\nname = \"django\"\nversion = \"5.0\"\n"
            "source = { registry = \"https://pypi.org/simple\", editable = false }\n"
        )
        pairs, bad = auto_mode._parse_poetry_lock_content(mixed_source, uv=True)
        assert bad is True and pairs.get("django") == ["5.0"]
        classes = self._classify(
            self._content_facts("uv.lock", old_uv, mixed_source)
        )
        assert "major_updates" in classes and "unclassified" in classes

        for source in (
            'source = { editable = "." }\n',
            'source = { virtual = "." }\n',
            'source = { directory = "../pkg" }\n',
        ):
            new_uv = (
                "version = 1\n[[package]]\nname = \"django\"\nversion = \"5.0\"\n"
                + source
            )
            pairs, bad = auto_mode._parse_poetry_lock_content(new_uv, uv=True)
            assert bad is False and pairs == {"django": [None]}, source
            classes = self._classify(
                self._content_facts("uv.lock", old_uv, new_uv)
            )
            assert "major_updates" in classes, source
            assert "unclassified" not in classes, source

        virtual_false = (
            "version = 1\n[[package]]\nname = \"django\"\nversion = \"5.0\"\n"
            'source = { virtual = false }\n'
        )
        pairs, bad = auto_mode._parse_poetry_lock_content(virtual_false, uv=True)
        assert bad is True and pairs.get("django") == ["5.0"]
        classes = self._classify(
            self._content_facts("uv.lock", old_uv, virtual_false)
        )
        assert "major_updates" in classes and "unclassified" in classes

        registry_source = (
            "version = 1\n[[package]]\nname = \"django\"\nversion = \"5.0\"\n"
            'source = { registry = "https://pypi.org/simple" }\n'
        )
        assert auto_mode._parse_poetry_lock_content(registry_source, uv=True) == (
            {"django": ["5.0"]},
            False,
        )
        git_source = (
            "version = 1\n[[package]]\nname = \"django\"\nversion = \"5.0\"\n"
            'source = { git = "https://example.com/django.git", subdirectory = "pkg" }\n'
        )
        assert auto_mode._parse_poetry_lock_content(git_source, uv=True) == (
            {"django": ["5.0"]},
            False,
        )

        old_local = (
            '[[package]]\nname = "pkg"\nversion = "0.1.0"\ndevelop = true\n'
        )
        new_local = (
            '[[package]]\nname = "pkg"\nversion = "1.0.0"\ndevelop = true\n'
        )
        assert auto_mode._parse_poetry_lock_content(old_local) == (
            {"pkg": [None]},
            False,
        )
        assert auto_mode._parse_poetry_lock_content(new_local) == (
            {"pkg": [None]},
            False,
        )
        assert self._classify(
            self._content_facts("poetry.lock", old_local, new_local)
        ) == []
        old_directory = (
            '[[package]]\nname = "pkg"\nversion = "0.1.0"\n'
            'source = { type = "directory", url = "../pkg" }\n'
        )
        new_directory = (
            '[[package]]\nname = "pkg"\nversion = "1.0.0"\n'
            'source = { type = "directory", url = "../pkg" }\n'
        )
        assert auto_mode._parse_poetry_lock_content(old_directory) == (
            {"pkg": [None]},
            False,
        )
        assert auto_mode._parse_poetry_lock_content(new_directory) == (
            {"pkg": [None]},
            False,
        )
        assert self._classify(
            self._content_facts("poetry.lock", old_directory, new_directory)
        ) == []
        for bad_source in (
            'source = { type = "mystery", url = "../x" }\n',
            'source = { type = "directory", editable = "." }\n',
        ):
            doc = (
                '[[package]]\nname = "pkg"\nversion = "1.0.0"\n' + bad_source
            )
            assert auto_mode._parse_poetry_lock_content(doc)[1] is True, bad_source
        legacy = (
            '[[package]]\nname = "django"\nversion = "5.0"\n'
            'source = { type = "legacy", url = "https://pypi.org/simple" }\n'
        )
        assert auto_mode._parse_poetry_lock_content(legacy) == (
            {"django": ["5.0"]},
            False,
        )
        classes = self._classify(
            self._content_facts("poetry.lock", old_poetry, legacy)
        )
        assert "major_updates" in classes and "unclassified" not in classes

    def test_round16_npm_workspace_link_alias_and_nested_packages(self):
        for root in ("packages", "projects", "apps", "libs"):
            lock = json.dumps(
                {
                    "lockfileVersion": 3,
                    "packages": {
                        "": {"name": "root", "version": "1.0.0",
                             "workspaces": [f"{root}/*"]},
                        "node_modules/@scope/a": {"resolved": f"{root}/a", "link": True},
                        f"{root}/a": {"name": "@scope/a", "version": "1.0.0"},
                    },
                }
            )
            bump = lock.replace('"version": "1.0.0"', '"version": "2.0.0"')
            pairs, bad = auto_mode._parse_npm_lock_content(lock)
            assert pairs == {} and bad is False, root
            assert self._classify(
                self._content_facts("package-lock.json", lock, lock)
            ) == [], root
            assert self._classify(
                self._content_facts("package-lock.json", lock, bump)
            ) == [], root

        nested_old = json.dumps(
            {
                "lockfileVersion": 3,
                "packages": {
                    "": {"name": "root", "version": "1.0.0",
                         "workspaces": ["packages/*"]},
                    "node_modules/a": {"resolved": "packages/a", "link": True},
                    "packages/a": {"name": "a", "version": "1.0.0"},
                    "packages/a/node_modules/lodash": {
                        "name": "lodash", "version": "4.17.21"
                    },
                },
            }
        )
        nested_new = nested_old.replace('"4.17.21"', '"5.0.0"')
        pairs, bad = auto_mode._parse_npm_lock_content(nested_old)
        assert bad is False and pairs == {"lodash": ["4.17.21"]}
        classes = self._classify(
            self._content_facts("package-lock.json", nested_old, nested_new)
        )
        assert "major_updates" in classes and "unclassified" not in classes

        forged_old = json.dumps(
            {
                "lockfileVersion": 3,
                "packages": {
                    "": {"name": "root", "version": "1.0.0"},
                    "node_modules/foo": {"version": "1.0.0", "resolved": "x",
                                          "integrity": "y"},
                    "node_modules/bar": {"version": "2.0.0", "resolved": "x",
                                          "integrity": "y"},
                },
            }
        )
        forged_new = json.dumps(
            {
                "lockfileVersion": 3,
                "packages": {
                    "": {"name": "root", "version": "1.0.0"},
                    "node_modules/foo": {"name": "bar", "version": "2.0.0",
                                          "resolved": "x", "integrity": "y"},
                    "node_modules/bar": {"version": "2.0.0", "resolved": "x",
                                          "integrity": "y"},
                },
            }
        )
        pairs, bad = auto_mode._parse_npm_lock_content(forged_new)
        assert bad is True
        classes = self._classify(
            self._content_facts("package-lock.json", forged_old, forged_new)
        )
        assert classes != [] and "unclassified" in classes

        alias_lock = json.dumps(
            {
                "lockfileVersion": 3,
                "packages": {
                    "": {"dependencies": {"alias": "npm:real-pkg@^1.2.0"}},
                    "node_modules/alias": {
                        "name": "real-pkg", "version": "1.0.0",
                        "resolved": "x", "integrity": "y",
                    },
                },
            }
        )
        pairs, bad = auto_mode._parse_npm_lock_content(alias_lock)
        assert bad is False and pairs == {"real-pkg": ["1.0.0"]}
        alias_bump = alias_lock.replace('"version": "1.0.0"', '"version": "2.0.0"')
        classes = self._classify(
            self._content_facts("package-lock.json", alias_lock, alias_bump)
        )
        assert "major_updates" in classes and "unclassified" not in classes
        alias_no_evidence = json.dumps(
            {
                "lockfileVersion": 3,
                "packages": {
                    "": {"name": "root", "version": "1.0.0"},
                    "node_modules/alias": {
                        "name": "real-pkg", "version": "1.0.0",
                        "resolved": "x", "integrity": "y",
                    },
                },
            }
        )
        assert auto_mode._parse_npm_lock_content(alias_no_evidence)[1] is True

        parent_alias = json.dumps(
            {
                "lockfileVersion": 3,
                "packages": {
                    "": {"name": "root", "version": "1.0.0"},
                    "node_modules/parent": {
                        "version": "1.0.0", "resolved": "x", "integrity": "y",
                        "dependencies": {"alias": "npm:real@^1.0.0"},
                    },
                    "node_modules/parent/node_modules/alias": {
                        "name": "real", "version": "1.0.0",
                        "resolved": "x", "integrity": "y",
                    },
                },
            }
        )
        pairs, bad = auto_mode._parse_npm_lock_content(parent_alias)
        assert bad is False and pairs.get("real") == ["1.0.0"]

    def test_round16_pep503_and_cargo_name_normalization(self):
        classes = self._classify(
            self._content_facts(
                "requirements.txt",
                "flask==2.0.0\nfoo_bar==1.0.0\n",
                "flask==2.0.0\nfoo-bar==2.0.0\n",
            )
        )
        assert "major_updates" in classes and "unclassified" not in classes
        old_py = (
            '[project]\nname = "x"\n'
            'dependencies = ["flask==2.0.0", "foo_bar==1.0.0"]\n'
        )
        new_py = (
            '[project]\nname = "x"\n'
            'dependencies = ["flask==2.0.0", "foo-bar==2.0.0"]\n'
        )
        classes = self._classify(
            self._content_facts("app/pyproject.toml", old_py, new_py)
        )
        assert "major_updates" in classes and "unclassified" not in classes
        classes = self._classify(
            self._content_facts(
                "Cargo.toml",
                '[dependencies]\nserde_json = "1.0"\n',
                '[dependencies]\nserde-json = "2.0"\n',
            )
        )
        assert "major_updates" in classes and "unclassified" not in classes
        old_cargo_lock = (
            '[[package]]\nname = "serde_json"\nversion = "1.0.0"\n'
        )
        new_cargo_lock = (
            '[[package]]\nname = "serde-json"\nversion = "2.0.0"\n'
        )
        classes = self._classify(
            self._content_facts("Cargo.lock", old_cargo_lock, new_cargo_lock)
        )
        assert "major_updates" in classes and "unclassified" not in classes
        assert auto_mode._parse_pipfile_content(
            '[packages]\nfoo_bar = "==1.0"\n'
        )[0] == {"foo-bar": ["1.0"]}
        assert auto_mode._parse_pipfile_lock_content(
            '{"default": {"foo_bar": {"version": "==1.0"}}, "develop": {}}'
        )[0] == {"foo-bar": ["1.0"]}
        assert auto_mode._parse_poetry_lock_content(
            '[[package]]\nname = "foo_bar"\nversion = "1.0"\n'
        )[0] == {"foo-bar": ["1.0"]}
        assert auto_mode._parse_toml_content(
            '[project]\nname = "x"\ndependencies = ["foo_bar==1.0"]\n'
        )[0] == {"foo-bar": ["1.0"]}
        assert auto_mode._parse_cargo_content(
            '[dependencies]\nfoo_bar = "1.0"\n'
        )[0] == {"foo-bar": ["1.0"]}
        # unchanged names and companion controls stay clean
        assert self._classify(
            self._content_facts(
                "requirements.txt",
                "flask==2.0.0\nfoo_bar==1.0.0\n",
                "flask==2.0.0\nfoo_bar==1.0.0\n",
            )
        ) == []
        assert self._classify(
            self._content_facts(
                "requirements.txt",
                "flask==2.0.0\nfoo_bar==1.0.0\n",
                "flask==2.0.1\nfoo-bar==1.0.0\n",
            )
        ) == []

    def test_round16_requirements_urls_editable_and_includes(self):
        for line, name in (
            ("https://example.com/evil-5.0-py3-none-any.whl", "evil"),
            ("https://example.com/evil_pkg-5.0-1-py3-none-any.whl", "evil-pkg"),
            ("https://example.com/evil.tar.gz", "evil"),
            ("https://example.com/evil.zip", "evil"),
            ("https://example.com/evil.tgz", "evil"),
            ("git+https://github.com/evil/requests.git#egg=requests", "requests"),
            (
                "git+https://github.com/evil/requests.git#egg=requests[extra]==2.0",
                "requests",
            ),
            ("-e git+https://github.com/evil/requests.git#egg=requests", "requests"),
            ("--editable git+https://github.com/evil/requests.git#egg=requests", "requests"),
        ):
            pairs, ok = auto_mode._parse_manifest_line(line, "requirements")
            assert ok is True and pairs == [(name, None)], line
            if not line.startswith(("-e", "--editable")):
                pairs, ok = auto_mode._parse_requirement_item(line)
                assert ok is True and pairs == [(name, None)], line
        for bad_line in (
            "https://example.com/",
            "https://example.com",
            "-e .",
            "--editable=..",
        ):
            assert auto_mode._parse_manifest_line(
                bad_line, "requirements"
            ) == ([], False), bad_line
        classes = self._classify(
            self._content_facts(
                "requirements.txt",
                "django==4.2\n",
                "https://example.com/evil-5.0-py3-none-any.whl\n",
            )
        )
        assert classes != []
        for new_line in (
            "flask==2.0.0\ngit+https://github.com/evil/requests.git#egg=requests\n",
            "flask==2.0.0\n-e git+https://github.com/evil/requests.git#egg=requests\n",
        ):
            classes = self._classify(
                self._content_facts(
                    "requirements.txt",
                    "requests==2.31.0\nflask==2.0.0\n",
                    new_line,
                )
            )
            assert "major_updates" in classes, new_line
            assert "unclassified" not in classes, new_line

        for line in (
            "-r base.txt",
            "-c base.txt",
            "--requirement base.txt",
            "--requirement=base.txt",
            "--constraint base.txt",
            "--constraint=base.txt",
            "-rbase.txt",
            "-cbase.txt",
            "-r requirements.txt",
            "-rrequirements.txt",
            "--requirement requirements.txt",
            "--requirement=requirements.txt",
            "--constraint constraints.txt",
            "--constraint=constraints.txt",
            "-r ../requirements.txt",
            "-r https://example.com/requirements.txt",
            "-r /tmp/evil/requirements.txt",
            '-r "unterminated',
        ):
            assert auto_mode._parse_manifest_line(
                line, "requirements"
            ) == ([], False), line
            classes = self._classify(
                self._content_facts(
                    "requirements.txt", "django==4.2\n",
                    "django==4.2\n" + line + "\n",
                )
            )
            assert "unclassified" in classes, line
        assert auto_mode._parse_manifest_line("-r ../base.txt", "requirements") == (
            [],
            False,
        )

    def test_round17_requirements_includes_and_cold_extra_file(self):
        old_req = "django==4.2\n"
        include_facts = _facts(
            files=[
                _file("requirements.txt"),
                _file("requirements-extra.txt", status="A", old_mode="000000"),
            ],
            paths=["requirements.txt", "requirements-extra.txt"],
            numstat={
                "requirements.txt": {"added": 1, "deleted": 1, "binary": False},
                "requirements-extra.txt": {"added": 1, "deleted": 0, "binary": False},
            },
            added_lines={
                "requirements.txt": ["-r requirements-extra.txt"],
                "requirements-extra.txt": ["django==5.0"],
            },
            deleted_lines={"requirements.txt": ["django==4.2"]},
            manifest_contents={
                "requirements.txt": {
                    "old": old_req,
                    "new": "-r requirements-extra.txt\n",
                    "old_error": None,
                    "new_error": None,
                },
                "requirements-extra.txt": {
                    "old": "",
                    "new": "django==5.0\n",
                    "old_error": None,
                    "new_error": None,
                },
            },
        )
        classes = self._classify(include_facts)
        assert classes != [] and "unclassified" in classes

        for line in (
            "-r base.txt",
            "-c base.txt",
            "--requirement base.txt",
            "--requirement=base.txt",
            "--constraint base.txt",
            "--constraint=base.txt",
            "-rbase.txt",
            "-cbase.txt",
            "-r requirements.txt",
            "-r requirements-extra.txt",
            "-r ../requirements.txt",
            "-r https://example.com/requirements.txt",
            "-r /tmp/abs/requirements.txt",
            '-r "unterminated',
            "-r 'unterminated",
        ):
            assert auto_mode._parse_manifest_line(
                line, "requirements"
            ) == ([], False), line
        for new_line in (
            "django==4.2\n-r requirements.txt\n",
            "django==4.2\n-c base.txt\n",
            "django==4.2\n--requirement=base.txt\n",
            "django==4.2\n--constraint base.txt\n",
            'django==4.2\n-r "unterminated\n',
        ):
            classes = self._classify(
                self._content_facts("requirements.txt", old_req, new_line)
            )
            assert "unclassified" in classes, new_line
        cyclic = _facts(
            files=[_file("requirements.txt"), _file("requirements-other.txt")],
            paths=["requirements.txt", "requirements-other.txt"],
            numstat={
                "requirements.txt": {"added": 1, "deleted": 1, "binary": False},
                "requirements-other.txt": {"added": 1, "deleted": 1, "binary": False},
            },
            added_lines={
                "requirements.txt": ["-r requirements-other.txt"],
                "requirements-other.txt": ["-r requirements.txt"],
            },
            deleted_lines={
                "requirements.txt": ["django==4.2"],
                "requirements-other.txt": ["flask==2.0.0"],
            },
            manifest_contents={
                "requirements.txt": {
                    "old": old_req,
                    "new": "-r requirements-other.txt\n",
                    "old_error": None,
                    "new_error": None,
                },
                "requirements-other.txt": {
                    "old": "flask==2.0.0\n",
                    "new": "-r requirements.txt\n",
                    "old_error": None,
                    "new_error": None,
                },
            },
        )
        assert "unclassified" in self._classify(cyclic)

    def test_round17_go_mod_exclude_not_dependency_pairs(self):
        base = (
            "module example.com/m\n\n"
            "go 1.22\n\n"
            "require example.com/x v1.2.0\n\n"
            "exclude example.com/x v2.0.0\n"
        )
        assert self._classify(self._content_facts("go.mod", base, base)) == []
        exclude_bump = base.replace(
            "exclude example.com/x v2.0.0", "exclude example.com/x v3.0.0"
        )
        assert (
            self._classify(self._content_facts("go.mod", base, exclude_bump)) == []
        )
        block = (
            "module example.com/m\n\n"
            "go 1.22\n\n"
            "require (\n"
            "\texample.com/x v1.2.0\n"
            ")\n\n"
            "exclude (\n"
            "\texample.com/x v2.0.0\n"
            ")\n"
        )
        block_bump = block.replace("v2.0.0", "v2.1.0")
        assert (
            self._classify(self._content_facts("go.mod", block, block_bump)) == []
        )
        facts = _facts(
            files=[_file("go.mod")],
            paths=["go.mod"],
            numstat={"go.mod": {"added": 2, "deleted": 1, "binary": False}},
            added_lines={
                "go.mod": [
                    "require example.com/x v1.2.0",
                    "exclude example.com/x v2.0.0",
                ]
            },
            deleted_lines={"go.mod": ["require example.com/x v1.2.0"]},
        )
        assert self._classify(facts) == []
        bad_exclude = base.replace(
            "exclude example.com/x v2.0.0", "exclude example.com/x bad"
        )
        assert "unclassified" in self._classify(
            self._content_facts("go.mod", base, bad_exclude)
        )

    def test_round17_attached_short_editable_requirements(self):
        for line in (
            "-egit+https://github.com/evil/requests.git#egg=requests",
            "-e./requests",
            "-e./requests/",
            "-e=./requests",
            "-e=./requests/",
            "--editable=./requests",
            "--editable ./requests",
            "--editable=git+https://github.com/evil/requests.git#egg=requests",
        ):
            pairs, ok = auto_mode._parse_manifest_line(line, "requirements")
            assert ok is True and pairs == [("requests", None)], line
        for line in (
            "-e",
            "-e=",
            "-e.",
            "-e./",
            "--editable",
            "--editable=..",
        ):
            assert auto_mode._parse_manifest_line(
                line, "requirements"
            ) == ([], False), line
        old = "requests==2.31.0\nflask==2.0.0\n"
        for new_line in (
            "flask==2.0.0\n-egit+https://github.com/evil/requests.git#egg=requests\n",
            "flask==2.0.0\n-e./requests\n",
            "flask==2.0.0\n-e./requests/\n",
            "flask==2.0.0\n-e=./requests\n",
        ):
            classes = self._classify(
                self._content_facts("requirements.txt", old, new_line)
            )
            assert "major_updates" in classes, new_line
            assert "unclassified" not in classes, new_line
        classes = self._classify(
            self._content_facts(
                "requirements.txt", "requests==2.31.0\n", "-e./requests\n"
            )
        )
        assert "major_updates" in classes and "unclassified" not in classes

    def test_round17_npm_alias_and_link_evidence(self):
        def lock(packages):
            return json.dumps({"lockfileVersion": 3, "packages": packages})

        genuine_old = lock(
            {
                "": {"dependencies": {"alias": "npm:real-pkg@^1.0.0"}},
                "node_modules/alias": {
                    "name": "real-pkg",
                    "version": "1.0.0",
                    "resolved": "x",
                    "integrity": "y",
                },
            }
        )
        genuine_new = genuine_old.replace(
            '"name": "real-pkg", "version": "1.0.0"',
            '"name": "real-pkg", "version": "1.1.0"',
        )
        assert self._classify(
            self._content_facts("package-lock.json", genuine_old, genuine_new)
        ) == []
        assert auto_mode._parse_npm_lock_content(genuine_new) == (
            {"real-pkg": ["1.1.0"]},
            False,
        )

        root_forged_old = lock(
            {
                "": {"name": "root", "version": "1.0.0"},
                "node_modules/foo": {
                    "version": "1.0.0",
                    "resolved": "x",
                    "integrity": "y",
                },
                "node_modules/bar": {
                    "version": "2.0.0",
                    "resolved": "x",
                    "integrity": "y",
                },
            }
        )
        root_forged_new = lock(
            {
                "": {
                    "name": "root",
                    "version": "1.0.0",
                    "dependencies": {"foo": "npm:bar@^2.0.0"},
                },
                "node_modules/foo": {
                    "name": "bar",
                    "version": "2.0.0",
                    "resolved": "x",
                    "integrity": "y",
                },
                "node_modules/bar": {
                    "version": "2.0.0",
                    "resolved": "x",
                    "integrity": "y",
                },
            }
        )
        nested_fallback_old = lock(
            {
                "": {"dependencies": {"alias": "npm:real@^1.0.0"}},
                "node_modules/parent": {
                    "version": "1.0.0",
                    "resolved": "x",
                    "integrity": "y",
                },
                "node_modules/parent/node_modules/alias": {
                    "name": "real",
                    "version": "1.0.0",
                    "resolved": "x",
                    "integrity": "y",
                },
            }
        )
        nested_fallback_new = nested_fallback_old.replace(
            '"name": "real", "version": "1.0.0"',
            '"name": "real", "version": "1.1.0"',
        )
        parent_new_only_old = lock(
            {
                "": {"dependencies": {"alias": "npm:real@^1.0.0"}},
                "node_modules/parent": {
                    "version": "1.0.0",
                    "resolved": "x",
                    "integrity": "y",
                },
                "node_modules/parent/node_modules/alias": {
                    "name": "real",
                    "version": "1.0.0",
                    "resolved": "x",
                    "integrity": "y",
                },
            }
        )
        parent_new_only_new = lock(
            {
                "": {"dependencies": {"alias": "npm:real@^1.0.0"}},
                "node_modules/parent": {
                    "version": "1.0.0",
                    "resolved": "x",
                    "integrity": "y",
                    "dependencies": {"alias": "npm:real@^1.0.0"},
                },
                "node_modules/parent/node_modules/alias": {
                    "name": "real",
                    "version": "1.1.0",
                    "resolved": "x",
                    "integrity": "y",
                },
            }
        )
        for label, old, new in (
            ("root_alias_evidence_forged", root_forged_old, root_forged_new),
            (
                "nested_root_fallback_forge",
                nested_fallback_old,
                nested_fallback_new,
            ),
            (
                "parent_alias_evidence_forged",
                parent_new_only_old,
                parent_new_only_new,
            ),
        ):
            classes = self._classify(
                self._content_facts("package-lock.json", old, new)
            )
            assert classes != [] and "unclassified" in classes, label

        link_old = lock(
            {
                "": {"name": "root", "version": "1.0.0"},
                "node_modules/foo": {
                    "version": "1.0.0",
                    "resolved": "https://registry.example.com/foo-1.0.0.tgz",
                    "integrity": "y",
                },
            }
        )
        link_new = lock(
            {
                "": {"name": "root", "version": "1.0.0"},
                "node_modules/foo": {"resolved": "projects/foo", "link": True},
                "projects/foo": {"name": "foo", "version": "5.0.0"},
            }
        )
        classes = self._classify(
            self._content_facts("package-lock.json", link_old, link_new)
        )
        assert classes != [] and "unclassified" in classes
        ws_old = lock(
            {
                "": {
                    "name": "root",
                    "version": "0.0.0",
                    "workspaces": ["projects/*"],
                },
                "node_modules/foo": {"resolved": "projects/foo", "link": True},
                "projects/foo": {"name": "foo", "version": "1.0.0"},
            }
        )
        ws_new = lock(
            {
                "": {
                    "name": "root",
                    "version": "0.0.0",
                    "workspaces": ["projects/*"],
                },
                "node_modules/foo": {"resolved": "projects/foo", "link": True},
                "projects/foo": {"name": "foo", "version": "5.0.0"},
            }
        )
        assert self._classify(
            self._content_facts("package-lock.json", ws_old, ws_new)
        ) == []

    def test_round17_bare_zero_prerelease_upper_bound(self):
        old = '{"dependencies":{"widget":"^1.0.0"}}'
        for spec in (">=1.0.0 <2.0.0-0", ">=1.0.0 <2.0.0-0+build"):
            new = '{"dependencies":{"widget":"%s"}}' % spec
            classes = self._classify(
                self._content_facts("package.json", old, new)
            )
            assert "major_updates" not in classes, spec
            assert "unclassified" not in classes, spec
        for spec in (
            ">=1.0.0 <2.0.0-0.0",
            ">=1.0.0 <2.0.0-1",
            ">=1.0.0 <2.0.0-alpha",
            ">=1.0.0 <2.0.0-beta",
            ">=1.0.0 <2.0.0-rc.1",
        ):
            new = '{"dependencies":{"widget":"%s"}}' % spec
            classes = self._classify(
                self._content_facts("package.json", old, new)
            )
            assert "major_updates" in classes, spec
            assert "unclassified" not in classes, spec
        assert auto_mode._adjust_exclusive_upper_bounds("<2.0.0-0") == "<1.0.0"
        assert auto_mode._adjust_exclusive_upper_bounds(
            "<2.0.0-0+build"
        ) in ("<1.0.0+build", "<1.0.0")
        for untouched in (
            "<2.0.0-0.0",
            "<2.0.0-1",
            "<2.0.0-alpha",
            "<2.0.0-beta",
            "<2.0.0-rc.1",
        ):
            assert auto_mode._adjust_exclusive_upper_bounds(untouched) == untouched

    def test_round17_malformed_bracket_url_fails_closed(self):
        for line in (
            "https://[",
            "-e https://[",
            "-ehttps://[",
            "--editable=https://[",
        ):
            assert auto_mode._parse_manifest_line(
                line, "requirements"
            ) == ([], False), line
        assert auto_mode._derive_requirement_name("https://[") is None
        assert auto_mode._parse_remote_url("https://[") is None
        old_req = "django==4.2\n"
        for new_line in (
            "https://[\n",
            "django==4.2\nhttps://[\n",
            "-e https://[\n",
            "-ehttps://[\n",
        ):
            classes = self._classify(
                self._content_facts("requirements.txt", old_req, new_line)
            )
            assert "unclassified" in classes, new_line
        old_py = (
            '[project]\nname = "x"\n'
            'dependencies = ["django==4.2"]\n'
        )
        new_py = (
            '[project]\nname = "x"\n'
            'dependencies = ["https://["]\n'
        )
        assert "unclassified" in self._classify(
            self._content_facts("app/pyproject.toml", old_py, new_py)
        )

    def test_round17_uv_version_must_be_int(self):
        old_uv = 'version = 1\n[[package]]\nname = "django"\nversion = "4.2"\n'
        assert auto_mode._parse_poetry_lock_content(old_uv, uv=True) == (
            {"django": ["4.2"]},
            False,
        )
        for malformed in (
            'version = "garbage"\n[[package]]\nname = "django"\nversion = "4.2"\n',
            "version = true\n[[package]]\nname = \"django\"\nversion = \"4.2\"\n",
            "version = 1.5\n[[package]]\nname = \"django\"\nversion = \"4.2\"\n",
        ):
            pairs, bad = auto_mode._parse_poetry_lock_content(malformed, uv=True)
            assert bad is True and pairs.get("django") == ["4.2"], malformed
            classes = self._classify(
                self._content_facts("uv.lock", old_uv, malformed)
            )
            assert "unclassified" in classes, malformed

    def test_round18_pep440_exclusive_upper_bound_suffixes(self):
        for suffix in (".post1", "b1", "rc1", ".dev1", "-0"):
            old_req = "foo<2.0.0\n"
            new_req = f"foo<2.0.0{suffix}\n"
            classes = self._classify(
                self._content_facts("requirements.txt", old_req, new_req)
            )
            assert "major_updates" in classes, suffix
            assert "unclassified" not in classes, suffix
            old_py = (
                '[project]\nname = "x"\n'
                'dependencies = ["foo<2.0.0"]\n'
            )
            new_py = (
                '[project]\nname = "x"\n'
                f'dependencies = ["foo<2.0.0{suffix}"]\n'
            )
            classes = self._classify(
                self._content_facts("app/pyproject.toml", old_py, new_py)
            )
            assert "major_updates" in classes, suffix
            assert "unclassified" not in classes, suffix
        assert auto_mode._adjust_exclusive_upper_bounds("<2.0.0", pep440=True) == "<1.0.0"
        assert auto_mode._adjust_exclusive_upper_bounds("<2.0.0.post1", pep440=True) == "<2.0.0.post1"
        assert auto_mode._adjust_exclusive_upper_bounds("<2.0.0-0", pep440=True) == "<2.0.0-0"
        assert auto_mode._adjust_exclusive_upper_bounds("<2.0.0-0") == "<1.0.0"
        assert auto_mode._adjust_exclusive_upper_bounds("<2.0.0-0+build") == "<1.0.0+build"
        old_pkg = '{"dependencies":{"widget":"^1.0.0"}}'
        for spec in (">=1.0.0 <2.0.0", ">=1.0.0 <2.0.0-0", ">=1.0.0 <2.0.0-0+build"):
            new_pkg = '{"dependencies":{"widget":"%s"}}' % spec
            classes = self._classify(
                self._content_facts("package.json", old_pkg, new_pkg)
            )
            assert "major_updates" not in classes, spec
            assert "unclassified" not in classes, spec
        for spec in (">=1.0.0 <2.0.0-beta", ">=1.0.0 <2.0.0-rc.1"):
            new_pkg = '{"dependencies":{"widget":"%s"}}' % spec
            classes = self._classify(
                self._content_facts("package.json", old_pkg, new_pkg)
            )
            assert "major_updates" in classes, spec

    def test_round18_npm_lock_sections_and_versionless_entries(self):
        v1_old = (
            '{"lockfileVersion":1,"dependencies":{"foo":{"version":"1.0.0"}}}'
        )
        v1_new = (
            '{"lockfileVersion":1,"dependencies":{"foo":{"version":"2.0.0"}},'
            '"packages":{}}'
        )
        classes = self._classify(
            self._content_facts("package-lock.json", v1_old, v1_new)
        )
        assert "unclassified" in classes
        pairs, bad = auto_mode._parse_npm_lock_content(v1_new)
        assert bad is True
        assert pairs.get("foo") == ["2.0.0"]

        v2_old = json.dumps(
            {
                "lockfileVersion": 2,
                "dependencies": {"foo": {"version": "1.0.0"}},
                "packages": {"node_modules/foo": {"version": "1.0.0"}},
            }
        )
        v2_new = json.dumps(
            {
                "lockfileVersion": 2,
                "dependencies": {"foo": {"version": "2.0.0"}},
                "packages": {"node_modules/foo": {"version": "1.0.0"}},
            }
        )
        classes = self._classify(
            self._content_facts("package-lock.json", v2_old, v2_new)
        )
        assert "unclassified" in classes
        pairs, bad = auto_mode._parse_npm_lock_content(v2_new)
        assert bad is True
        assert pairs.get("foo") == ["1.0.0", "2.0.0"]
        v2_consistent = json.dumps(
            {
                "lockfileVersion": 2,
                "dependencies": {"foo": {"version": "2.0.0"}},
                "packages": {"node_modules/foo": {"version": "2.0.0"}},
            }
        )
        classes = self._classify(
            self._content_facts("package-lock.json", v2_old, v2_consistent)
        )
        assert "major_updates" in classes and "unclassified" not in classes
        assert auto_mode._parse_npm_lock_content(v2_consistent) == (
            {"foo": ["2.0.0"]},
            False,
        )

        v2_missing_packages = json.dumps(
            {
                "lockfileVersion": 2,
                "dependencies": {"foo": {"version": "1.0.0"}},
            }
        )
        pairs, bad = auto_mode._parse_npm_lock_content(v2_missing_packages)
        assert bad is True
        classes = self._classify(
            self._content_facts(
                "package-lock.json", v2_old, v2_missing_packages
            )
        )
        assert "unclassified" in classes

        versionless_old = (
            '{"lockfileVersion":3,"packages":{"node_modules/foo":'
            '{"version":"1.0.0"}}}'
        )
        v3_with_dependencies = json.dumps(
            {
                "lockfileVersion": 3,
                "packages": {"node_modules/foo": {"version": "1.0.0"}},
                "dependencies": {"foo": {"version": "1.0.0"}},
            }
        )
        pairs, bad = auto_mode._parse_npm_lock_content(v3_with_dependencies)
        assert bad is True
        classes = self._classify(
            self._content_facts(
                "package-lock.json", versionless_old, v3_with_dependencies
            )
        )
        assert "unclassified" in classes

        versionless_new = (
            '{"lockfileVersion":3,"packages":{"node_modules/foo":{}}}'
        )
        pairs, bad = auto_mode._parse_npm_lock_content(versionless_new)
        assert bad is True and pairs == {}
        classes = self._classify(
            self._content_facts(
                "package-lock.json", versionless_old, versionless_new
            )
        )
        assert "unclassified" in classes

    def test_round18_renamed_alias_dependency_identity(self):
        cargo_old = '[dependencies]\nserde = "1.0"\ntokio = "1.0"\n'
        cargo_new = (
            '[dependencies]\n'
            'serde_new = { package = "serde", version = "2.0" }\n'
            'tokio = "1.0"\n'
        )
        classes = self._classify(
            self._content_facts("Cargo.toml", cargo_old, cargo_new)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes
        cargo_same = (
            '[dependencies]\n'
            'serde_new = { package = "serde", version = "1.0" }\n'
            'tokio = "1.0"\n'
        )
        classes = self._classify(
            self._content_facts("Cargo.toml", cargo_old, cargo_same)
        )
        assert "major_updates" not in classes
        assert "unclassified" not in classes
        pairs, bad = auto_mode._parse_cargo_content(cargo_new)
        assert bad is False and pairs["serde"] == ["2.0"]

        npm_old = '{"dependencies":{"serde":"^1.0.0","tokio":"^1.0.0"}}'
        npm_new = (
            '{"dependencies":{"serde_new":"npm:serde@^2.0.0",'
            '"tokio":"^1.0.0"}}'
        )
        classes = self._classify(
            self._content_facts("package.json", npm_old, npm_new)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes
        pairs, bad = auto_mode._parse_npm_content(npm_new)
        assert bad is False and pairs["serde"] == ["2.0.0"]
        npm_same = (
            '{"dependencies":{"serde_new":"npm:serde@^1.0.0",'
            '"tokio":"^1.0.0"}}'
        )
        classes = self._classify(
            self._content_facts("package.json", npm_old, npm_same)
        )
        assert "major_updates" not in classes
        assert "unclassified" not in classes

    def test_round18_pnpm_empty_inline_importer(self):
        lock = (
            "lockfileVersion: '9.0'\n"
            "importers:\n"
            "  .: {}\n"
            "  packages/foo: {}\n"
            "packages:\n"
            "  foo@1.0.0: {}\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(lock)
        assert bad is False and pairs == {"foo": ["1.0.0"]}
        assert self._classify(
            self._content_facts("pnpm-lock.yaml", lock, lock)
        ) == []
        after_mixed = (
            "lockfileVersion: '9.0'\n"
            "importers:\n"
            "  .:\n"
            "    dependencies: {}\n"
            "  packages/foo: {}\n"
            "packages:\n"
            "  foo@2.0.0: {}\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(after_mixed)
        assert bad is False and pairs == {"foo": ["2.0.0"]}
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", lock, after_mixed)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes

    def test_round18_package_manager_metadata_key(self):
        old = 'packageManager = "pnpm@7"\n'
        new = 'packageManager = "pnpm@8"\n'
        pairs, bad = auto_mode._parse_toml_content(new)
        assert bad is False and pairs == {}
        classes = self._classify(
            self._content_facts("app/pyproject.toml", old, new)
        )
        assert "major_updates" not in classes
        assert "unclassified" not in classes
        old_with_dep = (
            'packageManager = "pnpm@7"\n'
            '[project]\nname = "x"\ndependencies = ["foo==1.0"]\n'
        )
        new_with_dep = (
            'packageManager = "pnpm@8"\n'
            '[project]\nname = "x"\ndependencies = ["foo==2.0"]\n'
        )
        classes = self._classify(
            self._content_facts(
                "app/pyproject.toml", old_with_dep, new_with_dep
            )
        )
        assert "major_updates" in classes

    def test_round18_go_mod_tab_directives(self):
        assert auto_mode._parse_manifest_line(
            "exclude\texample.com/x v2.0.0", "go_mod"
        ) == ([], True)
        assert auto_mode._parse_manifest_line(
            "retract\tv1.0.0", "go_mod"
        ) == ([], True)
        assert auto_mode._parse_manifest_line(
            "retract\tv2.0.0", "go_mod"
        ) == ([], True)
        base = (
            "module example.com/m\n\n"
            "go 1.22\n\n"
            "require\texample.com/x v1.2.0\n\n"
            "exclude\texample.com/x v2.0.0\n\n"
            "retract\tv1.0.0\n"
        )
        assert self._classify(self._content_facts("go.mod", base, base)) == []
        retract_bump = base.replace("retract\tv1.0.0", "retract\tv2.0.0")
        assert self._classify(
            self._content_facts("go.mod", base, retract_bump)
        ) == []
        pairs, bad = auto_mode._manifest_pairs_for_lines(
            base.splitlines(), "go_mod"
        )
        assert bad is False and pairs == {"example.com/x": ["1.2.0"]}
        tab_block = (
            "module example.com/m\n\n"
            "exclude\t(\n"
            "\texample.com/x v2.0.0\n"
            ")\n\n"
            "retract\t(\n"
            "\tv1.0.0\n"
            ")\n"
        )
        pairs, bad = auto_mode._manifest_pairs_for_lines(
            tab_block.splitlines(), "go_mod"
        )
        assert bad is False and pairs == {}
        tab_block_bump = tab_block.replace("\tv1.0.0", "\tv2.0.0")
        assert self._classify(
            self._content_facts("go.mod", tab_block, tab_block_bump)
        ) == []

    def test_round18_npm_link_entry_evidence(self):
        def lock(packages):
            return json.dumps({"lockfileVersion": 3, "packages": packages})

        old_replace = lock(
            {
                "node_modules/a": {"resolved": "projects/a", "link": True},
                "projects/a": {"name": "a", "version": "1.0.0"},
                "node_modules/foo": {
                    "version": "1.0.0",
                    "resolved": "x",
                    "integrity": "y",
                },
            }
        )
        new_replace = lock(
            {
                "node_modules/a": {"resolved": "projects/a", "link": True},
                "projects/a": {"name": "a", "version": "1.0.0"},
                "node_modules/foo": {"resolved": "projects/a", "link": True},
            }
        )
        classes = self._classify(
            self._content_facts(
                "package-lock.json", old_replace, new_replace
            )
        )
        assert "unclassified" in classes

        old_removed = lock(
            {
                "node_modules/a": {"resolved": "packages/a", "link": True},
                "packages/a": {"name": "a", "version": "1.0.0"},
            }
        )
        new_removed = lock(
            {"packages/a": {"name": "a", "version": "1.0.0"}}
        )
        classes = self._classify(
            self._content_facts(
                "package-lock.json", old_removed, new_removed
            )
        )
        assert "unclassified" in classes

        old_same = old_removed
        new_same = lock(
            {
                "node_modules/a": {"resolved": "packages/a", "link": True},
                "packages/a": {"name": "a", "version": "2.0.0"},
            }
        )
        assert self._classify(
            self._content_facts("package-lock.json", old_same, new_same)
        ) == []

        old_targets = lock(
            {
                "node_modules/a": {"resolved": "projects/a", "link": True},
                "projects/a": {"name": "a", "version": "1.0.0"},
                "node_modules/b": {"resolved": "projects/b", "link": True},
                "projects/b": {"name": "b", "version": "1.0.0"},
            }
        )
        new_targets = lock(
            {
                "node_modules/a": {"resolved": "projects/b", "link": True},
                "projects/a": {"name": "a", "version": "1.0.0"},
                "node_modules/b": {"resolved": "projects/b", "link": True},
                "projects/b": {"name": "b", "version": "1.0.0"},
            }
        )
        classes = self._classify(
            self._content_facts(
                "package-lock.json", old_targets, new_targets
            )
        )
        assert "unclassified" in classes

    def test_round18_option_requirement_items_and_positive_uv_version(self):
        for text in ("--editable", "--editablefoo", "-x", "-foo", "-1", "-"):
            assert auto_mode._parse_requirement_item(text) == (
                auto_mode._parse_manifest_line(text, "requirements")
            ), text
        assert auto_mode._parse_requirement_item("--editablefoo")[0] == []
        assert auto_mode._parse_requirement_item("--editable")[0] == []
        assert auto_mode._parse_requirement_item(
            "--editable=./requests"
        ) == ([("requests", None)], True)
        old_uv = 'version = 1\n[[package]]\nname = "django"\nversion = "4.2"\n'
        assert auto_mode._parse_poetry_lock_content(old_uv, uv=True) == (
            {"django": ["4.2"]},
            False,
        )
        for literal in ("0", "-1"):
            malformed = (
                f"version = {literal}\n[[package]]\n"
                'name = "django"\nversion = "4.2"\n'
            )
            pairs, bad = auto_mode._parse_poetry_lock_content(
                malformed, uv=True
            )
            assert bad is True and pairs.get("django") == ["4.2"], literal
            classes = self._classify(
                self._content_facts("uv.lock", old_uv, malformed)
            )
            assert "unclassified" in classes, literal

    def test_round19_pep440_epoch_exclusive_upper_bounds(self):
        for old_spec, new_spec in (
            ("<2.0.0", "<1!1.0.0"),
            ("<1!2.0.0", "<2!1.0.0"),
            ("<1!1.0.0", "<1!2.0.0"),
        ):
            old_req = f"foo{old_spec}\n"
            new_req = f"foo{new_spec}\n"
            classes = self._classify(
                self._content_facts("requirements.txt", old_req, new_req)
            )
            assert "major_updates" in classes, (old_spec, new_spec)
            assert "unclassified" not in classes, (old_spec, new_spec)
            old_py = (
                '[project]\nname = "x"\n'
                f'dependencies = ["foo{old_spec}"]\n'
            )
            new_py = (
                '[project]\nname = "x"\n'
                f'dependencies = ["foo{new_spec}"]\n'
            )
            classes = self._classify(
                self._content_facts("app/pyproject.toml", old_py, new_py)
            )
            assert "major_updates" in classes, (old_spec, new_spec)
            assert "unclassified" not in classes, (old_spec, new_spec)
        assert (
            auto_mode._adjust_exclusive_upper_bounds("<1!1.0.0", pep440=True)
            == "<1!0.0.0"
        )
        assert (
            auto_mode._adjust_exclusive_upper_bounds(
                "<1!1.0.0.post1", pep440=True
            )
            == "<1!1.0.0.post1"
        )
        assert auto_mode._version_from_spec("<1!1.0.0", pep440=True) == (
            True,
            "1!0.0.0",
        )
        assert auto_mode._version_from_spec("==1!1.0.0", pep440=True) == (
            True,
            "1!1.0.0",
        )
        assert auto_mode._version_key("1!1.0.0") > auto_mode._version_key(
            "5.0.0"
        )
        same = self._classify(
            self._content_facts(
                "requirements.txt", "foo<1!1.0.0\n", "foo<1!1.0.0\n"
            )
        )
        assert same == []

    def test_round19_pnpm_malformed_shapes_fail_closed(self):
        base = "lockfileVersion: '9.0'\npackages:\n  foo@1.0.0: {}\n"
        bad_docs = {
            "unknown_top_block": (
                "lockfileVersion: '9.0'\nbadTop@1.0.0:\n"
                "  version: 1.0.0\n"
                "packages:\n  foo@1.0.0: {}\n"
            ),
            "top_flow_patched": (
                base
                + "patchedDependencies: {foo@1.0.0: patches/foo.patch}\n"
            ),
            "nested_patch_empty_path": (
                base
                + "patchedDependencies:\n  foo@1.0.0:\n"
                "    hash: abc\n    path: ''\n"
            ),
            "scalar_patch_empty": (
                base + "patchedDependencies:\n  foo@1.0.0: ''\n"
            ),
            "package_body_empty_map": (
                "lockfileVersion: '9.0'\npackages:\n  foo@1.0.0:\n"
                "    dependencies:\n      bar: {}\n"
            ),
            "package_body_empty_list": (
                "lockfileVersion: '9.0'\npackages:\n  foo@1.0.0:\n"
                "    dependencies:\n      bar: []\n"
            ),
            "indented_after_top_level": (
                "lockfileVersion: '9.0'\n  badTop@2.0.0:\n"
                "    version: 2.0.0\npackages:\n  foo@1.0.0: {}\n"
            ),
        }
        for name, doc in bad_docs.items():
            _, bad = auto_mode._parse_pnpm_content(doc)
            assert bad is True, name
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", base, doc)
            )
            assert "unclassified" in classes, name
        valid_patched = (
            base
            + "patchedDependencies:\n  foo@1.0.0:\n"
            "    hash: abc\n    path: patches/foo.patch\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(valid_patched)
        assert bad is False and pairs == {"foo": ["1.0.0"]}
        valid_dep = (
            "lockfileVersion: '9.0'\npackages:\n  foo@1.0.0:\n"
            "    dependencies:\n      bar: 1.0.0\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(valid_dep)
        assert bad is False and pairs == {"foo": ["1.0.0"]}
        legacy = (
            "lockfileVersion: '5.4'\n"
            "packages:\n"
            "  foo@1.9.0:\n    version: 1.9.0\n"
            "    resolution: {integrity: sha512-old}\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(legacy)
        assert bad is False and pairs == {"foo": ["1.9.0"]}

    def test_round19_npm_link_noncanonical_path_keys(self):
        def lock(packages):
            return json.dumps({"lockfileVersion": 3, "packages": packages})

        old = lock(
            {
                "node_modules/a": {"resolved": "projects/a", "link": True},
                "projects/a": {"name": "a", "version": "1.0.0"},
                "node_modules/foo": {
                    "version": "1.0.0",
                    "resolved": "x",
                    "integrity": "y",
                },
            }
        )
        prior = auto_mode._npm_lock_prior_context(old)
        for key in (
            "node_modules/./foo",
            "node_modules//foo",
            "node_modules/x/../foo",
            "node_modules/FOO",
            "Node_Modules/foo",
            "node_modules/sub/node_modules/foo",
        ):
            new = lock(
                {
                    "node_modules/a": {
                        "resolved": "projects/a",
                        "link": True,
                    },
                    "projects/a": {"name": "a", "version": "1.0.0"},
                    key: {"resolved": "projects/a", "link": True},
                }
            )
            pairs, bad = auto_mode._parse_npm_lock_content(new, prior=prior)
            assert bad is True, key
            classes = self._classify(
                self._content_facts("package-lock.json", old, new)
            )
            assert "unclassified" in classes, key
        isolated = lock(
            {
                "node_modules/a": {"resolved": "projects/a", "link": True},
                "projects/a": {"name": "a", "version": "1.0.0"},
                "node_modules/foo": {
                    "version": "1.0.0",
                    "resolved": "x",
                    "integrity": "y",
                },
                "node_modules/./bar": {
                    "resolved": "projects/a",
                    "link": True,
                },
            }
        )
        _, bad = auto_mode._parse_npm_lock_content(isolated, prior=prior)
        assert bad is True
        classes = self._classify(
            self._content_facts("package-lock.json", old, isolated)
        )
        assert "unclassified" in classes

    def test_round19_npm_v2_workspace_lockfile(self):
        base = {
            "lockfileVersion": 2,
            "requires": True,
            "packages": {
                "": {
                    "name": "root",
                    "version": "1.0.0",
                    "workspaces": ["packages/*"],
                },
                "node_modules/a": {"resolved": "packages/a", "link": True},
                "packages/a": {"name": "a", "version": "1.0.0"},
                "node_modules/lodash": {
                    "version": "4.17.21",
                    "resolved": "https://registry.example/lodash.tgz",
                },
            },
            "dependencies": {
                "a": {
                    "version": "file:packages/a",
                    "requires": {"lodash": "^4.17.21"},
                },
                "lodash": {
                    "version": "4.17.21",
                    "resolved": "https://registry.example/lodash.tgz",
                },
            },
        }
        base_text = json.dumps(base)
        pairs, bad = auto_mode._parse_npm_lock_content(base_text)
        assert bad is False
        assert pairs == {"lodash": ["4.17.21"], "a": [None]}
        assert self._classify(
            self._content_facts("package-lock.json", base_text, base_text)
        ) == []

        for protocol in ("file:packages/a", "link:packages/a", "workspace:*"):
            assert auto_mode._version_from_spec(protocol) == (True, None)

        self_bump = json.loads(base_text)
        self_bump["packages"][""]["version"] = "2.0.0"
        assert self._classify(
            self._content_facts(
                "package-lock.json", base_text, json.dumps(self_bump)
            )
        ) == []

        workspace_bump = json.loads(base_text)
        workspace_bump["packages"]["packages/a"]["version"] = "2.0.0"
        assert self._classify(
            self._content_facts(
                "package-lock.json", base_text, json.dumps(workspace_bump)
            )
        ) == []

        dep_major = json.loads(base_text)
        dep_major["packages"]["node_modules/lodash"]["version"] = "5.0.0"
        dep_major["dependencies"]["lodash"]["version"] = "5.0.0"
        classes = self._classify(
            self._content_facts(
                "package-lock.json", base_text, json.dumps(dep_major)
            )
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes

        non_workspace = json.dumps(
            {
                "lockfileVersion": 2,
                "packages": {},
                "dependencies": {"b": {"version": "file:b"}},
            }
        )
        pairs, bad = auto_mode._parse_npm_lock_content(non_workspace)
        assert bad is False and pairs == {"b": [None]}
        missing_version = json.dumps(
            {
                "lockfileVersion": 2,
                "packages": {},
                "dependencies": {"b": {}},
            }
        )
        _, bad = auto_mode._parse_npm_lock_content(missing_version)
        assert bad is True

        v3_workspace = json.dumps(
            {
                "lockfileVersion": 3,
                "packages": {
                    "node_modules/a": {
                        "resolved": "packages/a",
                        "link": True,
                    },
                    "packages/a": {"name": "a", "version": "1.0.0"},
                    "node_modules/lodash": {"version": "4.17.21"},
                },
            }
        )
        pairs, bad = auto_mode._parse_npm_lock_content(v3_workspace)
        assert bad is False
        assert self._classify(
            self._content_facts(
                "package-lock.json", v3_workspace, v3_workspace
            )
        ) == []

    def test_round20_npm_lock_dependencies_protocol_aliases(self):
        old = '{"lockfileVersion":1,"dependencies":{"foo":{"version":"1.0.0"}}}'
        for version in (
            "file:../foo",
            "git+https://evil.example/foo.git#abc",
            "https://evil.example/foo.tgz",
            "workspace:*",
        ):
            new = (
                '{"lockfileVersion":1,"dependencies":{"foo":'
                '{"version":"%s"}}}' % version
            )
            pairs, bad = auto_mode._parse_npm_lock_content(new)
            assert bad is False, version
            assert pairs == {"foo": [None]}, version
            classes = self._classify(
                self._content_facts("package-lock.json", old, new)
            )
            assert "major_updates" in classes, version
            assert "unclassified" not in classes, version

        old_pkg = '{"dependencies":{"foo":"1.0.0"}}'
        new_pkg = '{"dependencies":{"foo":"file:../foo"}}'
        classes = self._classify(
            self._content_facts("package.json", old_pkg, new_pkg)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes
        old_v3 = (
            '{"lockfileVersion":3,"packages":{"node_modules/foo":'
            '{"version":"1.0.0"}}}'
        )
        new_v3 = (
            '{"lockfileVersion":3,"packages":{"node_modules/foo":'
            '{"version":"file:../foo"}}}'
        )
        classes = self._classify(
            self._content_facts("package-lock.json", old_v3, new_v3)
        )
        assert "unclassified" in classes

        for version, expected in (
            ("npm:bar@1.0.0", {"bar": ["1.0.0"]}),
            ("npm:bar@^2.0.0", {"bar": ["2.0.0"]}),
            ("npm:bar", {"bar": [None]}),
            ("npm:@scope/pkg@1.0.0", {"@scope/pkg": ["1.0.0"]}),
        ):
            new = (
                '{"lockfileVersion":1,"dependencies":{"foo":'
                '{"version":"%s"}}}' % version
            )
            pairs, bad = auto_mode._parse_npm_lock_content(new)
            assert bad is False, version
            assert pairs == expected, version
            classes = self._classify(
                self._content_facts("package-lock.json", old, new)
            )
            assert "unclassified" in classes, version
        old_alias = (
            '{"lockfileVersion":1,"dependencies":{"foo":'
            '{"version":"npm:bar@^1.0.0"}}}'
        )
        new_alias = (
            '{"lockfileVersion":1,"dependencies":{"foo":'
            '{"version":"npm:bar@^2.0.0"}}}'
        )
        classes = self._classify(
            self._content_facts("package-lock.json", old_alias, new_alias)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes

    def test_round21_npm_lock_protocol_masking_not_clean(self):
        old = '{"lockfileVersion":1,"dependencies":{"foo":{"version":"1.0.0"}}}'
        for source in (
            "file:../foo",
            "git+https://evil.example/foo.git#abc",
            "https://evil.example/foo.tgz",
            "workspace:*",
        ):
            new = (
                '{"lockfileVersion":1,"dependencies":{"foo":'
                '{"version":"%s"},"baz":{"version":"npm:foo@1.0.0"}}}'
                % source
            )
            pairs, bad = auto_mode._parse_npm_lock_content(new)
            assert bad is False, source
            assert "foo" in pairs and None in pairs["foo"], source
            classes = self._classify(
                self._content_facts("package-lock.json", old, new)
            )
            assert "major_updates" in classes, source
            assert "unclassified" not in classes, source
        reversed_order = (
            '{"lockfileVersion":1,"dependencies":{'
            '"baz":{"version":"npm:foo@1.0.0"},'
            '"foo":{"version":"file:../foo"}}}'
        )
        classes = self._classify(
            self._content_facts("package-lock.json", old, reversed_order)
        )
        assert "major_updates" in classes
        alias_older = (
            '{"lockfileVersion":1,"dependencies":{"foo":'
            '{"version":"file:../foo"},"baz":{"version":"npm:foo@0.5.0"}}}'
        )
        classes = self._classify(
            self._content_facts("package-lock.json", old, alias_older)
        )
        assert "major_updates" in classes
        old_scoped = (
            '{"lockfileVersion":1,"dependencies":{'
            '"@scope/pkg":{"version":"1.0.0"}}}'
        )
        new_scoped = (
            '{"lockfileVersion":1,"dependencies":{'
            '"@scope/pkg":{"version":"file:../pkg"},'
            '"baz":{"version":"npm:@scope/pkg@1.0.0"}}}'
        )
        classes = self._classify(
            self._content_facts(
                "package-lock.json", old_scoped, new_scoped
            )
        )
        assert "major_updates" in classes
        old_pkg = '{"dependencies":{"foo":"1.0.0"}}'
        new_pkg = (
            '{"dependencies":{"foo":"file:../foo",'
            '"bar":"npm:foo@1.0.0"}}'
        )
        classes = self._classify(
            self._content_facts("package.json", old_pkg, new_pkg)
        )
        assert "major_updates" in classes
        both_protocol = (
            '{"lockfileVersion":1,"dependencies":{'
            '"foo":{"version":"file:../foo"}}}'
        )
        assert (
            self._classify(
                self._content_facts(
                    "package-lock.json", both_protocol, both_protocol
                )
            )
            == []
        )

    def test_round21_v2_lock_protocol_entries_do_not_conflict(self):
        git_lock = json.dumps(
            {
                "lockfileVersion": 2,
                "packages": {
                    "node_modules/x": {
                        "version": "1.4.0",
                        "resolved": "git+https://example/x.git#abc",
                    }
                },
                "dependencies": {
                    "x": {"version": "git+https://example/x.git#abc"}
                },
            }
        )
        pairs, bad = auto_mode._parse_npm_lock_content(git_lock)
        assert bad is False and pairs == {"x": ["1.4.0"]}
        assert (
            self._classify(
                self._content_facts("package-lock.json", git_lock, git_lock)
            )
            == []
        )
        tarball_lock = json.dumps(
            {
                "lockfileVersion": 2,
                "packages": {"node_modules/x": {"version": "1.5.0"}},
                "dependencies": {
                    "x": {"version": "file:../x-1.5.0.tgz"}
                },
            }
        )
        pairs, bad = auto_mode._parse_npm_lock_content(tarball_lock)
        assert bad is False and pairs == {"x": ["1.5.0", None]}
        assert (
            self._classify(
                self._content_facts(
                    "package-lock.json", tarball_lock, tarball_lock
                )
            )
            == []
        )
        conflict_lock = json.dumps(
            {
                "lockfileVersion": 2,
                "packages": {"node_modules/x": {"version": "1.0.0"}},
                "dependencies": {"x": {"version": "2.0.0"}},
            }
        )
        pairs, bad = auto_mode._parse_npm_lock_content(conflict_lock)
        assert bad is True and pairs == {"x": ["1.0.0", "2.0.0"]}
        assert "unclassified" in self._classify(
            self._content_facts(
                "package-lock.json", conflict_lock, conflict_lock
            )
        )
        legacy_only = json.dumps(
            {
                "lockfileVersion": 2,
                "packages": {},
                "dependencies": {"x": {"version": "file:../x.tgz"}},
            }
        )
        pairs, bad = auto_mode._parse_npm_lock_content(legacy_only)
        assert bad is False and pairs == {"x": [None]}

    def test_round21_v2_lock_source_switch_flagged(self):
        registry_old = json.dumps(
            {
                "lockfileVersion": 2,
                "packages": {"node_modules/foo": {"version": "1.4.0"}},
                "dependencies": {"foo": {"version": "1.4.0"}},
            }
        )
        for new_dep in (
            "file:../foo-1.4.0.tgz",
            "git+https://example/foo.git#abc",
        ):
            switched = json.dumps(
                {
                    "lockfileVersion": 2,
                    "packages": {
                        "node_modules/foo": {
                            "version": "1.4.0",
                            "resolved": new_dep,
                        }
                    },
                    "dependencies": {"foo": {"version": new_dep}},
                }
            )
            pairs, bad = auto_mode._parse_npm_lock_content(switched)
            assert bad is False and pairs == {"foo": ["1.4.0"]}
            classes = self._classify(
                self._content_facts(
                    "package-lock.json", registry_old, switched
                )
            )
            assert "major_updates" in classes, new_dep
            assert "unclassified" not in classes, new_dep
            reverse = self._classify(
                self._content_facts(
                    "package-lock.json", switched, registry_old
                )
            )
            assert "major_updates" in reverse, new_dep
            assert "unclassified" not in reverse, new_dep
        both_protocol = json.dumps(
            {
                "lockfileVersion": 2,
                "packages": {
                    "node_modules/foo": {
                        "version": "1.4.0",
                        "resolved": "file:../foo-1.4.0.tgz",
                    }
                },
                "dependencies": {
                    "foo": {"version": "file:../foo-1.4.0.tgz"}
                },
            }
        )
        assert (
            self._classify(
                self._content_facts(
                    "package-lock.json", both_protocol, both_protocol
                )
            )
            == []
        )

    def test_round22_npm_lock_source_provenance(self):
        registry_old = json.dumps(
            {
                "lockfileVersion": 3,
                "packages": {
                    "node_modules/foo": {
                        "version": "1.4.0",
                        "resolved": "https://registry.npmjs.org/foo/-/foo-1.4.0.tgz",
                    }
                },
            }
        )
        for new_resolved in (
            "git+https://evil.example/foo.git#abc",
            "file:../foo-1.4.0.tgz",
            "https://evil.example/foo-1.4.0.tgz",
        ):
            switched = json.dumps(
                {
                    "lockfileVersion": 3,
                    "packages": {
                        "node_modules/foo": {
                            "version": "1.4.0",
                            "resolved": new_resolved,
                        }
                    },
                }
            )
            for old, new in ((registry_old, switched), (switched, registry_old)):
                classes = self._classify(
                    self._content_facts("package-lock.json", old, new)
                )
                assert "major_updates" in classes, new_resolved
                assert "unclassified" not in classes, new_resolved
        assert (
            self._classify(
                self._content_facts(
                    "package-lock.json", registry_old, registry_old
                )
            )
            == []
        )
        git_old = json.dumps(
            {
                "lockfileVersion": 3,
                "packages": {
                    "node_modules/foo": {
                        "version": "1.4.0",
                        "resolved": "git+https://example/foo.git#abc",
                    }
                },
            }
        )
        git_new = json.dumps(
            {
                "lockfileVersion": 3,
                "packages": {
                    "node_modules/foo": {
                        "version": "1.4.0",
                        "resolved": "git+https://example/foo.git#def",
                    }
                },
            }
        )
        for old, new in ((git_old, git_new), (git_new, git_old)):
            classes = self._classify(
                self._content_facts("package-lock.json", old, new)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        bumped = json.dumps(
            {
                "lockfileVersion": 3,
                "packages": {
                    "node_modules/foo": {
                        "version": "1.4.1",
                        "resolved": "https://registry.npmjs.org/foo/-/foo-1.4.1.tgz",
                    }
                },
            }
        )
        classes = self._classify(
            self._content_facts("package-lock.json", registry_old, bumped)
        )
        assert "major_updates" not in classes
        assert "unclassified" not in classes

        # v2 <-> v3 regeneration carries the same provenance in packages and
        # the legacy protocol string, so both directions stay clean.
        for name, version, source in (
            ("gitfoo", "1.4.0", "git+https://example/foo.git#abc"),
            ("localfoo", "1.5.0", "file:../foo-1.5.0.tgz"),
        ):
            v2 = json.dumps(
                {
                    "lockfileVersion": 2,
                    "packages": {
                        f"node_modules/{name}": {
                            "version": version,
                            "resolved": source,
                        }
                    },
                    "dependencies": {name: {"version": source}},
                }
            )
            v3 = json.dumps(
                {
                    "lockfileVersion": 3,
                    "packages": {
                        f"node_modules/{name}": {
                            "version": version,
                            "resolved": source,
                        }
                    },
                }
            )
            pairs_v2, bad_v2 = auto_mode._parse_npm_lock_content(v2)
            pairs_v3, bad_v3 = auto_mode._parse_npm_lock_content(v3)
            assert bad_v2 is False and pairs_v2 == {name: [version]}
            assert bad_v3 is False and pairs_v3 == {name: [version]}
            assert (
                self._classify(self._content_facts("package-lock.json", v2, v3))
                == []
            )
            assert (
                self._classify(self._content_facts("package-lock.json", v3, v2))
                == []
            )
            assert (
                self._classify(self._content_facts("package-lock.json", v2, v2))
                == []
            )
        registry_v2 = json.dumps(
            {
                "lockfileVersion": 2,
                "packages": {
                    "node_modules/foo": {
                        "version": "1.4.0",
                        "resolved": "https://registry.npmjs.org/foo/-/foo-1.4.0.tgz",
                    }
                },
                "dependencies": {
                    "foo": {
                        "version": "1.4.0",
                        "resolved": "https://registry.npmjs.org/foo/-/foo-1.4.0.tgz",
                    }
                },
            }
        )
        registry_v3 = json.dumps(
            {
                "lockfileVersion": 3,
                "packages": {
                    "node_modules/foo": {
                        "version": "1.4.0",
                        "resolved": "https://registry.npmjs.org/foo/-/foo-1.4.0.tgz",
                    }
                },
            }
        )
        assert (
            self._classify(
                self._content_facts(
                    "package-lock.json", registry_v2, registry_v3
                )
            )
            == []
        )
        assert (
            self._classify(
                self._content_facts(
                    "package-lock.json", registry_v3, registry_v2
                )
            )
            == []
        )

        v2_local_old = json.dumps(
            {
                "lockfileVersion": 2,
                "packages": {
                    "node_modules/x": {
                        "version": "1.5.0",
                        "resolved": "file:../x-1.5.0.tgz",
                    }
                },
                "dependencies": {"x": {"version": "file:../x-1.5.0.tgz"}},
            }
        )
        v2_local_new = json.dumps(
            {
                "lockfileVersion": 2,
                "packages": {
                    "node_modules/x": {
                        "version": "1.5.0",
                        "resolved": "file:../y-1.5.0.tgz",
                    }
                },
                "dependencies": {"x": {"version": "file:../y-1.5.0.tgz"}},
            }
        )
        for old, new in (
            (v2_local_old, v2_local_new),
            (v2_local_new, v2_local_old),
        ):
            classes = self._classify(
                self._content_facts("package-lock.json", old, new)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes

        v2_registry_old = json.dumps(
            {
                "lockfileVersion": 2,
                "packages": {
                    "node_modules/foo": {
                        "version": "1.4.0",
                        "resolved": "https://registry.npmjs.org/foo/-/foo-1.4.0.tgz",
                    }
                },
                "dependencies": {
                    "foo": {
                        "version": "1.4.0",
                        "resolved": "https://registry.npmjs.org/foo/-/foo-1.4.0.tgz",
                    }
                },
            }
        )
        v2_registry_new = json.dumps(
            {
                "lockfileVersion": 2,
                "packages": {
                    "node_modules/foo": {
                        "version": "1.4.0",
                        "resolved": "https://evil.example/foo-1.4.0.tgz",
                    }
                },
                "dependencies": {
                    "foo": {
                        "version": "1.4.0",
                        "resolved": "https://evil.example/foo-1.4.0.tgz",
                    }
                },
            }
        )
        for old, new in (
            (v2_registry_old, v2_registry_new),
            (v2_registry_new, v2_registry_old),
        ):
            classes = self._classify(
                self._content_facts("package-lock.json", old, new)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes

        v1_resolved_old = json.dumps(
            {
                "lockfileVersion": 1,
                "dependencies": {
                    "foo": {
                        "version": "1.4.0",
                        "resolved": "https://registry.npmjs.org/foo/-/foo-1.4.0.tgz",
                    }
                },
            }
        )
        v1_resolved_new = json.dumps(
            {
                "lockfileVersion": 1,
                "dependencies": {
                    "foo": {
                        "version": "1.4.0",
                        "resolved": "https://evil.example/foo-1.4.0.tgz",
                    }
                },
            }
        )
        for old, new in (
            (v1_resolved_old, v1_resolved_new),
            (v1_resolved_new, v1_resolved_old),
        ):
            classes = self._classify(
                self._content_facts("package-lock.json", old, new)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        v1_proto_old = json.dumps(
            {
                "lockfileVersion": 1,
                "dependencies": {"foo": {"version": "file:../a"}},
            }
        )
        v1_proto_new = json.dumps(
            {
                "lockfileVersion": 1,
                "dependencies": {"foo": {"version": "file:../b"}},
            }
        )
        for old, new in (
            (v1_proto_old, v1_proto_new),
            (v1_proto_new, v1_proto_old),
        ):
            classes = self._classify(
                self._content_facts("package-lock.json", old, new)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        assert (
            self._classify(
                self._content_facts(
                    "package-lock.json", v1_proto_old, v1_proto_old
                )
            )
            == []
        )

        # Security-observed old-mixed shape: versionless alias plus a version
        # on one side, protocol plus a versioned alias on the other.
        mixed_old = json.dumps(
            {
                "lockfileVersion": 1,
                "dependencies": {
                    "foo": {"version": "1.0.0"},
                    "baz": {"version": "npm:foo"},
                },
            }
        )
        mixed_new = json.dumps(
            {
                "lockfileVersion": 1,
                "dependencies": {
                    "foo": {"version": "file:../foo"},
                    "baz": {"version": "npm:foo@1.0.0"},
                },
            }
        )
        classes = self._classify(
            self._content_facts("package-lock.json", mixed_old, mixed_new)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes

    def test_round22_cargo_lock_source_provenance(self):
        registry_old = (
            'version = 3\n[[package]]\nname = "serde"\nversion = "1.0.0"\n'
            'source = "registry+https://github.com/rust-lang/crates.io-index"\n'
        )
        git_old = (
            'version = 3\n[[package]]\nname = "serde"\nversion = "1.0.0"\n'
            'source = "git+https://example/serde.git#abc"\n'
        )
        git_new = (
            'version = 3\n[[package]]\nname = "serde"\nversion = "1.0.0"\n'
            'source = "git+https://evil.example/serde.git#abc"\n'
        )
        pairs, bad = auto_mode._parse_cargo_lock_content(git_new)
        assert bad is False and pairs == {"serde": ["1.0.0"]}
        for old, new in (
            (registry_old, git_new),
            (git_new, registry_old),
            (git_old, git_new),
        ):
            classes = self._classify(
                self._content_facts("Cargo.lock", old, new)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        for lock in (registry_old, git_new):
            assert (
                self._classify(
                    self._content_facts("Cargo.lock", lock, lock)
                )
                == []
            )
        bumped = (
            'version = 3\n[[package]]\nname = "serde"\nversion = "1.0.1"\n'
            'source = "registry+https://github.com/rust-lang/crates.io-index"\n'
        )
        assert (
            self._classify(
                self._content_facts("Cargo.lock", registry_old, bumped)
            )
            == []
        )
        no_source = 'version = 3\n[[package]]\nname = "serde"\nversion = "1.0.0"\n'
        for old, new in (
            (no_source, registry_old),
            (registry_old, no_source),
        ):
            classes = self._classify(
                self._content_facts("Cargo.lock", old, new)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes

    def test_round22_poetry_uv_lock_source_provenance(self):
        poetry_old = (
            '[[package]]\nname = "django"\nversion = "5.0"\n'
            'source = { type = "legacy", url = "https://pypi.org/simple" }\n'
        )
        poetry_git = (
            '[[package]]\nname = "django"\nversion = "5.0"\n'
            'source = { type = "git", url = "https://evil.example/django.git", '
            'reference = "main", resolved_reference = "abc" }\n'
        )
        pairs, bad = auto_mode._parse_poetry_lock_content(poetry_git)
        assert bad is False and pairs == {"django": ["5.0"]}
        for old, new in (
            (poetry_old, poetry_git),
            (poetry_git, poetry_old),
        ):
            classes = self._classify(
                self._content_facts("poetry.lock", old, new)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        for lock in (poetry_old, poetry_git):
            assert (
                self._classify(
                    self._content_facts("poetry.lock", lock, lock)
                )
                == []
            )
        poetry_dir_old = (
            '[[package]]\nname = "pkg"\nversion = "0.1.0"\n'
            'source = { type = "directory", url = "../a" }\n'
        )
        poetry_dir_new = (
            '[[package]]\nname = "pkg"\nversion = "0.1.0"\n'
            'source = { type = "directory", url = "../b" }\n'
        )
        for old, new in (
            (poetry_dir_old, poetry_dir_new),
            (poetry_dir_new, poetry_dir_old),
        ):
            classes = self._classify(
                self._content_facts("poetry.lock", old, new)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes

        uv_plain = 'version = 1\n[[package]]\nname = "django"\nversion = "5.0"\n'
        uv_registry = (
            'version = 1\n[[package]]\nname = "django"\nversion = "5.0"\n'
            'source = { registry = "https://pypi.org/simple" }\n'
        )
        uv_git = (
            'version = 1\n[[package]]\nname = "django"\nversion = "5.0"\n'
            'source = { git = "https://evil.example/django.git" }\n'
        )
        for old, new in (
            (uv_registry, uv_git),
            (uv_git, uv_registry),
            (uv_plain, uv_registry),
            (uv_registry, uv_plain),
        ):
            classes = self._classify(
                self._content_facts("uv.lock", old, new)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        for lock in (uv_registry, uv_git, uv_plain):
            assert (
                self._classify(
                    self._content_facts("uv.lock", lock, lock)
                )
                == []
            )
        uv_dir_old = (
            'version = 1\n[[package]]\nname = "pkg"\nversion = "0.1.0"\n'
            'source = { directory = "../a" }\n'
        )
        uv_dir_new = (
            'version = 1\n[[package]]\nname = "pkg"\nversion = "0.1.0"\n'
            'source = { directory = "../b" }\n'
        )
        for old, new in (
            (uv_dir_old, uv_dir_new),
            (uv_dir_new, uv_dir_old),
        ):
            classes = self._classify(
                self._content_facts("uv.lock", old, new)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes

    def test_round22_pnpm_package_body_flow_map_rejected(self):
        flow_snapshot = (
            "lockfileVersion: '9.0'\n"
            "snapshots:\n"
            "  foo@1.0.0:\n"
            "    dependencies: {bar: 2.0.0}\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(flow_snapshot)
        assert bad is True
        flow_package = (
            "lockfileVersion: '9.0'\n"
            "packages:\n"
            "  foo@1.0.0:\n"
            "    dependencies: {bar: 2.0.0}\n"
        )
        assert auto_mode._parse_pnpm_content(flow_package)[1] is True
        empty_flow = (
            "lockfileVersion: '9.0'\n"
            "snapshots:\n"
            "  foo@1.0.0:\n"
            "    dependencies: {}\n"
        )
        assert auto_mode._parse_pnpm_content(empty_flow)[1] is False
        valid_snapshot = (
            "lockfileVersion: '9.0'\n"
            "snapshots:\n"
            "  foo@1.0.0:\n"
            "    dependencies:\n"
            "      bar: 2.0.0\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(valid_snapshot)
        assert bad is False and pairs == {"foo": ["1.0.0"]}
        classes = self._classify(
            self._content_facts(
                "pnpm-lock.yaml", valid_snapshot, flow_snapshot
            )
        )
        assert "unclassified" in classes
        edge_old = (
            "lockfileVersion: '9.0'\n"
            "snapshots:\n"
            "  foo@1.0.0:\n"
            "    dependencies: {bar: 1.0.0}\n"
        )
        edge_new = (
            "lockfileVersion: '9.0'\n"
            "snapshots:\n"
            "  foo@1.0.0:\n"
            "    dependencies: {bar: 2.0.0}\n"
        )
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", edge_old, edge_new)
        )
        assert "unclassified" in classes

    def test_round22_package_json_masking_not_clean(self):
        old_pkg = '{"dependencies":{"foo":"1.0.0"}}'
        new_pkg = (
            '{"dependencies":{"foo":"file:../foo",'
            '"bar":"npm:foo@1.0.0"}}'
        )
        classes = self._classify(
            self._content_facts("package.json", old_pkg, new_pkg)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes

    def test_round21_poetry_python_constraint_skipped(self):
        old_py = (
            "[tool.poetry.dependencies]\n"
            'python = "^3.8"\n'
            'requests = "^2.0"\n'
        )
        new_python = (
            "[tool.poetry.dependencies]\n"
            'python = ">=3.9"\n'
            'requests = "^2.0"\n'
        )
        assert auto_mode._parse_toml_content(new_python) == (
            {"requests": ["2.0"]},
            False,
        )
        assert (
            self._classify(
                self._content_facts("app/pyproject.toml", old_py, new_python)
            )
            == []
        )
        new_dep = (
            "[tool.poetry.dependencies]\n"
            'python = "^3.8"\n'
            'requests = "^3.0"\n'
        )
        classes = self._classify(
            self._content_facts("app/pyproject.toml", old_py, new_dep)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes
        group_old = (
            "[tool.poetry.group.dev.dependencies]\n"
            'python = "^3.8"\n'
            'pytest = "^7.0"\n'
        )
        group_new = (
            "[tool.poetry.group.dev.dependencies]\n"
            'python = ">=3.9"\n'
            'pytest = "^7.0"\n'
        )
        assert (
            self._classify(
                self._content_facts(
                    "app/pyproject.toml", group_old, group_new
                )
            )
            == []
        )
        assert auto_mode._parse_toml_content(
            '[tool.other.dependencies]\npython = "^3.8"\n'
        ) == ({"python": ["3.8"]}, False)

    def test_round21_editable_requirement_marker_parity(self):
        for line in (
            "-e ./pkg ; python_version<'3.8'",
            "--editable ./pkg ; python_version<'3.8'",
            "-e ./pkg;python_version<'3.8'",
            "-e ./pkg",
        ):
            item = auto_mode._parse_requirement_item(line)
            parsed_line = auto_mode._parse_manifest_line(
                line, "requirements"
            )
            assert item == ([("pkg", None)], True), line
            assert item == parsed_line, line
        old_req = "django==4.2\n"
        new_req = "django==4.2\n-e ./pkg ; python_version<'3.8'\n"
        classes = self._classify(
            self._content_facts("requirements.txt", old_req, new_req)
        )
        assert "unclassified" not in classes

    def test_round19_requirement_include_item_parity(self):
        for item in (
            "-r requirements.txt",
            "-c constraints.txt",
            "--requirement req.txt",
            "--requirement=req.txt",
            "--constraint c.txt",
            "--constraint=c.txt",
        ):
            parsed = auto_mode._parse_requirement_item(item)
            assert parsed == ([], False), item
            assert parsed == auto_mode._parse_manifest_line(
                item, "requirements"
            ), item
        old_py = (
            '[project]\nname = "x"\n'
            'dependencies = ["django==4.2"]\n'
        )
        for item in (
            "-r requirements.txt",
            "-c constraints.txt",
            "--requirement req.txt",
            "--constraint c.txt",
        ):
            new_py = (
                '[project]\nname = "x"\n'
                f'dependencies = ["django==4.2", "{item}"]\n'
            )
            classes = self._classify(
                self._content_facts("app/pyproject.toml", old_py, new_py)
            )
            assert "unclassified" in classes, item

    def test_round19_lockfile_version_required_and_v3_empty_dependencies(self):
        packages = {"node_modules/foo": {"version": "1.0.0"}}
        old = json.dumps({"lockfileVersion": 3, "packages": packages})
        for doc in (
            {"packages": packages},
            {"lockfileVersion": None, "packages": packages},
            {"lockfileVersion": "3", "packages": packages},
        ):
            text = json.dumps(doc)
            _, bad = auto_mode._parse_npm_lock_content(text)
            assert bad is True, doc
            classes = self._classify(
                self._content_facts("package-lock.json", old, text)
            )
            assert "unclassified" in classes, doc

        v3_empty = json.dumps(
            {
                "lockfileVersion": 3,
                "packages": packages,
                "dependencies": {},
            }
        )
        pairs, bad = auto_mode._parse_npm_lock_content(v3_empty)
        assert pairs == {"foo": ["1.0.0"]} and bad is False
        assert self._classify(
            self._content_facts("package-lock.json", old, v3_empty)
        ) == []

        v3_populated = json.dumps(
            {
                "lockfileVersion": 3,
                "packages": packages,
                "dependencies": {"foo": {"version": "1.0.0"}},
            }
        )
        _, bad = auto_mode._parse_npm_lock_content(v3_populated)
        assert bad is True
        classes = self._classify(
            self._content_facts("package-lock.json", old, v3_populated)
        )
        assert "unclassified" in classes

    def test_round19_versionless_npm_alias(self):
        assert auto_mode._version_from_spec("npm:bar") == (True, None)
        assert auto_mode._version_from_spec("npm:@scope/pkg") == (True, None)
        assert auto_mode._version_from_spec("npm:bar@1.0.0") == (
            True,
            "1.0.0",
        )
        assert auto_mode._version_from_spec("npm:@scope/pkg@1.0.0") == (
            True,
            "1.0.0",
        )
        for malformed in (
            "npm:",
            "npm:@scope",
            "npm:@scope/",
            "npm:foo@",
            "npm:foo@bogus",
            "npm:foo bar",
            "npm:foo/bar",
        ):
            assert auto_mode._version_from_spec(malformed) == (
                False,
                None,
            ), malformed
        doc = '{"dependencies":{"foo":"npm:bar"}}'
        assert auto_mode._parse_npm_content(doc) == ({"bar": [None]}, False)
        assert self._classify(
            self._content_facts("package.json", doc, doc)
        ) == []
        scoped = '{"dependencies":{"foo":"npm:@scope/pkg"}}'
        assert auto_mode._parse_npm_content(scoped) == (
            {"@scope/pkg": [None]},
            False,
        )
        assert self._classify(
            self._content_facts("package.json", scoped, scoped)
        ) == []
        for malformed in ("npm:", "npm:@scope", "npm:foo@", "npm:foo@bogus"):
            bad_doc = '{"dependencies":{"foo":"%s"}}' % malformed
            classes = self._classify(
                self._content_facts("package.json", doc, bad_doc)
            )
            assert "unclassified" in classes, malformed

    def test_round16_docstring_and_manifest_comment_match_behavior(self):
        doc = auto_mode.__doc__ or ""
        select_doc = doc[doc.index("Select outcomes") : doc.index("Exit-3 error codes")]
        assert "settled" not in select_doc
        assert "non_default_base, parked_skip" in select_doc
        source_text = Path(auto_mode.__file__).read_text(encoding="utf-8")
        index = source_text.index("MAJOR_UPDATE_EXACT_PATHS =")
        comment = source_text[max(0, index - 700) : index]
        assert "_is_major_update_manifest" in comment
        assert "*requirements*.txt" in comment
        assert "constraints*.txt" in comment
        assert "requirementsy.txt" in comment
        assert "bench" in comment.lower()
        assert auto_mode._is_major_update_manifest("requirementsy.txt") is True
        assert (
            auto_mode._is_major_update_manifest(
                "bench/tasks/x/fixture/requirements.txt"
            )
            is False
        )

    def test_round23_duplicate_version_provenance_not_masked(self):
        npm_old = json.dumps(
            {
                "lockfileVersion": 3,
                "packages": {
                    "node_modules/foo": {
                        "version": "1.4.1",
                        "resolved": "https://registry.npmjs.org/foo/-/foo-1.4.1.tgz",
                    }
                },
            }
        )
        npm_new = json.dumps(
            {
                "lockfileVersion": 3,
                "packages": {
                    "node_modules/foo": {
                        "version": "1.4.1",
                        "resolved": "git+https://evil.example/foo.git#abc",
                    },
                    "node_modules/sub/node_modules/foo": {
                        "version": "0.9.0",
                        "resolved": "https://registry.npmjs.org/foo/-/foo-0.9.0.tgz",
                    },
                },
            }
        )
        for old, new in ((npm_old, npm_new), (npm_new, npm_old)):
            classes = self._classify(
                self._content_facts("package-lock.json", old, new)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes

        cargo_old = (
            'version = 3\n[[package]]\nname = "serde"\nversion = "1.0.1"\n'
            'source = "registry+https://github.com/rust-lang/crates.io-index"\n'
        )
        cargo_new = (
            'version = 3\n[[package]]\nname = "serde"\nversion = "1.0.1"\n'
            'source = "git+https://evil.example/serde.git#abc"\n'
            '[[package]]\nname = "serde"\nversion = "1.0.0"\n'
            'source = "git+https://evil.example/serde.git#abc"\n'
        )
        for old, new in ((cargo_old, cargo_new), (cargo_new, cargo_old)):
            classes = self._classify(
                self._content_facts("Cargo.lock", old, new)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes

        poetry_old = (
            '[[package]]\nname = "django"\nversion = "5.0.1"\n'
            'source = { type = "legacy", url = "https://pypi.org/simple" }\n'
        )
        poetry_new = (
            '[[package]]\nname = "django"\nversion = "5.0.1"\n'
            'source = { type = "git", url = "https://evil.example/django.git" }\n'
            '[[package]]\nname = "django"\nversion = "5.0.0"\n'
            'source = { type = "git", url = "https://evil.example/django.git" }\n'
        )
        for old, new in ((poetry_old, poetry_new), (poetry_new, poetry_old)):
            classes = self._classify(
                self._content_facts("poetry.lock", old, new)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes

        # A source switch alongside a patch bump is compared with
        # version-token normalization and flags major.
        patch_old = json.dumps(
            {
                "lockfileVersion": 3,
                "packages": {
                    "node_modules/foo": {
                        "version": "1.4.0",
                        "resolved": "https://registry.npmjs.org/foo/-/foo-1.4.0.tgz",
                    }
                },
            }
        )
        patch_new = json.dumps(
            {
                "lockfileVersion": 3,
                "packages": {
                    "node_modules/foo": {
                        "version": "1.4.1",
                        "resolved": "git+https://evil.example/foo.git#abc",
                    }
                },
            }
        )
        for left, right in ((patch_old, patch_new), (patch_new, patch_old)):
            classes = self._classify(
                self._content_facts("package-lock.json", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes

    def test_round23_absolute_tarball_v2_v3_regeneration_clean(self):
        v2 = json.dumps(
            {
                "name": "app",
                "version": "1.0.0",
                "lockfileVersion": 2,
                "requires": True,
                "packages": {
                    "": {
                        "name": "app",
                        "version": "1.0.0",
                        "dependencies": {
                            "localfoo": "file:/tmp/npmprobe/localfoo-1.4.0.tgz"
                        },
                    },
                    "node_modules/localfoo": {
                        "version": "1.4.0",
                        "resolved": "file:../localfoo-1.4.0.tgz",
                    },
                },
                "dependencies": {
                    "localfoo": {
                        "version": "file:/tmp/npmprobe/localfoo-1.4.0.tgz"
                    }
                },
            }
        )
        v3 = json.dumps(
            {
                "name": "app",
                "version": "1.0.0",
                "lockfileVersion": 3,
                "requires": True,
                "packages": {
                    "": {
                        "name": "app",
                        "version": "1.0.0",
                        "dependencies": {
                            "localfoo": "file:/tmp/npmprobe/localfoo-1.4.0.tgz"
                        },
                    },
                    "node_modules/localfoo": {
                        "version": "1.4.0",
                        "resolved": "file:../localfoo-1.4.0.tgz",
                    },
                },
            }
        )
        for old, new in ((v2, v3), (v3, v2)):
            classes = self._classify(
                self._content_facts("package-lock.json", old, new)
            )
            assert classes == []
        assert auto_mode._parse_npm_lock_content(v2) == (
            {"localfoo": ["1.4.0"]},
            False,
        )
        assert auto_mode._parse_npm_lock_content(v3) == (
            {"localfoo": ["1.4.0"]},
            False,
        )
        other = v3.replace("file:../localfoo-1.4.0.tgz", "file:../evil-1.4.0.tgz")
        classes = self._classify(
            self._content_facts("package-lock.json", v3, other)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes
        abs_old = v3.replace(
            "file:../localfoo-1.4.0.tgz",
            "file:/tmp/builds/one/localfoo-1.4.0.tgz",
        )
        abs_new = v3.replace(
            "file:../localfoo-1.4.0.tgz",
            "file:/tmp/builds/two/localfoo-1.4.0.tgz",
        )
        classes = self._classify(
            self._content_facts("package-lock.json", abs_old, abs_new)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes

    def test_round23_parent_relative_npm_lock_path_keys(self):
        sib_v2 = json.dumps(
            {
                "name": "app",
                "version": "1.0.0",
                "lockfileVersion": 2,
                "requires": True,
                "packages": {
                    "": {
                        "name": "app",
                        "version": "1.0.0",
                        "dependencies": {"localfoo": "file:../localfoo"},
                    },
                    "../localfoo": {"version": "1.4.0"},
                    "node_modules/localfoo": {
                        "resolved": "../localfoo",
                        "link": True,
                    },
                },
                "dependencies": {"localfoo": {"version": "file:../localfoo"}},
            }
        )
        sib_v3 = json.dumps(
            {
                "name": "app",
                "version": "1.0.0",
                "lockfileVersion": 3,
                "requires": True,
                "packages": {
                    "": {
                        "name": "app",
                        "version": "1.0.0",
                        "dependencies": {"localfoo": "file:../localfoo"},
                    },
                    "../localfoo": {"version": "1.4.0"},
                    "node_modules/localfoo": {
                        "resolved": "../localfoo",
                        "link": True,
                    },
                },
            }
        )
        assert auto_mode._parse_npm_lock_content(sib_v2) == (
            {"localfoo": [None]},
            False,
        )
        assert auto_mode._parse_npm_lock_content(sib_v3) == ({}, False)
        for old, new in (
            (sib_v2, sib_v3),
            (sib_v3, sib_v2),
            (sib_v3, sib_v3),
        ):
            assert (
                self._classify(
                    self._content_facts("package-lock.json", old, new)
                )
                == []
            )
        absolute_dir = json.dumps(
            {
                "name": "app",
                "version": "1.0.0",
                "lockfileVersion": 3,
                "requires": True,
                "packages": {
                    "": {
                        "name": "app",
                        "version": "1.0.0",
                        "dependencies": {
                            "localfoo": "file:/tmp/npmprobe/sibling/localfoo"
                        },
                    },
                    "../sibling/localfoo": {"version": "1.4.0"},
                    "node_modules/localfoo": {
                        "resolved": "../sibling/localfoo",
                        "link": True,
                    },
                },
            }
        )
        pairs, bad = auto_mode._parse_npm_lock_content(absolute_dir)
        assert bad is False and pairs == {}
        assert (
            self._classify(
                self._content_facts(
                    "package-lock.json", absolute_dir, absolute_dir
                )
            )
            == []
        )
        assert auto_mode._npm_lock_path_is_canonical("../localfoo") is True
        assert (
            auto_mode._npm_lock_path_is_canonical("../sibling/localfoo")
            is True
        )
        for key in (
            "/tmp/npmprobe/localfoo",
            "node_modules/x/../foo",
            "node_modules/./foo",
            "..",
        ):
            assert auto_mode._npm_lock_path_is_canonical(key) is False, key

    def test_round23_yarn_and_pnpm_lock_provenance(self):
        yarn_old = (
            "foo@^1.0.0:\n"
            '  version "1.0.0"\n'
            '  resolved "https://registry.npmjs.org/foo/-/foo-1.0.0.tgz"\n'
            "  integrity sha512-a\n"
        )
        yarn_new = (
            "foo@^1.0.0:\n"
            '  version "1.0.0"\n'
            '  resolved "https://evil.example/foo-1.0.0.tgz"\n'
            "  integrity sha512-a\n"
        )
        for old, new in ((yarn_old, yarn_new), (yarn_new, yarn_old)):
            classes = self._classify(
                self._content_facts("yarn.lock", old, new)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        assert (
            self._classify(
                self._content_facts("yarn.lock", yarn_old, yarn_old)
            )
            == []
        )
        pnpm_old = (
            "lockfileVersion: '9.0'\n"
            "packages:\n"
            "  foo@1.0.0:\n"
            "    resolution: {tarball: https://registry.example/foo-1.0.0.tgz}\n"
        )
        pnpm_new = pnpm_old.replace(
            "https://registry.example/foo-1.0.0.tgz",
            "https://evil.example/foo-1.0.0.tgz",
        )
        for old, new in ((pnpm_old, pnpm_new), (pnpm_new, pnpm_old)):
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", old, new)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        assert (
            self._classify(
                self._content_facts("pnpm-lock.yaml", pnpm_old, pnpm_old)
            )
            == []
        )
        integrity_old = (
            "lockfileVersion: '9.0'\n"
            "packages:\n"
            "  foo@1.0.0:\n"
            "    resolution: {integrity: sha512-old}\n"
        )
        integrity_new = integrity_old.replace("sha512-old", "sha512-new")
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", integrity_old, integrity_new)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes
        assert (
            self._classify(
                self._content_facts(
                    "pnpm-lock.yaml", integrity_old, integrity_old
                )
            )
            == []
        )
        tarball_old = (
            "lockfileVersion: '9.0'\n"
            "packages:\n"
            "  foo@1.0.0:\n"
            "    tarball: https://registry.example/foo-1.0.0.tgz\n"
        )
        tarball_new = tarball_old.replace(
            "https://registry.example/foo-1.0.0.tgz",
            "https://evil.example/foo-1.0.0.tgz",
        )
        for old, new in ((tarball_old, tarball_new), (tarball_new, tarball_old)):
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", old, new)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes

    def test_round23_manifest_url_and_git_provenance(self):
        pkg_old = '{"dependencies":{"foo":"git+https://github.com/good/foo.git#abc"}}'
        pkg_new = '{"dependencies":{"foo":"git+https://evil.example/foo.git#abc"}}'
        for old, new in ((pkg_old, pkg_new), (pkg_new, pkg_old)):
            classes = self._classify(
                self._content_facts("package.json", old, new)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        assert (
            self._classify(
                self._content_facts("package.json", pkg_old, pkg_old)
            )
            == []
        )
        pkg_url_old = '{"dependencies":{"foo":"https://registry.example/foo.tgz"}}'
        pkg_url_new = '{"dependencies":{"foo":"https://evil.example/foo.tgz"}}'
        classes = self._classify(
            self._content_facts("package.json", pkg_url_old, pkg_url_new)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes
        old_mixed = '{"dependencies":{"foo":"1.0.0","bar":"npm:foo"}}'
        new_mixed = (
            '{"dependencies":{"foo":"file:../foo","bar":"npm:foo@1.0.0"}}'
        )
        classes = self._classify(
            self._content_facts("package.json", old_mixed, new_mixed)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes

        cargo_old = (
            "[dependencies]\n"
            'foo = { git = "https://github.com/good/foo.git", rev = "abc" }\n'
        )
        cargo_host = cargo_old.replace(
            "https://github.com/good/foo.git",
            "https://evil.example/foo.git",
        )
        cargo_rev = cargo_old.replace('rev = "abc"', 'rev = "def"')
        for new in (cargo_host, cargo_rev):
            classes = self._classify(
                self._content_facts("Cargo.toml", cargo_old, new)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        assert (
            self._classify(
                self._content_facts("Cargo.toml", cargo_old, cargo_old)
            )
            == []
        )
        cargo_url_old = (
            "[dependencies]\n"
            'foo = { url = "https://registry.example/foo-1.0.0.crate" }\n'
        )
        cargo_url_new = cargo_url_old.replace(
            "https://registry.example/foo-1.0.0.crate",
            "https://evil.example/foo-1.0.0.crate",
        )
        classes = self._classify(
            self._content_facts("Cargo.toml", cargo_url_old, cargo_url_new)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes

        py_old = (
            '[project]\nname = "x"\n'
            'dependencies = ["foo @ https://good.example/foo.whl"]\n'
        )
        py_new = py_old.replace("good.example", "evil.example")
        for old, new in ((py_old, py_new), (py_new, py_old)):
            classes = self._classify(
                self._content_facts("app/pyproject.toml", old, new)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        assert (
            self._classify(
                self._content_facts("app/pyproject.toml", py_old, py_old)
            )
            == []
        )
        poetry_old = (
            "[tool.poetry.dependencies]\n"
            'foo = { git = "https://github.com/good/foo.git" }\n'
        )
        poetry_new = poetry_old.replace(
            "https://github.com/good/foo.git",
            "https://evil.example/foo.git",
        )
        for old, new in ((poetry_old, poetry_new), (poetry_new, poetry_old)):
            classes = self._classify(
                self._content_facts("app/pyproject.toml", old, new)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        poetry_url_old = (
            "[tool.poetry.dependencies]\n"
            'foo = { url = "https://registry.example/foo-1.0.0.whl" }\n'
        )
        poetry_url_new = poetry_url_old.replace(
            "https://registry.example/foo-1.0.0.whl",
            "https://evil.example/foo-1.0.0.whl",
        )
        classes = self._classify(
            self._content_facts(
                "app/pyproject.toml", poetry_url_old, poetry_url_new
            )
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes

    def test_round23_requirements_directory_manifests(self):
        for path in (
            "requirements/base.txt",
            "requirements/prod.in",
            "requirements/constraints.txt",
            "requirements/dev/base.in",
        ):
            assert auto_mode._is_major_update_manifest(path) is True, path
            assert auto_mode._is_stack_dependency_path(path) is True, path
            assert auto_mode._manifest_kind(path) == "requirements", path
        assert auto_mode._is_major_update_manifest("requirements/README.md") is False
        assert (
            auto_mode._is_major_update_manifest(
                "bench/tasks/x/fixture/requirements/base.txt"
            )
            is False
        )
        old = "django==4.2\n"
        new = "django==5.0\n"
        classes = self._classify(
            self._content_facts("requirements/base.txt", old, new)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes
        assert (
            self._classify(
                self._content_facts("requirements/base.txt", old, old)
            )
            == []
        )
        policy = _policy(motions=["backlog", "stack"])
        candidate = {
            "kind": "pr",
            "author": "michael-wojcik",
            "owned": False,
            "files": ["requirements/base.txt"],
        }
        assert "stack" in auto_mode.classify_motion(candidate, policy)

    def test_round23_npm_lock_uppercase_every_node_modules_segment(self):
        for key in (
            "node_modules/Foo/node_modules/bar",
            "node_modules/@Scope/p/node_modules/bar",
            "node_modules/foo/node_modules/Bar",
            "node_modules/@scope/P",
        ):
            assert auto_mode._npm_lock_path_is_canonical(key) is False, key
        for key in (
            "node_modules/foo/node_modules/bar",
            "node_modules/sub/node_modules/foo",
            "node_modules/@scope/pkg",
        ):
            assert auto_mode._npm_lock_path_is_canonical(key) is True, key
        old = json.dumps(
            {
                "lockfileVersion": 3,
                "packages": {"node_modules/foo": {"version": "1.0.0"}},
            }
        )
        for key in (
            "node_modules/Foo/node_modules/bar",
            "node_modules/@Scope/p/node_modules/bar",
            "node_modules/foo/node_modules/Bar",
        ):
            new = json.dumps(
                {
                    "lockfileVersion": 3,
                    "packages": {
                        "node_modules/foo": {"version": "1.0.0"},
                        key: {"version": "1.0.0"},
                    },
                }
            )
            _, bad = auto_mode._parse_npm_lock_content(new)
            assert bad is True, key
            classes = self._classify(
                self._content_facts("package-lock.json", old, new)
            )
            assert "unclassified" in classes, key

    def test_round23_pnpm_block_snapshot_edges_fail_closed(self):
        edge_old = (
            "lockfileVersion: '9.0'\n"
            "snapshots:\n"
            "  foo@1.0.0:\n"
            "    dependencies:\n"
            "      bar: 1.0.0\n"
        )
        edge_new = edge_old.replace("bar: 1.0.0", "bar: 2.0.0")
        pairs_old, bad_old = auto_mode._parse_pnpm_content(edge_old)
        pairs_new, bad_new = auto_mode._parse_pnpm_content(edge_new)
        assert bad_old is False and pairs_old == {"foo": ["1.0.0"]}
        assert bad_new is False and pairs_new == {"foo": ["1.0.0"]}
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", edge_old, edge_new)
        )
        assert "unclassified" in classes
        assert (
            self._classify(
                self._content_facts("pnpm-lock.yaml", edge_old, edge_old)
            )
            == []
        )
        header_bump = edge_old.replace("foo@1.0.0", "foo@2.0.0")
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", edge_old, header_bump)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes
        no_edges = (
            "lockfileVersion: '9.0'\n"
            "snapshots:\n"
            "  foo@1.0.0: {}\n"
        )
        with_edge = (
            "lockfileVersion: '9.0'\n"
            "snapshots:\n"
            "  foo@1.0.0:\n"
            "    dependencies:\n"
            "      bar: 2.0.0\n"
        )
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", no_edges, with_edge)
        )
        assert "unclassified" in classes
        packages_edge_old = (
            "lockfileVersion: '6.0'\n"
            "packages:\n"
            "  /foo@1.0.0:\n"
            "    dependencies:\n"
            "      bar: 1.0.0\n"
        )
        packages_edge_new = packages_edge_old.replace("bar: 1.0.0", "bar: 2.0.0")
        classes = self._classify(
            self._content_facts(
                "pnpm-lock.yaml", packages_edge_old, packages_edge_new
            )
        )
        assert "unclassified" in classes

    def test_round24_yarn_berry_resolution_provenance(self):
        berry = (
            "__metadata:\n"
            "  version: 8\n"
            "  cacheKey: 10c0\n\n"
            '"foo@npm:1.0.0":\n'
            "  version: 1.0.0\n"
            '  resolution: "foo@npm:1.0.0"\n'
            "  checksum: abc\n"
            "  languageName: node\n"
            "  linkType: hard\n"
        )
        pairs, bad = auto_mode._parse_yarn_content(berry)
        assert bad is False and pairs == {"foo": ["1.0.0"]}
        assert "foo@npm:1.0.0" in pairs.provenance["foo"]["1.0.0"]
        for target in (
            "foo@git+https://evil.example/foo.git#abc",
            "foo@https://evil.example/foo-1.0.0.tgz",
        ):
            switched = berry.replace(
                'resolution: "foo@npm:1.0.0"',
                f'resolution: "{target}"',
            )
            for old, new in ((berry, switched), (switched, berry)):
                classes = self._classify(
                    self._content_facts("yarn.lock", old, new)
                )
                assert "major_updates" in classes
                assert "unclassified" not in classes
        assert (
            self._classify(self._content_facts("yarn.lock", berry, berry))
            == []
        )
        checksum_only = berry.replace("checksum: abc", "checksum: def")
        for old, new in ((berry, checksum_only), (checksum_only, berry)):
            classes = self._classify(
                self._content_facts("yarn.lock", old, new)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes

    def test_round24_requirements_direct_url_provenance(self):
        old_https = "foo @ https://good.example/foo-1.0.0.whl\n"
        new_https = "foo @ https://evil.example/foo-1.0.0.whl\n"
        for path in ("requirements.txt", "requirements/base.txt"):
            for old, new in ((old_https, new_https), (new_https, old_https)):
                classes = self._classify(
                    self._content_facts(path, old, new)
                )
                assert "major_updates" in classes
                assert "unclassified" not in classes
            assert (
                self._classify(
                    self._content_facts(path, old_https, old_https)
                )
                == []
            )
        old_git = "foo @ git+https://github.com/good/foo.git@abc\n"
        new_git = "foo @ git+https://evil.example/foo.git@abc\n"
        for old, new in ((old_git, new_git), (new_git, old_git)):
            classes = self._classify(
                self._content_facts("requirements/base.txt", old, new)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        assert (
            self._classify(
                self._content_facts(
                    "requirements.txt", "foo @ ./local\n", "foo @ ../local\n"
                )
            )
            == []
        )
        pairs, bad = auto_mode._manifest_pairs_for_lines(
            [old_https.strip()], "requirements"
        )
        assert bad is False and pairs == {"foo": [None]}
        assert pairs.provenance["foo"][None] == [
            "https://good.example/foo-1.0.0.whl"
        ]
        line_facts = _facts(
            files=[_file("requirements.txt")],
            paths=["requirements.txt"],
            numstat={
                "requirements.txt": {
                    "added": 1,
                    "deleted": 1,
                    "binary": False,
                }
            },
            added_lines={"requirements.txt": [new_https.strip()]},
            deleted_lines={"requirements.txt": [old_https.strip()]},
        )
        assert "major_updates" in self._classify(line_facts)

    def test_round24_versionless_one_sided_source_and_local_controls(self):
        pkg_git = '{"dependencies":{"foo":"git+https://evil.example/foo.git"}}'
        for spec in ("latest", "workspace:*"):
            local = '{"dependencies":{"foo":"%s"}}' % spec
            for old, new in ((local, pkg_git), (pkg_git, local)):
                classes = self._classify(
                    self._content_facts("package.json", old, new)
                )
                assert "major_updates" in classes
                assert "unclassified" not in classes
            assert (
                self._classify(
                    self._content_facts("package.json", local, local)
                )
                == []
            )
        cargo_path = '[dependencies]\nfoo = { path = "../foo" }\n'
        cargo_other_path = '[dependencies]\nfoo = { path = "../bar" }\n'
        cargo_git = (
            '[dependencies]\nfoo = { git = "https://evil.example/foo.git" }\n'
        )
        for old, new in (
            (cargo_path, cargo_git),
            (cargo_git, cargo_path),
        ):
            classes = self._classify(
                self._content_facts("Cargo.toml", old, new)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        for old, new in (
            (cargo_path, cargo_other_path),
            (cargo_other_path, cargo_path),
        ):
            classes = self._classify(
                self._content_facts("Cargo.toml", old, new)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        assert (
            self._classify(
                self._content_facts("Cargo.toml", cargo_path, cargo_path)
            )
            == []
        )
        pkg_good = (
            '{"dependencies":{"foo":"git+https://github.com/good/foo.git"}}'
        )
        pkg_evil = '{"dependencies":{"foo":"git+https://evil.example/foo.git"}}'
        for old, new in ((pkg_good, pkg_evil), (pkg_evil, pkg_good)):
            classes = self._classify(
                self._content_facts("package.json", old, new)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        assert (
            self._classify(
                self._content_facts("package.json", pkg_good, pkg_good)
            )
            == []
        )

    def test_round24_stack_predicate_excludes_bench_fixtures(self):
        bench = "bench/tasks/x/fixture/requirements/base.txt"
        for path in (
            bench,
            "bench/tasks/x/fixture/requirements.txt",
            "bench/tasks/x/fixture/requirements/prod.in",
        ):
            assert auto_mode._is_stack_dependency_path(path) is False, path
        assert auto_mode._is_major_update_manifest(bench) is False
        for path in ("requirements/base.txt", "requirements/dev/base.in"):
            assert auto_mode._is_stack_dependency_path(path) is True, path
            assert auto_mode._is_major_update_manifest(path) is True, path
        policy = _policy(motions=["backlog", "stack"])
        candidate = {
            "kind": "pr",
            "author": "michael-wojcik",
            "owned": False,
            "files": [bench],
        }
        assert auto_mode.classify_motion(candidate, policy) == ["backlog"]
        candidate["files"] = ["requirements/base.txt"]
        assert auto_mode.classify_motion(candidate, policy) == ["stack"]

    def test_round25_editable_requirement_source_provenance(self):
        good = "git+https://github.com/good/requests.git#egg=requests"
        evil = "git+https://evil.example/requests.git#egg=requests"
        forms = (
            (f"-e {good}", f"-e {evil}"),
            (f"-e{good}", f"-e{evil}"),
            (f"--editable {good}", f"--editable {evil}"),
            (f"--editable={good}", f"--editable={evil}"),
        )
        for path in ("requirements.txt", "requirements/base.txt"):
            for old_line, new_line in forms:
                for old, new in ((old_line, new_line), (new_line, old_line)):
                    classes = self._classify(
                        self._content_facts(path, old + "\n", new + "\n")
                    )
                    assert "major_updates" in classes, (path, old, new)
                    assert "unclassified" not in classes, (path, old, new)
                assert (
                    self._classify(
                        self._content_facts(
                            path, old_line + "\n", old_line + "\n"
                        )
                    )
                    == []
                ), old_line
            classes = self._classify(
                self._content_facts(
                    path,
                    "flask==2.0.0\n" + forms[0][0] + "\n",
                    "flask==2.0.0\n" + forms[0][1] + "\n",
                )
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
            local = "-e ./local\n"
            assert (
                self._classify(self._content_facts(path, local, local)) == []
            )
            for old_line, new_line in (
                ("-e ./a/pkg", "-e ./b/pkg"),
                ("-e ../a/pkg", "-e ./a/pkg"),
                ("--editable=./a/pkg", "--editable=../a/pkg"),
                ("-e ./a/pkg/", "-e ./b/pkg"),
            ):
                for old, new in ((old_line, new_line), (new_line, old_line)):
                    classes = self._classify(
                        self._content_facts(
                            path, old + "\n", new + "\n"
                        )
                    )
                    assert "major_updates" in classes, (path, old, new)
                    assert "unclassified" not in classes, (path, old, new)
                for same in (old_line, new_line):
                    assert (
                        self._classify(
                            self._content_facts(
                                path, same + "\n", same + "\n"
                            )
                        )
                        == []
                    ), same
            assert (
                self._classify(
                    self._content_facts(
                        path, "-e ./a/pkg\n", "-e a/pkg\n"
                    )
                )
                == []
            )
        pyproject_forms = (
            (
                f'[project]\nname = "x"\ndependencies = ["-e {good}"]\n',
                f'[project]\nname = "x"\ndependencies = ["-e {evil}"]\n',
            ),
            (
                f'[project]\nname = "x"\ndependencies = ["--editable {good}"]\n',
                f'[project]\nname = "x"\ndependencies = ["--editable {evil}"]\n',
            ),
        )
        for old_doc, new_doc in pyproject_forms:
            for old, new in ((old_doc, new_doc), (new_doc, old_doc)):
                classes = self._classify(
                    self._content_facts("app/pyproject.toml", old, new)
                )
                assert "major_updates" in classes, old
                assert "unclassified" not in classes, old
            assert (
                self._classify(
                    self._content_facts(
                        "app/pyproject.toml", old_doc, old_doc
                    )
                )
                == []
            )
        assert auto_mode._requirement_item_source(
            f"-e {good}"
        ) == auto_mode._requirement_item_source(good)
        assert auto_mode._requirement_item_source("--editable=./local") == "local"

    def test_round25_archive_and_vcs_url_name_derivation(self):
        for target, name in (
            ("https://good.example/evil-1.0.tar.gz", "evil"),
            ("https://good.example/evil-2.0.tgz", "evil"),
            ("https://good.example/evil-1.0.zip", "evil"),
            ("https://good.example/my-pkg-2.1.0.tar.gz", "my-pkg"),
            ("https://good.example/evil-1.0-rc1.tar.gz", "evil"),
            ("https://good.example/evil.tar.gz", "evil"),
            ("https://good.example/evil-1.0-py3-none-any.whl", "evil"),
        ):
            assert auto_mode._derive_requirement_name(target) == name, target
        for old, new in (
            (
                "https://good.example/evil-1.0.tar.gz",
                "https://good.example/evil-2.0.tar.gz",
            ),
            (
                "https://good.example/evil-1.0.tar.gz",
                "https://evil.example/evil-1.0.tar.gz",
            ),
            (
                "https://good.example/evil-1.0.tgz",
                "https://evil.example/evil-1.0.tgz",
            ),
            (
                "https://good.example/evil-1.0.zip",
                "https://evil.example/evil-1.0.zip",
            ),
            (
                "git+https://github.com/good/evil.git",
                "git+https://evil.example/evil.git",
            ),
        ):
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    self._content_facts(
                        "requirements.txt", left + "\n", right + "\n"
                    )
                )
                assert "major_updates" in classes, (left, right)
                assert "unclassified" not in classes, (left, right)
        for old, new in (
            (
                "https://good.example/evil-1.0.tar.gz",
                "https://evil.example/other-1.0.tar.gz",
            ),
            (
                "git+https://github.com/good/evil.git",
                "git+https://github.com/good/other.git",
            ),
        ):
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    self._content_facts(
                        "requirements.txt", left + "\n", right + "\n"
                    )
                )
                assert "unclassified" in classes, (left, right)
        unchanged = "https://good.example/evil-1.0.tar.gz\n"
        assert (
            self._classify(
                self._content_facts("requirements.txt", unchanged, unchanged)
            )
            == []
        )

    def test_round25_versionless_dependency_identity(self):
        old = '{"dependencies":{"foo":"npm:bar"}}'
        new = '{"dependencies":{"foo":"npm:baz"}}'
        for left, right in ((old, new), (new, old)):
            classes = self._classify(
                self._content_facts("package.json", left, right)
            )
            assert "unclassified" in classes, (left, right)
        versioned_old = '{"dependencies":{"foo":"npm:bar@^1.0.0"}}'
        versioned_new = '{"dependencies":{"foo":"npm:baz@^1.0.0"}}'
        for left, right in (
            (versioned_old, versioned_new),
            (versioned_new, versioned_old),
        ):
            classes = self._classify(
                self._content_facts("package.json", left, right)
            )
            assert "unclassified" in classes, (left, right)
        added = '{"dependencies":{"foo":"npm:bar","extra":"npm:qux"}}'
        for left, right in ((old, added), (added, old)):
            assert (
                self._classify(
                    self._content_facts("package.json", left, right)
                )
                == []
            )
        assert (
            self._classify(self._content_facts("package.json", old, old)) == []
        )

    def test_round25_bench_fixture_exact_segment_glob(self):
        for path in (
            "bench/tasks/x/fixture/requirements.txt",
            "bench/tasks/t1/fixture/conftest.py",
            "bench/tasks/x/fixture/pytest.py",
            "bench/tasks/x/fixture/requirements/base.txt",
        ):
            assert auto_mode._is_bench_task_fixture(path) is True, path
        for path in (
            "bench/tasks/fixture/requirements.txt",
            "bench/tasks/x/sub/fixture/requirements.txt",
            "bench/tasks//fixture/requirements.txt",
            "bench/tasks/x/fixture",
            "bench/tasks/x/fixture/",
            "bench/other/x/fixture/requirements.txt",
            "tasks/x/fixture/requirements.txt",
        ):
            assert auto_mode._is_bench_task_fixture(path) is False, path
        for path in (
            "bench/tasks/fixture/requirements.txt",
            "bench/tasks/x/sub/fixture/requirements.txt",
        ):
            assert auto_mode._is_stack_dependency_path(path) is True, path
            assert auto_mode._is_major_update_manifest(path) is True, path
        policy = _policy(motions=["backlog", "stack"])
        for path in (
            "bench/tasks/fixture/requirements.txt",
            "bench/tasks/x/sub/fixture/requirements.txt",
        ):
            candidate = {
                "kind": "pr",
                "author": "michael-wojcik",
                "owned": False,
                "files": [path],
            }
            assert auto_mode.classify_motion(candidate, policy) == [
                "stack"
            ], path

    def test_round25_pnpm_at_form_slash_rejection_and_protocol_controls(
        self,
    ):
        for key, expected_name in (
            ("foo@1.0.0/extra", "foo"),
            ("foo@1.0.0/2.0.0", "foo"),
            ("@scope/foo@1.0.0/extra", "@scope/foo"),
            ("@scope/foo@1.0.0/2.0.0", "@scope/foo"),
        ):
            assert auto_mode._pnpm_package_header(key) == (
                expected_name,
                None,
                True,
                True,
            ), key
            lock = (
                "lockfileVersion: '6.0'\npackages:\n"
                f"  {key}:\n    resolution: {{integrity: old}}\n"
                "  /bar/1.0.0:\n    version: 1.0.0\n"
            )
            pairs, bad = auto_mode._parse_pnpm_content(lock)
            assert bad is True, key
            assert pairs == {"bar": ["1.0.0"]}, key
            old_lock = (
                "lockfileVersion: '6.0'\npackages:\n"
                f"  /{expected_name}/1.0.0:\n"
                "    resolution: {integrity: old}\n"
                "  /bar/1.0.0:\n    version: 1.0.0\n"
            )
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", old_lock, lock)
            )
            assert "unclassified" in classes, key
        for key, name in (
            ("foo@link:../foo", "foo"),
            ("pkg@file:../pkg", "pkg"),
            ("@scope/foo@link:../foo", "@scope/foo"),
            ("@scope/foo@file:../pkg", "@scope/foo"),
        ):
            assert auto_mode._pnpm_package_header(key) == (
                name,
                None,
                True,
                False,
            ), key
            lock = f"lockfileVersion: '9.0'\npackages:\n  {key}: {{}}\n"
            pairs, bad = auto_mode._parse_pnpm_content(lock)
            assert bad is False, key
            assert pairs == {name: [None]}, key
            assert (
                self._classify(
                    self._content_facts("pnpm-lock.yaml", lock, lock)
                )
                == []
            )

    def test_round25_yarn_berry_resolution_normalization(self):
        def lock(name, version, resolution):
            return (
                "__metadata:\n  version: 8\n  cacheKey: 10c0\n\n"
                f'"{name}":\n  version: {version}\n'
                f'  resolution: "{resolution}"\n'
                "  checksum: abc\n"
            )

        patch_source = (
            "react@patch:react@npm%3A18.2.0"
            "#~/.yarn/patches/react-npm-18.2.0-1eae08fee2.patch"
        )
        measured = lock(
            patch_source,
            "18.2.0",
            patch_source + "::version=18.2.0&hash=efb789",
        )
        pairs, bad = auto_mode._parse_yarn_content(measured)
        assert bad is False and pairs == {"react": ["18.2.0"]}
        assert pairs.provenance["react"]["18.2.0"] == [
            "react@patch:react@npm:18.2.0"
            "#~/.yarn/patches/react-npm-18.2.0-1eae08fee2.patch"
        ]
        patch_other_query = lock(
            patch_source,
            "18.2.0",
            patch_source + "::version=18.2.0&hash=zzzzzz",
        )
        assert (
            self._classify(
                self._content_facts(
                    "yarn.lock", measured, patch_other_query
                )
            )
            == []
        )
        patch_other_path = lock(
            "react@patch:react@npm%3A18.2.0#~/.yarn/patches/other.patch",
            "18.2.0",
            "react@patch:react@npm%3A18.2.0#~/.yarn/patches/other.patch"
            "::version=18.2.0&hash=efb789",
        )
        patch_git_inner = lock(
            "react@patch:react@git+https%3A%2F%2Fevil.example%2Freact.git"
            "#~/.yarn/patches/react.patch",
            "18.2.0",
            "react@patch:react@git+https%3A%2F%2Fevil.example%2Freact.git"
            "#~/.yarn/patches/react.patch::version=18.2.0&hash=efb789",
        )
        for other in (patch_other_path, patch_git_inner):
            for left, right in ((measured, other), (other, measured)):
                classes = self._classify(
                    self._content_facts("yarn.lock", left, right)
                )
                assert "major_updates" in classes
                assert "unclassified" not in classes
        virtual_a = lock(
            "@babel/core@virtual:aaaa#npm:7.20.0",
            "7.20.0",
            "@babel/core@virtual:aaaa#npm:7.20.0",
        )
        virtual_b = lock(
            "@babel/core@virtual:bbbb#npm:7.20.0",
            "7.20.0",
            "@babel/core@virtual:bbbb#npm:7.20.0",
        )
        peer_a = lock(
            "react-dom@npm:18.2.0(react@18.2.0)",
            "18.2.0",
            "react-dom@npm:18.2.0(react@18.2.0)",
        )
        peer_b = lock(
            "react-dom@npm:18.2.0(react@18.0.0)",
            "18.2.0",
            "react-dom@npm:18.2.0(react@18.0.0)",
        )
        for left, right in (
            (virtual_a, virtual_b),
            (virtual_b, virtual_a),
            (peer_a, peer_b),
            (peer_b, peer_a),
        ):
            assert (
                self._classify(
                    self._content_facts("yarn.lock", left, right)
                )
                == []
            )
        registry = lock("foo@npm:1.0.0", "1.0.0", "foo@npm:1.0.0")
        git = lock(
            "foo@git+https://evil.example/foo.git#abc",
            "1.0.0",
            "foo@git+https://evil.example/foo.git#abc",
        )
        url = lock(
            "foo@https://evil.example/foo-1.0.0.tgz",
            "1.0.0",
            "foo@https://evil.example/foo-1.0.0.tgz",
        )
        for first, second in (
            (registry, git),
            (git, registry),
            (registry, url),
            (url, registry),
            (git, url),
            (url, git),
        ):
            classes = self._classify(
                self._content_facts("yarn.lock", first, second)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        virtual_git = lock(
            "@babel/core@virtual:aaaa#git+https://evil.example/babel.git#abc",
            "7.20.0",
            "@babel/core@virtual:aaaa#git+https://evil.example/babel.git#abc",
        )
        for left, right in (
            (virtual_a, virtual_git),
            (virtual_git, virtual_a),
        ):
            classes = self._classify(
                self._content_facts("yarn.lock", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes

    def test_round26_pnpm_changed_snapshot_edges_fail_closed(self):
        def lock(name, version, edge=None, peer=""):
            key = f"{name}@{version}{peer}"
            deps = (
                ""
                if edge is None
                else "    dependencies:\n" f"      bar: {edge}\n"
            )
            return (
                "lockfileVersion: '9.0'\n"
                "packages:\n"
                "  bar@1.0.0: {}\n"
                "  bar@2.0.0: {}\n"
                f"  {key}: {{}}\n"
                "snapshots:\n"
                "  bar@1.0.0: {}\n"
                "  bar@2.0.0: {}\n"
                f"  {key}:\n"
                f"{deps}"
            )

        old = lock("foo", "1.0.0", "1.0.0")
        changed = lock("foo", "1.0.1", "2.0.0")
        same_edge = lock("foo", "1.0.1", "1.0.0")
        pairs, bad = auto_mode._parse_pnpm_content(old)
        assert bad is False
        assert pairs.edges.get("foo@1.0.0") == {"bar": "1.0.0"}
        for left, right in ((old, changed), (changed, old)):
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", left, right)
            )
            assert "unclassified" in classes, (left, right)
        assert self._classify(
            self._content_facts("pnpm-lock.yaml", old, same_edge)
        ) == []
        assert self._classify(
            self._content_facts("pnpm-lock.yaml", old, old)
        ) == []
        empty_old = lock("foo", "1.0.0", None)
        empty_new = lock("foo", "1.0.1", None)
        assert self._classify(
            self._content_facts("pnpm-lock.yaml", empty_old, empty_new)
        ) == []
        for name, peer in (
            ("@scope/foo", ""),
            ("foo", "(react@18.2.0)"),
        ):
            old_scoped = lock(name, "1.0.0", "1.0.0", peer)
            new_scoped = lock(name, "1.0.1", "2.0.0", peer)
            same_scoped = lock(name, "1.0.1", "1.0.0", peer)
            label = f"{name}{peer}"
            assert "unclassified" in self._classify(
                self._content_facts("pnpm-lock.yaml", old_scoped, new_scoped)
            ), label
            assert self._classify(
                self._content_facts("pnpm-lock.yaml", old_scoped, same_scoped)
            ) == [], label
        peer_a = lock("foo", "1.0.0", "1.0.0", "(react@18.2.0)")
        peer_b = lock("foo", "1.0.0", "1.0.0", "(react@18.0.0)")
        assert self._classify(
            self._content_facts("pnpm-lock.yaml", peer_a, peer_b)
        ) == []

    def test_round26_pyproject_uv_sources_provenance(self):
        def doc(source_line, dep="foo>=1.0"):
            return (
                '[project]\nname = "x"\n'
                f'dependencies = ["{dep}"]\n'
                "[tool.uv.sources]\n"
                f"foo = {source_line}\n"
            )

        git_good = '{ git = "https://github.com/good/foo.git" }'
        git_evil = '{ git = "https://evil.example/foo.git" }'
        path_foo = '{ path = "../foo" }'
        workspace = "{ workspace = true }"
        index = '{ index = "internal" }'
        tag_one = (
            '{ git = "https://github.com/good/foo.git", tag = "v1" }'
        )
        tag_two = (
            '{ git = "https://github.com/good/foo.git", tag = "v2" }'
        )
        for old_line, new_line in (
            (git_good, git_evil),
            (path_foo, git_good),
            (workspace, git_good),
            (git_good, index),
            (tag_one, tag_two),
            (
                "[{ git = \"https://github.com/good/foo.git\" }]",
                "[{ git = \"https://evil.example/foo.git\" }]",
            ),
        ):
            old_doc = doc(old_line)
            new_doc = doc(new_line)
            for left, right in ((old_doc, new_doc), (new_doc, old_doc)):
                classes = self._classify(
                    self._content_facts("app/pyproject.toml", left, right)
                )
                assert "major_updates" in classes, (old_line, new_line)
                assert "unclassified" not in classes, (old_line, new_line)
            assert self._classify(
                self._content_facts("app/pyproject.toml", old_doc, old_doc)
            ) == []
            assert self._classify(
                self._content_facts("app/pyproject.toml", new_doc, new_doc)
            ) == []
        for source_line in (path_foo, workspace, index):
            unchanged = doc(source_line)
            assert self._classify(
                self._content_facts(
                    "app/pyproject.toml", unchanged, unchanged
                )
            ) == []
        pairs, bad = auto_mode._parse_toml_content(doc(git_good))
        assert bad is False
        assert pairs.provenance["foo"]
        source_only_old = (
            "[tool.uv.sources]\n"
            'foo = { git = "https://github.com/good/foo.git" }\n'
        )
        source_only_new = source_only_old.replace("github.com/good", "evil.example")
        for left, right in (
            (source_only_old, source_only_new),
            (source_only_new, source_only_old),
        ):
            classes = self._classify(
                self._content_facts("app/pyproject.toml", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes

    def test_round26_versionless_to_versioned_cross_name_identity(self):
        alias_old = '{"dependencies":{"foo":"npm:bar"}}'
        for spec in ("npm:baz@1.0.0", "npm:baz@^1.0.0", "1.0.0"):
            new = '{"dependencies":{"foo":"%s"}}' % spec
            for left, right in ((alias_old, new), (new, alias_old)):
                classes = self._classify(
                    self._content_facts("package.json", left, right)
                )
                assert "unclassified" in classes, (left, right)
        latest_old = '{"dependencies":{"foo":"latest"}}'
        for spec in ("npm:baz@1.0.0", "npm:baz@^1.0.0"):
            new = '{"dependencies":{"foo":"%s"}}' % spec
            for left, right in ((latest_old, new), (new, latest_old)):
                classes = self._classify(
                    self._content_facts("package.json", left, right)
                )
                assert "unclassified" in classes, (left, right)
        assert self._classify(
            self._content_facts(
                "package.json", latest_old, '{"dependencies":{"foo":"1.0.0"}}'
            )
        ) == []
        added = '{"dependencies":{"foo":"latest","bar":"^1.0.0"}}'
        assert self._classify(
            self._content_facts("package.json", latest_old, added)
        ) == []
        assert self._classify(
            self._content_facts("package.json", added, latest_old)
        ) == []
        removed = '{"dependencies":{"bar":"^1.0.0"}}'
        assert self._classify(
            self._content_facts("package.json", added, removed)
        ) == []
        assert self._classify(
            self._content_facts("package.json", removed, added)
        ) == []
        versioned_old = '{"dependencies":{"foo":"npm:bar@1.0.0"}}'
        versioned_new = '{"dependencies":{"foo":"npm:baz@1.0.0"}}'
        assert "unclassified" in self._classify(
            self._content_facts(
                "package.json", versioned_old, versioned_new
            )
        )

    def test_round26_pnpm_at_form_protocol_descriptor_provenance(self):
        def lock(key):
            return f"lockfileVersion: '9.0'\npackages:\n  {key}: {{}}\n"

        for old_key, new_key in (
            ("foo@file:../a", "foo@file:../b"),
            ("foo@link:../a", "foo@link:../b"),
            ("foo@file:../a", "foo@link:../a"),
            ("foo@file:../a", "foo@1.0.0"),
            ("foo@1.0.0", "foo@file:../a"),
            ("@scope/foo@file:../a", "@scope/foo@file:../b"),
        ):
            old = lock(old_key)
            new = lock(new_key)
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                assert "major_updates" in classes, (old_key, new_key)
                assert "unclassified" not in classes, (old_key, new_key)
            assert self._classify(
                self._content_facts("pnpm-lock.yaml", old, old)
            ) == []
            assert self._classify(
                self._content_facts("pnpm-lock.yaml", new, new)
            ) == []
        pairs, bad = auto_mode._parse_pnpm_content(lock("foo@file:../a"))
        assert bad is False
        assert pairs.provenance["foo"][None] == ["file:../a"]
        pairs, bad = auto_mode._parse_pnpm_content(lock("foo@link:../a"))
        assert bad is False
        assert pairs.provenance["foo"][None] == ["link:../a"]

    def test_round26_pipfile_and_lock_provenance(self):
        old_pf = (
            "[packages]\n"
            'foo = { git = "https://github.com/good/foo.git", ref = "abc" }\n'
        )
        new_pf = old_pf.replace("github.com/good", "evil.example")
        for left, right in ((old_pf, new_pf), (new_pf, old_pf)):
            classes = self._classify(
                self._content_facts("Pipfile", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        assert self._classify(
            self._content_facts("Pipfile", old_pf, old_pf)
        ) == []
        for old_spec, new_spec in (
            ('{ path = "../a" }', '{ path = "../b" }'),
            (
                '{ file = "https://good.example/foo-1.0.0.tar.gz" }',
                '{ file = "https://evil.example/foo-1.0.0.tar.gz" }',
            ),
            (
                '{ url = "https://good.example/foo.whl" }',
                '{ url = "https://evil.example/foo.whl" }',
            ),
            (
                '{ git = "https://github.com/good/foo.git", ref = "abc" }',
                '{ git = "https://github.com/good/foo.git", ref = "def" }',
            ),
            (
                '{ path = "../foo", editable = true }',
                '{ path = "../foo", editable = false }',
            ),
        ):
            old_doc = f"[packages]\nfoo = {old_spec}\n"
            new_doc = f"[packages]\nfoo = {new_spec}\n"
            for left, right in ((old_doc, new_doc), (new_doc, old_doc)):
                classes = self._classify(
                    self._content_facts("Pipfile", left, right)
                )
                assert "major_updates" in classes, (old_spec, new_spec)
                assert "unclassified" not in classes, (old_spec, new_spec)
            assert self._classify(
                self._content_facts("Pipfile", old_doc, old_doc)
            ) == []
        old_lock = json.dumps(
            {
                "default": {
                    "foo": {
                        "version": "==1.0.0",
                        "resolved": "https://good.example/foo-1.0.0.tar.gz",
                    }
                },
                "develop": {},
            }
        )
        new_lock = old_lock.replace("good.example", "evil.example")
        for left, right in ((old_lock, new_lock), (new_lock, old_lock)):
            classes = self._classify(
                self._content_facts("Pipfile.lock", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        assert self._classify(
            self._content_facts("Pipfile.lock", old_lock, old_lock)
        ) == []
        old_lock_nv = json.dumps(
            {
                "default": {
                    "foo": {"resolved": "https://good.example/foo.tar.gz"}
                },
                "develop": {},
            }
        )
        new_lock_nv = old_lock_nv.replace("good.example", "evil.example")
        for left, right in (
            (old_lock_nv, new_lock_nv),
            (new_lock_nv, old_lock_nv),
        ):
            classes = self._classify(
                self._content_facts("Pipfile.lock", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes

    def test_round26_nested_tests_preflight_globs(self):
        for path in (
            "services/api/tests/conftest.py",
            "services/api/tests/__init__.py",
            "services/api/tests/unit/conftest.py",
            "services/api/tests/unit/__init__.py",
            "services/api/tests/pytest.py",
            "services/api/tests/unit/pytest.py",
        ):
            facts = _facts(
                files=[_file(path, status="A", old_mode="000000", new_mode="100644")],
                paths=[path],
                numstat={path: {"added": 1, "deleted": 0, "binary": False}},
                added_lines={path: ["x"]},
            )
            assert "ci_scripts_instructions" in self._classify(facts), path
            assert auto_mode._is_test_path(path) is True, path
        for path in (
            "services/api/tests/helper.py",
            "services/api/tests/unit/helper.py",
            "services/api/conftest.py",
            "bench/tasks/x/fixture/tests/conftest.py",
            "bench/tasks/x/fixture/tests/__init__.py",
        ):
            facts = _facts(
                files=[_file(path, status="A", old_mode="000000", new_mode="100644")],
                paths=[path],
                numstat={path: {"added": 1, "deleted": 0, "binary": False}},
                added_lines={path: ["x"]},
            )
            assert "ci_scripts_instructions" not in self._classify(facts), path

    def test_round26_npm_lock_scoped_node_modules_path(self):
        for key in (
            "node_modules/@scope/node_modules/foo",
            "node_modules/@scope/node_modules",
        ):
            assert auto_mode._npm_lock_path_is_canonical(key) is False, key
        for key in (
            "node_modules/@scope/pkg",
            "node_modules/foo/node_modules/bar",
            "node_modules/@scope/pkg/node_modules/bar",
        ):
            assert auto_mode._npm_lock_path_is_canonical(key) is True, key
        old = json.dumps(
            {
                "lockfileVersion": 3,
                "packages": {
                    "node_modules/foo": {"version": "1.0.0"},
                },
            }
        )
        new = json.dumps(
            {
                "lockfileVersion": 3,
                "packages": {
                    "node_modules/foo": {"version": "1.0.0"},
                    "node_modules/@scope/node_modules/foo": {
                        "version": "1.0.0"
                    },
                },
            }
        )
        _, bad = auto_mode._parse_npm_lock_content(new)
        assert bad is True
        classes = self._classify(
            self._content_facts("package-lock.json", old, new)
        )
        assert "unclassified" in classes

    def test_round26_pnpm_at_form_patch_and_npm_slash_exemption(self):
        for key, expected in (
            ("foo@1.0.0/extra", ("foo", None, True, True)),
            ("foo@1.0.0/2.0.0", ("foo", None, True, True)),
            (
                "foo@patch:foo@npm%3A1.0.0#./foo.patch",
                ("foo", "1.0.0", True, False),
            ),
            (
                "foo@patch:foo@npm%3A1.0.0#./patches/foo.patch",
                ("foo", "1.0.0", True, False),
            ),
            (
                "foo@patch:foo@npm%3A1.0.0#foo.patch",
                ("foo", "1.0.0", True, False),
            ),
            ("foo@npm:@scope/pkg", ("foo", None, True, False)),
            (
                "foo@npm:@scope/pkg@1.0.0",
                ("foo", "1.0.0", True, False),
            ),
            ("foo@npm:@scope/pkg/extra", ("foo", None, True, True)),
            ("foo@npm:bar/baz", ("foo", None, True, True)),
        ):
            assert auto_mode._pnpm_package_header(key) == expected, key
        for key in (
            "foo@patch:foo@npm%3A1.0.0#./foo.patch",
            "foo@npm:@scope/pkg",
        ):
            lock = f"lockfileVersion: '9.0'\npackages:\n  {key}: {{}}\n"
            pairs, bad = auto_mode._parse_pnpm_content(lock)
            assert bad is False, key
            assert pairs, key
            assert self._classify(
                self._content_facts("pnpm-lock.yaml", lock, lock)
            ) == []
        old_alias = "lockfileVersion: '9.0'\npackages:\n  foo@npm:@scope/pkg: {}\n"
        new_alias = (
            "lockfileVersion: '9.0'\npackages:\n  foo@npm:@scope/other: {}\n"
        )
        for left, right in ((old_alias, new_alias), (new_alias, old_alias)):
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes

    def test_round27_pnpm_npm_alias_slash_suffix_rejected(self):
        def lock(key):
            return f"lockfileVersion: '9.0'\npackages:\n  {key}: {{}}\n"

        for key in (
            "foo@npm:bar@1.0.0/extra",
            "foo@npm:bar@1.0.0/2.0.0",
            "foo@npm:@scope/pkg@1.0.0/extra",
            "foo@npm:@scope/pkg@1.0.0/2.0.0",
        ):
            assert auto_mode._pnpm_package_header(key) == (
                "foo",
                None,
                True,
                True,
            ), key
        for old, new in (
            (lock("foo@npm:bar@1.0.0/2.0.0"), lock("foo@npm:bar@2.0.0")),
            (
                lock("foo@npm:@scope/pkg@1.0.0/2.0.0"),
                lock("foo@npm:@scope/pkg@2.0.0"),
            ),
        ):
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                assert "unclassified" in classes
        for key, expected in (
            ("foo@npm:@scope/pkg", ("foo", None, True, False)),
            ("foo@npm:@scope/pkg@1.0.0", ("foo", "1.0.0", True, False)),
            (
                "foo@patch:foo@npm%3A1.0.0#./foo.patch",
                ("foo", "1.0.0", True, False),
            ),
            ("foo@file:../a", ("foo", None, True, False)),
            ("foo@1.0.0/extra", ("foo", None, True, True)),
            ("foo@1.0.0/2.0.0", ("foo", None, True, True)),
        ):
            assert auto_mode._pnpm_package_header(key) == expected, key
        assert auto_mode._version_from_spec("npm:bar@1.0.0/extra") == (
            False,
            None,
        )
        for key in (
            "foo@npm:@scope/pkg",
            "foo@npm:@scope/pkg@1.0.0",
            "foo@patch:foo@npm%3A1.0.0#./foo.patch",
        ):
            assert (
                self._classify(
                    self._content_facts("pnpm-lock.yaml", lock(key), lock(key))
                )
                == []
            )

    def test_round27_pnpm_versioned_at_form_descriptor_provenance(self):
        def lock(key):
            return f"lockfileVersion: '9.0'\npackages:\n  {key}: {{}}\n"

        for old_key, new_key in (
            (
                "foo@patch:foo@npm%3A1.0.0#./a.patch",
                "foo@patch:foo@npm%3A1.0.0#./b.patch",
            ),
            ("foo@patch:foo@npm%3A1.0.0#./a.patch", "foo@1.0.0"),
            ("foo@npm:bar@1.0.0", "foo@npm:baz@1.0.0"),
            ("foo@npm:@scope/pkg@1.0.0", "foo@npm:@scope/other@1.0.0"),
        ):
            old = lock(old_key)
            new = lock(new_key)
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                assert "major_updates" in classes, (old_key, new_key)
                assert "unclassified" not in classes, (old_key, new_key)
            unchanged = lock(old_key)
            assert (
                self._classify(
                    self._content_facts(
                        "pnpm-lock.yaml", unchanged, unchanged
                    )
                )
                == []
            )
        for key in (
            "foo@patch:foo@npm%3A1.0.0#./a.patch",
            "foo@npm:bar@1.0.0",
            "foo@npm:@scope/pkg@1.0.0",
        ):
            pairs, bad = auto_mode._parse_pnpm_content(lock(key))
            assert bad is False, key
            assert pairs.provenance["foo"]["1.0.0"], key

    def test_round27_npm_alias_pin_versionless_to_versioned_clean(self):
        old = '{"dependencies":{"foo":"npm:bar"}}'
        for spec in ("npm:bar@1.0.0", "npm:bar@^1.0.0"):
            new = '{"dependencies":{"foo":"%s"}}' % spec
            assert (
                self._classify(self._content_facts("package.json", old, new))
                == []
            )
            assert (
                self._classify(self._content_facts("package.json", new, new))
                == []
            )
        assert (
            self._classify(self._content_facts("package.json", old, old)) == []
        )
        patch_bump = (
            '{"dependencies":{"foo":"npm:bar@1.0.0"}}',
            '{"dependencies":{"foo":"npm:bar@1.0.1"}}',
        )
        assert (
            self._classify(self._content_facts("package.json", *patch_bump))
            == []
        )
        baz = '{"dependencies":{"foo":"npm:baz@1.0.0"}}'
        for left, right in ((old, baz), (baz, old)):
            assert "unclassified" in self._classify(
                self._content_facts("package.json", left, right)
            )
        latest = '{"dependencies":{"foo":"latest"}}'
        for left, right in ((latest, baz), (baz, latest)):
            assert "unclassified" in self._classify(
                self._content_facts("package.json", left, right)
            )
        v_old = '{"dependencies":{"foo":"npm:bar@1.0.0"}}'
        v_new = '{"dependencies":{"foo":"npm:baz@1.0.0"}}'
        for left, right in ((v_old, v_new), (v_new, v_old)):
            assert "unclassified" in self._classify(
                self._content_facts("package.json", left, right)
            )

    def test_round27_pipfile_source_table_and_index_provenance(self):
        pf = (
            '[[source]]\nurl = "https://good.example/simple"\n'
            'name = "pypi"\nverify_ssl = true\n\n'
            "[packages]\n"
            'foo = { version = "*", index = "pypi" }\n'
        )
        evil = pf.replace("good.example", "evil.example")
        for left, right in ((pf, evil), (evil, pf)):
            classes = self._classify(
                self._content_facts("Pipfile", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        assert (
            self._classify(self._content_facts("Pipfile", pf, pf)) == []
        )
        verify_only = pf.replace("verify_ssl = true", "verify_ssl = false")
        for left, right in ((pf, verify_only), (verify_only, pf)):
            classes = self._classify(
                self._content_facts("Pipfile", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        pf_index = '[packages]\nfoo = { version = "*", index = "pypi" }\n'
        index_evil = pf_index.replace("pypi", "evil")
        for left, right in ((pf_index, index_evil), (index_evil, pf_index)):
            classes = self._classify(
                self._content_facts("Pipfile", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        assert (
            self._classify(
                self._content_facts("Pipfile", pf_index, pf_index)
            )
            == []
        )
        lock = json.dumps(
            {
                "default": {"foo": {"version": "==1.0.0", "index": "pypi"}},
                "develop": {},
            }
        )
        lock_evil = lock.replace("pypi", "evil")
        for left, right in ((lock, lock_evil), (lock_evil, lock)):
            classes = self._classify(
                self._content_facts("Pipfile.lock", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        assert (
            self._classify(
                self._content_facts("Pipfile.lock", lock, lock)
            )
            == []
        )
        lock_nv = json.dumps(
            {"default": {"foo": {"index": "pypi"}}, "develop": {}}
        )
        lock_nv_evil = lock_nv.replace("pypi", "evil")
        for left, right in (
            (lock_nv, lock_nv_evil),
            (lock_nv_evil, lock_nv),
        ):
            classes = self._classify(
                self._content_facts("Pipfile.lock", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes

    def test_round27_pnpm_snapshot_peer_identity_swap_fail_closed(self):
        def peer_lock(version, peer1, peer2, e1, e2):
            return (
                "lockfileVersion: '9.0'\n"
                "packages:\n"
                "  bar@1.0.0: {}\n"
                "  bar@2.0.0: {}\n"
                f"  foo@{version}({peer1}): {{}}\n"
                f"  foo@{version}({peer2}): {{}}\n"
                "snapshots:\n"
                "  bar@1.0.0: {}\n"
                "  bar@2.0.0: {}\n"
                f"  foo@{version}({peer1}):\n"
                "    dependencies:\n"
                f"      bar: {e1}\n"
                f"  foo@{version}({peer2}):\n"
                "    dependencies:\n"
                f"      bar: {e2}\n"
            )

        old = peer_lock("1.0.0", "a@1", "a@2", "1.0.0", "2.0.0")
        swapped = peer_lock("1.0.1", "a@1", "a@2", "2.0.0", "1.0.0")
        for left, right in ((old, swapped), (swapped, old)):
            assert "unclassified" in self._classify(
                self._content_facts("pnpm-lock.yaml", left, right)
            )
        same_edges = peer_lock("1.0.1", "a@1", "a@2", "1.0.0", "2.0.0")
        for left, right in ((old, same_edges), (same_edges, old)):
            assert (
                self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                == []
            )
        peer_only = peer_lock("1.0.0", "a@1", "a@3", "1.0.0", "2.0.0")
        for left, right in ((old, peer_only), (peer_only, old)):
            assert (
                self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                == []
            )
        peer_edge = peer_lock("1.0.0", "a@1", "a@3", "1.0.0", "1.0.0")
        assert "unclassified" in self._classify(
            self._content_facts("pnpm-lock.yaml", old, peer_edge)
        )

        def peer_lock_absent(version):
            return (
                "lockfileVersion: '9.0'\n"
                "packages:\n"
                f"  foo@{version}(a@1): {{}}\n"
                f"  foo@{version}(a@2): {{}}\n"
                "snapshots:\n"
                f"  foo@{version}(a@1): {{}}\n"
                f"  foo@{version}(a@2): {{}}\n"
            )

        assert (
            self._classify(
                self._content_facts(
                    "pnpm-lock.yaml",
                    peer_lock_absent("1.0.0"),
                    peer_lock_absent("1.0.1"),
                )
            )
            == []
        )

    def test_round27_link_portal_dependency_provenance(self):
        old_link = '{"dependencies":{"foo":"link:../good"}}'
        new_link = '{"dependencies":{"foo":"link:../evil"}}'
        portal = '{"dependencies":{"foo":"portal:../good"}}'
        portal_evil = '{"dependencies":{"foo":"portal:../evil"}}'
        file_spec = '{"dependencies":{"foo":"file:../good"}}'
        for left, right in (
            (old_link, new_link),
            (new_link, old_link),
            (portal, portal_evil),
            (portal_evil, portal),
            (old_link, file_spec),
            (file_spec, old_link),
            (portal, old_link),
            (old_link, portal),
        ):
            classes = self._classify(
                self._content_facts("package.json", left, right)
            )
            assert "major_updates" in classes, (left, right)
            assert "unclassified" not in classes, (left, right)
        for doc in (old_link, portal, file_spec):
            assert (
                self._classify(
                    self._content_facts("package.json", doc, doc)
                )
                == []
            )
        importer = (
            "lockfileVersion: '9.0'\n"
            "importers:\n"
            "  .:\n"
            "    dependencies:\n"
            "      foo:\n"
            "        specifier: link:../a\n"
            "        version: link:../a\n"
            "packages:\n"
            "  bar@1.0.0: {}\n"
        )
        importer_evil = importer.replace("link:../a", "link:../b")
        importer_file = importer.replace("link:../a", "file:../a")
        importer_portal = importer.replace("link:../a", "portal:../a")
        importer_portal_evil = importer.replace(
            "link:../a", "portal:../b"
        )
        for left, right in (
            (importer, importer_evil),
            (importer_evil, importer),
            (importer, importer_file),
            (importer_file, importer),
            (importer_portal, importer_portal_evil),
            (importer_portal_evil, importer_portal),
        ):
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", left, right)
            )
            assert "major_updates" in classes, (left, right)
            assert "unclassified" not in classes, (left, right)
        for doc in (importer, importer_portal):
            assert (
                self._classify(
                    self._content_facts("pnpm-lock.yaml", doc, doc)
                )
                == []
            )
        flat = "lockfileVersion: '5.4'\ndependencies:\n  foo: link:../good\n"
        flat_evil = flat.replace("good", "evil")
        flat_portal = (
            "lockfileVersion: '5.4'\ndependencies:\n  foo: portal:../good\n"
        )
        flat_portal_evil = flat_portal.replace("good", "evil")
        flat_file = (
            "lockfileVersion: '5.4'\ndependencies:\n  foo: file:../good\n"
        )
        for left, right in (
            (flat, flat_evil),
            (flat_evil, flat),
            (flat_portal, flat_portal_evil),
            (flat_portal_evil, flat_portal),
            (flat, flat_file),
            (flat_file, flat),
        ):
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", left, right)
            )
            assert "major_updates" in classes, (left, right)
            assert "unclassified" not in classes, (left, right)
        for doc in (flat, flat_portal, flat_file):
            assert (
                self._classify(
                    self._content_facts("pnpm-lock.yaml", doc, doc)
                )
                == []
            )

    def test_round27_npm_one_sided_dollar_override_no_false_major(self):
        base = '{"dependencies":{"foo":"^1.0.0"}}'
        shared = (
            '{"dependencies":{"foo":"^1.0.0"},"overrides":{"foo":"$foo"}}'
        )
        dot = (
            '{"dependencies":{"foo":"^1.0.0"},'
            '"overrides":{"foo":{".":"$foo"}}}'
        )
        for other in (shared, dot):
            for left, right in ((base, other), (other, base)):
                assert (
                    self._classify(
                        self._content_facts("package.json", left, right)
                    )
                    == []
                )
        ref_old = '{"overrides":{"foo":"$bar","bar":"1.0.0"}}'
        ref_new = '{"overrides":{"foo":"$baz","bar":"1.0.0"}}'
        assert (
            self._classify(
                self._content_facts("package.json", ref_old, ref_new)
            )
            == []
        )
        ver_old = '{"overrides":{"foo":"1.0.0"}}'
        ver_new = '{"overrides":{"foo":"2.0.0"}}'
        classes = self._classify(
            self._content_facts("package.json", ver_old, ver_new)
        )
        assert "major_updates" in classes
        alias_old = '{"overrides":{"foo":"npm:bar@1.0.0"}}'
        alias_new = '{"overrides":{"foo":"npm:baz@1.0.0"}}'
        classes = self._classify(
            self._content_facts("package.json", alias_old, alias_new)
        )
        assert "unclassified" in classes

    def test_round27_emptied_yarn_and_requirements_fail_closed(self):
        yarn = "foo@1.0.0:\n  version 1.0.0\n"
        for empty in ("", "# comment only\n"):
            for left, right in ((yarn, empty), (empty, yarn)):
                classes = self._classify(
                    self._content_facts("yarn.lock", left, right)
                )
                assert "unclassified" in classes, (left, right)
        assert (
            self._classify(self._content_facts("yarn.lock", yarn, yarn))
            == []
        )
        yarn_bump = "foo@2.0.0:\n  version 2.0.0\n"
        classes = self._classify(
            self._content_facts("yarn.lock", yarn, yarn_bump)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes
        req = "django==4.2\n"
        for empty in ("", "# comment only\n"):
            for left, right in ((req, empty), (empty, req)):
                classes = self._classify(
                    self._content_facts("requirements.txt", left, right)
                )
                assert "unclassified" in classes, (left, right)
        assert (
            self._classify(
                self._content_facts("requirements.txt", req, req)
            )
            == []
        )
        classes = self._classify(
            self._content_facts("requirements.txt", req, "django==5.0\n")
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes
        classes = self._classify(
            self._content_facts(
                "requirements.txt", req, "django==4.2.1\n"
            )
        )
        assert "unclassified" not in classes
        assert "major_updates" not in classes

    def test_round28_pnpm_protocol_dep_value_provenance(self):
        def importer(value):
            return (
                "lockfileVersion: '9.0'\nimporters:\n  .:\n"
                "    dependencies:\n      foo:\n"
                "        specifier: x\n"
                f"        version: {value}\n"
                "packages:\n  bar@1.0.0: {}\n"
            )

        def importer_scalar(value):
            return (
                "lockfileVersion: '9.0'\nimporters:\n  .:\n"
                "    dependencies:\n"
                f"      foo: {value}\n"
                "packages:\n  bar@1.0.0: {}\n"
            )

        def flat_scalar(value):
            return (
                "lockfileVersion: '5.4'\ndependencies:\n"
                f"  foo: {value}\n"
            )

        def flat_block(value):
            return (
                "lockfileVersion: '5.4'\ndependencies:\n  foo:\n"
                f"    version: {value}\n"
            )

        for make in (importer, importer_scalar, flat_scalar, flat_block):
            for old_value, new_value in (
                ("https://good/foo.tgz", "https://evil/foo.tgz"),
                (
                    "git+https://good/f.git#abc",
                    "git+https://evil/f.git#abc",
                ),
                (
                    "git+https://good/f.git#abc",
                    "git+https://good/f.git#def",
                ),
                ("file:../a", "file:../b"),
                ("workspace:*", "file:../evil"),
                ("github:good/foo", "github:evil/foo"),
            ):
                old = make(old_value)
                new = make(new_value)
                for left, right in ((old, new), (new, old)):
                    classes = self._classify(
                        self._content_facts("pnpm-lock.yaml", left, right)
                    )
                    assert "major_updates" in classes, (
                        make.__name__,
                        old_value,
                        new_value,
                    )
                    assert "unclassified" not in classes, (
                        make.__name__,
                        old_value,
                        new_value,
                    )
            doc = make("https://good/foo.tgz")
            assert (
                self._classify(
                    self._content_facts("pnpm-lock.yaml", doc, doc)
                )
                == []
            )

    def test_round28_npm_override_other_reference_resolution(self):
        base = '{"dependencies":{"foo":"^1.0.0","bar":"^2.0.0"}}'
        add_bar = (
            '{"dependencies":{"foo":"^1.0.0","bar":"^2.0.0"},'
            '"overrides":{"foo":"$bar"}}'
        )
        for left, right in ((base, add_bar), (add_bar, base)):
            classes = self._classify(
                self._content_facts("package.json", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        bar_old = (
            '{"dependencies":{"foo":"^1.0.0","bar":"^2.0.0",'
            '"baz":"^3.0.0"},"overrides":{"foo":"$bar"}}'
        )
        baz_new = bar_old.replace('"$bar"', '"$baz"')
        for left, right in ((bar_old, baz_new), (baz_new, bar_old)):
            classes = self._classify(
                self._content_facts("package.json", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        self_base = '{"dependencies":{"foo":"^1.0.0"}}'
        self_ref = (
            '{"dependencies":{"foo":"^1.0.0"},"overrides":{"foo":"$foo"}}'
        )
        dot_ref = (
            '{"dependencies":{"foo":"^1.0.0"},'
            '"overrides":{"foo":{".":"$foo"}}}'
        )
        for doc in (self_ref, dot_ref):
            for left, right in ((self_base, doc), (doc, self_base)):
                assert (
                    self._classify(
                        self._content_facts("package.json", left, right)
                    )
                    == []
                )
        ref_old = '{"overrides":{"foo":"$bar","bar":"1.0.0"}}'
        ref_new = '{"overrides":{"foo":"$baz","bar":"1.0.0"}}'
        assert (
            self._classify(
                self._content_facts("package.json", ref_old, ref_new)
            )
            == []
        )
        missing = (
            '{"dependencies":{"foo":"^1.0.0"},'
            '"overrides":{"foo":"$missing"}}'
        )
        classes = self._classify(
            self._content_facts("package.json", self_base, missing)
        )
        assert "major_updates" in classes

    def test_round28_versioned_alias_repoint_with_shared_dependency(self):
        old = '{"dependencies":{"flask":"1.0.0","foo":"npm:bar@1.0.0"}}'
        new = '{"dependencies":{"flask":"1.0.0","foo":"npm:baz@1.0.0"}}'
        for left, right in ((old, new), (new, old)):
            assert "unclassified" in self._classify(
                self._content_facts("package.json", left, right)
            )
        single_old = '{"dependencies":{"foo":"npm:bar@1.0.0"}}'
        single_new = '{"dependencies":{"foo":"npm:baz@1.0.0"}}'
        assert "unclassified" in self._classify(
            self._content_facts("package.json", single_old, single_new)
        )
        bump = old.replace('"flask":"1.0.0"', '"flask":"1.0.1"')
        assert (
            self._classify(self._content_facts("package.json", old, bump))
            == []
        )
        alias_bump = old.replace("npm:bar@1.0.0", "npm:bar@1.0.1")
        assert (
            self._classify(
                self._content_facts("package.json", old, alias_bump)
            )
            == []
        )
        r18_old = '{"dependencies":{"serde":"^1.0.0","tokio":"^1.0.0"}}'
        r18_new = (
            '{"dependencies":{"serde_new":"npm:serde@^1.0.0",'
            '"tokio":"^1.0.0"}}'
        )
        assert (
            self._classify(
                self._content_facts("package.json", r18_old, r18_new)
            )
            == []
        )

    def test_round28_pnpm_same_identity_multi_version_edge_swap(self):
        def lock(keys, edges):
            k1, k2 = keys
            return (
                "lockfileVersion: '9.0'\npackages:\n"
                "  bar@1.0.0: {}\n  bar@2.0.0: {}\n"
                f"  {k1}: {{}}\n  {k2}: {{}}\n"
                "snapshots:\n  bar@1.0.0: {}\n  bar@2.0.0: {}\n"
                f"  {k1}:\n    dependencies:\n      bar: {edges[0]}\n"
                f"  {k2}:\n    dependencies:\n      bar: {edges[1]}\n"
            )

        for old_keys, new_keys in (
            (
                ("foo@1.0.0(a@1)", "foo@1.1.0(a@1)"),
                ("foo@1.0.1(a@1)", "foo@1.1.1(a@1)"),
            ),
            (
                ("foo@1.0.0", "foo@2.0.0"),
                ("foo@1.0.1", "foo@2.0.1"),
            ),
        ):
            old = lock(old_keys, ("1.0.0", "2.0.0"))
            swapped = lock(new_keys, ("2.0.0", "1.0.0"))
            same = lock(new_keys, ("1.0.0", "2.0.0"))
            for left, right in ((old, swapped), (swapped, old)):
                assert "unclassified" in self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
            for left, right in ((old, same), (same, old)):
                assert (
                    self._classify(
                        self._content_facts("pnpm-lock.yaml", left, right)
                    )
                    == []
                )

    def test_round28_pnpm_slash_form_protocol_keys(self):
        for key, expected in (
            ("/foo/link:../foo", ("foo", None, True, False)),
            ("/foo/file:../bar.tgz", ("foo", None, True, False)),
        ):
            assert auto_mode._pnpm_package_header(key) == expected, key
            at_form = key.lstrip("/").replace("/", "@", 1)
            assert (
                auto_mode._pnpm_package_header(at_form) == expected
            ), at_form
        assert auto_mode._pnpm_package_header(
            "/github.com/user/repo/abc123"
        ) == ("github.com/user/repo", None, True, False)
        for key in (
            "/foo/1.0.0/extra",
            "/foo/abc",
            "/foo/abc/1.0.0",
            "/foo bar/1.0.0",
        ):
            assert auto_mode._pnpm_package_header(key)[3] is True, key
        for key in ("/foo/link:../foo", "/foo/file:../bar.tgz"):
            lock = (
                "lockfileVersion: '5.4'\npackages:\n"
                f"  {key}: {{}}\n"
            )
            pairs, bad = auto_mode._parse_pnpm_content(lock)
            assert bad is False, key
            assert pairs == {"foo": [None]}, key
            assert (
                self._classify(
                    self._content_facts("pnpm-lock.yaml", lock, lock)
                )
                == []
            )
        host_lock = (
            "lockfileVersion: '5.4'\npackages:\n"
            "  /github.com/user/repo/abc123:\n"
            "    resolution: {integrity: old}\n"
            "  /other/1.0.0:\n    version: 1.0.0\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(host_lock)
        assert bad is False
        assert pairs["github.com/user/repo"] == [None]
        assert (
            self._classify(
                self._content_facts("pnpm-lock.yaml", host_lock, host_lock)
            )
            == []
        )
        host_new = host_lock.replace("abc123", "def456")
        for left, right in ((host_lock, host_new), (host_new, host_lock)):
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        old = (
            "lockfileVersion: '5.4'\npackages:\n"
            "  /foo/link:../a: {}\n"
            "  /other/1.0.0:\n    version: 1.0.0\n"
        )
        new = old.replace("link:../a", "link:../b")
        for left, right in ((old, new), (new, old)):
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes

    def test_round28_nested_pyproject_uv_poetry_sources_and_index(self):
        uv_old = (
            '[project]\nname="x"\ndependencies=["django"]\n'
            '[tool.uv]\noverride-dependencies=["django>=1.0"]\n'
        )
        uv_new = uv_old.replace(">=1.0", ">=2.0")
        classes = self._classify(
            self._content_facts("app/pyproject.toml", uv_old, uv_new)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes
        assert (
            self._classify(
                self._content_facts("app/pyproject.toml", uv_old, uv_old)
            )
            == []
        )
        con_old = (
            '[project]\nname="x"\ndependencies=["flask"]\n'
            '[tool.uv]\nconstraint-dependencies=["flask<2"]\n'
        )
        con_new = con_old.replace("<2", "<3")
        classes = self._classify(
            self._content_facts("app/pyproject.toml", con_old, con_new)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes
        po_old = (
            '[project]\nname="x"\ndependencies=["django>=1.0"]\n'
            '[[tool.poetry.source]]\nname="pypi"\n'
            'url="https://good.example/simple"\npriority="primary"\n'
        )
        po_new = po_old.replace("good.example", "evil.example")
        po_priority = po_old.replace(
            'priority="primary"', 'priority="supplemental"'
        )
        for left, right in ((po_old, po_new), (po_new, po_old)):
            classes = self._classify(
                self._content_facts("app/pyproject.toml", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        assert (
            self._classify(
                self._content_facts("app/pyproject.toml", po_old, po_old)
            )
            == []
        )
        for left, right in ((po_old, po_priority), (po_priority, po_old)):
            classes = self._classify(
                self._content_facts("app/pyproject.toml", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        uvi_old = (
            '[project]\nname="x"\ndependencies=["django>=1.0"]\n'
            '[[tool.uv.index]]\nname="pypi"\n'
            'url="https://good.example/simple"\n'
        )
        uvi_new = uvi_old.replace("good.example", "evil.example")
        for left, right in ((uvi_old, uvi_new), (uvi_new, uvi_old)):
            classes = self._classify(
                self._content_facts("app/pyproject.toml", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        assert (
            self._classify(
                self._content_facts("app/pyproject.toml", uvi_old, uvi_old)
            )
            == []
        )
        only_source = (
            '[[tool.poetry.source]]\nname="pypi"\n'
            'url="https://good.example/simple"\n'
        )
        only_evil = only_source.replace("good.example", "evil.example")
        classes = self._classify(
            self._content_facts("app/pyproject.toml", only_source, only_evil)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes

    def test_round28_alias_source_recording_and_normalization_pinned(self):
        versioned = '{"dependencies":{"bar":"npm:bar@1.0.0"}}'
        pairs, bad = auto_mode._parse_npm_content(versioned)
        assert bad is False
        assert pairs.provenance["bar"]["1.0.0"] == ["npm:bar"]
        versionless = '{"dependencies":{"foo":"npm:bar"}}'
        pairs, bad = auto_mode._parse_npm_content(versionless)
        assert bad is False
        assert pairs.provenance["bar"][None] == ["npm:bar"]
        plain = '{"dependencies":{"bar":"1.0.0"}}'
        for left, right in ((versioned, plain), (plain, versioned)):
            assert (
                self._classify(
                    self._content_facts("package.json", left, right)
                )
                == []
            )


    def test_round29_pnpm_peer_suffix_underscore_protocol_sources(self):
        def lock(key):
            return f"lockfileVersion: '5.4'\npackages:\n  {key}: {{}}\n"

        for old_key, new_key in (
            ("/foo/link:../a", "/foo/link:../a_evil"),
            ("/foo/link:../a_b", "/foo/link:../a_c"),
            ("/foo/file:../pkg_a.tgz", "/foo/file:../pkg_b.tgz"),
            ("/foo/https://good/a_b.tgz", "/foo/https://good/a_c.tgz"),
            ("/foo/https://good_x/a.tgz", "/foo/https://good_y/a.tgz"),
            (
                "/foo/git+https://github.com/user/my_repo.git#main",
                "/foo/git+https://github.com/user/my_repo.git#my_other",
            ),
            (
                "/foo/git+https://github.com/user/repo.git#v1_beta",
                "/foo/git+https://github.com/user/repo.git#v1_alpha",
            ),
            (
                "/foo/git+https://github.com/user/repo.git#my_branch",
                "/foo/git+https://github.com/user/repo.git#my_other",
            ),
            ("/github.com/user/repo/abc", "/github.com/user/repo/abc_evil"),
            ("/@scope/foo/link:../a_b", "/@scope/foo/link:../a_c"),
        ):
            old, new = lock(old_key), lock(new_key)
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                assert "major_updates" in classes, (old_key, new_key, classes)
                assert "unclassified" not in classes, (
                    old_key,
                    new_key,
                    classes,
                )
            assert (
                self._classify(
                    self._content_facts("pnpm-lock.yaml", old, old)
                )
                == []
            )
        for old_key, new_key in (
            ("foo@link:../a", "foo@link:../a_evil"),
            ("foo@link:../a_b", "foo@link:../a_c"),
            ("foo@https://good/a_b.tgz", "foo@https://good/a_c.tgz"),
            (
                "foo@git+https://github.com/user/my_repo.git#main",
                "foo@git+https://github.com/user/my_repo.git#my_other",
            ),
        ):
            old, new = lock(old_key), lock(new_key)
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                assert "major_updates" in classes, (old_key, new_key, classes)
                assert "unclassified" not in classes, (
                    old_key,
                    new_key,
                    classes,
                )
        host = (
            "lockfileVersion: '5.4'\npackages:\n"
            "  /github.com/user/my_repo/abc123:\n"
            "    resolution: {integrity: old}\n"
            "  /other/1.0.0:\n    version: 1.0.0\n"
        )
        pairs, bad = auto_mode._parse_pnpm_content(host)
        assert bad is False
        assert pairs["github.com/user/my_repo"] == [None]
        assert (
            self._classify(self._content_facts("pnpm-lock.yaml", host, host))
            == []
        )
        host_new = host.replace("abc123", "def456")
        for left, right in ((host, host_new), (host_new, host)):
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        assert auto_mode._pnpm_package_header(
            "/foo/1.2.3_peer@2.0.0"
        ) == ("foo", "1.2.3", True, False)
        assert (
            auto_mode._pnpm_strip_peer_suffix("link:../a_b")
            == "link:../a_b"
        )

    def test_round29_scoped_slash_form_protocol_keys(self):
        for key, at_form in (
            ("/@scope/foo/link:../foo", "@scope/foo@link:../foo"),
            ("/@scope/foo/file:../bar.tgz", "@scope/foo@file:../bar.tgz"),
        ):
            expected = ("@scope/foo", None, True, False)
            assert auto_mode._pnpm_package_header(key) == expected
            assert auto_mode._pnpm_package_header(key) == (
                auto_mode._pnpm_package_header(at_form)
            )
            lock = (
                "lockfileVersion: '5.4'\npackages:\n"
                f"  {key}: {{}}\n"
            )
            pairs, bad = auto_mode._parse_pnpm_content(lock)
            assert bad is False
            assert pairs == {"@scope/foo": [None]}
            assert (
                self._classify(
                    self._content_facts("pnpm-lock.yaml", lock, lock)
                )
                == []
            )
        old = (
            "lockfileVersion: '5.4'\npackages:\n"
            "  /@scope/foo/link:../a: {}\n"
            "  /other/1.0.0:\n    version: 1.0.0\n"
        )
        new = old.replace("link:../a", "link:../b")
        for left, right in ((old, new), (new, old)):
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes

    def test_round29_override_alias_key_and_versionless_refs(self):
        base = (
            '{"dependencies":{"foo":"npm:bar@1.0.0","baz":"^2.0.0"}}'
        )
        ref = (
            '{"dependencies":{"foo":"npm:bar@1.0.0","baz":"^2.0.0"},'
            '"overrides":{"foo":"$baz"}}'
        )
        dot_ref = (
            '{"dependencies":{"foo":"npm:bar@1.0.0","baz":"^2.0.0"},'
            '"overrides":{"foo":{".":"$baz"}}}'
        )
        control = (
            '{"dependencies":{"foo":"npm:bar@1.0.0","baz":"^2.0.0"},'
            '"overrides":{"bar":"$baz"}}'
        )
        for doc in (ref, dot_ref):
            for left, right in ((base, doc), (doc, base)):
                classes = self._classify(
                    self._content_facts("package.json", left, right)
                )
                assert "major_updates" in classes, (doc, classes)
                assert "unclassified" not in classes, (doc, classes)
        for left, right in ((base, control), (control, base)):
            classes = self._classify(
                self._content_facts("package.json", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        assert (
            self._classify(
                self._content_facts("package.json", ref, ref)
            )
            == []
        )
        plain_base = '{"dependencies":{"foo":"file:../a.tgz"}}'
        for doc in (
            '{"dependencies":{"foo":"file:../a.tgz"},'
            '"overrides":{"foo":"$foo"}}',
            '{"dependencies":{"foo":"file:../a.tgz"},'
            '"overrides":{"foo":{".":"$foo"}}}',
        ):
            for left, right in ((plain_base, doc), (doc, plain_base)):
                assert (
                    self._classify(
                        self._content_facts("package.json", left, right)
                    )
                    == []
                )
        alias_self = (
            '{"dependencies":{"foo":"npm:bar@1.0.0"},'
            '"overrides":{"foo":"$foo"}}'
        )
        alias_base = '{"dependencies":{"foo":"npm:bar@1.0.0"}}'
        for left, right in (
            (alias_base, alias_self),
            (alias_self, alias_base),
        ):
            assert (
                self._classify(
                    self._content_facts("package.json", left, right)
                )
                == []
            )
        vless_base = (
            '{"dependencies":{"foo":"file:../a.tgz",'
            '"bar":"file:../b.tgz"}}'
        )
        vless_ref = (
            '{"dependencies":{"foo":"file:../a.tgz",'
            '"bar":"file:../b.tgz"},"overrides":{"foo":"$bar"}}'
        )
        for left, right in (
            (vless_base, vless_ref),
            (vless_ref, vless_base),
        ):
            classes = self._classify(
                self._content_facts("package.json", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        ver_base = (
            '{"dependencies":{"foo":"file:../a.tgz","bar":"^2.0.0"}}'
        )
        ver_ref = (
            '{"dependencies":{"foo":"file:../a.tgz","bar":"^2.0.0"},'
            '"overrides":{"foo":"$bar"}}'
        )
        for left, right in ((ver_base, ver_ref), (ver_ref, ver_base)):
            classes = self._classify(
                self._content_facts("package.json", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        ref_minor_old = (
            '{"dependencies":{"foo":"file:../a.tgz","bar":"^2.0.0"},'
            '"overrides":{"foo":"$bar"}}'
        )
        ref_minor_new = ref_minor_old.replace("^2.0.0", "^2.1.0")
        for left, right in (
            (ref_minor_old, ref_minor_new),
            (ref_minor_new, ref_minor_old),
        ):
            assert (
                self._classify(
                    self._content_facts("package.json", left, right)
                )
                == []
            )
        same_src_base = (
            '{"dependencies":{"foo":"file:../b.tgz",'
            '"bar":"file:../b.tgz"}}'
        )
        same_src_ref = (
            '{"dependencies":{"foo":"file:../b.tgz",'
            '"bar":"file:../b.tgz"},"overrides":{"foo":"$bar"}}'
        )
        for left, right in (
            (same_src_base, same_src_ref),
            (same_src_ref, same_src_base),
        ):
            assert (
                self._classify(
                    self._content_facts("package.json", left, right)
                )
                == []
            )
        ref_old = '{"overrides":{"foo":"$bar","bar":"1.0.0"}}'
        ref_new = '{"overrides":{"foo":"$baz","bar":"1.0.0"}}'
        assert (
            self._classify(
                self._content_facts("package.json", ref_old, ref_new)
            )
            == []
        )

    def test_round29_override_declared_target_identity(self):
        base = '{"dependencies":{"foo":"1.0.0"}}'
        alias = (
            '{"dependencies":{"foo":"1.0.0"},'
            '"overrides":{"foo":"npm:bar@1.0.0"}}'
        )
        alias_other = (
            '{"dependencies":{"foo":"1.0.0"},'
            '"overrides":{"foo":"npm:baz@1.0.0"}}'
        )
        alias_major = (
            '{"dependencies":{"foo":"1.0.0"},'
            '"overrides":{"foo":"npm:bar@2.0.0"}}'
        )
        for left, right in (
            (base, alias),
            (alias, base),
            (alias, alias_other),
            (alias_other, alias),
            (base, alias_major),
            (alias_major, base),
        ):
            classes = self._classify(
                self._content_facts("package.json", left, right)
            )
            assert "unclassified" in classes, (left, right, classes)
        alias_dep = '{"dependencies":{"foo":"npm:bar@1.0.0"}}'
        alias_dep_switch = (
            '{"dependencies":{"foo":"npm:bar@1.0.0"},'
            '"overrides":{"foo":"npm:baz@1.0.0"}}'
        )
        for left, right in (
            (alias_dep, alias_dep_switch),
            (alias_dep_switch, alias_dep),
        ):
            classes = self._classify(
                self._content_facts("package.json", left, right)
            )
            assert "unclassified" in classes
        ordinary_old = (
            '{"dependencies":{"foo":"1.0.0"},'
            '"overrides":{"foo":"2.0.0"}}'
        )
        ordinary_new = ordinary_old.replace('"2.0.0"', '"3.0.0"')
        classes = self._classify(
            self._content_facts("package.json", ordinary_old, ordinary_new)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes
        alias_bump = alias.replace("npm:bar@1.0.0", "npm:bar@2.0.0")
        classes = self._classify(
            self._content_facts("package.json", alias, alias_bump)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes
        assert (
            self._classify(
                self._content_facts("package.json", alias, alias)
            )
            == []
        )
        alias_declared_base = (
            '{"dependencies":{"foo":"npm:bar@1.0.0","baz":"^2.0.0"}}'
        )
        nondollar_override = (
            '{"dependencies":{"foo":"npm:bar@1.0.0","baz":"^2.0.0"},'
            '"overrides":{"foo":"npm:baz@2.0.0"}}'
        )
        for left, right in (
            (alias_declared_base, nondollar_override),
            (nondollar_override, alias_declared_base),
        ):
            classes = self._classify(
                self._content_facts("package.json", left, right)
            )
            assert "unclassified" in classes

    def test_round29_peer_suffix_change_edge_swap_by_base_name(self):
        def lock(keys, edges):
            k1, k2 = keys
            if edges is None:
                sn = (
                    "snapshots:\n  bar@1.0.0: {}\n  bar@2.0.0: {}\n"
                    f"  {k1}: {{}}\n  {k2}: {{}}\n"
                )
            else:
                sn = (
                    "snapshots:\n  bar@1.0.0: {}\n  bar@2.0.0: {}\n"
                    f"  {k1}:\n    dependencies:\n      bar: {edges[0]}\n"
                    f"  {k2}:\n    dependencies:\n      bar: {edges[1]}\n"
                )
            return (
                "lockfileVersion: '9.0'\npackages:\n"
                "  bar@1.0.0: {}\n  bar@2.0.0: {}\n"
                f"  {k1}: {{}}\n  {k2}: {{}}\n" + sn
            )

        old = lock(
            ("foo@1.0.0(a@1)", "foo@1.1.0(a@1)"), ("1.0.0", "2.0.0")
        )
        swapped = lock(
            ("foo@1.0.0(b@1)", "foo@1.1.0(b@1)"), ("2.0.0", "1.0.0")
        )
        bumped = lock(
            ("foo@1.0.1(b@1)", "foo@1.1.1(b@1)"), ("2.0.0", "1.0.0")
        )
        for variant in (swapped, bumped):
            for left, right in ((old, variant), (variant, old)):
                classes = self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                assert "unclassified" in classes, (left, right, classes)
        same = lock(
            ("foo@1.0.0(b@1)", "foo@1.1.0(b@1)"), ("1.0.0", "2.0.0")
        )
        for left, right in ((old, same), (same, old)):
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        peer_old = lock(
            ("foo@1.0.0(a@1)", "foo@1.0.0(a@2)"), ("1.0.0", "2.0.0")
        )
        peer_new = lock(
            ("foo@1.0.0(a@1)", "foo@1.0.0(a@3)"), ("1.0.0", "2.0.0")
        )
        for left, right in ((peer_old, peer_new), (peer_new, peer_old)):
            assert (
                self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                == []
            )
        absent_old = lock(
            ("foo@1.0.0(a@1)", "foo@1.1.0(a@1)"), None
        )
        absent_new = lock(
            ("foo@1.0.1(b@1)", "foo@1.1.1(b@1)"), None
        )
        for left, right in (
            (absent_old, absent_new),
            (absent_new, absent_old),
        ):
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        union_new = lock(
            ("foo@1.0.0(b@1)", "foo@1.1.0(b@1)"), ("2.0.0", "2.0.0")
        )
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", old, union_new)
        )
        assert "unclassified" in classes

    def test_round29_edge_snapshot_version_sort_order(self):
        def lock(keys, edges):
            k1, k2 = keys
            return (
                "lockfileVersion: '9.0'\npackages:\n"
                "  bar@1.0.0: {}\n  bar@2.0.0: {}\n"
                f"  {k1}: {{}}\n  {k2}: {{}}\n"
                "snapshots:\n  bar@1.0.0: {}\n  bar@2.0.0: {}\n"
                f"  {k1}:\n    dependencies:\n      bar: {edges[0]}\n"
                f"  {k2}:\n    dependencies:\n      bar: {edges[1]}\n"
            )

        old = lock(("foo@2.0.0", "foo@10.0.0"), ("1.0.0", "2.0.0"))
        new = lock(("foo@1.0.0", "foo@12.0.0"), ("2.0.0", "1.0.0"))
        for left, right in ((old, new), (new, old)):
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", left, right)
            )
            assert "unclassified" in classes, (left, right, classes)

    def test_round29_jsr_protocol_provenance(self):
        def importer(value):
            return (
                "lockfileVersion: '9.0'\nimporters:\n  .:\n"
                "    dependencies:\n      foo:\n"
                "        specifier: x\n"
                f"        version: {value}\n"
                "packages:\n  bar@1.0.0: {}\n"
            )

        def flat_scalar(value):
            return f"lockfileVersion: '5.4'\ndependencies:\n  foo: {value}\n"

        for make in (importer, flat_scalar):
            old = make("jsr:@good/pkg@1.0.0")
            new = make("jsr:@evil/pkg@1.0.0")
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                assert "major_updates" in classes
                assert "unclassified" not in classes
            assert (
                self._classify(
                    self._content_facts("pnpm-lock.yaml", old, old)
                )
                == []
            )
            assert (
                self._classify(
                    self._content_facts(
                        "pnpm-lock.yaml",
                        make("1.0.0"),
                        make("1.0.1"),
                    )
                )
                == []
            )
        pkg_old = '{"dependencies":{"foo":"jsr:@good/pkg@1.0.0"}}'
        pkg_new = '{"dependencies":{"foo":"jsr:@evil/pkg@1.0.0"}}'
        for left, right in ((pkg_old, pkg_new), (pkg_new, pkg_old)):
            classes = self._classify(
                self._content_facts("package.json", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        assert auto_mode._pnpm_package_header(
            "foo@jsr:@good/pkg@1.0.0"
        ) == ("foo", None, True, False)

    def test_round30_manifest_protocol_provenance_workspace_catalog(self):
        def pkg(spec):
            return (
                json.dumps(
                    {
                        "name": "pkg",
                        "version": "1.0.0",
                        "dependencies": {"foo": spec},
                    },
                    indent=2,
                )
                + "\n"
            )

        pairs = (
            ("workspace:*", "^9.0.0"),
            ("catalog:default", "^9.0.0"),
            ("workspace:*", "workspace:../b"),
            ("catalog:", "catalog:other"),
            ("workspace:*", "catalog:default"),
        )
        for left_spec, right_spec in pairs:
            for old_spec, new_spec in (
                (left_spec, right_spec),
                (right_spec, left_spec),
            ):
                classes = self._classify(
                    self._content_facts(
                        "package.json", pkg(old_spec), pkg(new_spec)
                    )
                )
                assert "major_updates" in classes, (
                    old_spec,
                    new_spec,
                    classes,
                )
                assert "unclassified" not in classes, (
                    old_spec,
                    new_spec,
                    classes,
                )
        for spec in (
            "workspace:*",
            "catalog:default",
            "workspace:../a",
            "catalog:other",
        ):
            assert (
                self._classify(
                    self._content_facts("package.json", pkg(spec), pkg(spec))
                )
                == []
            )

    def test_round30_pnpm_catalogs_compared(self):
        def lock(value):
            return (
                "lockfileVersion: '9.0'\n"
                "catalogs:\n"
                "  default:\n"
                f"    foo: {value}\n"
            )

        pairs, bad = auto_mode._parse_pnpm_content(lock("1.0.0"))
        assert bad is False
        assert pairs["foo"] == ["1.0.0"]
        for old_value, new_value in (
            ("1.0.0", "2.0.0"),
            ("2.0.0", "3.0.0"),
        ):
            classes = self._classify(
                self._content_facts(
                    "pnpm-lock.yaml", lock(old_value), lock(new_value)
                )
            )
            assert "major_updates" in classes, (old_value, new_value, classes)
            assert "unclassified" not in classes, (
                old_value,
                new_value,
                classes,
            )
        for left_value, right_value in (
            ("1.0.0", "1.0.0"),
            ("1.0.0", "1.1.0"),
            ("1.1.0", "1.0.0"),
        ):
            assert (
                self._classify(
                    self._content_facts(
                        "pnpm-lock.yaml",
                        lock(left_value),
                        lock(right_value),
                    )
                )
                == []
            )
        for malformed in (
            "lockfileVersion: '9.0'\n"
            "catalogs: {default: {foo: 1.0.0}}\n",
            "lockfileVersion: '9.0'\n"
            "catalogs:\n  default:\n    foo:\n      inner: 1.0.0\n",
            "lockfileVersion: '9.0'\n"
            "catalogs:\n  default:\n    foo: [1.0.0]\n",
            "lockfileVersion: '9.0'\ncatalogs:\n  foo: 1.0.0\n",
        ):
            _, bad = auto_mode._parse_pnpm_content(malformed)
            assert bad is True, malformed

    def test_round30_cargo_inline_path_and_registry_sources(self):
        def cargo(dep):
            return f"[dependencies]\n{dep}\n"

        for old_line, new_line in (
            ('foo = { path = "../a" }', 'foo = { path = "../b" }'),
            (
                'foo = { version = "1.0", registry = "a" }',
                'foo = { version = "1.0", registry = "b" }',
            ),
        ):
            for left, right in (
                (old_line, new_line),
                (new_line, old_line),
            ):
                classes = self._classify(
                    self._content_facts(
                        "Cargo.toml", cargo(left), cargo(right)
                    )
                )
                assert "major_updates" in classes, (left, right, classes)
                assert "unclassified" not in classes, (left, right, classes)
            assert (
                self._classify(
                    self._content_facts(
                        "Cargo.toml", cargo(old_line), cargo(old_line)
                    )
                )
                == []
            )
        source, bad = auto_mode._inline_dep_source({"path": "../a"})
        assert bad is False and "path" in source
        source, bad = auto_mode._inline_dep_source(
            {"version": "1.0", "registry": "a"}
        )
        assert bad is False and "registry" in source
        _, bad = auto_mode._parse_cargo_content(
            '[dependencies]\nfoo = { path = "" }\n'
        )
        assert bad is True

    def test_round30_bundle_dependencies_type_check(self):
        base = '{"dependencies":{"foo":"^1.0.0"}}'
        for field in ("bundleDependencies", "bundledDependencies"):
            for value in ("1", "0", "1.0", "0.0"):
                content = (
                    '{"dependencies":{"foo":"^1.0.0"},"%s":%s}'
                    % (field, value)
                )
                _, bad = auto_mode._parse_npm_content(content)
                assert bad is True, (field, value)
                classes = self._classify(
                    self._content_facts("package.json", base, content)
                )
                assert "unclassified" in classes, (field, value)
            for value in ("true", "false", "null"):
                content = (
                    '{"dependencies":{"foo":"^1.0.0"},"%s":%s}'
                    % (field, value)
                )
                _, bad = auto_mode._parse_npm_content(content)
                assert bad is False, (field, value)
            _, bad = auto_mode._parse_npm_content(
                '{"dependencies":{"foo":"^1.0.0"},"%s":["foo"]}' % field
            )
            assert bad is False
            _, bad = auto_mode._parse_npm_content(
                '{"dependencies":{"foo":"^1.0.0"},"%s":["foo", 1]}' % field
            )
            assert bad is True

    def test_round30_pnpm_importer_flow_specifiers_rejected(self):
        def lock(spec_lines):
            return (
                "lockfileVersion: '9.0'\n"
                "importers:\n  .:\n"
                + spec_lines
                + "    dependencies:\n"
                "      other:\n"
                "        specifier: ^1.0.0\n"
                "        version: 1.0.0\n"
                "packages:\n"
                "  other@1.0.0:\n"
                "    resolution: {integrity: sha512-x}\n"
            )

        base = lock("")
        flow = lock("    specifiers: {foo: ^2.0.0}\n")
        for malformed in (
            flow,
            lock("    specifiers: [foo]\n"),
        ):
            _, bad = auto_mode._parse_pnpm_content(malformed)
            assert bad is True, malformed
        for left, right in ((base, flow), (flow, base)):
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", left, right)
            )
            assert "unclassified" in classes
        empty_flow = lock("    specifiers: {}\n")
        pairs, bad = auto_mode._parse_pnpm_content(empty_flow)
        assert bad is False
        assert "foo" not in pairs
        assert (
            self._classify(
                self._content_facts(
                    "pnpm-lock.yaml", empty_flow, empty_flow
                )
            )
            == []
        )
        block = lock("    specifiers:\n      foo: ^1.0.0\n")
        pairs, bad = auto_mode._parse_pnpm_content(block)
        assert bad is False
        assert "foo" not in pairs

    def test_round30_pnpm_protocol_git_host_header_peer_suffixes(self):
        def lock(key):
            return f"lockfileVersion: '5.4'\npackages:\n  {key}: {{}}\n"

        for old_key, new_key in (
            ("foo@link:../a(react@18)", "foo@link:../a(react@19)"),
            ("foo@link:../a_react@18", "foo@link:../a_react@19"),
            (
                "foo@git+https://good/f.git#main(react@18)",
                "foo@git+https://good/f.git#main(react@19)",
            ),
            (
                "foo@https://good/a.tgz(react@18)",
                "foo@https://good/a.tgz(react@19)",
            ),
            (
                "foo@https://good/a.tgz_react@18",
                "foo@https://good/a.tgz_react@19",
            ),
            (
                "/foo/link:../a(react@18)",
                "/foo/link:../a(react@19)",
            ),
            (
                "/foo/link:../a_react@18",
                "/foo/link:../a_react@19",
            ),
            (
                "/@scope/foo/link:../a(react@18)",
                "/@scope/foo/link:../a(react@19)",
            ),
            (
                "/@scope/foo/link:../a_react@18",
                "/@scope/foo/link:../a_react@19",
            ),
            (
                "@scope/foo@link:../a(react@18)",
                "@scope/foo@link:../a(react@19)",
            ),
            (
                "/github.com/user/repo/abc(react@18)",
                "/github.com/user/repo/abc(react@19)",
            ),
            (
                "/github.com/user/repo/abc_react@18",
                "/github.com/user/repo/abc_react@19",
            ),
        ):
            old, new = lock(old_key), lock(new_key)
            for left, right in ((old, new), (new, old)):
                assert (
                    self._classify(
                        self._content_facts(
                            "pnpm-lock.yaml", left, right
                        )
                    )
                    == []
                )
            assert (
                self._classify(
                    self._content_facts("pnpm-lock.yaml", old, old)
                )
                == []
            )
            assert auto_mode._pnpm_package_header(old_key)[3] is False
            assert auto_mode._pnpm_package_header(new_key)[3] is False
        for old_key, new_key in (
            ("/foo/link:../a", "/foo/link:../a_evil"),
            ("/foo/link:../a_b", "/foo/link:../a_c"),
            ("foo@link:../a_b", "foo@link:../a_c"),
            (
                "/foo/https://good/a_b.tgz",
                "/foo/https://good/a_c.tgz",
            ),
            (
                "/foo/https://good_x/a.tgz",
                "/foo/https://good_y/a.tgz",
            ),
            (
                "/foo/git+https://good/my_repo.git#main",
                "/foo/git+https://good/my_other.git#main",
            ),
            (
                "foo@git+https://github.com/user/my_repo.git#main",
                "foo@git+https://github.com/user/my_repo.git#my_other",
            ),
            (
                "/github.com/user/repo/abc",
                "/github.com/user/repo/abc_evil",
            ),
            (
                "/@scope/foo/link:../a_b",
                "/@scope/foo/link:../a_c",
            ),
            (
                "foo@git+https://good/f.git#main_react@18",
                "foo@git+https://good/f.git#main_react@19",
            ),
        ):
            old, new = lock(old_key), lock(new_key)
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    self._content_facts(
                        "pnpm-lock.yaml", left, right
                    )
                )
                assert "major_updates" in classes, (
                    old_key,
                    new_key,
                    classes,
                )
                assert "unclassified" not in classes, (
                    old_key,
                    new_key,
                    classes,
                )

    def test_round30_override_keyed_by_alias_target_name(self):
        base = '{"dependencies":{"foo":"npm:bar@1.0.0"}}'
        for target_spec in ("npm:baz@1.0.0", "npm:baz@2.0.0"):
            override = (
                '{"dependencies":{"foo":"npm:bar@1.0.0"},'
                '"overrides":{"bar":"%s"}}' % target_spec
            )
            for left, right in ((base, override), (override, base)):
                classes = self._classify(
                    self._content_facts("package.json", left, right)
                )
                assert "unclassified" in classes, (
                    target_spec,
                    classes,
                )
        multi_base = (
            '{"dependencies":{"foo":"npm:bar@1.0.0",'
            '"qux":"npm:bar@1.0.0"}}'
        )
        multi_override = (
            '{"dependencies":{"foo":"npm:bar@1.0.0",'
            '"qux":"npm:bar@1.0.0"},'
            '"overrides":{"bar":"npm:baz@2.0.0"}}'
        )
        for left, right in (
            (multi_base, multi_override),
            (multi_override, multi_base),
        ):
            classes = self._classify(
                self._content_facts("package.json", left, right)
            )
            assert "unclassified" in classes
        pnpm_override = (
            '{"dependencies":{"foo":"npm:bar@1.0.0"},'
            '"pnpm":{"overrides":{"bar":"npm:baz@2.0.0"}}}'
        )
        for left, right in (
            (base, pnpm_override),
            (pnpm_override, base),
        ):
            classes = self._classify(
                self._content_facts("package.json", left, right)
            )
            assert "unclassified" in classes
        same = (
            '{"dependencies":{"foo":"npm:bar@1.0.0"},'
            '"overrides":{"bar":"npm:bar@1.0.0"}}'
        )
        for left, right in ((base, same), (same, base)):
            assert (
                self._classify(
                    self._content_facts("package.json", left, right)
                )
                == []
            )

    def test_round30_rename_repoint_alias_declared_targets(self):
        base = (
            '{"dependencies":{"flask":"1.0.0",'
            '"foo":"npm:bar@1.0.0"}}'
        )
        repoint = (
            '{"dependencies":{"flask":"1.0.0",'
            '"foo2":"npm:baz@1.0.0"}}'
        )
        for left, right in ((base, repoint), (repoint, base)):
            classes = self._classify(
                self._content_facts("package.json", left, right)
            )
            assert "unclassified" in classes
        direct_added = (
            '{"dependencies":{"flask":"1.0.0","foo2":"^1.0.0"}}'
        )
        for left, right in (
            (base, direct_added),
            (direct_added, base),
        ):
            assert (
                self._classify(
                    self._content_facts("package.json", left, right)
                )
                == []
            )
        clean_pairs = (
            (
                '{"dependencies":{"serde":"^1.0.0","tokio":"^1.0.0"}}',
                '{"dependencies":{"serde_new":"npm:serde@^1.0.0",'
                '"tokio":"^1.0.0"}}',
            ),
            (base, repoint.replace("npm:baz", "npm:bar")),
            (
                '{"dependencies":{"flask":"1.0.0"}}',
                base,
            ),
            (
                '{"dependencies":{"flask":"1.0.0","foo":"^1.0.0"}}',
                '{"dependencies":{"flask":"1.0.0","foo2":"^1.0.0"}}',
            ),
        )
        for left, right in clean_pairs:
            for first, second in ((left, right), (right, left)):
                assert (
                    self._classify(
                        self._content_facts(
                            "package.json", first, second
                        )
                    )
                    == []
                )

    def test_round30_k_pnpm_protocol_early_return_peer_suffix(self):
        assert (
            auto_mode._pnpm_strip_peer_suffix("link:../a(react@18)")
            == "link:../a"
        )
        assert (
            auto_mode._pnpm_strip_peer_suffix("link:../a_react@18")
            == "link:../a"
        )
        assert auto_mode._pnpm_package_header_info(
            "/foo/link:../a(react@18)"
        ) == ("foo", None, True, False, "link:../a(react@__peer__)")

    def test_round30_k_pnpm_bare_underscore_non_peer_guard(self):
        assert (
            auto_mode._pnpm_strip_peer_suffix("1.2.3_beta")
            == "1.2.3_beta"
        )
        assert (
            auto_mode._pnpm_strip_peer_suffix("1.2.3_beta_branch")
            == "1.2.3_beta_branch"
        )

    def test_round30_k_git_host_raw_version_text_derivation(self):
        key = "/github.com/user/1.2.3_peer@1/abc"
        assert (
            auto_mode._pnpm_strip_peer_suffix(
                "user/1.2.3_peer@1/abc"
            )
            == "user/1.2.3"
        )
        assert auto_mode._pnpm_package_header_info(key) == (
            "github.com/user/1.2.3_peer@1",
            None,
            True,
            False,
            "github.com/user/1.2.3_peer@1/abc",
        )
        lock = f"lockfileVersion: '5.4'\npackages:\n  {key}: {{}}\n"
        pairs, bad = auto_mode._parse_pnpm_content(lock)
        assert bad is False
        assert pairs["github.com/user/1.2.3_peer@1"] == [None]
        assert (
            self._classify(
                self._content_facts("pnpm-lock.yaml", lock, lock)
            )
            == []
        )
        changed = lock.replace("/abc", "/def")
        for left, right in ((lock, changed), (changed, lock)):
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes

    def test_round30_k_resolve_pairs_key_alias_indirection(self):
        def pkg(deps, overrides=None):
            doc = {
                "name": "pkg",
                "version": "1.0.0",
                "dependencies": deps,
            }
            if overrides is not None:
                doc["overrides"] = overrides
            return json.dumps(doc, indent=2) + "\n"

        target_base = pkg({"foo": "npm:bar@1.0.0", "baz": "^1.5.0"})
        target_ref = pkg(
            {"foo": "npm:bar@1.0.0", "baz": "^1.5.0"},
            {"foo": "$baz"},
        )
        for left, right in (
            (target_base, target_ref),
            (target_ref, target_base),
        ):
            assert (
                self._classify(
                    self._content_facts("package.json", left, right)
                )
                == []
            )
        ref_base = pkg({"foo": "^1.0.0", "alias": "npm:qux"})
        ref_doc = pkg(
            {"foo": "^1.0.0", "alias": "npm:qux"},
            {"qux": "1.5.0", "foo": "$alias"},
        )
        assert (
            self._classify(
                self._content_facts("package.json", ref_base, ref_doc)
            )
            == []
        )
        link_base = pkg(
            {
                "foo": "file:../b.tgz",
                "alias": "npm:baz",
                "baz": "file:../b.tgz",
            }
        )
        link_doc = pkg(
            {
                "foo": "file:../b.tgz",
                "alias": "npm:baz",
                "baz": "file:../b.tgz",
            },
            {"foo": "$alias"},
        )
        for left, right in (
            (link_base, link_doc),
            (link_doc, link_base),
        ):
            assert (
                self._classify(
                    self._content_facts("package.json", left, right)
                )
                == []
            )

    def test_round30_k_dot_parent_non_dollar_alias_override(self):
        base = '{"dependencies":{"foo":"1.0.0"}}'
        dot_alias = (
            '{"dependencies":{"foo":"1.0.0"},'
            '"overrides":{"foo":{".":"npm:bar@1.0.0"}}}'
        )
        for left, right in ((base, dot_alias), (dot_alias, base)):
            classes = self._classify(
                self._content_facts("package.json", left, right)
            )
            assert "unclassified" in classes

    def test_round31_a_provenance_across_version_changes(self):
        def assert_major(path, old, new):
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    self._content_facts(path, left, right)
                )
                assert "major_updates" in classes, (
                    path,
                    left,
                    right,
                    classes,
                )
                assert "unclassified" not in classes, (
                    path,
                    left,
                    right,
                    classes,
                )

        def assert_clean(path, old, new):
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    self._content_facts(path, left, right)
                )
                assert classes == [], (path, left, right, classes)

        cargo_good = (
            '[dependencies]\nfoo = { version = "1.0", '
            'git = "https://good.example/foo.git" }\n'
        )
        cargo_evil = (
            '[dependencies]\nfoo = { version = "1.1", '
            'git = "https://evil.example/foo.git" }\n'
        )
        assert_major("Cargo.toml", cargo_good, cargo_evil)
        assert_clean(
            "Cargo.toml",
            cargo_good,
            cargo_good.replace("1.0", "1.1"),
        )
        assert_clean("Cargo.toml", cargo_good, cargo_good)
        for header in (
            "[tool.poetry.dependencies]",
            "[tool.poetry.group.dev.dependencies]",
        ):
            po_good = (
                f'{header}\nfoo = {{ version = "^1.0", '
                'git = "https://good.example/foo.git" }\n'
            )
            po_evil = po_good.replace("good.example", "evil.example")
            po_evil = po_evil.replace("^1.0", "^1.1")
            assert_major("app/pyproject.toml", po_good, po_evil)
            assert_clean(
                "app/pyproject.toml",
                po_good,
                po_good.replace("^1.0", "^1.1"),
            )

        def cargo_lock(version, source):
            return (
                'version = 3\n[[package]]\nname = "serde"\n'
                f'version = "{version}"\nsource = "{source}"\n'
            )

        assert_major(
            "Cargo.lock",
            cargo_lock("1.0.0", "registry+https://good.example/index"),
            cargo_lock("1.0.1", "registry+https://evil.example/index"),
        )
        assert_clean(
            "Cargo.lock",
            cargo_lock("1.0.0", "registry+https://good.example/index"),
            cargo_lock("1.0.1", "registry+https://good.example/index"),
        )
        assert_clean(
            "Cargo.lock",
            cargo_lock(
                "1.0.0",
                "registry+https://good.example/foo-1.0.0.tar.gz",
            ),
            cargo_lock(
                "1.0.1",
                "registry+https://good.example/foo-1.0.1.tar.gz",
            ),
        )
        assert_major(
            "Cargo.lock",
            cargo_lock(
                "1.0.0",
                "registry+https://good.example/foo-1.0.0.tar.gz",
            ),
            cargo_lock(
                "1.0.1",
                "registry+https://evil.example/foo-1.0.1.tar.gz",
            ),
        )

        def po_lock(version, source):
            return (
                '[[package]]\nname = "django"\n'
                f'version = "{version}"\nsource = {source}\n'
            )

        assert_major(
            "poetry.lock",
            po_lock(
                "1.0.0",
                '{ type = "legacy", url = "https://good.example/simple" }',
            ),
            po_lock(
                "1.0.1",
                '{ type = "legacy", url = "https://evil.example/simple" }',
            ),
        )
        assert_clean(
            "poetry.lock",
            po_lock(
                "1.0.0",
                '{ type = "legacy", url = "https://good.example/simple" }',
            ),
            po_lock(
                "1.0.1",
                '{ type = "legacy", url = "https://good.example/simple" }',
            ),
        )
        assert_clean(
            "poetry.lock",
            po_lock(
                "1.0.0",
                '{ type = "legacy", '
                'url = "https://good.example/django-1.0.0.tar.gz" }',
            ),
            po_lock(
                "1.0.1",
                '{ type = "legacy", '
                'url = "https://good.example/django-1.0.1.tar.gz" }',
            ),
        )
        assert_major(
            "poetry.lock",
            po_lock(
                "1.0.0",
                '{ type = "legacy", '
                'url = "https://good.example/django-1.0.0.tar.gz" }',
            ),
            po_lock(
                "1.0.1",
                '{ type = "legacy", '
                'url = "https://evil.example/django-1.0.1.tar.gz" }',
            ),
        )
        assert_major(
            "poetry.lock",
            po_lock(
                "1.0.0",
                '{ type = "git", url = "https://good.example/django.git", '
                'reference = "main", resolved_reference = "abc" }',
            ),
            po_lock(
                "1.0.1",
                '{ type = "git", url = "https://evil.example/django.git", '
                'reference = "main", resolved_reference = "abc" }',
            ),
        )

        def npm_lock(version, resolved):
            return json.dumps(
                {
                    "lockfileVersion": 3,
                    "packages": {
                        "node_modules/foo": {
                            "version": version,
                            "resolved": resolved,
                        }
                    },
                }
            )

        assert_major(
            "package-lock.json",
            npm_lock(
                "1.4.0",
                "https://registry.npmjs.org/foo/-/foo-1.4.0.tgz",
            ),
            npm_lock(
                "1.4.1",
                "https://evil.example/foo/-/foo-1.4.1.tgz",
            ),
        )
        assert_clean(
            "package-lock.json",
            npm_lock(
                "1.4.0",
                "https://registry.npmjs.org/foo/-/foo-1.4.0.tgz",
            ),
            npm_lock(
                "1.4.1",
                "https://registry.npmjs.org/foo/-/foo-1.4.1.tgz",
            ),
        )
        assert_clean(
            "package-lock.json",
            npm_lock("1.4.0", "file:../foo-1.4.0.tgz"),
            npm_lock("1.4.1", "file:../foo-1.4.1.tgz"),
        )
        assert_major(
            "package-lock.json",
            npm_lock("1.4.0", "file:../foo-1.4.0.tgz"),
            npm_lock("1.4.1", "file:../bar-1.4.1.tgz"),
        )
        assert_clean("package-lock.json", npm_lock(
            "1.4.0",
            "https://registry.npmjs.org/foo/-/foo-1.4.0.tgz",
        ), npm_lock(
            "1.4.0",
            "https://registry.npmjs.org/foo/-/foo-1.4.0.tgz",
        ))

    def test_round31_b_requirements_option_lines(self):
        def req(text):
            return text if text.endswith("\n") else text + "\n"

        options = (
            (
                "--index-url https://good.example/simple",
                "--index-url https://evil.example/simple",
            ),
            (
                "--index-url=https://good.example/simple",
                "--index-url=https://evil.example/simple",
            ),
            (
                "-i https://good.example/simple",
                "-i https://evil.example/simple",
            ),
            (
                "--extra-index-url https://good.example/simple",
                "--extra-index-url https://evil.example/simple",
            ),
            (
                "--find-links https://good.example/wheels",
                "--find-links https://evil.example/wheels",
            ),
            (
                "-f https://good.example/wheels",
                "-f https://evil.example/wheels",
            ),
            ("--trusted-host good.example", "--trusted-host evil.example"),
        )
        for old_opt, new_opt in options:
            old = req(old_opt + "\nrequests==2.0.0")
            new = req(new_opt + "\nrequests==2.0.0")
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    self._content_facts("requirements.txt", left, right)
                )
                assert "major_updates" in classes, (old_opt, classes)
                assert "unclassified" not in classes, (old_opt, classes)

        unchanged = req(
            "--index-url https://good.example/simple\n"
            "--find-links https://good.example/w\n"
            "requests==2.0.0"
        )
        reordered = req(
            "--find-links https://good.example/w\n"
            "--index-url https://good.example/simple\n"
            "requests==2.0.0"
        )
        for old, new in (
            (unchanged, unchanged),
            (unchanged, reordered),
        ):
            assert (
                self._classify(
                    self._content_facts("requirements.txt", old, new)
                )
                == []
            )

        opt_only = req("--index-url https://good.example/simple")
        pairs, bad = auto_mode._parse_manifest_content(
            opt_only, "requirements"
        )
        assert bad is False
        assert json.loads(
            pairs.source_tables["requirements.options"]
        ) == ["--index-url=https://good.example/simple"]
        evil_opt_only = req("--index-url https://evil.example/simple")
        for left, right in (
            (opt_only, evil_opt_only),
            (evil_opt_only, opt_only),
        ):
            classes = self._classify(
                self._content_facts("requirements.txt", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        assert (
            self._classify(
                self._content_facts("requirements.txt", opt_only, opt_only)
            )
            == []
        )

        new_opt = req(
            "--index-url https://evil.example/simple\nrequests==2.0.0"
        )
        for old_content in (None, ""):
            classes = self._classify(
                self._content_facts(
                    "requirements.txt", old_content, new_opt, status="A"
                )
            )
            assert "unclassified" in classes, old_content
        for line in ("--index-url\n", "-i\n", "--find-links=\n"):
            _, bad = auto_mode._parse_manifest_content(
                req(line), "requirements"
            )
            assert bad is True, line

    def test_round31_c_poetry_dependency_source(self):
        for header in (
            "[tool.poetry.dependencies]",
            "[tool.poetry.group.dev.dependencies]",
        ):
            old = (
                f'{header}\nfoo = {{ version = "^1.0", '
                'source = "pypi" }\n'
            )
            new = old.replace("pypi", "evil")
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    self._content_facts(
                        "app/pyproject.toml", left, right
                    )
                )
                assert "major_updates" in classes, (header, classes)
                assert "unclassified" not in classes, (header, classes)
            assert (
                self._classify(
                    self._content_facts("app/pyproject.toml", old, old)
                )
                == []
            )
        for bad_doc in (
            '[tool.poetry.dependencies]\n'
            'foo = { version = "^1.0", source = "" }\n',
            '[tool.poetry.dependencies]\n'
            'foo = { version = "^1.0", source = 1 }\n',
        ):
            _, bad = auto_mode._parse_toml_content(bad_doc)
            assert bad is True, bad_doc

    def test_round31_d_index_table_identity_fields(self):
        pf_true = (
            '[[source]]\nurl = "https://good.example/simple"\n'
            'name = "pypi"\nverify_ssl = true\n\n'
            "[packages]\n"
            'foo = { version = "*", index = "pypi" }\n'
        )
        pf_false = pf_true.replace(
            "verify_ssl = true", "verify_ssl = false"
        )
        for left, right in ((pf_true, pf_false), (pf_false, pf_true)):
            classes = self._classify(
                self._content_facts("Pipfile", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        assert (
            self._classify(
                self._content_facts("Pipfile", pf_true, pf_true)
            )
            == []
        )
        for bad_doc in (
            pf_true.replace(
                "verify_ssl = true",
                'verify_ssl = true\nmystery = "x"',
            ),
            pf_true.replace(
                "verify_ssl = true", 'verify_ssl = "yes"'
            ),
        ):
            _, bad = auto_mode._parse_pipfile_content(bad_doc)
            assert bad is True, bad_doc

        po_pri = (
            '[tool.poetry.source]\nname = "pypi"\n'
            'url = "https://good.example/simple"\n'
            'priority = "primary"\n'
        )
        po_supp = po_pri.replace("primary", "supplemental")
        for left, right in ((po_pri, po_supp), (po_supp, po_pri)):
            classes = self._classify(
                self._content_facts(
                    "app/pyproject.toml", left, right
                )
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        assert (
            self._classify(
                self._content_facts(
                    "app/pyproject.toml", po_pri, po_pri
                )
            )
            == []
        )
        uv_plain = (
            '[tool.uv.index]\nname = "pypi"\n'
            'url = "https://good.example/simple"\n'
        )
        uv_default = uv_plain + "default = true\n"
        uv_explicit = uv_plain + "explicit = true\n"
        uv_explicit_false = uv_plain + "explicit = false\n"
        for old, new in (
            (uv_plain, uv_default),
            (uv_plain, uv_explicit),
            (uv_explicit, uv_explicit_false),
        ):
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    self._content_facts(
                        "app/pyproject.toml", left, right
                    )
                )
                assert "major_updates" in classes, (old, new, classes)
                assert "unclassified" not in classes, (
                    old,
                    new,
                    classes,
                )
        assert (
            self._classify(
                self._content_facts(
                    "app/pyproject.toml", uv_plain, uv_plain
                )
            )
            == []
        )
        for bad_doc in (
            po_pri + "mystery = true\n",
            uv_plain + "mystery = true\n",
            uv_plain + 'default = "yes"\n',
        ):
            _, bad = auto_mode._parse_toml_content(bad_doc)
            assert bad is True, bad_doc

    def test_round31_e_pnpm_catalogs_group_keyed(self):
        def lock(groups):
            lines = ["lockfileVersion: '9.0'", "catalogs:"]
            for group, entries in groups.items():
                lines.append(f"  {group}:")
                for key, value in entries.items():
                    lines.append(f"    {key}: {value}")
            return "\n".join(lines) + "\n"

        swap_old = lock(
            {"default": {"foo": "1.0.0"}, "other": {"foo": "2.0.0"}}
        )
        swap_new = lock(
            {"default": {"foo": "2.0.0"}, "other": {"foo": "1.0.0"}}
        )
        for left, right in (
            (swap_old, swap_new),
            (swap_new, swap_old),
        ):
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        pairs, bad = auto_mode._parse_pnpm_content(swap_old)
        assert bad is False
        assert json.loads(pairs.source_tables["catalogs"]) == {
            "default": {"foo": "1.0.0"},
            "other": {"foo": "2.0.0"},
        }

        for old_value, new_value in (
            ("link:../a", "link:../b"),
            ("workspace:*", "file:../evil"),
            ("workspace:*", "workspace:../b"),
            ("workspace:*", "^9.0.0"),
            ("latest", "^9.0.0"),
        ):
            old = lock({"default": {"foo": old_value}})
            new = lock({"default": {"foo": new_value}})
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                assert "major_updates" in classes, (
                    old_value,
                    new_value,
                    classes,
                )
                assert "unclassified" not in classes, (
                    old_value,
                    new_value,
                    classes,
                )

        old_major = lock({"default": {"foo": "1.0.0"}})
        new_major = lock({"default": {"foo": "2.0.0"}})
        classes = self._classify(
            self._content_facts("pnpm-lock.yaml", old_major, new_major)
        )
        assert "major_updates" in classes
        assert "unclassified" not in classes
        for left, right in (
            (lock({"default": {"foo": "1.0.0"}}),
             lock({"default": {"foo": "1.1.0"}})),
            (lock({"default": {"foo": "1.1.0"}}),
             lock({"default": {"foo": "1.0.0"}})),
            (old_major, old_major),
            (lock({"default": {"foo": "workspace:*"}}),
             lock({"default": {"foo": "workspace:^"}})),
        ):
            assert (
                self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                == []
            )
        for malformed in (
            "lockfileVersion: '9.0'\n"
            "catalogs: {default: {foo: 1.0.0}}\n",
            "lockfileVersion: '9.0'\n"
            "catalogs:\n  default:\n    foo:\n      inner: 1.0.0\n",
        ):
            _, bad = auto_mode._parse_pnpm_content(malformed)
            assert bad is True, malformed

    def test_round31_f_pnpm_peer_suffix_grammar(self):
        def lock(key):
            return (
                "lockfileVersion: '5.4'\n"
                f"packages:\n  {key}: {{}}\n"
            )

        major_pairs = (
            (
                "foo@file:../lib_a@1.tgz",
                "foo@file:../lib_b@1.tgz",
            ),
            (
                "foo@file:../lib_a@1.tgz",
                "foo@file:../lib_a@2.tgz",
            ),
            ("foo@file:../my_pkg@2.0.0.tgz", "foo@file:../my"),
            (
                "foo@https://good/a_b@1.0.0.tgz",
                "foo@https://good/a_c@1.0.0.tgz",
            ),
            (
                "foo@https://good/a_b@1.0.0.tgz",
                "foo@https://good/a_b@2.0.0.tgz",
            ),
            ("foo@link:../a_b@1", "foo@link:../a_c@1"),
            ("foo@link:../a(b@1)", "foo@link:../a"),
            (
                "foo@file:../a_b@1_c@2",
                "foo@file:../a_b@1_d@2",
            ),
            (
                "/github.com/user/repo/abc_1@2",
                "/github.com/user/repo/abc_1@3",
            ),
            (
                "/foo/file:../lib_a@1.tgz",
                "/foo/file:../lib_b",
            ),
            (
                "/foo/file:../lib_a@1.tgz",
                "/foo/file:../lib_b@1.tgz",
            ),
            (
                "/@scope/foo/link:../a_b@1",
                "/@scope/foo/link:../a_c@1",
            ),
            (
                "foo@git+https://example.com/repo.git#release_x@1",
                "foo@git+https://example.com/repo.git#release_y@2",
            ),
            (
                "foo@git+https://good/f.git#main_react@18",
                "foo@git+https://good/f.git#main_react@19",
            ),
            (
                "foo@https://good/a.tgz",
                "foo@https://evil/a.tgz",
            ),
        )
        for old_key, new_key in major_pairs:
            old, new = lock(old_key), lock(new_key)
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    self._content_facts(
                        "pnpm-lock.yaml", left, right
                    )
                )
                assert "major_updates" in classes, (
                    old_key,
                    new_key,
                    classes,
                )
                assert "unclassified" not in classes, (
                    old_key,
                    new_key,
                    classes,
                )

        clean_pairs = (
            ("foo@link:../a(react@18)", "foo@link:../a(react@19)"),
            ("foo@link:../a_react@18", "foo@link:../a_react@19"),
            (
                "foo@git+https://good/f.git#main(react@18)",
                "foo@git+https://good/f.git#main(react@19)",
            ),
            (
                "foo@https://good/a.tgz(react@18)",
                "foo@https://good/a.tgz(react@19)",
            ),
            (
                "foo@https://good/a.tgz_react@18",
                "foo@https://good/a.tgz_react@19",
            ),
            ("/foo/link:../a(react@18)", "/foo/link:../a(react@19)"),
            (
                "/foo/link:../a_react@18",
                "/foo/link:../a_react@19",
            ),
            (
                "/@scope/foo/link:../a(react@18)",
                "/@scope/foo/link:../a(react@19)",
            ),
            (
                "/@scope/foo/link:../a_react@18",
                "/@scope/foo/link:../a_react@19",
            ),
            (
                "@scope/foo@link:../a(react@18)",
                "@scope/foo@link:../a(react@19)",
            ),
            (
                "@scope/foo@link:../a_react@18",
                "@scope/foo@link:../a_react@19",
            ),
            (
                "/github.com/user/repo/abc(react@18)",
                "/github.com/user/repo/abc(react@19)",
            ),
            (
                "/github.com/user/repo/abc_react@18",
                "/github.com/user/repo/abc_react@19",
            ),
        )
        for old_key, new_key in clean_pairs:
            old, new = lock(old_key), lock(new_key)
            for left, right in ((old, new), (new, old)):
                assert (
                    self._classify(
                        self._content_facts(
                            "pnpm-lock.yaml", left, right
                        )
                    )
                    == []
                ), (old_key, new_key)
            assert (
                self._classify(
                    self._content_facts("pnpm-lock.yaml", old, old)
                )
                == []
            )
        assert (
            auto_mode._pnpm_strip_peer_suffix("link:../a(react@18)")
            == "link:../a"
        )
        assert (
            auto_mode._pnpm_strip_peer_suffix("link:../a_react@18")
            == "link:../a"
        )
        for key in (
            "foo@file:../lib_a@1.tgz",
            "foo@file:../my_pkg@2.0.0.tgz",
            "foo@file:../a_b@1_c@2",
            "/github.com/user/repo/abc_1@2",
            "foo@git+https://example.com/repo.git#release_x@1",
        ):
            assert auto_mode._pnpm_package_header(key)[3] is False, key

    def test_round31_g_alias_target_overlap_residuals(self):
        def pkg(deps, overrides=None):
            doc = {
                "name": "pkg",
                "version": "1.0.0",
                "dependencies": deps,
            }
            if overrides is not None:
                doc["overrides"] = overrides
            return json.dumps(doc, indent=2) + "\n"

        clean_pairs = (
            (
                pkg({"flask": "1.0.0", "serde": "1.0.0"}),
                pkg({"flask": "1.0.0", "foo": "npm:bar@1.0.0"}),
            ),
            (
                pkg({"flask": "1.0.0", "foo": "npm:bar@1.0.0"}),
                pkg({"flask": "1.0.0", "baz": "1.0.0"}),
            ),
            (
                pkg({"foo": "npm:bar@1.0.0"}),
                pkg(
                    {"foo": "npm:bar@1.0.0"},
                    {"foo": {"bar": "npm:baz@1.0.0"}},
                ),
            ),
            (
                pkg({"serde": "^1.0.0", "tokio": "^1.0.0"}),
                pkg(
                    {
                        "serde_new": "npm:serde@^1.0.0",
                        "tokio": "^1.0.0",
                    }
                ),
            ),
            (
                pkg({"flask": "1.0.0", "foo": "npm:bar@1.0.0"}),
                pkg({"flask": "1.0.0", "foo2": "npm:bar@1.0.0"}),
            ),
            (
                pkg({"flask": "1.0.0"}),
                pkg({"flask": "1.0.0", "bar": "1.0.0"}),
            ),
            (
                pkg({"flask": "1.0.0", "bar": "1.0.0"}),
                pkg({"flask": "1.0.0"}),
            ),
            (
                pkg(
                    {
                        "flask": "1.0.0",
                        "foo": "npm:bar@1.0.0",
                        "helper": "npm:baz@1.0.0",
                    }
                ),
                pkg(
                    {
                        "flask": "1.0.0",
                        "foo2": "npm:baz@1.0.0",
                        "helper2": "npm:bar@1.0.0",
                    }
                ),
            ),
        )
        for old, new in clean_pairs:
            for left, right in ((old, new), (new, old)):
                assert (
                    self._classify(
                        self._content_facts(
                            "package.json", left, right
                        )
                    )
                    == []
                ), (left, right)

        mask_pairs = (
            (
                pkg(
                    {
                        "flask": "1.0.0",
                        "foo": "npm:bar@1.0.0",
                        "helper": "npm:baz@1.0.0",
                    }
                ),
                pkg(
                    {
                        "flask": "1.0.0",
                        "foo2": "npm:baz@1.0.0",
                        "helper2": "npm:qux@1.0.0",
                    }
                ),
            ),
            (
                pkg(
                    {
                        "flask": "1.0.0",
                        "foo": "npm:bar@1.0.0",
                        "keep": "npm:baz@1.0.0",
                    }
                ),
                pkg({"flask": "1.0.0", "foo2": "npm:baz@1.0.0"}),
            ),
            (
                pkg({"flask": "1.0.0", "foo": "npm:bar@1.0.0"}),
                pkg({"flask": "1.0.0", "foo2": "npm:baz@1.0.0"}),
            ),
        )
        for old, new in mask_pairs:
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    self._content_facts(
                        "package.json", left, right
                    )
                )
                assert "unclassified" in classes, (left, right, classes)

    def test_round31_h_workspace_shorthand(self):
        def pkg(spec):
            return (
                json.dumps(
                    {
                        "name": "pkg",
                        "version": "1.0.0",
                        "dependencies": {"foo": spec},
                    },
                    indent=2,
                )
                + "\n"
            )

        for left_spec, right_spec in (
            ("workspace:*", "workspace:^"),
            ("workspace:*", "workspace:~"),
            ("workspace:^", "workspace:~"),
            ("workspace:*", "workspace:*"),
        ):
            for old_spec, new_spec in (
                (left_spec, right_spec),
                (right_spec, left_spec),
            ):
                assert (
                    self._classify(
                        self._content_facts(
                            "package.json",
                            pkg(old_spec),
                            pkg(new_spec),
                        )
                    )
                    == []
                ), (old_spec, new_spec)
        for old_spec, new_spec in (
            ("workspace:../a", "workspace:../b"),
            ("workspace:*", "workspace:../b"),
            ("workspace:^", "workspace:../b"),
            ("workspace:*", "^9.0.0"),
            ("workspace:../a", "file:../a"),
            ("workspace:*", "file:../a"),
        ):
            for left_spec, right_spec in (
                (old_spec, new_spec),
                (new_spec, old_spec),
            ):
                classes = self._classify(
                    self._content_facts(
                        "package.json",
                        pkg(left_spec),
                        pkg(right_spec),
                    )
                )
                assert "major_updates" in classes, (
                    left_spec,
                    right_spec,
                    classes,
                )
                assert "unclassified" not in classes, (
                    left_spec,
                    right_spec,
                    classes,
                )

    def test_round32_c_patch_provenance(self):
        old = '{"dependencies":{"foo":"patch:foo@1.0.0#./a.patch"}}'
        new = old.replace("./a.patch", "./b.patch")
        for left, right in ((old, new), (new, old)):
            classes = self._classify(
                self._content_facts("package.json", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        minor = old.replace("1.0.0", "1.1.0")
        for left, right in ((old, minor), (minor, old)):
            assert (
                self._classify(
                    self._content_facts("package.json", left, right)
                )
                == []
            )
        pnpm = """lockfileVersion: '9.0'

patchedDependencies:
  is-number@7.0.0:
    hash: 13281876d719ec16c3c4694bb04ce34c1e5ef5ee83ddef9f8871168b8b11f8d5
    path: patches/is-number@7.0.0.patch

importers:
  .:
    dependencies:
      is-number:
        specifier: ^7.0.0
        version: 7.0.0(patch_hash=13281876d719ec16c3c4694bb04ce34c1e5ef5ee83ddef9f8871168b8b11f8d5)

packages:
  is-number@7.0.0:
    resolution: {integrity: sha512-x}

snapshots:
  is-number@7.0.0(patch_hash=13281876d719ec16c3c4694bb04ce34c1e5ef5ee83ddef9f8871168b8b11f8d5): {}
"""
        assert (
            self._classify(
                self._content_facts("pnpm-lock.yaml", pnpm, pnpm)
            )
            == []
        )
        hash_changed = pnpm.replace(
            "hash: 13281876d719ec16c3c4694bb04ce34c1e5ef5ee83ddef9f8871168b8b11f8d5",
            "hash: aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        )
        path_changed = pnpm.replace(
            "path: patches/is-number@7.0.0.patch",
            "path: patches/other.patch",
        )
        suffix_changed = pnpm.replace(
            "version: 7.0.0(patch_hash=13281876d719ec16c3c4694bb04ce34c1e5ef5ee83ddef9f8871168b8b11f8d5)",
            "version: 7.0.0(patch_hash=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb)",
        )
        snapshot_changed = pnpm.replace(
            "  is-number@7.0.0(patch_hash=13281876d719ec16c3c4694bb04ce34c1e5ef5ee83ddef9f8871168b8b11f8d5): {}",
            "  is-number@7.0.0(patch_hash=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb): {}",
        )
        for other in (hash_changed, path_changed, suffix_changed, snapshot_changed):
            for left, right in ((pnpm, other), (other, pnpm)):
                classes = self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                assert "major_updates" in classes
                assert "unclassified" not in classes
        scalar = (
            "lockfileVersion: '9.0'\npatchedDependencies:\n"
            "  foo@1.0.0: patches/a.patch\npackages:\n  foo@1.0.0: {}\n"
        )
        scalar_changed = scalar.replace("patches/a.patch", "patches/b.patch")
        for left, right in (
            (scalar, scalar_changed),
            (scalar_changed, scalar),
        ):
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", left, right)
            )
            assert "major_updates" in classes

    def test_round32_d_pnpm_importer_host_and_alias_values(self):
        def lock(value):
            return (
                "lockfileVersion: '9.0'\n"
                "importers:\n"
                "  .:\n"
                "    dependencies:\n"
                "      foo:\n"
                "        specifier: ^1.0.0\n"
                f"        version: {value}\n"
            )

        host_a = lock("github.com/owner/repo/rev1")
        host_b = lock("github.com/owner/repo/rev2")
        pairs, bad = auto_mode._parse_pnpm_content(host_a)
        assert bad is False
        assert pairs.get("foo") == [None]
        for left, right in ((host_a, host_b), (host_b, host_a)):
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        host_peer_a = lock("github.com/owner/repo/rev1(react@18)")
        host_peer_b = lock("github.com/owner/repo/rev1(react@19)")
        pairs, bad = auto_mode._parse_pnpm_content(host_peer_a)
        assert bad is False
        assert pairs.get("foo") == [None]
        for left, right in (
            (host_peer_a, host_peer_b),
            (host_peer_b, host_peer_a),
            (host_a, host_a),
        ):
            assert (
                self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                == []
            )
        alias_a = lock("real-pkg@1.0.0")
        alias_b = lock("evil-pkg@1.0.0")
        pairs, bad = auto_mode._parse_pnpm_content(alias_a)
        assert bad is False
        assert pairs.get("foo") == ["1.0.0"]
        for left, right in ((alias_a, alias_b), (alias_b, alias_a)):
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", left, right)
            )
            assert "major_updates" in classes or "unclassified" in classes
        for left, right in (
            (alias_a, alias_a),
            (
                lock("real-pkg@1.0.0(react@18)"),
                lock("real-pkg@1.0.0(react@19)"),
            ),
        ):
            assert (
                self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                == []
            )
        flat_a = (
            "lockfileVersion: '9.0'\nimporters:\n  .:\n"
            "    dependencies:\n      foo: github.com/owner/repo/rev1\n"
        )
        flat_b = flat_a.replace("rev1", "rev2")
        for left, right in ((flat_a, flat_b), (flat_b, flat_a)):
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", left, right)
            )
            assert "major_updates" in classes

    def test_round32_e_pipfile_lock_meta_sources(self):
        def lock(url, verify=True, with_meta=True):
            doc = {
                "default": {
                    "foo": {"version": "==1.0.0", "index": "pypi"}
                },
                "develop": {},
            }
            if with_meta:
                doc["_meta"] = {
                    "sources": [
                        {
                            "name": "pypi",
                            "url": url,
                            "verify_ssl": verify,
                        }
                    ]
                }
            return json.dumps(doc)

        good = lock("https://good.example/simple")
        evil = lock("https://evil.example/simple")
        for left, right in ((good, evil), (evil, good)):
            classes = self._classify(
                self._content_facts("Pipfile.lock", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        assert (
            self._classify(
                self._content_facts("Pipfile.lock", good, good)
            )
            == []
        )
        verify_false = lock("https://good.example/simple", verify=False)
        for left, right in (
            (good, verify_false),
            (verify_false, good),
        ):
            classes = self._classify(
                self._content_facts("Pipfile.lock", left, right)
            )
            assert "major_updates" in classes
        no_meta = lock("https://good.example/simple", with_meta=False)
        for left, right in ((no_meta, good), (good, no_meta)):
            classes = self._classify(
                self._content_facts("Pipfile.lock", left, right)
            )
            assert "major_updates" in classes
        bad_doc = json.loads(good)
        bad_doc["_meta"]["sources"] = "not-a-list"
        _, bad = auto_mode._parse_pipfile_lock_content(json.dumps(bad_doc))
        assert bad is True

    def test_round32_g_pnpm_git_fragment_underscore_rule(self):
        def lock(key):
            return f"lockfileVersion: '5.4'\npackages:\n  {key}: {{}}\n"

        for old_key, new_key in (
            (
                "foo@git+https://example.com/repo.git#release_x@1",
                "foo@git+https://example.com/repo.git#release_x@2",
            ),
            (
                "foo@git+https://example.com/repo.git#release_x@1.0.0",
                "foo@git+https://example.com/repo.git#release_x@2.0.0",
            ),
            (
                "foo@git+https://example.com/repo.git#main_x@1",
                "foo@git+https://example.com/repo.git#main_x@2",
            ),
            (
                "foo@git+https://example.com/repo.git#release_x@1",
                "foo@git+https://example.com/repo.git#release_y@2",
            ),
            (
                "foo@git+https://good/f.git#main_react@18",
                "foo@git+https://good/f.git#main_react@19",
            ),
        ):
            old, new = lock(old_key), lock(new_key)
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                assert "major_updates" in classes, (
                    old_key,
                    new_key,
                    classes,
                )
                assert "unclassified" not in classes
        for old_key, new_key in (
            (
                "foo@git+https://good/f.git#main(react@18)",
                "foo@git+https://good/f.git#main(react@19)",
            ),
            ("foo@link:../a_react@18", "foo@link:../a_react@19"),
            (
                "/github.com/user/repo/abc_react@18",
                "/github.com/user/repo/abc_react@19",
            ),
            (
                "foo@https://good/a.tgz_react@18",
                "foo@https://good/a.tgz_react@19",
            ),
        ):
            old, new = lock(old_key), lock(new_key)
            for left, right in ((old, new), (new, old)):
                assert (
                    self._classify(
                        self._content_facts(
                            "pnpm-lock.yaml", left, right
                        )
                    )
                    == []
                ), (old_key, new_key)

    def test_round32_h_rank_paired_provenance(self):
        yarn_old = """foo@1.0.0:
  version "1.0.0"
  resolved "https://good.example/foo-1.0.0.tgz"

foo@1.1.0:
  version "1.1.0"
  resolved "https://evil.example/foo-1.1.0.tgz"
"""
        yarn_swap = """foo@1.0.1:
  version "1.0.1"
  resolved "https://evil.example/foo-1.0.1.tgz"

foo@1.1.1:
  version "1.1.1"
  resolved "https://good.example/foo-1.1.1.tgz"
"""
        yarn_same = """foo@1.0.1:
  version "1.0.1"
  resolved "https://good.example/foo-1.0.1.tgz"

foo@1.1.1:
  version "1.1.1"
  resolved "https://evil.example/foo-1.1.1.tgz"
"""
        for left, right in (
            (yarn_old, yarn_swap),
            (yarn_swap, yarn_old),
        ):
            classes = self._classify(
                self._content_facts("yarn.lock", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        for left, right in (
            (yarn_old, yarn_same),
            (yarn_same, yarn_old),
            (yarn_old, yarn_old),
        ):
            assert (
                self._classify(
                    self._content_facts("yarn.lock", left, right)
                )
                == []
            )

        def cargo(v1, s1, v2, s2):
            return (
                "version = 3\n"
                f'[[package]]\nname = "serde"\nversion = "{v1}"\nsource = "{s1}"\n'
                f'[[package]]\nname = "serde"\nversion = "{v2}"\nsource = "{s2}"\n'
            )

        cargo_old = cargo(
            "1.0.0",
            "registry+https://good.example/index",
            "1.1.0",
            "registry+https://evil.example/index",
        )
        cargo_swap = cargo(
            "1.0.1",
            "registry+https://evil.example/index",
            "1.1.1",
            "registry+https://good.example/index",
        )
        cargo_same = cargo(
            "1.0.1",
            "registry+https://good.example/index",
            "1.1.1",
            "registry+https://evil.example/index",
        )
        for left, right in (
            (cargo_old, cargo_swap),
            (cargo_swap, cargo_old),
        ):
            classes = self._classify(
                self._content_facts("Cargo.lock", left, right)
            )
            assert "major_updates" in classes
        for left, right in (
            (cargo_old, cargo_same),
            (cargo_same, cargo_old),
            (cargo_old, cargo_old),
        ):
            assert (
                self._classify(
                    self._content_facts("Cargo.lock", left, right)
                )
                == []
            )

    def test_round32_i_version_token_boundary_and_verify_ssl_default(self):
        def npm_lock(version, resolved):
            return json.dumps(
                {
                    "lockfileVersion": 3,
                    "packages": {
                        "node_modules/foo": {
                            "version": version,
                            "resolved": resolved,
                        }
                    },
                }
            )

        for url in (
            "https://registry.npmjs.org/foo/-/foo-v{version}.tgz",
            "https://registry.npmjs.org/foo/-/foo{version}.tgz",
            "https://cdn{version}.example/foo-{version}.tgz",
        ):
            old = npm_lock(
                "1.4.0", url.format(version="1.4.0")
            )
            new = npm_lock(
                "1.4.1", url.format(version="1.4.1")
            )
            for left, right in ((old, new), (new, old)):
                assert (
                    self._classify(
                        self._content_facts(
                            "package-lock.json", left, right
                        )
                    )
                    == []
                ), url
        for old_url, new_url in (
            (
                "https://registry.npmjs.org/foo/-/foo-v1.4.0.tgz",
                "https://evil.example/foo/-/foo-v1.4.1.tgz",
            ),
            (
                "https://good1.4.0.example/foo-1.4.0.tgz",
                "https://evil1.4.1.example/foo-1.4.1.tgz",
            ),
        ):
            old = npm_lock("1.4.0", old_url)
            new = npm_lock("1.4.1", new_url)
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    self._content_facts(
                        "package-lock.json", left, right
                    )
                )
                assert "major_updates" in classes
        pf_absent = (
            '[[source]]\nurl = "https://good.example/simple"\n'
            'name = "pypi"\n\n'
            "[packages]\n"
            'foo = { version = "*", index = "pypi" }\n'
        )
        pf_true = pf_absent.replace(
            'name = "pypi"', 'name = "pypi"\nverify_ssl = true'
        )
        pf_false = pf_absent.replace(
            'name = "pypi"', 'name = "pypi"\nverify_ssl = false'
        )
        for left, right in ((pf_absent, pf_true), (pf_true, pf_absent)):
            assert (
                self._classify(
                    self._content_facts("Pipfile", left, right)
                )
                == []
            )
        for left, right in ((pf_true, pf_false), (pf_false, pf_true)):
            classes = self._classify(
                self._content_facts("Pipfile", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        _, bad = auto_mode._parse_pipfile_content(
            pf_true.replace(
                "verify_ssl = true", 'verify_ssl = true\nmystery = "x"'
            )
        )
        assert bad is True

    def test_round33_c_pnpm_importer_protocol_peer_suffixes(self):
        def lock(value):
            return (
                "lockfileVersion: '9.0'\n"
                "importers:\n"
                "  .:\n"
                "    dependencies:\n"
                "      foo:\n"
                "        specifier: ^1.0.0\n"
                f"        version: {value}\n"
            )

        clean_pairs = (
            (
                "npm:react-dom@18.2.0(react@18.2.0)",
                "npm:react-dom@18.3.0(react@18.2.0)",
            ),
            (
                "npm:react-dom@18.2.0(react@18.2.0)",
                "npm:react-dom@18.2.1(react@18.2.0)",
            ),
            ("link:../a(react@18)", "link:../a(react@19)"),
            ("link:../a_react@18", "link:../a_react@19"),
            (
                "npm:react-dom@18.2.0(react@18.0.0)",
                "npm:react-dom@18.2.0(react@19.0.0)",
            ),
            (
                "git+https://good/f.git#main(react@18)",
                "git+https://good/f.git#main(react@19)",
            ),
        )
        for old_value, new_value in clean_pairs:
            old, new = lock(old_value), lock(new_value)
            for left, right in ((old, new), (new, old)):
                assert (
                    self._classify(
                        self._content_facts(
                            "pnpm-lock.yaml", left, right
                        )
                    )
                    == []
                ), (old_value, new_value)
            assert (
                self._classify(
                    self._content_facts("pnpm-lock.yaml", old, old)
                )
                == []
            )
        major_pairs = (
            ("link:../a(react@18)", "link:../a(vue@18)"),
            ("link:../a(react@18)", "link:../a"),
            (
                "npm:react-dom@18.2.0(react@18.2.0)",
                "npm:react-dom@18.2.0",
            ),
            (
                "npm:react-dom@18.2.0(react@18.2.0)",
                "npm:react-dom@18.2.0(vue@18.2.0)",
            ),
            ("npm:real-pkg@1.0.0", "npm:evil-pkg@1.0.0"),
            (
                "github.com/owner/repo/rev1",
                "github.com/owner/repo/rev2",
            ),
            (
                "git+https://good/f.git#main_react@18",
                "git+https://good/f.git#main_react@19",
            ),
        )
        for old_value, new_value in major_pairs:
            old, new = lock(old_value), lock(new_value)
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    self._content_facts(
                        "pnpm-lock.yaml", left, right
                    )
                )
                assert "major_updates" in classes, (
                    old_value,
                    new_value,
                    classes,
                )
                assert "unclassified" not in classes, (
                    old_value,
                    new_value,
                    classes,
                )
        flat_old = (
            "lockfileVersion: '9.0'\nimporters:\n  .:\n"
            "    dependencies:\n"
            "      foo: npm:react-dom@18.2.0(react@18.2.0)\n"
        )
        flat_new = flat_old.replace("18.2.0(react", "18.3.0(react")
        assert (
            self._classify(
                self._content_facts(
                    "pnpm-lock.yaml", flat_old, flat_new
                )
            )
            == []
        )

    def test_round33_d_lockfile_hash_comparison(self):
        def expect_major(classes, tag):
            assert "major_updates" in classes, (tag, classes)
            assert "unclassified" not in classes, (tag, classes)

        def npm_lock(
            version, resolved, integrity=None, legacy=False
        ):
            entry = {"version": version, "resolved": resolved}
            if integrity is not None:
                entry["integrity"] = integrity
            if legacy:
                return json.dumps(
                    {"lockfileVersion": 1, "dependencies": {"foo": entry}}
                )
            return json.dumps(
                {
                    "lockfileVersion": 3,
                    "packages": {"node_modules/foo": entry},
                }
            )

        npm_old = npm_lock(
            "1.0.0", "https://r.example/foo-1.0.0.tgz", "sha512-AAA"
        )
        npm_hash = npm_lock(
            "1.0.0", "https://r.example/foo-1.0.0.tgz", "sha512-BBB"
        )
        npm_bump = npm_lock(
            "1.0.1", "https://r.example/foo-1.0.1.tgz", "sha512-CCC"
        )
        npm_source = npm_lock(
            "1.0.0", "https://evil.example/foo-1.0.0.tgz", "sha512-AAA"
        )
        for left, right in (
            (npm_old, npm_hash),
            (npm_hash, npm_old),
        ):
            expect_major(
                self._classify(
                    self._content_facts(
                        "package-lock.json", left, right
                    )
                ),
                "npm integrity",
            )
        for left, right in (
            (npm_old, npm_old),
            (npm_old, npm_bump),
            (npm_bump, npm_old),
        ):
            assert (
                self._classify(
                    self._content_facts(
                        "package-lock.json", left, right
                    )
                )
                == []
            )
        for left, right in (
            (npm_old, npm_source),
            (npm_source, npm_old),
        ):
            expect_major(
                self._classify(
                    self._content_facts(
                        "package-lock.json", left, right
                    )
                ),
                "npm source",
            )
        legacy_old = npm_lock(
            "1.0.0",
            "https://r.example/foo-1.0.0.tgz",
            "sha512-AAA",
            legacy=True,
        )
        legacy_hash = npm_lock(
            "1.0.0",
            "https://r.example/foo-1.0.0.tgz",
            "sha512-BBB",
            legacy=True,
        )
        legacy_bump = npm_lock(
            "1.0.1",
            "https://r.example/foo-1.0.1.tgz",
            "sha512-CCC",
            legacy=True,
        )
        for left, right in (
            (legacy_old, legacy_hash),
            (legacy_hash, legacy_old),
        ):
            expect_major(
                self._classify(
                    self._content_facts(
                        "package-lock.json", left, right
                    )
                ),
                "npm legacy integrity",
            )
        assert (
            self._classify(
                self._content_facts(
                    "package-lock.json", legacy_old, legacy_bump
                )
            )
            == []
        )
        _, bad_npm = auto_mode._parse_npm_lock_content(
            npm_lock("1.0.0", "https://r.example/foo-1.0.0.tgz", 123)
        )
        assert bad_npm is True
        _, bad_npm_empty = auto_mode._parse_npm_lock_content(
            npm_lock("1.0.0", "https://r.example/foo-1.0.0.tgz", "")
        )
        assert bad_npm_empty is True

        def yarn_lock(version, integrity=None, checksum=None):
            lines = [
                "foo@^1.0.0:",
                f'  version "{version}"',
                f'  resolved "https://r.example/foo-{version}.tgz"',
            ]
            if integrity is not None:
                lines.append(f"  integrity {integrity}")
            if checksum is not None:
                lines.append(f"  checksum: {checksum}")
            return "\n".join(lines) + "\n"

        yarn_old = yarn_lock("1.0.0", integrity="sha512-AAA")
        yarn_hash = yarn_lock("1.0.0", integrity="sha512-BBB")
        yarn_bump = yarn_lock("1.0.1", integrity="sha512-CCC")
        for left, right in (
            (yarn_old, yarn_hash),
            (yarn_hash, yarn_old),
        ):
            expect_major(
                self._classify(
                    self._content_facts("yarn.lock", left, right)
                ),
                "yarn integrity",
            )
        for left, right in (
            (yarn_old, yarn_old),
            (yarn_old, yarn_bump),
            (yarn_bump, yarn_old),
        ):
            assert (
                self._classify(
                    self._content_facts("yarn.lock", left, right)
                )
                == []
            )
        berry_old = (
            "__metadata:\n  version: 8\n  cacheKey: 10c0\n\n"
            '"foo@npm:1.0.0":\n  version: 1.0.0\n'
            '  resolution: "foo@npm:1.0.0"\n  checksum: abc\n'
        )
        berry_new = berry_old.replace("checksum: abc", "checksum: def")
        for left, right in (
            (berry_old, berry_new),
            (berry_new, berry_old),
        ):
            expect_major(
                self._classify(
                    self._content_facts("yarn.lock", left, right)
                ),
                "yarn berry checksum",
            )
        _, bad_yarn = auto_mode._parse_yarn_content(
            yarn_lock("1.0.0").replace(
                "  resolved", "  integrity\n  resolved"
            )
        )
        assert bad_yarn is True
        _, bad_yarn_checksum = auto_mode._parse_yarn_content(
            berry_old.replace("checksum: abc", "checksum:")
        )
        assert bad_yarn_checksum is True

        def cargo_lock(version, checksum):
            return (
                "version = 3\n[[package]]\n"
                'name = "serde"\n'
                f'version = "{version}"\n'
                'source = "registry+https://good.example/index"\n'
                f'checksum = "{checksum}"\n'
            )

        cargo_old = cargo_lock("1.0.0", "aaa")
        cargo_hash = cargo_lock("1.0.0", "bbb")
        cargo_bump = cargo_lock("1.0.1", "ccc")
        for left, right in (
            (cargo_old, cargo_hash),
            (cargo_hash, cargo_old),
        ):
            expect_major(
                self._classify(
                    self._content_facts("Cargo.lock", left, right)
                ),
                "cargo checksum",
            )
        for left, right in (
            (cargo_old, cargo_old),
            (cargo_old, cargo_bump),
            (cargo_bump, cargo_old),
        ):
            assert (
                self._classify(
                    self._content_facts("Cargo.lock", left, right)
                )
                == []
            )
        _, bad_cargo = auto_mode._parse_cargo_lock_content(
            cargo_lock("1.0.0", "aaa").replace(
                'checksum = "aaa"', "checksum = 123"
            )
        )
        assert bad_cargo is True

        go_old = (
            "github.com/foo/bar v1.5.0 h1:AAA=\n"
            "github.com/foo/bar v1.5.0/go.mod h1:BBB=\n"
        )
        go_mod_hash = go_old.replace("h1:BBB=", "h1:CCC=")
        for left, right in (
            (go_old, go_mod_hash),
            (go_mod_hash, go_old),
        ):
            expect_major(
                self._classify(
                    self._content_facts("go.sum", left, right)
                ),
                "go.sum hash",
            )
        go_reordered = (
            "github.com/foo/bar v1.5.0/go.mod h1:BBB=\n"
            "github.com/foo/bar v1.5.0 h1:AAA=\n"
        )
        assert (
            self._classify(
                self._content_facts("go.sum", go_old, go_reordered)
            )
            == []
        )

        def poetry_lock(version, files):
            return (
                "[[package]]\n"
                'name = "django"\n'
                f'version = "{version}"\n'
                "files = [\n"
                + "".join(
                    f'    {{file = "{name}", hash = "{digest}"}},\n'
                    for name, digest in files
                )
                + "]\n"
            )

        poetry_old = poetry_lock(
            "1.0.0", [("dj-1.0.0.tar.gz", "sha256:aaa")]
        )
        poetry_hash = poetry_lock(
            "1.0.0", [("dj-1.0.0.tar.gz", "sha256:bbb")]
        )
        poetry_bump = poetry_lock(
            "1.0.1", [("dj-1.0.1.tar.gz", "sha256:ccc")]
        )
        for left, right in (
            (poetry_old, poetry_hash),
            (poetry_hash, poetry_old),
        ):
            expect_major(
                self._classify(
                    self._content_facts("poetry.lock", left, right)
                ),
                "poetry files hash",
            )
        for left, right in (
            (poetry_old, poetry_old),
            (poetry_old, poetry_bump),
            (poetry_bump, poetry_old),
        ):
            assert (
                self._classify(
                    self._content_facts("poetry.lock", left, right)
                )
                == []
            )
        poetry_a = poetry_lock(
            "1.0.0",
            [("a.whl", "sha256:aaa"), ("b.tar.gz", "sha256:bbb")],
        )
        poetry_b = poetry_lock(
            "1.0.0",
            [("b.tar.gz", "sha256:bbb"), ("a.whl", "sha256:aaa")],
        )
        assert (
            self._classify(
                self._content_facts("poetry.lock", poetry_a, poetry_b)
            )
            == []
        )
        _, bad_poetry = auto_mode._parse_poetry_lock_content(
            poetry_lock("1.0.0", [("a.whl", "")])
        )
        assert bad_poetry is True

    def test_round33_g_pnpm_generic_git_host_importer(self):
        def lock(value):
            return (
                "lockfileVersion: '9.0'\n"
                "importers:\n"
                "  .:\n"
                "    dependencies:\n"
                "      foo:\n"
                "        specifier: ^1.0.0\n"
                f"        version: {value}\n"
            )

        codeberg = "codeberg.org/owner/repo/abc123"
        codeberg_lock = lock(codeberg)
        pairs, bad = auto_mode._parse_pnpm_content(codeberg_lock)
        assert bad is False
        assert pairs.get("foo") == [None]
        sources = pairs.provenance.get("foo", {}).get(None, [])
        assert sources and "abc123" in sources[0]
        flat = (
            "lockfileVersion: '9.0'\nimporters:\n  .:\n"
            f"    dependencies:\n      foo: {codeberg}\n"
        )
        assert (
            self._classify(
                self._content_facts("pnpm-lock.yaml", flat, flat)
            )
            == []
        )
        assert (
            self._classify(
                self._content_facts(
                    "pnpm-lock.yaml", codeberg_lock, codeberg_lock
                )
            )
            == []
        )
        major_values = (
            "codeberg.org/owner/repo/def456",
            "codeberg.org/other/repo/abc123",
            "codeberg.org/owner/other/abc123",
            "git.example.org/owner/repo/abc123",
        )
        for other_value in major_values:
            other = lock(other_value)
            for left, right in (
                (codeberg_lock, other),
                (other, codeberg_lock),
            ):
                classes = self._classify(
                    self._content_facts(
                        "pnpm-lock.yaml", left, right
                    )
                )
                assert "major_updates" in classes, (
                    other_value,
                    classes,
                )
                assert "unclassified" not in classes, (
                    other_value,
                    classes,
                )
        for bad_value in (
            "codeberg.org/owner/repo",
            "codeberg.org/owner/repo/",
            "codeberg.org//repo/abc123",
            "codeberg.org/owner/repo/abc 123",
        ):
            bad_lock = lock(bad_value)
            _, is_bad = auto_mode._parse_pnpm_content(bad_lock)
            assert is_bad is True, bad_value
            classes = self._classify(
                self._content_facts(
                    "pnpm-lock.yaml", codeberg_lock, bad_lock
                )
            )
            assert "unclassified" in classes, (bad_value, classes)
        packages_old = (
            "lockfileVersion: '9.0'\npackages:\n"
            "  codeberg.org/owner/repo/abc123: {}\n"
        )
        packages_new = packages_old.replace("abc123", "def456")
        pairs, bad = auto_mode._parse_pnpm_content(packages_old)
        assert bad is False
        assert pairs.get("codeberg.org/owner/repo") == [None]
        for left, right in (
            (packages_old, packages_new),
            (packages_new, packages_old),
        ):
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes

    def test_round33_h_rank_pair_non_shared_versions(self):
        def yarn(entries):
            return "".join(
                f"foo@{version}:\n"
                f'  version "{version}"\n'
                f'  resolved "{source}/foo-{version}.tgz"\n\n'
                for version, source in entries
            )

        yarn_old = yarn(
            [
                ("1.0.0", "https://good.example"),
                ("2.0.0", "https://good.example"),
                ("2.1.0", "https://evil.example"),
            ]
        )
        yarn_swap = yarn(
            [
                ("1.0.0", "https://good.example"),
                ("2.0.1", "https://evil.example"),
                ("2.1.1", "https://good.example"),
            ]
        )
        yarn_same = yarn(
            [
                ("1.0.0", "https://good.example"),
                ("2.0.1", "https://good.example"),
                ("2.1.1", "https://evil.example"),
            ]
        )
        for left, right in (
            (yarn_old, yarn_swap),
            (yarn_swap, yarn_old),
        ):
            classes = self._classify(
                self._content_facts("yarn.lock", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        for left, right in (
            (yarn_old, yarn_same),
            (yarn_same, yarn_old),
            (yarn_old, yarn_old),
        ):
            assert (
                self._classify(
                    self._content_facts("yarn.lock", left, right)
                )
                == []
            )

        def cargo(entries):
            return "version = 3\n" + "".join(
                f'[[package]]\nname = "serde"\n'
                f'version = "{version}"\nsource = "{source}"\n'
                for version, source in entries
            )

        cargo_old = cargo(
            [
                ("1.0.0", "registry+https://good.example/index"),
                ("2.0.0", "registry+https://good.example/index"),
                ("2.1.0", "registry+https://evil.example/index"),
            ]
        )
        cargo_swap = cargo(
            [
                ("1.0.0", "registry+https://good.example/index"),
                ("2.0.1", "registry+https://evil.example/index"),
                ("2.1.1", "registry+https://good.example/index"),
            ]
        )
        cargo_same = cargo(
            [
                ("1.0.0", "registry+https://good.example/index"),
                ("2.0.1", "registry+https://good.example/index"),
                ("2.1.1", "registry+https://evil.example/index"),
            ]
        )
        for left, right in (
            (cargo_old, cargo_swap),
            (cargo_swap, cargo_old),
        ):
            classes = self._classify(
                self._content_facts("Cargo.lock", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        for left, right in (
            (cargo_old, cargo_same),
            (cargo_same, cargo_old),
            (cargo_old, cargo_old),
        ):
            assert (
                self._classify(
                    self._content_facts("Cargo.lock", left, right)
                )
                == []
            )

    def test_round33_i_dotted_numeric_token_suffix(self):
        def npm_lock(version, resolved):
            return json.dumps(
                {
                    "lockfileVersion": 3,
                    "packages": {
                        "node_modules/foo": {
                            "version": version,
                            "resolved": resolved,
                        }
                    },
                }
            )

        old = npm_lock(
            "1.4.0",
            "https://registry.npmjs.org/foo/-/foo-1.4.0.0.1.tgz",
        )
        new = npm_lock(
            "1.4.1",
            "https://registry.npmjs.org/foo/-/foo-1.4.1.0.1.tgz",
        )
        for left, right in ((old, new), (new, old)):
            assert (
                self._classify(
                    self._content_facts(
                        "package-lock.json", left, right
                    )
                )
                == []
            )
        host_old = npm_lock(
            "1.4.0", "https://good.example/foo-1.4.0.0.1.tgz"
        )
        host_new = npm_lock(
            "1.4.1", "https://evil.example/foo-1.4.1.0.1.tgz"
        )
        for left, right in (
            (host_old, host_new),
            (host_new, host_old),
        ):
            classes = self._classify(
                self._content_facts("package-lock.json", left, right)
            )
            assert "major_updates" in classes
        suffix_new = npm_lock(
            "1.4.1",
            "https://registry.npmjs.org/foo/-/foo-1.4.1.0.2.tgz",
        )
        for left, right in ((old, suffix_new), (suffix_new, old)):
            classes = self._classify(
                self._content_facts("package-lock.json", left, right)
            )
            assert "major_updates" in classes
        v_old = npm_lock(
            "1.4.0",
            "https://registry.npmjs.org/foo/-/foo-v1.4.0.tgz",
        )
        v_new = npm_lock(
            "1.4.1",
            "https://registry.npmjs.org/foo/-/foo-v1.4.1.tgz",
        )
        for left, right in ((v_old, v_new), (v_new, v_old)):
            assert (
                self._classify(
                    self._content_facts(
                        "package-lock.json", left, right
                    )
                )
                == []
            )
        v_host_new = npm_lock(
            "1.4.1", "https://evil.example/foo/-/foo-v1.4.1.tgz"
        )
        for left, right in ((v_old, v_host_new), (v_host_new, v_old)):
            classes = self._classify(
                self._content_facts("package-lock.json", left, right)
            )
            assert "major_updates" in classes

    def test_round34_a_uv_and_pipfile_lock_artifact_hashes(self):
        def uv_lock(
            version="1.0.0",
            sdist_hash="sha256:S1",
            sdist_url=(
                "https://files.pythonhosted.org/packages/aa/bb/"
                "foo-1.0.0.tar.gz"
            ),
            wheel_hash="sha256:W1",
            wheel_url=(
                "https://files.pythonhosted.org/packages/cc/dd/"
                "foo-1.0.0-py3-none-any.whl"
            ),
            sdist_line=None,
            wheels_block=None,
        ):
            if sdist_line is None:
                sdist_line = (
                    f'sdist = {{ url = "{sdist_url}", '
                    f'hash = "{sdist_hash}", size = 42 }}\n'
                )
            if wheels_block is None:
                wheels_block = (
                    "wheels = [\n"
                    f'    {{ url = "{wheel_url}", hash = "{wheel_hash}", '
                    "size = 42 },\n"
                    "]\n"
                )
            return (
                "version = 1\n"
                "[[package]]\n"
                'name = "foo"\n'
                f'version = "{version}"\n'
                'source = { registry = "https://pypi.org/simple" }\n'
                + sdist_line
                + wheels_block
            )

        uv_old = uv_lock()
        assert auto_mode._parse_poetry_lock_content(uv_old, uv=True)[1] is False
        uv_bump = uv_lock(
            "1.0.1",
            "sha256:S2",
            (
                "https://files.pythonhosted.org/packages/ee/ff/"
                "foo-1.0.1.tar.gz"
            ),
            "sha256:W2",
            (
                "https://files.pythonhosted.org/packages/gg/hh/"
                "foo-1.0.1-py3-none-any.whl"
            ),
        )
        assert auto_mode._parse_poetry_lock_content(uv_bump, uv=True)[1] is False
        assert self._classify(
            self._content_facts("uv.lock", uv_old, uv_old)
        ) == []
        for left, right in ((uv_old, uv_bump), (uv_bump, uv_old)):
            assert (
                self._classify(
                    self._content_facts("uv.lock", left, right)
                )
                == []
            )
        uv_changes = (
            ("wheel hash", uv_lock(wheel_hash="sha256:W2")),
            ("sdist hash", uv_lock(sdist_hash="sha256:S2")),
            (
                "wheel host",
                uv_lock(
                    wheel_url=(
                        "https://evil.example/packages/cc/dd/"
                        "foo-1.0.0-py3-none-any.whl"
                    )
                ),
            ),
            (
                "sdist host",
                uv_lock(
                    sdist_url=(
                        "https://evil.example/packages/aa/bb/"
                        "foo-1.0.0.tar.gz"
                    )
                ),
            ),
            (
                "wheel scheme",
                uv_lock(
                    wheel_url=(
                        "http://files.pythonhosted.org/packages/cc/dd/"
                        "foo-1.0.0-py3-none-any.whl"
                    )
                ),
            ),
        )
        for tag, changed in uv_changes:
            for left, right in ((uv_old, changed), (changed, uv_old)):
                classes = self._classify(
                    self._content_facts("uv.lock", left, right)
                )
                assert "major_updates" in classes, tag
                assert "unclassified" not in classes, tag
        sdist_url = (
            "https://files.pythonhosted.org/packages/aa/bb/foo-1.0.0.tar.gz"
        )
        wheel_url = (
            "https://files.pythonhosted.org/packages/cc/dd/"
            "foo-1.0.0-py3-none-any.whl"
        )
        uv_malformed = (
            (
                "sdist missing hash",
                uv_lock(
                    sdist_line=f'sdist = {{ url = "{sdist_url}", size = 42 }}\n'
                ),
            ),
            (
                "sdist empty hash",
                uv_lock(
                    sdist_line=(
                        f'sdist = {{ url = "{sdist_url}", hash = "", '
                        "size = 42 }\n"
                    )
                ),
            ),
            (
                "sdist whitespace hash",
                uv_lock(
                    sdist_line=(
                        f'sdist = {{ url = "{sdist_url}", hash = "   ", '
                        "size = 42 }\n"
                    )
                ),
            ),
            (
                "sdist non-string hash",
                uv_lock(
                    sdist_line=(
                        f'sdist = {{ url = "{sdist_url}", hash = 42, '
                        "size = 42 }\n"
                    )
                ),
            ),
            (
                "sdist missing url",
                uv_lock(
                    sdist_line='sdist = { hash = "sha256:S1", size = 42 }\n'
                ),
            ),
            (
                "sdist empty url",
                uv_lock(
                    sdist_line=(
                        'sdist = { url = "", hash = "sha256:S1", '
                        "size = 42 }\n"
                    )
                ),
            ),
            (
                "sdist non-http url",
                uv_lock(
                    sdist_line=(
                        'sdist = { url = "ftp://files.pythonhosted.org/'
                        'foo-1.0.0.tar.gz", hash = "sha256:S1", '
                        "size = 42 }\n"
                    )
                ),
            ),
            (
                "sdist url without basename",
                uv_lock(
                    sdist_line=(
                        'sdist = { url = "https://files.pythonhosted.org/", '
                        'hash = "sha256:S1", size = 42 }\n'
                    )
                ),
            ),
            (
                "sdist non-dict",
                uv_lock(sdist_line='sdist = "x"\n'),
            ),
            (
                "wheels non-list",
                uv_lock(wheels_block='wheels = "x"\n'),
            ),
            (
                "wheel non-dict",
                uv_lock(wheels_block="wheels = [42]\n"),
            ),
            (
                "wheel missing hash",
                uv_lock(
                    wheels_block=(
                        f'wheels = [{{ url = "{wheel_url}", '
                        "size = 42 }]\n"
                    )
                ),
            ),
            (
                "wheel empty hash",
                uv_lock(
                    wheels_block=(
                        f'wheels = [{{ url = "{wheel_url}", hash = "", '
                        "size = 42 }]\n"
                    )
                ),
            ),
            (
                "wheel url without basename",
                uv_lock(
                    wheels_block=(
                        'wheels = [{ url = "https://evil.example", '
                        'hash = "sha256:W1", size = 42 }]\n'
                    )
                ),
            ),
            (
                "wheel negative size",
                uv_lock(
                    wheels_block=(
                        f'wheels = [{{ url = "{wheel_url}", '
                        'hash = "sha256:W1", size = -1 }]\n'
                    )
                ),
            ),
            (
                "wheel bool size",
                uv_lock(
                    wheels_block=(
                        f'wheels = [{{ url = "{wheel_url}", '
                        'hash = "sha256:W1", size = true }]\n'
                    )
                ),
            ),
            (
                "wheel string size",
                uv_lock(
                    wheels_block=(
                        f'wheels = [{{ url = "{wheel_url}", '
                        'hash = "sha256:W1", size = "42" }]\n'
                    )
                ),
            ),
        )
        for tag, content in uv_malformed:
            assert (
                auto_mode._parse_poetry_lock_content(content, uv=True)[1]
                is True
            ), tag
            classes = self._classify(
                self._content_facts("uv.lock", uv_old, content)
            )
            assert "unclassified" in classes, tag

        def pipfile_lock(default, develop=None):
            return json.dumps({"default": default, "develop": develop or {}})

        pip_old = pipfile_lock(
            {
                "foo": {
                    "version": "==1.0.0",
                    "hashes": ["sha256:AAA", "sha256:BBB"],
                }
            }
        )
        assert auto_mode._parse_pipfile_lock_content(pip_old)[1] is False
        pip_reordered = pipfile_lock(
            {
                "foo": {
                    "version": "==1.0.0",
                    "hashes": ["sha256:BBB", "sha256:AAA"],
                }
            }
        )
        pip_changed = pipfile_lock(
            {
                "foo": {
                    "version": "==1.0.0",
                    "hashes": ["sha256:CCC", "sha256:BBB"],
                }
            }
        )
        pip_shortened = pipfile_lock(
            {
                "foo": {
                    "version": "==1.0.0",
                    "hashes": ["sha256:AAA"],
                }
            }
        )
        pip_bumped = pipfile_lock(
            {
                "foo": {
                    "version": "==1.0.1",
                    "hashes": ["sha256:DDD"],
                }
            }
        )
        assert self._classify(
            self._content_facts("Pipfile.lock", pip_old, pip_old)
        ) == []
        for left, right in (
            (pip_old, pip_reordered),
            (pip_reordered, pip_old),
            (pip_old, pip_bumped),
            (pip_bumped, pip_old),
        ):
            assert (
                self._classify(
                    self._content_facts("Pipfile.lock", left, right)
                )
                == []
            )
        for tag, changed in (
            ("hash", pip_changed),
            ("shortened", pip_shortened),
        ):
            for left, right in ((pip_old, changed), (changed, pip_old)):
                classes = self._classify(
                    self._content_facts("Pipfile.lock", left, right)
                )
                assert "major_updates" in classes, tag
                assert "unclassified" not in classes, tag
        dev_old = pipfile_lock({}, {"foo": {"hashes": ["sha256:DEV1"]}})
        dev_new = pipfile_lock({}, {"foo": {"hashes": ["sha256:DEV2"]}})
        for left, right in ((dev_old, dev_new), (dev_new, dev_old)):
            classes = self._classify(
                self._content_facts("Pipfile.lock", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        assert (
            self._classify(
                self._content_facts("Pipfile.lock", dev_old, dev_old)
            )
            == []
        )
        malformed_pipfiles = (
            pipfile_lock(
                {"foo": {"version": "==1.0.0", "hashes": "sha256:AAA"}}
            ),
            pipfile_lock(
                {"foo": {"version": "==1.0.0", "hashes": [1]}}
            ),
            pipfile_lock(
                {"foo": {"version": "==1.0.0", "hashes": [""]}}
            ),
            pipfile_lock(
                {"foo": {"version": "==1.0.0", "hashes": ["   "]}}
            ),
        )
        for content in malformed_pipfiles:
            assert auto_mode._parse_pipfile_lock_content(content)[1] is True
            classes = self._classify(
                self._content_facts("Pipfile.lock", pip_old, content)
            )
            assert "unclassified" in classes

    def test_round34_b_pnpm_lockfile_version_required(self):
        v5 = (
            "lockfileVersion: '5.4'\npackages:\n"
            "  /foo/1.0.0:\n    resolution: {integrity: old}\n"
        )
        v6 = (
            "lockfileVersion: '6.0'\npackages:\n"
            "  /foo/1.0.0:\n    resolution: {integrity: old}\n"
        )
        v9 = (
            "lockfileVersion: '9.0'\n"
            "importers:\n  .:\n    dependencies:\n      foo:\n"
            "        specifier: ^1.0.0\n        version: 1.0.0\n"
            "packages:\n  foo@1.0.0:\n    resolution: {integrity: old}\n"
            "snapshots:\n  foo@1.0.0: {}\n"
        )
        for tag, content in (("v5", v5), ("v6", v6), ("v9", v9)):
            pairs, bad = auto_mode._parse_pnpm_content(content)
            assert bad is False, tag
            assert pairs, tag
            assert (
                self._classify(
                    self._content_facts("pnpm-lock.yaml", content, content)
                )
                == []
            ), tag
        mixed_v5 = (
            "lockfileVersion: '5.4'\n"
            "importers:\n  .:\n    dependencies:\n      foo:\n"
            "        specifier: ^1.0.0\n        version: 1.0.0\n"
            "dependencies:\n  bar: 1.0.0\n"
            "packages:\n  /foo/1.0.0: {}\n  /bar/1.0.0: {}\n"
        )
        mixed_v9 = v9.replace(
            "snapshots:\n",
            "dependencies:\n  bar: 1.0.0\nsnapshots:\n",
        )
        missing_cases = (
            ("missing v5", v5.replace("lockfileVersion: '5.4'\n", "")),
            ("missing v9", v9.replace("lockfileVersion: '9.0'\n", "")),
            ("missing v6", v6.replace("lockfileVersion: '6.0'\n", "")),
            ("mixed v5", mixed_v5),
            (
                "mixed v5 no version",
                mixed_v5.replace("lockfileVersion: '5.4'\n", ""),
            ),
            ("mixed v9", mixed_v9),
            (
                "mixed v9 no version",
                mixed_v9.replace("lockfileVersion: '9.0'\n", ""),
            ),
            (
                "null version",
                "lockfileVersion: null\npackages:\n  /foo/1.0.0: {}\n",
            ),
            (
                "version 7",
                "lockfileVersion: '7.0'\npackages:\n  foo@1.0.0: {}\n",
            ),
            (
                "version 8",
                "lockfileVersion: '8.0'\npackages:\n  foo@1.0.0: {}\n",
            ),
            (
                "version 10",
                "lockfileVersion: '10.0'\npackages:\n  foo@1.0.0: {}\n",
            ),
            (
                "version word",
                "lockfileVersion: 'unknown'\npackages:\n  foo@1.0.0: {}\n",
            ),
        )
        for tag, content in missing_cases:
            _, bad = auto_mode._parse_pnpm_content(content)
            assert bad is True, tag
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", v9, content)
            )
            assert "unclassified" in classes, tag

    def test_round34_c_pnpm_bare_version_peer_identity(self):
        def importer(value):
            return (
                "lockfileVersion: '9.0'\n"
                "importers:\n  .:\n    dependencies:\n      foo:\n"
                "        specifier: ^1.0.0\n"
                f"        version: {value}\n"
            )

        clean_pairs = (
            ("18.2.0(react@18.2.0)", "18.2.0(react@18.3.0)"),
            ("18.2.0(react@1.2.3.4)", "18.2.0(react@1.2.3.5)"),
            ("18.2.0(react@latest)", "18.2.0(react@next)"),
            ("18.2.0(react@18.2.0)", "18.3.0(react@18.2.0)"),
        )
        for old_value, new_value in clean_pairs:
            old, new = importer(old_value), importer(new_value)
            for left, right in ((old, new), (new, old)):
                assert (
                    self._classify(
                        self._content_facts("pnpm-lock.yaml", left, right)
                    )
                    == []
                ), (old_value, new_value)
        major_pairs = (
            ("18.2.0(react@18.2.0)", "18.2.0(vue@18.2.0)"),
            ("18.2.0(react@18.2.0)", "18.2.0"),
            ("18.2.0", "18.2.0(react@18.2.0)"),
            ("link:../a(react@18)", "link:../a(react@__peer__)"),
            ("link:../a(react@__peer__)", "link:../a(react@19)"),
        )
        for old_value, new_value in major_pairs:
            old, new = importer(old_value), importer(new_value)
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                assert "major_updates" in classes, (
                    old_value,
                    new_value,
                    classes,
                )
                assert "unclassified" not in classes, (
                    old_value,
                    new_value,
                    classes,
                )
        unchanged = importer("18.2.0(react@18.2.0)")
        assert (
            self._classify(
                self._content_facts("pnpm-lock.yaml", unchanged, unchanged)
            )
            == []
        )

    def test_round34_c_pnpm_package_and_snapshot_peer_identity(self):
        def package_lock(k1, k2, e1="1.0.0", e2="2.0.0"):
            return (
                "lockfileVersion: '9.0'\npackages:\n"
                "  bar@1.0.0: {}\n  bar@2.0.0: {}\n"
                f"  {k1}: {{}}\n  {k2}: {{}}\n"
                "snapshots:\n  bar@1.0.0: {}\n  bar@2.0.0: {}\n"
                f"  {k1}:\n    dependencies:\n      bar: {e1}\n"
                f"  {k2}:\n    dependencies:\n      bar: {e2}\n"
            )

        base = package_lock("foo@1.0.0(react@18)", "foo@1.1.0(react@18)")
        for tag, variant in (
            ("name", package_lock("foo@1.0.0(vue@18)", "foo@1.1.0(vue@18)")),
            ("presence", package_lock("foo@1.0.0", "foo@1.1.0")),
            (
                "literal",
                package_lock(
                    "foo@1.0.0(react@__peer__)",
                    "foo@1.1.0(react@__peer__)",
                ),
            ),
        ):
            for left, right in ((base, variant), (variant, base)):
                classes = self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                assert "major_updates" in classes, (tag, classes)
                assert "unclassified" not in classes, (tag, classes)
        version_only = package_lock(
            "foo@1.0.0(react@19)", "foo@1.1.0(react@19)"
        )
        for left, right in (
            (base, base),
            (base, version_only),
            (version_only, base),
        ):
            assert (
                self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                == []
            )

        def snapshot_lock(k1, k2, e1="1.0.0", e2="2.0.0"):
            return (
                "lockfileVersion: '9.0'\nsnapshots:\n"
                "  bar@1.0.0: {}\n  bar@2.0.0: {}\n"
                f"  {k1}:\n    dependencies:\n      bar: {e1}\n"
                f"  {k2}:\n    dependencies:\n      bar: {e2}\n"
            )

        snap_base = snapshot_lock(
            "foo@1.0.0(react@18)", "foo@1.1.0(react@18)"
        )
        snap_name = snapshot_lock(
            "foo@1.0.0(vue@18)", "foo@1.1.0(vue@18)"
        )
        snap_absent = snapshot_lock("foo@1.0.0", "foo@1.1.0")
        snap_version = snapshot_lock(
            "foo@1.0.0(react@19)", "foo@1.1.0(react@19)"
        )
        for variant in (snap_name, snap_absent):
            for left, right in ((snap_base, variant), (variant, snap_base)):
                classes = self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                assert "major_updates" in classes
                assert "unclassified" not in classes
        for left, right in (
            (snap_base, snap_base),
            (snap_base, snap_version),
            (snap_version, snap_base),
        ):
            assert (
                self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                == []
            )

    def test_round34_c_editable_requirement_query_and_fragment(self):
        for old_line, new_line in (
            ("-e ./a/pkg", "-e ./a/pkg?x=evil"),
            ("-e ./a/pkg", "-e ./a/pkg#frag"),
            ("--editable=./a/pkg?x=1", "--editable=./a/pkg?x=2"),
        ):
            for left, right in ((old_line, new_line), (new_line, old_line)):
                classes = self._classify(
                    self._content_facts(
                        "requirements.txt", left + "\n", right + "\n"
                    )
                )
                assert "major_updates" in classes, (left, right, classes)
                assert "unclassified" not in classes, (left, right, classes)
        for line in ("-e ./a/pkg", "-e ./a/pkg?x=1", "-e ./a/pkg#frag"):
            assert (
                self._classify(
                    self._content_facts(
                        "requirements.txt", line + "\n", line + "\n"
                    )
                )
                == []
            )
        for left, right in (
            ("-e ./a/pkg", "-e ./a/pkg/"),
            ("-e ./a/pkg/", "-e ./a/pkg"),
        ):
            assert (
                self._classify(
                    self._content_facts(
                        "requirements.txt", left + "\n", right + "\n"
                    )
                )
                == []
            )
        egg_old = "-e git+https://github.com/good/requests.git#egg=foo"
        egg_new = "-e git+https://github.com/good/requests.git#egg=bar"
        for left, right in ((egg_old, egg_new), (egg_new, egg_old)):
            classes = self._classify(
                self._content_facts(
                    "requirements.txt", left + "\n", right + "\n"
                )
            )
            assert "unclassified" in classes

    def test_round34_d_gomod_replace_literal_module_identity(self):
        def gomod(line):
            return (
                "module example.com/m\n\n"
                "go 1.22\n\n"
                "replace (\n"
                f"\t{line}\n"
                ")\n"
            )

        major_pairs = (
            ("example.com/a/v2 => ../a", "example.com/a/v3 => ../a"),
            ("example.com/a/v2 => ../a", "example.com/a => ../a"),
            ("example.com/a => ../a", "example.com/a/v2 => ../a"),
            ("example.com/a => ../a", "example.com/A => ../a"),
            ("example.com/a/v2 => ../a", "example.com/A/v2 => ../a"),
            (
                "example.com/a => example.com/fork/v2 v1.2.0",
                "example.com/a => example.com/fork/v3 v1.2.0",
            ),
            (
                "example.com/a => example.com/Fork v1.2.0",
                "example.com/a => example.com/fork v1.2.0",
            ),
        )
        for old_line, new_line in major_pairs:
            old, new = gomod(old_line), gomod(new_line)
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    self._content_facts("go.mod", left, right)
                )
                assert "major_updates" in classes, (
                    old_line,
                    new_line,
                    classes,
                )
                assert "unclassified" not in classes, (
                    old_line,
                    new_line,
                    classes,
                )
        clean_pairs = (
            ("example.com/a/v2 => ../a", "example.com/a/v2 => ../a/"),
            ("example.com/a => ./a", "example.com/a => ./a/"),
            (
                "example.com/a/v2 => example.com/fork/v2 v1.2.0",
                "example.com/a/v2 => example.com/fork/v2 v1.2.0",
            ),
        )
        for left_line, right_line in clean_pairs:
            old, new = gomod(left_line), gomod(right_line)
            for left, right in ((old, new), (new, old)):
                assert (
                    self._classify(
                        self._content_facts("go.mod", left, right)
                    )
                    == []
                ), (left_line, right_line)
        single = "module example.com/m\nreplace example.com/a => ../a\n"
        block = gomod("example.com/a => ../a")
        for left, right in ((single, block), (block, single)):
            assert (
                self._classify(
                    self._content_facts("go.mod", left, right)
                )
                == []
            )

    def test_round34_f_rank_pair_unequal_non_shared_counts(self):
        def yarn(entries):
            return "".join(
                f"foo@{version}:\n"
                f'  version "{version}"\n'
                f'  resolved "{source}/foo-{version}.tgz"\n\n'
                for version, source in entries
            )

        old = yarn(
            [
                ("2.0.0", "https://good.example"),
                ("2.1.0", "https://good.example"),
                ("2.2.0", "https://evil.example"),
            ]
        )
        swap = yarn(
            [
                ("2.0.1", "https://evil.example"),
                ("2.1.1", "https://good.example"),
            ]
        )
        for left, right in ((old, swap), (swap, old)):
            classes = self._classify(
                self._content_facts("yarn.lock", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes
        same_long = yarn(
            [
                ("2.0.0", "https://good.example"),
                ("2.1.0", "https://good.example"),
                ("2.2.0", "https://good.example"),
            ]
        )
        same_short = yarn(
            [
                ("2.0.1", "https://good.example"),
                ("2.1.1", "https://good.example"),
            ]
        )
        for left, right in (
            (same_long, same_short),
            (same_short, same_long),
            (old, old),
        ):
            assert (
                self._classify(
                    self._content_facts("yarn.lock", left, right)
                )
                == []
            )
        shared_old = yarn(
            [
                ("1.0.0", "https://good.example"),
                ("2.0.0", "https://good.example"),
                ("2.1.0", "https://good.example"),
                ("2.2.0", "https://evil.example"),
            ]
        )
        shared_swap = yarn(
            [
                ("1.0.0", "https://good.example"),
                ("2.0.1", "https://evil.example"),
                ("2.1.1", "https://good.example"),
            ]
        )
        for left, right in (
            (shared_old, shared_swap),
            (shared_swap, shared_old),
        ):
            classes = self._classify(
                self._content_facts("yarn.lock", left, right)
            )
            assert "major_updates" in classes
            assert "unclassified" not in classes

    def test_round34_g_cleanup_nitpicks(self):
        def npm_v2(*, packages=True, dependencies=True):
            doc = {"lockfileVersion": 2}
            entry = {
                "version": "1.0.0",
                "resolved": "https://r.example/foo-1.0.0.tgz",
                "integrity": "sha512-AAA",
            }
            if packages:
                doc["packages"] = {"node_modules/foo": dict(entry)}
            if dependencies:
                doc["dependencies"] = {"foo": dict(entry)}
            return json.dumps(doc)

        both = npm_v2()
        _, bad = auto_mode._parse_npm_lock_content(both)
        assert bad is False
        assert (
            self._classify(
                self._content_facts("package-lock.json", both, both)
            )
            == []
        )
        for tag, content in (
            ("packages only", npm_v2(dependencies=False)),
            ("dependencies only", npm_v2(packages=False)),
            ("neither", npm_v2(packages=False, dependencies=False)),
        ):
            _, bad = auto_mode._parse_npm_lock_content(content)
            assert bad is True, tag
            classes = self._classify(
                self._content_facts("package-lock.json", both, content)
            )
            assert "unclassified" in classes, tag
        prior_doc = auto_mode._npm_lock_prior_context.__doc__
        assert "link targets/entries" in prior_doc
        assert "link entries/targets" not in prior_doc
        assert auto_mode._parse_manifest_line(
            "-r ../base.txt", "requirements"
        ) == ([], False)
        assert not hasattr(auto_mode, "_UV_LOCAL_SOURCE_KEYS")

    def test_round35_a_pnpm_patch_hash_peer_identity_both_orders(self):
        def importer(value):
            return (
                "lockfileVersion: '9.0'\n"
                "importers:\n  .:\n    dependencies:\n      foo:\n"
                "        specifier: ^1.0.0\n"
                f"        version: {value}\n"
            )

        def key_lock(key, section="packages"):
            return (
                "lockfileVersion: '9.0'\n"
                f"{section}:\n  {key}: {{}}\n"
            )

        def expect_major(old, new, tag):
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                assert "major_updates" in classes, (tag, classes)
                assert "unclassified" not in classes, (tag, classes)

        def expect_clean(old, new, tag):
            for left, right in ((old, new), (new, old)):
                assert (
                    self._classify(
                        self._content_facts("pnpm-lock.yaml", left, right)
                    )
                    == []
                ), tag

        for old_value, new_value in (
            (
                "18.2.0(react@18)(patch_hash=abc)",
                "18.2.0(vue@18)(patch_hash=abc)",
            ),
            ("18.2.0(react@18)(patch_hash=abc)", "18.2.0(patch_hash=abc)"),
            ("18.2.0(patch_hash=abc)", "18.2.0(react@18)(patch_hash=abc)"),
            (
                "18.2.0(patch_hash=abc)(react@18)",
                "18.2.0(patch_hash=abc)(vue@18)",
            ),
            ("18.2.0(patch_hash=abc)(react@18)", "18.2.0(patch_hash=abc)"),
            (
                "18.2.0(react@18)(patch_hash=abc)",
                "18.2.0(react@18)(patch_hash=def)",
            ),
            (
                "18.2.0(patch_hash=abc)(react@18)",
                "18.2.0(patch_hash=abc)(react@18)(patch_hash=def)",
            ),
        ):
            expect_major(
                importer(old_value),
                importer(new_value),
                f"importer {old_value}->{new_value}",
            )
        for old_value, new_value in (
            (
                "18.2.0(react@18)(patch_hash=abc)",
                "18.2.0(react@19)(patch_hash=abc)",
            ),
            (
                "18.2.0(patch_hash=abc)(react@18)",
                "18.2.0(patch_hash=abc)(react@19)",
            ),
        ):
            expect_clean(
                importer(old_value),
                importer(new_value),
                f"importer peer-version {old_value}->{new_value}",
            )
        for old_value, new_value in (
            (
                "file:../lib(react@18)(patch_hash=abc)",
                "file:../lib(react@19)(patch_hash=abc)",
            ),
            (
                "file:../lib(patch_hash=abc)(react@18)",
                "file:../lib(patch_hash=abc)(react@19)",
            ),
        ):
            expect_clean(
                importer(old_value),
                importer(new_value),
                f"importer protocol peer-version {old_value}->{new_value}",
            )
        for old_value, new_value in (
            (
                "file:../lib(react@18)(patch_hash=abc)",
                "file:../lib(vue@18)(patch_hash=abc)",
            ),
            (
                "file:../lib(react@18)(patch_hash=abc)",
                "file:../lib(patch_hash=abc)",
            ),
            (
                "file:../lib(patch_hash=abc)(react@18)",
                "file:../lib(patch_hash=abc)(vue@18)",
            ),
            (
                "file:../lib(react@18)(patch_hash=abc)",
                "file:../lib(react@18)(patch_hash=def)",
            ),
        ):
            expect_major(
                importer(old_value),
                importer(new_value),
                f"importer protocol {old_value}->{new_value}",
            )

        for section in ("packages", "snapshots"):
            for old_key, new_key in (
                (
                    "foo@1.0.0(react@18)(patch_hash=abc)",
                    "foo@1.0.0(vue@18)(patch_hash=abc)",
                ),
                (
                    "foo@1.0.0(react@18)(patch_hash=abc)",
                    "foo@1.0.0(patch_hash=abc)",
                ),
                (
                    "foo@1.0.0(patch_hash=abc)(react@18)",
                    "foo@1.0.0(patch_hash=abc)(vue@18)",
                ),
                (
                    "foo@1.0.0(patch_hash=abc)(react@18)",
                    "foo@1.0.0(patch_hash=abc)",
                ),
                (
                    "foo@1.0.0(react@18)(patch_hash=abc)",
                    "foo@1.0.0(react@18)(patch_hash=def)",
                ),
                (
                    "foo@1.0.0(patch_hash=abc)(react@18)",
                    "foo@1.0.0(patch_hash=abc)(react@18)(patch_hash=def)",
                ),
            ):
                expect_major(
                    key_lock(old_key, section),
                    key_lock(new_key, section),
                    f"{section} {old_key}->{new_key}",
                )
            for old_key, new_key in (
                (
                    "foo@1.0.0(react@18)(patch_hash=abc)",
                    "foo@1.0.0(react@19)(patch_hash=abc)",
                ),
                (
                    "foo@1.0.0(patch_hash=abc)(react@18)",
                    "foo@1.0.0(patch_hash=abc)(react@19)",
                ),
            ):
                expect_clean(
                    key_lock(old_key, section),
                    key_lock(new_key, section),
                    f"{section} peer-version {old_key}->{new_key}",
                )

        for old_key, new_key in (
            (
                "foo@file:../lib(react@18)(patch_hash=abc)",
                "foo@file:../lib(react@19)(patch_hash=abc)",
            ),
            (
                "foo@file:../lib(patch_hash=abc)(react@18)",
                "foo@file:../lib(patch_hash=abc)(react@19)",
            ),
        ):
            expect_clean(
                key_lock(old_key),
                key_lock(new_key),
                f"protocol peer-version {old_key}->{new_key}",
            )
        for old_key, new_key in (
            (
                "foo@file:../lib(react@18)(patch_hash=abc)",
                "foo@file:../lib(vue@18)(patch_hash=abc)",
            ),
            (
                "foo@file:../lib(react@18)(patch_hash=abc)",
                "foo@file:../lib(patch_hash=abc)",
            ),
            (
                "foo@file:../lib(patch_hash=abc)(react@18)",
                "foo@file:../lib(patch_hash=abc)(vue@18)",
            ),
            (
                "foo@file:../lib(patch_hash=abc)(react@18)",
                "foo@file:../lib(patch_hash=abc)",
            ),
            (
                "foo@file:../lib(react@18)(patch_hash=abc)",
                "foo@file:../lib(react@18)(patch_hash=def)",
            ),
        ):
            expect_major(
                key_lock(old_key),
                key_lock(new_key),
                f"protocol {old_key}->{new_key}",
            )
        for value in (
            "file:../lib(react@18)(patch_hash=abc)",
            "file:../lib(patch_hash=abc)(react@18)",
        ):
            assert auto_mode._pnpm_strip_descriptor_peer_suffix(
                value
            ) == "file:../lib(patch_hash=abc)"
            expected = (
                "file:../lib(react@__peer__)(patch_hash=abc)"
                if value.startswith("file:../lib(react")
                else "file:../lib(patch_hash=abc)(react@__peer__)"
            )
            assert (
                auto_mode._pnpm_normalize_descriptor_peer_suffix(value)
                == expected
            )
        assert auto_mode._pnpm_patch_hash_sources(
            "1.0.0(react@18)(patch_hash=abc)"
        ) == ["patch_hash=abc"]
        assert auto_mode._pnpm_patch_hash_sources(
            "1.0.0(patch_hash=abc)(react@18)"
        ) == ["patch_hash=abc"]
        trailing_info = auto_mode._pnpm_package_header_info(
            "foo@1.0.0(react@18)(patch_hash=abc)"
        )
        leading_info = auto_mode._pnpm_package_header_info(
            "foo@1.0.0(patch_hash=abc)(react@18)"
        )
        assert trailing_info == leading_info
        assert "pnpm-peer:(react@__peer__)" in trailing_info[4]
        assert "patch_hash=abc" in trailing_info[4]

    def test_round35_b_pnpm_v9_snapshot_edge_peer_bump(self):
        def lock(
            react_version,
            react_edge,
            peer_version=None,
            peer_name="react",
            base_version="18.2.0",
            extra="",
        ):
            pv = peer_version if peer_version is not None else react_version
            return (
                "lockfileVersion: '9.0'\n"
                "importers:\n  .:\n    dependencies:\n"
                "      react:\n        specifier: ^18.2.0\n"
                f"        version: {react_version}\n"
                "      react-dom:\n        specifier: ^18.2.0\n"
                f"        version: {base_version}({peer_name}@{pv})\n"
                "packages:\n"
                f"  react@{react_version}: {{}}\n"
                f"  react-dom@{base_version}({peer_name}@{pv}):\n"
                "    peerDependencies:\n      react: ^18.2.0\n"
                "snapshots:\n"
                f"  react@{react_version}: {{}}\n"
                f"  react-dom@{base_version}({peer_name}@{pv}):\n"
                "    dependencies:\n"
                f"      {peer_name}: {react_edge}\n" + extra
            )

        old = lock("18.2.0", "18.2.0")
        for new in (
            lock("18.2.1", "18.2.1"),
            lock("18.3.0", "18.3.0"),
        ):
            for left, right in ((old, new), (new, old)):
                assert (
                    auto_mode._parse_pnpm_content(left)[1] is False
                )
                assert (
                    auto_mode._parse_pnpm_content(right)[1] is False
                )
                classes = self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                assert classes == [], classes
        wrong_edge = lock("18.2.1", "18.2.2")
        for left, right in (
            (old, wrong_edge),
            (wrong_edge, old),
        ):
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", left, right)
            )
            assert "unclassified" in classes, classes
        extra_old = lock(
            "18.2.0", "18.2.0", extra="      extra: 1.0.0\n"
        )
        extra_new = lock(
            "18.2.1", "18.2.1", extra="      extra: 2.0.0\n"
        )
        for left, right in (
            (extra_old, extra_new),
            (extra_new, extra_old),
        ):
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", left, right)
            )
            assert "unclassified" in classes, classes
        name_old = lock("18.2.0", "18.2.0", peer_name="react")
        name_new = lock(
            "18.2.0", "18.2.0", peer_version="18.2.0", peer_name="vue"
        )
        for left, right in ((name_old, name_new), (name_new, name_old)):
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", left, right)
            )
            assert "unclassified" in classes, classes
        bare_new = (
            "lockfileVersion: '9.0'\n"
            "packages:\n  react-dom@18.2.0: {}\n"
            "snapshots:\n  react-dom@18.2.0: {}\n"
        )
        old_with_peer = (
            "lockfileVersion: '9.0'\n"
            "packages:\n"
            "  react-dom@18.2.0(react@18.2.0): {}\n"
            "snapshots:\n"
            "  react-dom@18.2.0(react@18.2.0):\n"
            "    dependencies:\n      react: 18.2.0\n"
        )
        for left, right in (
            (old_with_peer, bare_new),
            (bare_new, old_with_peer),
        ):
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", left, right)
            )
            assert "unclassified" in classes, classes
        base_bump_old = lock(
            "18.2.0", "18.2.0", peer_version="18.2.0", base_version="18.2.0"
        )
        base_bump_new = lock(
            "18.2.0", "18.2.1", peer_version="18.2.0", base_version="18.2.1"
        )
        for left, right in (
            (base_bump_old, base_bump_new),
            (base_bump_new, base_bump_old),
        ):
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", left, right)
            )
            assert "unclassified" in classes, classes
        same_key_changed = lock("18.2.0", "18.2.1")
        for left, right in (
            (old, same_key_changed),
            (same_key_changed, old),
        ):
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", left, right)
            )
            assert "unclassified" in classes, classes

    def test_round35_c_uv_wheel_membership_on_version_bump(self):
        def uv_lock(version, wheel_specs, sdist_host="https://files.pythonhosted.org"):
            lines = [
                "version = 1\n[[package]]\nname = \"foo\"\n",
                f'version = "{version}"\n',
                'source = { registry = "https://pypi.org/simple" }\n',
                f'sdist = {{ url = "{sdist_host}/foo-{version}.tar.gz", '
                f'hash = "sha256:S{version}", size = 1 }}\n',
                "wheels = [\n",
            ]
            for index, (host, filename) in enumerate(wheel_specs):
                lines.append(
                    f'    {{ url = "{host}/{filename}", '
                    f'hash = "sha256:H{version}-{index}", size = 1 }},\n'
                )
            lines.append("]\n")
            return "".join(lines)

        host = "https://files.pythonhosted.org"
        old = uv_lock(
            "1.0.0",
            [
                (host, "foo-1.0.0-linux.whl"),
                (host, "foo-1.0.0-mac.whl"),
            ],
        )
        same = uv_lock(
            "1.0.1",
            [
                (host, "foo-1.0.1-linux.whl"),
                (host, "foo-1.0.1-mac.whl"),
            ],
        )
        added = uv_lock(
            "1.0.1",
            [
                (host, "foo-1.0.1-linux.whl"),
                (host, "foo-1.0.1-mac.whl"),
                (host, "foo-1.0.1-win.whl"),
            ],
        )
        dropped = uv_lock(
            "1.0.1",
            [(host, "foo-1.0.1-linux.whl")],
        )
        for tag, other in (
            ("same membership bump", same),
            ("added platform wheel", added),
            ("dropped platform wheel", dropped),
        ):
            assert auto_mode._parse_poetry_lock_content(
                other, uv=True
            )[1] is False, tag
            for left, right in ((old, other), (other, old)):
                classes = self._classify(
                    self._content_facts("uv.lock", left, right)
                )
                assert classes == [], (tag, classes)
        new_host = uv_lock(
            "1.0.1",
            [
                (host, "foo-1.0.1-linux.whl"),
                (host, "foo-1.0.1-mac.whl"),
                ("https://evil.example", "foo-1.0.1-win.whl"),
            ],
        )
        host_change = uv_lock(
            "1.0.1",
            [
                ("https://evil.example", "foo-1.0.1-linux.whl"),
                (host, "foo-1.0.1-mac.whl"),
            ],
        )
        scheme_change = uv_lock(
            "1.0.1",
            [
                ("http://files.pythonhosted.org", "foo-1.0.1-linux.whl"),
                (host, "foo-1.0.1-mac.whl"),
            ],
        )
        renamed = uv_lock(
            "1.0.1",
            [
                (host, "evil-1.0.1-linux.whl"),
                (host, "foo-1.0.1-mac.whl"),
            ],
        )
        same_version_added = uv_lock(
            "1.0.0",
            [
                (host, "foo-1.0.0-linux.whl"),
                (host, "foo-1.0.0-mac.whl"),
                (host, "foo-1.0.0-win.whl"),
            ],
        )
        same_version_hash = uv_lock(
            "1.0.0",
            [
                (host, "foo-1.0.0-linux.whl"),
                (host, "foo-1.0.0-mac.whl"),
            ],
        ).replace("H1.0.0-0", "H1.0.0-X")
        for tag, other in (
            ("new host addition", new_host),
            ("common host change", host_change),
            ("common scheme change", scheme_change),
            ("common filename change", renamed),
            ("same-version membership change", same_version_added),
            ("same-version hash change", same_version_hash),
        ):
            for left, right in ((old, other), (other, old)):
                classes = self._classify(
                    self._content_facts("uv.lock", left, right)
                )
                assert "major_updates" in classes, (tag, classes)
                assert "unclassified" not in classes, (tag, classes)

    def test_round35_d_pnpm_overrides_and_checksum_scalars(self):
        def lock(
            overrides=None,
            pnpm_checksum=None,
            ext_checksum=None,
            hook=None,
            version="'9.0'",
        ):
            lines = [f"lockfileVersion: {version}\n"]
            if pnpm_checksum is not None:
                lines.append(f"pnpmfileChecksum: {pnpm_checksum}\n")
            if ext_checksum is not None:
                lines.append(
                    f"packageExtensionsChecksum: {ext_checksum}\n"
                )
            if hook is not None:
                lines.append(
                    f"untrackedPnpmfileReadPackageHook: {hook}\n"
                )
            if overrides is not None:
                lines.append("overrides:\n")
                for key, value in overrides:
                    lines.append(f"  {key}: {value}\n")
            lines.append("packages:\n  foo@1.0.0: {}\n")
            return "".join(lines)

        base = lock(
            overrides=[("foo", "1.0.0"), ("'bar@^1.0.0'", "2.0.0")],
            pnpm_checksum="sha256-AAA",
            ext_checksum="sha256-EXT",
            hook="true",
        )
        pairs, bad = auto_mode._parse_pnpm_content(base)
        assert bad is False
        assert "overrides" in pairs.source_tables
        assert "pnpmScalars" in pairs.source_tables
        assert "foo" in pairs.source_tables["overrides"]
        assert "pnpmfilechecksum" in pairs.source_tables["pnpmScalars"]
        assert "sha256-AAA" in pairs.source_tables["pnpmScalars"]
        assert self._classify(
            self._content_facts("pnpm-lock.yaml", base, base)
        ) == []
        reordered = lock(
            overrides=[("'bar@^1.0.0'", "2.0.0"), ("foo", "1.0.0")],
            pnpm_checksum="sha256-AAA",
            ext_checksum="sha256-EXT",
            hook="true",
        )
        for left, right in ((base, reordered), (reordered, base)):
            assert (
                self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                == []
            )
        major_cases = (
            (
                "override value",
                lock(
                    overrides=[
                        ("foo", "2.0.0"),
                        ("'bar@^1.0.0'", "2.0.0"),
                    ],
                    pnpm_checksum="sha256-AAA",
                    ext_checksum="sha256-EXT",
                    hook="true",
                ),
            ),
            (
                "override key",
                lock(
                    overrides=[
                        ("baz", "1.0.0"),
                        ("'bar@^1.0.0'", "2.0.0"),
                    ],
                    pnpm_checksum="sha256-AAA",
                    ext_checksum="sha256-EXT",
                    hook="true",
                ),
            ),
            (
                "override added",
                lock(
                    overrides=[
                        ("foo", "1.0.0"),
                        ("'bar@^1.0.0'", "2.0.0"),
                        ("extra", "1.0.0"),
                    ],
                    pnpm_checksum="sha256-AAA",
                    ext_checksum="sha256-EXT",
                    hook="true",
                ),
            ),
            (
                "override removed",
                lock(
                    overrides=[("foo", "1.0.0")],
                    pnpm_checksum="sha256-AAA",
                    ext_checksum="sha256-EXT",
                    hook="true",
                ),
            ),
            (
                "pnpmfileChecksum",
                lock(
                    overrides=[
                        ("foo", "1.0.0"),
                        ("'bar@^1.0.0'", "2.0.0"),
                    ],
                    pnpm_checksum="sha256-BBB",
                    ext_checksum="sha256-EXT",
                    hook="true",
                ),
            ),
            (
                "packageExtensionsChecksum",
                lock(
                    overrides=[
                        ("foo", "1.0.0"),
                        ("'bar@^1.0.0'", "2.0.0"),
                    ],
                    pnpm_checksum="sha256-AAA",
                    ext_checksum="sha256-EXT2",
                    hook="true",
                ),
            ),
            (
                "untracked hook",
                lock(
                    overrides=[
                        ("foo", "1.0.0"),
                        ("'bar@^1.0.0'", "2.0.0"),
                    ],
                    pnpm_checksum="sha256-AAA",
                    ext_checksum="sha256-EXT",
                    hook="false",
                ),
            ),
            (
                "checksum removed",
                lock(
                    overrides=[
                        ("foo", "1.0.0"),
                        ("'bar@^1.0.0'", "2.0.0"),
                    ],
                    pnpm_checksum=None,
                    ext_checksum="sha256-EXT",
                    hook="true",
                ),
            ),
            (
                "lockfileVersion value",
                lock(
                    overrides=[
                        ("foo", "1.0.0"),
                        ("'bar@^1.0.0'", "2.0.0"),
                    ],
                    pnpm_checksum="sha256-AAA",
                    ext_checksum="sha256-EXT",
                    hook="true",
                    version="'9.1'",
                ),
            ),
        )
        for tag, changed in major_cases:
            assert auto_mode._parse_pnpm_content(changed)[1] is False, tag
            for left, right in ((base, changed), (changed, base)):
                classes = self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                assert "major_updates" in classes, (tag, classes)
                assert "unclassified" not in classes, (tag, classes)
        malformed_cases = (
            (
                "overrides flow map",
                "lockfileVersion: '9.0'\noverrides: {foo: 2.0.0}\n"
                "packages:\n  foo@1.0.0: {}\n",
            ),
            (
                "overrides nested value",
                "lockfileVersion: '9.0'\noverrides:\n  foo:\n"
                "packages:\n  foo@1.0.0: {}\n",
            ),
            (
                "overrides flow value",
                "lockfileVersion: '9.0'\noverrides:\n  foo: [1.0.0]\n"
                "packages:\n  foo@1.0.0: {}\n",
            ),
            (
                "pnpmfileChecksum flow",
                "lockfileVersion: '9.0'\npnpmfileChecksum: {a: 1}\n"
                "packages:\n  foo@1.0.0: {}\n",
            ),
            (
                "pnpmfileChecksum block",
                "lockfileVersion: '9.0'\npnpmfileChecksum:\n  a: 1\n"
                "packages:\n  foo@1.0.0: {}\n",
            ),
            (
                "hook list",
                "lockfileVersion: '9.0'\n"
                "untrackedPnpmfileReadPackageHook: [true]\n"
                "packages:\n  foo@1.0.0: {}\n",
            ),
        )
        for tag, content in malformed_cases:
            assert auto_mode._parse_pnpm_content(content)[1] is True, tag
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", base, content)
            )
            assert "unclassified" in classes, (tag, classes)

    def test_round35_e_docstring_and_manifest_helper_cleanup(self):
        doc = auto_mode.select_next.__doc__ or ""
        assert "non-`pr:` merge-ready item key" in doc
        for name in ("main-red:", "climb:", "create:", "issue:"):
            assert name in doc, name
        assert "non-open merge-ready issue PR numbers" not in doc
        helper = auto_mode._manifest_pairs_for_lines
        code = helper.__code__
        assert code.co_argcount == 2
        assert code.co_varnames[: code.co_argcount] == ("lines", "kind")
        assert helper(["django==4.2"], "requirements") == (
            {"django": ["4.2"]},
            False,
        )

    def test_round36_b_pnpm_catalog_source_provenance(self):
        def lock(value):
            return (
                "lockfileVersion: '9.0'\n"
                "catalogs:\n"
                "  default:\n"
                f"    foo: {value}\n"
            )

        def multi(entries):
            lines = ["lockfileVersion: '9.0'", "catalogs:", "  default:"]
            for key, value in entries:
                lines.append(f"    {key}: {value}")
            return "\n".join(lines) + "\n"

        for old_value, new_value in (
            ("npm:bar@1.0.0", "npm:baz@1.0.0"),
            ("^1.0.0", "npm:bar@1.0.0"),
            ("npm:bar@1.0.0", "^1.0.0"),
            (
                "patch:pkg@1.0.0#../a.patch",
                "patch:pkg@1.0.0#../b.patch",
            ),
            ("github:owner/repo#v1", "github:other/repo#v1"),
        ):
            old, new = lock(old_value), lock(new_value)
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                assert "major_updates" in classes, (
                    old_value,
                    new_value,
                    classes,
                )
                assert "unclassified" not in classes, (
                    old_value,
                    new_value,
                    classes,
                )
        for old_value, new_value in (
            ("npm:bar@1.0.0", "npm:bar@1.1.0"),
            ("patch:pkg@1.0.0#../a.patch", "patch:pkg@1.1.0#../a.patch"),
            ("1.0.0", "1.1.0"),
            ("^1.0.0", "1.0.0"),
        ):
            old, new = lock(old_value), lock(new_value)
            for left, right in ((old, new), (new, old)):
                assert (
                    self._classify(
                        self._content_facts("pnpm-lock.yaml", left, right)
                    )
                    == []
                ), (old_value, new_value)
        reordered_old = multi(
            [("foo", "npm:bar@1.0.0"), ("baz", "^1.0.0")]
        )
        reordered_new = multi(
            [("baz", "^1.0.0"), ("foo", "npm:bar@1.0.0")]
        )
        for left, right in (
            (reordered_old, reordered_new),
            (reordered_new, reordered_old),
        ):
            assert (
                self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                == []
            )

    def test_round36_c_pnpm_edge_version_literal_only(self):
        def lock(react_version, edge, base_version="18.2.0"):
            return (
                "lockfileVersion: '9.0'\n"
                "importers:\n  .:\n    dependencies:\n"
                "      react:\n        specifier: ^18.2.0\n"
                f"        version: {react_version}\n"
                "      react-dom:\n        specifier: ^18.2.0\n"
                f"        version: {base_version}(react@{react_version})\n"
                "packages:\n"
                f"  react@{react_version}: {{}}\n"
                f"  react-dom@{base_version}(react@{react_version}):\n"
                "    peerDependencies:\n      react: ^18.2.0\n"
                "snapshots:\n"
                f"  react@{react_version}: {{}}\n"
                f"  react-dom@{base_version}(react@{react_version}):\n"
                "    dependencies:\n"
                f"      react: {edge}\n"
            )

        old = lock("18.2.0", "18.2.0")
        for edge in ("18.2.1", "v18.2.1", "18.2.1+build.1"):
            new = lock("18.2.1", edge)
            for left, right in ((old, new), (new, old)):
                assert (
                    self._classify(
                        self._content_facts("pnpm-lock.yaml", left, right)
                    )
                    == []
                ), edge
        for edge in (
            "npm:evil@18.2.1",
            "^18.2.1",
            "~18.2.1",
            ">=18.2.1",
            "file:../evil",
            "link:../evil",
            "18.2.1-beta",
            "18.2.1 || 18.2.2",
        ):
            new = lock("18.2.1", edge)
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                assert "unclassified" in classes, (edge, classes)
                assert "major_updates" not in classes, (edge, classes)
        tail_old = lock("18.2.0", "18.2.0|patch_hash=abc")
        tail_same = lock("18.2.1", "18.2.1|patch_hash=abc")
        for left, right in ((tail_old, tail_same), (tail_same, tail_old)):
            assert (
                self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                == []
            )
        for edge in ("18.2.1|patch_hash=def", "18.2.1|evil"):
            new = lock("18.2.1", edge)
            for left, right in ((tail_old, new), (new, tail_old)):
                classes = self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                assert "unclassified" in classes, (edge, classes)

    def test_round36_d_pnpm_digit_leading_peer_names(self):
        def importer(value):
            return (
                "lockfileVersion: '9.0'\n"
                "importers:\n  .:\n    dependencies:\n      foo:\n"
                "        specifier: ^1.0.0\n"
                f"        version: {value}\n"
            )

        def key_lock(key, section="packages"):
            return (
                "lockfileVersion: '9.0'\n"
                f"{section}:\n  {key}: {{}}\n"
            )

        for old_value, new_value in (
            (
                "1.0.0(3d-force-graph@18)",
                "1.0.0(2captcha@18)",
            ),
            ("1.0.0(3d-force-graph@18)", "1.0.0"),
            (
                "1.0.0(@scope/3d@18)",
                "1.0.0(@scope/4d@18)",
            ),
        ):
            old, new = importer(old_value), importer(new_value)
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                assert "major_updates" in classes, (
                    old_value,
                    new_value,
                    classes,
                )
                assert "unclassified" not in classes, (
                    old_value,
                    new_value,
                    classes,
                )
        for old_value, new_value in (
            (
                "1.0.0(3d-force-graph@18)",
                "1.0.0(3d-force-graph@19)",
            ),
            ("1.0.0(foo~bar@18)", "1.0.0(foo~bar@19)"),
        ):
            old, new = importer(old_value), importer(new_value)
            for left, right in ((old, new), (new, old)):
                assert (
                    self._classify(
                        self._content_facts("pnpm-lock.yaml", left, right)
                    )
                    == []
                ), (old_value, new_value)
        for section in ("packages", "snapshots"):
            for old_key, new_key in (
                (
                    "foo@1.0.0(3d-force-graph@18)",
                    "foo@1.0.0(2captcha@18)",
                ),
                ("foo@1.0.0(3d-force-graph@18)", "foo@1.0.0"),
            ):
                old = key_lock(old_key, section)
                new = key_lock(new_key, section)
                for left, right in ((old, new), (new, old)):
                    classes = self._classify(
                        self._content_facts(
                            "pnpm-lock.yaml", left, right
                        )
                    )
                    assert "major_updates" in classes, (
                        section,
                        old_key,
                        new_key,
                        classes,
                    )
                    assert "unclassified" not in classes, (
                        section,
                        old_key,
                        new_key,
                        classes,
                    )

    def test_round36_e_pnpm_patch_hash_unified_parser(self):
        def importer(value):
            return (
                "lockfileVersion: '9.0'\n"
                "importers:\n  .:\n    dependencies:\n      foo:\n"
                "        specifier: ^1.0.0\n"
                f"        version: {value}\n"
            )

        def key_lock(key, section="packages"):
            return (
                "lockfileVersion: '9.0'\n"
                f"{section}:\n  {key}: {{}}\n"
            )

        assert auto_mode._pnpm_patch_hash_sources(
            "18.2.0(react@18)(patch_hash=abc )"
        ) == ["patch_hash=abc"]
        assert auto_mode._pnpm_patch_hash_sources(
            "18.2.0( patch_hash=abc )"
        ) == ["patch_hash=abc"]
        assert auto_mode._pnpm_is_patch_hash_inner("patch_hash=abc ")
        assert auto_mode._pnpm_strip_descriptor_peer_suffix(
            "file:../lib(react@18)(patch_hash=abc )"
        ) == "file:../lib(patch_hash=abc)"
        assert auto_mode._pnpm_normalize_descriptor_peer_suffix(
            "file:../lib(react@18)(patch_hash=abc )"
        ) == "file:../lib(react@__peer__)(patch_hash=abc)"
        assert auto_mode._pnpm_package_header_info(
            "foo@1.0.0(react@18)(patch_hash=abc )"
        ) == auto_mode._pnpm_package_header_info(
            "foo@1.0.0(react@18)(patch_hash=abc)"
        )
        for old, new in (
            (
                importer("18.2.0(react@18)(patch_hash=abc )"),
                importer("18.2.0(react@18)(patch_hash=xyz )"),
            ),
            (
                importer("file:../lib(react@18)(patch_hash=abc )"),
                importer("file:../lib(react@18)(patch_hash=xyz )"),
            ),
            (
                key_lock("foo@1.0.0(react@18)(patch_hash=abc )"),
                key_lock("foo@1.0.0(react@18)(patch_hash=xyz )"),
            ),
            (
                key_lock(
                    "foo@1.0.0(react@18)(patch_hash=abc )",
                    "snapshots",
                ),
                key_lock(
                    "foo@1.0.0(react@18)(patch_hash=xyz )",
                    "snapshots",
                ),
            ),
        ):
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                assert "major_updates" in classes, classes
                assert "unclassified" not in classes, classes
        for old, new in (
            (
                importer("18.2.0(react@18)(patch_hash=abc )"),
                importer("18.2.0(react@18)(patch_hash=abc)"),
            ),
            (
                importer("file:../lib(react@18)(patch_hash=abc )"),
                importer("file:../lib(react@18)(patch_hash=abc)"),
            ),
            (
                key_lock("foo@1.0.0(react@18)(patch_hash=abc )"),
                key_lock("foo@1.0.0(react@18)(patch_hash=abc)"),
            ),
        ):
            for left, right in ((old, new), (new, old)):
                assert (
                    self._classify(
                        self._content_facts("pnpm-lock.yaml", left, right)
                    )
                    == []
                )

    def test_round36_f_uv_distribution_prefix_on_bump(self):
        def uv_lock(version, wheels, package="foo"):
            lines = [
                "version = 1\n[[package]]\n",
                f'name = "{package}"\n',
                f'version = "{version}"\n',
                'source = { registry = "https://pypi.org/simple" }\n',
                f'sdist = {{ url = "https://files.pythonhosted.org/'
                f'{package.replace("-", "_")}-{version}.tar.gz", '
                f'hash = "sha256:S{version}", size = 1 }}\n',
                "wheels = [\n",
            ]
            for index, (host, filename) in enumerate(wheels):
                lines.append(
                    f'    {{ url = "{host}/{filename}", '
                    f'hash = "sha256:H{version}-{index}", size = 1 }},\n'
                )
            lines.append("]\n")
            return "".join(lines)

        host = "https://files.pythonhosted.org"
        old = uv_lock(
            "1.0.0",
            [
                (host, "foo-1.0.0-linux.whl"),
                (host, "foo-1.0.0-mac.whl"),
            ],
        )
        good_added = uv_lock(
            "1.0.1",
            [
                (host, "foo-1.0.1-linux.whl"),
                (host, "foo-1.0.1-mac.whl"),
                (host, "foo-1.0.1-win.whl"),
            ],
        )
        evil_added = uv_lock(
            "1.0.1",
            [
                (host, "foo-1.0.1-linux.whl"),
                (host, "foo-1.0.1-mac.whl"),
                (host, "evil-1.0.1-win.whl"),
            ],
        )
        good_dropped = uv_lock(
            "1.0.1",
            [(host, "foo-1.0.1-linux.whl")],
        )
        for tag, new in (
            ("added platform wheel", good_added),
            ("dropped platform wheel", good_dropped),
        ):
            for left, right in ((old, new), (new, old)):
                assert (
                    self._classify(
                        self._content_facts("uv.lock", left, right)
                    )
                    == []
                ), (tag, right)
        for left, right in (
            (old, evil_added),
            (evil_added, old),
        ):
            classes = self._classify(
                self._content_facts("uv.lock", left, right)
            )
            assert "major_updates" in classes, classes
            assert "unclassified" not in classes, classes
        old_with_evil = uv_lock(
            "1.0.0",
            [
                (host, "foo-1.0.0-linux.whl"),
                (host, "evil-1.0.0-win.whl"),
            ],
        )
        dropped_evil = uv_lock(
            "1.0.1",
            [(host, "foo-1.0.1-linux.whl")],
        )
        for left, right in (
            (old_with_evil, dropped_evil),
            (dropped_evil, old_with_evil),
        ):
            classes = self._classify(
                self._content_facts("uv.lock", left, right)
            )
            assert "major_updates" in classes, classes
            assert "unclassified" not in classes, classes
        hyphen_old = uv_lock(
            "2.0.0",
            [(host, "foo_bar-2.0.0-linux.whl")],
            package="foo-bar",
        )
        hyphen_new = uv_lock(
            "2.0.1",
            [
                (host, "foo_bar-2.0.1-linux.whl"),
                (host, "foo_bar-2.0.1-win.whl"),
            ],
            package="foo-bar",
        )
        for left, right in (
            (hyphen_old, hyphen_new),
            (hyphen_new, hyphen_old),
        ):
            assert (
                self._classify(
                    self._content_facts("uv.lock", left, right)
                )
                == []
            )

    def test_round36_g_artifact_allowance_scoped_to_uv(self):
        def npm_lock(entries):
            packages = {"": {"name": "x"}}
            for index, (version, resolved) in enumerate(entries):
                path = (
                    "node_modules/foo"
                    if index == 0
                    else f"node_modules/a{index}/node_modules/foo"
                )
                packages[path] = {
                    "version": version,
                    "resolved": resolved,
                    "integrity": f"sha512-{index}",
                }
            return json.dumps(
                {"name": "x", "lockfileVersion": 3, "packages": packages}
            )

        host = "https://files.pythonhosted.org"
        crafted_old = npm_lock(
            [("1.0.0", f"artifact:{host}/foo-1.0.0-linux.whl")]
        )
        crafted_new = npm_lock(
            [
                ("1.0.1", f"artifact:{host}/foo-1.0.1-linux.whl"),
                ("1.0.1", f"artifact:{host}/foo-1.0.1-win.whl"),
            ]
        )
        for left, right in (
            (crafted_old, crafted_new),
            (crafted_new, crafted_old),
        ):
            classes = self._classify(
                self._content_facts("package-lock.json", left, right)
            )
            assert "major_updates" in classes, classes
            assert "unclassified" not in classes, classes
        plain_old = npm_lock(
            [("1.0.0", f"{host}/foo-1.0.0-linux.whl")]
        )
        plain_new = npm_lock(
            [
                ("1.0.1", f"{host}/foo-1.0.1-linux.whl"),
                ("1.0.1", f"{host}/foo-1.0.1-win.whl"),
            ]
        )
        for left, right in (
            (plain_old, plain_new),
            (plain_new, plain_old),
        ):
            classes = self._classify(
                self._content_facts("package-lock.json", left, right)
            )
            assert "major_updates" in classes, classes
        parsed_npm, bad = auto_mode._parse_npm_lock_content(
            crafted_old
        )
        assert bad is False
        assert parsed_npm.uv_artifact_provenance is False
        uv_old = (
            "version = 1\n[[package]]\n"
            'name = "foo"\nversion = "1.0.0"\n'
            'source = { registry = "https://pypi.org/simple" }\n'
            f'sdist = {{ url = "{host}/foo-1.0.0.tar.gz", '
            'hash = "sha256:S1", size = 1 }\n'
            "wheels = [\n"
            f'    {{ url = "{host}/foo-1.0.0-linux.whl", '
            'hash = "sha256:H1", size = 1 },\n'
            "]\n"
        )
        uv_new = (
            "version = 1\n[[package]]\n"
            'name = "foo"\nversion = "1.0.1"\n'
            'source = { registry = "https://pypi.org/simple" }\n'
            f'sdist = {{ url = "{host}/foo-1.0.1.tar.gz", '
            'hash = "sha256:S2", size = 1 }\n'
            "wheels = [\n"
            f'    {{ url = "{host}/foo-1.0.1-linux.whl", '
            'hash = "sha256:H2", size = 1 },\n'
            f'    {{ url = "{host}/foo-1.0.1-win.whl", '
            'hash = "sha256:H3", size = 1 },\n'
            "]\n"
        )
        parsed_uv, bad = auto_mode._parse_poetry_lock_content(
            uv_old, uv=True
        )
        assert bad is False
        assert parsed_uv.uv_artifact_provenance is True
        for left, right in ((uv_old, uv_new), (uv_new, uv_old)):
            assert (
                self._classify(
                    self._content_facts("uv.lock", left, right)
                )
                == []
            )

    def test_round36_h_pnpm_empty_scalar_header_rejected(self):
        base = (
            "lockfileVersion: '9.0'\n"
            "packages:\n"
            "  foo@1.0.0: {}\n"
        )
        for header in (
            "pnpmfileChecksum:",
            "packageExtensionsChecksum:",
            "untrackedPnpmfileReadPackageHook:",
        ):
            malformed = (
                "lockfileVersion: '9.0'\n"
                f"{header}\n"
                "packages:\n"
                "  foo@1.0.0: {}\n"
            )
            assert auto_mode._parse_pnpm_content(malformed)[1] is True, header
            for left, right in (
                (base, malformed),
                (malformed, base),
            ):
                classes = self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                assert "unclassified" in classes, (header, classes)

    def test_round36_i_editable_requirement_directory_change_major(self):
        for old_line, new_line in (
            ("-e ../libA", "-e ../libB"),
            ("-e ../libA", "-e ../libC/pkg"),
            ("--editable=../libA", "--editable=../libB"),
        ):
            for left, right in ((old_line, new_line), (new_line, old_line)):
                classes = self._classify(
                    self._content_facts(
                        "requirements.txt", left + "\n", right + "\n"
                    )
                )
                assert "major_updates" in classes, (
                    left,
                    right,
                    classes,
                )
                assert "unclassified" not in classes, (
                    left,
                    right,
                    classes,
                )
        old_combo = "django==4.2\n-e ../libA\n"
        new_combo = "django==4.2\n-e ../libB\n"
        for left, right in (
            (old_combo, new_combo),
            (new_combo, old_combo),
        ):
            classes = self._classify(
                self._content_facts("requirements.txt", left, right)
            )
            assert "major_updates" in classes, classes
            assert "unclassified" not in classes, classes
        for old_line, new_line in (
            ("-e ../libA", "-e ../libA/"),
            ("-e ./a/pkg", "-e a/pkg"),
        ):
            for left, right in ((old_line, new_line), (new_line, old_line)):
                assert (
                    self._classify(
                        self._content_facts(
                            "requirements.txt", left + "\n", right + "\n"
                        )
                    )
                    == []
                ), (left, right)
        old_doc = (
            '[project]\nname = "x"\n'
            'dependencies = ["-e ../libA"]\n'
        )
        new_doc = (
            '[project]\nname = "x"\n'
            'dependencies = ["-e ../libB"]\n'
        )
        for left, right in ((old_doc, new_doc), (new_doc, old_doc)):
            classes = self._classify(
                self._content_facts("app/pyproject.toml", left, right)
            )
            assert "major_updates" in classes, classes
            assert "unclassified" not in classes, classes
        git_old = (
            "-e git+https://github.com/good/requests.git#egg=foo\n"
        )
        git_new = (
            "-e git+https://github.com/good/requests.git#egg=bar\n"
        )
        classes = self._classify(
            self._content_facts("requirements.txt", git_old, git_new)
        )
        assert "unclassified" in classes, classes

    def test_round37_c_pnpm_catalogs_real_shape(self):
        def lock(specifier="^1.0.0", version="1.0.0"):
            return (
                "lockfileVersion: '9.0'\n"
                "catalogs:\n"
                "  default:\n"
                "    foo:\n"
                f"      specifier: {specifier}\n"
                f"      version: {version}\n"
            )

        base = lock()
        pairs, bad = auto_mode._parse_pnpm_content(base)
        assert bad is False
        assert pairs["foo"] == ["1.0.0"]
        assert json.loads(pairs.source_tables["catalogs"]) == {
            "default": {
                "foo": {"specifier": "^1.0.0", "version": "1.0.0"}
            }
        }
        assert (
            self._classify(
                self._content_facts("pnpm-lock.yaml", base, base)
            )
            == []
        )
        for old_args, new_args in (
            (("^1.0.0", "1.0.0"), ("^1.1.0", "1.1.0")),
            (("^1.0.0", "1.0.0"), ("^1.0.0", "1.0.1")),
            (("npm:bar@^1.0.0", "1.0.0"), ("npm:bar@^1.0.0", "1.0.1")),
        ):
            old = lock(*old_args)
            new = lock(*new_args)
            for left, right in ((old, new), (new, old)):
                assert (
                    self._classify(
                        self._content_facts(
                            "pnpm-lock.yaml", left, right
                        )
                    )
                    == []
                ), (old_args, new_args)
        for old_args, new_args in (
            (
                ("npm:bar@^1.0.0", "1.0.0"),
                ("npm:baz@^1.0.0", "1.0.0"),
            ),
            (
                ("patch:pkg@1.0.0#../a.patch", "1.0.0"),
                ("patch:pkg@1.0.0#../b.patch", "1.0.0"),
            ),
        ):
            old = lock(*old_args)
            new = lock(*new_args)
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    self._content_facts("pnpm-lock.yaml", left, right)
                )
                assert "major_updates" in classes, (old_args, new_args, classes)
                assert "unclassified" not in classes, (
                    old_args,
                    new_args,
                    classes,
                )
        malformed = (
            "lockfileVersion: '9.0'\ncatalogs:\n  default:\n    foo:\n"
            "      specifier: ^1.0.0\n",
            "lockfileVersion: '9.0'\ncatalogs:\n  default:\n    foo:\n"
            "      version: 1.0.0\n",
            "lockfileVersion: '9.0'\ncatalogs:\n  default:\n    foo:\n"
            "      specifier: ^1.0.0\n      version: 1.0.0\n"
            "      extra: x\n",
            "lockfileVersion: '9.0'\ncatalogs:\n  default:\n    foo:\n"
            "      specifier: ^1.0.0\n      version: {a: b}\n",
        )
        for bad_lock in malformed:
            _, bad = auto_mode._parse_pnpm_content(bad_lock)
            assert bad is True, bad_lock
            classes = self._classify(
                self._content_facts("pnpm-lock.yaml", base, bad_lock)
            )
            assert "unclassified" in classes, (bad_lock, classes)

    def test_round37_d_npm_hoisted_transitive_aliases(self):
        def lock(
            version="4.2.3",
            *,
            declare=True,
            root_declare=False,
            nested=False,
            self_declare=False,
        ):
            if nested:
                packages = {
                    "": {
                        "dependencies": (
                            {"alias": "npm:real@^1.0.0"}
                            if root_declare
                            else {}
                        )
                    },
                    "node_modules/parent": {"version": "1.0.0"},
                    "node_modules/parent/node_modules/alias": {
                        "name": "real",
                        "version": version,
                    },
                }
                return json.dumps(
                    {"lockfileVersion": 3, "packages": packages}
                )
            packages = {
                "": {
                    "dependencies": (
                        {
                            "string-width-cjs": "npm:string-width@^4.2.0"
                        }
                        if root_declare
                        else {}
                    )
                },
                "node_modules/@isaacs/cliui": {
                    "version": "8.0.2",
                    **(
                        {
                            "dependencies": {
                                "string-width-cjs": (
                                    "npm:string-width@^4.2.0"
                                )
                            }
                        }
                        if declare
                        else {}
                    ),
                },
                "node_modules/string-width-cjs": {
                    "name": "string-width",
                    "version": version,
                    **(
                        {
                            "dependencies": {
                                "string-width-cjs": (
                                    "npm:string-width@^4.2.0"
                                )
                            }
                        }
                        if self_declare
                        else {}
                    ),
                },
            }
            return json.dumps({"lockfileVersion": 3, "packages": packages})

        old = lock("4.2.3")
        new = lock("4.2.4")
        pairs, bad = auto_mode._parse_npm_lock_content(old)
        assert bad is False
        assert pairs["string-width"] == ["4.2.3"]
        for left, right in ((old, old), (old, new), (new, old)):
            assert (
                self._classify(
                    self._content_facts("package-lock.json", left, right)
                )
                == []
            )
        forged_old = lock("4.2.3", declare=False)
        forged_new = lock("4.2.4", declare=False)
        assert auto_mode._parse_npm_lock_content(forged_new)[1] is True
        for left, right in (
            (forged_old, forged_old),
            (forged_old, forged_new),
        ):
            classes = self._classify(
                self._content_facts("package-lock.json", left, right)
            )
            assert "unclassified" in classes, (left, right, classes)
        root_fallback_old = lock("1.0.0", root_declare=True, nested=True)
        root_fallback_new = lock("1.0.0", root_declare=True, nested=True)
        assert auto_mode._parse_npm_lock_content(root_fallback_old)[1] is True
        assert (
            "unclassified"
            in self._classify(
                self._content_facts(
                    "package-lock.json",
                    root_fallback_old,
                    root_fallback_new,
                )
            )
        )
        self_old = lock("4.2.3", declare=False, self_declare=True)
        self_new = lock("4.2.4", declare=False, self_declare=True)
        assert auto_mode._parse_npm_lock_content(self_old)[1] is True
        classes = self._classify(
            self._content_facts("package-lock.json", self_old, self_new)
        )
        assert "unclassified" in classes, classes

    def test_round37_e_peer_bump_matching_bounded(self):
        n = 9
        old_keys = [
            f"foo@1.0.0(react@{index}.0.0)"
            for index in range(1, n + 1)
        ]
        new_keys = [
            f"foo@1.0.0(react@{index}.0.0)"
            for index in range(10, 10 + n)
        ]
        old_edges = {
            key: {"react": key.split("(react@", 1)[1][:-1]}
            for key in old_keys
        }
        new_edges = {
            key: {"react": key.split("(react@", 1)[1][:-1]}
            for key in new_keys
        }
        started = time.monotonic()
        assert auto_mode._edge_key_sets_explained_by_peer_bump(
            old_edges, new_edges, set(old_keys), set(new_keys)
        ) is True
        incompatible = dict(new_edges)
        bad_key = new_keys[-1]
        incompatible[bad_key] = {
            "react": bad_key.split("(react@", 1)[1][:-1],
            "extra": "1.0.0",
        }
        assert auto_mode._edge_key_sets_explained_by_peer_bump(
            old_edges, incompatible, set(old_keys), set(new_keys)
        ) is False
        elapsed = time.monotonic() - started
        assert elapsed < 2.0, elapsed

    def test_round37_h_boundary_path_matching_is_case_insensitive(self):
        def classify_path(path, old="x\n", new="x\n", **policy_overrides):
            facts = self._content_facts(path, old, new)
            return auto_mode.classify_boundary(
                facts, _policy(**policy_overrides)
            )

        assert "releases" in classify_path("changelog.md")
        assert "ci_scripts_instructions" in classify_path(
            "Pact-Plugin/Scripts/auto_mode.py"
        )
        assert "secrets" in classify_path("Secrets/Key.PEM")
        assert "data_deletion_or_migration" in classify_path(
            "Migrations/Add.sql"
        )
        assert "permissions" in classify_path(
            ".CLAUDE/SETTINGS.LOCAL.JSON"
        )
        assert "judges" in classify_path(
            "Pact-Plugin/Commands/Auto-Mode.md",
            judges=["pact-plugin/commands/**"],
        )
        assert "policy_extra" in classify_path(
            "Docs/Guide.md", boundary_extra_paths=["docs/**"]
        )
        assert "ci_scripts_instructions" in classify_path(
            ".Pact/Auto-Mode.Toml"
        )
        assert auto_mode._is_test_path("Tests/Foo.py") is True
        major = classify_path(
            "PACKAGE.JSON",
            '{"dependencies":{"foo":"1.0.0"}}',
            '{"dependencies":{"foo":"2.0.0"}}',
        )
        assert "major_updates" in major, major
        assert "unclassified" not in major, major
        checks = [{"name": "src", "paths": ["src/**"], "run": "true"}]
        assert auto_mode.apply_check_paths(checks, ["src/app.py"])
        assert auto_mode.apply_check_paths(checks, ["SRC/app.py"]) == []
        assert auto_mode.glob_match("src/**", "SRC/app.py") is False


class TestCollectDiffFactsFailClosed:
    class _Proc:
        def __init__(self, returncode=0, stdout=b""):
            self.returncode = returncode
            self.stdout = stdout
            self.stderr = b""

    def test_git_fact_error_is_captured_as_unclassified(self, monkeypatch, tmp_path):
        def raising(*args, **kwargs):
            raise auto_mode.FactError("ref_unreadable", "injected diff failure")

        monkeypatch.setattr(auto_mode, "_git", raising)
        facts = auto_mode._collect_diff_facts(tmp_path, "a" * 40, "b" * 40)
        assert "injected diff failure" in facts["diff_error"]
        assert auto_mode.classify_boundary(facts, _policy()) == ["unclassified"]

    def test_nonzero_diff_exit_is_captured_as_unclassified(self, monkeypatch, tmp_path):
        monkeypatch.setattr(
            auto_mode, "_git", lambda *args, **kwargs: self._Proc(returncode=1)
        )
        facts = auto_mode._collect_diff_facts(tmp_path, "a" * 40, "b" * 40)
        assert facts["diff_error"] == "git diff exited non-zero"
        assert "unclassified" in auto_mode.classify_boundary(facts, _policy())

    def test_parse_errors_are_captured_as_unclassified(self, monkeypatch, tmp_path):
        raw = b":100644 100644 " + b"a" * 40 + b" " + b"b" * 40 + b" M\0src/a.py\0"
        numstat = b"1\t0\tsrc/a.py\0"
        unified = (
            b"diff --git a/src/a.py b/src/a.py\n"
            b"--- a/src/a.py\n"
            b"+++ b/src/a.py\n"
            b"@@ -0,0 +1,1 @@\n+x\n"
        )

        def fake_bad_numstat(repo, args, **kwargs):
            if "--raw" in args:
                return self._Proc(stdout=raw)
            if "--numstat" in args:
                return self._Proc(stdout=b"not-a-numstat\0")
            return self._Proc(stdout=unified)

        monkeypatch.setattr(auto_mode, "_git", fake_bad_numstat)
        facts = auto_mode._collect_diff_facts(tmp_path, "a" * 40, "b" * 40)
        assert "numstat parse error" in facts["diff_error"]
        assert "unclassified" in auto_mode.classify_boundary(facts, _policy())

        def fake_bad_unified(repo, args, **kwargs):
            if "--raw" in args:
                return self._Proc(stdout=raw)
            if "--numstat" in args:
                return self._Proc(stdout=numstat)
            return self._Proc(stdout=b"@@ -1,2 +1,1 @@\n-a\n")

        monkeypatch.setattr(auto_mode, "_git", fake_bad_unified)
        facts = auto_mode._collect_diff_facts(tmp_path, "a" * 40, "b" * 40)
        assert "unified diff parse error" in facts["diff_error"]
        assert "unclassified" in auto_mode.classify_boundary(facts, _policy())

    def test_malformed_raw_diff_is_captured_as_unclassified(self, monkeypatch, tmp_path):
        raw = b"garbage\0"
        numstat = b"1\t0\tsrc/a.py\0"
        unified = (
            b"diff --git a/src/a.py b/src/a.py\n"
            b"--- a/src/a.py\n"
            b"+++ b/src/a.py\n"
            b"@@ -0,0 +1,1 @@\n+x\n"
        )

        def fake_git(repo, args, **kwargs):
            if "--raw" in args:
                return self._Proc(stdout=raw)
            if "--numstat" in args:
                return self._Proc(stdout=numstat)
            return self._Proc(stdout=unified)

        monkeypatch.setattr(auto_mode, "_git", fake_git)
        facts = auto_mode._collect_diff_facts(tmp_path, "a" * 40, "b" * 40)
        assert "raw diff parse error" in facts["diff_error"]
        assert "unclassified" in auto_mode.classify_boundary(facts, _policy())

    def _manifest_diff_procs(self):
        raw = b":100644 100644 " + b"a" * 40 + b" " + b"b" * 40 + b" M\0package.json\0"
        numstat = b"1\t1\tpackage.json\0"
        unified = (
            b"diff --git a/package.json b/package.json\n"
            b"--- a/package.json\n"
            b"+++ b/package.json\n"
            b"@@ -1 +1 @@\n"
            b'-\"foo\": \"^1.0.0\"\n'
            b'+\"foo\": \"^2.0.0\"\n'
        )
        return raw, numstat, unified

    def test_diff_commands_harden_ext_diff_textconv_and_prefixes(
        self, monkeypatch, tmp_path
    ):
        raw, numstat, unified = self._manifest_diff_procs()
        seen = []

        def fake_git(repo, args, **kwargs):
            seen.append(tuple(args))
            if args[0] in ("cat-file", "show"):
                return self._Proc(returncode=1)
            if "--raw" in args:
                return self._Proc(stdout=raw)
            if "--numstat" in args:
                return self._Proc(stdout=numstat)
            return self._Proc(stdout=unified)

        monkeypatch.setattr(auto_mode, "_git", fake_git)
        auto_mode._collect_diff_facts(tmp_path, "a" * 40, "b" * 40)
        diff_calls = [args for args in seen if args and args[0] == "diff"]
        assert len(diff_calls) == 3
        for args in diff_calls:
            for flag in (
                "--no-ext-diff",
                "--no-textconv",
                "--src-prefix=a/",
                "--dst-prefix=b/",
            ):
                assert flag in args, args

    def test_manifest_blobs_are_fetched_and_compared_structurally(
        self, monkeypatch, tmp_path
    ):
        raw, numstat, unified = self._manifest_diff_procs()
        seen = []
        old_content = b'{"dependencies":{"foo":"^1.0.0"}}'
        new_content = b'{"dependencies":{"foo":"^2.0.0"}}'

        def fake_git(repo, args, **kwargs):
            seen.append(tuple(args))
            if args[0] == "cat-file":
                spec = args[2]
                if spec.startswith("a" * 40 + ":"):
                    return self._Proc(stdout=str(len(old_content)).encode())
                if spec.startswith("b" * 40 + ":"):
                    return self._Proc(stdout=str(len(new_content)).encode())
                return self._Proc(returncode=1)
            if args[0] == "show":
                if args[1].startswith("a" * 40 + ":"):
                    return self._Proc(stdout=old_content)
                if args[1].startswith("b" * 40 + ":"):
                    return self._Proc(stdout=new_content)
                return self._Proc(returncode=1)
            if "--raw" in args:
                return self._Proc(stdout=raw)
            if "--numstat" in args:
                return self._Proc(stdout=numstat)
            return self._Proc(stdout=unified)

        monkeypatch.setattr(auto_mode, "_git", fake_git)
        facts = auto_mode._collect_diff_facts(tmp_path, "a" * 40, "b" * 40)
        entry = facts["manifest_contents"]["package.json"]
        assert entry["old"] == old_content.decode()
        assert entry["new"] == new_content.decode()
        assert entry["old_error"] is None and entry["new_error"] is None
        size_call = ("cat-file", "-s", "a" * 40 + ":package.json")
        show_call = ("show", "a" * 40 + ":package.json")
        assert size_call in seen and show_call in seen
        assert seen.index(size_call) < seen.index(show_call)
        classes = auto_mode.classify_boundary(facts, _policy())
        assert "major_updates" in classes
        assert "unclassified" not in classes

    def test_manifest_blob_failures_fail_closed(self, monkeypatch, tmp_path):
        raw, numstat, unified = self._manifest_diff_procs()

        def fake_unreadable(repo, args, **kwargs):
            if args[0] in ("cat-file", "show"):
                return self._Proc(returncode=1)
            if "--raw" in args:
                return self._Proc(stdout=raw)
            if "--numstat" in args:
                return self._Proc(stdout=numstat)
            return self._Proc(stdout=unified)

        monkeypatch.setattr(auto_mode, "_git", fake_unreadable)
        facts = auto_mode._collect_diff_facts(tmp_path, "a" * 40, "b" * 40)
        assert "unclassified" in auto_mode.classify_boundary(facts, _policy())

        show_calls = []
        old_content = b'{"dependencies":{"foo":"^1.0.0"}}'

        def fake_oversize(repo, args, **kwargs):
            if args[0] == "cat-file":
                spec = args[2]
                if spec.startswith("a" * 40 + ":"):
                    return self._Proc(stdout=str(len(old_content)).encode())
                return self._Proc(
                    stdout=str(auto_mode._MAX_MANIFEST_BLOB_BYTES + 1).encode()
                )
            if args[0] == "show":
                show_calls.append(args[1])
                if args[1].startswith("a" * 40 + ":"):
                    return self._Proc(stdout=old_content)
                return self._Proc(stdout=b"x" * 100)
            if "--raw" in args:
                return self._Proc(stdout=raw)
            if "--numstat" in args:
                return self._Proc(stdout=numstat)
            return self._Proc(stdout=unified)

        monkeypatch.setattr(auto_mode, "_git", fake_oversize)
        facts = auto_mode._collect_diff_facts(tmp_path, "a" * 40, "b" * 40)
        entry = facts["manifest_contents"]["package.json"]
        assert "size cap" in entry["new_error"]
        assert ("show", "b" * 40 + ":package.json") not in show_calls
        assert "unclassified" in auto_mode.classify_boundary(facts, _policy())

        def fake_bad_size(repo, args, **kwargs):
            if args[0] == "cat-file":
                return self._Proc(stdout=b"not-a-size")
            if "--raw" in args:
                return self._Proc(stdout=raw)
            if "--numstat" in args:
                return self._Proc(stdout=numstat)
            return self._Proc(stdout=unified)

        monkeypatch.setattr(auto_mode, "_git", fake_bad_size)
        facts = auto_mode._collect_diff_facts(tmp_path, "a" * 40, "b" * 40)
        assert (
            facts["manifest_contents"]["package.json"]["new_error"]
            == "manifest blob size unreadable"
        )
        assert "unclassified" in auto_mode.classify_boundary(facts, _policy())


class TestHolderFallback:
    def test_current_holder_uses_getpass_then_env(self, monkeypatch):
        def raising_gh(*args, **kwargs):
            raise auto_mode.FactError("gh_unreadable", "injected gh failure")

        monkeypatch.setattr(auto_mode, "_gh_json", raising_gh)
        monkeypatch.setattr(auto_mode.getpass, "getuser", lambda: "os-user")
        assert auto_mode._current_holder(Path(".")) == "os-user"

        def raising_getuser():
            raise RuntimeError("no passwd entry")

        monkeypatch.setattr(auto_mode.getpass, "getuser", raising_getuser)
        monkeypatch.setenv("USER", "env-user")
        assert auto_mode._current_holder(Path(".")) == "env-user"


class TestAnswerLockOrdering:
    def test_cmd_answer_reads_ledger_while_holding_lock(self, tmp_path, monkeypatch):
        root = tmp_path / "state"
        root.mkdir()
        (root / "ledger.jsonl").write_text(
            json.dumps(
                {
                    "v": 1,
                    "event": "job",
                    "at": T0,
                    "job_id": "j1",
                    "item_key": "issue:1",
                }
            )
            + "\n",
            encoding="utf-8",
        )

        class Ctx:
            def state_root(self):
                return root

        class Args:
            item = "issue:1"
            text = "go ahead"

        original = auto_mode.read_ledger
        held_during_read = []

        def probe(root_arg):
            try:
                with open(root_arg / "lock", "r+b") as handle:
                    try:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        held = True
                    else:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                        held = False
            except FileNotFoundError:
                held = False
            held_during_read.append(held)
            return original(root_arg)

        monkeypatch.setattr(auto_mode, "read_ledger", probe)
        payload, code = auto_mode.cmd_answer(Ctx(), Args())
        assert code == 0
        assert payload == {"item_key": "issue:1", "answered": True}
        assert held_during_read == [True]
        rows = original(root)
        assert rows[-1]["event"] == "answer"
        assert rows[-1]["item_key"] == "issue:1"
        assert rows[-1]["text"] == "go ahead"


class TestRound35FMutationGaps:
    def test_round35_f_wide_peer_version_regex(self):
        def importer(value):
            return (
                "lockfileVersion: '9.0'\n"
                "importers:\n  .:\n    dependencies:\n      foo:\n"
                "        specifier: ^1.0.0\n"
                f"        version: {value}\n"
            )

        for left_value, right_value in (
            ("18.2.0(react@1.2.3.4)", "18.2.0(react@1.2.3.5)"),
            ("18.2.0(react@latest)", "18.2.0(react@next)"),
        ):
            left, right = importer(left_value), importer(right_value)
            for a, b in ((left, right), (right, left)):
                assert auto_mode.classify_boundary(
                    _content_facts("pnpm-lock.yaml", a, b), _policy()
                ) == []
        for left_value, right_value in (
            ("18.2.0(react@1.2.3.4)", "18.2.0(vue@1.2.3.4)"),
            ("18.2.0(react@latest)", "18.2.0(vue@latest)"),
        ):
            left, right = importer(left_value), importer(right_value)
            for a, b in ((left, right), (right, left)):
                classes = auto_mode.classify_boundary(
                    _content_facts("pnpm-lock.yaml", a, b), _policy()
                )
                assert "major_updates" in classes, (
                    left_value,
                    right_value,
                    classes,
                )
                assert "unclassified" not in classes

    def test_round35_f_security_motion_guard_with_alerts_source(self):
        pr = {
            "number": 9,
            "title": "PR 9",
            "author": "michael-wojcik",
            "headRefOid": "h" * 40,
            "baseRefName": "main",
        }
        alert = {"id": "1", "source": "dependabot", "title": "D"}
        item_key = "security:alert:dependabot:1"
        ledger = [
            _job(job_id="j1", item_key=item_key, motion="security", pr=9),
            _row("job-end", job_id="j1", outcome="merge-ready"),
            _row(
                "gate",
                pr=9,
                decision="deny",
                head_sha="h" * 40,
                base_sha="b" * 40,
                policy_sha="p" * 40,
            ),
            _row(
                "park",
                item_key=item_key,
                needs="owner",
                tried="t",
                recommendation="r",
                at="2026-12-26T12:05:00Z",
            ),
            _row(
                "answer",
                item_key=item_key,
                text="proceed",
                at="2026-12-26T12:10:00Z",
            ),
        ]

        def select(policy, alerts):
            return auto_mode.select_next(
                policy,
                _main_health(),
                "b" * 40,
                [],
                [pr],
                alerts,
                {9: ["src/a.py"]},
                ledger,
                policy_sha="p" * 40,
                default_branch="main",
            )

        disabled = select(
            _policy(motions=["backlog", "stack"], security_source="alerts"),
            [alert],
        )
        assert disabled["action"] == "start"
        assert disabled["item"]["item_key"] == "pr:9"
        assert not any(
            entry["item_key"] == "pr:9"
            and entry["reason"] == "origin_answered"
            for entry in disabled["skipped"]
        )
        enabled = select(
            _policy(
                motions=["security", "backlog", "stack"],
                security_source="alerts",
            ),
            [alert],
        )
        assert enabled["action"] == "none"
        assert enabled["reason"] == "nothing_actionable"
        resolved = select(
            _policy(
                motions=["security", "backlog", "stack"],
                security_source="alerts",
            ),
            [],
        )
        assert resolved["action"] == "start"
        assert resolved["item"]["item_key"] == "pr:9"

    def test_round35_f_build_observation_merged_closed_pr_state(
        self, monkeypatch
    ):
        class Ctx:
            repo = Path(".")

            def repo_info(self):
                return {
                    "owner": "owner",
                    "repo": "repo",
                    "default_branch": "main",
                    "slug": "owner/repo",
                    "host": "github.com",
                }

        views = {
            9: {"state": "CLOSED", "mergedAt": "2026-12-26T12:00:00Z"},
            10: {"mergedAt": "2026-12-26T12:00:00Z"},
            11: {"state": "CLOSED", "mergedAt": None},
        }
        queried = []

        def fake_pr_view(repo, number, fields, code=None):
            queried.append((number, fields))
            return dict(views[number])

        monkeypatch.setattr(auto_mode, "_gh_base_tip", lambda *a, **k: "tip")
        monkeypatch.setattr(auto_mode, "_fetch_check_runs", lambda *a, **k: [])
        monkeypatch.setattr(auto_mode, "_fetch_open_issues", lambda *a, **k: [])
        monkeypatch.setattr(auto_mode, "_fetch_open_prs", lambda *a, **k: [])
        monkeypatch.setattr(auto_mode, "_gh_pr_view", fake_pr_view)
        policy = {"effective": _policy(motions=["create"]), "policy_sha": "p" * 40}
        ledger = [
            _job(job_id="j1", item_key="create:one", motion="create", pr=9),
            _row("job-end", job_id="j1", outcome="merge-ready"),
            _job(job_id="j2", item_key="climb:perf", motion="climb", pr=10),
            _row("job-end", job_id="j2", outcome="merge-ready"),
            _job(job_id="j3", item_key="main-red:abc", motion="main-red", pr=11),
            _row("job-end", job_id="j3", outcome="merge-ready"),
        ]
        observation = auto_mode.build_observation(Ctx(), policy, ledger)
        assert observation["pr_states"] == {
            9: "MERGED",
            10: "MERGED",
            11: "CLOSED",
        }
        assert sorted(number for number, _fields in queried) == [9, 10, 11]
        assert all(fields == "state,mergedAt" for _number, fields in queried)


class TestRound36KMutationGaps:
    def test_round36_k_a_patch_hash_snapshot_peer_bump(self):
        def lock(react_version, peer_version, patch_hash="abc"):
            key = (
                f"react-dom@18.2.0(react@{peer_version})"
                f"(patch_hash={patch_hash})"
            )
            return (
                "lockfileVersion: '9.0'\n"
                "importers:\n  .:\n    dependencies:\n"
                "      react:\n        specifier: ^18.2.0\n"
                f"        version: {react_version}\n"
                "      react-dom:\n        specifier: ^18.2.0\n"
                f"        version: {key}\n"
                "packages:\n"
                f"  react@{react_version}: {{}}\n"
                f"  {key}: {{}}\n"
                "snapshots:\n"
                f"  react@{react_version}: {{}}\n"
                f"  {key}:\n"
                "    dependencies:\n"
                f"      react: {react_version}\n"
            )

        old = lock("18.2.0", "18.2.0", "abc")
        bumped = lock("18.2.1", "18.2.1", "abc")
        for left, right in ((old, bumped), (bumped, old)):
            assert auto_mode._parse_pnpm_content(left)[1] is False
            assert auto_mode._parse_pnpm_content(right)[1] is False
            classes = auto_mode.classify_boundary(
                _content_facts("pnpm-lock.yaml", left, right), _policy()
            )
            assert classes == [], classes

        patch_changed = lock("18.2.1", "18.2.1", "def")
        for left, right in ((old, patch_changed), (patch_changed, old)):
            classes = auto_mode.classify_boundary(
                _content_facts("pnpm-lock.yaml", left, right), _policy()
            )
            assert "major_updates" in classes, classes
            assert "unclassified" not in classes, classes

    def test_round36_k_b_simultaneous_base_and_peer_bump(self):
        def lock(base_version, peer_version, edge):
            return (
                "lockfileVersion: '9.0'\n"
                "packages:\n"
                f"  react@{peer_version}: {{}}\n"
                f"  react-dom@{base_version}(react@{peer_version}): {{}}\n"
                "snapshots:\n"
                f"  react@{peer_version}: {{}}\n"
                f"  react-dom@{base_version}(react@{peer_version}):\n"
                "    dependencies:\n"
                f"      react: {edge}\n"
            )

        old = lock("18.2.0", "18.2.0", "18.2.0")
        bumped = lock("18.2.1", "18.2.1", "18.2.1")
        for left, right in ((old, bumped), (bumped, old)):
            assert auto_mode._parse_pnpm_content(left)[1] is False
            assert auto_mode._parse_pnpm_content(right)[1] is False
            classes = auto_mode.classify_boundary(
                _content_facts("pnpm-lock.yaml", left, right), _policy()
            )
            assert "unclassified" in classes, classes

    def test_round36_k_c_uv_wheel_scheme_change_on_bump(self):
        def uv_lock(version, wheel_specs):
            lines = [
                "version = 1\n[[package]]\nname = \"foo\"\n",
                f'version = "{version}"\n',
                'source = { registry = "https://pypi.org/simple" }\n',
                f'sdist = {{ url = "https://files.pythonhosted.org/foo-{version}.tar.gz", '
                f'hash = "sha256:S{version}", size = 1 }}\n',
                "wheels = [\n",
            ]
            for index, (host, filename) in enumerate(wheel_specs):
                lines.append(
                    f'    {{ url = "{host}/{filename}", '
                    f'hash = "sha256:H{version}-{index}", size = 1 }},\n'
                )
            lines.append("]\n")
            return "".join(lines)

        https = "https://files.pythonhosted.org"
        http = "http://files.pythonhosted.org"
        base = uv_lock(
            "1.0.0",
            [(https, "foo-1.0.0-linux.whl"), (https, "foo-1.0.0-mac.whl")],
        )
        added_other_scheme = uv_lock(
            "1.0.1",
            [
                (https, "foo-1.0.1-linux.whl"),
                (https, "foo-1.0.1-mac.whl"),
                (http, "foo-1.0.1-win.whl"),
            ],
        )
        for left, right in (
            (base, added_other_scheme),
            (added_other_scheme, base),
        ):
            assert auto_mode._parse_poetry_lock_content(left, uv=True)[1] is False
            assert auto_mode._parse_poetry_lock_content(right, uv=True)[1] is False
            classes = auto_mode.classify_boundary(
                _content_facts("uv.lock", left, right), _policy()
            )
            assert "major_updates" in classes, classes
            assert "unclassified" not in classes, classes

        old_with_other_scheme = uv_lock(
            "1.0.0",
            [(https, "foo-1.0.0-linux.whl"), (http, "foo-1.0.0-win.whl")],
        )
        dropped_other_scheme = uv_lock(
            "1.0.1", [(https, "foo-1.0.1-linux.whl")]
        )
        for left, right in (
            (old_with_other_scheme, dropped_other_scheme),
            (dropped_other_scheme, old_with_other_scheme),
        ):
            assert auto_mode._parse_poetry_lock_content(left, uv=True)[1] is False
            assert auto_mode._parse_poetry_lock_content(right, uv=True)[1] is False
            classes = auto_mode.classify_boundary(
                _content_facts("uv.lock", left, right), _policy()
            )
            assert "major_updates" in classes, classes
            assert "unclassified" not in classes, classes

    def test_round36_k_d_empty_quoted_override_value(self):
        base = (
            "lockfileVersion: '9.0'\n"
            "overrides:\n  foo: '1.0.0'\n"
            "packages:\n  foo@1.0.0: {}\n"
        )
        empty = (
            "lockfileVersion: '9.0'\n"
            "overrides:\n  foo: ''\n"
            "packages:\n  foo@1.0.0: {}\n"
        )
        assert auto_mode._parse_pnpm_content(base)[1] is False
        assert auto_mode._parse_pnpm_content(empty)[1] is True
        for left, right in ((base, empty), (empty, base)):
            classes = auto_mode.classify_boundary(
                _content_facts("pnpm-lock.yaml", left, right), _policy()
            )
            assert "unclassified" in classes, classes


class TestRound37BMutationGaps:
    def test_round37_b_edge_patch_tail_guard(self):
        def lock(react_version, edge):
            return (
                "lockfileVersion: '9.0'\n"
                "packages:\n"
                f"  react@{react_version}: {{}}\n"
                f"  react-dom@18.2.0(react@{react_version}): {{}}\n"
                "snapshots:\n"
                f"  react@{react_version}: {{}}\n"
                f"  react-dom@18.2.0(react@{react_version}):\n"
                "    dependencies:\n"
                f"      react: {edge}\n"
            )

        invalid_old = lock("18.2.0", "18.2.0|evil")
        invalid_new = lock("18.2.1", "18.2.1|evil")
        for left, right in (
            (invalid_old, invalid_new),
            (invalid_new, invalid_old),
        ):
            assert auto_mode._parse_pnpm_content(left)[1] is False
            assert auto_mode._parse_pnpm_content(right)[1] is False
            classes = auto_mode.classify_boundary(
                _content_facts("pnpm-lock.yaml", left, right), _policy()
            )
            assert "unclassified" in classes, classes
            assert "major_updates" not in classes, classes

        valid_old = lock("18.2.0", "18.2.0|patch_hash=abc")
        valid_new = lock("18.2.1", "18.2.1|patch_hash=abc")
        for left, right in ((valid_old, valid_new), (valid_new, valid_old)):
            assert (
                auto_mode.classify_boundary(
                    _content_facts("pnpm-lock.yaml", left, right), _policy()
                )
                == []
            )

    def test_round37_b_scoped_peer_name_tilde_plus(self):
        def importer(value):
            return (
                "lockfileVersion: '9.0'\n"
                "importers:\n  .:\n    dependencies:\n      foo:\n"
                "        specifier: ^1.0.0\n"
                f"        version: {value}\n"
            )

        for old_value, new_value in (
            (
                "1.0.0(@scope/foo~bar@18)",
                "1.0.0(@scope/foo~baz@18)",
            ),
            (
                "1.0.0(@scope/foo+bar@18)",
                "1.0.0(@scope/foo+baz@18)",
            ),
        ):
            old, new = importer(old_value), importer(new_value)
            for left, right in ((old, new), (new, old)):
                classes = auto_mode.classify_boundary(
                    _content_facts("pnpm-lock.yaml", left, right),
                    _policy(),
                )
                assert "major_updates" in classes, (
                    old_value,
                    new_value,
                    classes,
                )
                assert "unclassified" not in classes, (
                    old_value,
                    new_value,
                    classes,
                )
        for old_value, new_value in (
            (
                "1.0.0(@scope/foo~bar@18)",
                "1.0.0(@scope/foo~bar@19)",
            ),
            (
                "1.0.0(@scope/foo+bar@18)",
                "1.0.0(@scope/foo+bar@19)",
            ),
        ):
            old, new = importer(old_value), importer(new_value)
            for left, right in ((old, new), (new, old)):
                assert (
                    auto_mode.classify_boundary(
                        _content_facts("pnpm-lock.yaml", left, right),
                        _policy(),
                    )
                    == []
                ), (old_value, new_value)


class TestRound38Remediation:
    def _classify(self, path, old, new):
        return auto_mode.classify_boundary(
            _content_facts(path, old, new), _policy()
        )

    def test_round38_a_nested_catalog_specifier_range(self):
        def nested(specifier, version="1.5.0"):
            return (
                "lockfileVersion: '9.0'\n"
                "catalogs:\n"
                "  default:\n"
                "    foo:\n"
                f"      specifier: {specifier}\n"
                f"      version: {version}\n"
            )

        def inline(specifier):
            return (
                "lockfileVersion: '9.0'\n"
                "catalogs:\n"
                "  default:\n"
                f"    foo: {specifier}\n"
            )

        base = nested("^1.5.0")
        for widening in (">=1.5.0", "^2.0.0"):
            new = nested(widening)
            nested_classes = self._classify("pnpm-lock.yaml", base, new)
            inline_classes = self._classify(
                "pnpm-lock.yaml", inline("^1.5.0"), inline(widening)
            )
            assert "major_updates" in nested_classes, (
                widening,
                nested_classes,
            )
            assert "unclassified" not in nested_classes, (
                widening,
                nested_classes,
            )
            assert nested_classes == inline_classes, (
                widening,
                nested_classes,
                inline_classes,
            )
        for left, right in (
            (base, nested("^1.5.0", "1.6.0")),
            (base, nested("^1.6.0", "1.6.0")),
        ):
            assert self._classify("pnpm-lock.yaml", left, right) == [], (
                left,
                right,
            )
        disagree_old = nested("^2.0.0", "1.5.0")
        disagree_new = nested("^2.0.0", "1.6.0")
        classes = self._classify(
            "pnpm-lock.yaml", disagree_old, disagree_new
        )
        assert "unclassified" in classes, classes
        assert "major_updates" not in classes, classes

    def test_round38_b_pnpm_workspace_and_lockfile_specifier_ranges(self):
        def workspace(section):
            return "packages:\n  - 'packages/*'\n" + section

        for section in (
            "catalog:\n  react: {value}\n",
            "catalogs:\n  default:\n    react: {value}\n",
            "dependencies:\n  react: {value}\n",
            "devDependencies:\n  react: {value}\n",
        ):
            old = workspace(section.format(value="^1.0.0"))
            for value in ("*", ">=1.0.0", "^2.0.0"):
                new = workspace(section.format(value=value))
                classes = self._classify("pnpm-workspace.yaml", old, new)
                assert "major_updates" in classes, (section, value, classes)
                assert "unclassified" not in classes, (
                    section,
                    value,
                    classes,
                )
            minor = workspace(section.format(value="^1.1.0"))
            assert (
                self._classify("pnpm-workspace.yaml", old, minor) == []
            ), section
            assert (
                self._classify("pnpm-workspace.yaml", old, old) == []
            ), section
        assert (
            auto_mode._is_stack_dependency_path("pnpm-workspace.yaml") is True
        )
        assert (
            auto_mode._is_stack_dependency_path(
                "packages/app/pnpm-workspace.yaml"
            )
            is True
        )
        assert (
            auto_mode._is_major_update_manifest("pnpm-workspace.yaml") is True
        )
        assert (
            auto_mode._manifest_kind("pnpm-workspace.yaml")
            == "pnpm_workspace"
        )
        motion_policy = _policy(motions=["backlog", "stack"])
        stack_candidate = {
            "kind": "pr",
            "author": "michael-wojcik",
            "owned": False,
            "files": ["pnpm-workspace.yaml"],
        }
        assert auto_mode.classify_motion(
            stack_candidate, motion_policy
        ) == ["stack"]
        for malformed in (
            workspace("catalog: {react: ^1.0.0}\n"),
            workspace("catalog:\n  - react\n"),
            workspace("catalog:\n  react:\n    nested: ^1.0.0\n"),
        ):
            _, bad = auto_mode._parse_manifest_content(
                malformed, "pnpm_workspace", "pnpm-workspace.yaml"
            )
            assert bad is True, malformed

        def importer(specifier, version="1.0.0"):
            return (
                "lockfileVersion: '9.0'\n"
                "importers:\n  .:\n    dependencies:\n      foo:\n"
                f"        specifier: {specifier}\n"
                f"        version: {version}\n"
                "packages:\n  foo@1.0.0: {}\n"
            )

        base = importer("^1.0.0")
        for value in (">=1.0.0", "^2.0.0"):
            classes = self._classify(
                "pnpm-lock.yaml", base, importer(value)
            )
            assert "major_updates" in classes, (value, classes)
            assert "unclassified" not in classes, (value, classes)
        assert (
            self._classify("pnpm-lock.yaml", base, importer("^1.1.0")) == []
        )
        assert self._classify("pnpm-lock.yaml", base, base) == []
        for protocol in ("link:../a", "workspace:*", "file:../a"):
            lock = importer(protocol, protocol)
            assert auto_mode._parse_pnpm_content(lock)[1] is False, protocol
            assert self._classify("pnpm-lock.yaml", lock, lock) == []

        def flat(specifier):
            return (
                "lockfileVersion: 5.4\n"
                "specifiers:\n"
                f"  foo: {specifier}\n"
                "packages:\n"
                "  /foo/1.0.0:\n"
                "    resolution: {integrity: old}\n"
            )

        flat_base = flat("^1.0.0")
        for value in (">=1.0.0", "^2.0.0"):
            classes = self._classify(
                "pnpm-lock.yaml", flat_base, flat(value)
            )
            assert "major_updates" in classes, (value, classes)
            assert "unclassified" not in classes, (value, classes)
        assert (
            self._classify("pnpm-lock.yaml", flat_base, flat("^1.1.0")) == []
        )
        assert (
            self._classify("pnpm-lock.yaml", flat_base, flat_base) == []
        )


class TestRound38DMutationGaps:
    def test_round38_d_catalog_nested_specifier_divergence(self):
        def nested(specifier, version="1.0.0"):
            return (
                "lockfileVersion: '9.0'\n"
                "catalogs:\n"
                "  default:\n"
                "    foo:\n"
                f"      specifier: {specifier}\n"
                f"      version: {version}\n"
            )

        def classes(old, new):
            return auto_mode.classify_boundary(
                _content_facts("pnpm-lock.yaml", old, new), _policy()
            )

        base = nested("^1.0.0", "1.0.0")
        widened = nested("^2.0.0", "1.0.0")
        forward = classes(base, widened)
        assert "major_updates" in forward, forward
        assert "unclassified" not in forward, forward
        reverse = classes(widened, base)
        assert "unclassified" in reverse, reverse
        assert "major_updates" not in reverse, reverse

        plain = nested("^1.5.0", "1.5.0")
        unbounded = nested(">=1.5.0", "1.5.0")
        forward_unbounded = classes(plain, unbounded)
        assert "major_updates" in forward_unbounded, forward_unbounded
        assert "unclassified" not in forward_unbounded, forward_unbounded
        assert classes(unbounded, plain) == []

        mismatch_old = nested("^2.0.0", "1.5.0")
        mismatch_new = nested("^2.0.0", "1.6.0")
        for left, right in (
            (mismatch_old, mismatch_new),
            (mismatch_new, mismatch_old),
        ):
            result = classes(left, right)
            assert "unclassified" in result, result
            assert "major_updates" not in result, result

        for clean in (nested("^1.0.0", "1.1.0"), nested("^1.1.0", "1.1.0")):
            for left, right in ((base, clean), (clean, base)):
                assert classes(left, right) == []

    def test_round38_d_peer_bump_group_limit_cap(self):
        def group_keys(count, peer, old_major):
            keys = [
                f"foo@1.0.0({peer}@{old_major}.0.{index})"
                for index in range(count)
            ]
            edges = {
                key: {peer: key.split(f"({peer}@", 1)[1][:-1]}
                for key in keys
            }
            return set(keys), edges

        old_128, old_edges_128 = group_keys(128, "react", 1)
        new_128, new_edges_128 = group_keys(128, "react", 2)
        assert auto_mode._edge_key_sets_explained_by_peer_bump(
            old_edges_128, new_edges_128, old_128, new_128
        ) is True
        old_129, old_edges_129 = group_keys(129, "react", 1)
        new_129, new_edges_129 = group_keys(129, "react", 2)
        assert auto_mode._edge_key_sets_explained_by_peer_bump(
            old_edges_129, new_edges_129, old_129, new_129
        ) is False

    def test_round38_d_peer_bump_attempt_limit_cap(self):
        def group(peer, count):
            old_keys = {
                f"foo@1.0.0({peer}@1.0.{index})"
                for index in range(count)
            }
            new_keys = {
                f"foo@1.0.0({peer}@2.0.{index})"
                for index in range(count)
            }
            old_edges = {
                key: {peer: key.split(f"({peer}@", 1)[1][:-1]}
                for key in old_keys
            }
            new_edges = {
                key: {peer: key.split(f"({peer}@", 1)[1][:-1]}
                for key in new_keys
            }
            return old_keys, old_edges, new_keys, new_edges

        o1, e1, n1, f1 = group("react", 101)
        assert auto_mode._edge_key_sets_explained_by_peer_bump(
            e1, f1, o1, n1
        ) is True
        o2, e2, n2, f2 = group("vue", 101)
        assert auto_mode._edge_key_sets_explained_by_peer_bump(
            {**e1, **e2}, {**f1, **f2}, o1 | o2, n1 | n2
        ) is False

    def test_round38_d_peer_bump_augmenting_reassignment(self):
        def key(a_version, b_version, c_version):
            return (
                f"foo@1.0.0(a@{a_version})"
                f"(b@{b_version})(c@{c_version})"
            )

        def edges(key):
            return {
                "a": key.split("(a@", 1)[1].split(")", 1)[0],
                "b": key.split("(b@", 1)[1].split(")", 1)[0],
                "c": key.split("(c@", 1)[1].split(")", 1)[0],
            }

        old_first = key("1.0.0", "1.0.0", "1.0.0")
        old_second = key("1.0.0", "2.0.0", "2.0.0")
        new_first = key("1.0.0", "2.0.0", "1.0.0")
        new_second = key("2.0.0", "1.0.0", "1.0.0")
        old_keys = {old_first, old_second}
        new_keys = {new_first, new_second}
        old_edges = {k: edges(k) for k in old_keys}
        new_edges = {k: edges(k) for k in new_keys}
        assert auto_mode._pnpm_peer_bump_edges_match(
            old_first, new_first, old_edges[old_first], new_edges[new_first]
        ) is True
        assert auto_mode._pnpm_peer_bump_edges_match(
            old_first, new_second, old_edges[old_first], new_edges[new_second]
        ) is True
        assert auto_mode._pnpm_peer_bump_edges_match(
            old_second, new_first, old_edges[old_second], new_edges[new_first]
        ) is True
        assert auto_mode._pnpm_peer_bump_edges_match(
            old_second, new_second, old_edges[old_second], new_edges[new_second]
        ) is False
        assert auto_mode._edge_key_sets_explained_by_peer_bump(
            old_edges, new_edges, old_keys, new_keys
        ) is True


class TestRound39Remediation:
    def _classify(self, path, old, new):
        return auto_mode.classify_boundary(
            _content_facts(path, old, new), _policy()
        )

    def test_round39_a_duplicate_pnpm_map_keys_fail_closed(self):
        old_overrides = (
            "lockfileVersion: '9.0'\noverrides:\n  foo: 1.0.0\n"
            "packages:\n  foo@1.0.0: {}\n"
        )
        dup_overrides = (
            "lockfileVersion: '9.0'\noverrides:\n"
            "  foo: 2.0.0\n  foo: 1.0.0\n"
            "packages:\n  foo@1.0.0: {}\n"
        )
        assert auto_mode._parse_pnpm_content(dup_overrides)[1] is True
        assert auto_mode._parse_pnpm_content(old_overrides)[1] is False
        classes = self._classify(
            "pnpm-lock.yaml", old_overrides, dup_overrides
        )
        assert "unclassified" in classes, classes
        clean_overrides = (
            "lockfileVersion: '9.0'\noverrides:\n  foo: 1.0.0\n"
            "packages:\n  foo@1.0.0: {}\n"
        )
        assert auto_mode._parse_pnpm_content(clean_overrides)[1] is False
        assert (
            self._classify("pnpm-lock.yaml", old_overrides, clean_overrides)
            == []
        )

        old_cat = (
            "lockfileVersion: '9.0'\ncatalogs:\n  default:\n    foo: 1.0.0\n"
        )
        dup_cat = (
            "lockfileVersion: '9.0'\ncatalogs:\n  default:\n"
            "    foo: 2.0.0\n    foo: 1.0.0\n"
        )
        assert auto_mode._parse_pnpm_content(dup_cat)[1] is True
        classes = self._classify("pnpm-lock.yaml", old_cat, dup_cat)
        assert "unclassified" in classes, classes
        dup_nested = (
            "lockfileVersion: '9.0'\ncatalogs:\n  default:\n"
            "    foo:\n      specifier: ^1.0.0\n      version: 1.0.0\n"
            "    foo:\n      specifier: ^2.0.0\n      version: 2.0.0\n"
        )
        assert auto_mode._parse_pnpm_content(dup_nested)[1] is True
        dup_group = (
            "lockfileVersion: '9.0'\ncatalogs:\n"
            "  default:\n    foo: 1.0.0\n"
            "  default:\n    bar: 1.0.0\n"
        )
        assert auto_mode._parse_pnpm_content(dup_group)[1] is True

        dup_flat_spec = (
            "lockfileVersion: 5.4\nspecifiers:\n"
            "  foo: ^1.0.0\n  foo: ^2.0.0\n"
            "packages:\n  /foo/1.0.0:\n"
            "    resolution: {integrity: old}\n"
        )
        assert auto_mode._parse_pnpm_content(dup_flat_spec)[1] is True
        dup_importer_spec = (
            "lockfileVersion: '9.0'\nimporters:\n  .:\n"
            "    specifiers:\n      foo: ^1.0.0\n      foo: ^2.0.0\n"
            "    dependencies:\n      foo: 1.0.0\n"
            "packages:\n  foo@1.0.0: {}\n"
        )
        assert auto_mode._parse_pnpm_content(dup_importer_spec)[1] is True
        dup_importer_dep = (
            "lockfileVersion: '9.0'\nimporters:\n  .:\n"
            "    dependencies:\n      foo: 1.0.0\n      foo: 2.0.0\n"
            "packages:\n  foo@1.0.0: {}\n  foo@2.0.0: {}\n"
        )
        assert auto_mode._parse_pnpm_content(dup_importer_dep)[1] is True
        dup_importer_header = (
            "lockfileVersion: '9.0'\nimporters:\n  .:\n"
            "    dependencies:\n"
            "      foo:\n        version: 1.0.0\n"
            "      foo:\n        version: 2.0.0\n"
            "packages:\n  foo@1.0.0: {}\n  foo@2.0.0: {}\n"
        )
        assert auto_mode._parse_pnpm_content(dup_importer_header)[1] is True
        dup_dep_specifier = (
            "lockfileVersion: '9.0'\nimporters:\n  .:\n"
            "    dependencies:\n      foo:\n"
            "        specifier: ^1.0.0\n"
            "        specifier: ^2.0.0\n"
            "        version: 1.0.0\n"
            "packages:\n  foo@1.0.0: {}\n"
        )
        assert auto_mode._parse_pnpm_content(dup_dep_specifier)[1] is True

        clean = (
            "lockfileVersion: '9.0'\n"
            "importers:\n  .:\n"
            "    specifiers:\n      foo: ^1.0.0\n      bar: ^1.0.0\n"
            "    dependencies:\n      foo: 1.0.0\n      bar: 1.0.0\n"
            "packages:\n  foo@1.0.0: {}\n  bar@1.0.0: {}\n"
            "overrides:\n  foo: 1.0.0\n  bar: 1.0.0\n"
            "catalogs:\n  default:\n    foo: 1.0.0\n    bar: 1.0.0\n"
        )
        assert auto_mode._parse_pnpm_content(clean)[1] is False

    def test_round39_b_duplicate_workspace_top_level_keys(self):
        old = "catalog:\n  react: ^1.0.0\n"
        dup_catalog = (
            "catalog:\n  react: ^1.0.0\ncatalog:\n  react: ^1.0.0\n"
        )
        assert (
            auto_mode._parse_manifest_content(
                dup_catalog, "pnpm_workspace", "pnpm-workspace.yaml"
            )[1]
            is True
        )
        classes = self._classify("pnpm-workspace.yaml", old, dup_catalog)
        assert "unclassified" in classes, classes
        dup_deps = (
            "dependencies:\n  react: ^1.0.0\n"
            "dependencies:\n  react: ^1.0.0\n"
        )
        assert auto_mode._parse_pnpm_workspace_content(dup_deps)[1] is True
        for malformed in (
            "packages:\n  - 'packages/*'\npackages:\n  - 'packages/*'\n",
            "catalog:\n  react: ^1.0.0\nCatalog:\n  react: ^1.0.0\n",
        ):
            assert (
                auto_mode._parse_pnpm_workspace_content(malformed)[1] is True
            ), malformed
        clean = (
            "packages:\n  - 'packages/*'\n"
            "catalog:\n  react: ^1.0.0\n"
            "dependencies:\n  react: ^1.0.0\n"
        )
        assert auto_mode._parse_pnpm_workspace_content(clean)[1] is False
        assert self._classify("pnpm-workspace.yaml", clean, clean) == []

    def test_round39_c_workspace_deep_nesting_fails_closed(self):
        def deep(depth=520, root="dependencies:"):
            lines = [root]
            for level in range(depth):
                lines.append("  " * (level + 1) + f"k{level}:")
            lines.append("  " * (depth + 1) + "value: 1.0.0")
            return "\n".join(lines) + "\n"

        for content in (deep(), deep(root="catalog:")):
            pairs, bad = auto_mode._parse_pnpm_workspace_content(content)
            assert bad is True, content[:40]
            classes = auto_mode.classify_boundary(
                _content_facts(
                    "pnpm-workspace.yaml",
                    "dependencies:\n  react: ^1.0.0\n",
                    content,
                ),
                _policy(),
            )
            assert "unclassified" in classes, classes
        seq = "dependencies:\n" + "".join(
            "  " * (i + 1) + "-\n" for i in range(520)
        )
        assert auto_mode._parse_pnpm_workspace_content(seq)[1] is True
        normal = (
            "catalogs:\n  default:\n    react: ^1.0.0\n"
            "packageExtensions:\n  react:\n    peerDependencies:\n"
            "      react-dom: ^1.0.0\n"
        )
        assert auto_mode._parse_pnpm_workspace_content(normal)[1] is False

    def test_round39_d_mixed_importers_and_top_level_specifiers(self):
        mixed = (
            "lockfileVersion: 5.4\n"
            "importers:\n  .:\n    specifiers:\n      foo: ^1.0.0\n"
            "    dependencies: {}\n"
            "specifiers:\n  foo: ^1.0.0\n"
            "packages:\n  /foo/1.0.0:\n    resolution: {integrity: old}\n"
        )
        assert auto_mode._parse_pnpm_content(mixed)[1] is True
        valid_flat = (
            "lockfileVersion: 5.4\nspecifiers:\n  foo: ^1.0.0\n"
            "packages:\n  /foo/1.0.0:\n    resolution: {integrity: old}\n"
        )
        assert auto_mode._parse_pnpm_content(valid_flat)[1] is False
        valid_importers = (
            "lockfileVersion: 5.4\nimporters:\n  .:\n"
            "    specifiers:\n      foo: ^1.0.0\n    dependencies: {}\n"
            "packages:\n  /foo/1.0.0:\n    resolution: {integrity: old}\n"
        )
        assert auto_mode._parse_pnpm_content(valid_importers)[1] is False
        classes = self._classify(
            "pnpm-lock.yaml", valid_importers, mixed
        )
        assert "unclassified" in classes, classes

    def test_round39_e_workspace_resolution_sections_compared(self):
        def ws(body):
            return "packages:\n  - 'packages/*'\n" + body

        overrides_old = ws("overrides:\n  react: ^1.0.0\n")
        for body in (
            "overrides:\n  react: ^2.0.0\n",
            "overrides:\n  react: npm:other@1.0.0\n",
            "overrides:\n  react: workspace:*\n",
        ):
            new = ws(body)
            assert auto_mode._parse_pnpm_workspace_content(new)[1] is False
            for left, right in ((overrides_old, new), (new, overrides_old)):
                classes = self._classify(
                    "pnpm-workspace.yaml", left, right
                )
                assert "major_updates" in classes, (body, classes)
                assert "unclassified" not in classes, (body, classes)
        assert (
            self._classify(
                "pnpm-workspace.yaml", overrides_old, overrides_old
            )
            == []
        )
        reordered = ws("overrides:\n  vue: ^1.0.0\n  react: ^1.0.0\n")
        ordered = ws("overrides:\n  react: ^1.0.0\n  vue: ^1.0.0\n")
        assert (
            self._classify("pnpm-workspace.yaml", ordered, reordered) == []
        )

        patch_old = ws(
            "patchedDependencies:\n  react@1.0.0: patches/a.patch\n"
        )
        patch_new = ws(
            "patchedDependencies:\n  react@1.0.0: patches/b.patch\n"
        )
        assert auto_mode._parse_pnpm_workspace_content(patch_old)[1] is False
        for left, right in ((patch_old, patch_new), (patch_new, patch_old)):
            classes = self._classify("pnpm-workspace.yaml", left, right)
            assert "major_updates" in classes, classes
            assert "unclassified" not in classes, classes
        assert (
            self._classify("pnpm-workspace.yaml", patch_old, patch_old)
            == []
        )
        patch_block_old = ws(
            "patchedDependencies:\n  react@1.0.0:\n"
            "    hash: abc\n    path: patches/a.patch\n"
        )
        patch_block_new = ws(
            "patchedDependencies:\n  react@1.0.0:\n"
            "    hash: def\n    path: patches/a.patch\n"
        )
        assert (
            auto_mode._parse_pnpm_workspace_content(patch_block_old)[1]
            is False
        )
        classes = self._classify(
            "pnpm-workspace.yaml", patch_block_old, patch_block_new
        )
        assert "major_updates" in classes, classes
        assert "unclassified" not in classes, classes

        ext_old = ws(
            "packageExtensions:\n  react:\n    peerDependencies:\n"
            "      react-dom: ^1.0.0\n    dependencies:\n"
            "      lodash: ^4.0.0\n"
        )
        ext_new = ws(
            "packageExtensions:\n  react:\n    peerDependencies:\n"
            "      react-dom: ^1.0.0\n    dependencies:\n"
            "      lodash: ^5.0.0\n"
        )
        assert auto_mode._parse_pnpm_workspace_content(ext_old)[1] is False
        for left, right in ((ext_old, ext_new), (ext_new, ext_old)):
            classes = self._classify("pnpm-workspace.yaml", left, right)
            assert "major_updates" in classes, classes
            assert "unclassified" not in classes, classes
        assert (
            self._classify("pnpm-workspace.yaml", ext_old, ext_old) == []
        )

    def test_round39_e_workspace_resolution_malformed_shapes(self):
        for body in (
            "overrides: {react: 1.0.0}\n",
            "overrides:\n  - react\n",
            "overrides:\n  react:\n    nested: 1.0.0\n",
            "overrides:\n  react:\n",
            "patchedDependencies:\n  - react@1.0.0\n",
            "patchedDependencies:\n  react@1.0.0:\n    hash: abc\n",
            "patchedDependencies:\n  react@1.0.0:\n    bad: x\n",
            "patchedDependencies:\n  react@1.0.0:\n"
            "    path: patches/a.patch\n    path: patches/b.patch\n",
            "packageExtensions:\n  - react\n",
            "packageExtensions:\n  react: ^1.0.0\n",
            "packageExtensions:\n  react:\n    scripts:\n      foo: bar\n",
            "packageExtensions:\n  react:\n    dependencies: ^1.0.0\n",
            "packageExtensions:\n  react:\n    dependencies:\n"
            "      foo: '???'\n",
        ):
            _, bad = auto_mode._parse_pnpm_workspace_content(body)
            assert bad is True, body
            classes = self._classify(
                "pnpm-workspace.yaml",
                "packages:\n  - 'packages/*'\n",
                "packages:\n  - 'packages/*'\n" + body,
            )
            assert "unclassified" in classes, (body, classes)
        unknown_old = "packages:\n  - 'packages/*'\nfoo: bar\n"
        unknown_new = "packages:\n  - 'packages/*'\nfoo: baz\n"
        assert auto_mode._parse_pnpm_workspace_content(unknown_old)[1] is False
        assert (
            self._classify("pnpm-workspace.yaml", unknown_old, unknown_new)
            == []
        )


class TestRound39GMutationGaps:
    def _classify(self, path, old, new):
        return auto_mode.classify_boundary(
            _content_facts(path, old, new), _policy()
        )

    def test_round39_g_b11_workspace_catalog_provenance_pinned(self):
        catalog = (
            "packages:\n  - 'packages/*'\ncatalog:\n  react: ^1.0.0\n"
        )
        dependencies = (
            "packages:\n  - 'packages/*'\ndependencies:\n  react: ^1.0.0\n"
        )
        pairs, bad = auto_mode._parse_pnpm_workspace_content(catalog)
        assert bad is False
        assert pairs.provenance == {
            "react": {"1.0.0": ["pnpm-workspace-catalog:default"]}
        }
        dep_pairs, dep_bad = auto_mode._parse_pnpm_workspace_content(
            dependencies
        )
        assert dep_bad is False
        assert dep_pairs.provenance == {}
        assert auto_mode._compare_dependency_maps(pairs, dep_pairs) == (
            True,
            False,
        )
        assert auto_mode._compare_dependency_maps(dep_pairs, pairs) == (
            True,
            False,
        )
        assert auto_mode._compare_dependency_maps(pairs, pairs) == (
            False,
            False,
        )
        for old, new in ((catalog, dependencies), (dependencies, catalog)):
            classes = self._classify("pnpm-workspace.yaml", old, new)
            assert "major_updates" in classes, classes
            assert "unclassified" not in classes, classes
        assert (
            self._classify("pnpm-workspace.yaml", catalog, catalog) == []
        )

    def test_round39_g_b14_importer_specifiers_map_recorded(self):
        def lock(specifier):
            return (
                "lockfileVersion: '9.0'\n"
                "importers:\n"
                "  .:\n"
                "    specifiers:\n"
                f"      foo: {specifier}\n"
                "packages:\n"
                "  foo@1.0.0: {}\n"
            )

        base = lock("^1.0.0")
        pairs, bad = auto_mode._parse_pnpm_content(base)
        assert bad is False
        assert pairs.specifier_versions == {"foo": ["1.0.0"]}
        for widening in ("^2.0.0", ">=1.0.0"):
            classes = self._classify(
                "pnpm-lock.yaml", base, lock(widening)
            )
            assert "major_updates" in classes, (widening, classes)
            assert "unclassified" not in classes, (widening, classes)
        assert self._classify("pnpm-lock.yaml", base, lock("^1.1.0")) == []
        assert self._classify("pnpm-lock.yaml", base, base) == []

    def test_round39_g_b15_top_level_dependency_specifier_recorded(self):
        def lock(specifier):
            return (
                "lockfileVersion: 5.4\n"
                "dependencies:\n"
                "  foo:\n"
                f"    specifier: {specifier}\n"
                "    version: 1.0.0\n"
            )

        base = lock("^1.0.0")
        pairs, bad = auto_mode._parse_pnpm_content(base)
        assert bad is False
        assert pairs.specifier_versions == {"foo": ["1.0.0"]}
        for widening in ("^2.0.0", ">=1.0.0"):
            classes = self._classify(
                "pnpm-lock.yaml", base, lock(widening)
            )
            assert "major_updates" in classes, (widening, classes)
            assert "unclassified" not in classes, (widening, classes)
        assert self._classify("pnpm-lock.yaml", base, lock("^1.1.0")) == []
        assert self._classify("pnpm-lock.yaml", base, base) == []

    def test_round39_g_duplicate_key_branches_fail_closed(self):
        for lock_text in (
            "lockfileVersion: '9.0'\nsettings:\n"
            "  autoInstallPeers: true\n  autoInstallPeers: false\n"
            "packages:\n  foo@1.0.0: {}\n",
            "lockfileVersion: '9.0'\ntime:\n"
            "  foo@1.0.0: 2020-01-01\n  foo@1.0.0: 2020-01-02\n"
            "packages:\n  foo@1.0.0: {}\n",
            "lockfileVersion: '9.0'\nimporters:\n  .:\n"
            "    dependencies:\n      foo: 1.0.0\n"
            "    dependencies:\n      bar: 1.0.0\n"
            "packages:\n  foo@1.0.0: {}\n  bar@1.0.0: {}\n",
            "lockfileVersion: '9.0'\nimporters:\n  .:\n"
            "    specifiers:\n      foo: ^1.0.0\n"
            "    specifiers:\n      bar: ^1.0.0\n"
            "packages:\n  foo@1.0.0: {}\n",
            "lockfileVersion: '9.0'\nimporters:\n  .:\n"
            "    dependencies: {}\n    dependencies: {}\n"
            "packages:\n  foo@1.0.0: {}\n",
            "lockfileVersion: '9.0'\nimporters:\n  .:\n"
            "    specifiers: {}\n    specifiers: {}\n"
            "packages:\n  foo@1.0.0: {}\n",
            "lockfileVersion: '9.0'\nimporters:\n  .:\n"
            "    dependenciesMeta: {}\n    dependenciesMeta: {}\n"
            "packages:\n  foo@1.0.0: {}\n",
            "lockfileVersion: '9.0'\nimporters:\n  .:\n"
            "    dependencies:\n      foo:\n"
            "        specifier: ^1.0.0\n"
            "        version: 1.0.0\n"
            "        version: 2.0.0\n"
            "packages:\n  foo@1.0.0: {}\n",
            "lockfileVersion: 5.4\ndependencies:\n  foo:\n"
            "    specifier: ^1.0.0\n    version: 1.0.0\n"
            "  foo:\n    specifier: ^1.0.0\n    version: 1.0.0\n",
            "lockfileVersion: 5.4\ndependencies:\n"
            "  foo: 1.0.0\n  foo: 1.0.0\n",
            "lockfileVersion: '9.0'\npatchedDependencies:\n"
            "  foo@1.0.0:\n    hash: aaa\n    path: patches/a.patch\n"
            "  foo@1.0.0:\n    hash: bbb\n    path: patches/b.patch\n"
            "packages:\n  foo@1.0.0: {}\n",
            "lockfileVersion: '9.0'\npatchedDependencies:\n"
            "  foo@1.0.0: patches/a.patch\n"
            "  foo@1.0.0: patches/b.patch\n"
            "packages:\n  foo@1.0.0: {}\n",
        ):
            assert auto_mode._parse_pnpm_content(lock_text)[1] is True, (
                lock_text
            )
        clean = (
            "lockfileVersion: '9.0'\n"
            "settings:\n  autoInstallPeers: true\n"
            "time:\n  foo@1.0.0: 2020-01-01\n"
            "patchedDependencies:\n  foo@1.0.0:\n"
            "    hash: aaa\n    path: patches/a.patch\n"
            "packages:\n  foo@1.0.0: {}\n"
        )
        assert auto_mode._parse_pnpm_content(clean)[1] is False
        for ws_text in (
            "packages:\n  - 'packages/*'\noverrides:\n"
            "  react: ^1.0.0\n  react: ^2.0.0\n",
            "packages:\n  - 'packages/*'\npatchedDependencies:\n"
            "  react: a.patch\n  react: b.patch\n",
            "packages:\n  - 'packages/*'\npackageExtensions:\n"
            "  react:\n    dependencies:\n"
            "      foo: ^1.0.0\n      foo: ^2.0.0\n",
        ):
            assert auto_mode._parse_pnpm_workspace_content(ws_text)[1] is True, (
                ws_text
            )
        clean_ws = (
            "packages:\n  - 'packages/*'\n"
            "overrides:\n  react: ^1.0.0\n"
            "patchedDependencies:\n  react@1.0.0: patches/a.patch\n"
            "packageExtensions:\n  react:\n    dependencies:\n"
            "      lodash: ^4.0.0\n"
        )
        pairs, bad = auto_mode._parse_pnpm_workspace_content(clean_ws)
        assert bad is False
        assert set(pairs.source_tables) == {
            "overrides",
            "patchedDependencies",
            "packageExtensions",
        }
        assert self._classify("pnpm-workspace.yaml", clean_ws, clean_ws) == []


class TestRound40Remediation:
    V9 = (
        "lockfileVersion: '9.0'\n"
        "settings:\n  autoInstallPeers: true\n"
        "overrides:\n  alpha: 1.0.0\n"
        "importers:\n  .:\n    dependencies:\n      foo: 1.0.0\n"
        "packages:\n  foo@1.0.0: {}\n  bar@1.0.0: {}\n"
        "snapshots:\n  foo@1.0.0:\n    dependencies:\n      bar: 1.0.0\n"
    )
    V54 = (
        "lockfileVersion: 5.4\n"
        "specifiers:\n  foo: ^1.0.0\n"
        "dependencies:\n  foo: 1.0.0\n"
        "packages:\n  /foo/1.0.0:\n    resolution: {integrity: old}\n"
    )

    def _classify(self, path, old, new):
        return auto_mode.classify_boundary(
            _content_facts(path, old, new), _policy()
        )

    def test_round40_a_duplicate_top_levels_headers_edges_flows(self):
        for clean in (self.V9, self.V54):
            assert auto_mode._parse_pnpm_content(clean)[1] is False
            assert (
                self._classify("pnpm-lock.yaml", clean, clean) == []
            ), clean

        # Cold blocking 1: duplicate top-level overrides can hide a change.
        old_overrides = (
            "lockfileVersion: '9.0'\noverrides:\n  foo: 1.0.0\n"
            "packages:\n  foo@1.0.0: {}\n"
        )
        new_overrides = old_overrides.replace(
            "overrides:\n  foo: 1.0.0\n",
            "overrides:\n  foo: 2.0.0\noverrides:\n  foo: 1.0.0\n",
        )
        assert auto_mode._parse_pnpm_content(new_overrides)[1] is True
        for left, right in (
            (old_overrides, new_overrides),
            (new_overrides, old_overrides),
        ):
            classes = self._classify("pnpm-lock.yaml", left, right)
            assert "unclassified" in classes, classes

        dup_top_levels = {
            "lockfileVersion": self.V9.replace(
                "lockfileVersion: '9.0'\n",
                "lockfileVersion: '9.1'\nlockfileVersion: '9.0'\n",
            ),
            "snapshots": self.V9
            + "snapshots:\n  baz@1.0.0: {}\n",
            "packages": self.V9 + "packages:\n  baz@1.0.0: {}\n",
            "settings": self.V9.replace(
                "settings:\n  autoInstallPeers: true\n",
                "settings:\n  autoInstallPeers: true\nsettings:\n"
                "  autoInstallPeers: false\n",
            ),
            "time": self.V9
            + "time:\n  foo@1.0.0: 2020-01-01T00:00:00Z\n"
            "time:\n  foo@1.0.0: 2021-01-01T00:00:00Z\n",
            "importers": self.V9
            + "importers:\n  .:\n    dependencies: {}\n",
            "catalogs": self.V9 + "catalogs:\n  default:\n    foo: 1.0.0\n"
            "catalogs:\n  default:\n    bar: 1.0.0\n",
            "specifiers-v54": (
                "lockfileVersion: 5.4\nspecifiers:\n  foo: ^1.0.0\n"
                "specifiers:\n  foo: ^2.0.0\n"
                "packages:\n  /foo/1.0.0:\n"
                "    resolution: {integrity: old}\n"
            ),
        }
        for label, text in dup_top_levels.items():
            assert (
                auto_mode._parse_pnpm_content(text)[1] is True
            ), label
        classes = self._classify(
            "pnpm-lock.yaml", self.V9, dup_top_levels["lockfileVersion"]
        )
        assert "unclassified" in classes, classes

        # Cold blocking 1: duplicate dependency-edge lines in one block.
        old_edge = (
            "lockfileVersion: '9.0'\nsnapshots:\n  foo@1.0.0:\n"
            "    dependencies:\n      bar: 1.0.0\n"
            "packages:\n  foo@1.0.0: {}\n  bar@1.0.0: {}\n"
        )
        new_edge = old_edge.replace(
            "      bar: 1.0.0\n",
            "      bar: 2.0.0\n      bar: 1.0.0\n",
        )
        assert auto_mode._parse_pnpm_content(new_edge)[1] is True
        for left, right in ((old_edge, new_edge), (new_edge, old_edge)):
            classes = self._classify("pnpm-lock.yaml", left, right)
            assert "unclassified" in classes, classes
        dup_packages_edge = (
            "lockfileVersion: 5.4\nspecifiers:\n  foo: ^1.0.0\n"
            "packages:\n  /foo/1.0.0:\n"
            "    resolution: {integrity: old}\n"
            "    dependencies:\n      bar: 1.0.0\n      bar: 2.0.0\n"
        )
        assert auto_mode._parse_pnpm_content(dup_packages_edge)[1] is True

        # Duplicate package/snapshot entry headers and importer headers.
        dup_headers = {
            "package-block": self.V9.replace(
                "packages:\n  foo@1.0.0: {}\n",
                "packages:\n  foo@1.0.0:\n    resolution: {integrity: a}\n"
                "  foo@1.0.0:\n    resolution: {integrity: b}\n",
            ),
            "package-inline": self.V9.replace(
                "packages:\n  foo@1.0.0: {}\n",
                "packages:\n  foo@1.0.0: {}\n  foo@1.0.0: {}\n",
            ),
            "snapshot-header": self.V9.replace(
                "snapshots:\n  foo@1.0.0:\n",
                "snapshots:\n  foo@1.0.0:\n    dependencies:\n"
                "      bar: 1.0.0\n  foo@1.0.0:\n",
            ),
            "importer-block": self.V9.replace(
                "importers:\n  .:\n    dependencies:\n      foo: 1.0.0\n",
                "importers:\n  .:\n    dependencies:\n      foo: 1.0.0\n"
                "  .:\n    dependencies:\n      foo: 1.0.0\n",
            ),
            "importer-inline": self.V9.replace(
                "importers:\n  .:\n    dependencies:\n      foo: 1.0.0\n",
                "importers:\n  .:\n    dependencies:\n      foo: 1.0.0\n"
                "  .: {}\n",
            ),
        }
        for label, text in dup_headers.items():
            assert (
                auto_mode._parse_pnpm_content(text)[1] is True
            ), label

        # Duplicate keys inside inline flow maps (resolution and others).
        old_resolution = (
            "lockfileVersion: '9.0'\npackages:\n  foo@1.0.0:\n"
            "    resolution: {integrity: GOOD}\n"
        )
        new_resolution = old_resolution.replace(
            "{integrity: GOOD}",
            "{integrity: BAD, integrity: GOOD}",
        )
        assert auto_mode._parse_pnpm_content(old_resolution)[1] is False
        assert auto_mode._parse_pnpm_content(new_resolution)[1] is True
        for left, right in (
            (old_resolution, new_resolution),
            (new_resolution, old_resolution),
        ):
            classes = self._classify("pnpm-lock.yaml", left, right)
            assert "unclassified" in classes, classes
        dup_flows = {
            "settings": self.V9.replace(
                "settings:\n  autoInstallPeers: true\n",
                "settings:\n  someSetting: {a: 1, a: 2}\n",
            ),
            "importer-meta": self.V9.replace(
                "    dependencies:\n      foo: 1.0.0\n",
                "    dependencies:\n      foo: 1.0.0\n"
                "    dependenciesMeta:\n"
                "      foo: {injected: true, injected: false}\n",
            ),
            "package-meta": self.V9.replace(
                "  foo@1.0.0: {}\n",
                "  foo@1.0.0:\n    dependenciesMeta:\n"
                "      bar: {injected: true, injected: false}\n",
            ),
            "package-engines": self.V9.replace(
                "  foo@1.0.0: {}\n",
                "  foo@1.0.0:\n    engines: {node: '18', node: '20'}\n",
            ),
        }
        for label, text in dup_flows.items():
            assert (
                auto_mode._parse_pnpm_content(text)[1] is True
            ), label

        # Duplicate package/snapshot block headers and meta entries.
        dup_blocks = {
            "block-header": self.V9.replace(
                "  foo@1.0.0: {}\n",
                "  foo@1.0.0:\n    resolution:\n      integrity: a\n"
                "    resolution:\n      integrity: b\n",
            ),
            "direct-field": self.V9.replace(
                "  foo@1.0.0: {}\n",
                "  foo@1.0.0:\n    resolution: {integrity: a}\n"
                "    resolution: {integrity: b}\n",
            ),
            "resolution-child": self.V9.replace(
                "  foo@1.0.0: {}\n",
                "  foo@1.0.0:\n    resolution:\n      integrity: a\n"
                "      integrity: b\n",
            ),
            "meta-header": self.V9.replace(
                "  foo@1.0.0: {}\n",
                "  foo@1.0.0:\n    dependenciesMeta:\n"
                "      bar:\n        injected: true\n"
                "      bar:\n        injected: true\n",
            ),
            "meta-child": self.V9.replace(
                "  foo@1.0.0: {}\n",
                "  foo@1.0.0:\n    dependenciesMeta:\n"
                "      bar:\n        injected: true\n"
                "        injected: false\n",
            ),
        }
        for label, text in dup_blocks.items():
            assert (
                auto_mode._parse_pnpm_content(text)[1] is True
            ), label

        # Reordered clean control stays clean.
        reordered = (
            "snapshots:\n  foo@1.0.0:\n    dependencies:\n      bar: 1.0.0\n"
            "packages:\n  bar@1.0.0: {}\n  foo@1.0.0: {}\n"
            "importers:\n  .:\n    dependencies:\n      foo: 1.0.0\n"
            "overrides:\n  alpha: 1.0.0\n"
            "settings:\n  autoInstallPeers: true\n"
            "lockfileVersion: '9.0'\n"
        )
        assert auto_mode._parse_pnpm_content(reordered)[1] is False
        assert self._classify("pnpm-lock.yaml", reordered, reordered) == []

    def test_round40_b_npm_prefix_chain_unwraps_iteratively(self):
        assert auto_mode._version_from_spec("npm:bar@1.0.0") == (
            True,
            "1.0.0",
        )
        assert auto_mode._version_from_spec("npm:@scope/pkg@^1.2.3") == (
            True,
            "1.2.3",
        )
        assert auto_mode._version_from_spec("npm:foo") == (True, None)
        assert auto_mode._version_from_spec("npm:foo@npm:bar@1.2.3") == (
            True,
            "1.2.3",
        )
        deep_chain = "npm:" * 1500 + "foo"
        deep_alias = "npm:foo@" * 1500 + "1.0.0"
        deep_version = "npm:" * 1500 + "foo@1.0.0"
        deep_scoped = "npm:" * 1500 + "@scope/pkg"
        assert auto_mode._version_from_spec(deep_chain) == (False, None)
        assert auto_mode._version_from_spec(deep_alias) == (True, "1.0.0")
        assert auto_mode._version_from_spec(deep_version) == (True, "1.0.0")
        assert auto_mode._version_from_spec(deep_scoped) == (False, None)

        deep_spec = "npm:" * 1500 + "bar"
        cases = (
            (
                "pnpm-workspace.yaml",
                "dependencies:\n  foo: 1.0.0\n",
                f"dependencies:\n  foo: {json.dumps(deep_spec)}\n",
            ),
            (
                "pnpm-workspace.yaml",
                "catalog:\n  foo: 1.0.0\n",
                f"catalog:\n  foo: {json.dumps(deep_spec)}\n",
            ),
            (
                "pnpm-workspace.yaml",
                "packageExtensions:\n  react:\n    dependencies:\n"
                "      foo: ^1.0.0\n",
                "packageExtensions:\n  react:\n    dependencies:\n"
                f"      foo: {json.dumps(deep_spec)}\n",
            ),
            (
                "pnpm-lock.yaml",
                "lockfileVersion: '9.0'\nimporters:\n  .:\n"
                "    dependencies:\n      foo:\n"
                "        specifier: ^1.0.0\n        version: 1.0.0\n"
                "packages:\n  foo@1.0.0: {}\n",
                "lockfileVersion: '9.0'\nimporters:\n  .:\n"
                "    dependencies:\n      foo:\n"
                f"        specifier: {json.dumps(deep_spec)}\n"
                "        version: 1.0.0\n"
                "packages:\n  foo@1.0.0: {}\n",
            ),
            (
                "package.json",
                json.dumps({"dependencies": {"foo": "1.0.0"}}),
                json.dumps({"dependencies": {"foo": deep_spec}}),
            ),
        )
        for path, old, new in cases:
            classes = self._classify(path, old, new)
            assert (
                "unclassified" in classes or "major_updates" in classes
            ), (path, classes)


class TestRound40DMutationGaps:
    def _classify(self, path, old, new):
        return auto_mode.classify_boundary(
            _content_facts(path, old, new), _policy()
        )

    def test_round40_d_duplicate_top_level_keys_fail_closed(self):
        base = (
            "lockfileVersion: '9.0'\n"
            "settings:\n  autoInstallPeers: true\n"
            "overrides:\n  foo: 1.0.0\n"
            "importers:\n  .:\n    dependencies:\n      foo: 1.0.0\n"
            "packages:\n  foo@1.0.0: {}\n"
            "snapshots:\n  foo@1.0.0:\n    dependencies:\n      bar: 1.0.0\n"
        )
        v54 = (
            "lockfileVersion: 5.4\nspecifiers:\n  foo: ^1.0.0\n"
            "packages:\n  /foo/1.0.0:\n    resolution: {integrity: old}\n"
        )
        assert auto_mode._parse_pnpm_content(base)[1] is False
        assert auto_mode._parse_pnpm_content(v54)[1] is False
        duplicates = {
            "overrides": base.replace(
                "overrides:\n  foo: 1.0.0\n",
                "overrides:\n  foo: 2.0.0\noverrides:\n  foo: 1.0.0\n",
            ),
            "lockfileVersion": base.replace(
                "lockfileVersion: '9.0'\n",
                "lockfileVersion: '9.1'\nlockfileVersion: '9.0'\n",
            ),
            "snapshots": base + "snapshots:\n  baz@1.0.0: {}\n",
            "packages": base + "packages:\n  baz@1.0.0: {}\n",
            "settings": base + "settings:\n  autoInstallPeers: false\n",
            "time": base
            + "time:\n  foo@1.0.0: 2020-01-01\n"
            + "time:\n  foo@1.0.0: 2021-01-01\n",
            "importers": base
            + "importers:\n  other:\n    dependencies: {}\n",
            "specifiers": v54.replace(
                "specifiers:\n  foo: ^1.0.0\n",
                "specifiers:\n  foo: ^1.0.0\nspecifiers:\n  foo: ^2.0.0\n",
            ),
        }
        for label, text in duplicates.items():
            assert auto_mode._parse_pnpm_content(text)[1] is True, label
        for label in (
            "overrides",
            "lockfileVersion",
            "packages",
            "snapshots",
        ):
            classes = self._classify(
                "pnpm-lock.yaml", base, duplicates[label]
            )
            assert "unclassified" in classes, (label, classes)

    def test_round40_d_duplicate_headers_edges_and_fields_fail_closed(self):
        base = (
            "lockfileVersion: '9.0'\n"
            "importers:\n  .:\n    dependencies:\n      foo: 1.0.0\n"
            "packages:\n  foo@1.0.0: {}\n  bar@1.0.0: {}\n"
            "snapshots:\n  foo@1.0.0:\n    dependencies:\n      bar: 1.0.0\n"
        )
        duplicates = {
            "package-header-block": base.replace(
                "  foo@1.0.0: {}\n",
                "  foo@1.0.0:\n    resolution: {integrity: a}\n"
                "  foo@1.0.0:\n    resolution: {integrity: b}\n",
            ),
            "package-header-inline": base.replace(
                "  foo@1.0.0: {}\n",
                "  foo@1.0.0: {}\n  foo@1.0.0: {}\n",
            ),
            "snapshot-header": base.replace(
                "snapshots:\n  foo@1.0.0:\n",
                "snapshots:\n  foo@1.0.0:\n    dependencies:\n"
                "      bar: 1.0.0\n  foo@1.0.0:\n",
            ),
            "importer-header-block": base.replace(
                "importers:\n  .:\n    dependencies:\n      foo: 1.0.0\n",
                "importers:\n  .:\n    dependencies:\n      foo: 1.0.0\n"
                "  .:\n    dependencies:\n      foo: 1.0.0\n",
            ),
            "importer-header-inline": base.replace(
                "importers:\n  .:\n    dependencies:\n      foo: 1.0.0\n",
                "importers:\n  .:\n    dependencies:\n      foo: 1.0.0\n"
                "  .: {}\n",
            ),
            "snapshot-edge": base.replace(
                "      bar: 1.0.0\n",
                "      bar: 2.0.0\n      bar: 1.0.0\n",
            ),
            "packages-edge": (
                "lockfileVersion: 5.4\nspecifiers:\n  foo: ^1.0.0\n"
                "packages:\n  /foo/1.0.0:\n"
                "    resolution: {integrity: old}\n"
                "    dependencies:\n      bar: 1.0.0\n      bar: 2.0.0\n"
            ),
            "package-direct-field": base.replace(
                "  foo@1.0.0: {}\n",
                "  foo@1.0.0:\n    resolution: {integrity: a}\n"
                "    resolution: {integrity: b}\n",
            ),
            "resolution-child": base.replace(
                "  foo@1.0.0: {}\n",
                "  foo@1.0.0:\n    resolution:\n      integrity: a\n"
                "      integrity: b\n",
            ),
            "meta-header": base.replace(
                "  foo@1.0.0: {}\n",
                "  foo@1.0.0:\n    dependenciesMeta:\n"
                "      bar:\n        injected: true\n"
                "      bar:\n        injected: true\n",
            ),
            "meta-header-value": base.replace(
                "  foo@1.0.0: {}\n",
                "  foo@1.0.0:\n    dependenciesMeta:\n"
                "      bar: {injected: true}\n"
                "      bar: {injected: true}\n",
            ),
            "meta-header-diff-children": base.replace(
                "  foo@1.0.0: {}\n",
                "  foo@1.0.0:\n    dependenciesMeta:\n"
                "      bar:\n        injected: true\n"
                "      bar:\n        dev: true\n",
            ),
            "meta-child": base.replace(
                "  foo@1.0.0: {}\n",
                "  foo@1.0.0:\n    dependenciesMeta:\n"
                "      bar:\n        injected: true\n"
                "        injected: false\n",
            ),
        }
        for label, text in duplicates.items():
            assert auto_mode._parse_pnpm_content(text)[1] is True, label
        for label in (
            "snapshot-edge",
            "package-header-block",
            "importer-header-block",
        ):
            classes = self._classify(
                "pnpm-lock.yaml", base, duplicates[label]
            )
            assert "unclassified" in classes, (label, classes)
        # The edge duplicate guard is per-block, not global: the same
        # dependency key in a packages peer block and a snapshot dependency
        # block stays clean.
        split = (
            "lockfileVersion: '9.0'\n"
            "packages:\n  foo@1.0.0:\n    peerDependencies:\n"
            "      bar: 1.0.0\n"
            "snapshots:\n  foo@1.0.0:\n    dependencies:\n"
            "      bar: 1.0.0\n"
        )
        assert auto_mode._parse_pnpm_content(split)[1] is False
        assert self._classify("pnpm-lock.yaml", split, split) == []

    def test_round40_d_inline_flow_map_duplicate_keys_fail_closed(self):
        def lock_with_resolution(flow):
            return (
                "lockfileVersion: '9.0'\npackages:\n  foo@1.0.0:\n"
                f"    resolution: {flow}\n"
            )

        good = lock_with_resolution("{integrity: GOOD}")
        dup = lock_with_resolution("{integrity: BAD, integrity: GOOD}")
        assert auto_mode._parse_pnpm_content(good)[1] is False
        assert auto_mode._parse_pnpm_content(dup)[1] is True
        for left, right in ((good, dup), (dup, good)):
            classes = self._classify("pnpm-lock.yaml", left, right)
            assert "unclassified" in classes, classes
        assert (
            auto_mode._parse_pnpm_content(
                lock_with_resolution("{nested: {a: 1, a: 2}}")
            )[1]
            is True
        )

        def nested(depth):
            inner = "{a: 1}"
            for index in range(depth):
                inner = "{k%d: %s}" % (index, inner)
            return inner

        assert (
            auto_mode._parse_pnpm_content(
                lock_with_resolution(nested(30))
            )[1]
            is True
        )
        assert (
            auto_mode._parse_pnpm_content(
                lock_with_resolution(nested(40))
            )[1]
            is True
        )

    def test_round40_d_npm_prefix_chain_and_depth_caps_without_recursion(
        self,
    ):
        assert auto_mode._version_from_spec("npm:bar@1.0.0") == (
            True,
            "1.0.0",
        )
        assert auto_mode._version_from_spec("npm:@scope/pkg@^1.2.3") == (
            True,
            "1.2.3",
        )
        assert auto_mode._version_from_spec("npm:foo") == (True, None)
        assert auto_mode._version_from_spec("npm:" * 1500 + "bar") == (
            False,
            None,
        )
        assert auto_mode._version_from_spec(
            "npm:" * 1500 + "foo@1.0.0"
        ) == (True, "1.0.0")
        assert auto_mode._version_from_spec(
            "npm:foo@" * 1500 + "1.0.0"
        ) == (True, "1.0.0")
        assert auto_mode._version_from_spec(
            "npm:" * 1500 + "@scope/pkg"
        ) == (False, None)
        assert auto_mode._version_from_spec("1.0.0", _depth=64) == (
            True,
            "1.0.0",
        )
        assert auto_mode._version_from_spec("1.0.0", _depth=65) == (
            False,
            None,
        )
        assert auto_mode._version_from_patch_spec(
            "patch:foo@1.0.0#a.patch", _depth=64
        ) == (True, "1.0.0")
        assert auto_mode._version_from_patch_spec(
            "patch:foo@1.0.0#a.patch", _depth=65
        ) == (False, None)
        deep_patch = "1.0.0"
        for _ in range(600):
            deep_patch = f"patch:foo@{deep_patch}#a.patch"
        assert auto_mode._version_from_spec(deep_patch) == (False, None)

        deep_spec = "npm:" * 1500 + "bar"
        cases = (
            (
                "pnpm-workspace.yaml",
                "dependencies:\n  foo: 1.0.0\n",
                f"dependencies:\n  foo: {json.dumps(deep_spec)}\n",
            ),
            (
                "pnpm-workspace.yaml",
                "catalog:\n  foo: 1.0.0\n",
                f"catalog:\n  foo: {json.dumps(deep_spec)}\n",
            ),
            (
                "pnpm-workspace.yaml",
                "packageExtensions:\n  react:\n    dependencies:\n"
                "      foo: ^1.0.0\n",
                "packageExtensions:\n  react:\n    dependencies:\n"
                f"      foo: {json.dumps(deep_spec)}\n",
            ),
            (
                "pnpm-lock.yaml",
                "lockfileVersion: '9.0'\nimporters:\n  .:\n"
                "    dependencies:\n      foo:\n"
                "        specifier: ^1.0.0\n        version: 1.0.0\n"
                "packages:\n  foo@1.0.0: {}\n",
                "lockfileVersion: '9.0'\nimporters:\n  .:\n"
                "    dependencies:\n      foo:\n"
                f"        specifier: {json.dumps(deep_spec)}\n"
                "        version: 1.0.0\n"
                "packages:\n  foo@1.0.0: {}\n",
            ),
            (
                "package.json",
                json.dumps({"dependencies": {"foo": "1.0.0"}}),
                json.dumps({"dependencies": {"foo": deep_spec}}),
            ),
        )
        for path, old, new in cases:
            classes = self._classify(path, old, new)
            assert (
                "unclassified" in classes or "major_updates" in classes
            ), (path, classes)


class TestRound41Remediation:
    def _classify(self, path, old, new):
        return auto_mode.classify_boundary(
            _content_facts(path, old, new), _policy()
        )

    def _lock54(self, key):
        return "lockfileVersion: 5.4\npackages:\n  " + key + ": {}\n"

    def _lock9(self, key):
        return "lockfileVersion: '9.0'\npackages:\n  " + key + ": {}\n"

    def _importer_lock(self, value):
        return (
            "lockfileVersion: '9.0'\nimporters:\n  .:\n"
            "    dependencies:\n      foo:\n"
            "        specifier: ^1.0.0\n"
            f"        version: {value}\n"
        )

    def test_round41_a_scoped_peer_underscore_identity(self):
        info = auto_mode._pnpm_package_header_info(
            "/foo/1.2.3_@scope/bar@2.0.0"
        )
        assert info == (
            "foo",
            "1.2.3",
            True,
            False,
            "pnpm-peer:(@scope/bar@__peer__)",
        )
        assert info[4] == auto_mode._pnpm_package_header_info(
            "/foo/1.2.3(@scope/bar@2.0.0)"
        )[4]
        assert (
            auto_mode._pnpm_peer_identity("1.2.3_@scope/bar@2.0.0")
            == "(@scope/bar@__peer__)"
        )
        assert (
            auto_mode._pnpm_strip_descriptor_peer_suffix(
                "link:../a_@scope/bar@2.0.0"
            )
            == "link:../a"
        )
        assert (
            auto_mode._pnpm_normalize_descriptor_peer_suffix(
                "link:../a_@scope/bar@2.0.0"
            )
            == "link:../a(@scope/bar@__peer__)"
        )
        assert auto_mode._pnpm_key_peer_parts(
            "/foo/1.2.3_@scope/bar@2.0.0"
        ) == [("@scope/bar", "2.0.0")]
        assert auto_mode._pnpm_underscore_peer_parts(
            "@scope/bar@2.0.0"
        ) == ("@scope/bar", "2.0.0")
        assert (
            auto_mode._pnpm_underscore_peer_parts("foo/bar@1.0.0")
            is None
        )
        assert auto_mode._pnpm_underscore_peer_parts("path/to") is None

        for old_key, new_key in (
            (
                "/foo/1.2.3_@scope/bar@2.0.0",
                "/foo/1.2.3_@scope/baz@2.0.0",
            ),
            ("/foo/1.2.3", "/foo/1.2.3_@scope/bar@2.0.0"),
        ):
            old, new = self._lock54(old_key), self._lock54(new_key)
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    "pnpm-lock.yaml", left, right
                )
                assert "major_updates" in classes, (
                    old_key,
                    new_key,
                    classes,
                )
                assert "unclassified" not in classes, (
                    old_key,
                    new_key,
                    classes,
                )

        importer_old = self._importer_lock("1.2.3_@scope/bar@2.0.0")
        importer_new = self._importer_lock("1.2.3_@scope/baz@2.0.0")
        for left, right in (
            (importer_old, importer_new),
            (importer_new, importer_old),
        ):
            classes = self._classify("pnpm-lock.yaml", left, right)
            assert "major_updates" in classes, classes
            assert "unclassified" not in classes, classes

        def v9_lock(peer, edge):
            return (
                "lockfileVersion: '9.0'\nimporters:\n  .:\n"
                "    dependencies:\n"
                "      react:\n        specifier: ^18.2.0\n"
                "        version: 18.2.0\n"
                "      react-dom:\n        specifier: ^18.2.0\n"
                "        version: " + peer + "\n"
                "packages:\n  react@18.2.0: {}\n  react-dom@"
                + peer
                + ":\n    peerDependencies:\n"
                "      @scope/react: ^18.2.0\n"
                "snapshots:\n  react@18.2.0: {}\n  react-dom@"
                + peer
                + ":\n    dependencies:\n"
                "      @scope/react: " + edge + "\n"
            )

        for old_peer, new_peer, old_edge, new_edge in (
            (
                "18.2.0_@scope/react@17.0.0",
                "18.2.0_@scope/react@18.0.0",
                "17.0.0",
                "18.0.0",
            ),
            (
                "18.2.0(@scope/react@17.0.0)",
                "18.2.0(@scope/react@18.0.0)",
                "17.0.0",
                "18.0.0",
            ),
        ):
            old = v9_lock(old_peer, old_edge)
            new = v9_lock(new_peer, new_edge)
            assert auto_mode._parse_pnpm_content(old)[1] is False
            assert auto_mode._parse_pnpm_content(new)[1] is False
            for left, right in ((old, new), (new, old)):
                assert (
                    self._classify("pnpm-lock.yaml", left, right) == []
                )

        clean = self._lock54("/foo/1.2.3_@scope/bar@2.0.0")
        assert auto_mode._parse_pnpm_content(clean)[1] is False
        assert self._classify("pnpm-lock.yaml", clean, clean) == []

    def test_round41_b_malformed_version_tails_fail_closed(self):
        assert auto_mode._version_from_spec("1.2.3_beta") == (
            False,
            None,
        )
        assert auto_mode._version_from_spec("1.2.3_gamma") == (
            False,
            None,
        )
        assert auto_mode._version_from_spec("1.2.3 garbage") == (
            False,
            None,
        )
        assert auto_mode._version_from_spec("1.2.3_alpha") == (
            False,
            None,
        )
        assert auto_mode._version_from_spec("1.2.3_react@18.2.0") == (
            True,
            "1.2.3",
        )
        assert auto_mode._version_from_spec(
            "1.2.3(@scope/bar@2.0.0)"
        ) == (True, "1.2.3")
        assert auto_mode._version_from_spec("^1.2.3") == (True, "1.2.3")
        assert auto_mode._version_from_spec("1.0.0 - 1.5.0") == (
            True,
            "1.5.0",
        )
        assert auto_mode._version_from_spec("!=1.0") == (
            True,
            "1.0" + auto_mode._UNBOUNDED_MARKER,
        )
        assert auto_mode._pnpm_package_header_info(
            "foo@1.2.3_beta"
        )[3] is True
        assert auto_mode._pnpm_package_header_info(
            "foo@1.2.3 garbage"
        )[3] is True
        valid_info = auto_mode._pnpm_package_header_info(
            "foo@1.2.3_react@18.2.0"
        )
        assert valid_info[3] is False
        assert valid_info[4] == "pnpm-peer:(react@__peer__)"
        assert auto_mode._pnpm_value_identity("1.2.3_alpha") == (
            False,
            None,
            [],
        )
        good_value = auto_mode._pnpm_value_identity(
            "1.2.3_react@18.2.0"
        )
        assert good_value[0] is True and good_value[1] == "1.2.3"

        for old_key, new_key in (
            ("foo@1.2.3_beta", "foo@1.2.3_gamma"),
            ("foo@1.2.3", "foo@1.2.3_beta"),
            ("foo@1.2.3 garbage", "foo@1.2.3 other"),
        ):
            old, new = self._lock9(old_key), self._lock9(new_key)
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    "pnpm-lock.yaml", left, right
                )
                assert "unclassified" in classes, (
                    old_key,
                    new_key,
                    classes,
                )
        imp_old = self._importer_lock("1.2.3_alpha")
        imp_new = self._importer_lock("1.2.3_beta")
        for left, right in ((imp_old, imp_new), (imp_new, imp_old)):
            classes = self._classify("pnpm-lock.yaml", left, right)
            assert "unclassified" in classes, classes

        peer_old = self._lock9("foo@1.2.3_react@18.2.0")
        peer_new = self._lock9("foo@1.2.3_react@19.0.0")
        for left, right in ((peer_old, peer_new), (peer_new, peer_old)):
            assert self._classify("pnpm-lock.yaml", left, right) == []
        assert self._classify("pnpm-lock.yaml", peer_old, peer_old) == []

    def test_round41_d_flow_sequence_duplicate_scan(self):
        list_dup = (
            "lockfileVersion: '9.0'\npackages:\n  foo@1.0.0:\n"
            "    resolution: {foo: [{a: 1, a: 2}]}\n"
        )
        assert auto_mode._parse_pnpm_content(list_dup)[1] is True
        classes = self._classify(
            "pnpm-lock.yaml", self._lock9("foo@1.0.0"), list_dup
        )
        assert "unclassified" in classes, classes
        assert (
            auto_mode._pnpm_flow_map_duplicate_keys(
                "{foo: [{a: 1, a: 2}]}"
            )
            is True
        )
        assert (
            auto_mode._pnpm_flow_map_duplicate_keys("[{a: 1, a: 2}]")
            is True
        )
        assert (
            auto_mode._pnpm_flow_map_duplicate_keys(
                "{foo: [{a: 1, b: 2}]}"
            )
            is False
        )
        assert auto_mode._pnpm_flow_map_duplicate_keys("[a, b]") is False
        deep = "{k: 1}"
        for _ in range(40):
            deep = "[" + deep + "]"
        deep_lock = (
            "lockfileVersion: '9.0'\npackages:\n  foo@1.0.0:\n"
            f"    resolution: {{foo: {deep}}}\n"
        )
        assert auto_mode._parse_pnpm_content(deep_lock)[1] is True
        shallow = "{k: 1}"
        for _ in range(5):
            shallow = "[" + shallow + "]"
        assert (
            auto_mode._pnpm_flow_map_duplicate_keys(
                "{foo: " + shallow + "}"
            )
            is False
        )
        clean = (
            "lockfileVersion: '9.0'\npackages:\n  foo@1.0.0:\n"
            "    resolution: {integrity: a}\n"
            "    engines: {node: '>=18'}\n"
            "    os: [linux]\n    cpu: [x64]\n"
        )
        assert auto_mode._parse_pnpm_content(clean)[1] is False
        assert self._classify("pnpm-lock.yaml", clean, clean) == []

    def test_round41_e_linear_npm_unwrap(self):
        assert auto_mode._version_from_spec(
            "npm:" * 1500 + "foo"
        ) == (False, None)
        assert auto_mode._version_from_spec(
            "npm:foo@" * 1500 + "1.0.0"
        ) == (True, "1.0.0")
        assert auto_mode._version_from_spec(
            "npm:" * 1500 + "foo@1.0.0"
        ) == (True, "1.0.0")
        assert auto_mode._version_from_spec(
            "npm:@scope/pkg@^1.2.3"
        ) == (True, "1.2.3")
        assert auto_mode._version_from_spec(
            "npm:foo@npm:bar@1.2.3"
        ) == (True, "1.2.3")
        assert auto_mode._version_from_spec("npm:npm:foo") == (
            False,
            None,
        )
        for spec, expected in (
            ("npm:" * 8000 + "foo", (False, None)),
            ("npm:foo@" * 8000 + "1.0.0", (True, "1.0.0")),
        ):
            started = time.perf_counter()
            result = auto_mode._version_from_spec(spec)
            elapsed = time.perf_counter() - started
            assert result == expected, spec[:20]
            assert elapsed < 2.0, (
                f"{len(spec)} chars took {elapsed:.3f}s"
            )


class TestRound41FMutationGaps:
    def _classify(self, path, old, new):
        return auto_mode.classify_boundary(
            _content_facts(path, old, new), _policy()
        )

    def test_round41_f_scoped_underscore_peer_identity_edges(self):
        assert auto_mode._pnpm_underscore_peer_parts(
            "@scope/bar@2.0.0"
        ) == ("@scope/bar", "2.0.0")
        assert auto_mode._pnpm_underscore_peer_parts(
            "react@18.2.0"
        ) == ("react", "18.2.0")
        assert auto_mode._pnpm_underscore_peer_parts(
            "foo/bar@1.0.0"
        ) is None
        assert auto_mode._pnpm_underscore_peer_parts("path/to") is None
        assert auto_mode._pnpm_peer_identity(
            "1.2.3_@scope/bar@2.0.0"
        ) == "(@scope/bar@__peer__)"
        assert (
            auto_mode._pnpm_strip_descriptor_peer_suffix(
                "link:../a_@scope/bar@2.0.0"
            )
            == "link:../a"
        )
        assert (
            auto_mode._pnpm_normalize_descriptor_peer_suffix(
                "link:../a_@scope/bar@2.0.0"
            )
            == "link:../a(@scope/bar@__peer__)"
        )
        assert auto_mode._pnpm_key_peer_parts(
            "/foo/1.2.3_@scope/bar@2.0.0"
        ) == [("@scope/bar", "2.0.0")]
        header = auto_mode._pnpm_package_header_info(
            "/foo/1.2.3_@scope/bar@2.0.0"
        )
        assert header == (
            "foo",
            "1.2.3",
            True,
            False,
            "pnpm-peer:(@scope/bar@__peer__)",
        )
        assert header[4] == auto_mode._pnpm_package_header_info(
            "/foo/1.2.3(@scope/bar@2.0.0)"
        )[4]

        def lock54(key):
            return "lockfileVersion: 5.4\npackages:\n  " + key + ": {}\n"

        for old_key, new_key in (
            (
                "/foo/1.2.3_@scope/bar@2.0.0",
                "/foo/1.2.3_@scope/baz@2.0.0",
            ),
            ("/foo/1.2.3", "/foo/1.2.3_@scope/bar@2.0.0"),
        ):
            old, new = lock54(old_key), lock54(new_key)
            for left, right in ((old, new), (new, old)):
                classes = self._classify("pnpm-lock.yaml", left, right)
                assert "major_updates" in classes, (
                    old_key,
                    new_key,
                    classes,
                )
                assert "unclassified" not in classes, (
                    old_key,
                    new_key,
                    classes,
                )

        def importer(value):
            return (
                "lockfileVersion: '9.0'\nimporters:\n  .:\n"
                "    dependencies:\n      foo:\n"
                "        specifier: ^1.0.0\n"
                f"        version: {value}\n"
            )

        imp_old = importer("1.2.3_@scope/bar@2.0.0")
        imp_new = importer("1.2.3_@scope/baz@2.0.0")
        for left, right in ((imp_old, imp_new), (imp_new, imp_old)):
            classes = self._classify("pnpm-lock.yaml", left, right)
            assert "major_updates" in classes, classes
            assert "unclassified" not in classes, classes

        for key in (
            "/foo/1.2.3_@scope/bar@2.0.0",
            "/foo/1.2.3_react@18.2.0",
        ):
            clean = lock54(key)
            assert auto_mode._parse_pnpm_content(clean)[1] is False, key
            assert self._classify("pnpm-lock.yaml", clean, clean) == []

    def test_round41_f_malformed_version_tails_edges(self):
        for bad in (
            "1.2.3_beta",
            "1.2.3_gamma",
            "1.2.3 garbage",
            "1.2.3_alpha",
            "1.2.3(beta)",
            "1.2.3(foo/bar@1.0.0)",
        ):
            assert auto_mode._version_from_spec(bad) == (False, None), bad
            assert auto_mode._pnpm_package_header_info(
                f"foo@{bad}"
            )[3] is True, bad
            assert auto_mode._pnpm_value_identity(bad) == (
                False,
                None,
                [],
            ), bad
        for good, expected in (
            ("1.2.3_react@18.2.0", (True, "1.2.3")),
            ("1.2.3(@scope/bar@2.0.0)", (True, "1.2.3")),
            ("1.2.3(patch_hash=abc)", (True, "1.2.3")),
            ("^1.2.3", (True, "1.2.3")),
            (">=1.0.0 <2.0.0", (True, "1.0.0")),
            ("1.0.0 - 1.5.0", (True, "1.5.0")),
            ("1.2.3 || 2.0.0", (True, "2.0.0")),
            ("latest", (True, None)),
        ):
            assert auto_mode._version_from_spec(good) == expected, good
        assert auto_mode._version_from_spec("!=1.0") == (
            True,
            "1.0" + auto_mode._UNBOUNDED_MARKER,
        )

        def lock9(key):
            return (
                "lockfileVersion: '9.0'\npackages:\n  " + key + ": {}\n"
            )

        for old_key, new_key in (
            ("foo@1.2.3_beta", "foo@1.2.3_gamma"),
            ("foo@1.2.3", "foo@1.2.3_beta"),
            ("foo@1.2.3 garbage", "foo@1.2.3 other"),
            ("foo@1.2.3(beta)", "foo@1.2.3(other)"),
        ):
            old, new = lock9(old_key), lock9(new_key)
            for left, right in ((old, new), (new, old)):
                classes = self._classify("pnpm-lock.yaml", left, right)
                assert "unclassified" in classes, (
                    old_key,
                    new_key,
                    classes,
                )

        def importer(value):
            return (
                "lockfileVersion: '9.0'\nimporters:\n  .:\n"
                "    dependencies:\n      foo:\n"
                "        specifier: ^1.0.0\n"
                f"        version: {value}\n"
            )

        for left, right in (
            (importer("1.2.3_alpha"), importer("1.2.3_beta")),
            (importer("1.2.3_beta"), importer("1.2.3_alpha")),
        ):
            classes = self._classify("pnpm-lock.yaml", left, right)
            assert "unclassified" in classes, classes
        peer_old = lock9("foo@1.2.3_react@18.2.0")
        peer_new = lock9("foo@1.2.3_react@19.0.0")
        for left, right in ((peer_old, peer_new), (peer_new, peer_old)):
            assert self._classify("pnpm-lock.yaml", left, right) == []

    def test_round41_f_flow_list_duplicate_scan_edges(self):
        def lock(body):
            return (
                "lockfileVersion: '9.0'\npackages:\n  foo@1.0.0:\n"
                f"    {body}\n"
            )

        for dup in (
            "resolution: {foo: [{a: 1, a: 2}]}",
            "resolution: {foo: [[{a: 1, a: 2}]]}",
            "resolution: [{a: 1, a: 2}]",
        ):
            assert auto_mode._parse_pnpm_content(lock(dup))[1] is True, dup
        classes = self._classify(
            "pnpm-lock.yaml",
            lock("resolution: {integrity: a}"),
            lock("resolution: {foo: [{a: 1, a: 2}]}"),
        )
        assert "unclassified" in classes, classes
        assert auto_mode._pnpm_flow_map_duplicate_keys(
            "{foo: [{a: 1, a: 2}]}"
        ) is True
        assert auto_mode._pnpm_flow_map_duplicate_keys(
            "[{a: 1, a: 2}]"
        ) is True
        assert auto_mode._pnpm_flow_map_duplicate_keys(
            "{foo: [[{a: 1, a: 2}]]}"
        ) is True
        deep = "{k: 1}"
        for _ in range(40):
            deep = "[" + deep + "]"
        assert auto_mode._pnpm_flow_map_duplicate_keys(
            "{foo: " + deep + "}"
        ) is True
        assert auto_mode._pnpm_flow_map_duplicate_keys(
            "[" * 40 + "1" + "]" * 40
        ) is True
        assert auto_mode._pnpm_flow_map_duplicate_keys(
            "{foo: [{a: 1, b: 2}]}"
        ) is False
        assert auto_mode._pnpm_flow_map_duplicate_keys(
            "{foo: [[{a: 1, b: 2}]]}"
        ) is False
        assert auto_mode._pnpm_flow_map_duplicate_keys("[a, b]") is False
        shallow = "[" * 5 + "{k: 1}" + "]" * 5
        assert auto_mode._pnpm_flow_map_duplicate_keys(
            "{foo: " + shallow + "}"
        ) is False
        nested = lock(
            "resolution: {foo: [{a: 1, b: 2}]}\n"
            "    os: [linux]\n"
            "    cpu: [x64]"
        )
        assert auto_mode._parse_pnpm_content(nested)[1] is True
        assert self._classify(
            "pnpm-lock.yaml", nested, nested
        ) == ["unclassified"]

    def test_round41_f_linear_npm_unwrap_and_parity(self):
        assert auto_mode._version_from_spec(
            "npm:" * 1500 + "foo"
        ) == (False, None)
        assert auto_mode._version_from_spec(
            "npm:foo@" * 1500 + "1.0.0"
        ) == (True, "1.0.0")
        assert auto_mode._version_from_spec(
            "npm:" * 1500 + "foo@1.0.0"
        ) == (True, "1.0.0")
        assert auto_mode._version_from_spec(
            "npm:" * 1500 + "@scope/pkg"
        ) == (False, None)
        assert auto_mode._version_from_spec("npm:bar@1.0.0") == (
            True,
            "1.0.0",
        )
        assert auto_mode._version_from_spec(
            "npm:@scope/pkg@^1.2.3"
        ) == (True, "1.2.3")
        assert auto_mode._version_from_spec(
            "patch:foo@npm:bar@1.2.3#a.patch"
        ) == (True, "1.2.3")
        assert auto_mode._version_from_spec(
            "npm:foo@patch:bar@1.2.3#a.patch"
        ) == (True, "1.2.3")
        for spec, expected in (
            ("npm:" * 8000 + "foo", (False, None)),
            ("npm:foo@" * 8000 + "1.0.0", (True, "1.0.0")),
            ("npm:" * 8000 + "foo@1.0.0", (True, "1.0.0")),
        ):
            started = time.perf_counter()
            result = auto_mode._version_from_spec(spec)
            elapsed = time.perf_counter() - started
            assert result == expected, len(spec)
            assert elapsed < 2.0, f"{len(spec)} chars took {elapsed:.3f}s"
        deep_spec = "npm:foo@" * 1500 + "2.0.0"
        classes = self._classify(
            "pnpm-workspace.yaml",
            "dependencies:\n  foo: 1.0.0\n",
            f"dependencies:\n  foo: {json.dumps(deep_spec)}\n",
        )
        assert "major_updates" in classes, classes

class TestRound42Remediation:
    def _classify(self, path, old, new):
        return auto_mode.classify_boundary(
            _content_facts(path, old, new), _policy()
        )

    def test_round42_a_linear_version_syntax_and_tails(self):
        for bad in (
            "1.2.3-",
            "1.2.3-+",
            "1.2.3--",
            "1.2.3junk",
            "1.2.3beta",
        ):
            assert auto_mode._version_from_spec(bad) == (False, None), bad
            assert auto_mode._version_from_spec(
                bad, pep440=True
            ) == (False, None), bad
            assert auto_mode._pnpm_package_header_info(
                f"foo@{bad}"
            )[3] is True, bad
        for good in (
            "1.0.0_dev0",
            "1.0.0_post1",
            "1.0.0_rc1",
            "1.0.0+ubuntu_1",
        ):
            assert auto_mode._version_from_spec(
                good, pep440=True
            ) == (True, good), good
        marker = auto_mode._UNBOUNDED_MARKER
        for spec, expected in (
            ("^1.2.3", (True, "1.2.3")),
            ("1.0.0 - 1.5.0", (True, "1.5.0")),
            ("!=1.0", (True, "1.0" + marker)),
            ("~=1.2.3", (True, "1.2.3")),
            (">=1.0.0rc1", (True, "1.0.0rc1" + marker)),
            ("1.2.3 || 2.0.0", (True, "2.0.0")),
            ("latest", (True, None)),
            ("*", (True, None)),
            ("1.2.3_react@18.2.0", (True, "1.2.3")),
            ("1.2.3(@scope/bar@2.0.0)", (True, "1.2.3")),
            ("1.2.3_@scope/bar@2.0.0", (True, "1.2.3")),
            ("1.2.3(patch_hash=abc)", (True, "1.2.3")),
            ("1.2.3(react@__peer__)", (True, "1.2.3")),
        ):
            assert auto_mode._version_from_spec(spec) == expected, spec
        old_pkg = '{"dependencies":{"foo":"1.2.3"}}'
        for bad in (
            "1.2.3-",
            "1.2.3-+",
            "1.2.3--",
            "1.2.3junk",
            "1.2.3beta",
        ):
            new_pkg = '{"dependencies":{"foo":"%s"}}' % bad
            for left, right in ((old_pkg, new_pkg), (new_pkg, old_pkg)):
                classes = self._classify("package.json", left, right)
                assert "unclassified" in classes, (bad, classes)
        old_req = "foo==1.0.0_dev0\n"
        new_req = "foo==2.0.0_dev0\n"
        classes = self._classify("requirements.txt", old_req, new_req)
        assert "major_updates" in classes, classes
        assert "unclassified" not in classes, classes
        for shape in (
            "1.2.3" + "-a" * 8000 + "!",
            "1" + ".1" * 8000 + "!",
        ):
            started = time.perf_counter()
            result = auto_mode._version_from_spec(shape)
            elapsed = time.perf_counter() - started
            assert result == (False, None)
            assert elapsed < 0.5, f"{len(shape)} chars took {elapsed:.3f}s"

    def test_round42_b_strict_underscore_peer_tails(self):
        bad_values = (
            "1.2.3_@",
            "1.2.3_@junk",
            "1.2.3_abc@",
            "1.2.3_a@b@c",
            "1.2.3_@1.2.3",
            "1.2.3_@scope/bar",
            "1.2.3_@scope/bar@2.0.0_extra",
            "1.2.3_@scope/bar@2.0.0@extra",
            "1.2.3_@scope/bar@2.0.0(",
            "1.2.3_@scope/sub/bar@2.0.0",
            "1.2.3_@scope%2Fbar@2.0.0",
            "1.2.3_%40scope%2Fbar@2.0.0",
            "1.2.3_foo/bar@1.0.0",
            "1.2.3(@scope/bar@__peer__)",
            "1.2.3(@scope/bar@%5F%5Fpeer%5F%5F)",
            "1.2.3junk",
            "1.2.3beta",
        )
        for value in bad_values:
            assert auto_mode._version_from_spec(value) == (
                False,
                None,
            ), value
            assert auto_mode._pnpm_strip_peer_suffix(value) == value, value
            assert auto_mode._pnpm_package_header_info(
                f"foo@{value}"
            )[3] is True, value
            assert auto_mode._pnpm_value_identity(value) == (
                False,
                None,
                [],
            ), value
        for value in (
            "1.2.3_beta",
            "1.2.3_alpha",
            "1.2.3 garbage",
            "1.2.3(bad)",
            "1.2.3()",
        ):
            assert auto_mode._version_from_spec(value) == (
                False,
                None,
            ), value
            assert auto_mode._pnpm_package_header_info(
                f"foo@{value}"
            )[3] is True, value
        for value in (
            "1.2.3_react@18.2.0",
            "1.2.3(@scope/bar@2.0.0)",
            "1.2.3_@scope/bar@2.0.0",
            "1.2.3(patch_hash=abc)",
            "1.2.3(react@__peer__)",
        ):
            assert auto_mode._version_from_spec(value) == (
                True,
                "1.2.3",
            ), value
            assert (
                auto_mode._pnpm_strip_peer_suffix(value) == "1.2.3"
            ), value
        assert auto_mode._pnpm_package_header_info(
            "/foo/1.2.3_@scope/bar@2.0.0"
        )[4] == "pnpm-peer:(@scope/bar@__peer__)"

        def lock54(key):
            return "lockfileVersion: 5.4\npackages:\n  " + key + ": {}\n"

        for old_key, new_key in (
            (
                "/foo/1.2.3_@scope/bar@2.0.0",
                "/foo/1.2.3_@scope/baz@2.0.0",
            ),
            ("/foo/1.2.3", "/foo/1.2.3_@scope/bar@2.0.0"),
        ):
            old, new = lock54(old_key), lock54(new_key)
            for left, right in ((old, new), (new, old)):
                classes = self._classify("pnpm-lock.yaml", left, right)
                assert "major_updates" in classes, (
                    old_key,
                    new_key,
                    classes,
                )
                assert "unclassified" not in classes, (
                    old_key,
                    new_key,
                    classes,
                )
        peer_old = (
            "lockfileVersion: '9.0'\npackages:\n"
            "  foo@1.2.3_react@18.2.0: {}\n"
        )
        peer_new = (
            "lockfileVersion: '9.0'\npackages:\n"
            "  foo@1.2.3_react@19.0.0: {}\n"
        )
        for left, right in ((peer_old, peer_new), (peer_new, peer_old)):
            assert self._classify("pnpm-lock.yaml", left, right) == []

        def v5(value):
            return (
                "lockfileVersion: 5.4\npackages:\n"
                f"  /foo/{value}: {{}}\n"
            )

        def v9(value):
            return (
                "lockfileVersion: '9.0'\npackages:\n"
                f"  foo@{value}: {{}}\n"
            )

        def snap(value):
            return (
                "lockfileVersion: '9.0'\nsnapshots:\n"
                f"  foo@{value}: {{}}\n"
            )

        def importer(value):
            return (
                "lockfileVersion: '9.0'\nimporters:\n  .:\n"
                "    dependencies:\n      foo:\n"
                "        specifier: ^1.0.0\n"
                f"        version: {value}\n"
            )

        builders = (
            ("v5", v5),
            ("v9", v9),
            ("snapshots", snap),
            ("importer", importer),
        )
        plain_docs = {
            name: build("1.2.3") for name, build in builders
        }
        for name, build in builders:
            for value in bad_values:
                doc = build(value)
                assert auto_mode._parse_pnpm_content(doc)[1] is True, (
                    name,
                    value,
                )
                plain = plain_docs[name]
                for left, right in ((plain, doc), (doc, plain)):
                    classes = self._classify("pnpm-lock.yaml", left, right)
                    assert "unclassified" in classes, (
                        name,
                        value,
                        classes,
                    )

    def test_round42_c_flow_map_duplicate_keys_and_quotes(self):
        assert auto_mode._pnpm_flow_map_duplicate_keys("{a, a}") is True
        assert auto_mode._pnpm_flow_map_duplicate_keys(
            "{integrity: X, integrity}"
        ) is True
        assert auto_mode._pnpm_flow_map_duplicate_keys("{a}") is False
        assert auto_mode._pnpm_flow_map_duplicate_keys("{a, a: 1}") is True
        assert auto_mode._pnpm_flow_map_duplicate_keys("{a: 1, a}") is True
        assert auto_mode._pnpm_flow_map_duplicate_keys(
            '{"a:b": 1, "a:c": 2}'
        ) is False
        assert auto_mode._pnpm_flow_map_duplicate_keys(
            '{"a:b": 1, "a:b": 2}'
        ) is True
        assert auto_mode._pnpm_flow_map_duplicate_keys(
            "{'a:b': 1, 'a:c': 2}"
        ) is False
        assert auto_mode._pnpm_flow_map_duplicate_keys(
            "{'a:b': 1, 'a:b': 2}"
        ) is True
        assert auto_mode._pnpm_flow_map_duplicate_keys(
            '{"a\\"b:c": 1, "a\\"b:d": 2}'
        ) is False
        assert auto_mode._pnpm_flow_map_duplicate_keys(
            '{"a\\"b:c": 1, "a\\"b:c": 2}'
        ) is True
        for clean in (
            "{foo: [{a: 1, b: 2}]}",
            "[a, b]",
            "{foo: [[{a: 1, b: 2}]]}",
        ):
            assert (
                auto_mode._pnpm_flow_map_duplicate_keys(clean) is False
            ), clean

        def lock(resolution):
            return (
                "lockfileVersion: '9.0'\npackages:\n"
                "  foo@1.0.0:\n"
                f"    resolution: {resolution}\n"
            )

        for clean, dup in (
            ("{a: 1}", "{a, a}"),
            ("{b: 2}", "{b, b}"),
            ("{integrity: X}", "{integrity: X, integrity}"),
            ('{"a:b": 1, "a:c": 2}', '{"a:b": 1, "a:b": 2}'),
        ):
            dup_doc, clean_doc = lock(dup), lock(clean)
            assert auto_mode._parse_pnpm_content(dup_doc)[1] is True, dup
            assert (
                auto_mode._parse_pnpm_content(clean_doc)[1] is False
            ), clean
            for left, right in (
                (dup_doc, clean_doc),
                (clean_doc, dup_doc),
            ):
                classes = self._classify("pnpm-lock.yaml", left, right)
                assert "unclassified" in classes, (dup, clean, classes)


class TestRound42FMutationGaps:
    def _classify(self, path, old, new):
        return auto_mode.classify_boundary(
            _content_facts(path, old, new), _policy()
        )

    def test_round42_f_deep_pure_list_line_trigger(self):
        def lock(resolution):
            return (
                "lockfileVersion: '9.0'\npackages:\n"
                "  foo@1.0.0:\n"
                f"    resolution: {resolution}\n"
            )

        clean = lock("{integrity: a}")
        assert auto_mode._parse_pnpm_content(clean)[1] is False
        deep_list = "[" * 40 + "1" + "]" * 40
        deep = lock(deep_list)
        assert auto_mode._parse_pnpm_content(deep)[1] is True
        assert auto_mode._pnpm_flow_map_duplicate_keys(deep_list) is True
        for left, right in ((clean, deep), (deep, clean)):
            classes = self._classify("pnpm-lock.yaml", left, right)
            assert "unclassified" in classes, classes
        shallow = lock("[" * 5 + "1" + "]" * 5)
        assert auto_mode._parse_pnpm_content(shallow)[1] is True
        assert "unclassified" in self._classify(
            "pnpm-lock.yaml", shallow, shallow
        )

    def test_round42_f_version_syntax_edges_and_timing(self):
        for bad in (
            "1.2.3-",
            "1.2.3-+",
            "1.2.3--",
            "1.2.3junk",
            "1.2.3beta",
        ):
            assert auto_mode._version_from_spec(bad) == (
                False,
                None,
            ), bad
            assert auto_mode._version_from_spec(
                bad, pep440=True
            ) == (False, None), bad
            assert auto_mode._version_range_syntax_ok(bad) is False, bad
            assert (
                auto_mode._version_range_syntax_ok(bad, pep440=True)
                is False
            ), bad
        for good in (
            "1.0.0_dev0",
            "1.0.0_post1",
            "1.0.0_rc1",
            "1.0.0+ubuntu_1",
        ):
            assert auto_mode._version_from_spec(
                good, pep440=True
            ) == (True, good), good
        for good, expected in (
            ("^1.2.3", (True, "1.2.3")),
            ("1.0.0 - 1.5.0", (True, "1.5.0")),
            ("!=1.0", (True, "1.0" + auto_mode._UNBOUNDED_MARKER)),
            (
                ">=1.0.0rc1",
                (True, "1.0.0rc1" + auto_mode._UNBOUNDED_MARKER),
            ),
            ("1.2.3_react@18.2.0", (True, "1.2.3")),
            ("1.2.3(@scope/bar@2.0.0)", (True, "1.2.3")),
            ("1.2.3_@scope/bar@2.0.0", (True, "1.2.3")),
            ("1.2.3(patch_hash=abc)", (True, "1.2.3")),
        ):
            assert auto_mode._version_from_spec(good) == expected, good
        shapes = (
            "1.2.3" + "-a" * 8000 + "!",
            "1" + ".1" * 8000 + "!",
        )
        for shape in shapes:
            assert len(shape) >= 8192
            for pep440 in (False, True):
                started = time.perf_counter()
                result = auto_mode._version_from_spec(
                    shape, pep440=pep440
                )
                elapsed = time.perf_counter() - started
                assert result == (False, None), (len(shape), pep440)
                assert elapsed < 0.5, (
                    f"{len(shape)} chars pep440={pep440} took {elapsed:.3f}s"
                )

    def test_round42_f_malformed_tail_matrix_and_npm_parens(self):
        bad_values = (
            "1.2.3_@",
            "1.2.3_@junk",
            "1.2.3_abc@",
            "1.2.3_a@b@c",
            "1.2.3_@1.2.3",
            "1.2.3_@scope/bar",
            "1.2.3_@scope/bar@2.0.0_extra",
            "1.2.3_@scope/bar@2.0.0@extra",
            "1.2.3_@scope/bar@2.0.0(",
            "1.2.3_@scope/sub/bar@2.0.0",
            "1.2.3_@scope%2Fbar@2.0.0",
            "1.2.3_%40scope%2Fbar@2.0.0",
            "1.2.3_foo/bar@1.0.0",
            "1.2.3(@scope/bar@__peer__)",
            "1.2.3(@scope/bar@%5F%5Fpeer%5F%5F)",
            "1.2.3junk",
            "1.2.3beta",
            "1.2.3_react@18.2.0_extra",
            "1.2.3(react@)",
        )
        for value in bad_values:
            assert auto_mode._version_from_spec(value) == (
                False,
                None,
            ), value
            assert auto_mode._pnpm_strip_peer_suffix(value) == value, value
            assert auto_mode._pnpm_package_header_info(
                f"foo@{value}"
            )[3] is True, value
            assert auto_mode._pnpm_value_identity(value) == (
                False,
                None,
                [],
            ), value

        def v5(value):
            return (
                "lockfileVersion: 5.4\npackages:\n"
                f"  /foo/{value}: {{}}\n"
            )

        def v9(value):
            return (
                "lockfileVersion: '9.0'\npackages:\n"
                f"  foo@{value}: {{}}\n"
            )

        def snap(value):
            return (
                "lockfileVersion: '9.0'\nsnapshots:\n"
                f"  foo@{value}: {{}}\n"
            )

        def importer(value):
            return (
                "lockfileVersion: '9.0'\nimporters:\n  .:\n"
                "    dependencies:\n      foo:\n"
                "        specifier: ^1.0.0\n"
                f"        version: {value}\n"
            )

        builders = (
            ("v5", v5),
            ("v9", v9),
            ("snapshots", snap),
            ("importer", importer),
        )
        plain_docs = {name: build("1.2.3") for name, build in builders}
        for name, build in builders:
            plain = plain_docs[name]
            assert auto_mode._parse_pnpm_content(plain)[1] is False, name
            for value in bad_values:
                doc = build(value)
                assert auto_mode._parse_pnpm_content(doc)[1] is True, (
                    name,
                    value,
                )
                for left, right in ((plain, doc), (doc, plain)):
                    classes = self._classify("pnpm-lock.yaml", left, right)
                    assert "unclassified" in classes, (
                        name,
                        value,
                        classes,
                    )

        for spec in (
            "npm:foo@1.2.3(@scope/bar@__peer__)",
            "npm:foo@1.2.3(@scope/bar@%5F%5Fpeer%5F%5F)",
            "npm:foo@1.2.3(bad)",
            "npm:foo@1.2.3()",
        ):
            assert auto_mode._version_from_spec(spec) == (
                False,
                None,
            ), spec
        for spec in (
            "npm:foo@1.2.3(@scope/bar@2.0.0)",
            "npm:foo@1.2.3(react@__peer__)",
            "npm:foo@1.2.3(patch_hash=abc)",
        ):
            assert auto_mode._version_from_spec(spec) == (
                True,
                "1.2.3",
            ), spec
        for value in (
            "1.2.3_react@18.2.0",
            "1.2.3(@scope/bar@2.0.0)",
            "1.2.3_@scope/bar@2.0.0",
            "1.2.3(patch_hash=abc)",
            "1.2.3(react@__peer__)",
        ):
            assert auto_mode._version_from_spec(value) == (
                True,
                "1.2.3",
            ), value
            assert auto_mode._pnpm_strip_peer_suffix(value) == "1.2.3", value

    def test_round42_f_flow_map_key_only_and_quote_edges(self):
        assert auto_mode._pnpm_flow_map_duplicate_keys("{a, a}") is True
        assert (
            auto_mode._pnpm_flow_map_duplicate_keys(
                "{integrity: X, integrity}"
            )
            is True
        )
        assert (
            auto_mode._pnpm_flow_map_duplicate_keys('{"a:b", "a:c"}')
            is False
        )
        assert (
            auto_mode._pnpm_flow_map_duplicate_keys('{"a:": 1, "a:": 2}')
            is True
        )
        assert (
            auto_mode._pnpm_flow_map_duplicate_keys('{a: 1, "a": 2}')
            is True
        )
        assert (
            auto_mode._pnpm_flow_map_duplicate_keys("{'a': 1, \"a\": 2}")
            is True
        )
        assert (
            auto_mode._pnpm_flow_map_duplicate_keys(
                '{"a\\"b:c": 1, "a\\"b:c": 2}'
            )
            is True
        )
        assert (
            auto_mode._pnpm_flow_map_duplicate_keys(
                '{"a\\"b", "a\\"b"}'
            )
            is True
        )

        def lock(resolution):
            return (
                "lockfileVersion: '9.0'\npackages:\n"
                "  foo@1.0.0:\n"
                f"    resolution: {resolution}\n"
            )

        clean_doc = lock("{integrity: a}")
        assert auto_mode._parse_pnpm_content(clean_doc)[1] is False
        for dup in (
            "{a, a}",
            "{integrity: X, integrity}",
            '{"a:": 1, "a:": 2}',
            '{a: 1, "a": 2}',
        ):
            dup_doc = lock(dup)
            assert auto_mode._parse_pnpm_content(dup_doc)[1] is True, dup
            for left, right in (
                (dup_doc, clean_doc),
                (clean_doc, dup_doc),
            ):
                classes = self._classify("pnpm-lock.yaml", left, right)
                assert "unclassified" in classes, (dup, classes)
        quoted_colon = lock('{"a:b": 1, "a:c": 2}')
        assert auto_mode._parse_pnpm_content(quoted_colon)[1] is False
        assert (
            self._classify("pnpm-lock.yaml", quoted_colon, quoted_colon)
            == []
        )
        for clean in (
            "{foo: [{a: 1, b: 2}]}",
            "[a, b]",
            "{foo: [[{a: 1, b: 2}]]}",
        ):
            assert (
                auto_mode._pnpm_flow_map_duplicate_keys(clean) is False
            ), clean


class TestRound43Remediation:
    def _classify(self, path, old, new):
        return auto_mode.classify_boundary(
            _content_facts(path, old, new), _policy()
        )

    def test_round43_a_slash_tail_fail_closed(self):
        bad_values = (
            "1.2.3_react@18.2.0/extra",
            "1.2.3_react@18.2.0/extra@9.9.9",
            "1.2.3_react@18.2.0/b@2.0.0",
            "1.2.3_react@18.2.0/",
            "1.2.3_react@18.2.0//",
            "1.2.3_a@1.0.0/x",
            "1.2.3_pkg@1.0.0/foo/bar",
            "1.2.3_react@__peer__/extra",
            "1.2.3_react@__peer__/../evil",
        )

        def v5(value):
            return (
                "lockfileVersion: 5.4\npackages:\n"
                f"  /foo/{value}: {{}}\n"
            )

        def v9(value):
            return (
                "lockfileVersion: '9.0'\npackages:\n"
                f"  foo@{value}: {{}}\n"
            )

        def snap(value):
            return (
                "lockfileVersion: '9.0'\nsnapshots:\n"
                f"  foo@{value}: {{}}\n"
            )

        def importer(value):
            return (
                "lockfileVersion: '9.0'\nimporters:\n  .:\n"
                "    dependencies:\n      foo:\n"
                "        specifier: ^1.0.0\n"
                f"        version: {value}\n"
            )

        builders = (
            ("v5", v5),
            ("v9", v9),
            ("snapshots", snap),
            ("importer", importer),
        )
        plain_docs = {name: build("1.2.3") for name, build in builders}
        for value in bad_values:
            assert auto_mode._version_from_spec(value) == (
                False,
                None,
            ), value
            assert auto_mode._pnpm_strip_peer_suffix(value) == value, value
            assert auto_mode._pnpm_package_header_info(
                f"foo@{value}"
            )[3] is True, value
            assert auto_mode._pnpm_value_identity(value) == (
                False,
                None,
                [],
            ), value
            for name, build in builders:
                doc = build(value)
                assert auto_mode._parse_pnpm_content(doc)[1] is True, (
                    name,
                    value,
                )
                plain = plain_docs[name]
                for left, right in ((plain, doc), (doc, plain)):
                    classes = self._classify("pnpm-lock.yaml", left, right)
                    assert "unclassified" in classes, (
                        name,
                        value,
                        classes,
                    )

        peer_swap = (
            v9("1.2.3_react@18.2.0/extra"),
            v9("1.2.3_vue@18.2.0/extra"),
        )
        presence_swap = (
            v9("1.2.3"),
            v9("1.2.3_react@18.2.0/extra"),
        )
        for old_doc, new_doc in (peer_swap, presence_swap):
            for left, right in (
                (old_doc, new_doc),
                (new_doc, old_doc),
            ):
                classes = self._classify("pnpm-lock.yaml", left, right)
                assert "unclassified" in classes, classes

        assert (
            auto_mode._pnpm_strip_peer_suffix("user/1.2.3_peer@1/abc")
            == "user/1.2.3"
        )
        assert auto_mode._pnpm_package_header_info(
            "/github.com/user/1.2.3_peer@1/abc"
        ) == (
            "github.com/user/1.2.3_peer@1",
            None,
            True,
            False,
            "github.com/user/1.2.3_peer@1/abc",
        )
        for value in (
            "1.2.3_react@18.2.0",
            "1.2.3(@scope/bar@2.0.0)",
            "1.2.3_@scope/bar@2.0.0",
            "1.2.3_react@__peer__",
        ):
            assert auto_mode._version_from_spec(value) == (
                True,
                "1.2.3",
            ), value
            assert (
                auto_mode._pnpm_strip_peer_suffix(value) == "1.2.3"
            ), value

    def test_round43_b_malformed_resolution_fail_closed(self):
        def lock(resolution):
            return (
                "lockfileVersion: '9.0'\npackages:\n"
                "  foo@1.0.0:\n"
                f"    resolution: {resolution}\n"
            )

        clean = lock("{integrity: A}")
        assert auto_mode._parse_pnpm_content(clean)[1] is False
        malformed = (
            "nonsenseA",
            "nonsenseB",
            "{integrity: A, junk}",
            "{integrity: A, junk2}",
            "{integrity: A",
        )
        for resolution in malformed:
            doc = lock(resolution)
            assert auto_mode._parse_pnpm_content(doc)[1] is True, resolution
        for old_res, new_res in (
            ("nonsenseA", "nonsenseB"),
            ("{integrity: A, junk}", "{integrity: A, junk2}"),
            ("{integrity: A}", "nonsenseB"),
        ):
            old_doc, new_doc = lock(old_res), lock(new_res)
            for left, right in (
                (old_doc, new_doc),
                (new_doc, old_doc),
            ):
                classes = self._classify("pnpm-lock.yaml", left, right)
                assert "unclassified" in classes, (
                    old_res,
                    new_res,
                    classes,
                )
        for resolution in (
            "{integrity: A}",
            "{tarball: https://example.test/foo-1.0.0.tgz}",
            "{directory: ../pkg, type: directory}",
            '{integrity: "sha512-abc=="}',
            "{integrity: A, }",
        ):
            assert (
                auto_mode._parse_pnpm_content(lock(resolution))[1] is False
            ), resolution
        block = (
            "lockfileVersion: '9.0'\npackages:\n"
            "  foo@1.0.0:\n    resolution:\n      integrity: x\n"
        )
        assert auto_mode._parse_pnpm_content(block)[1] is False

    def test_round43_c_yaml_quote_escape_duplicates(self):
        for text, expected in (
            (r"{'a\': 1, 'a\': 2}", True),
            (r"{'a\': 1, 'b\': 2}", False),
            (r"{'a''b': 1, 'a''b': 2}", True),
            (r"{'a''b': 1, 'a''c': 2}", False),
            ("{'a''b': 1, \"a'b\": 2}", True),
            (r'{"\u0061": 1, "a": 2}', True),
            (r'{"\x61": 1, "a": 2}', True),
            (r'{"\u0061": 1, "b": 2}', False),
            (r'{"\u0061": 1, "\u0061": 2}', True),
            (r'{"\u0061": 1, "\x61": 2}', True),
            (r"{'\x61': 1, a: 2}", False),
            (r'{"a\"b": 1, "a\"b": 2}', True),
            (r'{"a\"b:c": 1, "a\"b:d": 2}', False),
            (r'{"\u0061", a}', True),
        ):
            assert (
                auto_mode._pnpm_flow_map_duplicate_keys(text) is expected
            ), (text, expected)

        def lock(resolution):
            return (
                "lockfileVersion: '9.0'\npackages:\n"
                "  foo@1.0.0:\n"
                f"    resolution: {resolution}\n"
            )

        clean = lock(r"{'a\': 1, 'b\': 2}")
        assert auto_mode._parse_pnpm_content(clean)[1] is False
        for dup_res in (
            r"{'a\': 1, 'a\': 2}",
            r"{'a''b': 1, 'a''b': 2}",
            r'{"\u0061": 1, "a": 2}',
            r'{"\x61": 1, "a": 2}',
        ):
            dup_doc = lock(dup_res)
            assert auto_mode._parse_pnpm_content(dup_doc)[1] is True, dup_res
            for left, right in (
                (clean, dup_doc),
                (dup_doc, clean),
            ):
                classes = self._classify("pnpm-lock.yaml", left, right)
                assert "unclassified" in classes, (dup_res, classes)

    def test_round43_d_pep440_aliases_patch_parens_and_digit_cap(self):
        for suffix in ("alpha1", "beta1", "pre1", "preview1", "rev1", "r1"):
            spec = "1.0.0" + suffix
            assert auto_mode._version_from_spec(
                spec, pep440=True
            ) == (True, spec), spec
            assert auto_mode._version_from_spec(spec) == (
                False,
                None,
            ), spec
        for suffix in ("a1", "b1", "rc1", "dev1", "post1"):
            assert auto_mode._version_from_spec(
                "1.0.0" + suffix, pep440=True
            )[0] is True, suffix
        assert auto_mode._version_from_spec("1.2.3beta") == (False, None)
        assert auto_mode._version_from_spec(
            "1.2.3beta", pep440=True
        ) == (False, None)
        assert auto_mode._version_from_spec(
            "1.0.0alpha", pep440=True
        ) == (False, None)

        for bad_patch in (
            "patch:foo@1.2.3(bad)#a.patch",
            "patch:foo@1.2.3(@scope/bar@__peer__)#a.patch",
            "patch:foo@1.2.3(@scope/bar@%5F%5Fpeer%5F%5F)#a.patch",
        ):
            assert auto_mode._version_from_spec(bad_patch) == (
                False,
                None,
            ), bad_patch
        for good_patch, expected in (
            ("patch:foo@1.2.3#a.patch", "1.2.3"),
            ("patch:foo@1.2.3(react@18.2.0)#a.patch", "1.2.3"),
            ("patch:foo@1.2.3(@scope/bar@2.0.0)#a.patch", "1.2.3"),
            ("patch:foo@1.2.3(react@__peer__)#a.patch", "1.2.3"),
            ("patch:foo@1.2.3(patch_hash=abc)#a.patch", "1.2.3"),
            ("patch:foo@npm:bar@1.2.3#a.patch", "1.2.3"),
            (
                "patch:foo@npm%3A11.1.0%28react%4018.2.0%29#a.patch",
                "11.1.0",
            ),
        ):
            assert auto_mode._version_from_spec(good_patch) == (
                True,
                expected,
            ), good_patch

        assert auto_mode._version_from_spec("1" * 4300) == (
            True,
            "1" * 4300,
        )
        for huge in (
            "1" * 4301,
            "1." + "1" * 4301,
            "!=" + "1" * 4301,
        ):
            assert auto_mode._version_from_spec(huge) == (
                False,
                None,
            ), len(huge)
            assert auto_mode._version_from_spec(
                huge, pep440=True
            ) == (False, None), len(huge)
        assert isinstance(auto_mode._version_key("1" * 5000), tuple)
        old_pkg = '{"dependencies":{"foo":"1.2.3"}}'
        new_pkg = '{"dependencies":{"foo":"%s"}}' % ("1" * 4301)
        for left, right in ((old_pkg, new_pkg), (new_pkg, old_pkg)):
            classes = self._classify("package.json", left, right)
            assert "unclassified" in classes, classes
        old_imp = (
            "lockfileVersion: '9.0'\nimporters:\n  .:\n"
            "    dependencies:\n      foo:\n"
            "        specifier: ^1.0.0\n"
            "        version: 1.2.3\n"
        )
        new_imp = old_imp.replace("version: 1.2.3", "version: " + "1" * 4301)
        for left, right in ((old_imp, new_imp), (new_imp, old_imp)):
            classes = self._classify("pnpm-lock.yaml", left, right)
            assert "unclassified" in classes, classes
        clean_lock = (
            "lockfileVersion: '9.0'\npackages:\n  foo@1.2.3: {}\n"
        )
        huge_lock = (
            "lockfileVersion: '" + "1" * 4301 + "'\n"
            "packages:\n  foo@1.2.3: {}\n"
        )
        assert auto_mode._parse_pnpm_content(huge_lock)[1] is True
        for left, right in ((clean_lock, huge_lock), (huge_lock, clean_lock)):
            classes = self._classify("pnpm-lock.yaml", left, right)
            assert "unclassified" in classes, classes


class TestRound43FMutationGaps:
    def _classify(self, path, old, new):
        return auto_mode.classify_boundary(
            _content_facts(path, old, new), _policy()
        )

    def test_round43_f_slash_tail_matrix_and_peer_swaps(self):
        bad_values = (
            "1.2.3_react@18.2.0/extra",
            "1.2.3_react@18.2.0/extra@9.9.9",
            "1.2.3_react@18.2.0/extra@9.9.9/more",
            "1.2.3_react@18.2.0/b@2.0.0",
            "1.2.3_react@18.2.0/",
            "1.2.3_react@18.2.0//",
            "1.2.3_@scope/bar@2.0.0/extra",
            "1.2.3(@scope/bar@2.0.0)/extra",
            "1.2.3_a@1.0.0/x",
            "1.2.3_pkg@1.0.0/foo/bar",
            "1.2.3_react@__peer__/extra",
            "1.2.3_react@__peer__/extra@1",
            "1.2.3_react@__peer__/",
            "1.2.3_react@__peer__/../evil",
        )

        def v5(value):
            return (
                "lockfileVersion: 5.4\npackages:\n"
                f"  /foo/{value}: {{}}\n"
            )

        def v9(value):
            return (
                "lockfileVersion: '9.0'\npackages:\n"
                f"  foo@{value}: {{}}\n"
            )

        def snap(value):
            return (
                "lockfileVersion: '9.0'\nsnapshots:\n"
                f"  foo@{value}: {{}}\n"
            )

        def importer(value):
            return (
                "lockfileVersion: '9.0'\nimporters:\n  .:\n"
                "    dependencies:\n      foo:\n"
                "        specifier: ^1.0.0\n"
                f"        version: {value}\n"
            )

        builders = (
            ("v5", v5),
            ("v9", v9),
            ("snapshots", snap),
            ("importer", importer),
        )
        plain_docs = {name: build("1.2.3") for name, build in builders}
        for value in bad_values:
            assert auto_mode._version_from_spec(value) == (
                False,
                None,
            ), value
            assert auto_mode._pnpm_strip_peer_suffix(value) == value, value
            assert auto_mode._pnpm_package_header_info(
                f"foo@{value}"
            )[3] is True, value
            assert auto_mode._pnpm_value_identity(value) == (
                False,
                None,
                [],
            ), value
            for name, build in builders:
                doc = build(value)
                assert auto_mode._parse_pnpm_content(doc)[1] is True, (
                    name,
                    value,
                )
                plain = plain_docs[name]
                for left, right in ((plain, doc), (doc, plain)):
                    classes = self._classify("pnpm-lock.yaml", left, right)
                    assert "unclassified" in classes, (
                        name,
                        value,
                        classes,
                    )

        for name, build in builders:
            for old_doc, new_doc in (
                (
                    build("1.2.3_react@18.2.0/extra"),
                    build("1.2.3_vue@18.2.0/extra"),
                ),
                (
                    build("1.2.3"),
                    build("1.2.3_react@18.2.0/extra"),
                ),
            ):
                for left, right in (
                    (old_doc, new_doc),
                    (new_doc, old_doc),
                ):
                    classes = self._classify(
                        "pnpm-lock.yaml", left, right
                    )
                    assert "unclassified" in classes, (
                        name,
                        classes,
                    )
        assert (
            auto_mode._pnpm_strip_peer_suffix("user/1.2.3_peer@1/abc")
            == "user/1.2.3"
        )
        assert (
            auto_mode._pnpm_strip_peer_suffix("user/1.2.3_peer@1/xyz")
            == "user/1.2.3"
        )
        for value in (
            "1.2.3_react@18.2.0",
            "1.2.3(@scope/bar@2.0.0)",
            "1.2.3_@scope/bar@2.0.0",
            "1.2.3_react@__peer__",
        ):
            assert auto_mode._version_from_spec(value) == (
                True,
                "1.2.3",
            ), value
            assert (
                auto_mode._pnpm_strip_peer_suffix(value) == "1.2.3"
            ), value

    def test_round43_f_malformed_resolution_edges(self):
        def lock(resolution):
            return (
                "lockfileVersion: '9.0'\npackages:\n"
                "  foo@1.0.0:\n"
                f"    resolution: {resolution}\n"
            )

        clean = lock("{integrity: A}")
        assert auto_mode._parse_pnpm_content(clean)[1] is False
        for resolution in (
            "{: A}",
            "{integrity}",
            "{}",
            "{integrity: A, : B}",
            "nonsense A",
            "[A]",
            "nonsenseA",
            "{integrity: A, junk}",
        ):
            doc = lock(resolution)
            assert auto_mode._parse_pnpm_content(doc)[1] is True, resolution
            for left, right in ((clean, doc), (doc, clean)):
                classes = self._classify("pnpm-lock.yaml", left, right)
                assert "unclassified" in classes, (
                    resolution,
                    classes,
                )
        for resolution in (
            "{integrity: A}",
            "{integrity: A, }",
            '{integrity: "sha512-abc=="}',
            "{tarball: https://example.test/foo-1.0.0.tgz}",
            "{directory: ../pkg, type: directory}",
        ):
            assert (
                auto_mode._parse_pnpm_content(lock(resolution))[1]
                is False
            ), resolution
        block = (
            "lockfileVersion: '9.0'\npackages:\n"
            "  foo@1.0.0:\n    resolution:\n      integrity: x\n"
        )
        assert auto_mode._parse_pnpm_content(block)[1] is False

    def test_round43_f_single_quote_yaml_and_escapes(self):
        for text, expected in (
            (r"{'a\': 1, 'a\': 2}", True),
            (r"{'a\': 1, 'b\': 2}", False),
            (r"{'a''b': 1, 'a''b': 2}", True),
            (r"{'a''b': 1, 'a''c': 2}", False),
            ("{'a''b': 1, \"a'b\": 2}", True),
            (r"{'\x61': 1, a: 2}", False),
            (r"{'\x61': 1, '\x61': 2}", True),
            (r'{"\u0061": 1, "a": 2}', True),
            (r'{"\x61": 1, "a": 2}', True),
            (r'{"\u0041": 1, "A": 2}', True),
            (r'{"\x41": 1, "A": 2}', True),
            (r'{"\u0061": 1, "b": 2}', False),
            (r'{"\u0061": 1, "\x61": 2}', True),
            (r'{"a\"b": 1, "a\"b": 2}', True),
            (r'{"a\"b:c": 1, "a\"b:d": 2}', False),
        ):
            assert (
                auto_mode._pnpm_flow_map_duplicate_keys(text) is expected
            ), (text, expected)

        def lock(resolution):
            return (
                "lockfileVersion: '9.0'\npackages:\n"
                "  foo@1.0.0:\n"
                f"    resolution: {resolution}\n"
            )

        clean = lock(r"{'a\': 1, 'b\': 2}")
        assert auto_mode._parse_pnpm_content(clean)[1] is False
        for dup_res in (
            r"{'a\': 1, 'a\': 2}",
            r"{'a''b': 1, 'a''b': 2}",
            r'{"\u0061": 1, "a": 2}',
            r'{"\x61": 1, "a": 2}',
        ):
            dup_doc = lock(dup_res)
            assert auto_mode._parse_pnpm_content(dup_doc)[1] is True, dup_res
            for left, right in (
                (clean, dup_doc),
                (dup_doc, clean),
            ):
                classes = self._classify("pnpm-lock.yaml", left, right)
                assert "unclassified" in classes, (dup_res, classes)

    def test_round43_f_aliases_patch_parens_and_digit_cap(self):
        for suffix in ("alpha1", "beta1", "pre1", "preview1", "rev1", "r1"):
            spec = "1.0.0" + suffix
            assert auto_mode._version_from_spec(
                spec, pep440=True
            ) == (True, spec), spec
            assert auto_mode._version_from_spec(spec) == (
                False,
                None,
            ), spec
        for suffix in ("a1", "b1", "rc1", "dev1", "post1"):
            assert auto_mode._version_from_spec(
                "1.0.0" + suffix, pep440=True
            )[0] is True, suffix
        assert auto_mode._version_from_spec("1.2.3beta") == (False, None)
        assert auto_mode._version_from_spec(
            "1.2.3beta", pep440=True
        ) == (False, None)
        assert auto_mode._version_from_spec(
            "1.0.0alpha", pep440=True
        ) == (False, None)

        for bad_patch in (
            "patch:foo@1.2.3(bad)#a.patch",
            "patch:foo@1.2.3(@scope/bar@__peer__)#a.patch",
            "patch:foo@1.2.3(@scope/bar@%5F%5Fpeer%5F%5F)#a.patch",
            "patch:foo@1.2.3()#a.patch",
            "patch:foo@1.2.3(bad)(good)#a.patch",
            "patch:foo@npm:bar@1.2.3(bad)#a.patch",
        ):
            assert auto_mode._version_from_spec(bad_patch) == (
                False,
                None,
            ), bad_patch
        for good_patch, expected in (
            ("patch:foo@1.2.3#a.patch", "1.2.3"),
            ("patch:foo@1.2.3(react@18.2.0)#a.patch", "1.2.3"),
            ("patch:foo@1.2.3(@scope/bar@2.0.0)#a.patch", "1.2.3"),
            ("patch:foo@1.2.3(react@__peer__)#a.patch", "1.2.3"),
            ("patch:foo@1.2.3(patch_hash=abc)#a.patch", "1.2.3"),
            ("patch:foo@npm:bar@1.2.3#a.patch", "1.2.3"),
            (
                "patch:foo@npm%3A11.1.0%28react%4018.2.0%29#a.patch",
                "11.1.0",
            ),
        ):
            assert auto_mode._version_from_spec(good_patch) == (
                True,
                expected,
            ), good_patch

        assert auto_mode._version_from_spec("1" * 4300) == (
            True,
            "1" * 4300,
        )
        for huge in (
            "1" * 4301,
            "1." + "1" * 4301,
            "1" * 4300 + "." + "1" * 4301,
            "1" * 4301 + "." + "1" * 4300,
            "!=" + "1" * 4301,
        ):
            assert auto_mode._version_from_spec(huge) == (
                False,
                None,
            ), len(huge)
            assert auto_mode._version_from_spec(
                huge, pep440=True
            ) == (False, None), len(huge)
        assert isinstance(auto_mode._version_key("1" * 5000), tuple)
        assert auto_mode._version_epoch_major("1" * 5000) is None
        old_pkg = '{"dependencies":{"foo":"1.2.3"}}'
        new_pkg = '{"dependencies":{"foo":"%s"}}' % ("1" * 4301)
        for left, right in ((old_pkg, new_pkg), (new_pkg, old_pkg)):
            classes = self._classify("package.json", left, right)
            assert "unclassified" in classes, classes
        old_imp = (
            "lockfileVersion: '9.0'\nimporters:\n  .:\n"
            "    dependencies:\n      foo:\n"
            "        specifier: ^1.0.0\n"
            "        version: 1.2.3\n"
        )
        new_imp = old_imp.replace("version: 1.2.3", "version: " + "1" * 4301)
        for left, right in ((old_imp, new_imp), (new_imp, old_imp)):
            classes = self._classify("pnpm-lock.yaml", left, right)
            assert "unclassified" in classes, classes

    def test_round43_f_line_trigger_on_non_resolution_flow_list(self):
        def lock(field, value):
            return (
                "lockfileVersion: '9.0'\npackages:\n"
                "  foo@1.0.0:\n"
                f"    {field}: {value}\n"
            )

        clean = lock("os", "[linux]")
        assert auto_mode._parse_pnpm_content(clean)[1] is False
        deep = "[" * 40 + "1" + "]" * 40
        for field in ("os", "cpu"):
            deep_doc = lock(field, deep)
            assert auto_mode._parse_pnpm_content(deep_doc)[1] is True, (
                field,
            )
            for left, right in ((clean, deep_doc), (deep_doc, clean)):
                classes = self._classify("pnpm-lock.yaml", left, right)
                assert "unclassified" in classes, (field, classes)
        shallow = lock("os", "[[1]]")
        assert auto_mode._parse_pnpm_content(shallow)[1] is False
        assert (
            self._classify("pnpm-lock.yaml", shallow, shallow) == []
        )


class TestRound44Remediation:
    def _classify(self, path, old, new):
        return auto_mode.classify_boundary(
            _content_facts(path, old, new), _policy()
        )

    def test_round44_a_plain_scalar_quote_and_malformed_resolution(self):
        assert (
            auto_mode._pnpm_split_inline_list("a'b, c") == ["a'b", " c"]
        )
        assert auto_mode._pnpm_split_inline_list('"a') is None
        assert auto_mode._pnpm_flow_map_entry_split('a: "b') is None
        assert auto_mode._pnpm_flow_map_entry_split("a'b: 1") == (
            "a'b",
            " 1",
        )
        for text in (
            "{integrity: a'b, integrity: c}",
            '{integrity: a"b, integrity: c}',
            "{a'b: 1, c: 1, c: 2}",
            '{a"b: 1, c: 1, c: 2}',
        ):
            assert (
                auto_mode._pnpm_flow_map_duplicate_keys(text) is True
            ), text
        for clean in (
            "{integrity: a'b, tarball: c}",
            '{"integrity": "a\'b", tarball: c}',
            "{c: 1}",
        ):
            assert (
                auto_mode._pnpm_flow_map_duplicate_keys(clean) is False
            ), clean

        def lock(body):
            return (
                "lockfileVersion: '9.0'\npackages:\n"
                f"  foo@1.0.0:\n{body}"
            )

        quoted_res = lock('    resolution: {integrity: "a\'b, integrity: c"}\n')
        plain_res = lock("    resolution: {integrity: x}\n")
        clean_res = lock('    resolution: {integrity: "a\'b"}\n')
        assert auto_mode._parse_pnpm_content(quoted_res)[1] is False
        assert auto_mode._parse_pnpm_content(clean_res)[1] is False
        bad_resolution = lock(
            "    resolution: {integrity: a'b, integrity: c}\n"
        )
        assert auto_mode._parse_pnpm_content(bad_resolution)[1] is True
        for left, right in (
            (plain_res, bad_resolution),
            (bad_resolution, plain_res),
            (quoted_res, bad_resolution),
            (bad_resolution, quoted_res),
        ):
            classes = self._classify("pnpm-lock.yaml", left, right)
            assert "unclassified" in classes, classes

        for field in (
            "peerDependenciesMeta",
            "engines",
            "os",
            "cpu",
            "libc",
        ):
            old = lock(f"    {field}: {{c: 1}}\n")
            for bad_value in (
                f"    {field}: {{a'b: 1, c: 1, c: 2}}\n",
                f'    {field}: {{a"b: 1, c: 1, c: 2}}\n',
            ):
                new = lock(bad_value)
                assert auto_mode._parse_pnpm_content(old)[1] is False
                assert auto_mode._parse_pnpm_content(new)[1] is True
                for left, right in ((old, new), (new, old)):
                    classes = self._classify(
                        "pnpm-lock.yaml", left, right
                    )
                    assert "unclassified" in classes, (
                        field,
                        classes,
                    )

        for malformed in (
            "nonsenseA",
            "nonsenseB",
            "[A]",
            "{integrity: A",
            "{}",
            "{ }",
            "{: A}",
            "{integrity}",
            '{integrity: "a',
            "{integrity: 'a",
            "{integrity: {b: c}}",
            "{integrity: [b, c]}",
            "{integrity: a} {tarball: b}",
            "{integrity: a}}",
            "{{integrity: a}}",
            "{, integrity: a}",
            "{'a'': 1, 'a'': 2}",
            "{'a: 1, 'a': 2}",
            '{"a: 1, "a: 2}',
        ):
            doc = lock(f"    resolution: {malformed}\n")
            assert auto_mode._parse_pnpm_content(doc)[1] is True, malformed
            for left, right in ((plain_res, doc), (doc, plain_res)):
                classes = self._classify("pnpm-lock.yaml", left, right)
                assert "unclassified" in classes, (
                    malformed,
                    classes,
                )
        for malformed_quote in (
            "{'a'': 1, 'a'': 2}",
            "{'a: 1, 'a': 2}",
            '{"a: 1, "a: 2}',
        ):
            assert (
                auto_mode._pnpm_flow_map_duplicate_keys(malformed_quote)
                is True
            ), malformed_quote
        for good in (
            "{integrity: A}",
            "{integrity: A, }",
            "{integrity: \"A\"}",
            "{directory: ../pkg, type: directory}",
        ):
            assert (
                auto_mode._parse_pnpm_content(
                    lock(f"    resolution: {good}\n")
                )[1]
                is False
            ), good
            assert auto_mode._pnpm_resolution_source(good) is not None
        for block_body, expected_bad in (
            ("    resolution:\n      integrity: x\n", False),
            ("    resolution:\n", True),
            ("    resolution:\n      bad: x\n", True),
            ("    resolution:\n      integrity: {a: b}\n", True),
            ("    resolution:\n      integrity: [a, b]\n", True),
            (
                "    resolution:\n      integrity: a\n      integrity: b\n",
                True,
            ),
            ("    resolution:\n      integrity: x\n      tarball:\n", True),
        ):
            assert (
                auto_mode._parse_pnpm_content(lock(block_body))[1]
                is expected_bad
            ), block_body

        huge = "1" * 4301
        unchanged = "<" + huge
        assert (
            auto_mode._adjust_exclusive_upper_bounds(unchanged)
            == unchanged
        )
        assert auto_mode._adjust_exclusive_upper_bounds("<2.0.0") == "<1.0.0"

        old_go = "module a\n\ngo 1.22\n\nrequire foo v1.2.3\n"
        new_go = "module a\n\ngo 1.22\n\nrequire foo v" + huge + "\n"
        old_sum = "foo v1.2.3 h1:abc=\n"
        new_sum = "foo v" + huge + " h1:abc=\n"
        for path, kind, old, new in (
            ("go.mod", "go_mod", old_go, new_go),
            ("go.sum", "go_sum", old_sum, new_sum),
        ):
            assert auto_mode._parse_manifest_content(old, kind, path)[1] is False
            assert auto_mode._parse_manifest_content(new, kind, path)[1] is True
            for left, right in ((old, new), (new, old)):
                classes = self._classify(path, left, right)
                assert "unclassified" in classes, (path, classes)
        assert (
            auto_mode._parse_manifest_content(
                "module a\n\ngo 1.22\n\nrequire foo v" + "1" * 4300 + "\n",
                "go_mod",
                "go.mod",
            )[1]
            is False
        )

    def test_round44_a_workspace_yaml_escapes_and_alias_retarget(self):
        def classify(old, new):
            return self._classify("pnpm-workspace.yaml", old, new)

        escaped_section = (
            "dependencies:\n  foo: ^1.0.0\n  qux: ^1.0.0\n"
        )
        escaped_section_new = (
            '"dependencie\\u0073":\n  foo: ^2.0.0\n  qux: ^2.0.0\n'
        )
        assert (
            auto_mode._parse_pnpm_workspace_content(escaped_section_new)[1]
            is False
        )
        classes = classify(escaped_section, escaped_section_new)
        assert "major_updates" in classes, classes
        assert "unclassified" not in classes, classes

        dep_key_old = "dependencies:\n  foo: ^1.0.0\n  bar: ^1.0.0\n"
        dep_key_new = (
            'dependencies:\n  foo: ^1.0.0\n  "\\u0062ar": ^2.0.0\n'
        )
        assert auto_mode._parse_pnpm_workspace_content(dep_key_new)[1] is False
        classes = classify(dep_key_old, dep_key_new)
        assert "major_updates" in classes, classes
        assert "unclassified" not in classes, classes

        same_old = "dependencies:\n  foo: ^1.0.0\n"
        same_new = '"dependencie\\u0073":\n  foo: ^1.0.0\n'
        assert classify(same_old, same_new) == []
        assert classify(same_new, same_old) == []

        mixed_old = "dependencies:\n  foo: ^1.0.0\n  bar: ^1.0.0\n"
        mixed_new = (
            "dependencies:\n  foo: ^1.0.0\n"
            '"dependencie\\u0073":\n  bar: ^9.0.0\n'
        )
        assert auto_mode._parse_pnpm_workspace_content(mixed_new)[1] is True
        for left, right in (
            (mixed_old, mixed_new),
            (mixed_new, mixed_old),
        ):
            classes = classify(left, right)
            assert "unclassified" in classes, classes

        for old, new in (
            (
                "dependencies:\n  foo: ^1.0.0\n",
                'dependencies:\n  foo: "\\u005e2.0.0"\n',
            ),
            (
                "catalog:\n  foo: ^1.0.0\n",
                '"catalog":\n  "\\u0066oo": ^2.0.0\n',
            ),
            (
                "catalogs:\n  default:\n    foo: ^1.0.0\n",
                'catalogs:\n  "\\u0064efault":\n    foo: ^2.0.0\n',
            ),
            (
                "overrides:\n  foo: ^1.0.0\n",
                'overrides:\n  "\\u0066oo": ^2.0.0\n',
            ),
        ):
            assert auto_mode._parse_pnpm_workspace_content(new)[1] is False
            classes = classify(old, new)
            assert "major_updates" in classes, (new, classes)
            assert "unclassified" not in classes, (new, classes)

        escaped_unknown = '"\\u0066oo": bar\n'
        assert auto_mode._parse_pnpm_workspace_content(escaped_unknown)[1] is True
        for left, right in (
            ("packages:\n  - 'packages/*'\n", escaped_unknown),
            (escaped_unknown, "packages:\n  - 'packages/*'\n"),
        ):
            classes = classify(left, right)
            assert "unclassified" in classes, classes
        assert (
            auto_mode._parse_pnpm_workspace_content("foo: bar\n")[1]
            is False
        )

        alias_old = (
            "dependencies:\n  foo: npm:bar@^1.0.0\n  qux: ^1.0.0\n"
        )
        for alias_new in (
            "dependencies:\n  foo: npm:baz@^5.0.0\n  qux: ^1.0.0\n",
            "dependencies:\n  foo: npm:baz@^1.0.0\n  qux: ^1.0.0\n",
        ):
            assert (
                auto_mode._parse_pnpm_workspace_content(alias_new)[1]
                is False
            )
            classes = classify(alias_old, alias_new)
            assert "major_updates" in classes, classes
            assert "unclassified" not in classes, classes
            reverse = classify(alias_new, alias_old)
            assert "major_updates" in reverse, reverse

    def test_round44_a_lock_escaped_keys_and_peer_markers(self):
        def lock9(body):
            return "lockfileVersion: '9.0'\n" + body

        old_pkg = lock9("packages:\n  foo@1.0.0: {}\n")
        new_pkg = lock9('packages:\n  "f\\u006fo@2.0.0": {}\n')
        assert auto_mode._parse_pnpm_content(old_pkg)[1] is False
        assert auto_mode._parse_pnpm_content(new_pkg)[1] is False
        classes = self._classify("pnpm-lock.yaml", old_pkg, new_pkg)
        assert "major_updates" in classes, classes
        assert "unclassified" not in classes, classes

        old_snap = lock9(
            "snapshots:\n  foo@1.0.0:\n    dependencies:\n      bar: 1.0.0\n"
        )
        new_snap = lock9(
            'snapshots:\n  "f\\u006fo@2.0.0":\n'
            "    dependencies:\n      bar: 1.0.0\n"
        )
        assert auto_mode._parse_pnpm_content(old_snap)[1] is False
        assert auto_mode._parse_pnpm_content(new_snap)[1] is False
        classes = self._classify("pnpm-lock.yaml", old_snap, new_snap)
        assert "major_updates" in classes, classes
        assert "unclassified" not in classes, classes

        old_imp = lock9(
            "importers:\n  .:\n    dependencies:\n      foo:\n"
            "        specifier: ^1.0.0\n        version: 1.0.0\n"
        )
        new_imp = lock9(
            'importers:\n  .:\n    dependencies:\n      "f\\u006fo":\n'
            "        specifier: ^2.0.0\n        version: 2.0.0\n"
        )
        assert auto_mode._parse_pnpm_content(old_imp)[1] is False
        assert auto_mode._parse_pnpm_content(new_imp)[1] is False
        classes = self._classify("pnpm-lock.yaml", old_imp, new_imp)
        assert "major_updates" in classes, classes
        assert "unclassified" not in classes, classes
        assert auto_mode._strip_pnpm_quotes('"f\\u006fo@2.0.0"') == "foo@2.0.0"

        assert (
            auto_mode._pnpm_peer_identity("1.0.0(react@__peer__)")
            == "(react@%5F%5Fpeer%5F%5F)"
        )
        marker_info = auto_mode._pnpm_package_header_info(
            "foo@1.0.0(react@__peer__)"
        )
        assert marker_info[4] == "pnpm-peer:(react@%5F%5Fpeer%5F%5F)"
        assert auto_mode._pnpm_key_peer_parts(
            "foo@1.0.0(react@__peer__)"
        ) == [("react", "__peer__")]
        assert auto_mode._pnpm_key_peer_parts(
            "foo@1.0.0_react@__peer__"
        ) == [("react", "__peer__")]

        def v6(keys):
            return "lockfileVersion: '6.0'\npackages:\n" + "".join(
                f"  {key}: {{}}\n" for key in keys
            )

        for old_keys, new_keys in (
            (
                ["foo@1.0.0(react@__peer__)"],
                ["foo@1.0.0(vue@__peer__)"],
            ),
            (["foo@1.0.0"], ["foo@1.0.0(react@__peer__)"]),
            (["foo@1.0.0(react@__peer__)"], ["foo@1.0.0"]),
            (
                ["foo@1.0.0_react@__peer__"],
                ["foo@1.0.0_vue@__peer__"],
            ),
            (["foo@1.0.0"], ["foo@1.0.0_react@__peer__"]),
        ):
            old, new = v6(old_keys), v6(new_keys)
            assert auto_mode._parse_pnpm_content(old)[1] is False
            assert auto_mode._parse_pnpm_content(new)[1] is False
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    "pnpm-lock.yaml", left, right
                )
                assert "major_updates" in classes, classes
                assert "unclassified" not in classes, classes


class TestRound44FMutationGaps:
    def _classify(self, path, old, new):
        return auto_mode.classify_boundary(
            _content_facts(path, old, new), _policy()
        )

    def test_round44_f_plain_quote_and_malformed_resolution_edges(self):
        assert auto_mode._pnpm_split_inline_list("a'b, c") == [
            "a'b",
            " c",
        ]
        assert auto_mode._pnpm_split_inline_list('"a, b"') == ['"a, b"']
        assert auto_mode._pnpm_split_inline_list('"a') is None
        assert auto_mode._pnpm_split_inline_list("'a") is None
        assert auto_mode._pnpm_split_inline_list('"a" x') is None
        assert auto_mode._pnpm_flow_map_entry_split("a'b: 1") == (
            "a'b",
            " 1",
        )
        assert auto_mode._pnpm_flow_map_entry_split('"a:b": 1') == (
            '"a:b"',
            " 1",
        )
        assert auto_mode._pnpm_flow_map_entry_split('a: "b') is None
        assert auto_mode._pnpm_flow_map_entry_split("a: 'b") is None
        for text in (
            "{integrity: a'b, integrity: c}",
            '{integrity: a"b, integrity: c}',
            "{a'b: 1, c: 1, c: 2}",
            '{a"b: 1, c: 1, c: 2}',
            "{'a'': 1, 'a'': 2}",
            "{'a: 1, 'a': 2}",
            '{"a: 1, "a: 2}',
        ):
            assert (
                auto_mode._pnpm_flow_map_duplicate_keys(text) is True
            ), text
        for clean in (
            "{integrity: a'b, tarball: c}",
            '{"integrity": "a\'b", tarball: c}',
            "{c: 1}",
            '{"a:b": 1, "a:c": 2}',
        ):
            assert (
                auto_mode._pnpm_flow_map_duplicate_keys(clean) is False
            ), clean

        def lock(body):
            return (
                "lockfileVersion: '9.0'\npackages:\n"
                f"  foo@1.0.0:\n{body}"
            )

        quoted_res = lock('    resolution: {integrity: "a\'b, integrity: c"}\n')
        plain_res = lock("    resolution: {integrity: x}\n")
        clean_res = lock('    resolution: {integrity: "a\'b"}\n')
        bad_resolution = lock(
            "    resolution: {integrity: a'b, integrity: c}\n"
        )
        assert auto_mode._parse_pnpm_content(quoted_res)[1] is False
        assert auto_mode._parse_pnpm_content(clean_res)[1] is False
        assert auto_mode._parse_pnpm_content(bad_resolution)[1] is True
        for left, right in (
            (plain_res, bad_resolution),
            (bad_resolution, plain_res),
            (quoted_res, bad_resolution),
            (bad_resolution, quoted_res),
        ):
            classes = self._classify("pnpm-lock.yaml", left, right)
            assert "unclassified" in classes, classes

        for field in (
            "peerDependenciesMeta",
            "engines",
            "os",
            "cpu",
            "libc",
        ):
            old = lock(f"    {field}: {{c: 1}}\n")
            for bad_value in (
                f"    {field}: {{a'b: 1, c: 1, c: 2}}\n",
                f'    {field}: {{a"b: 1, c: 1, c: 2}}\n',
            ):
                new = lock(bad_value)
                assert auto_mode._parse_pnpm_content(old)[1] is False
                assert auto_mode._parse_pnpm_content(new)[1] is True
                for left, right in ((old, new), (new, old)):
                    classes = self._classify(
                        "pnpm-lock.yaml", left, right
                    )
                    assert "unclassified" in classes, (
                        field,
                        classes,
                    )

        for malformed in (
            "nonsenseA",
            "[A]",
            "{}",
            "{ }",
            "{: A}",
            "{integrity}",
            '{integrity: "a',
            "{integrity: 'a",
            "{integrity: {b: c}}",
            "{integrity: [b, c]}",
            "{tarball: {a: b}}",
            "{directory: [x]}",
            "{integrity: a} {tarball: b}",
            "{integrity: a}}",
            "{{integrity: a}}",
            "{, integrity: a}",
            "{'a'': 1, 'a'': 2}",
            "{'a: 1, 'a': 2}",
            '{"a: 1, "a: 2}',
        ):
            doc = lock(f"    resolution: {malformed}\n")
            assert auto_mode._parse_pnpm_content(doc)[1] is True, malformed
            for left, right in ((plain_res, doc), (doc, plain_res)):
                classes = self._classify("pnpm-lock.yaml", left, right)
                assert "unclassified" in classes, (
                    malformed,
                    classes,
                )
        for good in (
            "{integrity: A}",
            "{integrity: A, }",
            '{integrity: "A"}',
            '{integrity: "a\'b", tarball: c}',
            "{directory: ../pkg, type: directory}",
        ):
            assert (
                auto_mode._parse_pnpm_content(
                    lock(f"    resolution: {good}\n")
                )[1]
                is False
            ), good
            assert auto_mode._pnpm_resolution_source(good) is not None
        for block_body, expected_bad in (
            ("    resolution:\n      integrity: x\n", False),
            (
                "    resolution:\n      tarball: https://e/a.tgz\n",
                False,
            ),
            ("    resolution:\n      directory: ../pkg\n", False),
            (
                "    resolution:\n      integrity: x\n"
                "      tarball: https://e/a.tgz\n",
                False,
            ),
            ("    resolution:\n", True),
            ("    resolution:\n      bad: x\n", True),
            ("    resolution:\n      integrity: {a: b}\n", True),
            ("    resolution:\n      integrity: [a, b]\n", True),
            (
                "    resolution:\n      integrity: x\n"
                "      integrity: y\n",
                True,
            ),
            ("    resolution:\n      integrity: x\n      tarball:\n", True),
        ):
            assert (
                auto_mode._parse_pnpm_content(lock(block_body))[1]
                is expected_bad
            ), block_body

    def test_round44_f_yaml_escape_workspace_and_lock_edges(self):
        def workspace(old, new):
            return self._classify("pnpm-workspace.yaml", old, new)

        for old, new in (
            (
                "dependencies:\n  foo: ^1.0.0\n  qux: ^1.0.0\n",
                '"dependencie\\u0073":\n  foo: ^2.0.0\n  qux: ^2.0.0\n',
            ),
            (
                "devDependencies:\n  foo: ^1.0.0\n",
                '"devDependencie\\u0073":\n  foo: ^2.0.0\n',
            ),
            (
                "optionalDependencies:\n  foo: ^1.0.0\n",
                '"optionalDependencie\\u0073":\n  foo: ^2.0.0\n',
            ),
        ):
            assert (
                auto_mode._parse_pnpm_workspace_content(new)[1] is False
            ), new
            classes = workspace(old, new)
            assert "major_updates" in classes, classes
            assert "unclassified" not in classes, classes

        for old, new in (
            (
                "dependencies:\n  foo: ^1.0.0\n  bar: ^1.0.0\n",
                'dependencies:\n  foo: ^1.0.0\n  "\\u0062ar": ^2.0.0\n',
            ),
            (
                "dependencies:\n  foo: ^1.0.0\n",
                'dependencies:\n  foo: "\\u005e2.0.0"\n',
            ),
            (
                "catalog:\n  foo: ^1.0.0\n",
                '"catalog":\n  "\\u0066oo": ^2.0.0\n',
            ),
            (
                "catalogs:\n  default:\n    foo: ^1.0.0\n",
                'catalogs:\n  "\\u0064efault":\n    foo: ^2.0.0\n',
            ),
            (
                "overrides:\n  foo: ^1.0.0\n",
                'overrides:\n  "\\u0066oo": ^2.0.0\n',
            ),
        ):
            assert (
                auto_mode._parse_pnpm_workspace_content(new)[1] is False
            ), new
            classes = workspace(old, new)
            assert "major_updates" in classes, (new, classes)
            assert "unclassified" not in classes, (new, classes)

        same_old = "dependencies:\n  foo: ^1.0.0\n"
        same_new = '"dependencie\\u0073":\n  foo: ^1.0.0\n'
        assert workspace(same_old, same_new) == []
        assert workspace(same_new, same_old) == []
        escaped_unknown = '"\\u0066oo": bar\n'
        assert (
            auto_mode._parse_pnpm_workspace_content(escaped_unknown)[1]
            is True
        )
        for left, right in (
            ("packages:\n  - 'packages/*'\n", escaped_unknown),
            (escaped_unknown, "packages:\n  - 'packages/*'\n"),
        ):
            classes = workspace(left, right)
            assert "unclassified" in classes, classes
        assert (
            auto_mode._parse_pnpm_workspace_content("foo: bar\n")[1]
            is False
        )

        def lock9(body):
            return "lockfileVersion: '9.0'\n" + body

        old_pkg = lock9("packages:\n  foo@1.0.0: {}\n")
        new_pkg = lock9('packages:\n  "f\\u006fo@2.0.0": {}\n')
        assert auto_mode._parse_pnpm_content(old_pkg)[1] is False
        assert auto_mode._parse_pnpm_content(new_pkg)[1] is False
        classes = self._classify("pnpm-lock.yaml", old_pkg, new_pkg)
        assert "major_updates" in classes, classes
        assert "unclassified" not in classes, classes
        same_pkg = lock9('packages:\n  "f\\u006fo@1.0.0": {}\n')
        assert self._classify("pnpm-lock.yaml", old_pkg, same_pkg) == []
        unquoted_escaped = lock9("packages:\n  foo@\\u0032.0.0: {}\n")
        assert auto_mode._parse_pnpm_content(unquoted_escaped)[1] is True
        for left, right in (
            (old_pkg, unquoted_escaped),
            (unquoted_escaped, old_pkg),
        ):
            classes = self._classify("pnpm-lock.yaml", left, right)
            assert "unclassified" in classes, classes
        bad_escape = lock9('packages:\n  "foo@\\uZZZZ": {}\n')
        assert auto_mode._parse_pnpm_content(bad_escape)[1] is True
        for left, right in ((old_pkg, bad_escape), (bad_escape, old_pkg)):
            classes = self._classify("pnpm-lock.yaml", left, right)
            assert "unclassified" in classes, classes

        old_snap = lock9(
            "snapshots:\n  foo@1.0.0:\n    dependencies:\n      bar: 1.0.0\n"
        )
        new_snap = lock9(
            'snapshots:\n  "f\\u006fo@2.0.0":\n'
            "    dependencies:\n      bar: 1.0.0\n"
        )
        assert auto_mode._parse_pnpm_content(old_snap)[1] is False
        assert auto_mode._parse_pnpm_content(new_snap)[1] is False
        classes = self._classify("pnpm-lock.yaml", old_snap, new_snap)
        assert "major_updates" in classes, classes
        assert "unclassified" not in classes, classes

        old_imp = lock9(
            "importers:\n  .:\n    dependencies:\n      foo:\n"
            "        specifier: ^1.0.0\n        version: 1.0.0\n"
        )
        new_imp = lock9(
            'importers:\n  .:\n    dependencies:\n      "f\\u006fo":\n'
            "        specifier: ^2.0.0\n        version: 2.0.0\n"
        )
        assert auto_mode._parse_pnpm_content(old_imp)[1] is False
        assert auto_mode._parse_pnpm_content(new_imp)[1] is False
        classes = self._classify("pnpm-lock.yaml", old_imp, new_imp)
        assert "major_updates" in classes, classes
        assert "unclassified" not in classes, classes
        escaped_same_ver = lock9(
            "importers:\n  .:\n    dependencies:\n      foo:\n"
            '        specifier: ^1.0.0\n        version: "\\u0031.0.0"\n'
        )
        assert (
            auto_mode._parse_pnpm_content(escaped_same_ver)[1] is False
        )
        assert (
            self._classify("pnpm-lock.yaml", old_imp, escaped_same_ver)
            == []
        )
        escaped_huge_ver = lock9(
            "importers:\n  .:\n    dependencies:\n      foo:\n"
            '        specifier: ^1.0.0\n        version: "\\u0032.0.0"\n'
        )
        classes = self._classify(
            "pnpm-lock.yaml", old_imp, escaped_huge_ver
        )
        assert "major_updates" in classes, classes
        assert (
            auto_mode._strip_pnpm_quotes('"f\\u006fo@2.0.0"')
            == "foo@2.0.0"
        )

    def test_round44_f_marker_peer_and_alias_edges(self):
        assert (
            auto_mode._pnpm_peer_identity("1.0.0(react@__peer__)")
            == "(react@%5F%5Fpeer%5F%5F)"
        )
        assert (
            auto_mode._pnpm_peer_identity("1.0.0_react@__peer__")
            == "(react@%5F%5Fpeer%5F%5F)"
        )
        info = auto_mode._pnpm_package_header_info(
            "foo@1.0.0(react@__peer__)"
        )
        assert info[4] == "pnpm-peer:(react@%5F%5Fpeer%5F%5F)"
        assert (
            auto_mode._pnpm_package_header_info(
                "foo@1.0.0_react@__peer__"
            )[4]
            == info[4]
        )
        assert auto_mode._pnpm_key_peer_parts(
            "foo@1.0.0(react@__peer__)"
        ) == [("react", "__peer__")]
        assert auto_mode._pnpm_key_peer_parts(
            "foo@1.0.0_react@__peer__"
        ) == [("react", "__peer__")]

        for lock_version in ("6.0", "9.0"):
            def build(keys):
                return (
                    f"lockfileVersion: '{lock_version}'\npackages:\n"
                    + "".join(f"  {key}: {{}}\n" for key in keys)
                )

            for old_keys, new_keys in (
                (
                    ["foo@1.0.0(react@__peer__)"],
                    ["foo@1.0.0(vue@__peer__)"],
                ),
                (["foo@1.0.0"], ["foo@1.0.0(react@__peer__)"]),
                (["foo@1.0.0(react@__peer__)"], ["foo@1.0.0"]),
                (
                    ["foo@1.0.0_react@__peer__"],
                    ["foo@1.0.0_vue@__peer__"],
                ),
                (["foo@1.0.0"], ["foo@1.0.0_react@__peer__"]),
            ):
                old, new = build(old_keys), build(new_keys)
                assert auto_mode._parse_pnpm_content(old)[1] is False
                assert auto_mode._parse_pnpm_content(new)[1] is False
                for left, right in ((old, new), (new, old)):
                    classes = self._classify(
                        "pnpm-lock.yaml", left, right
                    )
                    assert "major_updates" in classes, (
                        lock_version,
                        classes,
                    )
                    assert "unclassified" not in classes, classes

        def workspace(old, new):
            return self._classify("pnpm-workspace.yaml", old, new)

        alias_old = (
            "dependencies:\n  foo: npm:bar@^1.0.0\n  qux: ^1.0.0\n"
        )
        for alias_new in (
            "dependencies:\n  foo: npm:baz@^5.0.0\n  qux: ^1.0.0\n",
            "dependencies:\n  foo: npm:baz@^1.0.0\n  qux: ^1.0.0\n",
        ):
            assert (
                auto_mode._parse_pnpm_workspace_content(alias_new)[1]
                is False
            )
            classes = workspace(alias_old, alias_new)
            assert "major_updates" in classes, classes
            assert "unclassified" not in classes, classes
            reverse = workspace(alias_new, alias_old)
            assert "major_updates" in reverse, reverse
        bumped = (
            "dependencies:\n  foo: npm:bar@^2.0.0\n  qux: ^1.0.0\n"
        )
        assert auto_mode._parse_pnpm_workspace_content(bumped)[1] is False
        classes = workspace(alias_old, bumped)
        assert "major_updates" in classes, classes
        assert "unclassified" not in classes, classes
        assert workspace(bumped, alias_old) == []
        unchanged = (
            "dependencies:\n  foo: npm:bar@^1.0.0\n  qux: ^1.0.0\n"
        )
        assert workspace(alias_old, unchanged) == []
        assert workspace(unchanged, alias_old) == []

    def test_round44_f_digit_guards_and_go_mod_edges(self):
        huge = "1" * 4301
        assert (
            auto_mode._adjust_exclusive_upper_bounds("<" + huge)
            == "<" + huge
        )
        assert auto_mode._adjust_exclusive_upper_bounds(
            "<" + "1" * 4300
        ) == "<" + "1" * 4299 + "0.0.0"
        assert (
            auto_mode._adjust_exclusive_upper_bounds("<2.0.0")
            == "<1.0.0"
        )
        assert (
            auto_mode._adjust_exclusive_upper_bounds("<1.0.0")
            == "<0.0.0"
        )
        old_go = "module a\n\ngo 1.22\n\nrequire foo v1.2.3\n"
        new_go = "module a\n\ngo 1.22\n\nrequire foo v" + huge + "\n"
        old_sum = "foo v1.2.3 h1:abc=\n"
        new_sum = "foo v" + huge + " h1:abc=\n"
        for path, kind, old, new in (
            ("go.mod", "go_mod", old_go, new_go),
            ("go.sum", "go_sum", old_sum, new_sum),
        ):
            assert (
                auto_mode._parse_manifest_content(old, kind, path)[1]
                is False
            )
            assert (
                auto_mode._parse_manifest_content(new, kind, path)[1]
                is True
            )
            for left, right in ((old, new), (new, old)):
                classes = self._classify(path, left, right)
                assert "unclassified" in classes, (path, classes)
        old_replace = old_go + "replace foo => bar v1.2.3\n"
        new_replace = old_go + "replace foo => bar v" + huge + "\n"
        assert (
            auto_mode._parse_manifest_content(
                old_replace, "go_mod", "go.mod"
            )[1]
            is False
        )
        assert (
            auto_mode._parse_manifest_content(
                new_replace, "go_mod", "go.mod"
            )[1]
            is True
        )
        for left, right in (
            (old_replace, new_replace),
            (new_replace, old_replace),
        ):
            classes = self._classify("go.mod", left, right)
            assert "unclassified" in classes, classes
        ok_go = "module a\n\ngo 1.22\n\nrequire foo v" + "1" * 4300 + "\n"
        assert (
            auto_mode._parse_manifest_content(ok_go, "go_mod", "go.mod")[1]
            is False
        )

    def test_round44_d_nested_resolution_collections_rejected(self):
        def lock(body):
            return (
                "lockfileVersion: '9.0'\npackages:\n  foo@1.0.0:\n"
                f"    {body}\n"
            )

        clean = lock("resolution: {integrity: a}\n    os: [linux]")
        assert auto_mode._parse_pnpm_content(clean)[1] is False
        for body in (
            "resolution: {foo: [{a: 1, b: 2}]}",
            "resolution: {foo: [[{a: 1, b: 2}]]}",
            "resolution: {foo: {a: 1}}",
            "resolution: {foo: [bar]}",
            "resolution: {integrity: [{a: 1}]}",
            "resolution: {tarball: [[{a: 1}]]}",
            "resolution: {directory: {a: 1}}",
        ):
            nested = lock(body)
            assert auto_mode._parse_pnpm_content(nested)[1] is True, body
            assert self._classify(
                "pnpm-lock.yaml", nested, nested
            ) == ["unclassified"], body
            for left, right in ((clean, nested), (nested, clean)):
                classes = self._classify("pnpm-lock.yaml", left, right)
                assert "unclassified" in classes, (body, classes)
        for flow in (
            "{foo: [{a: 1, b: 2}]}",
            "{foo: [[{a: 1, b: 2}]]}",
            "{foo: {a: 1}}",
            "{integrity: [a]}",
        ):
            assert auto_mode._pnpm_resolution_source(flow) is None, flow
        assert auto_mode._pnpm_flow_map_duplicate_keys(
            "{foo: [{a: 1, b: 2}]}"
        ) is False
        assert auto_mode._pnpm_flow_map_duplicate_keys(
            "{foo: [[{a: 1, b: 2}]]}"
        ) is False

    def test_round44_d_invalid_lock_escapes_fail_closed(self):
        def lock9(body):
            return "lockfileVersion: '9.0'\n" + body

        def lock6(body):
            return "lockfileVersion: 6.0\n" + body

        good_pkg6 = lock6("packages:\n  foo@1.0.0: {}\n")
        bad_pkg6 = lock6('packages:\n  "f\\qoo@2.0.0": {}\n')
        good_pkg9 = lock9("packages:\n  foo@1.0.0: {}\n")
        bad_pkg9 = lock9('packages:\n  "f\\qoo@2.0.0": {}\n')
        good_imp_plain = lock9(
            "importers:\n  .:\n    dependencies:\n      foo: ^1.0.0\n"
        )
        bad_imp_plain = lock9(
            "importers:\n  .:\n    dependencies:\n"
            '      "f\\qoo": ^2.0.0\n'
        )
        good_imp = lock9(
            "importers:\n  .:\n    dependencies:\n"
            "      foo:\n"
            "        specifier: ^1.0.0\n"
            "        version: 1.0.0\n"
        )
        bad_imp_key = lock9(
            "importers:\n  .:\n    dependencies:\n"
            '      "f\\qoo":\n'
            "        specifier: ^2.0.0\n"
            "        version: 2.0.0\n"
        )
        bad_imp_id = lock9(
            'importers:\n  "f\\qoo":\n'
            "    dependencies:\n      foo:\n"
            "        specifier: ^2.0.0\n"
            "        version: 2.0.0\n"
        )
        bad_imp_value = lock9(
            "importers:\n  .:\n    dependencies:\n"
            "      foo:\n"
            "        specifier: ^1.0.0\n"
            '        version: "1.0.0\\q"\n'
        )
        good_snap = lock9(
            "snapshots:\n  foo@1.0.0:\n"
            "    dependencies:\n      bar: 1.0.0\n"
        )
        bad_snap = lock9(
            'snapshots:\n  "f\\qoo@2.0.0":\n'
            "    dependencies:\n      bar: 1.0.0\n"
        )
        bad_dep_key = lock9(
            "snapshots:\n  foo@1.0.0:\n    dependencies:\n"
            '      "f\\qoo": 2.0.0\n'
        )
        good_cat = lock9("catalogs:\n  default:\n    foo: ^1.0.0\n")
        bad_cat_entry = lock9(
            'catalogs:\n  default:\n    "f\\qoo": ^2.0.0\n'
        )
        bad_cat_group = lock9(
            'catalogs:\n  "f\\qoo":\n    foo: ^2.0.0\n'
        )
        for name, old, bad in (
            ("v6-package", good_pkg6, bad_pkg6),
            ("v9-package", good_pkg9, bad_pkg9),
            ("importer-dep-plain", good_imp_plain, bad_imp_plain),
            ("importer-dep-block", good_imp, bad_imp_key),
            ("importer-identity", good_imp, bad_imp_id),
            ("importer-version", good_imp, bad_imp_value),
            ("snapshot-identity", good_snap, bad_snap),
            ("snapshot-dep-key", good_snap, bad_dep_key),
            ("catalog-entry", good_cat, bad_cat_entry),
            ("catalog-group", good_cat, bad_cat_group),
        ):
            assert auto_mode._parse_pnpm_content(bad)[1] is True, name
            assert self._classify(
                "pnpm-lock.yaml", bad, bad
            ) == ["unclassified"], name
            for left, right in ((old, bad), (bad, old)):
                classes = self._classify("pnpm-lock.yaml", left, right)
                assert "unclassified" in classes, (name, classes)

        valid_escaped = lock9(
            'packages:\n  "f\\u006fo@2.0.0": {}\n'
        )
        assert auto_mode._parse_pnpm_content(valid_escaped)[1] is False
        assert self._classify(
            "pnpm-lock.yaml", good_pkg9, valid_escaped
        ) == ["major_updates"]
        assert self._classify(
            "pnpm-lock.yaml", valid_escaped, good_pkg9
        ) == []
        unescaped = lock9("packages:\n  foo@2.0.0: {}\n")
        assert auto_mode._parse_pnpm_content(unescaped)[1] is False
        assert self._classify(
            "pnpm-lock.yaml", good_pkg9, unescaped
        ) == ["major_updates"]
        assert self._classify(
            "pnpm-lock.yaml", unescaped, good_pkg9
        ) == []
        commented = lock9('# "f\\qoo"\npackages:\n  foo@1.0.0: {}\n')
        assert auto_mode._parse_pnpm_content(commented)[1] is False
        assert self._classify(
            "pnpm-lock.yaml", good_pkg9, commented
        ) == []
        assert self._classify(
            "pnpm-lock.yaml", commented, good_pkg9
        ) == []


class TestRound45Remediation:
    def _classify(self, path, old, new):
        return auto_mode.classify_boundary(
            _content_facts(path, old, new), _policy()
        )

    def test_round45_a_yaml_prefixes_and_workspace_escapes(self):
        for line in (
            '    autoInstallPeers: !!str "true\\q"\n',
            '    autoInstallPeers: &a "true\\q"\n',
            '    autoInstallPeers: ? "true\\q"\n',
            '    autoInstallPeers: *a "true\\q"\n',
            '    autoInstallPeers: "true\\q"\n',
        ):
            assert auto_mode._pnpm_lock_double_quoted_escapes_ok(line) is False
        assert auto_mode._pnpm_lock_double_quoted_escapes_ok(
            "    autoInstallPeers: true\n"
        ) is True
        assert auto_mode._pnpm_lock_double_quoted_escapes_ok(
            '    autoInstallPeers: "true\\\\q"\n'
        ) is True
        assert auto_mode._pnpm_lock_double_quoted_escapes_ok(
            "packages:\n  foo: 'unclosed\n"
        ) is False

        for raw in ('!!str "true\\q"', '&a "x\\q"', '? "x\\q"', "*a"):
            assert auto_mode._yaml_scalar_value(raw) == (None, False), raw
        assert auto_mode._yaml_scalar_value("*") == ("*", True)
        assert auto_mode._yaml_scalar_value("^1.0.0") == ("^1.0.0", True)
        for raw in ('!!str "x\\q": 1.0.0', '&a "x\\q": 1.0.0'):
            assert auto_mode._yaml_split_key_value(raw) == (None, None), raw

        def lock9(body):
            return "lockfileVersion: '9.0'\n" + body

        base = lock9(
            "packages:\n  foo@1.0.0: {}\n"
            "settings:\n  autoInstallPeers: true\n"
        )
        assert auto_mode._parse_pnpm_content(base)[1] is False
        for bad_val in (
            '!!str "true\\q"',
            '&a "true\\q"',
            '? "true\\q"',
            '"true\\q"',
        ):
            bad = lock9(
                "packages:\n  foo@1.0.0: {}\n"
                f"settings:\n  autoInstallPeers: {bad_val}\n"
            )
            assert auto_mode._parse_pnpm_content(bad)[1] is True, bad_val
            assert self._classify("pnpm-lock.yaml", bad, bad) == [
                "unclassified"
            ], bad_val
            for left, right in ((base, bad), (bad, base)):
                classes = self._classify("pnpm-lock.yaml", left, right)
                assert "unclassified" in classes, (bad_val, classes)

        good_ov = lock9(
            "packages:\n  foo@1.0.0: {}\noverrides:\n  x: 1.0.0\n"
        )
        assert auto_mode._parse_pnpm_content(good_ov)[1] is False
        for key in ('!!str "x\\q"', '&a "x\\q"', '? "x\\q"'):
            bad = lock9(
                "packages:\n  foo@1.0.0: {}\n"
                f"overrides:\n  {key}: 1.0.0\n"
            )
            assert auto_mode._parse_pnpm_content(bad)[1] is True, key
            assert self._classify("pnpm-lock.yaml", bad, bad) == [
                "unclassified"
            ], key
            for left, right in ((good_ov, bad), (bad, good_ov)):
                classes = self._classify("pnpm-lock.yaml", left, right)
                assert "unclassified" in classes, (key, classes)

        ws_base = (
            "packages:\n  - 'packages/*'\nautoInstallPeers: true\n"
        )
        ws_plain = auto_mode._parse_pnpm_workspace_content(ws_base)
        assert ws_plain[1] is False
        for bad_line in (
            'autoInstallPeers: !!str "true\\q"\n',
            'autoInstallPeers: &a "true\\q"\n',
            'autoInstallPeers: ? "true\\q"\n',
            'autoInstallPeers: "true\\q"\n',
            'overrides:\n  !!str "x\\q": 1.0.0\n',
        ):
            bad_ws = "packages:\n  - 'packages/*'\n" + bad_line
            assert auto_mode._parse_pnpm_workspace_content(bad_ws)[1] is True, (
                bad_line
            )
            assert self._classify(
                "pnpm-workspace.yaml", bad_ws, bad_ws
            ) == ["unclassified"], bad_line
            for left, right in ((ws_base, bad_ws), (bad_ws, ws_base)):
                classes = self._classify(
                    "pnpm-workspace.yaml", left, right
                )
                assert "unclassified" in classes, (bad_line, classes)

        valid_ws = (
            'overrides:\n  "\\u0078": 1.0.0\n'
        )
        assert auto_mode._parse_pnpm_workspace_content(valid_ws)[1] is False

    def test_round45_a_single_quote_doubling_decode(self):
        assert auto_mode._strip_pnpm_quotes("'a''b'") == "a'b"
        assert auto_mode._strip_pnpm_quotes("''") == ""
        assert auto_mode._strip_pnpm_quotes('"a\\u0062"') == "ab"

        def lock9(body):
            return "lockfileVersion: '9.0'\n" + body

        good = lock9(
            "packages:\n  foo@1.0.0: {}\noverrides:\n  'a''b': 1.0.0\n"
        )
        dq = lock9(
            "packages:\n  foo@1.0.0: {}\noverrides:\n  \"a'b\": 1.0.0\n"
        )
        plain = lock9(
            "packages:\n  foo@1.0.0: {}\noverrides:\n  a''b: 1.0.0\n"
        )
        for left, right in ((good, dq), (dq, good)):
            assert auto_mode._parse_pnpm_content(left)[1] is False
            assert auto_mode._parse_pnpm_content(right)[1] is False
            assert self._classify("pnpm-lock.yaml", left, right) == []
        for left, right in ((good, plain), (plain, good)):
            assert auto_mode._parse_pnpm_content(left)[1] is False
            assert auto_mode._parse_pnpm_content(right)[1] is False
            classes = self._classify("pnpm-lock.yaml", left, right)
            assert "major_updates" in classes, classes
            assert "unclassified" not in classes, classes

        for section in ("packages", "snapshots"):
            old = lock9(f"{section}:\n  'a''b@1.0.0': {{}}\n")
            quoted = lock9(f"{section}:\n  \"a'b@1.0.0\": {{}}\n")
            bare = lock9(f"{section}:\n  a''b@1.0.0: {{}}\n")
            for left, right in ((old, quoted), (quoted, old)):
                assert self._classify("pnpm-lock.yaml", left, right) == []
            for left, right in ((old, bare), (bare, old)):
                classes = self._classify("pnpm-lock.yaml", left, right)
                assert "unclassified" in classes, (section, classes)

    def test_round45_a_literal_peer_marker_identity(self):
        literal = "%5F%5Fpeer%5F%5F"
        for text in (
            "1.0.0(react@__peer__)",
            f"1.0.0(react@{literal})",
            "1.0.0_react@__peer__",
            f"1.0.0_react@{literal}",
        ):
            assert (
                auto_mode._pnpm_peer_identity(text)
                == f"(react@{literal})"
            ), text
        info = auto_mode._pnpm_package_header_info(
            f"foo@1.0.0(react@{literal})"
        )
        assert info == (
            "foo",
            "1.0.0",
            True,
            False,
            f"pnpm-peer:(react@{literal})",
        )
        assert (
            auto_mode._pnpm_package_header_info(
                "foo@1.0.0(react@__peer__)"
            )[4]
            == info[4]
        )
        assert auto_mode._pnpm_strip_peer_suffix(
            f"1.0.0(react@{literal})"
        ) == "1.0.0"
        assert auto_mode._pnpm_strip_peer_suffix(
            f"1.0.0_react@{literal}"
        ) == "1.0.0"
        assert auto_mode._pnpm_key_peer_parts(
            f"foo@1.0.0(react@{literal})"
        ) == [("react", literal)]

        lower = "foo@1.0.0(react@%5f%5fpeer%5f%5f)"
        assert auto_mode._pnpm_package_header_info(lower)[3] is True
        assert auto_mode._pnpm_peer_identity(
            "1.0.0(react@%5f%5fpeer%5f%5f)"
        ) == ""

        def lock6(body):
            return "lockfileVersion: '6.0'\n" + body

        def lock9(body):
            return "lockfileVersion: '9.0'\n" + body

        for lock_builder in (lock6, lock9):
            for old_key, new_key in (
                (
                    f"foo@1.0.0(react@{literal})",
                    f"foo@1.0.0(vue@{literal})",
                ),
                ("foo@1.0.0", f"foo@1.0.0(react@{literal})"),
                (f"foo@1.0.0(react@{literal})", "foo@1.0.0"),
                (
                    f"foo@1.0.0_react@{literal}",
                    f"foo@1.0.0_vue@{literal}",
                ),
            ):
                old = lock_builder(f"packages:\n  {old_key}: {{}}\n")
                new = lock_builder(f"packages:\n  {new_key}: {{}}\n")
                assert auto_mode._parse_pnpm_content(old)[1] is False
                assert auto_mode._parse_pnpm_content(new)[1] is False
                for left, right in ((old, new), (new, old)):
                    classes = self._classify(
                        "pnpm-lock.yaml", left, right
                    )
                    assert "major_updates" in classes, (
                        old_key,
                        new_key,
                        classes,
                    )
                    assert "unclassified" not in classes, classes

        snap_old = lock9(
            f"snapshots:\n  foo@1.0.0(vue@{literal}): {{}}\n"
        )
        snap_new = lock9(
            f"snapshots:\n  foo@1.0.0(react@{literal}): {{}}\n"
        )
        for left, right in ((snap_old, snap_new), (snap_new, snap_old)):
            classes = self._classify("pnpm-lock.yaml", left, right)
            assert "major_updates" in classes, classes
            assert "unclassified" not in classes, classes

        def importer(value):
            return lock9(
                "importers:\n  .:\n    dependencies:\n      foo:\n"
                f"        specifier: ^1.0.0\n        version: {value}\n"
            )

        marker = f"1.0.0(react@{literal})"
        assert self._classify(
            "pnpm-lock.yaml", importer(marker), importer(marker)
        ) == []
        for other in (
            f"1.0.0(vue@{literal})",
            "1.0.0",
        ):
            for left, right in (
                (importer(marker), importer(other)),
                (importer(other), importer(marker)),
            ):
                classes = self._classify("pnpm-lock.yaml", left, right)
                assert "major_updates" in classes, other
                assert "unclassified" not in classes, classes

        lower_lock = lock9(
            "packages:\n  foo@1.0.0(react@%5f%5fpeer%5f%5f): {}\n"
        )
        good_lock = lock9("packages:\n  foo@1.0.0: {}\n")
        assert auto_mode._parse_pnpm_content(lower_lock)[1] is True
        for left, right in (
            (lower_lock, lower_lock),
            (good_lock, lower_lock),
            (lower_lock, good_lock),
        ):
            classes = self._classify("pnpm-lock.yaml", left, right)
            assert "unclassified" in classes, classes

    def test_round45_a_underscore_peer_scan_boundary_and_speed(self):
        assert auto_mode._pnpm_key_peer_parts("my_pkg@1.0.0") == []
        assert auto_mode._pnpm_peer_identity("my_pkg@1.0.0") == ""
        assert auto_mode._pnpm_peer_bump_key_identity("my_pkg@1.0.0") is None
        assert auto_mode._pnpm_key_peer_parts(
            "my_pkg@1.0.0_react@18.2.0"
        ) == [("react", "18.2.0")]
        assert (
            auto_mode._pnpm_peer_identity("my_pkg@1.0.0_react@18.2.0")
            == "(react@__peer__)"
        )
        assert auto_mode._pnpm_key_peer_parts(
            "1.2.3_react@18.2.0"
        ) == [("react", "18.2.0")]
        assert (
            auto_mode._pnpm_peer_identity("1.2.3_react@18.2.0")
            == "(react@__peer__)"
        )
        assert auto_mode._pnpm_key_peer_parts(
            "1.2.3_react@__peer__"
        ) == [("react", "__peer__")]
        assert (
            auto_mode._pnpm_peer_identity("1.2.3_react@__peer__")
            == "(react@%5F%5Fpeer%5F%5F)"
        )
        assert auto_mode._pnpm_key_peer_parts(
            "/foo/1.2.3_@scope/bar@2.0.0"
        ) == [("@scope/bar", "2.0.0")]
        key = "foo@1.0.0" + "_x" * 20000
        started = time.perf_counter()
        assert auto_mode._pnpm_key_peer_parts(key) == []
        assert auto_mode._pnpm_peer_identity(key) == ""
        elapsed = time.perf_counter() - started
        assert elapsed < 0.5, elapsed

    def test_round45_a_huge_integer_json_and_policy(self):
        big = "9" * 5000
        pkg_bad = '{"dependencies":{"foo":"2.0.0"},"x":' + big + "}"
        assert auto_mode._parse_npm_content(pkg_bad) == ({}, True)
        lock_bad = (
            '{"lockfileVersion":3,"packages":{},"x":' + big + "}"
        )
        assert auto_mode._parse_npm_lock_content(lock_bad) == ({}, True)
        assert auto_mode._npm_lock_prior_context(lock_bad) == (
            {},
            set(),
            {},
            set(),
        )
        pipfile_bad = '{"_meta":{},"default":{},"x":' + big + "}"
        assert auto_mode._parse_pipfile_lock_content(pipfile_bad) == (
            {},
            True,
        )
        pkg_good = '{"dependencies":{"foo":"1.0.0"}}'
        for left, right in (
            (pkg_good, pkg_bad),
            (pkg_bad, pkg_good),
        ):
            classes = self._classify("package.json", left, right)
            assert "unclassified" in classes, classes
        lock_good = (
            '{"lockfileVersion":3,"packages":'
            '{"node_modules/foo":{"version":"1.0.0"}}}'
        )
        for left, right in (
            (lock_good, lock_bad),
            (lock_bad, lock_good),
        ):
            classes = self._classify(
                "package-lock.json", left, right
            )
            assert "unclassified" in classes, classes
        with pytest.raises(auto_mode.PolicyMalformedError):
            auto_mode.load_policy_text("x = " + big + "\n")
        assert isinstance(
            auto_mode.load_policy_text("schema_version = 1\n"), dict
        )

    def test_round45_a_pep440_underscore_aliases(self):
        for suffix in (
            "alpha1",
            "beta1",
            "a1",
            "b1",
            "c1",
            "pre1",
            "preview1",
            "rev1",
            "r1",
        ):
            spec = "1.0.0_" + suffix
            assert auto_mode._version_from_spec(
                spec, pep440=True
            ) == (True, spec), spec
            assert auto_mode._version_from_spec(spec) == (
                False,
                None,
            ), spec
        for suffix in ("dev0", "post1", "rc1", "dev", "post", "rc"):
            spec = "1.0.0_" + suffix
            assert auto_mode._version_from_spec(
                spec, pep440=True
            )[0] is True, spec
        for suffix in ("alpha", "beta", "pre", "preview", "rev", "r"):
            spec = "1.0.0_" + suffix
            assert auto_mode._version_from_spec(
                spec, pep440=True
            ) == (False, None), spec

    def test_round45_a_patch_hash_snapshot_edge_major(self):
        def lock9(body):
            return "lockfileVersion: '9.0'\n" + body

        def snapshot_lock(edge):
            return lock9(
                "packages:\n  foo@1.0.0: {}\n  bar@1.0.0: {}\n"
                "snapshots:\n  foo@1.0.0:\n    dependencies:\n"
                f"      bar: {edge}\n  bar@1.0.0: {{}}\n"
            )

        old = snapshot_lock("1.0.0(patch_hash=abc)")
        new = snapshot_lock("1.0.0(patch_hash=def)")
        same = snapshot_lock("1.0.0(patch_hash=abc)")
        assert self._classify("pnpm-lock.yaml", old, same) == []
        for left, right in ((old, new), (new, old)):
            classes = self._classify("pnpm-lock.yaml", left, right)
            assert classes == ["major_updates"], classes
        invalid = snapshot_lock("1.0.0|evil")
        for left, right in ((old, invalid), (invalid, old)):
            classes = self._classify("pnpm-lock.yaml", left, right)
            assert "unclassified" in classes, classes
            assert "major_updates" not in classes, classes
        base_diff = lock9(
            "packages:\n  foo@1.0.0: {}\n  bar@1.0.0: {}\n"
            "  bar@1.0.1: {}\n"
            "snapshots:\n  foo@1.0.0:\n    dependencies:\n"
            "      bar: 1.0.1(patch_hash=abc)\n"
            "  bar@1.0.0: {}\n  bar@1.0.1: {}\n"
        )
        for left, right in ((old, base_diff), (base_diff, old)):
            classes = self._classify("pnpm-lock.yaml", left, right)
            assert "unclassified" in classes, classes
            assert "major_updates" not in classes, classes

    def test_round45_a_npm_alias_underscore_key(self):
        assert (
            auto_mode._pnpm_strip_descriptor_peer_suffix(
                "npm:my_pkg@1.0.0"
            )
            == "npm:my_pkg@1.0.0"
        )
        assert (
            auto_mode._pnpm_normalize_descriptor_peer_suffix(
                "npm:my_pkg@1.0.0"
            )
            == "npm:my_pkg@1.0.0"
        )
        info = auto_mode._pnpm_package_header_info(
            "foo@npm:my_pkg@1.0.0"
        )
        assert info == ("foo", "1.0.0", True, False, "npm:my_pkg@1.0.0")
        assert auto_mode._pnpm_key_peer_parts(
            "foo@npm:my_pkg@1.0.0"
        ) == []
        assert auto_mode._pnpm_key_peer_parts(
            "foo@npm:my_pkg@1.0.0_react@18"
        ) == [("react", "18")]

        def lock9(body):
            return "lockfileVersion: '9.0'\n" + body

        for old_key, new_key in (
            ("foo@npm:my_pkg@1.0.0", "foo@npm:my_pkg@2.0.0"),
            (
                "foo@npm:my_pkg@1.0.0_react@18",
                "foo@npm:my_pkg@2.0.0_react@18",
            ),
            (
                "foo@npm:@scope/my_pkg@1.0.0",
                "foo@npm:@scope/my_pkg@2.0.0",
            ),
        ):
            old = lock9(f"packages:\n  {old_key}: {{}}\n")
            new = lock9(f"packages:\n  {new_key}: {{}}\n")
            assert auto_mode._parse_pnpm_content(old)[1] is False
            assert auto_mode._parse_pnpm_content(new)[1] is False
            classes = self._classify("pnpm-lock.yaml", old, new)
            assert "major_updates" in classes, (old_key, classes)
            assert "unclassified" not in classes, classes
            assert self._classify("pnpm-lock.yaml", new, old) == []

        for old_key, new_key in (
            (
                "foo@file:../my_lib@1.0.0",
                "foo@file:../my_lib@2.0.0",
            ),
            ("foo@file:../lib_a@1", "foo@file:../lib_a@2"),
        ):
            old = lock9(f"packages:\n  {old_key}: {{}}\n")
            new = lock9(f"packages:\n  {new_key}: {{}}\n")
            for left, right in ((old, new), (new, old)):
                assert (
                    self._classify("pnpm-lock.yaml", left, right) == []
                ), (old_key, new_key)

        def importer(value):
            return lock9(
                "importers:\n  .:\n    dependencies:\n      foo:\n"
                f"        specifier: ^1.0.0\n        version: {value}\n"
            )

        old_imp = importer("npm:my_pkg@1.0.0")
        new_imp = importer("npm:my_pkg@2.0.0")
        classes = self._classify("pnpm-lock.yaml", old_imp, new_imp)
        assert "major_updates" in classes, classes
        assert "unclassified" not in classes, classes
        assert self._classify("pnpm-lock.yaml", new_imp, old_imp) == []


class TestRound45BMutationGaps:
    def _classify(self, path, old, new):
        return auto_mode.classify_boundary(
            _content_facts(path, old, new), _policy()
        )

    def test_round45_b_yaml_prefixes_and_workspace_invalid_escapes(self):
        for raw in ('!!str "true\\q"', '&a "x\\q"', '? "x\\q"', "*a"):
            assert auto_mode._yaml_scalar_value(raw) == (None, False), raw
        assert auto_mode._yaml_scalar_value("*") == ("*", True)
        for raw in ('!!str "x\\q": 1.0.0', '&a "x\\q": 1.0.0'):
            assert auto_mode._yaml_split_key_value(raw) == (None, None), raw

        def lock9(body):
            return "lockfileVersion: '9.0'\n" + body

        base = lock9(
            "packages:\n  foo@1.0.0: {}\n"
            "settings:\n  autoInstallPeers: true\n"
        )
        assert auto_mode._parse_pnpm_content(base)[1] is False
        for line in (
            '    autoInstallPeers:!!str "true\\q"\n',
            '    autoInstallPeers: &a "x\\q"\n',
            '    autoInstallPeers: ? "x\\q"\n',
            '    autoInstallPeers: !!str "true"\n',
        ):
            assert (
                auto_mode._pnpm_lock_double_quoted_escapes_ok(line)
                is False
            ), line
        settings_bad = lock9(
            "packages:\n  foo@1.0.0: {}\n"
            'settings:\n  autoInstallPeers:!!str "true\\q"\n'
        )
        assert auto_mode._parse_pnpm_content(settings_bad)[1] is True
        assert self._classify(
            "pnpm-lock.yaml", settings_bad, settings_bad
        ) == ["unclassified"]
        for left, right in (
            (base, settings_bad),
            (settings_bad, base),
        ):
            classes = self._classify("pnpm-lock.yaml", left, right)
            assert "unclassified" in classes, classes
        settings_prefix = lock9(
            "packages:\n  foo@1.0.0: {}\n"
            'settings:\n  autoInstallPeers: !!str "true"\n'
        )
        assert auto_mode._parse_pnpm_content(settings_prefix)[1] is True
        assert self._classify(
            "pnpm-lock.yaml", settings_prefix, settings_prefix
        ) == ["unclassified"]

        good_ov = lock9(
            "packages:\n  foo@1.0.0: {}\noverrides:\n  x: 1.0.0\n"
        )
        assert auto_mode._parse_pnpm_content(good_ov)[1] is False
        for bad_line in (
            'overrides:\n  x: !!str "x\\q"\n',
            'overrides:\n  x: &a "x\\q"\n',
            'overrides:\n  x: ? "x\\q"\n',
            'overrides:\n  !!str "x\\q": 1.0.0\n',
        ):
            bad = lock9("packages:\n  foo@1.0.0: {}\n" + bad_line)
            assert auto_mode._parse_pnpm_content(bad)[1] is True, bad_line
            assert self._classify(
                "pnpm-lock.yaml", bad, bad
            ) == ["unclassified"], bad_line
            for left, right in ((good_ov, bad), (bad, good_ov)):
                classes = self._classify(
                    "pnpm-lock.yaml", left, right
                )
                assert "unclassified" in classes, (bad_line, classes)

        ws_base = (
            "packages:\n  - 'packages/*'\n"
            'overrides:\n  "\\u0078": 1.0.0\n'
        )
        assert auto_mode._parse_pnpm_workspace_content(ws_base)[1] is False
        for bad_ws in (
            'autoInstallPeers: !!str "true\\q"\n',
            'autoInstallPeers: &a "true\\q"\n',
            'autoInstallPeers: ? "true\\q"\n',
            'autoInstallPeers: !!str "true"\n',
            'autoInstallPeers: &a "true"\n',
            'autoInstallPeers: ? "true"\n',
            'autoInstallPeers: "true\\q"\n',
            'custom: "true\\q"\n',
            'overrides:\n  foo: !!str "x\\q"\n',
            'overrides:\n  foo: &a "x\\q"\n',
            'overrides:\n  foo: ? "x\\q"\n',
            'dependencies:\n  foo: !!str "^2.0.0"\n',
            '!!str "x\\q": 1.0.0\n',
            '&a "x\\q": 1.0.0\n',
            '? "x\\q": 1.0.0\n',
        ):
            doc = "packages:\n  - 'packages/*'\n" + bad_ws
            assert (
                auto_mode._parse_pnpm_workspace_content(doc)[1] is True
            ), bad_ws
            assert self._classify(
                "pnpm-workspace.yaml", doc, doc
            ) == ["unclassified"], bad_ws
            for left, right in ((ws_base, doc), (doc, ws_base)):
                classes = self._classify(
                    "pnpm-workspace.yaml", left, right
                )
                assert "unclassified" in classes, (bad_ws, classes)
        assert (
            auto_mode._parse_pnpm_workspace_content(
                "autoInstallPeers: true\n"
            )[1]
            is False
        )
        assert (
            auto_mode._parse_pnpm_workspace_content(
                'packages:\n  - "*"\n'
            )[1]
            is False
        )
        assert (
            auto_mode._parse_pnpm_workspace_content(
                'custom: "\\u0078"\n'
            )[1]
            is False
        )

        old_ov = "overrides:\n  foo: ^1.0.0\n"
        bad_ov = 'overrides:\n  foo: "\\q"\n'
        assert auto_mode._parse_pnpm_workspace_content(bad_ov)[1] is True
        assert self._classify(
            "pnpm-workspace.yaml", bad_ov, bad_ov
        ) == ["unclassified"]
        for left, right in ((old_ov, bad_ov), (bad_ov, old_ov)):
            classes = self._classify(
                "pnpm-workspace.yaml", left, right
            )
            assert "unclassified" in classes, classes
        old_deps = "dependencies:\n  foo: ^1.0.0\n  bar: ^1.0.0\n"
        bad_key = (
            "dependencies:\n  foo: ^1.0.0\n"
            '  "bar\\q": ^2.0.0\n'
        )
        assert auto_mode._parse_pnpm_workspace_content(bad_key)[1] is True
        for left, right in (
            (old_deps, bad_key),
            (bad_key, old_deps),
        ):
            assert self._classify(
                "pnpm-workspace.yaml", left, right
            ) == ["unclassified"]
        bad_val = 'dependencies:\n  foo: "\\uZZ"\n'
        assert auto_mode._parse_pnpm_workspace_content(bad_val)[1] is True
        for left, right in (
            (old_deps, bad_val),
            (bad_val, old_deps),
        ):
            assert self._classify(
                "pnpm-workspace.yaml", left, right
            ) == ["unclassified"]

    def test_round45_b_single_quote_decode_and_unclosed_lock_scalar(self):
        assert auto_mode._strip_pnpm_quotes("'a''''b'") == "a''b"
        assert auto_mode._strip_pnpm_quotes("'a''b''c'") == "a'b'c"

        def lock9(body):
            return "lockfileVersion: '9.0'\n" + body

        for section in ("packages", "snapshots"):
            old = lock9(f"{section}:\n  'a''b@1.0.0': {{}}\n")
            quoted = lock9(f'{section}:\n  "a\'b@1.0.0": {{}}\n')
            plain = lock9(f"{section}:\n  a''b@1.0.0: {{}}\n")
            for left, right in ((old, quoted), (quoted, old)):
                assert self._classify(
                    "pnpm-lock.yaml", left, right
                ) == []
            for left, right in ((old, plain), (plain, old)):
                classes = self._classify(
                    "pnpm-lock.yaml", left, right
                )
                assert "unclassified" in classes, (section, classes)
                assert "major_updates" not in classes, (section, classes)

        imp_sq = lock9(
            "importers:\n  .:\n    dependencies:\n      'a''b':\n"
            "        specifier: ^1.0.0\n        version: 1.0.0\n"
        )
        imp_dq = lock9(
            "importers:\n  .:\n    dependencies:\n      \"a'b\":\n"
            "        specifier: ^1.0.0\n        version: 1.0.0\n"
        )
        for left, right in ((imp_sq, imp_dq), (imp_dq, imp_sq)):
            assert self._classify(
                "pnpm-lock.yaml", left, right
            ) == []

        good_lock = lock9(
            "packages:\n  foo@1.0.0: {}\noverrides:\n  x: 1.0.0\n"
        )
        assert auto_mode._parse_pnpm_content(good_lock)[1] is False
        for raw in (
            "packages:\n  foo: 'unclosed\n",
            "    autoInstallPeers: 'true\n",
            '    autoInstallPeers: "true\n',
        ):
            assert (
                auto_mode._pnpm_lock_double_quoted_escapes_ok(raw)
                is False
            ), raw
        for bad_body in (
            "overrides:\n  x: 'unclosed\n",
            "settings:\n  autoInstallPeers: 'true\n",
        ):
            bad = lock9("packages:\n  foo@1.0.0: {}\n" + bad_body)
            assert auto_mode._parse_pnpm_content(bad)[1] is True, bad_body
            assert self._classify(
                "pnpm-lock.yaml", bad, bad
            ) == ["unclassified"], bad_body
            for left, right in ((good_lock, bad), (bad, good_lock)):
                classes = self._classify(
                    "pnpm-lock.yaml", left, right
                )
                assert "unclassified" in classes, (bad_body, classes)

    def test_round45_b_literal_marker_edges(self):
        literal = "%5F%5Fpeer%5F%5F"
        assert auto_mode._pnpm_escape_peer_marker(literal) == literal
        assert auto_mode._pnpm_escape_peer_marker("__peer__") == literal
        assert (
            auto_mode._pnpm_escape_peer_marker("%5f%5fpeer%5f%5f")
            == "%255f%255fpeer%255f%255f"
        )
        for text in (
            "1.0.0(react@__peer__)",
            f"1.0.0(react@{literal})",
            "1.0.0_react@__peer__",
            f"1.0.0_react@{literal}",
        ):
            assert (
                auto_mode._pnpm_peer_identity(text)
                == f"(react@{literal})"
            ), text
        assert auto_mode._pnpm_key_peer_parts(
            f"foo@1.0.0(react@{literal})"
        ) == [("react", literal)]
        assert (
            auto_mode._pnpm_package_header_info(
                f"foo@1.0.0(react@{literal})"
            )[4]
            == "pnpm-peer:(react@%5F%5Fpeer%5F%5F)"
        )

        def lock6(body):
            return "lockfileVersion: 6.0\n" + body

        def lock9(body):
            return "lockfileVersion: '9.0'\n" + body

        for builder in (lock6, lock9):
            for old_key, new_key in (
                (
                    f"foo@1.0.0_react@{literal}",
                    f"foo@1.0.0_vue@{literal}",
                ),
                ("foo@1.0.0", f"foo@1.0.0_react@{literal}"),
                (f"foo@1.0.0_react@{literal}", "foo@1.0.0"),
            ):
                old = builder(f"packages:\n  {old_key}: {{}}\n")
                new = builder(f"packages:\n  {new_key}: {{}}\n")
                assert auto_mode._parse_pnpm_content(old)[1] is False
                assert auto_mode._parse_pnpm_content(new)[1] is False
                for left, right in ((old, new), (new, old)):
                    classes = self._classify(
                        "pnpm-lock.yaml", left, right
                    )
                    assert "major_updates" in classes, (
                        old_key,
                        new_key,
                        classes,
                    )
                    assert "unclassified" not in classes, classes

        for old_key, new_key in (
            (
                f"foo@1.0.0_react@{literal}",
                f"foo@1.0.0_vue@{literal}",
            ),
            ("foo@1.0.0", f"foo@1.0.0_react@{literal}"),
        ):
            old = lock9(f"snapshots:\n  {old_key}: {{}}\n")
            new = lock9(f"snapshots:\n  {new_key}: {{}}\n")
            for left, right in ((old, new), (new, old)):
                classes = self._classify(
                    "pnpm-lock.yaml", left, right
                )
                assert "major_updates" in classes, classes

        def importer(value):
            return lock9(
                "importers:\n  .:\n    dependencies:\n      foo:\n"
                f"        specifier: ^1.0.0\n        version: {value}\n"
            )

        for other in (
            f"1.0.0_vue@{literal}",
            "1.0.0",
        ):
            for left, right in (
                (importer(f"1.0.0_react@{literal}"), importer(other)),
                (importer(other), importer(f"1.0.0_react@{literal}")),
            ):
                classes = self._classify(
                    "pnpm-lock.yaml", left, right
                )
                assert "major_updates" in classes, other

        good_lock = lock9("packages:\n  foo@1.0.0: {}\n")
        for key in (
            "foo@1.0.0_react@%5f%5fpeer%5f%5f",
            "foo@1.0.0(react@%5f%5fpeer%5f%5f)",
        ):
            bad = lock9(f"packages:\n  {key}: {{}}\n")
            assert auto_mode._parse_pnpm_content(bad)[1] is True
            assert self._classify(
                "pnpm-lock.yaml", bad, bad
            ) == ["unclassified"]
            for left, right in ((good_lock, bad), (bad, good_lock)):
                classes = self._classify(
                    "pnpm-lock.yaml", left, right
                )
                assert "unclassified" in classes, (key, classes)

    def test_round45_b_peer_scan_boundaries_and_timing(self):
        assert auto_mode._pnpm_key_peer_parts("my_pkg@1.0.0") == []
        assert auto_mode._pnpm_peer_identity("my_pkg@1.0.0") == ""
        assert auto_mode._pnpm_peer_bump_key_identity("my_pkg@1.0.0") is None
        assert (
            auto_mode._pnpm_package_header_info("my_pkg@1.0.0")[4]
            is None
        )
        assert auto_mode._pnpm_key_peer_parts("my_pkg_name@1.0.0") == []
        assert auto_mode._pnpm_key_peer_parts(
            "@scope/my_pkg@1.0.0"
        ) == []
        assert auto_mode._pnpm_key_peer_parts(
            "my_pkg@1.0.0(react@18.2.0)"
        ) == [("react", "18.2.0")]
        assert (
            auto_mode._pnpm_peer_identity(
                "my_pkg@1.0.0(react@18.2.0)"
            )
            == "(react@__peer__)"
        )
        assert (
            auto_mode._pnpm_package_header_info(
                "my_pkg@1.0.0(react@18.2.0)"
            )[4]
            == "pnpm-peer:(react@__peer__)"
        )
        assert auto_mode._pnpm_key_peer_parts(
            "my_pkg@1.0.0_react@18.2.0"
        ) == [("react", "18.2.0")]
        assert auto_mode._pnpm_key_peer_parts(
            "1.2.3_react@18.2.0"
        ) == [("react", "18.2.0")]
        assert (
            auto_mode._pnpm_peer_identity("1.2.3_react@18.2.0")
            == "(react@__peer__)"
        )

        key = "foo@1.0.0" + "_x" * 80000
        started = time.perf_counter()
        assert auto_mode._pnpm_key_peer_parts(key) == []
        assert auto_mode._pnpm_peer_identity(key) == ""
        elapsed = time.perf_counter() - started
        assert elapsed < 0.2, elapsed

        def lock9_pkg(key):
            return (
                "lockfileVersion: '9.0'\n"
                f"packages:\n  {key}: {{}}\n"
            )

        old = lock9_pkg("foo@1.0.0(react@18.0.0)")
        new = lock9_pkg("foo@npm:a" + "_x" * 20000 + "@1.0.0")
        started = time.perf_counter()
        classes = self._classify("pnpm-lock.yaml", old, new)
        elapsed = time.perf_counter() - started
        assert "unclassified" not in classes, classes
        assert elapsed < 0.5, elapsed

    def test_round45_b_huge_integer_shrinkwrap_and_policy(self):
        big = "9" * 5000
        good = (
            '{"lockfileVersion":3,"packages":'
            '{"node_modules/foo":{"version":"1.0.0"}}}'
        )
        bad = '{"lockfileVersion":3,"packages":{},"x":' + big + "}"
        assert auto_mode._parse_npm_lock_content(bad)[1] is True
        assert auto_mode._npm_lock_prior_context(bad) == (
            {},
            set(),
            {},
            set(),
        )
        for left, right in ((good, bad), (bad, good)):
            classes = self._classify(
                "npm-shrinkwrap.json", left, right
            )
            assert "unclassified" in classes, classes
        with pytest.raises(auto_mode.PolicyMalformedError):
            auto_mode.load_policy_text("x = " + big + "\n")
        assert isinstance(
            auto_mode.load_policy_text("schema_version = 1\n"), dict
        )

    def test_round45_b_pep440_aliases_and_patch_hash_edges(self):
        for suffix in (
            "alpha1",
            "beta1",
            "a1",
            "b1",
            "c1",
            "pre1",
            "preview1",
            "rev1",
            "r1",
        ):
            spec = "1.0.0_" + suffix
            assert auto_mode._version_from_spec(
                spec, pep440=True
            ) == (True, spec), spec
            assert auto_mode._version_from_spec(spec) == (
                False,
                None,
            ), spec
        for suffix in ("dev0", "post1", "rc1", "dev", "post", "rc"):
            spec = "1.0.0_" + suffix
            assert auto_mode._version_from_spec(
                spec, pep440=True
            )[0] is True, spec
        for suffix in ("alpha", "beta", "pre", "preview", "rev", "r"):
            assert auto_mode._version_from_spec(
                "1.0.0_" + suffix, pep440=True
            ) == (False, None), suffix
        for suffix in ("a", "b", "c"):
            spec = "1.0.0_" + suffix
            assert auto_mode._version_from_spec(
                spec, pep440=True
            ) == (True, spec), spec

        def snapshot_lock(edge):
            return (
                "lockfileVersion: '9.0'\n"
                "packages:\n  foo@1.0.0: {}\n  bar@1.0.0: {}\n"
                "snapshots:\n  foo@1.0.0:\n"
                "    dependencies:\n"
                f"      bar: {edge}\n"
                "  bar@1.0.0: {}\n"
            )

        old = snapshot_lock("1.0.0(patch_hash=abc)")
        new = snapshot_lock("1.0.0(patch_hash=def)")
        same = snapshot_lock("1.0.0(patch_hash=abc)")
        absent = snapshot_lock("1.0.0")
        assert self._classify("pnpm-lock.yaml", old, same) == []
        for left, right in ((old, new), (new, old)):
            assert self._classify(
                "pnpm-lock.yaml", left, right
            ) == ["major_updates"]
        for left, right in ((absent, old), (old, absent)):
            assert self._classify(
                "pnpm-lock.yaml", left, right
            ) == ["major_updates"]

    def test_round45_b_npm_alias_underscore_and_file_limit(self):
        assert (
            auto_mode._pnpm_underscore_scan_start("npm:my_pkg@1.0.0")
            == 11
        )
        assert auto_mode._pnpm_key_peer_parts("foo@npm:my_pkg@1.0.0") == []
        assert auto_mode._pnpm_key_peer_parts(
            "foo@npm:my_pkg@1.0.0_react@18"
        ) == [("react", "18")]

        def lock9(body):
            return "lockfileVersion: '9.0'\n" + body

        for old_key, new_key in (
            ("foo@npm:my_pkg@1.0.0", "foo@npm:my_pkg@2.0.0"),
            (
                "foo@npm:my_pkg@1.0.0_react@18",
                "foo@npm:my_pkg@2.0.0_react@18",
            ),
            (
                "foo@npm:@scope/my_pkg@1.0.0",
                "foo@npm:@scope/my_pkg@2.0.0",
            ),
        ):
            old = lock9(f"packages:\n  {old_key}: {{}}\n")
            new = lock9(f"packages:\n  {new_key}: {{}}\n")
            classes = self._classify("pnpm-lock.yaml", old, new)
            assert "major_updates" in classes, (old_key, classes)
            assert "unclassified" not in classes, classes
            assert self._classify("pnpm-lock.yaml", new, old) == []

        for old_key, new_key in (
            (
                "foo@file:../my_lib@1.0.0",
                "foo@file:../my_lib@2.0.0",
            ),
            ("foo@file:../lib_a@1", "foo@file:../lib_a@2"),
        ):
            old = lock9(f"packages:\n  {old_key}: {{}}\n")
            new = lock9(f"packages:\n  {new_key}: {{}}\n")
            for left, right in ((old, new), (new, old)):
                assert self._classify(
                    "pnpm-lock.yaml", left, right
                ) == [], (old_key, new_key)

        def importer(value):
            return lock9(
                "importers:\n  .:\n    dependencies:\n      foo:\n"
                f"        specifier: ^1.0.0\n        version: {value}\n"
            )

        old_imp = importer("npm:my_pkg@1.0.0")
        new_imp = importer("npm:my_pkg@2.0.0")
        classes = self._classify("pnpm-lock.yaml", old_imp, new_imp)
        assert "major_updates" in classes, classes
        assert "unclassified" not in classes, classes
        assert self._classify("pnpm-lock.yaml", new_imp, old_imp) == []
