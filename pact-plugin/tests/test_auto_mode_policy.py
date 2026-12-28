"""Policy loader/validator tests for scripts/auto_mode.py + shipped policy pin.

Verification-level: each schema rule that fails closed gets a direct arm, plus
a structural pin that the shipped .pact/auto-mode.toml is valid and matches the
agreed values. Real default-branch read/write paths are exercised in
test_auto_mode_cli.py over temp git repos and a fake gh.
"""

import copy
from pathlib import Path

import pytest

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
            "pact-plugin/reference/**",
            "pact-plugin/templates/**",
            "pact-plugin/bin/**",
        ]
        assert effective["rules"] == [
            "Every PR is reviewed with /PACT:peer-review until merge-ready.",
            "No AI attribution in commits, PRs, issues or releases; attribution is solely the repository owner.",
            "docs/ working artifacts stay untracked; never commit docs/.",
            "A plugin version bump lands with its change in the same PR (the seven release files: the marketplace and plugin manifests, the release workflow, the release-notes check script, both READMEs, and CHANGELOG.md with a CHANGELOG section); release-file and version-bump changes are boundary:releases and always parked for the owner, never auto-merged.",
            "A protocol edit mirrors the identical change into pact-plugin/protocols/pact-protocols.md in the same commit.",
        ]
        assert effective["motion_labels"] == {
            "bugs": ["type: bug", "bug"],
            "security": ["type: security"],
            "backlog": [],
            "stack": ["dependencies"],
        }
        names = [check["name"] for check in effective["checks"]]
        assert names == ["lint-gate"]
        lint_check = effective["checks"][0]
        assert lint_check["run"] == (
            'PATH="$PWD/.venv/bin:$PATH" bash scripts/verify-local-lint-gate.sh'
        )
        assert lint_check["paths"] == ["scripts/**", "pact-plugin/**"]
        assert lint_check["timeout_seconds"] == 600
        assert effective["boundary_extra_paths"] == ["docs/**", "bench/**"]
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
            "pact-plugin/reference/unattended-runs.md",
            "pact-plugin/templates/environment-model.md",
            "pact-plugin/bin/pact",
        ):
            classes = auto_mode.classify_boundary(_path_facts(path), effective)
            assert "judges" in classes, (path, classes)
        classes = auto_mode.classify_boundary(
            _path_facts("pact-plugin/.mcp.json"), effective
        )
        assert "ci_scripts_instructions" in classes
        for path in ("docs/plan.md", "bench/runner/run.py"):
            classes = auto_mode.classify_boundary(_path_facts(path), effective)
            assert "policy_extra" in classes, (path, classes)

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

