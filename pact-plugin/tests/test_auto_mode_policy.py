"""Policy loader/validator tests for scripts/auto_mode.py + shipped policy pin.

Verification-level: each schema rule that fails closed gets a direct arm, plus
a structural pin that the shipped .pact/auto-mode.toml is valid and matches the
agreed values. Real default-branch read/write paths are exercised in
test_auto_mode_cli.py over temp git repos and a fake gh.
"""

import copy
import os
import shlex
import subprocess
from pathlib import Path

import pytest

from helpers import CHILD_PYTHON
import auto_mode

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SHIPPED_POLICY = REPO_ROOT / ".pact" / "auto-mode.toml"


def _base_doc():
    return {
        "schema_version": 1,
        "motions": ["main-red", "bugs", "security", "backlog", "stack", "climb", "create"],
        "open_pr_cap": 10,
        "trusted_authors": ["michael-wojcik", "cursor[bot]"],
        "checks": [
            {"name": "lint-gate", "run": "true", "paths": ["pact-plugin/**"], "timeout_seconds": 600}
        ],
        "judges": [".pact/auto-mode.toml"],
        "boundary_extra_paths": [],
        "rules": ["A rule."],
    }


def _effective(doc):
    effective, detail = auto_mode.validate_policy(doc)
    assert detail is None, detail
    return effective


def _path_facts(path):
    return {
        "files": [
            {
                "path": path,
                "old_path": path,
                "old_mode": "100644",
                "new_mode": "100644",
                "status": "M",
                "renamed": False,
            }
        ],
        "paths": [path],
        "numstat": {path: {"added": 1, "deleted": 1, "binary": False}},
        "added_lines": {path: ["changed"]},
        "deleted_lines": {path: ["old"]},
        "diff_error": None,
    }


class TestValidPolicy:
    def test_minimal_valid_policy_applies_defaults(self):
        doc = _base_doc()
        doc["checks"] = []
        effective = _effective(doc)
        assert effective["schema_version"] == 1
        assert effective["security_source"] == "issues"
        assert effective["security_label"] == "type: security"
        assert effective["main_red_local_checks"] is True
        assert effective["motion_labels"] == {
            "bugs": ["type: bug", "bug"],
            "security": ["type: security"],
            "backlog": [],
            "stack": ["dependencies"],
        }
        assert effective["climb_targets"] == []

    def test_check_defaults(self):
        doc = _base_doc()
        doc["checks"] = [{"name": "c", "run": "true"}]
        effective = _effective(doc)
        check = effective["checks"][0]
        assert check["paths"] is None
        assert check["timeout_seconds"] == 1800

    def test_empty_trusted_authors_is_allowed(self):
        doc = _base_doc()
        doc["trusted_authors"] = []
        assert _effective(doc)["trusted_authors"] == []

    def test_empty_rules_and_judges_allowed(self):
        doc = _base_doc()
        doc["rules"] = []
        doc["judges"] = []
        effective = _effective(doc)
        assert effective["rules"] == []
        assert effective["judges"] == []

    def test_subset_of_motions_in_canonical_order(self):
        doc = _base_doc()
        doc["motions"] = ["main-red", "bugs", "create"]
        assert _effective(doc)["motions"] == ["main-red", "bugs", "create"]

    def test_motion_labels_overrides_and_security_default_tracks_label(self):
        doc = _base_doc()
        doc["security_label"] = "sec"
        doc["motion_labels"] = {"bugs": ["bug"], "security": ["sec"], "backlog": ["backlog"], "stack": []}
        effective = _effective(doc)
        assert effective["motion_labels"]["bugs"] == ["bug"]
        assert effective["motion_labels"]["security"] == ["sec"]
        assert effective["motion_labels"]["backlog"] == ["backlog"]
        assert effective["motion_labels"]["stack"] == []

    def test_climb_targets_valid(self):
        doc = _base_doc()
        doc["climb_targets"] = [{"id": "perf-1", "title": "Speed up gate"}]
        assert _effective(doc)["climb_targets"] == [{"id": "perf-1", "title": "Speed up gate"}]


class TestMalformedPolicy:
    @pytest.mark.parametrize(
        "missing",
        [
            "schema_version",
            "motions",
            "open_pr_cap",
            "trusted_authors",
            "checks",
            "judges",
            "boundary_extra_paths",
            "rules",
        ],
    )
    def test_missing_required_key(self, missing):
        doc = _base_doc()
        del doc[missing]
        effective, detail = auto_mode.validate_policy(doc)
        assert effective is None
        assert "missing required" in detail and missing in detail

    def test_unknown_top_level_key(self):
        doc = _base_doc()
        doc["future_knob"] = True
        effective, detail = auto_mode.validate_policy(doc)
        assert effective is None
        assert "unknown policy key" in detail

    @pytest.mark.parametrize("value", [0, 2, "1", True, None])
    def test_schema_version_must_be_int_one(self, value):
        doc = _base_doc()
        doc["schema_version"] = value
        assert auto_mode.validate_policy(doc)[0] is None

    def test_duplicate_motions_rejected(self):
        doc = _base_doc()
        doc["motions"] = ["bugs", "bugs"]
        assert "duplicates" in auto_mode.validate_policy(doc)[1]

    def test_unknown_motion_rejected(self):
        doc = _base_doc()
        doc["motions"] = ["bugs", "teleport"]
        assert "unknown motion" in auto_mode.validate_policy(doc)[1]

    def test_out_of_order_motions_rejected(self):
        doc = _base_doc()
        doc["motions"] = ["bugs", "main-red"]
        assert "canonical order" in auto_mode.validate_policy(doc)[1]

    def test_negative_or_bool_cap_rejected(self):
        for value in (-1, True):
            doc = _base_doc()
            doc["open_pr_cap"] = value
            assert auto_mode.validate_policy(doc)[0] is None

    def test_trusted_authors_non_string_entry_rejected(self):
        doc = _base_doc()
        doc["trusted_authors"] = ["ok", 3]
        assert auto_mode.validate_policy(doc)[0] is None

    def test_check_unknown_key_rejected(self):
        doc = _base_doc()
        doc["checks"] = [{"name": "c", "run": "true", "shell": "bash"}]
        detail = auto_mode.validate_policy(doc)[1]
        assert "unknown key" in detail and "shell" in detail

    def test_duplicate_check_name_rejected(self):
        doc = _base_doc()
        doc["checks"] = [{"name": "c", "run": "true"}, {"name": "c", "run": "true"}]
        assert "duplicate check name" in auto_mode.validate_policy(doc)[1]

    def test_check_timeout_invalid(self):
        for value in (0, -5, True):
            doc = _base_doc()
            doc["checks"] = [{"name": "c", "run": "true", "timeout_seconds": value}]
            assert auto_mode.validate_policy(doc)[0] is None

    def test_check_empty_run_rejected(self):
        doc = _base_doc()
        doc["checks"] = [{"name": "c", "run": "  "}]
        assert auto_mode.validate_policy(doc)[0] is None

    def test_bad_security_source(self):
        doc = _base_doc()
        doc["security_source"] = "moon"
        assert "security_source" in auto_mode.validate_policy(doc)[1]

    def test_unknown_motion_labels_key(self):
        doc = _base_doc()
        doc["motion_labels"] = {"climb": ["x"]}
        assert "motion_labels" in auto_mode.validate_policy(doc)[1]

    def test_duplicate_climb_target_id(self):
        doc = _base_doc()
        doc["climb_targets"] = [
            {"id": "a", "title": "one"},
            {"id": "a", "title": "two"},
        ]
        assert "duplicate climb target" in auto_mode.validate_policy(doc)[1]

    def test_climb_target_unknown_key(self):
        doc = _base_doc()
        doc["climb_targets"] = [{"id": "a", "title": "one", "url": "x"}]
        assert "climb_targets[0]" in auto_mode.validate_policy(doc)[1]

    def test_main_red_local_checks_must_be_bool(self):
        doc = _base_doc()
        doc["main_red_local_checks"] = "yes"
        assert auto_mode.validate_policy(doc)[0] is None

    def test_toml_syntax_error_raises_policy_malformed(self):
        with pytest.raises(auto_mode.PolicyMalformedError):
            auto_mode.load_policy_text("this is not = [valid toml")


class TestShippedPolicy:
    def test_shipped_policy_validates(self):
        doc = auto_mode.load_policy_text(SHIPPED_POLICY.read_text(encoding="utf-8"))
        effective, detail = auto_mode.validate_policy(doc)
        assert detail is None, detail
        assert effective["motions"] == [
            "main-red",
            "bugs",
            "security",
            "backlog",
            "stack",
            "climb",
            "create",
        ]
        assert effective["open_pr_cap"] == 10
        assert effective["trusted_authors"] == ["michael-wojcik", "cursor[bot]"]
        assert all(
            "dependabot" not in author and "renovate" not in author
            for author in effective["trusted_authors"]
        )
        assert ".pact/auto-mode.toml" in effective["judges"]
        assert effective["judges"] == [
            ".pact/auto-mode.toml",
            ".claude-plugin/**",
            "dev/**",
            "testing/**",
            "pact-plugin/skills/**",
            "pact-plugin/commands/**",
            "pact-plugin/protocols/**",
            "pact-plugin/agents/**",
        ]
        assert effective["rules"] == [
            "Every PR is reviewed with /PACT:peer-review until merge-ready.",
            "No AI attribution in commits, PRs, issues or releases; attribution is solely the repository owner.",
            "docs/ working artifacts stay untracked; never commit docs/.",
            "A plugin version bump rides the same PR and touches the five release files plus a CHANGELOG section.",
            "A protocol edit mirrors the identical change into pact-plugin/protocols/pact-protocols.md in the same commit.",
        ]
        assert effective["motion_labels"] == {
            "bugs": ["type: bug", "bug"],
            "security": ["type: security"],
            "backlog": [],
            "stack": ["dependencies"],
        }
        names = [check["name"] for check in effective["checks"]]
        assert names == ["lint-gate", "instruction-tests"]
        instruction_run = effective["checks"][1]["run"]
        assert "../.venv/bin/python -P -m pytest" in instruction_run
        assert "test_audit_protocol.py" in instruction_run
        assert "no test module selected" in instruction_run
        assert "PACT_AUTO_MODE_BASE_SHA" in instruction_run
        assert '"${PACT_AUTO_MODE_BASE_SHA:?' in instruction_run
        assert '"...HEAD"' in instruction_run
        assert '"git", "diff", "--name-only", "-z"' in instruction_run
        assert ".venv/bin/python -P -" in instruction_run
        assert "python3 -P -" not in instruction_run
        assert 'pytest -p no:randomly"' in instruction_run
        assert '*mods, "-q"' in instruction_run
        assert '"origin/main"' not in instruction_run
        assert "origin/main" not in instruction_run
        assert effective["security_source"] == "issues"
        assert effective["main_red_local_checks"] is True
        for path in (
            "pact-plugin/skills/pact-agent-teams/SKILL.md",
            "pact-plugin/skills/pact-teachback/SKILL.md",
            "pact-plugin/skills/pact-testing-strategies/SKILL.md",
            "pact-plugin/skills/pact-memory/SKILL.md",
            "pact-plugin/commands/pause.md",
            "pact-plugin/commands/bootstrap.md",
            "pact-plugin/commands/next.md",
            "pact-plugin/commands/refresh.md",
            "pact-plugin/commands/pin-memory.md",
            "pact-plugin/commands/prune-memory.md",
            "pact-plugin/commands/telegram-setup.md",
            "pact-plugin/commands/imPACT.md",
        ):
            classes = auto_mode.classify_boundary(_path_facts(path), effective)
            assert "judges" in classes, (path, classes)
        classes = auto_mode.classify_boundary(
            _path_facts("pact-plugin/.mcp.json"), effective
        )
        assert "ci_scripts_instructions" in classes

    def test_policy_round_trips_from_doc(self):
        doc = _base_doc()
        doc["schema_version"] = 1
        assert auto_mode.validate_policy(copy.deepcopy(doc))[1] is None


class TestPolicyValidationCompleteness:
    def test_non_table_document_rejected(self):
        for doc in ([], "policy", None, 7):
            effective, detail = auto_mode.validate_policy(doc)
            assert effective is None
            assert "TOML table" in detail

    def test_empty_motions_subset_is_an_ordered_subset(self):
        doc = _base_doc()
        doc["motions"] = []
        assert _effective(doc)["motions"] == []

    @pytest.mark.parametrize("value", ["bugs", [1], [None], {"bugs": True}])
    def test_motions_must_be_a_string_array(self, value):
        doc = _base_doc()
        doc["motions"] = value
        assert auto_mode.validate_policy(doc)[0] is None

    @pytest.mark.parametrize("key", ["trusted_authors", "judges", "boundary_extra_paths", "rules"])
    def test_required_string_arrays_reject_non_list(self, key):
        doc = _base_doc()
        doc[key] = "not-a-list"
        assert auto_mode.validate_policy(doc)[0] is None

    @pytest.mark.parametrize("key", ["trusted_authors", "judges", "boundary_extra_paths", "rules"])
    def test_required_string_arrays_reject_empty_or_non_string_entries(self, key):
        for bad in ([""], ["   "], [3]):
            doc = _base_doc()
            doc[key] = bad
            assert auto_mode.validate_policy(doc)[0] is None, (key, bad)

    def test_checks_must_be_a_list_of_tables(self):
        for bad in ("true", [3], ["not-a-table"]):
            doc = _base_doc()
            doc["checks"] = bad
            assert auto_mode.validate_policy(doc)[0] is None

    def test_check_name_and_paths_validation(self):
        for bad_check in (
            {"name": "", "run": "true"},
            {"name": "  ", "run": "true"},
            {"name": "c", "run": 3},
            {"name": "c", "run": "true", "paths": "src/**"},
            {"name": "c", "run": "true", "paths": [""]},
        ):
            doc = _base_doc()
            doc["checks"] = [bad_check]
            assert auto_mode.validate_policy(doc)[0] is None, bad_check

    @pytest.mark.parametrize("value", [1.5, "1", None])
    def test_cap_and_schema_version_reject_non_integers(self, value):
        doc = _base_doc()
        doc["open_pr_cap"] = value
        assert auto_mode.validate_policy(doc)[0] is None
        doc = _base_doc()
        doc["schema_version"] = value
        assert auto_mode.validate_policy(doc)[0] is None

    def test_security_label_must_be_nonempty_string(self):
        for bad in ("", "   ", 5, None):
            doc = _base_doc()
            doc["security_label"] = bad
            assert auto_mode.validate_policy(doc)[0] is None, bad

    def test_motion_labels_table_and_values_validation(self):
        doc = _base_doc()
        doc["motion_labels"] = []
        assert auto_mode.validate_policy(doc)[0] is None
        doc = _base_doc()
        doc["motion_labels"] = {"bugs": "bug"}
        assert auto_mode.validate_policy(doc)[0] is None
        doc = _base_doc()
        doc["motion_labels"] = {"bugs": [""]}
        assert auto_mode.validate_policy(doc)[0] is None

    def test_climb_targets_table_and_field_validation(self):
        for bad in (
            "perf",
            [3],
            [{"id": "", "title": "one"}],
            [{"id": "a", "title": ""}],
            [{"id": "a"}],
        ):
            doc = _base_doc()
            doc["climb_targets"] = bad
            assert auto_mode.validate_policy(doc)[0] is None, bad
        doc = _base_doc()
        doc["climb_targets"] = []
        assert _effective(doc)["climb_targets"] == []

    def test_optional_security_and_motion_labels_unknown_keys_fail_closed(self):
        doc = _base_doc()
        doc["security_extra"] = True
        assert auto_mode.validate_policy(doc)[0] is None
        doc = _base_doc()
        doc["motion_labels"] = {"climb": ["x"]}
        assert "motion_labels" in auto_mode.validate_policy(doc)[1]


class TestInstructionTestsCheck:
    """Behavior of the shipped instruction-tests check's shell body, offline."""

    def _check_run(self):
        doc = auto_mode.load_policy_text(SHIPPED_POLICY.read_text(encoding="utf-8"))
        effective, detail = auto_mode.validate_policy(doc)
        assert detail is None, detail
        return [
            check["run"]
            for check in effective["checks"]
            if check["name"] == "instruction-tests"
        ][0]

    def _git(self, repo, *args):
        proc = subprocess.run(
            ["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=60
        )
        assert proc.returncode == 0, (args, proc.stderr)
        return proc.stdout.strip()

    def _base_repo(self, parent, files):
        repo = parent / "repo"
        repo.mkdir(parents=True)
        self._git(repo, "init", "-b", "main")
        self._git(repo, "config", "user.email", "t@example.com")
        self._git(repo, "config", "user.name", "T")
        for rel, content in files.items():
            target = repo / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        self._git(repo, "add", "-A")
        self._git(repo, "commit", "-m", "base")
        py = repo / ".venv" / "bin" / "python"
        py.parent.mkdir(parents=True, exist_ok=True)
        py.write_text(
            "#!/bin/sh\n"
            'if [ "$1" = "-P" ] && [ "$2" = "-" ]; then\n'
            "  shift 2\n"
            f"  exec {shlex.quote(CHILD_PYTHON)} -P - \"$@\"\n"
            "fi\n"
            "printf '%s\\n' \"$@\"\n",
            encoding="utf-8",
        )
        py.chmod(0o755)
        return repo

    def _commit_change(self, repo, rel, content):
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        self._git(repo, "add", "-A")
        self._git(repo, "commit", "-m", "change")

    def _run(self, repo, base_sha=None, head_sha=None):
        env = os.environ.copy()
        if base_sha is None:
            env.pop("PACT_AUTO_MODE_BASE_SHA", None)
        else:
            env["PACT_AUTO_MODE_BASE_SHA"] = base_sha
        if head_sha is None:
            env.pop("PACT_AUTO_MODE_HEAD_SHA", None)
        else:
            env["PACT_AUTO_MODE_HEAD_SHA"] = head_sha
        return subprocess.run(
            ["bash", "-c", self._check_run()],
            cwd=str(repo),
            capture_output=True,
            text=True,
            timeout=60,
            env=env,
        )

    def _commit_and_run(self, repo, base_sha, **run_kwargs):
        head_sha = self._git(repo, "rev-parse", "HEAD")
        return self._run(repo, base_sha=base_sha, head_sha=head_sha, **run_kwargs)

    def test_instruction_run_is_portable_bash3_bsd(self):
        instruction_run = self._check_run()
        assert "mapfile" not in instruction_run
        assert "sort -z" not in instruction_run
        assert "grep -rlFZ" not in instruction_run
        assert ".venv/bin/python -P -" in instruction_run
        assert "python3 -P -" not in instruction_run
        assert "PACT_AUTO_MODE_BASE_SHA" in instruction_run

    def _base_with_change(self, tmp_path, base_files, rel, content):
        repo = self._base_repo(tmp_path, base_files)
        base_sha = self._git(repo, "rev-parse", "HEAD")
        self._commit_change(repo, rel, content)
        return repo, base_sha

    def test_missing_base_env_fails_closed(self, tmp_path):
        repo = self._base_repo(tmp_path, {"README.md": "x\n"})
        proc = self._run(repo)
        assert proc.returncode != 0, (proc.stdout, proc.stderr)

    def test_diff_error_fails_closed(self, tmp_path):
        repo = self._base_repo(tmp_path, {"README.md": "x\n"})
        proc = self._run(repo, base_sha="f" * 40)
        assert proc.returncode == 1, (proc.stdout, proc.stderr)

    def test_no_changed_instruction_files_exits_zero(self, tmp_path):
        repo = self._base_repo(tmp_path, {"pact-plugin/commands/x.md": "x\n"})
        base_sha = self._git(repo, "rev-parse", "HEAD")
        self._commit_change(repo, "README.md", "y\n")
        proc = self._commit_and_run(repo, base_sha)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)

    def test_protocol_change_runs_the_audit_test(self, tmp_path):
        repo, base_sha = self._base_with_change(
            tmp_path,
            {"pact-plugin/tests/test_other.py": "# no refs\n"},
            "pact-plugin/protocols/pact-s4-checkpoints.md",
            "changed\n",
        )
        proc = self._commit_and_run(repo, base_sha)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert "tests/test_audit_protocol.py" in proc.stdout
        args = proc.stdout.splitlines()
        assert "tests/test_audit_protocol.py" in args
        assert "-P" in args and "-m" in args and "pytest" in args and "-q" in args
        assert "-p" in args and "no:randomly" in args

    def test_changed_instruction_file_with_no_matched_test_fails_closed(self, tmp_path):
        repo, base_sha = self._base_with_change(
            tmp_path,
            {"pact-plugin/tests/test_other.py": "# no refs\n"},
            "pact-plugin/commands/unknown-command.md",
            "changed\n",
        )
        proc = self._commit_and_run(repo, base_sha)
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert "no test module selected" in proc.stderr

    def test_changed_instruction_file_matches_by_basename(self, tmp_path):
        repo, base_sha = self._base_with_change(
            tmp_path,
            {"pact-plugin/tests/test_match.py": "# mentions foo-command.md\n"},
            "pact-plugin/commands/foo-command.md",
            "changed\n",
        )
        proc = self._commit_and_run(repo, base_sha)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert "tests/test_match.py" in proc.stdout

    def test_changed_instruction_file_matches_by_relative_path(self, tmp_path):
        repo, base_sha = self._base_with_change(
            tmp_path,
            {"pact-plugin/tests/test_rel.py": "# mentions commands/bar-command.md\n"},
            "pact-plugin/commands/bar-command.md",
            "changed\n",
        )
        proc = self._commit_and_run(repo, base_sha)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert "tests/test_rel.py" in proc.stdout

    def test_quoted_and_non_ascii_instruction_paths_fail_closed_without_selection(
        self, tmp_path
    ):
        repo, base_sha = self._base_with_change(
            tmp_path,
            {"pact-plugin/tests/test_other.py": "# no refs\n"},
            'pact-plugin/commands/café "quoted" command.md',
            "changed\n",
        )
        proc = self._commit_and_run(repo, base_sha)
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert "no test module selected" in proc.stderr

    def test_non_ascii_instruction_path_matches_a_referencing_test(self, tmp_path):
        repo, base_sha = self._base_with_change(
            tmp_path,
            {"pact-plugin/tests/test_unicode.py": "# mentions café-command.md\n"},
            "pact-plugin/commands/café-command.md",
            "changed\n",
        )
        proc = self._commit_and_run(repo, base_sha)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert "tests/test_unicode.py" in proc.stdout

    def test_unclassifiable_changed_path_fails_closed(self, tmp_path):
        repo, base_sha = self._base_with_change(
            tmp_path,
            {"pact-plugin/tests/test_other.py": "# no refs\n"},
            "pact-plugin/skills/demo/scripts/helper.py",
            "changed\n",
        )
        proc = self._commit_and_run(repo, base_sha)
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert "cannot classify changed path" in proc.stderr

    def test_control_character_path_fails_closed(self, tmp_path):
        repo, base_sha = self._base_with_change(
            tmp_path,
            {"pact-plugin/tests/test_other.py": "# no refs\n"},
            "pact-plugin/commands/new\nline.md",
            "changed\n",
        )
        proc = self._commit_and_run(repo, base_sha)
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert "control characters" in proc.stderr

    def test_non_md_protocol_path_runs_only_the_audit_test(self, tmp_path):
        repo, base_sha = self._base_with_change(
            tmp_path,
            {"pact-plugin/tests/test_other.py": "# no refs\n"},
            "pact-plugin/protocols/notes.txt",
            "changed\n",
        )
        proc = self._commit_and_run(repo, base_sha)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        args = proc.stdout.splitlines()
        assert "tests/test_audit_protocol.py" in args
        assert not any(arg.startswith("tests/test_other.py") for arg in args)

    def test_changed_md_without_tests_directory_fails_closed(self, tmp_path):
        repo, base_sha = self._base_with_change(
            tmp_path,
            {"README.md": "x\n"},
            "pact-plugin/commands/foo.md",
            "changed\n",
        )
        proc = self._commit_and_run(repo, base_sha)
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert "no test module selected" in proc.stderr

    def test_spaced_instruction_path_matches_a_referencing_test(self, tmp_path):
        repo, base_sha = self._base_with_change(
            tmp_path,
            {"pact-plugin/tests/test_match.py": "# mentions commands/my foo.md\n"},
            "pact-plugin/commands/my foo.md",
            "changed\n",
        )
        proc = self._commit_and_run(repo, base_sha)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert "tests/test_match.py" in proc.stdout
