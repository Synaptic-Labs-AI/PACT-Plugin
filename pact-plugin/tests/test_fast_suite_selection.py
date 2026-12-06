"""Table-driven probes for the pure fast-suite selection core.

The selector is the piece that decides which tests a PR runs. Every row here
asserts a ``Selection`` FIELD — membership, an add-back reason, or the
SELECT_ALL reason — never a count: the corpus is checkout-dependent by
construction, and a pinned total goes red on every legitimate test addition.

Rows fall into three groups:

* pure ``select()`` rows, built from dataclasses so no filesystem or git is
  involved;
* ``load_manifest()`` rejection rows, each run against a rig that loads
  cleanly, so the bad input is the only difference (``test_valid_rig_loads``
  is the non-vacuity floor);
* argv rows, because the absolute-path contract is what stops pytest from
  reinterpreting an ignore relative to its working directory.
"""

import ast
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

import ci_contract
from ci_full_run_record import OWNER_ENV
from helpers import env_without_pytest_vars, CHILD_PYTHON

SELECTOR = Path("scripts") / "fast_suite_selection.py"

SELECTION_MACHINERY = (
    "scripts/fast_suite_selection.py",
    "scripts/fast_suite_args.py",
    "scripts/run_fast_suite.py",
    "scripts/verify_fast_summary.py",
    "scripts/fast_suite_exclusions.json",
    ".github/workflows/fast-tests.yml",
    "constraints-ci.txt",
    "constraints-ci.in",
    "pyproject.toml",
)
# The exact eleven pinned guards the manifest pins. The loader rejects any
# other set, so this constant is the contract, not a sample.
GUARD_FILES = (
    "tests/test_ci_collection_scope.py",
    "tests/test_import_hygiene.py",
    "tests/test_local_lint_parity.py",
    "tests/test_path_setup_pin.py",
    "tests/test_session_home_sandbox.py",
    "tests/test_conftest_config_root_isolation.py",
    "tests/test_audit_protocol.py",
    "tests/test_memory_store_isolation.py",
    "skills/pact-handoff-harvest/test_skill_loading_harvest.py",
    "skills/pact-agent-teams/test_skill_loading_agent_teams.py",
    "tests/test_absolute_interpreter_launches.py",
)

DISCOVERED = frozenset({
    "tests/test_slow.py",
    "tests/test_fast.py",
    "skills/pact-example/test_skill_loading.py",
})


@pytest.fixture(scope="module")
def core():
    root = ci_contract.require_root("the fast-suite selection core")
    path = root / SELECTOR
    assert path.is_file(), (
        f"source checkout detected at {root} but {path} is missing. The "
        f"selection core is specified at {SELECTOR.as_posix()}; its absence "
        f"is a FAILURE, not a skip."
    )
    spec = importlib.util.spec_from_file_location(
        "_pact_fast_suite_selection_under_test", path)
    module = importlib.util.module_from_spec(spec)
    # Register before exec: the module's dataclasses resolve string
    # annotations through sys.modules[cls.__module__], which is None for a
    # module loaded by path but never registered.
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(spec.name, None)
        raise
    return module


def _manifest(core, exclusion_paths=("tests/test_slow.py",), seams=None,
              machinery=SELECTION_MACHINERY):
    seams = seams or {}
    exclusions = tuple(
        core.Exclusion(
            path=path,
            displayed_seconds=10.0,
            tests=1,
            mechanism="synthetic row",
            production_seams=tuple(
                seams.get(path, ("hooks/slow_seam.py",))),
        )
        for path in exclusion_paths
    )
    return core.Manifest(
        path_base="plugin_root",
        selection_machinery=tuple(machinery),
        guard_files=GUARD_FILES,
        exclusions=exclusions,
    )


def _view(core, closure=(), targets=(), literals=(), names=(),
          path_literals=(), scan_roots=(), repo_reach=(), unproven=(),
          trio_named=False, scans_tree=False):
    return core.ExclusionView(
        closure=frozenset(closure), import_targets=frozenset(targets),
        literals=frozenset(literals), test_names=frozenset(names),
        path_literals=frozenset(path_literals),
        scan_roots=frozenset(scan_roots), repo_reach=tuple(repo_reach),
        unproven=tuple(unproven), trio_named=trio_named,
        scans_tree=scans_tree)


def _facts(core, manifest, views=None, value_inert=(), verdicts=None,
           conftest_imported=(), reviewed=(), review_reads=()):
    views = views or {}
    return core.ChangeFacts(
        views={exclusion.path: views.get(
            exclusion.path, _view(core, closure=(exclusion.path,)))
            for exclusion in manifest.exclusions},
        value_inert=frozenset(value_inert),
        conftest_verdicts=dict(verdicts or {}),
        conftest_imported=frozenset(conftest_imported),
        reviewed=frozenset(reviewed),
        review_reads=tuple(review_reads),
    )


def _select(core, changed=(), status="ok", discovered=DISCOVERED,
            facts=None, **kwargs):
    """`facts` is a dict of _facts keyword arguments."""
    manifest = _manifest(core, **kwargs)
    return core.select(discovered, manifest, list(changed), status,
                       _facts(core, manifest, **(facts or {})))


def _assert_select_all(result, discovered=DISCOVERED):
    assert result.select_all_reason is not None
    assert result.included == discovered
    assert result.excluded == frozenset()
    assert result.added_back == ()


def _reasons(result):
    return [(entry.path, entry.reason) for entry in result.added_back]


class TestDefaultInclusion:
    """New and unknown files are included; only manifest paths are removed."""

    def test_a_new_file_not_in_the_manifest_is_included_by_default(self, core):
        result = _select(core)
        assert "tests/test_fast.py" in result.included
        assert "tests/test_slow.py" not in result.included
        assert result.excluded == frozenset({"tests/test_slow.py"})
        assert result.select_all_reason is None

    def test_a_changed_path_outside_the_plugin_has_no_effect(self, core):
        result = _select(core, changed=["README.md"])
        assert result.select_all_reason is None
        assert "tests/test_fast.py" in result.included

    def test_a_changed_skill_test_adds_nothing_back(self, core):
        result = _select(
            core, changed=["pact-plugin/skills/pact-example/test_skill_loading.py"])
        assert result.select_all_reason is None
        assert "skills/pact-example/test_skill_loading.py" in result.included
        assert result.added_back == ()


class TestAddBacks:
    """A changed test or seam pulls its exclusion back into the run."""

    def test_changed_excluded_test_is_added_back(self, core):
        result = _select(core, changed=["pact-plugin/tests/test_slow.py"])
        assert result.select_all_reason is None
        assert "tests/test_slow.py" in result.included
        assert result.excluded == frozenset()
        assert len(result.added_back) == 1
        add_back = result.added_back[0]
        assert add_back.path == "tests/test_slow.py"
        assert add_back.reason == "changed_test"
        # matched_changed is REPO-relative: exactly the path changed_paths
        # returned, prefix present.
        assert add_back.matched_changed == "pact-plugin/tests/test_slow.py"

    def test_changed_mapped_seam_adds_back_dependents(self, core):
        result = _select(
            core,
            changed=["pact-plugin/hooks/merge_guard_pre.py"],
            seams={"tests/test_slow.py": ("hooks/merge_guard_pre.py",)},
        )
        assert result.select_all_reason is None
        assert "tests/test_slow.py" in result.included
        assert len(result.added_back) == 1
        add_back = result.added_back[0]
        assert add_back.reason == "changed_seam"
        assert add_back.matched_seam == "hooks/merge_guard_pre.py"
        assert add_back.matched_changed == "pact-plugin/hooks/merge_guard_pre.py"


@pytest.mark.parametrize(
    "case_id,changed,status,reason",
    [
        ("git-error", (), "git-error", "changed-paths:git-error"),
        ("invalid-base", (), "invalid-base", "changed-paths:invalid-base"),
        ("empty-diff", (), "empty-diff", "changed-paths:empty-diff"),
        ("selection-machinery", ("scripts/run_fast_suite.py",), "ok",
         "selection-machinery"),
        ("constraints-pin", ("constraints-ci.txt",), "ok",
         "selection-machinery"),
        ("constraints-input", ("constraints-ci.in",), "ok",
         "selection-machinery"),
        ("pyproject-pin", ("pyproject.toml",), "ok", "selection-machinery"),
        # A changed conftest with no classification cannot be cleared.
        ("conftest-without-verdict", ("pact-plugin/tests/conftest.py",), "ok",
         "conftest:tests/conftest.py:no-verdict"),
    ],
)
def test_select_all_fail_closed(core, case_id, changed, status, reason):
    """Every fail-closed rule selects everything and says why."""
    result = _select(core, changed=changed, status=status)
    assert result.select_all_reason == reason, case_id
    _assert_select_all(result)


def test_a_plugin_change_without_facts_selects_all(core):
    """A caller that forgets the facts must not narrow the run."""
    result = core.select(DISCOVERED, _manifest(core),
                         ["pact-plugin/hooks/anything.py"], "ok", None)
    assert result.select_all_reason == "change-facts-unavailable"
    _assert_select_all(result)


def test_changed_test_wins_over_changed_seam(core):
    """One add-back per entry; changed_test is the first reason."""
    result = _select(
        core,
        changed=[
            "pact-plugin/tests/test_slow.py",
            "pact-plugin/hooks/merge_guard_pre.py",
        ],
        seams={"tests/test_slow.py": ("hooks/merge_guard_pre.py",)},
    )
    assert result.select_all_reason is None
    assert len(result.added_back) == 1, result.added_back
    assert result.added_back[0].reason == "changed_test"


@pytest.mark.parametrize("pin", ["constraints-ci.txt", "constraints-ci.in", "pyproject.toml"])
def test_the_dependency_pins_select_all_without_a_machinery_entry(core, pin):
    """The hard-coded pin rule fires on its own, not via the manifest list."""
    machinery = tuple(path for path in SELECTION_MACHINERY
                      if path not in ("constraints-ci.txt", "constraints-ci.in",
                                      "pyproject.toml"))
    result = _select(core, changed=[pin], machinery=machinery)
    assert result.select_all_reason == "selection-machinery"
    _assert_select_all(result)


class TestUnmappedPython:
    """An unmapped .py (production or test support) adds back by import
    closure, never ALL."""

    @pytest.mark.parametrize("changed", [
        "pact-plugin/hooks/unmapped.py",          # production
        "pact-plugin/tests/support_helper.py",    # test support
        "pact-plugin/tests/fixtures/sample.py",   # fixture, not conftest-imported
    ])
    def test_a_file_in_the_closure_adds_its_exclusion_back(self, core, changed):
        rel = changed.removeprefix("pact-plugin/")
        result = _select(core, changed=[changed], facts={"views": {
            "tests/test_slow.py": _view(core, closure=(
                "tests/test_slow.py", rel))}})
        assert result.select_all_reason is None
        assert _reasons(result) == [("tests/test_slow.py", "closure")]

    def test_a_file_in_no_closure_adds_nothing(self, core):
        result = _select(core, changed=["pact-plugin/hooks/unmapped.py"])
        assert result.select_all_reason is None
        assert result.added_back == ()
        assert result.excluded == frozenset({"tests/test_slow.py"})

    def test_a_deleted_module_named_by_an_import_adds_back(self, core):
        """A deletion is no longer in any closure; its import target is."""
        result = _select(core, changed=["pact-plugin/hooks/gone.py"], facts={
            "views": {"tests/test_slow.py": _view(
                core, closure=("tests/test_slow.py",),
                targets=("hooks/gone.py",))}})
        assert _reasons(result) == [("tests/test_slow.py", "closure")]


class TestDataFiles:
    """A non-.py file adds back only exclusions that can read it."""

    def test_a_literal_naming_the_path_adds_back(self, core):
        result = _select(core, changed=["pact-plugin/commands/x.md"], facts={
            "views": {"tests/test_slow.py": _view(
                core, closure=("tests/test_slow.py",),
                literals=("commands/x.md",))}})
        assert _reasons(result) == [("tests/test_slow.py", "data_reference")]

    def test_a_literal_naming_the_basename_adds_back(self, core):
        result = _select(core, changed=["pact-plugin/hooks/hooks.json"], facts={
            "views": {"tests/test_slow.py": _view(
                core, closure=("tests/test_slow.py",),
                literals=("hooks.json",))}})
        assert _reasons(result) == [("tests/test_slow.py", "data_reference")]

    def test_a_constructed_ancestor_directory_adds_back(self, core):
        result = _select(core, changed=["pact-plugin/commands/x.md"], facts={
            "views": {"tests/test_slow.py": _view(
                core, closure=("tests/test_slow.py",),
                path_literals=("commands",))}})
        assert _reasons(result) == [("tests/test_slow.py", "constructed_path")]

    def test_a_file_nothing_reads_adds_nothing(self, core):
        """The README case: no literal, no ancestor, no listing."""
        result = _select(core, changed=["pact-plugin/README.md"], facts={
            "views": {"tests/test_slow.py": _view(
                core, closure=("tests/test_slow.py",),
                literals=("commands/x.md",), path_literals=("hooks",))}})
        assert result.select_all_reason is None
        assert result.added_back == ()


class TestValueInertKeys:
    """A version-only plugin.json change neither widens nor adds back."""

    PATH = "pact-plugin/.claude-plugin/plugin.json"

    def _views(self, core):
        return {"tests/test_slow.py": _view(
            core, closure=("tests/test_slow.py",), literals=("plugin.json",))}

    def test_a_value_inert_change_is_dropped(self, core):
        result = _select(core, changed=[self.PATH], facts={
            "views": self._views(core), "value_inert": (self.PATH,)})
        assert result.select_all_reason is None
        assert result.added_back == ()

    def test_any_other_change_is_an_ordinary_data_change(self, core):
        result = _select(core, changed=[self.PATH],
                         facts={"views": self._views(core)})
        assert _reasons(result) == [("tests/test_slow.py", "data_reference")]


class TestScannedTrees:
    """A scanner exclusion sees every file under its roots, any type."""

    def _views(self, core, *roots):
        return {"tests/test_slow.py": _view(
            core, closure=("tests/test_slow.py",), scan_roots=roots)}

    @pytest.mark.parametrize("changed", [
        "pact-plugin/hooks/any_hook.py",       # an unmapped .py
        "pact-plugin/hooks/slow_seam.py",      # a mapped seam: seam rule first
        "pact-plugin/hooks/hooks.json",        # data
    ])
    def test_any_file_under_a_root_adds_back(self, core, changed):
        result = _select(core, changed=[changed],
                         facts={"views": self._views(core, "hooks")})
        assert [entry.path for entry in result.added_back] == [
            "tests/test_slow.py"]
        assert result.added_back[0].reason in ("scanned_tree", "changed_seam")

    def test_an_unmapped_python_file_names_the_scanner_rule(self, core):
        result = _select(core, changed=["pact-plugin/hooks/any_hook.py"],
                         facts={"views": self._views(core, "hooks")})
        assert _reasons(result) == [("tests/test_slow.py", "scanned_tree")]

    def test_a_file_outside_every_root_adds_nothing(self, core):
        result = _select(core, changed=["pact-plugin/skills/x/y.py"],
                         facts={"views": self._views(core, "hooks")})
        assert result.added_back == ()

    def test_the_plugin_root_sees_everything(self, core):
        result = _select(core, changed=["pact-plugin/tests/test_fast.py"],
                         facts={"views": self._views(core, ".")})
        assert _reasons(result) == [("tests/test_slow.py", "scanned_tree")]

    def test_a_built_directory_does_not_cover_python_files(self, core):
        """A built directory adds back on data files only; a Python file
        reaches a directory reader only through the scanner rule."""
        result = _select(core, changed=["pact-plugin/hooks/any_hook.py"],
                         facts={"views": {"tests/test_slow.py": _view(
                             core, closure=("tests/test_slow.py",),
                             path_literals=("hooks",))}})
        assert result.added_back == ()


class TestConftestVerdicts:
    """select() applies the conftest classification gather_facts recorded."""

    CONFTEST = "pact-plugin/tests/conftest.py"

    def test_a_global_shape_selects_all_and_names_it(self, core):
        result = _select(core, changed=[self.CONFTEST], facts={"verdicts": {
            "tests/conftest.py": core.ConftestVerdict("hook:pytest_configure")}})
        assert result.select_all_reason == (
            "conftest:tests/conftest.py:hook:pytest_configure")
        _assert_select_all(result)

    def test_a_changed_fixture_adds_back_only_its_users(self, core):
        manifest_paths = ("tests/test_slow.py", "tests/test_other.py")
        result = _select(
            core, changed=[self.CONFTEST], exclusion_paths=manifest_paths,
            discovered=DISCOVERED | {"tests/test_other.py"},
            facts={"verdicts": {"tests/conftest.py": core.ConftestVerdict(
                None, frozenset({"seeded_home"}))},
                "views": {"tests/test_slow.py": _view(
                    core, closure=("tests/test_slow.py",),
                    names=("seeded_home",))}})
        assert _reasons(result) == [("tests/test_slow.py", "fixture_name")]

    def test_a_scoped_autouse_adds_back_closures_that_load_its_module(self, core):
        result = _select(core, changed=[self.CONFTEST], facts={
            "verdicts": {"tests/conftest.py": core.ConftestVerdict(
                None, frozenset(), frozenset({"hooks/shared/merge_guard_common.py"}))},
            "views": {"tests/test_slow.py": _view(core, closure=(
                "tests/test_slow.py", "hooks/shared/merge_guard_common.py"))}})
        assert _reasons(result) == [("tests/test_slow.py", "autouse_module")]

    def test_a_conftest_imported_module_is_classified_too(self, core):
        result = _select(
            core, changed=["pact-plugin/tests/fixtures/seed.py"], facts={
                "conftest_imported": ("tests/fixtures/seed.py",),
                "verdicts": {"tests/fixtures/seed.py": core.ConftestVerdict(
                    "module-level-effect")}})
        assert result.select_all_reason == (
            "conftest:tests/fixtures/seed.py:module-level-effect")


class TestEmptySeams:
    """An exclusion whose closure reaches no production module."""

    def test_it_is_added_back_when_its_own_module_changes(self, core):
        result = _select(core, changed=["pact-plugin/tests/test_slow.py"],
                         seams={"tests/test_slow.py": ()})
        assert result.select_all_reason is None
        assert [(entry.path, entry.reason) for entry in result.added_back] == [
            ("tests/test_slow.py", "changed_test")]

    def test_it_stays_excluded_on_a_test_only_change(self, core):
        result = _select(core, changed=["pact-plugin/tests/test_fast.py"],
                         seams={"tests/test_slow.py": ()})
        assert result.excluded == frozenset({"tests/test_slow.py"})


class TestClassifyConftestChange:
    """The pure conftest classifier. Unknown statement kinds select
    everything."""

    BASE = (
        '"""doc."""\n'
        "import pytest\n"
        "import shared.merge_guard_common as mgc\n"
        "SEED = 1\n"
        "@pytest.fixture\n"
        "def seeded_home(tmp_path):\n    return tmp_path\n"
        "@pytest.fixture(autouse=True)\n"
        "def _scrub(monkeypatch):\n    monkeypatch.delenv('X', raising=False)\n"
        "@pytest.fixture(autouse=True)\n"
        "def _guard(monkeypatch):\n"
        "    monkeypatch.setattr(mgc, 'TOKEN_TTL', 1)\n"
        "def pytest_configure(config):\n    pass\n"
    )

    @staticmethod
    def _resolve(dotted):
        return frozenset({"hooks/shared/merge_guard_common.py"}) if (
            dotted == "shared.merge_guard_common") else frozenset()

    def _classify(self, core, new, old=None, is_conftest=True):
        return core.classify_conftest_change(
            self.BASE if old is None else old, new, is_conftest,
            resolve=self._resolve)

    def test_an_unchanged_file_changes_nothing(self, core):
        verdict = self._classify(core, self.BASE)
        assert verdict == core.ConftestVerdict(None)

    def test_a_docstring_only_change_changes_nothing(self, core):
        verdict = self._classify(core, self.BASE.replace("doc.", "docs."))
        assert verdict == core.ConftestVerdict(None)

    @pytest.mark.parametrize("edit,reason", [
        (lambda s: s.replace("    pass\n", "    config.x = 1\n"),
         "hook:pytest_configure"),
        (lambda s: s + "import os\nos.environ['HOME'] = '/x'\n",
         "module-level-effect"),
        (lambda s: s + "if True:\n    SEED = 2\n", "module-level-effect"),
        (lambda s: s.replace("'X'", "'Y'"), "autouse-unscoped:_scrub"),
        (lambda s: s + "pytest_plugins = ['x']\n", "hook:pytest_plugins"),
    ])
    def test_a_global_shape_selects_all(self, core, edit, reason):
        assert self._classify(core, edit(self.BASE)).select_all == reason

    @pytest.mark.parametrize("literal", [
        ".claude", "~/.claude/teams", "a-b.json", "merge-authorized-*.consumed",
        "..", "x..y",
    ])
    def test_a_non_module_string_does_not_scope_an_autouse_fixture(
            self, core, literal):
        """A string that is not an identifier-dotted name names no module,
        even when the resolver would answer for the empty name."""
        source = (
            "import pytest\n"
            "@pytest.fixture(autouse=True)\n"
            "def _isolate(monkeypatch, tmp_path):\n"
            f"    monkeypatch.setenv('HOME', str(tmp_path / {literal!r}))\n")
        verdict = core.classify_conftest_change(
            "import pytest\n", source, True,
            resolve=lambda dotted: frozenset({"hooks/__init__.py"})
            if not dotted or not all(
                part.isidentifier() for part in dotted.split("."))
            else frozenset())
        assert verdict.select_all == "autouse-unscoped:_isolate"

    @pytest.mark.parametrize("filename", [
        "config.json", "working_memory.md", "memory.db", "search.py",
        "constants.txt", "config",
    ])
    def test_a_file_name_whose_stem_is_a_module_does_not_scope(
            self, core, filename):
        """str(tmp_path / "config.json") names a file, not the config module."""
        source = (
            "import pytest\n"
            "@pytest.fixture(autouse=True)\n"
            "def _home(monkeypatch, tmp_path):\n"
            f"    monkeypatch.setenv('HOME', str(tmp_path / {filename!r}))\n")
        stem = filename.split(".")[0]
        verdict = core.classify_conftest_change(
            "import pytest\n", source, True,
            resolve=lambda dotted: frozenset({f"skills/x/scripts/{stem}.py"})
            if dotted == stem else frozenset())
        assert verdict.select_all == "autouse-unscoped:_home"

    @pytest.mark.parametrize("call", [
        "monkeypatch.setattr('hooks.shared.pact_context.X', 1)",
        "monkeypatch.delattr('hooks.shared.pact_context.X')",
        "mock.patch('hooks.shared.pact_context.X')",
    ])
    def test_a_patch_target_names_its_module(self, core, call):
        source = (
            "import pytest\nfrom unittest import mock\n"
            "@pytest.fixture(autouse=True)\n"
            f"def _patched(monkeypatch):\n    {call}\n")
        verdict = core.classify_conftest_change(
            "import pytest\nfrom unittest import mock\n", source, True,
            resolve=lambda dotted: frozenset({"hooks/shared/pact_context.py"})
            if dotted == "hooks.shared.pact_context" else frozenset())
        assert verdict.select_all is None
        assert verdict.modules == frozenset({"hooks/shared/pact_context.py"})

    def test_a_dotted_monkeypatch_target_still_scopes(self, core):
        verdict = self._classify(core, self.BASE.replace(
            "monkeypatch.setattr(mgc, 'TOKEN_TTL', 1)",
            "monkeypatch.setattr('shared.merge_guard_common.TOKEN_TTL', 2)"))
        assert verdict.modules == frozenset(
            {"hooks/shared/merge_guard_common.py"})

    def test_production_files_refuses_an_invalid_name(self, core, tmp_path):
        plugin = tmp_path / "pact-plugin"
        _write(plugin / "hooks" / "__init__.py", "")
        _write(plugin / "hooks" / "shared" / "__init__.py", "")
        index = core.ScanIndex(plugin)
        for name in ("", ".", "a..b", "hooks-x", " shared"):
            assert core._production_files(name, index) == frozenset(), name
        assert core._production_files("shared", index) == frozenset(
            {"hooks/shared/__init__.py"})

    def test_a_conftest_added_or_removed_selects_all(self, core):
        assert core.classify_conftest_change(
            None, self.BASE, True).select_all == "conftest-added-or-removed"
        assert core.classify_conftest_change(
            self.BASE, None, True).select_all == "conftest-added-or-removed"

    def test_a_changed_fixture_reports_its_name(self, core):
        verdict = self._classify(
            core, self.BASE.replace("return tmp_path", "return tmp_path / 'h'"))
        assert verdict.select_all is None
        assert verdict.names == frozenset({"seeded_home"})

    def test_a_scoped_autouse_reports_its_module(self, core):
        verdict = self._classify(core, self.BASE.replace("'TOKEN_TTL', 1",
                                                         "'TOKEN_TTL', 2"))
        assert verdict.select_all is None
        assert verdict.modules == frozenset(
            {"hooks/shared/merge_guard_common.py"})

    def test_a_removed_fixture_module_reports_every_name(self, core):
        """A conftest-imported module being deleted is not a conftest
        removal: its names still identify the exclusions that used them."""
        verdict = core.classify_conftest_change(
            "def helper():\n    pass\n", None, False)
        assert verdict.select_all is None
        assert verdict.names == frozenset({"helper"})


class TestJsonValueInert:
    """The version-bump comparison: parsed JSON, the ignored keys removed."""

    @pytest.mark.parametrize("old,new,expected", [
        ('{"name": "p", "version": "1.0.0"}', '{"name": "p", "version": "1.0.1"}', True),
        ('{"name": "p", "version": "1.0.0"}', '{\n  "version": "1.0.1",\n  "name": "p"\n}', True),
        ('{"name": "p", "version": "1.0.0"}', '{"name": "q", "version": "1.0.1"}', False),
        ('{"name": "p"}', '{"name": "p", "extra": 1}', False),
        ('{"name": "p"}', "not json", False),
        (None, '{"name": "p"}', False),
        ('[1]', '[1]', False),
    ])
    def test_the_comparison(self, core, old, new, expected):
        assert core.json_change_is_value_inert(old, new, ("version",)) is expected


# ---------------------------------------------------------------------------
# Manifest loading: a rejection rig that otherwise loads cleanly.
# ---------------------------------------------------------------------------

def _write(path, text="def test_ok():\n    assert True\n"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _build_rig(tmp_path):
    """A valid manifest rig: 24 exclusions, 11 guards, every path existing."""
    root = tmp_path / "rig"
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "marketplace.json").write_text("{}", encoding="utf-8")
    plugin = root / "pact-plugin"
    for directory in ("hooks", "scripts", "skills", "telegram", "bin"):
        (plugin / directory).mkdir(parents=True, exist_ok=True)

    guards = list(GUARD_FILES)
    exclusions = [f"tests/test_slow_{index}.py" for index in range(24)]
    for relative in guards + exclusions:
        _write(plugin / relative)

    exclusion_entries = []
    for index, relative in enumerate(exclusions):
        seam = f"hooks/seam_{index}.py"
        _write(plugin / seam)
        exclusion_entries.append({
            "path": relative,
            "displayed_seconds": 10.0,
            "tests": 1,
            "mechanism": "synthetic slow file",
            "production_seams": [seam],
        })

    for relative in SELECTION_MACHINERY:
        _write(root / relative, "")
    document = {
        "schema_version": 1,
        "path_base": "plugin_root",
        "baseline": {
            "measured_at_commit": "0" * 40,
            "interpreter": "3.12.3",
            "pytest": "9.2.0",
            "platform": "linux",
            "collected_node_ids": 100,
            "excluded_node_ids": 24,
            "retained_node_ids": 76,
            "retained_files": 24,
            "excluded_files": 24,
            "displayed_seconds_total": 10.0,
            "wall_seconds_total": 11.0,
        },
        "selection_machinery": list(SELECTION_MACHINERY),
        "value_inert_keys": {},
        "reach_reviews": {},
        "guard_files": guards,
        "exclusions": exclusion_entries,
    }
    return root, plugin, document


def _write_manifest(root, document):
    path = root / "scripts" / "fast_suite_exclusions.json"
    path.write_text(json.dumps(document, indent=2), encoding="utf-8")
    return path


def test_valid_rig_loads(core, tmp_path):
    """Non-vacuity floor: the rejection rows below start from a valid manifest."""
    root, _, document = _build_rig(tmp_path)
    manifest = core.load_manifest(_write_manifest(root, document))
    assert len(manifest.exclusions) == 24
    assert len(manifest.guard_files) == 11


def test_explicit_repo_root_loads_an_outside_manifest(core, tmp_path):
    root, plugin, document = _build_rig(tmp_path)
    document["value_inert_keys"] = {
        ".claude-plugin/marketplace.json": ["version"]}
    path = _write_manifest(root, document)
    outside = tmp_path / "outside-manifest.json"
    outside.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    manifest = core.load_manifest(
        outside, plugin_root=plugin, repo_root=root)
    assert manifest.selection_machinery == tuple(SELECTION_MACHINERY)
    assert manifest.value_inert_keys == (
        (".claude-plugin/marketplace.json", ("version",)),)


def test_default_repo_root_derivation_is_unchanged_for_an_outside_manifest(
        core, tmp_path):
    root, plugin, document = _build_rig(tmp_path)
    path = _write_manifest(root, document)
    outside = tmp_path / "outside-manifest.json"
    outside.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    with pytest.raises(core.ManifestError) as excinfo:
        core.load_manifest(outside, plugin_root=plugin)
    rendered = "\n".join(excinfo.value.errors)
    assert "selection_machinery[0]" in rendered
    assert "does not exist" in rendered


def test_value_inert_keys_and_empty_seams_load(core, tmp_path):
    root, _, document = _build_rig(tmp_path)
    document["value_inert_keys"] = {
        ".claude-plugin/marketplace.json": ["version"]}
    document["exclusions"][0]["production_seams"] = []
    manifest = core.load_manifest(_write_manifest(root, document))
    assert manifest.value_inert_keys == (
        (".claude-plugin/marketplace.json", ("version",)),)
    assert manifest.exclusions[0].production_seams == ()


def _mutate_exclusion(document, index, **changes):
    document["exclusions"][index].update(changes)


def _swap_a_guard_for_a_real_but_wrong_path(document, root):
    """Replace one real guard with a DIFFERENT existing test module.

    Distinct from the guard-in-exclusions row: that one moves a guard into the
    exclusions and the membership rule can see the overlap. This one keeps the
    shape legal — eleven entries, every path exists, every path is a test
    module —
    and is caught ONLY by the loader's identity pin. A count-only loader
    accepts it, and the substituted list then lets a real guard be moved into
    exclusions without the membership rule firing.
    """
    _write(root / "pact-plugin" / "tests" / "test_unused_extra.py")
    document["guard_files"][0] = "tests/test_unused_extra.py"


@pytest.mark.parametrize(
    "case_id,mutate,token",
    [
        (
            "stale-path",
            lambda doc, root: (root / "pact-plugin" / doc["exclusions"][0]["path"]).unlink(),
            "tests/test_slow_0.py",
        ),
        (
            "glob",
            lambda doc, root: _mutate_exclusion(
                doc, 0, path="tests/test_slow_*.py"),
            # Rule-unique fragment: the nonexistence error also names this
            # path, so the path alone would not prove the glob rule fired.
            "contains a glob character",
        ),
        (
            "rootdir-relative",
            lambda doc, root: _mutate_exclusion(
                doc, 0, path="pact-plugin/tests/test_slow_0.py"),
            # The wrong-base rejection is the existence message's diagnostic;
            # assert the part that names the repo-relative-spelling cause.
            "repo-relative spellings",
        ),
        (
            "duplicate",
            lambda doc, root: _mutate_exclusion(
                doc, 1, path=doc["exclusions"][0]["path"]),
            "duplicate",
        ),
        (
            "guard-in-exclusions",
            lambda doc, root: _mutate_exclusion(
                doc, 0, path=doc["guard_files"][0]),
            "guard",
        ),
        (
            "guard-identity-swapped",
            _swap_a_guard_for_a_real_but_wrong_path,
            "guard set changed",
        ),
        (
            "unknown-key",
            lambda doc, root: doc.update({"surprise": 1}),
            "surprise",
        ),
        (
            "absolute-path",
            lambda doc, root: _mutate_exclusion(doc, 0, path="/etc/passwd"),
            # Rule-unique fragment: without this branch the `.py` rule would
            # also name `/etc/passwd`.
            "must be a relative path with no '..' segment and no backslash",
        ),
        (
            "backslash",
            lambda doc, root: _mutate_exclusion(
                doc, 0, path="tests\\test_slow_0.py"),
            "backslash",
        ),
        (
            "not-python",
            lambda doc, root: _mutate_exclusion(doc, 0, path="tests/notes.txt"),
            # Rule-unique fragment: the nonexistence error also names this
            # path, so the path alone would not prove the .py rule fired.
            "must end in .py",
        ),
        (
            "seam-under-tests",
            lambda doc, root: (
                _write(root / "pact-plugin" / "tests" / "support" / "census.py"),
                doc["exclusions"][0].update(
                    {"production_seams": ["tests/support/census.py"]}),
            ),
            "is under tests/",
        ),
        (
            "value-inert-key-missing",
            lambda doc, root: doc.pop("value_inert_keys"),
            "missing required key 'value_inert_keys'",
        ),
        (
            "value-inert-not-an-object",
            lambda doc, root: doc.update({"value_inert_keys": ["x.json"]}),
            "value_inert_keys: expected an object",
        ),
        (
            "value-inert-not-json-file",
            lambda doc, root: doc.update(
                {"value_inert_keys": {"pact-plugin/hooks/seam_0.py": ["v"]}}),
            "must be a .json file",
        ),
        (
            "value-inert-missing-on-disk",
            lambda doc, root: doc.update(
                {"value_inert_keys": {"NOT-THERE.json": ["version"]}}),
            "is not a readable JSON file",
        ),
        (
            "value-inert-is-machinery",
            lambda doc, root: doc.update({"value_inert_keys": {
                "scripts/fast_suite_exclusions.json": ["version"]}}),
            "is selection machinery",
        ),
        (
            "value-inert-empty-keys",
            lambda doc, root: doc.update({"value_inert_keys": {
                ".claude-plugin/marketplace.json": []}}),
            "expected a non-empty list of key names",
        ),
        (
            "seam-is-directory",
            lambda doc, root: (
                # End in .py so the `.py` rule does NOT fire first: the
                # directory check must be the rule that rejects it.
                (root / "pact-plugin" / "hooks" / "seam_dir.py").mkdir(
                    parents=True),
                doc["exclusions"][0].update(
                    {"production_seams": ["hooks/seam_dir.py"]}),
            ),
            "hooks/seam_dir.py",
        ),
    ],
)
def test_manifest_rejections_name_the_bad_input(core, tmp_path, case_id, mutate, token):
    """Each rejection is the only difference from a rig that loads."""
    root, _, document = _build_rig(tmp_path)
    mutate(document, root)
    path = _write_manifest(root, document)
    with pytest.raises(core.ManifestError) as excinfo:
        core.load_manifest(path)
    rendered = "\n".join(excinfo.value.errors)
    assert token in rendered, (
        f"{case_id}: the error list does not name {token!r}. "
        f"Errors: {excinfo.value.errors}"
    )


# ---------------------------------------------------------------------------
# Path normalization and argv emission.
# ---------------------------------------------------------------------------

def test_repo_to_plugin_is_a_pure_table(core):
    assert core.repo_to_plugin("pact-plugin/tests/x.py") == "tests/x.py"
    assert core.repo_to_plugin("pact-plugin") == ""
    assert core.repo_to_plugin("README.md") is None
    assert core.repo_to_plugin("scripts/run_fast_suite.py") is None


def _selection(core, excluded, discover=None):
    discover = DISCOVERED if discover is None else discover
    included = frozenset(discover) - frozenset(excluded)
    return core.Selection(
        status="ok",
        select_all_reason=None,
        discovered=frozenset(discover),
        included=included,
        excluded=frozenset(excluded),
        added_back=(),
    )


def test_to_pytest_args_are_absolute_and_exist(core, tmp_path):
    root, plugin, _ = _build_rig(tmp_path)
    selection = _selection(core, {"tests/test_slow_0.py"})
    args = core.to_pytest_args(selection, plugin)
    expected = (plugin / "tests" / "test_slow_0.py").resolve()
    assert args == [f"--ignore={expected}"]
    assert Path(args[0].split("=", 1)[1]).is_absolute()


def test_to_pytest_args_empty_selection_is_a_bare_run(core, tmp_path):
    _, plugin, _ = _build_rig(tmp_path)
    assert core.to_pytest_args(_selection(core, set()), plugin) == []


def test_to_pytest_args_refuses_a_missing_path(core, tmp_path):
    _, plugin, _ = _build_rig(tmp_path)
    with pytest.raises(ValueError):
        core.to_pytest_args(_selection(core, {"tests/test_missing.py"}), plugin)


def test_to_pytest_args_refuses_an_escape(core, tmp_path):
    root, plugin, _ = _build_rig(tmp_path)
    # The outside file EXISTS, so the existence check cannot be what raises;
    # the escape check must be. Assert its message, not merely ValueError.
    outside = root / "outside.py"
    outside.write_text(
        "def test_outside():\n    assert True\n", encoding="utf-8")
    with pytest.raises(ValueError, match="outside the pytest working directory"):
        core.to_pytest_args(_selection(core, {"../outside.py"}), plugin)


def test_build_argv_run_mode(core, tmp_path):
    _, plugin, _ = _build_rig(tmp_path)
    selection = _selection(core, {"tests/test_slow_0.py"})
    ignore = core.to_pytest_args(selection, plugin)
    assert core.build_argv(selection, plugin, "run") == [
        sys.executable, "-m", "pytest", "-ra", *ignore]


def test_build_argv_collect_only_mode(core, tmp_path):
    _, plugin, _ = _build_rig(tmp_path)
    selection = _selection(core, {"tests/test_slow_0.py"})
    ignore = core.to_pytest_args(selection, plugin)
    assert core.build_argv(selection, plugin, "collect-only") == [
        sys.executable, "-m", "pytest", "-ra", "--collect-only", "-q",
        "-p", "no:cacheprovider", *ignore]


def test_build_argv_appends_workers_after_the_ignore_args(core, tmp_path):
    _, plugin, _ = _build_rig(tmp_path)
    selection = _selection(core, {"tests/test_slow_0.py"})
    ignore = core.to_pytest_args(selection, plugin)
    assert core.build_argv(selection, plugin, "run", workers=2) == [
        sys.executable, "-m", "pytest", "-ra", *ignore,
        "-n", "2", "--dist", "loadfile"]


def test_build_argv_rejects_workers_in_collect_only(core, tmp_path):
    _, plugin, _ = _build_rig(tmp_path)
    with pytest.raises(ValueError):
        core.build_argv(_selection(core, set()), plugin, "collect-only", workers=2)


def test_the_runner_pins_four_workers_on_the_real_run_only():
    """The production call site cannot silently fall back to serial execution."""
    root = ci_contract.require_root("the fast runner worker pin")
    tree = ast.parse((root / "scripts" / "run_fast_suite.py").read_text(
        encoding="utf-8"))
    run_calls = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "build_argv"
        and len(node.args) >= 3
        and isinstance(node.args[2], ast.Constant)
        and node.args[2].value == "run"
    ]
    assert len(run_calls) == 1
    workers = [keyword.value for keyword in run_calls[0].keywords
               if keyword.arg == "workers"]
    assert len(workers) == 1
    assert isinstance(workers[0], ast.Constant) and workers[0].value == 4


def _git(repo, *args):
    proc = subprocess.run(
        ["git", *args], cwd=str(repo), capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


def _git_repo(tmp_path):
    repo = tmp_path / "gitrepo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "a.txt").write_text("a", encoding="utf-8")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-q", "-m", "one")
    (repo / "b.txt").write_text("b", encoding="utf-8")
    _git(repo, "add", "b.txt")
    _git(repo, "commit", "-q", "-m", "two")
    return repo


class TestChangedPathsStatuses:
    """The four statuses, including the all-zeros regression.

    The fail-closed chain depends on these labels: a git failure mislabelled
    `ok` would fire no add-backs and narrow the fast lane silently.
    """

    def test_all_zero_base_is_invalid_base(self, core, tmp_path):
        repo = _git_repo(tmp_path)
        paths, status = core.changed_paths("0" * 40, repo)
        assert status == "invalid-base"
        assert paths == []

    def test_missing_and_empty_base_are_invalid_base(self, core, tmp_path):
        repo = _git_repo(tmp_path)
        for base in (None, ""):
            paths, status = core.changed_paths(base, repo)
            assert status == "invalid-base", (base, status)
            assert paths == []

    def test_unknown_sha_is_git_error(self, core, tmp_path):
        repo = _git_repo(tmp_path)
        paths, status = core.changed_paths("f" * 40, repo)
        assert status == "git-error"
        assert paths == []

    def test_head_against_itself_is_empty_diff(self, core, tmp_path):
        repo = _git_repo(tmp_path)
        # A full 40-hex SHA: "HEAD" is not a valid base and maps to
        # invalid-base, which the row above covers.
        head = _git(repo, "rev-parse", "HEAD")
        paths, status = core.changed_paths(head, repo)
        assert status == "empty-diff"
        assert paths == []

    def test_parent_against_head_is_ok_with_paths(self, core, tmp_path):
        repo = _git_repo(tmp_path)
        parent = _git(repo, "rev-parse", "HEAD~1")
        paths, status = core.changed_paths(parent, repo)
        assert status == "ok"
        assert paths == ["b.txt"]

    def test_a_rename_reports_both_paths(self, core, tmp_path):
        """--no-renames: the deleted old path must reach the selector too."""
        repo = _git_repo(tmp_path)
        base = _git(repo, "rev-parse", "HEAD")
        _git(repo, "mv", "a.txt", "renamed.txt")
        _git(repo, "commit", "-q", "-m", "rename")
        paths, status = core.changed_paths(base, repo)
        assert status == "ok"
        assert sorted(paths) == ["a.txt", "renamed.txt"]

    def test_a_non_ascii_path_comes_back_verbatim(self, core, tmp_path):
        """Without -z and quotePath=false git C-quotes it and it is dropped."""
        repo = _git_repo(tmp_path)
        base = _git(repo, "rev-parse", "HEAD")
        target = repo / "pact-plugin" / "hooks" / "caf\u00e9.py"
        target.parent.mkdir(parents=True)
        target.write_text("", encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "non-ascii")
        paths, status = core.changed_paths(base, repo)
        assert status == "ok"
        assert paths == ["pact-plugin/hooks/caf\u00e9.py"]

    def test_the_diff_is_against_the_merge_base(self, core, tmp_path):
        """Three-dot: a commit on the base branch after the fork is not ours."""
        repo = _git_repo(tmp_path)
        fork = _git(repo, "rev-parse", "HEAD")
        _git(repo, "checkout", "-q", "-b", "feature")
        (repo / "feature.txt").write_text("f", encoding="utf-8")
        _git(repo, "add", "feature.txt")
        _git(repo, "commit", "-q", "-m", "feature")
        _git(repo, "checkout", "-q", "--detach", fork)
        (repo / "base_only.txt").write_text("m", encoding="utf-8")
        _git(repo, "add", "base_only.txt")
        _git(repo, "commit", "-q", "-m", "base moved")
        base_tip = _git(repo, "rev-parse", "HEAD")
        _git(repo, "checkout", "-q", "feature")
        paths, status = core.changed_paths(base_tip, repo)
        assert status == "ok"
        # A two-dot diff would also report base_only.txt (as a deletion).
        assert paths == ["feature.txt"]


def test_discover_excludes_a_nested_worktree_on_the_relative_path(core, tmp_path):
    """The rig itself lives under a `.worktrees` directory, as CI never does
    but every local worktree checkout does: a check on the ABSOLUTE path
    would discover nothing here."""
    root, _, _ = _build_rig(tmp_path / ".worktrees" / "feat")
    assert ".worktrees" in root.parts
    plugin = root / "pact-plugin"
    nested = plugin / ".worktrees" / "feat" / "pact-plugin" / "tests" / "test_nested.py"
    _write(nested)
    discovered = core.discover(root)
    assert discovered, "discovery found nothing under a .worktrees checkout"
    assert "tests/test_slow_0.py" in discovered
    assert not any(".worktrees" in path for path in discovered)
    assert all(not Path(path).is_absolute() for path in discovered)


def test_a_no_tests_ran_summary_parses_as_zero_collected(core):
    parsed = core.parse_pytest_summary("no tests ran in 0.01s")
    assert parsed is not None
    assert parsed["collected"] == 0
    assert parsed["summary_line"] == "no tests ran in 0.01s"


class TestImportClosure:
    """The static closure the seam-completeness contract is built on."""

    def _rig(self, tmp_path):
        plugin = tmp_path / "pact-plugin"
        _write(plugin / "hooks" / "shared" / "__init__.py",
               "from .eager import thing\n")
        _write(plugin / "hooks" / "shared" / "eager.py", "thing = 1\n")
        _write(plugin / "hooks" / "shared" / "direct.py", "value = 1\n")
        _write(plugin / "hooks" / "shared" / "unrelated.py", "")
        _write(plugin / "hooks" / "runme.py", "import shared.direct\n")
        _write(plugin / "tests" / "helper.py", "")
        _write(plugin / "conftest.py", "import shared.unrelated\n")
        return plugin

    def test_a_package_import_follows_its_eager_init(self, core, tmp_path):
        plugin = self._rig(tmp_path)
        _write(plugin / "tests" / "test_a.py",
               "from shared.direct import value\n")
        closure = core.import_closure(plugin, ["tests/test_a.py"])
        assert {"hooks/shared/__init__.py", "hooks/shared/eager.py",
                "hooks/shared/direct.py"} <= closure
        assert "hooks/shared/unrelated.py" not in closure

    def test_a_hook_named_as_a_string_is_followed(self, core, tmp_path):
        plugin = self._rig(tmp_path)
        _write(plugin / "tests" / "test_b.py",
               'HOOK = "runme.py"\nOTHER = "conftest.py"\n'
               'FIXTURE = "tests/helper.py"\n')
        closure = core.import_closure(plugin, ["tests/test_b.py"])
        assert {"hooks/runme.py", "hooks/shared/direct.py",
                "hooks/shared/eager.py"} <= closure
        # A fixture file name is not a dependency edge.
        assert "conftest.py" not in closure
        assert "hooks/shared/unrelated.py" not in closure
        assert "tests/helper.py" not in closure

    def test_a_bare_package_marker_literal_is_not_a_script(self, core, tmp_path):
        """`package / "__init__.py"` names the marker of whatever directory
        it is joined to. Resolved bare against every root it would match
        each root's own __init__.py, and with it that package's imports."""
        plugin = self._rig(tmp_path)
        _write(plugin / "hooks" / "__init__.py", "import shared.direct\n")
        _write(plugin / "tests" / "test_c.py",
               "from pathlib import Path\n\n"
               "def marker(package):\n"
               "    return Path(package) / \"__init__.py\"\n")
        closure = core.import_closure(plugin, ["tests/test_c.py"])
        assert closure == {"tests/test_c.py"}, sorted(closure)

    def test_a_package_marker_path_with_its_directory_is_followed(
            self, core, tmp_path):
        plugin = self._rig(tmp_path)
        _write(plugin / "hooks" / "__init__.py", "import shared.direct\n")
        _write(plugin / "tests" / "test_d.py",
               'MARKER = "hooks/__init__.py"\n')
        closure = core.import_closure(plugin, ["tests/test_d.py"])
        assert {"hooks/__init__.py", "hooks/shared/direct.py"} <= closure

    # A read of an anchored directory joined to file literals names that file,
    # whether the base is a module name, an inline expression, a local, or a
    # parameter an in-module call binds to an anchor. The package marker the
    # join ends at is the file; a bare "__init__.py" literal alone is not.
    @pytest.mark.parametrize("source", [
        'from pathlib import Path\n'
        'SHARED = Path(__file__).resolve().parent.parent / "hooks" / "shared"\n'
        'TEXT = (SHARED / "__init__.py").read_text()\n',
        'from pathlib import Path\n'
        'TEXT = (Path(__file__).parent.parent / "hooks" / "shared" / "__init__.py")'
        '.read_text()\n',
        'from pathlib import Path\n'
        'def read():\n'
        '    shared = Path(__file__).parent.parent / "hooks" / "shared"\n'
        '    return shared.joinpath("__init__.py").read_text()\n',
        'import os\n'
        'PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "hooks",\n'
        '                    "shared", "__init__.py")\n',
        'from pathlib import Path\n'
        'HOOKS = Path(__file__).resolve().parents[1] / "hooks"\n'
        'def guarded(conftest, hooks_root):\n'
        '    return (hooks_root / "shared" / "__init__.py").read_text()\n'
        'def test_real():\n'
        '    guarded(None, HOOKS)\n'
        'def test_rig(tmp_path):\n'
        '    guarded(None, tmp_path)\n',
        'from pathlib import Path\n'
        'HOOKS = Path(__file__).resolve().parents[1] / "hooks"\n'
        'def guarded(conftest, hooks_root):\n'
        '    return (hooks_root / "shared" / "__init__.py").read_text()\n'
        'def test_real():\n'
        '    guarded(conftest=None, hooks_root=HOOKS)\n',
    ], ids=["module-name", "inline", "local-joinpath", "os-path-join",
            "parameter-positional", "parameter-keyword"])
    def test_an_anchored_join_to_a_file_names_that_file(self, core, tmp_path, source):
        plugin = self._rig(tmp_path)
        _write(plugin / "tests" / "test_e.py", source)
        closure = core.import_closure(plugin, ["tests/test_e.py"])
        assert {"hooks/shared/__init__.py", "hooks/shared/eager.py"} <= closure

    @pytest.mark.parametrize("source", [
        'def read(tmp_path):\n'
        '    return (tmp_path / "hooks" / "shared" / "__init__.py").read_text()\n',
        'from pathlib import Path\n'
        'def guarded(hooks_root):\n'
        '    return (hooks_root / "shared" / "__init__.py").read_text()\n'
        'def test_rig(tmp_path):\n'
        '    guarded(tmp_path)\n',
        'from pathlib import Path\n'
        'BASE = Path("/somewhere/else")\n'
        'TEXT = (BASE / "hooks" / "shared" / "__init__.py").read_text()\n',
        'from pathlib import Path\n'
        'HOOKS = Path(__file__).resolve().parents[1] / "hooks"\n'
        'def guarded(conftest, hooks_root):\n'
        '    return (hooks_root / "shared" / "__init__.py").read_text()\n'
        'def test_wrong_slot():\n'
        '    guarded(HOOKS, None)\n',
    ], ids=["tmp-path", "unbound-parameter", "absolute-base", "anchor-in-other-slot"])
    def test_a_join_onto_a_base_that_is_not_anchored_names_nothing(
            self, core, tmp_path, source):
        plugin = self._rig(tmp_path)
        _write(plugin / "tests" / "test_f.py", source)
        closure = core.import_closure(plugin, ["tests/test_f.py"])
        assert "hooks/shared/__init__.py" not in closure, sorted(closure)

    # Names resolve per scope, as Python resolves them. Each row reads
    # hooks/shared/__init__.py through `base`, which in the scope of the read
    # is bound only in a way that names no anchored path, though `base` is
    # anchored outside that scope.
    _HOOKS = ('from pathlib import Path\n'
              'HOOKS = Path(__file__).resolve().parents[1] / "hooks"\n')
    _BASE = _HOOKS + 'base = HOOKS / "shared"\n'
    _READ = '    return (base / "__init__.py").read_text()\n'

    @pytest.mark.parametrize("source", [
        _HOOKS
        + 'def a():\n'
          '    base = HOOKS / "shared"\n'
          '    return base\n'
          'def b(tmp_path):\n'
          '    base = tmp_path\n'
        + _READ,
        _BASE + 'def b(tmp_path):\n    base = tmp_path\n' + _READ,
        _BASE + 'def b(cm):\n    with cm as base:\n        pass\n' + _READ,
        _BASE + 'def b():\n    try:\n        pass\n    except OSError as base:\n'
                '        pass\n' + _READ,
        _BASE + 'def b():\n    import base\n' + _READ,
        _BASE + 'def b():\n    del base\n' + _READ,
        _BASE + 'def b(tmp_path):\n    if (base := tmp_path):\n        pass\n' + _READ,
        _BASE + 'def b(value):\n    match value:\n        case base:\n            pass\n'
        + _READ,
        _BASE + 'def b(value):\n    match value:\n        case [*base]:\n            pass\n'
        + _READ,
        _BASE + 'def b(value):\n    match value:\n        case {**base}:\n'
                '            pass\n' + _READ,
        _BASE + 'def b():\n    def base():\n        pass\n' + _READ,
        _BASE + 'def b():\n    class base:\n        pass\n' + _READ,
        _BASE + 'def b():\n    type base = int\n' + _READ,
        _BASE + 'def b(pair):\n    base, _ = pair\n' + _READ,
        _BASE + 'def b(paths):\n    for base in paths:\n        pass\n' + _READ,
        _BASE + 'def b():\n    base: Path\n' + _READ,
        _BASE + 'def b():\n    base += "x"\n' + _READ,
        _BASE + 'READ = lambda base: (base / "__init__.py").read_text()\n',
        _BASE + 'def b(paths):\n'
                '    return [(base / "__init__.py").read_text() for base in paths]\n',
        _HOOKS
        + 'class Rig:\n'
          '    base = HOOKS / "shared"\n'
          '    def read(self):\n'
          '        return (base / "__init__.py").read_text()\n',
        _HOOKS
        + 'class Rig:\n'
          '    base = HOOKS / "shared"\n'
          '    FILES = [(base / "__init__.py") for _ in (1,)]\n',
        _BASE + 'class Rig:\n'
                '    base = None\n'
                '    TEXT = (base / "__init__.py").read_text()\n',
    ], ids=["other-functions-local", "unanchored-assignment", "with", "except",
            "import", "del", "walrus", "match-capture", "match-star", "match-rest",
            "nested-def", "nested-class", "type-alias", "unpacking", "loop-target",
            "bare-annotation", "other-augmented-operator", "lambda-parameter",
            "comprehension-target", "class-name-in-method",
            "class-name-in-comprehension", "class-read-after-rebinding"])
    def test_a_name_not_anchored_in_the_scope_of_its_read_names_nothing(
            self, core, tmp_path, source):
        plugin = self._rig(tmp_path)
        _write(plugin / "tests" / "test_h.py", source)
        closure = core.import_closure(plugin, ["tests/test_h.py"])
        assert "hooks/shared/__init__.py" not in closure, sorted(closure)

    # A name names every anchored path any of its bindings names, and a
    # parameter every path a call or default gives it, however many hops.
    @pytest.mark.parametrize("source", [
        _HOOKS
        + 'def outer():\n'
          '    base = HOOKS / "shared"\n'
          '    def inner():\n'
          '        return (base / "__init__.py").read_text()\n'
          '    return inner\n',
        _HOOKS
        + 'BASE = HOOKS / "shared"\n'
          'def outer(tmp_path):\n'
          '    BASE = tmp_path\n'
          '    def inner():\n'
          '        global BASE\n'
          '        return (BASE / "__init__.py").read_text()\n'
          '    return inner, BASE\n',
        _HOOKS
        + 'class Rig:\n'
          '    base = HOOKS / "shared"\n'
          '    TEXT = (base / "__init__.py").read_text()\n',
        _HOOKS
        + 'class Rig:\n'
          '    base = HOOKS / "shared"\n'
          '    FILES = [path for path in [base / "__init__.py"]]\n',
        _HOOKS
        + 'def b():\n'
          '    base = HOOKS / "other"\n'
          '    base = HOOKS / "shared"\n'
        + _READ,
        _HOOKS
        + 'def b(tmp_path):\n'
          '    base = HOOKS / "shared"\n'
          '    base = tmp_path\n'
        + _READ,
        _HOOKS
        + 'def b():\n'
          '    base = HOOKS\n'
          '    base /= "shared"\n'
        + _READ,
        _HOOKS
        + 'def b():\n'
          '    base = HOOKS\n'
          '    base = base / "shared"\n'
        + _READ,
        _HOOKS
        + 'def b():\n'
          '    if (base := HOOKS / "shared"):\n'
          '        pass\n'
        + _READ,
        _HOOKS
        + 'def b():\n'
          '    [(base := HOOKS / "shared") for _ in (1,)]\n'
        + _READ,
        _HOOKS
        + 'BASE = None\n'
          'def setup():\n'
          '    global BASE\n'
          '    BASE = HOOKS / "shared"\n'
          'TEXT = (BASE / "__init__.py").read_text()\n',
        _HOOKS
        + 'def outer():\n'
          '    base = None\n'
          '    def inner():\n'
          '        nonlocal base\n'
          '        base = HOOKS / "shared"\n'
          '    inner()\n'
        + _READ,
        _BASE + 'def b():\n    base.name = None\n' + _READ,
        _HOOKS
        + 'def guarded(hooks_root, tmp_path):\n'
          '    hooks_root = tmp_path\n'
          '    return (hooks_root / "shared" / "__init__.py").read_text()\n'
          'def test_real():\n'
          '    guarded(HOOKS, None)\n',
        _HOOKS
        + 'def guarded(hooks_root, conftest=None):\n'
          '    return (hooks_root / "shared" / "__init__.py").read_text()\n'
          'def test_real():\n'
          '    guarded(*(), HOOKS)\n',
        _HOOKS
        + 'def helper(base):\n'
          '    return (base / "shared" / "__init__.py").read_text()\n'
          'def read(root):\n'
          '    return helper(root)\n'
          'def test_real():\n'
          '    read(HOOKS)\n',
        _HOOKS
        + 'def read(root):\n'
          '    return (root / "shared" / "__init__.py").read_text()\n'
          'def read(root):\n'
          '    return None\n'
          'def test_real():\n'
          '    read(HOOKS)\n',
        _HOOKS
        + 'def read(root=HOOKS):\n'
          '    return (root / "shared" / "__init__.py").read_text()\n',
        _HOOKS
        + 'def read(*, root=HOOKS):\n'
          '    return (root / "shared" / "__init__.py").read_text()\n',
        _HOOKS
        + 'READ = lambda root: (root / "shared" / "__init__.py").read_text()\n'
          'READ(HOOKS)\n',
        _BASE + 'class Rig:\n'
                '    TEXT = (base / "__init__.py").read_text()\n'
                '    base = None\n',
        _BASE + 'class Rig:\n'
                '    base = base / "__init__.py"\n',
        _HOOKS + 'base = HOOKS\n'
                 'class Rig:\n'
                 '    base /= "shared"\n'
                 '    TEXT = (base / "__init__.py").read_text()\n',
    ], ids=["enclosing-functions-local", "global-read", "class-body-read",
            "class-comprehension-first-iterable", "conflicting-anchors",
            "anchored-then-unanchored", "augmented-join", "self-reference",
            "walrus", "comprehension-walrus", "global-assignment",
            "nonlocal-assignment", "attribute-target-binds-nothing",
            "rebound-parameter", "starred-argument", "two-hop-parameter",
            "redefined-function", "default-value", "keyword-default",
            "lambda-call", "class-read-before-rebinding", "class-first-binding-reads-it",
            "class-augmented-first-binding"])
    def test_a_name_anchored_in_the_scope_of_its_read_names_the_file(
            self, core, tmp_path, source):
        plugin = self._rig(tmp_path)
        _write(plugin / "tests" / "test_i.py", source)
        closure = core.import_closure(plugin, ["tests/test_i.py"])
        assert "hooks/shared/__init__.py" in closure, sorted(closure)

    def test_a_joined_path_must_name_an_existing_py_file(self, core, tmp_path):
        plugin = self._rig(tmp_path)
        _write(plugin / "hooks" / "data.json", "{}\n")
        _write(plugin / "tests" / "test_j.py",
               self._HOOKS
               + 'A = (HOOKS / "shared" / "not_there.py").read_text()\n'
                 'B = (HOOKS / "data.json").read_text()\n')
        closure = core.import_closure(plugin, ["tests/test_j.py"])
        assert closure == {"tests/test_j.py"}, sorted(closure)

    @pytest.mark.parametrize("module, read", [
        ("tests/test_conftest_import_guard.py", "hooks/shared/__init__.py"),
        ("tests/test_import_bar_cause_presence.py", "scripts/memory_repair/__init__.py"),
    ])
    def test_the_real_joined_reads_are_in_their_modules_closures(self, core, module, read):
        """The two real modules that read a package marker through an anchored
        join: one through a parameter its call binds to HOOKS, which only the
        join modelling reaches; one through a module-level PACKAGE_DIR, whose
        file its imports of the package also reach."""
        plugin = ci_contract.require_root("the real plugin tree") / "pact-plugin"
        assert read in core.import_closure(plugin, [module])

    def test_an_anchored_join_to_a_test_file_or_conftest_is_no_edge(self, core, tmp_path):
        plugin = self._rig(tmp_path)
        _write(plugin / "tests" / "test_g.py",
               'from pathlib import Path\n'
               'ROOT = Path(__file__).resolve().parents[1]\n'
               'A = (ROOT / "tests" / "helper.py").read_text()\n'
               'B = (ROOT / "conftest.py").read_text()\n')
        closure = core.import_closure(plugin, ["tests/test_g.py"])
        assert "tests/helper.py" not in closure and "conftest.py" not in closure
        assert "hooks/shared/unrelated.py" not in closure


class TestJoinPieces:
    """What an anchored join's appended piece can be. The directory,
    hooks/shared, is not an import root, so no whole-literal rule reaches
    these files: only the join resolver does. Each row is
    (source, the files it names, whether it records an unproven site)."""

    _HEAD = ('import os\n'
             'from pathlib import Path\n'
             'SHARED = Path(__file__).resolve().parents[1] / "hooks" / "shared"\n')
    _BOTH = ["hooks/shared/direct.py", "hooks/shared/eager.py"]

    def _join(self, core, tmp_path, body):
        plugin = tmp_path / "pact-plugin"
        _write(plugin / "hooks" / "shared" / "direct.py", "value = 1\n")
        _write(plugin / "hooks" / "shared" / "eager.py", "thing = 1\n")
        source = self._HEAD + body
        _write(plugin / "tests" / "test_j.py", source)
        files, sites = core._anchored_join_files(ast.parse(source), "tests/test_j.py", {},
                                                 plugin)
        return sorted(path.relative_to(plugin).as_posix() for path in files), sites

    @pytest.mark.parametrize("body,named", [
        ('for name in ("direct.py", "eager.py"):\n    (SHARED / name).read_text()\n',
         _BOTH),
        ('for name in ["direct.py", "eager.py"]:\n    SHARED.joinpath(name).read_text()\n',
         _BOTH),
        ('T = [os.path.join(SHARED, n) for n in ("direct.py", "eager.py")]\n', _BOTH),
        ('NAMES = ("direct.py", "eager.py")\n'
         'def test_x():\n    for name in NAMES:\n        (SHARED / name).read_text()\n',
         _BOTH),
        ('for folder, name in (("shared", "direct.py"),):\n'
         '    (SHARED.parent / folder / name).read_text()\n', ["hooks/shared/direct.py"]),
        ('NAME = "direct.py"\nT = (SHARED / NAME).read_text()\n',
         ["hooks/shared/direct.py"]),
        ('T = (SHARED / f"direct.py").read_text()\n', ["hooks/shared/direct.py"]),
        ('NAMES: tuple = ("direct.py",)\n'
         'for name in NAMES:\n    (SHARED / name).read_text()\n', ["hooks/shared/direct.py"]),
        ('class Rows:\n    NAMES = ("direct.py",)\n'
         '    FILES = [(SHARED / n).read_text() for n in NAMES]\n',
         ["hooks/shared/direct.py"]),
        ('T = os.path.join(SHARED, os.pardir, "shared", "direct.py")\n',
         ["hooks/shared/direct.py"]),
        ('T = os.path.join(SHARED, os.curdir, "direct.py")\n', ["hooks/shared/direct.py"]),
    ], ids=["loop-tuple", "loop-list-joinpath", "comprehension-os-path-join",
            "loop-over-module-constant", "loop-rows-unpacked",
            "module-constant-name", "f-string-without-placeholder",
            "loop-over-annotated-module-constant", "loop-over-class-body-constant",
            "os-pardir-piece", "os-curdir-piece"])
    def test_a_piece_bound_only_to_string_literals_names_its_files(
            self, core, tmp_path, body, named):
        assert self._join(core, tmp_path, body) == (named, [])

    @pytest.mark.parametrize("body", [
        'def pick():\n    return "direct.py"\nT = (SHARED / pick()).read_text()\n',
        'n = "direct"\nT = (SHARED / f"{n}.py").read_text()\n',
        'def read(name):\n    return (SHARED / name).read_text()\nread("direct.py")\n',
        'name = "direct.py"\ndef other(name):\n    return name\n'
        'T = (SHARED / name).read_text()\n',
        'def pick():\n    return "eager.py"\nname = "direct.py"\nname = pick()\n'
        'T = (SHARED / name).read_text()\n',
        'NAMES = ("direct.py",)\nNAMES = ("eager.py",)\n'
        'for name in NAMES:\n    (SHARED / name).read_text()\n',
        'PARTS = ("direct.py",)\nT = os.path.join(SHARED, *PARTS)\n',
        'T = (SHARED / "nested" / str(1)).read_text()\n',
    ], ids=["call-result", "f-string-with-placeholder", "parameter",
            "name-also-a-parameter", "name-also-assigned-a-call",
            "module-constant-bound-twice", "starred-pieces",
            "call-after-a-literal"])
    def test_a_piece_it_cannot_read_names_nothing_and_records_nothing(
            self, core, tmp_path, body):
        """The docstring's stated gap. Marking these joins unproven makes an
        exclusion broad whose closure loads a production module that loads
        hook files by a computed name, so a reach review stops clearing it."""
        assert self._join(core, tmp_path, body) == ([], [])

    @pytest.mark.parametrize("body,named,why", [
        ('T = Path(SHARED, "direct.py").read_text()\n', [], "Path() of an anchored path"),
        ('T = (SHARED / "eager.py").with_name("direct.py").read_text()\n',
         ["hooks/shared/eager.py"], "with_name() of an anchored path"),
        ('T = (SHARED / "direct.txt").with_suffix(".py").read_text()\n', [],
         "with_suffix() of an anchored path"),
        ('T = (SHARED / "direct.txt").with_stem("eager").read_text()\n', [],
         "with_stem() of an anchored path"),
        ('from pathlib import PurePath\nT = PurePath(SHARED, "direct.py")\n', [],
         "PurePath() of an anchored path"),
        ('import pathlib\nT = pathlib.PurePosixPath(SHARED, "direct.py")\n', [],
         "PurePosixPath() of an anchored path"),
        ('from pathlib import PosixPath\nT = PosixPath(SHARED, "direct.py")\n', [],
         "PosixPath() of an anchored path"),
    ], ids=["path-call-with-parts", "with-name", "with-suffix", "with-stem",
            "pure-path-call-with-parts", "module-pure-posix-path-call-with-parts",
            "posix-path-call-with-parts"])
    def test_a_path_rebuilt_from_an_anchored_one_records_an_unproven_site(
            self, core, tmp_path, body, named, why):
        """MUTANT: these calls are left as forms that name nothing. Each would
        read a file the resolver cannot name (or names the wrong one), so the
        module is unproven instead of silently under-selected."""
        files, sites = self._join(core, tmp_path, body)
        assert files == named
        assert len(sites) == 1 and why in sites[0], sites

    @pytest.mark.parametrize("body", [
        'T = Path(SHARED).read_text()\n',
        'T = Path("/elsewhere", "direct.py").with_name("x.py").read_text()\n',
        'def test_x(tmp_path):\n    (tmp_path / "a.txt").with_suffix(".py").read_text()\n',
    ], ids=["path-call-one-argument", "unanchored-path-call", "unanchored-with-suffix"])
    def test_a_rebuilt_path_that_is_not_anchored_records_nothing(self, core, tmp_path, body):
        assert self._join(core, tmp_path, body) == ([], [])

    @pytest.mark.parametrize("body,named", [
        ('NAMES = ("eager.py",)\ndef read(NAMES):\n'
         '    for name in NAMES:\n        (SHARED / name).read_text()\n'
         'read(("direct.py",))\n', ["hooks/shared/eager.py"]),
        ('NAMES = ("eager.py",)\nclass Rows:\n    NAMES = ("direct.py",)\n'
         '    FILES = [(SHARED / n).read_text() for n in NAMES]\n', []),
        ('class One:\n    NAMES = ("eager.py",)\nclass Two:\n    NAMES = ("direct.py",)\n'
         '    FILES = [(SHARED / n).read_text() for n in NAMES]\n', []),
    ], ids=["parameter-shadows-a-module-table", "class-table-shadows-a-module-table",
            "two-class-tables-of-one-name"])
    def test_a_piece_iterating_a_table_that_depends_on_scope_records_an_unproven_site(
            self, core, tmp_path, body, named):
        """MUTANT: the module-wide string reading is used as if it were right.
        The loop reads a table the scope picks (a parameter, or a class-body
        binding beside another one), so the module-wide reading names the
        wrong file or none, and the read is recorded unproven, never dropped."""
        files, sites = self._join(core, tmp_path, body)
        assert files == named
        assert len(sites) == 1 and "iterates a name whose table depends on scope" in sites[0], (
            sites)

    @pytest.mark.parametrize("body", [
        'NAMES = ("eager.py",)\ndef read(NAMES):\n    return NAMES\n'
        'for name in NAMES:\n    print(name)\n',
        'NAMES = ("eager.py",)\nclass Rows:\n    NAMES = ("direct.py",)\n'
        'T = (SHARED / "direct.py").read_text()\n',
    ], ids=["shadowed-table-not-joined", "join-of-a-literal-beside-a-shadowed-table"])
    def test_a_scope_dependent_table_no_join_reads_records_nothing(self, core, tmp_path, body):
        files, sites = self._join(core, tmp_path, body)
        assert sites == []

    @pytest.mark.parametrize("body,why", [
        ('def read(*roots):\n    return [(r / "direct.py") for r in roots]\nread(SHARED)\n',
         "anchored argument into *roots"),
        ('def read(first, *roots):\n    return roots\nread("x", SHARED)\n',
         "anchored argument into *roots"),
        ('def read(**kw):\n    return kw\nread(root=SHARED)\n',
         "anchored argument into **kw"),
    ], ids=["into-star-args", "past-the-named-slots", "into-star-star-kwargs"])
    def test_an_anchored_argument_into_a_catch_all_parameter_records_an_unproven_site(
            self, core, tmp_path, body, why):
        """MUTANT: the argument is dropped with no note. The def reads its
        catch-all parameter by index or key, which the resolver does not follow,
        so a file it joins there would go unseen."""
        files, sites = self._join(core, tmp_path, body)
        assert files == []
        assert len(sites) == 1 and why in sites[0], sites

    _READ_ONE = 'def read(root):\n    return (root / "direct.py").read_text()\n'
    _READ_ALL = 'def read(*roots):\n    return [(r / "direct.py").read_text() for r in roots]\n'

    @pytest.mark.parametrize("body,why", [
        (_READ_ALL + 'read(*[SHARED])\n', "unpacked by *"),
        (_READ_ONE + 'read(*(SHARED,))\n', "unpacked by *"),
        (_READ_ONE + 'ROOTS = (SHARED,)\nread(*ROOTS)\n', "unpacked by *"),
        (_READ_ONE + 'ROOTS: list = [str(SHARED)]\nread(*ROOTS)\n', "unpacked by *"),
        (_READ_ALL + 'def forward(roots):\n    return read(*roots)\nforward([SHARED])\n',
         "unpacked by *"),
        (_READ_ALL + 'def roots():\n    return [SHARED]\nread(*roots())\n', "unpacked by *"),
        (_READ_ONE + 'read(**{"root": SHARED})\n', "unpacked by **"),
        (_READ_ONE + 'KW = dict(root=SHARED)\nread(**KW)\n', "unpacked by **"),
        (_READ_ONE + 'read(*[f"{SHARED}"])\n', "unpacked by *"),
    ], ids=["list-display-into-star-args", "tuple-display-into-a-named-slot",
            "module-tuple-name", "annotated-list-of-str", "parameter-filled-with-a-list",
            "def-returning-a-list", "dict-display", "dict-call-name", "f-string"])
    def test_an_unpacked_argument_that_may_hold_an_anchor_records_an_unproven_site(
            self, core, tmp_path, body, why):
        """MUTANT: an unpacked argument is skipped with no note. The def then
        reads an anchored path the resolver never saw, so a joined file would
        go unseen while the module stays confined."""
        files, sites = self._join(core, tmp_path, body)
        assert files == []
        assert len(sites) == 1 and why in sites[0], sites

    # Each form that builds a container or hands one on, with the text it
    # unpacks (`*` into read(*roots), `**` into read(root)).
    _CONTAINER_FORMS = {
        "list-comprehension": "*[r for r in (SHARED,)]",
        "set-comprehension": "*{r for r in (SHARED,)}",
        "generator-expression": "*(r for r in (SHARED,))",
        "comprehension-element-joined": '*[SHARED / n for n in ("a",)]',
        "dict-comprehension-value": '**{k: SHARED for k in ("root",)}',
        "dict-comprehension-key": "*{r: 1 for r in (SHARED,)}",
        "dict-display-key": "*{SHARED: 1}",
        "copy": "*[SHARED].copy()",
        "keys": "*dict([(SHARED, 1)]).keys()",
        "values": "*dict(root=SHARED).values()",
        "items": "*dict(root=SHARED).items()",
        "get": '*dict(root=[SHARED]).get("root")',
        "pop": '*dict(root=[SHARED]).pop("root")',
        "iter": "*iter([SHARED])",
        "next": "*next(iter([[SHARED]]))",
        "filter": "*filter(None, [SHARED])",
        "zip": "*zip([SHARED])",
        "enumerate": "*enumerate([SHARED])",
        "chain": "*itertools.chain([SHARED])",
        "chain-from-iterable": "*itertools.chain.from_iterable([[SHARED]])",
        "fromkeys": "*dict.fromkeys([SHARED])",
        "deque": "*collections.deque([SHARED])",
        "ordered-dict": "**collections.OrderedDict(root=SHARED)",
        "chain-map": '**collections.ChainMap({"root": SHARED})',
    }
    # Each method that puts its arguments into the container it is called on.
    _MUTATIONS = {
        "append": "ROOTS = []\nROOTS.append(SHARED)\n",
        "extend": "ROOTS = []\nROOTS.extend([SHARED])\n",
        "insert": "ROOTS = []\nROOTS.insert(0, SHARED)\n",
        "add": "ROOTS = set()\nROOTS.add(SHARED)\n",
        "update": "ROOTS = set()\nROOTS.update([SHARED])\n",
        "setdefault": "ROOTS = {}\nROOTS.setdefault(SHARED, 1)\n",
        "appendleft": "ROOTS = collections.deque()\nROOTS.appendleft(SHARED)\n",
        "extendleft": "ROOTS = collections.deque()\nROOTS.extendleft([SHARED])\n",
        "through-a-subscript": ('ROOTS = {"a": []}\nROOTS["a"].append(SHARED)\n'
                                'ROOTS = ROOTS["a"]\n'),
    }

    @pytest.mark.parametrize("form", list(_CONTAINER_FORMS), ids=list(_CONTAINER_FORMS))
    def test_a_container_built_or_handed_on_with_an_anchor_records_an_unproven_site(
            self, core, tmp_path, form):
        """MUTANT: the form is not read as holding what it builds from, so its
        unpack records nothing and a joined file goes unseen."""
        unpacked = self._CONTAINER_FORMS[form]
        reader = self._READ_ONE if unpacked.startswith("**") else self._READ_ALL
        body = "import collections\nimport itertools\n" + reader + f"read({unpacked})\n"
        files, sites = self._join(core, tmp_path, body)
        assert files == []
        why = "unpacked by **" if unpacked.startswith("**") else "unpacked by *"
        assert len(sites) == 1 and why in sites[0], sites

    @pytest.mark.parametrize("form", list(_MUTATIONS), ids=list(_MUTATIONS))
    def test_a_container_filled_by_a_method_records_an_unproven_site(
            self, core, tmp_path, form):
        """MUTANT: the method call is not read as binding its receiver to its
        arguments, so the filled container unpacks with no note."""
        body = ("import collections\n" + self._READ_ALL + self._MUTATIONS[form]
                + "read(*ROOTS)\n")
        files, sites = self._join(core, tmp_path, body)
        assert files == []
        assert len(sites) == 1 and "unpacked by *" in sites[0], sites

    @pytest.mark.parametrize("unpacked", [
        "*[*(SHARED,)]", "*([] + [SHARED])", "*([SHARED] * 2)", "*([] or [SHARED])",
        "*(x := [SHARED])", "*([SHARED] if x else [])",
    ], ids=["starred-item", "concatenation", "repetition", "boolean-operator", "walrus",
            "conditional"])
    def test_an_operator_over_a_container_with_an_anchor_records_an_unproven_site(
            self, core, tmp_path, unpacked):
        """These forms were counted before comprehensions were; the rows keep
        each one counted. MUTANT: drop the operand branch and they record
        nothing."""
        body = "x = 1\n" + self._READ_ALL + f"read({unpacked})\n"
        files, sites = self._join(core, tmp_path, body)
        assert files == []
        assert len(sites) == 1 and "unpacked by *" in sites[0], sites

    @pytest.mark.parametrize("body", [
        _READ_ALL + 'read(*["/elsewhere"])\n',
        _READ_ONE + 'ARGS = ("/elsewhere",)\nread(*ARGS)\n',
        _READ_ONE + 'read(**{"root": "/elsewhere"})\n',
        'print(*[SHARED])\n',
        _READ_ONE + 'TEXT = (SHARED / "direct.py").read_text()\nread(*[TEXT])\n',
        _READ_ALL + 'read(*[1 for r in (SHARED,)])\n',
        _READ_ALL + 'read(*map(str, [SHARED]))\n',
        'import sys\n' + _READ_ALL + 'sys.path.append(str(SHARED))\nread(*sys.path)\n',
    ], ids=["display-without-an-anchor", "name-without-an-anchor",
            "dict-without-an-anchor", "into-a-function-from-elsewhere",
            "a-file-read-result", "comprehension-whose-element-holds-none",
            "map-is-left-out", "a-container-of-an-imported-module"])
    def test_an_unpacked_argument_that_holds_no_anchor_records_nothing(
            self, core, tmp_path, body):
        files, sites = self._join(core, tmp_path, body)
        assert not any("unpacked" in site for site in sites), sites

    @pytest.mark.parametrize("body,named", [
        ('def read(root, *rest):\n    return (root / "direct.py").read_text()\n'
         'read(SHARED)\n', ["hooks/shared/direct.py"]),
        ('def read(*roots):\n    return roots\nread("x")\n', []),
        ('def read(**kw):\n    return kw\nread(root="x")\n', []),
    ], ids=["anchored-into-a-named-slot", "unanchored-into-star-args",
            "unanchored-into-star-star-kwargs"])
    def test_a_catch_all_parameter_without_an_anchored_argument_records_nothing(
            self, core, tmp_path, body, named):
        assert self._join(core, tmp_path, body) == (named, [])

    def test_string_names_outside_an_anchored_expression_do_not_count_as_readings(
            self, core, tmp_path):
        """9 x 9 string readings exceed the readings limit only if counted."""
        nine = ", ".join(f'"{letter}"' for letter in "abcdefghi")
        body = (f"for a in ({nine}):\n    for b in ({nine}):\n"
                '        T = "-".join([a, b])\n')
        assert 9 * 9 > core._JOIN_READINGS
        assert self._join(core, tmp_path, body) == ([], [])

    def test_a_piece_on_a_base_it_cannot_anchor_names_nothing_and_records_nothing(
            self, core, tmp_path):
        body = ('def test_x(tmp_path):\n    for name in ("direct.py",):\n'
                '        (tmp_path / name).read_text()\n')
        assert self._join(core, tmp_path, body) == ([], [])


def _over_the_join_limits(core, kind, over=True):
    """A module that reaches one of the join resolver's limits (or, with
    over=False, stops one short of it), and the unproven site it records."""
    head = ('from pathlib import Path\n'
            'HOOKS = Path(__file__).resolve().parents[1] / "hooks"\n')
    if kind in ("readings", "readings-no-py"):
        calls = core._JOIN_READINGS + (1 if over else 0)
        leaf = "x.py" if kind == "readings" else "x.json"
        return (head + f'def read(root):\n    return root / "{leaf}"\n'
                + "".join(f'read(HOOKS / "d{n}")\n' for n in range(calls)),
                "join readings over")
    if kind == "passes":
        # Each hop takes one pass; the last pass must see no change.
        hops = core._JOIN_PASSES - (1 if over else 2)
        body = "".join(f"def f{n}(p):\n    return f{n + 1}(p)\n" for n in range(hops))
        return (head + body + f'def f{hops}(p):\n    return p / "x.py"\n'
                'f0(HOOKS)\n', "join parameters not settled")
    tail = '    c = a / "x"\n' if over else '    c = HOOKS\n'
    return (head + 'def b():\n    a = HOOKS\n' + tail + '    a = c\n'
            '    return a / "y.py"\n', "join bindings not settled")


class TestJoinLimits:
    """A module whose joined-path reads reach the resolver's limits is
    unproven, so every exclusion that loads it comes back on any change."""

    @pytest.mark.parametrize("kind", ["readings", "readings-no-py", "passes", "bindings"])
    def test_a_module_at_a_limit_records_an_unproven_site(self, core, tmp_path, kind):
        source, why = _over_the_join_limits(core, kind)
        sites = _classify(core, tmp_path, source)
        assert any(why in site for site in sites), sites

    @pytest.mark.parametrize("kind", ["readings", "readings-no-py", "passes", "bindings"])
    def test_a_module_short_of_a_limit_records_none(self, core, tmp_path, kind):
        source, why = _over_the_join_limits(core, kind, over=False)
        sites = _classify(core, tmp_path, source)
        assert not any(why in site for site in sites), sites

    def test_the_last_hop_short_of_the_pass_limit_still_names_its_file(
            self, core, tmp_path):
        source, _ = _over_the_join_limits(core, "passes", over=False)
        sites = _classify(core, tmp_path, source,
                          extra={"hooks/x.py": "VALUE = 1\n"})
        closure = core.import_closure(tmp_path / "repo" / "pact-plugin",
                                      ["tests/test_probe.py"])
        assert "hooks/x.py" in closure and not sites, (sorted(closure), sites)

    def _select(self, core, tmp_path, source):
        repo, plugin, _ = _git_rig(tmp_path)
        _write(plugin / "hooks" / "unrelated.py", "VALUE = 1\n")
        (plugin / "tests" / "test_slow.py").write_text(source, encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "rig")
        base = _git(repo, "rev-parse", "HEAD")
        (plugin / "hooks" / "unrelated.py").write_text("VALUE = 2\n", encoding="utf-8")
        _git(repo, "commit", "-q", "-am", "change")
        manifest = _facts_manifest(core)
        changed = ["pact-plugin/hooks/unrelated.py"]
        facts = core.gather_facts(repo, manifest, changed, base)
        return core.select(core.discover(repo), manifest, changed, "ok", facts)

    @pytest.mark.parametrize("kind", ["readings", "passes", "bindings"])
    def test_an_exclusion_at_a_limit_comes_back_on_an_unrelated_change(
            self, core, tmp_path, kind):
        source, _ = _over_the_join_limits(core, kind)
        result = self._select(core, tmp_path, source)
        assert _reasons(result) == [("tests/test_slow.py", "unproven_reach")]

    @pytest.mark.parametrize("kind", ["readings", "passes", "bindings"])
    def test_an_exclusion_short_of_a_limit_stays_out(self, core, tmp_path, kind):
        source, _ = _over_the_join_limits(core, kind, over=False)
        result = self._select(core, tmp_path, source)
        assert result.added_back == (), _reasons(result)


class TestDeletedJoinedPath:
    """A file an excluded test reads only through an anchored join, in a
    directory no import root or whole literal reaches, re-selects the test
    when the change edits it and when it deletes it."""

    _READER = ('from pathlib import Path\n'
               'SHARED = Path(__file__).resolve().parents[1] / "hooks" / "shared"\n'
               'def test_reads():\n'
               '    assert (SHARED / "joined_only.py").read_text()\n')

    def _select(self, core, tmp_path, delete):
        repo, plugin, _ = _git_rig(tmp_path)
        target = plugin / "hooks" / "shared" / "joined_only.py"
        _write(target, "VALUE = 1\n")
        (plugin / "tests" / "test_slow.py").write_text(self._READER, encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "rig")
        base = _git(repo, "rev-parse", "HEAD")
        if delete:
            target.unlink()
        else:
            target.write_text("VALUE = 2\n", encoding="utf-8")
        _git(repo, "commit", "-q", "-am", "change")
        manifest = _facts_manifest(core)
        changed = ["pact-plugin/hooks/shared/joined_only.py"]
        facts = core.gather_facts(repo, manifest, changed, base)
        return core.select(core.discover(repo), manifest, changed, "ok", facts)

    @pytest.mark.parametrize("delete", [False, True], ids=["edited", "deleted"])
    def test_a_change_to_a_joined_path_reselects_its_reader(self, core, tmp_path, delete):
        """MUTANT: a joined path that is no file in the head tree is dropped.
        The deleted row then leaves the test out, and the full suite fails it
        with FileNotFoundError."""
        result = self._select(core, tmp_path, delete)
        assert ("tests/test_slow.py", "closure") in _reasons(result), _reasons(result)


class TestScanIndex:
    """What one module contributes to its exclusions' views."""

    def _scan(self, core, tmp_path, rel, source):
        plugin = tmp_path / "pact-plugin"
        _write(plugin / rel, source)
        (plugin / "hooks").mkdir(parents=True, exist_ok=True)
        return core.ScanIndex(plugin).scan(rel)

    def test_docstrings_and_prose_are_not_literals(self, core, tmp_path):
        scan = self._scan(core, tmp_path, "tests/test_a.py",
                          '"""agents/only_in_a_docstring.md"""\n'
                          'MESSAGE = "see commands/x.md for details"\n'
                          'TARGET = "commands/x.md"\n')
        assert scan.literals == frozenset({"commands/x.md"})

    def test_only_path_positions_are_path_literals(self, core, tmp_path):
        scan = self._scan(core, tmp_path, "hooks/m.py",
                          'from pathlib import Path\n'
                          'KINDS = {"commands": 1}\n'
                          'def f(root):\n'
                          '    return (Path(root) / "agents").glob("*.md")\n')
        assert "agents" in scan.path_literals
        assert "commands" not in scan.path_literals

    def test_a_file_anchored_scan_is_a_scanner_of_its_directory(
            self, core, tmp_path):
        scan = self._scan(core, tmp_path, "tests/test_b.py",
                          'from pathlib import Path\n'
                          'HERE = Path(__file__).resolve().parent\n'
                          'def test_x():\n'
                          '    return sorted(HERE.rglob("*.md"))\n')
        assert scan.scanner_roots == frozenset({"tests"})

    def test_a_parents_anchor_scans_from_that_depth(self, core, tmp_path):
        scan = self._scan(core, tmp_path, "tests/test_c.py",
                          'from pathlib import Path\n'
                          'ROOT = Path(__file__).resolve().parents[1]\n'
                          'def test_x():\n'
                          '    return sorted(ROOT.rglob("*.py"))\n')
        assert scan.scanner_roots == frozenset({"."})

    @pytest.mark.parametrize("anchor,expected", [
        # One resolver, every spelling. From tests/, one level up is the
        # module's directory and two levels up is the plugin root.
        ("Path(__file__).parent", "tests"),
        ("Path(__file__).resolve().parents[0]", "tests"),
        ("os.path.dirname(__file__)", "tests"),
        ("Path(__file__).parent.parent", "."),
        ("Path(__file__).resolve().parents[1]", "."),
        ("os.path.dirname(os.path.dirname(__file__))", "."),
        # Depths that cannot be resolved, or that climb above the plugin,
        # are the plugin root, never the module's own directory.
        ("Path(__file__).parents[DEPTH]", "."),
        ("Path(__file__).parents[4]", "."),
        ("locate(__file__)", "."),
        ("Path(other_module.__file__).parent", "."),
        # A literal joined after the anchor narrows it.
        ("Path(__file__).parent / 'fixtures'", "tests/fixtures"),
        ("Path(__file__).parent.joinpath('fixtures', 'corpus')",
         "tests/fixtures/corpus"),
    ])
    def test_every_anchor_spelling_resolves_the_same_way(
            self, core, tmp_path, anchor, expected):
        scan = self._scan(core, tmp_path, "tests/test_depth.py",
                          'import os\nfrom pathlib import Path\n'
                          'import other_module\nDEPTH = 1\n'
                          'def locate(path):\n    return Path(path)\n'
                          f'ROOT = {anchor}\n'
                          'def test_x():\n'
                          '    return sorted(Path(ROOT).rglob("*"))\n')
        assert scan.scanner_roots == frozenset({expected})

    @pytest.mark.parametrize("anchor", [
        "Path(__file__).parents[DEPTH]",        # a variable depth
        "Path(__file__).parents[6]",            # above the plugin
        "locate(__file__)",                     # a helper call
    ])
    def test_an_unresolved_anchor_is_not_narrowed_by_literals(
            self, core, tmp_path, anchor):
        """With no resolvable start, a 'hooks' literal in the scope cannot be
        placed under it, so the root is the whole plugin."""
        (tmp_path / "pact-plugin" / "hooks").mkdir(parents=True)
        scan = self._scan(core, tmp_path, "tests/test_unresolved.py",
                          'from pathlib import Path\nDEPTH = 1\n'
                          'def locate(path):\n    return Path(path)\n'
                          f'BASE = {anchor}\n'
                          'def test_x():\n'
                          '    for top in ("hooks",):\n'
                          '        list((BASE / top).rglob("*.py"))\n')
        assert scan.scanner_roots == frozenset({"."})

    def test_a_resolved_anchor_is_still_narrowed_by_literals(
            self, core, tmp_path):
        """Control: from a resolved plugin-root anchor, 'hooks' narrows."""
        (tmp_path / "pact-plugin" / "hooks").mkdir(parents=True)
        scan = self._scan(core, tmp_path, "tests/test_resolved.py",
                          'from pathlib import Path\n'
                          'BASE = Path(__file__).parents[1]\n'
                          'def test_x():\n'
                          '    for top in ("hooks",):\n'
                          '        list((BASE / top).rglob("*.py"))\n')
        assert scan.scanner_roots == frozenset({"hooks"})

    def test_an_anchored_scope_that_scans_no_checkout_path_is_no_scanner(
            self, core, tmp_path):
        """ast.walk and a tmp_path listing next to a __file__ read."""
        scan = self._scan(core, tmp_path, "tests/test_reads_itself.py",
                          'import ast\nfrom pathlib import Path\n'
                          'def test_x(tmp_path):\n'
                          '    tree = ast.parse(Path(__file__).read_text())\n'
                          '    list(ast.walk(tree))\n'
                          '    list(tmp_path.iterdir())\n')
        assert scan.scanner_roots is None

    def test_scope_literals_naming_directories_are_the_roots(
            self, core, tmp_path):
        """Only the scanning function's literals and the constants it uses;
        a directory word elsewhere in the module is not a root."""
        (tmp_path / "pact-plugin" / "skills").mkdir(parents=True)
        (tmp_path / "pact-plugin" / "agents").mkdir(parents=True)
        (tmp_path / "pact-plugin" / "__pycache__").mkdir(parents=True)
        scan = self._scan(core, tmp_path, "tests/test_d.py",
                          'from pathlib import Path\n'
                          'PLUGIN = Path(__file__).parents[1]\n'
                          'TOPS = ("hooks", "skills", "__pycache__")\n'
                          'OTHER = "agents"\n'
                          'def test_x():\n'
                          '    for top in TOPS:\n'
                          '        list((PLUGIN / top).rglob("*.py"))\n')
        assert scan.scanner_roots == frozenset({"hooks", "skills"})

    def test_a_tracked_glob_receiver_keeps_the_loop_literals(
            self, core, tmp_path):
        """The tracked-enumeration call shape: its first argument is the
        receiver, so a census passing PLUGIN / top keeps per-top roots."""
        (tmp_path / "pact-plugin" / "hooks").mkdir(parents=True)
        (tmp_path / "pact-plugin" / "skills").mkdir(parents=True)
        scan = self._scan(core, tmp_path, "tests/test_f.py",
                          'from pathlib import Path\n'
                          'PLUGIN = Path(__file__).parents[1]\n'
                          'TOPS = ("hooks", "skills")\n'
                          'def test_x():\n'
                          '    for top in TOPS:\n'
                          '        list(_tracked_glob(PLUGIN / top, "**/*.py",\n'
                          '                           allow_empty=True))\n')
        assert scan.scanner_roots == frozenset({"hooks", "skills"})

    def test_an_unrelated_loop_adds_no_roots(self, core, tmp_path):
        """Over-expansion arm: a non-literal loop and a name reused outside
        the loop neither widen nor invent roots for the tracked scan."""
        (tmp_path / "pact-plugin" / "hooks").mkdir(parents=True)
        (tmp_path / "pact-plugin" / "skills").mkdir(parents=True)
        narrowed = ('from pathlib import Path\n'
                    'PLUGIN = Path(__file__).parents[1]\n'
                    'TOPS = ("hooks", "skills")\n'
                    'def test_x():\n'
                    '    for top in TOPS:\n'
                    '        list(_tracked_glob(PLUGIN / top, "**/*.py"))\n')
        control = self._scan(core, tmp_path, "tests/test_g.py", narrowed)
        unrelated = self._scan(core, tmp_path, "tests/test_h.py", narrowed
                               + 'def g(rows):\n'
                               '    for row in rows:\n'
                               '        print(row)\n'
                               '    top = rows[0]\n'
                               '    print(top)\n')
        assert control.scanner_roots == frozenset({"hooks", "skills"})
        assert unrelated.scanner_roots == control.scanner_roots

    def test_a_shared_tracked_alias_is_a_scan(self, core, tmp_path):
        """The in-tree alias spelling imports the helper as `_shared_tracked_*`.

        Before this arm the predicate matched only `_tracked_*`, so these
        modules were invisible as scanners — the same narrowing the fixture
        conversion introduced, one spelling over.
        """
        scan = self._scan(core, tmp_path, "tests/test_s.py",
                          'from pathlib import Path\n'
                          'from fixtures.tracked_files import tracked_glob as '
                          '_shared_tracked_glob\n'
                          'PLUGIN = Path(__file__).parents[1]\n'
                          'def test_x():\n'
                          '    return list(_shared_tracked_glob(PLUGIN, "**/*.py"))\n')
        assert scan.scans is True
        assert scan.scanner_roots == frozenset({"."})

    def test_a_local_wrapper_with_a_free_name_is_a_scan_at_its_call(
            self, core, tmp_path):
        """A wrapper that takes the directory as a parameter cannot be anchored
        in its own body; the CALL SITE carries the root. Its name need not follow
        any convention, so the call graph is what recognises it."""
        scan = self._scan(core, tmp_path, "tests/test_w.py",
                          'from pathlib import Path\n'
                          'PLUGIN = Path(__file__).parents[1]\n'
                          'def _shipped_shell_scripts(plugin):\n'
                          '    return list(_tracked_glob(plugin, "**/*.sh"))\n'
                          'def test_x():\n'
                          '    return _shipped_shell_scripts(PLUGIN)\n')
        assert scan.scans is True
        assert scan.scanner_roots == frozenset({"."})

    def test_a_wrapper_that_scans_nothing_adds_no_roots(self, core, tmp_path):
        """The control: the call graph must not turn every local function into
        a scanner, or every exclusion would be added back on every change."""
        scan = self._scan(core, tmp_path, "tests/test_u.py",
                          'from pathlib import Path\n'
                          'PLUGIN = Path(__file__).parents[1]\n'
                          'def _value(value):\n'
                          '    return value\n'
                          'def test_x():\n'
                          '    return _value(PLUGIN)\n')
        assert scan.scans is False
        assert scan.scanner_roots is None

    def test_a_shadowed_same_named_wrapper_still_scans(self, core, tmp_path):
        """Two defs share a name and only one reaches a scan: the name is a
        wrapper anyway. Keying the call graph by name alone let the surviving
        def hide the other's scan call site -- the root was dropped and the
        exclusion silently narrowed, the one direction this module forbids."""
        (tmp_path / "pact-plugin" / "hooks").mkdir(parents=True)
        shadowed = ('from pathlib import Path\n'
                    'PLUGIN = Path(__file__).parents[1]\n'
                    'def _populate(p):\n'
                    '    return list(p.rglob("*.py"))\n'
                    'def _populate(v):\n'
                    '    return v\n'
                    'def test_x():\n'
                    '    return _populate(PLUGIN / "hooks")\n')
        scan = self._scan(core, tmp_path, "tests/test_r.py", shadowed)
        assert scan.scans is True
        assert scan.scanner_roots == frozenset({"hooks"})
        # The same-named pair across two classes: the scanning method must
        # still make the NAME a wrapper, whichever def the walk sees last.
        class_pair = ('class Census:\n'
                      '    def _populate(self, p):\n'
                      '        return list(p.rglob("*.py"))\n'
                      'class Other:\n'
                      '    def _populate(self, value):\n'
                      '        return value\n')
        assert "_populate" in core._scan_wrapper_names(ast.parse(class_pair))

    def test_a_tmp_path_scan_is_not_a_scanner(self, core, tmp_path):
        scan = self._scan(core, tmp_path, "tests/test_e.py",
                          'def test_x(tmp_path):\n'
                          '    list((tmp_path / "hooks").rglob("*"))\n')
        assert scan.scanner_roots is None

    def test_a_seeded_scanner_exclusion_is_added_back(self, core, tmp_path):
        """End to end: detection, view and select() on a rig."""
        plugin = tmp_path / "pact-plugin"
        _write(plugin / "tests" / "docs" / "test_reads_docs.py",
               'from pathlib import Path\n'
               'def test_x():\n'
               '    assert list(Path(__file__).parent.glob("*.md")) is not None\n')
        _write(plugin / "tests" / "docs" / "x.md", "notes\n")
        manifest = _manifest(core, exclusion_paths=(
            "tests/docs/test_reads_docs.py",), seams={
            "tests/docs/test_reads_docs.py": ()})
        index = core.ScanIndex(plugin)
        facts = core.ChangeFacts(
            views={"tests/docs/test_reads_docs.py": index.view(
                "tests/docs/test_reads_docs.py")},
            value_inert=frozenset(), conftest_verdicts={},
            conftest_imported=frozenset())
        discovered = frozenset({"tests/docs/test_reads_docs.py"})
        hit = core.select(discovered, manifest,
                          ["pact-plugin/tests/docs/x.md"], "ok", facts)
        miss = core.select(discovered, manifest,
                           ["pact-plugin/hooks/x.md"], "ok", facts)
        assert _reasons(hit) == [
            ("tests/docs/test_reads_docs.py", "scanned_tree")]
        assert miss.added_back == ()

    def test_shipped_code_literals_are_not_repo_reads(self, core, tmp_path):
        """'.github/x.yml' in a hook names the consumer's project."""
        repo = tmp_path / "repo"
        _write(repo / ".github" / "x.yml", "on: push\n")
        plugin = repo / "pact-plugin"
        _write(plugin / "hooks" / "reader.py", 'PATH = ".github/x.yml"\n')
        assert core.ScanIndex(plugin).scan("hooks/reader.py").repo_reach == ()

    def test_computed_imports_and_fixtures_are_recorded(self, core, tmp_path):
        scan = self._scan(core, tmp_path, "tests/test_g.py",
                          'import importlib\n'
                          'NAMES = (("a", "b"),)\n'
                          'def test_x(request, name):\n'
                          '    for left, right in NAMES:\n'
                          '        __import__(right)\n'
                          '    importlib.import_module(name)\n'
                          '    request.getfixturevalue(name)\n'
                          '    request.getfixturevalue("tmp_path")\n')
        assert scan.dynamic_imports == ("test_g.py:6:import_module",)
        assert scan.dynamic_fixtures == ("test_g.py:7",)


def _git_rig(tmp_path):
    repo = tmp_path / "factsrig"
    plugin = repo / "pact-plugin"
    _write(plugin / ".claude-plugin" / "plugin.json",
           '{"name": "pact", "version": "1.0.0"}\n')
    _write(plugin / "tests" / "conftest.py",
           "import pytest\n\n@pytest.fixture\ndef seeded(tmp_path):\n"
           "    return tmp_path\n")
    _write(plugin / "tests" / "test_slow.py",
           "def test_ok(seeded):\n    assert seeded\n")
    _git(repo.parent, "init", "-q", str(repo))
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    return repo, plugin, _git(repo, "rev-parse", "HEAD")


def _facts_manifest(core):
    return core.Manifest(
        path_base="plugin_root", selection_machinery=SELECTION_MACHINERY,
        guard_files=GUARD_FILES,
        exclusions=(core.Exclusion("tests/test_slow.py", 1.0, 1, "rig", ()),),
        value_inert_keys=(("pact-plugin/.claude-plugin/plugin.json",
                           ("version",)),))


class TestGatherFacts:
    """The content-dependent inputs come from the merge base and HEAD."""

    PLUGIN_JSON = "pact-plugin/.claude-plugin/plugin.json"

    def _commit(self, repo, rel, text):
        (repo / rel).write_text(text, encoding="utf-8")
        _git(repo, "commit", "-q", "-am", "change")

    def test_a_version_bump_is_value_inert(self, core, tmp_path):
        repo, _, base = _git_rig(tmp_path)
        self._commit(repo, self.PLUGIN_JSON,
                     '{\n  "name": "pact",\n  "version": "1.0.1"\n}\n')
        facts = core.gather_facts(repo, _facts_manifest(core),
                                  [self.PLUGIN_JSON], base)
        assert facts.value_inert == frozenset({self.PLUGIN_JSON})

    def test_a_bump_with_another_key_is_not(self, core, tmp_path):
        repo, _, base = _git_rig(tmp_path)
        self._commit(repo, self.PLUGIN_JSON,
                     '{"name": "other", "version": "1.0.1"}\n')
        facts = core.gather_facts(repo, _facts_manifest(core),
                                  [self.PLUGIN_JSON], base)
        assert facts.value_inert == frozenset()

    def test_without_a_base_nothing_is_value_inert(self, core, tmp_path):
        repo, _, _ = _git_rig(tmp_path)
        self._commit(repo, self.PLUGIN_JSON,
                     '{"name": "pact", "version": "1.0.1"}\n')
        facts = core.gather_facts(repo, _facts_manifest(core),
                                  [self.PLUGIN_JSON], None)
        assert facts.value_inert == frozenset()

    def test_a_changed_fixture_adds_back_its_user(self, core, tmp_path):
        repo, _, base = _git_rig(tmp_path)
        self._commit(repo, "pact-plugin/tests/conftest.py",
                     "import pytest\n\n@pytest.fixture\ndef seeded(tmp_path):\n"
                     "    return tmp_path / 'x'\n")
        changed = ["pact-plugin/tests/conftest.py"]
        manifest = _facts_manifest(core)
        facts = core.gather_facts(repo, manifest, changed, base)
        assert facts.conftest_verdicts["tests/conftest.py"].names == frozenset(
            {"seeded"})
        discovered = core.discover(repo)
        result = core.select(discovered, manifest, changed, "ok", facts)
        assert _reasons(result) == [("tests/test_slow.py", "fixture_name")]

    def test_a_changed_hook_selects_all(self, core, tmp_path):
        repo, _, base = _git_rig(tmp_path)
        path = repo / "pact-plugin" / "tests" / "conftest.py"
        path.write_text(path.read_text(encoding="utf-8")
                        + "\ndef pytest_configure(config):\n    pass\n",
                        encoding="utf-8")
        _git(repo, "commit", "-q", "-am", "hook")
        changed = ["pact-plugin/tests/conftest.py"]
        manifest = _facts_manifest(core)
        facts = core.gather_facts(repo, manifest, changed, base)
        result = core.select(core.discover(repo), manifest, changed, "ok",
                             facts)
        assert result.select_all_reason == (
            "conftest:tests/conftest.py:hook:pytest_configure")


class TestRunnerArtifactDestinations:
    """The runner writes only where its flags say, never to an ambient
    location such as $GITHUB_WORKSPACE."""

    def _runner(self):
        root = ci_contract.require_root("the fast-suite runner")
        return root / "scripts" / "run_fast_suite.py"

    def _env(self, workspace):
        # No PYTEST_* name from the shell that runs the suite reaches the runner
        # or the pytest it starts.
        env = env_without_pytest_vars()
        env.pop(OWNER_ENV, None)
        env["GITHUB_WORKSPACE"] = str(workspace)
        return env

    @pytest.mark.parametrize("mode", [[], ["--collect-only"]])
    def test_a_missing_destination_flag_fails_and_writes_nothing(
            self, tmp_path, mode):
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        proc = subprocess.run(
            [CHILD_PYTHON, str(self._runner()), *mode,
             "--base-sha", "0" * 40],
            capture_output=True, text=True, timeout=120,
            env=self._env(workspace), cwd=str(tmp_path))
        assert proc.returncode == 2, proc.stdout + proc.stderr
        required = [line for line in proc.stderr.splitlines()
                    if "the following arguments are required" in line]
        assert required, proc.stderr
        assert "--summary" in required[0] and "--canary" in required[0]
        assert list(workspace.iterdir()) == []

    @pytest.mark.parametrize("outside_manifest", [False, True], ids=["inside", "outside"])
    def test_the_canary_goes_to_its_flag_not_the_workspace(
            self, core, tmp_path, outside_manifest):
        root, plugin, document = _build_rig(tmp_path)
        manifest_path = _write_manifest(root, document)
        if outside_manifest:
            outside = tmp_path / "outside-manifest.json"
            outside.write_bytes(manifest_path.read_bytes())
            manifest_path = outside
        _git(root, "init", "-q")
        _git(root, "config", "user.email", "test@example.com")
        _git(root, "config", "user.name", "Test")
        _git(root, "add", "-A")
        _git(root, "commit", "-q", "-m", "rig")
        base = _git(root, "rev-parse", "HEAD")
        discovered = sorted(core.discover(root))
        # A stand-in pytest in the runner's working directory.
        (plugin / "pytest.py").write_text(
            "\n".join(f'print("{rel}::test_ok")' for rel in discovered)
            + f'\nprint("{len(discovered)} tests collected in 0.01s")\n',
            encoding="utf-8")
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        out = tmp_path / "out"
        out.mkdir()
        proc = subprocess.run(
            [CHILD_PYTHON, str(self._runner()), "--collect-only",
             "--base-sha", base, "--repo-root", str(root),
             "--manifest", str(manifest_path),
             "--summary", str(out / "summary.json"),
             "--canary", str(out / "canary.json")],
            capture_output=True, text=True, timeout=120,
            env=self._env(workspace), cwd=str(plugin))
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert (out / "canary.json").is_file()
        artifact = json.loads((out / "canary.json").read_text(encoding="utf-8"))
        expected_path = (str(manifest_path) if outside_manifest
                         else "scripts/fast_suite_exclusions.json")
        assert artifact["manifest"]["path"] == expected_path
        assert not (out / "summary.json").exists()
        assert list(workspace.iterdir()) == []



# ---------------------------------------------------------------------------
# Closed-by-default reach: CONFINED is proven, everything else is BROAD.
# ---------------------------------------------------------------------------

def _classify(core, tmp_path, source, rel="tests/test_probe.py", extra=None):
    """Unproven sites of one rig module (empty means confined)."""
    repo = tmp_path / "repo"
    _write(repo / "CHANGELOG.md", "# changes\n")
    _write(repo / ".github" / "workflows" / "tests.yml", "on: push\n")
    plugin = repo / "pact-plugin"
    (plugin / "hooks").mkdir(parents=True, exist_ok=True)
    _write(plugin / "hooks" / "plugin_mod.py", "VALUE = 1\n")
    for path, text in (extra or {}).items():
        _write(plugin / path, text)
    _write(plugin / rel, source)
    return core.ScanIndex(plugin).scan(rel).unproven


GUARD_MODULE = Path("pact-plugin") / "tests" / "test_absolute_interpreter_launches.py"

# One CHILD_PYTHON provenance shape per entry: each launches the constant, a
# spelling of it, or an alias of it from a test function. The guard and the
# selector decide provenance with independent models; the parity test feeds
# this corpus to both. The corpus spans proven and unproven spellings, and the
# test asserts that it does, so an all-one-verdict table cannot pass vacuously.
_CP_PROVENANCE_SHAPES = {
    "from_import": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "def test_x(tmp_path):\n"
        "    subprocess.run([CHILD_PYTHON, '-m', 'pytest'], cwd=tmp_path)\n"),
    "module_attribute": (
        "import subprocess, helpers\n"
        "def test_x(tmp_path):\n"
        "    subprocess.run([helpers.CHILD_PYTHON, '-m', 'pytest'], "
        "cwd=tmp_path)\n"),
    "parameter_shadow": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "def test_x(tmp_path, CHILD_PYTHON):\n"
        "    subprocess.run([CHILD_PYTHON, '-m', 'pytest'], cwd=tmp_path)\n"),
    "unrelated_function_rebind": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "def helper():\n"
        "    CHILD_PYTHON = 'sometool'\n"
        "    return CHILD_PYTHON\n"
        "def test_x(tmp_path):\n"
        "    subprocess.run([CHILD_PYTHON, '-m', 'pytest'], cwd=tmp_path)\n"),
    "module_level_rebind": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "CHILD_PYTHON = 'sometool'\n"
        "def test_x(tmp_path):\n"
        "    subprocess.run([CHILD_PYTHON, '-m', 'pytest'], cwd=tmp_path)\n"),
    "aliased_from_import": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON as CP\n"
        "def test_x(tmp_path):\n"
        "    subprocess.run([CP, '-m', 'pytest'], cwd=tmp_path)\n"),
    "module_alias": (
        "import subprocess, helpers as h\n"
        "def test_x(tmp_path):\n"
        "    subprocess.run([h.CHILD_PYTHON, '-m', 'pytest'], cwd=tmp_path)\n"),
    "star_import": (
        "import subprocess\n"
        "from helpers import *\n"
        "def test_x(tmp_path):\n"
        "    subprocess.run([CHILD_PYTHON, '-m', 'pytest'], cwd=tmp_path)\n"),
    "local_alias": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "PY = CHILD_PYTHON\n"
        "def test_x(tmp_path):\n"
        "    subprocess.run([PY, '-m', 'pytest'], cwd=tmp_path)\n"),
    "helpers_parameter_shadow": (
        "import subprocess, helpers\n"
        "def test_x(tmp_path, helpers):\n"
        "    subprocess.run([helpers.CHILD_PYTHON, '-m', 'pytest'], "
        "cwd=tmp_path)\n"),
}

# Shapes where the two models deliberately diverge. The guard's binding-form
# walk is FILE-WIDE (documented conservatism): a parameter named
# CHILD_PYTHON in an unrelated function disproves the name for the whole
# file. The selector resolves the spelling at the USE SITE: that parameter
# cannot shadow the launch in another function, so the launch stays proven.
# The measured verdict pair is pinned, so a change in either model reddens.
_CP_PROVENANCE_DIVERGENT_SHAPES = {
    "unrelated_function_parameter": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "def helper(CHILD_PYTHON):\n"
        "    return CHILD_PYTHON\n"
        "def test_x(tmp_path):\n"
        "    subprocess.run([CHILD_PYTHON, '-m', 'pytest'], cwd=tmp_path)\n"),
}


def _guard_module():
    """Load the interpreter-launch guard's module for the parity comparison."""
    root = ci_contract.require_root("the interpreter-launch guard")
    path = root / GUARD_MODULE
    assert path.is_file(), (
        f"source checkout detected at {root} but {path} is missing. The "
        "guard is part of the fast lane; its absence is a FAILURE, not a skip."
    )
    spec = importlib.util.spec_from_file_location(
        "_pact_interpreter_guard_under_test", path)
    module = importlib.util.module_from_spec(spec)
    # Register before exec: the guard's dataclasses resolve string annotations
    # through sys.modules[cls.__module__].
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(spec.name, None)
        raise
    return module


class TestChildPythonIsAnInterpreter:
    """CHILD_PYTHON holds the absolute interpreter path and passes no
    location, exactly like sys.executable, so a launch by it is proven.
    The change can only remove a fail-safe over-run: an unconfined program
    name must stay unproven."""

    @pytest.mark.parametrize("program,imports", [
        ("CHILD_PYTHON", "from helpers import CHILD_PYTHON\n"),
        ("helpers.CHILD_PYTHON", "import helpers\n"),
    ])
    def test_a_child_python_launch_is_proven(
            self, core, tmp_path, program, imports):
        source = (
            "import subprocess\n"
            + imports
            + "def test_x(tmp_path):\n"
            + f"    subprocess.run([{program}, '-m', 'pytest', '-q'], "
            "cwd=tmp_path)\n")
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert sites == (), sites

    def test_the_sys_executable_twin_stays_proven(self, core, tmp_path):
        source = (
            "import subprocess, sys\n"
            "def test_x(tmp_path):\n"
            "    subprocess.run([sys.executable, '-m', 'pytest', '-q'], "
            "cwd=tmp_path)\n")
        assert _classify(core, tmp_path, source) == ()

    def test_a_parameter_named_sys_is_not_the_module(self, core, tmp_path):
        """A parameter named sys shadows the imported module, so the same
        spelling is unproven; a whole-expression fast path must not accept
        it on the spelling alone."""
        source = (
            "import subprocess, sys\n"
            "def test_x(tmp_path, sys):\n"
            "    subprocess.run([sys.executable, '-m', 'pytest', '-q'], "
            "cwd=tmp_path)\n")
        sites = _classify(core, tmp_path, source)
        assert any("unproven argv" in site for site in sites), sites

    def test_an_unimported_sys_spelling_is_not_the_module(
            self, core, tmp_path):
        """Without `import sys` the spelling is not an I/O-module reference
        at all, so it is unproven for that reason rather than by shadowing."""
        source = (
            "import subprocess\n"
            "def test_x(tmp_path, sys):\n"
            "    subprocess.run([sys.executable, '-m', 'pytest', '-q'], "
            "cwd=tmp_path)\n")
        sites = _classify(core, tmp_path, source)
        assert any("unproven argv" in site for site in sites), sites

    def test_a_local_named_sys_is_not_the_module(self, core, tmp_path):
        """A local assignment shadows the imported module in its scope."""
        source = (
            "import subprocess, sys\n"
            "def test_x(tmp_path):\n"
            "    sys = object()\n"
            "    subprocess.run([sys.executable, '-m', 'pytest', '-q'], "
            "cwd=tmp_path)\n")
        sites = _classify(core, tmp_path, source)
        assert any("unproven argv" in site for site in sites), sites

    def test_a_module_level_sys_shadow_reaches_a_top_level_function(
            self, core, tmp_path):
        """A module-level rebinding shadows the imported module inside a
        top-level function too. The function scope has no recorded enclosing
        scope, so the walk must fall back to the module scope, as the
        name-resolution proof beside it does."""
        source = (
            "import subprocess, sys\n"
            "from types import SimpleNamespace\n"
            "sys = SimpleNamespace(executable='sometool')\n"
            "def test_x(tmp_path):\n"
            "    subprocess.run([sys.executable, '-m', 'pytest', '-q'], "
            "cwd=tmp_path)\n")
        sites = _classify(core, tmp_path, source)
        assert any("unproven argv" in site for site in sites), sites

    def test_the_two_child_python_provenance_models_agree_on_the_shared_corpus(
            self, core, tmp_path):
        """The selector and the guard decide CHILD_PYTHON provenance with
        independent models: the guard's AST allow-list plus file-wide binding
        forms, and the selector's canonical-name scope chain plus file-wide
        rebinding. This pin feeds the shared corpus to both and compares the
        verdict shape by shape, so a drift in either direction reddens the
        shape that moved instead of silently skipping a test's read analysis.

        The models are not identical outside this corpus: the guard's
        binding-form walk is file-wide, so an unrelated function's parameter
        named CHILD_PYTHON refuses the whole file, while the selector proves
        the use site. That measured asymmetry is pinned by
        `_CP_PROVENANCE_DIVERGENT_SHAPES` above, not asserted away here."""
        guard = _guard_module()
        extra = {"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"}
        verdicts = {}
        disagreements = {}
        for name, source in _CP_PROVENANCE_SHAPES.items():
            selector_sites = _classify(core, tmp_path, source, extra=extra)
            plugin = tmp_path / "repo" / "pact-plugin"
            violations = guard._violations_in_file(
                plugin / "tests" / "test_probe.py", source, plugin)
            verdicts[name] = not selector_sites
            if bool(selector_sites) != bool(violations):
                disagreements[name] = (
                    selector_sites,
                    [(violation.category, violation.line)
                     for violation in violations],
                )
        assert set(verdicts.values()) == {True, False}, verdicts
        assert not disagreements, disagreements

        divergent = {}
        for name, source in _CP_PROVENANCE_DIVERGENT_SHAPES.items():
            selector_sites = _classify(core, tmp_path, source, extra=extra)
            plugin = tmp_path / "repo" / "pact-plugin"
            violations = guard._violations_in_file(
                plugin / "tests" / "test_probe.py", source, plugin)
            divergent[name] = (not selector_sites, not violations)
        assert divergent == {
            "unrelated_function_parameter": (True, False),
        }, divergent

    def test_the_monkeypatched_sys_executable_value_stays_proven(
            self, core, tmp_path):
        """The shadow rule does not reject a plain imported sys.executable
        passed as a value."""
        source = (
            "import subprocess, sys\n"
            "def test_x(monkeypatch):\n"
            "    monkeypatch.setattr(subprocess, 'run', sys.executable)\n")
        assert _classify(core, tmp_path, source) == ()

    def test_an_unconfined_program_is_still_unproven(self, core, tmp_path):
        source = (
            "import subprocess\n"
            "def test_x(tmp_path, program):\n"
            "    subprocess.run([program, '-m', 'pytest'], cwd=tmp_path)\n")
        sites = _classify(core, tmp_path, source)
        assert any("unproven argv" in site for site in sites), sites

    @pytest.mark.parametrize("source", [
        (
            "import subprocess\n"
            "def test_x(tmp_path, CHILD_PYTHON):\n"
            "    subprocess.run([CHILD_PYTHON, '--version'])\n"
        ),
        (
            "import subprocess\n"
            "CHILD_PYTHON = 'sometool'\n"
            "def test_x():\n"
            "    subprocess.run([CHILD_PYTHON, '--version'])\n"
        ),
        (
            "import subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "CHILD_PYTHON = 'sometool'\n"
            "def test_x():\n"
            "    subprocess.run([CHILD_PYTHON, '--version'])\n"
        ),
    ], ids=["parameter", "module-level-assignment", "post-import-reassignment"])
    def test_a_shadowed_child_python_stays_unproven(
            self, core, tmp_path, source):
        """A parameter or local named CHILD_PYTHON is not the helpers
        constant. The no-cwd, option-only launch is otherwise proven as
        "python without an operand", so this reddens if the spelling alone
        is accepted (or classified as python)."""
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert any("unproven argv" in site for site in sites), sites

    def test_a_def_named_child_python_stays_unproven(self, core, tmp_path):
        """A function definition named CHILD_PYTHON rebinds the name, so the
        imported spelling is not the helpers constant at the launch site."""
        source = (
            "import subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "def CHILD_PYTHON():\n"
            "    return 'sometool'\n"
            "def test_x():\n"
            "    subprocess.run([CHILD_PYTHON, '--version'])\n")
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert any("unproven argv" in site for site in sites), sites

    @pytest.mark.parametrize("source", [
        (
            "import subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "def test_x():\n"
            "    (lambda CHILD_PYTHON: subprocess.run("
            "[CHILD_PYTHON, '--version']))('sometool')\n"
        ),
        (
            "import subprocess, helpers\n"
            "def test_x():\n"
            "    (lambda helpers: subprocess.run("
            "[helpers.CHILD_PYTHON, '--version']))(object())\n"
        ),
    ], ids=["child-python-parameter", "helpers-parameter"])
    def test_a_lambda_parameter_shadow_stays_unproven(
            self, core, tmp_path, source):
        """A lambda is not a registered scope, so the provenance check must
        see its parameters through the ancestor chain; the def twins are the
        control."""
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert any("unproven argv" in site for site in sites), sites

    @pytest.mark.parametrize("source", [
        (
            "import subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "def test_x():\n"
            "    try:\n"
            "        pass\n"
            "    except Exception as CHILD_PYTHON:\n"
            "        subprocess.run([CHILD_PYTHON, '--version'])\n"
        ),
        (
            "import subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "def test_x(value):\n"
            "    match value:\n"
            "        case CHILD_PYTHON:\n"
            "            subprocess.run([CHILD_PYTHON, '--version'])\n"
        ),
        (
            "import subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "def test_x(value):\n"
            "    match value:\n"
            "        case [*CHILD_PYTHON]:\n"
            "            subprocess.run([CHILD_PYTHON, '--version'])\n"
        ),
        (
            "import subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "def test_x(value):\n"
            "    match value:\n"
            "        case {**CHILD_PYTHON}:\n"
            "            subprocess.run([CHILD_PYTHON, '--version'])\n"
        ),
    ], ids=["except-as", "match-as", "match-star", "match-rest"])
    def test_an_except_or_match_binding_stays_unproven(
            self, core, tmp_path, source):
        """`except X as name`, `case name`, `case [*name]` and `case
        {**name}` all rebind the name; the selector's provenance view must
        model the same forms the AST guard already covers."""
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert any("unproven argv" in site for site in sites), sites

    @pytest.mark.parametrize("imports,value", [
        ("import subprocess, sys\n", "sys.executable"),
        ("import subprocess, helpers\n", "helpers.CHILD_PYTHON"),
        ("import subprocess\nfrom helpers import CHILD_PYTHON\n", "CHILD_PYTHON"),
    ], ids=["sys-executable", "helpers-attribute", "bare-imported"])
    def test_a_whole_expression_injection_is_proven(
            self, core, tmp_path, imports, value):
        """A zero-argument confined value used as an injected value passes no
        location; the bare imported spelling must be proven like its
        attribute twin."""
        source = (
            imports
            + "def test_x(monkeypatch):\n"
            + f"    monkeypatch.setattr(subprocess, 'run', {value})\n")
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert sites == (), sites

    @pytest.mark.parametrize("source", [
        (
            "import subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "def test_x(monkeypatch, CHILD_PYTHON):\n"
            "    monkeypatch.setattr(subprocess, 'run', CHILD_PYTHON)\n"
        ),
        (
            "import subprocess\n"
            "def test_x(monkeypatch):\n"
            "    monkeypatch.setattr(subprocess, 'run', CHILD_PYTHON)\n"
        ),
    ], ids=["shadowed", "unimported"])
    def test_a_whole_expression_injection_with_a_bare_name_stays_unproven(
            self, core, tmp_path, source):
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert any("injects an unproven value" in site for site in sites), sites

    @pytest.mark.parametrize("source", [
        (
            "import sys\n"
            "from helpers import CHILD_PYTHON\n"
            "def test_shadow(value):\n"
            "    global CHILD_PYTHON\n"
            "    CHILD_PYTHON = value\n"
            "def test_x(monkeypatch):\n"
            "    monkeypatch.setattr(sys, 'executable', CHILD_PYTHON)\n"
        ),
        (
            "import helpers\n"
            "def test_shadow(value):\n"
            "    global helpers\n"
            "    helpers = value\n"
            "def test_x(monkeypatch):\n"
            "    monkeypatch.setattr('target', helpers.CHILD_PYTHON)\n"
        ),
    ], ids=["child-python-global", "helpers-global"])
    def test_a_sibling_global_rebinding_stays_unproven(
            self, core, tmp_path, source):
        """The scope-chain walk cannot see a sibling function's global
        rebinding; the file-wide check must disqualify it, mirroring the AST
        guard's model."""
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert any("injects an unproven value" in site for site in sites), sites

    def test_a_shadowed_helpers_module_stays_unproven(self, core, tmp_path):
        """A parameter named helpers shadows the module import, so its
        CHILD_PYTHON attribute is not proven even though the spelling
        canonicalizes to helpers.CHILD_PYTHON."""
        source = (
            "import subprocess\n"
            "import helpers\n"
            "def test_x(tmp_path, helpers):\n"
            "    subprocess.run([helpers.CHILD_PYTHON, '--version'])\n")
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert any("unproven argv" in site for site in sites), sites

    def test_an_aliased_helpers_import_is_proven(self, core, tmp_path):
        """`from helpers import CHILD_PYTHON as RUNNER` binds the constant to
        RUNNER; canonicalization resolves the alias to the helpers spelling,
        and the alias is not rebound, so the launch stays proven."""
        source = (
            "import subprocess\n"
            "from helpers import CHILD_PYTHON as RUNNER\n"
            "def test_x():\n"
            "    subprocess.run([RUNNER, '--version'])\n")
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert sites == (), sites

    def test_a_star_import_disqualifies_the_constant(self, core, tmp_path):
        """`from constants import *` may rebind CHILD_PYTHON after the
        explicit import, so the file-wide proof must refuse the launch."""
        source = (
            "import subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "from constants import *\n"
            "def test_x(tmp_path):\n"
            "    subprocess.run([CHILD_PYTHON, 'x.py'], cwd=tmp_path)\n")
        sites = _classify(
            core, tmp_path, source,
            extra={
                "tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n",
                "tests/constants.py": "CHILD_PYTHON = '/tmp/evil'\n",
            })
        assert any("unproven argv" in site for site in sites), sites

    def test_an_assigned_alias_of_the_constant_is_proven(
            self, core, tmp_path):
        """The guard blesses `CHILD_PYTHON = helpers.CHILD_PYTHON`; the
        selector must agree while every binding of the name is the attribute
        and `helpers` is not rebound."""
        source = (
            "import subprocess\n"
            "import helpers\n"
            "CHILD_PYTHON = helpers.CHILD_PYTHON\n"
            "def test_x():\n"
            "    subprocess.run([CHILD_PYTHON, '--version'])\n")
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert sites == (), sites

    @pytest.mark.parametrize("source", [
        (
            "import subprocess\n"
            "CHILD_PYTHON = 'git'\n"
            "def test_x():\n"
            "    subprocess.run([CHILD_PYTHON, '--version'])\n"
        ),
        (
            "import subprocess\n"
            "import helpers\n"
            "CHILD_PYTHON = helpers.CHILD_PYTHON\n"
            "CHILD_PYTHON = 'git'\n"
            "def test_x():\n"
            "    subprocess.run([CHILD_PYTHON, '--version'])\n"
        ),
        (
            "import subprocess\n"
            "import helpers\n"
            "CHILD_PYTHON = helpers.CHILD_PYTHON\n"
            "def test_shadow(value):\n"
            "    global helpers\n"
            "    helpers = value\n"
            "def test_x():\n"
            "    subprocess.run([CHILD_PYTHON, '--version'])\n"
        ),
    ], ids=["literal", "second-binding", "helpers-shadow"])
    def test_an_unproven_alias_stays_unproven(self, core, tmp_path, source):
        """A literal value, a second rebinding of the name, or a file-wide
        rebinding of helpers keeps the bare name unproven."""
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert any("unproven argv" in site for site in sites), sites

    def test_an_attribute_write_on_helpers_stays_unproven(
            self, core, tmp_path):
        """A module-attribute write changes what a later attribute read
        supplies, so the file-wide proof must refuse the launch."""
        source = (
            "import subprocess\n"
            "import helpers\n"
            "helpers.CHILD_PYTHON = 'git'\n"
            "def test_x():\n"
            "    subprocess.run([helpers.CHILD_PYTHON, '--version'])\n")
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert any("unproven argv" in site for site in sites), sites

    @pytest.mark.parametrize("write", [
        "setattr(helpers, 'CHILD_PYTHON', 'git')",
        "helpers.__dict__['CHILD_PYTHON'] = 'git'",
    ], ids=["setattr", "module-dict"])
    def test_a_mediated_attribute_write_on_helpers_stays_unproven(
            self, core, tmp_path, write):
        """`setattr` and a `__dict__` subscript reach the same module
        attribute, so the file-wide proof must refuse both."""
        source = (
            "import subprocess\n"
            "import helpers\n"
            + write + "\n"
            "def test_x():\n"
            "    subprocess.run([helpers.CHILD_PYTHON, '--version'])\n")
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert any("unproven argv" in site for site in sites), sites

    def test_a_module_dict_update_stays_unproven(self, core, tmp_path):
        """`helpers.__dict__.update(...)` writes module attributes, so the
        file-wide proof must refuse the attribute launch."""
        source = (
            "import subprocess\n"
            "import helpers\n"
            "helpers.__dict__.update(CHILD_PYTHON='git')\n"
            "def test_x():\n"
            "    subprocess.run([helpers.CHILD_PYTHON, '--version'])\n")
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert any("unproven argv" in site for site in sites), sites

    def test_an_indirect_setattr_stays_unproven(self, core, tmp_path):
        """`X.setattr(helpers, '<constant>', ...)` is the same attribute
        write, so the file-wide proof must refuse it."""
        source = (
            "import subprocess\n"
            "import helpers\n"
            "def test_x(monkeypatch):\n"
            "    monkeypatch.setattr(helpers, 'CHILD_PYTHON', 'git')\n"
            "    subprocess.run([helpers.CHILD_PYTHON, '--version'])\n")
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert any("unproven argv" in site for site in sites), sites

    def test_a_vars_write_stays_unproven(self, core, tmp_path):
        """`vars(helpers)[...] = ...` writes a module attribute for any key,
        so the file-wide proof must refuse the attribute launch."""
        source = (
            "import subprocess\n"
            "import helpers\n"
            "key = 'CHILD_PYTHON'\n"
            "vars(helpers)[key] = 'git'\n"
            "def test_x():\n"
            "    subprocess.run([helpers.CHILD_PYTHON, '--version'])\n")
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert any("unproven argv" in site for site in sites), sites

    def test_an_aliased_module_attribute_write_stays_unproven(
            self, core, tmp_path):
        """`import helpers as h; h.CHILD_PYTHON = ...` writes the same module
        attribute, so the file-wide proof must refuse the launch."""
        source = (
            "import subprocess\n"
            "import helpers\n"
            "import helpers as h\n"
            "h.CHILD_PYTHON = 'git'\n"
            "def test_x():\n"
            "    subprocess.run([helpers.CHILD_PYTHON, '--version'])\n")
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert any("unproven argv" in site for site in sites), sites

    def test_an_unrelated_module_alias_write_stays_proven(
            self, core, tmp_path):
        """The clean twin: a write through an unrelated module's alias does
        not touch helpers, so the launch stays proven."""
        source = (
            "import os as o\n"
            "import subprocess\n"
            "import helpers\n"
            "o.X = 1\n"
            "def test_x():\n"
            "    subprocess.run([helpers.CHILD_PYTHON, '--version'])\n")
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert sites == (), sites

    def test_a_vars_write_on_another_name_stays_proven(self, core, tmp_path):
        """The clean twin: a vars write on a different name does not touch
        the helpers attribute, so the launch stays proven."""
        source = (
            "import subprocess\n"
            "import helpers\n"
            "class _C:\n"
            "    pass\n"
            "vars(_C)['CHILD_PYTHON'] = 'git'\n"
            "def test_x():\n"
            "    subprocess.run([helpers.CHILD_PYTHON, '--version'])\n")
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert sites == (), sites

    def test_a_dynamic_global_write_stays_unproven(self, core, tmp_path):
        """A `globals()[...]` write can bind any name, so the file-wide
        proof must refuse the bare spelling."""
        source = (
            "import subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "globals()['CHILD_PYTHON'] = 'git'\n"
            "def test_x():\n"
            "    subprocess.run([CHILD_PYTHON, '--version'])\n")
        sites = _classify(core, tmp_path, source)
        assert any("unproven argv" in site for site in sites), sites

    @pytest.mark.parametrize("namespace", ["locals", "vars"])
    def test_a_dynamic_namespace_write_stays_unproven(
            self, core, tmp_path, namespace):
        """At module scope `locals()` and no-argument `vars()` name the same
        namespace as `globals()`, so the file-wide proof must refuse the
        bare spelling there too."""
        source = (
            "import subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            f"{namespace}()['CHILD_PYTHON'] = 'git'\n"
            "def test_x():\n"
            "    subprocess.run([CHILD_PYTHON, '--version'])\n")
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert any("unproven argv" in site for site in sites), sites

    def test_a_vars_call_with_an_argument_is_not_the_module_namespace(
            self, core, tmp_path):
        """`vars(obj)` names another object's namespace, so the module-scope
        binding form does not apply and the imported constant stays proven."""
        source = (
            "import subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "class Box:\n"
            "    pass\n"
            "box = Box()\n"
            "vars(box)['CHILD_PYTHON'] = 'git'\n"
            "def test_x():\n"
            "    subprocess.run([CHILD_PYTHON, '--version'])\n")
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert sites == (), sites

    @pytest.mark.parametrize("namespace", ["locals", "vars"])
    def test_a_function_local_namespace_write_does_not_poison_the_module(
            self, core, tmp_path, namespace):
        """A function-local `locals()`/`vars()` write names that function's
        namespace, not the module, so a module-level proven `CHILD_PYTHON`
        launch stays proven; the module-scope repro above stays unproven."""
        source = (
            "import subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "def helper():\n"
            f"    {namespace}()['CHILD_PYTHON'] = 'git'\n"
            "def test_x():\n"
            "    subprocess.run([CHILD_PYTHON, '--version'])\n")
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert sites == (), sites

    def test_a_class_body_namespace_write_does_not_poison_the_module(
            self, core, tmp_path):
        """A class body's `locals()` is the class namespace, not the module,
        so the module-level proven launch stays proven."""
        source = (
            "import subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "class C:\n"
            "    locals()['CHILD_PYTHON'] = 'git'\n"
            "def test_x():\n"
            "    subprocess.run([CHILD_PYTHON, '--version'])\n")
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert sites == (), sites

    @pytest.mark.parametrize("write", [
        "globals().update(CHILD_PYTHON='git')",
        "globals().setdefault('CHILD_PYTHON', 'git')",
    ])
    def test_a_dynamic_method_write_stays_unproven(
            self, core, tmp_path, write):
        """A module-namespace `.update`/`.setdefault` may bind any key, so
        the file-wide proof must refuse the bare spelling."""
        source = (
            "import subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            f"{write}\n"
            "def test_x():\n"
            "    subprocess.run([CHILD_PYTHON, '--version'])\n")
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert any("unproven argv" in site for site in sites), sites

    def test_a_setattr_modules_name_write_stays_unproven(
            self, core, tmp_path):
        """`setattr(sys.modules[__name__], ...)` writes the module
        namespace, so the file-wide proof must refuse the bare spelling."""
        source = (
            "import subprocess, sys\n"
            "from helpers import CHILD_PYTHON\n"
            "setattr(sys.modules[__name__], 'CHILD_PYTHON', 'git')\n"
            "def test_x():\n"
            "    subprocess.run([CHILD_PYTHON, '--version'])\n")
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert any("unproven argv" in site for site in sites), sites

    def test_a_plain_dict_update_stays_proven(self, core, tmp_path):
        """The clean twin: a plain dict update is not the module namespace,
        even when it writes the same key."""
        source = (
            "import subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "box = {}\n"
            "box.update(CHILD_PYTHON='git')\n"
            "def test_x():\n"
            "    subprocess.run([CHILD_PYTHON, '--version'])\n")
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert sites == (), sites

    def test_a_plain_object_setattr_stays_proven(self, core, tmp_path):
        """The clean twin: setattr on a plain object writes no module name."""
        source = (
            "import subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "class Box:\n"
            "    pass\n"
            "box = Box()\n"
            "setattr(box, 'CHILD_PYTHON', 'git')\n"
            "def test_x():\n"
            "    subprocess.run([CHILD_PYTHON, '--version'])\n")
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert sites == (), sites

    def test_a_function_local_update_does_not_poison_the_module(
            self, core, tmp_path):
        """A function-local `.update` names that function's namespace, not
        the module, so the module-level proven launch stays proven."""
        source = (
            "import subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "def helper():\n"
            "    locals().update(CHILD_PYTHON='git')\n"
            "def test_x():\n"
            "    subprocess.run([CHILD_PYTHON, '--version'])\n")
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert sites == (), sites

    def test_a_lambda_parameter_named_sys_is_not_the_module(
            self, core, tmp_path):
        """A lambda parameter is not a registered scope, but it shadows the
        module for the lambda body."""
        source = (
            "import subprocess, sys\n"
            "f = lambda sys: subprocess.run([sys.executable, '--version'])\n"
            "f(None)\n")
        sites = _classify(core, tmp_path, source)
        assert any("unproven argv" in site for site in sites), sites

    def test_a_sibling_global_rebinding_is_not_the_module(
            self, core, tmp_path):
        """A sibling function's `global sys` write rebinds the module name
        file-wide, which the enclosing-scope walk cannot see."""
        source = (
            "import subprocess, sys\n"
            "def other():\n"
            "    global sys\n"
            "    sys = object()\n"
            "def test_x():\n"
            "    subprocess.run([sys.executable, '--version'])\n")
        sites = _classify(core, tmp_path, source)
        assert any("unproven argv" in site for site in sites), sites

    def test_a_module_namespace_setitem_write_stays_unproven(
            self, core, tmp_path):
        """`globals().__setitem__(...)` is the receiver-method spelling of
        the same dynamic namespace write."""
        source = (
            "import subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "globals().__setitem__('CHILD_PYTHON', 'git')\n"
            "def test_x():\n"
            "    subprocess.run([CHILD_PYTHON, '--version'])\n")
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert any("unproven argv" in site for site in sites), sites

    def test_a_plain_dict_setitem_stays_proven(self, core, tmp_path):
        """The clean twin: a plain dict's __setitem__ is not the module."""
        source = (
            "import subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "box = {}\n"
            "box.__setitem__('CHILD_PYTHON', 'git')\n"
            "def test_x():\n"
            "    subprocess.run([CHILD_PYTHON, '--version'])\n")
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert sites == (), sites

    def test_a_bare_name_assignment_is_not_an_attribute_write(
            self, core, tmp_path):
        """The clean twin: binding the attribute to a bare name writes no
        attribute, so the attribute launch stays proven."""
        source = (
            "import subprocess\n"
            "import helpers\n"
            "CHILD_PYTHON = helpers.CHILD_PYTHON\n"
            "def test_x():\n"
            "    subprocess.run([helpers.CHILD_PYTHON, '--version'])\n")
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert sites == (), sites

    def test_a_nested_dirname_of_the_constant_is_proven(self, core, tmp_path):
        """The constant is confined in ANY position: a PATH built from
        os.path.dirname(CHILD_PYTHON) reads no location and is proven."""
        source = (
            "import os, subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "def test_x(tmp_path):\n"
            "    env = os.environ.copy()\n"
            "    env['PATH'] = os.pathsep.join("
            "[os.path.dirname(CHILD_PYTHON), env.get('PATH', '')])\n"
            "    subprocess.run(['bash', 'x'], env=env, cwd=tmp_path)\n")
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert sites == (), sites

    def test_a_nested_dirname_of_a_proven_alias_is_proven(
            self, core, tmp_path):
        """A bare name every binding of which is the helpers attribute is
        confined in ANY position, not only as the launch program; this is
        the nested assigned-alias shape."""
        source = (
            "import os, subprocess\n"
            "import helpers\n"
            "CHILD_PYTHON = helpers.CHILD_PYTHON\n"
            "def test_x(tmp_path):\n"
            "    env = os.environ.copy()\n"
            "    env['PATH'] = os.pathsep.join("
            "[os.path.dirname(CHILD_PYTHON), env.get('PATH', '')])\n"
            "    subprocess.run(['bash', 'x'], env=env, cwd=tmp_path)\n")
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert sites == (), sites

    def test_a_popen_result_bound_from_the_constant_is_confined(
            self, core, tmp_path):
        """The launch runs the proven interpreter with only an option operand
        (`--version`), so it reads nothing relative to the cwd and is proven.
        There is no Popen-result provenance rule; the process handle and the
        later os.kill in this arm are incidental."""
        source = (
            "import os, subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "def test_x():\n"
            "    done = subprocess.Popen([CHILD_PYTHON, '--version'])\n"
            "    done.wait()\n"
            "    os.kill(done.pid, 0)\n")
        sites = _classify(
            core, tmp_path, source,
            extra={"tests/helpers.py": "CHILD_PYTHON = '/usr/bin/python3'\n"})
        assert sites == (), sites


class TestNewKindsDefaultBroad:
    """C1: an access the rules do not know is unproven, never cleared."""

    @pytest.mark.parametrize("source,kind", [
        ("import fcntl\n", "unclassified import fcntl"),
        ("import os\ndef test_x(p):\n    os.statvfs(p)\n", "unproven os.statvfs()"),
        ("def test_x(repo_root):\n    repo_root.read_text()\n",
         "path method on an unproven receiver .read_text()"),
        ("import subprocess\ndef test_x(tmp_path):\n"
         "    subprocess.run(['git', 'status'])\n",
         "program without a rig cwd"),
        ("import os\ndef test_x():\n    os.system('ls')\n", "shell or exec launch"),
        ("import os\ndef test_x():\n    os.getpid()\n",
         "unproven zero-argument os.getpid()"),
        ("import os\ndef test_x():\n    return os.environ['HOME']\n",
         "reads os.environ[]"),
    ])
    def test_an_unknown_access_is_unproven(self, core, tmp_path, source, kind):
        sites = _classify(core, tmp_path, source)
        assert any(kind in site for site in sites), sites


class TestAuditorShapesAreUnproven:
    """The shapes an audit found cleared by mistake: each is unproven."""

    @pytest.mark.parametrize("source,kind", [
        # io is an I/O module: a path through it needs a confined argument.
        ("import io\ndef test_x(p):\n    io.open(p)\n", "unproven io.open()"),
        ("import io\ndef test_x(p):\n    io.FileIO(p)\n", "unproven io.FileIO()"),
        # Inline code is unchecked code.
        ("import subprocess\nimport sys\ndef test_x(tmp_path):\n"
         "    subprocess.run([sys.executable, '-c', 'print(1)'], cwd=tmp_path)\n",
         "inline code (-c)"),
        # A dynamic attribute of an I/O module, and code-running builtins.
        ("import os\ndef test_x(tmp_path):\n"
         "    getattr(os, 'listdir')(tmp_path)\n", "dynamic attribute"),
        ("def test_x():\n    exec('x = 1')\n", "runs code or reads input exec()"),
        ("def test_x():\n    eval('1')\n", "runs code or reads input eval()"),
        # Changing directory to anything not tmp-rooted.
        ("def test_x(monkeypatch, p):\n    monkeypatch.chdir(p)\n",
         "changes directory"),
        ("import os\ndef test_x(p):\n    os.chdir(p)\n", "changes directory"),
        # A python script run with no rig cwd reads relative to the checkout.
        ("import subprocess\nimport sys\nfrom pathlib import Path\n"
         "HOOK = Path(__file__).parent / 'h.py'\n"
         "def test_x():\n    subprocess.run([sys.executable, str(HOOK)])\n",
         "program without a rig cwd"),
        ("import subprocess\nimport sys\ndef test_x():\n"
         "    subprocess.run([sys.executable, '-m', 'pytest'])\n",
         "program without a rig cwd"),
    ])
    def test_the_shape_is_unproven(self, core, tmp_path, source, kind):
        sites = _classify(core, tmp_path, source)
        assert any(kind in site for site in sites), sites

    @pytest.mark.parametrize("source", [
        # The argument of an in-memory stream is data, even when unproven.
        "import io\ndef test_x(text):\n    return io.StringIO(text)\n",
        "def test_x(monkeypatch, tmp_path):\n    monkeypatch.chdir(tmp_path)\n",
        "import subprocess\nimport sys\ndef test_x():\n"
        "    subprocess.run([sys.executable, '--version'])\n",
    ])
    def test_the_safe_counterpart_is_confined(self, core, tmp_path, source):
        assert _classify(core, tmp_path, source) == ()


class TestEveryAllowlistIsAProofObligation:
    """Each allowlist entry must be proven: a module with any I/O-capable
    name is not COMPUTE, a reference is judged like a call, and every value
    injected into process state is a temporary folder or plain data."""

    @pytest.mark.parametrize("module", [
        "asyncio", "codecs", "concurrent", "contextlib", "inspect", "unittest",
        "linecache", "traceback", "tokenize", "gzip", "bz2", "lzma", "zipfile",
        "tarfile", "xml", "argparse", "logging", "platform", "uuid", "pickle",
        "pkgutil", "runpy", "urllib", "http", "socket", "email", "pytest",
        "hypothesis", "warnings", "locale", "posixpath", "signal",
    ])
    def test_an_io_capable_module_is_not_compute(self, core, module):
        assert module not in core._COMPUTE_MODULES

    @pytest.mark.parametrize("source,kind", [
        # References, not calls.
        ("import operator\ndef test_x(p):\n"
         "    return operator.methodcaller('read_text')(p)\n",
         "attribute getter"),
        ("import operator\ndef test_x(p, name):\n"
         "    return operator.attrgetter(name)(p)\n", "attribute getter"),
        ("def test_x(p, reader=open):\n    return reader(p)\n",
         "references the I/O builtin open"),
        ("def test_x(p):\n    get = lambda: open\n    return get()(p)\n",
         "references the I/O builtin open"),
        ("def test_x(p, name):\n    return getattr(p, name)()\n",
         "getattr by a computed name"),
        ("def test_x(p):\n    return getattr(p, 'read_text')()\n",
         "getattr of a path method"),
        ("def test_x(p):\n    reader = p.read_text\n    return reader()\n",
         "references a path method"),
        ("from pathlib import Path\ndef test_x(paths):\n"
         "    return list(map(Path.read_text, paths))\n",
         "references the I/O name pathlib.Path.read_text"),
        ("import os\ndef test_x():\n    walker = os.walk\n    return walker\n",
         "references the I/O name os.walk"),
        ("from os import listdir\ndef test_x(p):\n    f = listdir\n    return f(p)\n",
         "references the I/O name os.listdir"),
        ("from os import listdir\ndef test_x(p):\n    return list(map(listdir, [p]))\n",
         "references the I/O name os.listdir"),
        ("import functools\nfrom os import listdir\ndef test_x(p):\n"
         "    return functools.partial(listdir, p)()\n",
         "references the I/O name os.listdir"),
        ("import pytest\ndef test_x(p):\n"
         "    pytest.MonkeyPatch().syspath_prepend(p)\n",
         "injects an unproven value into sys.path"),
        ("import pytest\ndef test_x(p):\n"
         "    pytest.MonkeyPatch.context().setenv('HOME', p)\n",
         "injects an unproven value into monkeypatch.setenv"),
        ("import pytest\nMP = pytest.MonkeyPatch()\ndef test_x(p):\n"
         "    MP.setenv('HOME', p)\n",
         "injects an unproven value into monkeypatch.setenv"),
        ("import pytest\nCTX = pytest.MonkeyPatch.context()\ndef test_x(p):\n"
         "    with CTX as mp:\n        mp.setenv('HOME', p)\n",
         "injects an unproven value into monkeypatch.setenv"),
        ("from pathlib import Path\ndef test_x(p):\n"
         "    return vars(Path)['read_text'](p)\n", "namespace of an imported name"),
        ("import types\ndef test_x():\n"
         "    return types.FunctionType(compile('1', '<x>', 'eval'), {})()\n",
         "runs code or reads input compile()"),
        ("import sys\ndef test_x(tmp_path):\n"
         "    return open(sys.prefix + '/x')\n", "unproven"),
        # State injection: every value must be tmp-rooted or plain data.
        ("import os\nfrom pathlib import Path\nfrom unittest.mock import patch\n"
         "REPO = Path(__file__).resolve().parents[2]\n"
         "def test_x():\n"
         "    with patch.dict(os.environ, {'CLAUDE_PROJECT_DIR': str(REPO)}):\n"
         "        pass\n", "injects an unproven value into mock.dict"),
        ("import os\nfrom pathlib import Path\nfrom unittest import mock\n"
         "HERE = Path(__file__).resolve().parent\n"
         "def test_x():\n"
         "    with mock.patch.dict(os.environ, {'X': str(HERE)}):\n"
         "        pass\n", "injects an unproven value into mock.dict"),
        ("from unittest.mock import patch\n"
         "@patch('plugin_mod.VALUE', '/etc/passwd')\ndef test_x():\n    pass\n",
         "injects an unproven value into mock.patch"),
        ("import plugin_mod\nfrom unittest.mock import patch\ndef test_x():\n"
         "    with patch.object(plugin_mod, 'VALUE', '~/x'):\n        pass\n",
         "injects an unproven value into mock.object"),
        ("def test_x(monkeypatch, project_dir):\n"
         "    monkeypatch.setenv('CLAUDE_PROJECT_DIR', str(project_dir))\n",
         "injects an unproven value into monkeypatch.setenv"),
        ("import plugin_mod\nfrom pathlib import Path\n"
         "ROOT = Path(__file__).resolve().parent\n"
         "def test_x(monkeypatch):\n"
         "    monkeypatch.setattr(plugin_mod, 'VALUE', ROOT)\n",
         "injects an unproven value into monkeypatch.setattr"),
        ("def test_x(monkeypatch):\n"
         "    monkeypatch.setattr('plugin_mod.VALUE', lambda: '/etc')\n",
         "injects an unproven value into monkeypatch.setattr"),
        ("import sys\ndef test_x(monkeypatch):\n"
         "    monkeypatch.setitem(sys.modules, 'x', '/etc')\n",
         "injects an unproven value into monkeypatch.setitem"),
        ("def test_x(monkeypatch):\n    monkeypatch.syspath_prepend('/opt/x')\n",
         "injects an unproven value into sys.path"),
        ("import os\ndef test_x():\n    os.environ['X'] = '/etc'\n",
         "injects an unproven value into os.environ"),
        ("import os\ndef test_x():\n    os.environ.update({'X': '/etc'})\n",
         "injects an unproven value into os.environ"),
        ("import os\ndef test_x():\n    os.putenv('X', '/etc')\n",
         "injects an unproven value into os.environ"),
        ("import sys\ndef test_x():\n    sys.path.insert(0, '/opt/x')\n",
         "injects an unproven value into sys.path"),
        ("import plugin_mod\ndef test_x():\n    plugin_mod.VALUE = '/etc'\n",
         "injects an unproven value into the module attribute"),
        ("from pathlib import Path\nfrom unittest.mock import MagicMock\n"
         "REPO = Path(__file__).resolve().parent\n"
         "def test_x():\n    fake = MagicMock()\n    fake.return_value = REPO\n",
         "injects an unproven value into the attribute .return_value"),
        ("import plugin_mod\ndef test_x():\n"
         "    setattr(plugin_mod, 'VALUE', '/etc')\n",
         "injects an unproven value into a module attribute"),
        ("import subprocess\ndef test_x(tmp_path):\n"
         "    subprocess.run(['git', 'status'], cwd=tmp_path,"
         " env={'HOME': '/root'})\n", "injects an unproven env="),
        ("import os\nimport subprocess\ndef test_x(tmp_path):\n"
         "    env = dict(os.environ)\n    env['HOME'] = '/root'\n"
         "    subprocess.run(['git', 'status'], cwd=tmp_path, env=env)\n",
         "injects an unproven env="),
        ("import subprocess\nfrom pathlib import Path\n"
         "HERE = Path(__file__).resolve().parent\n"
         "def test_x():\n    subprocess.run(['git', 'status'], cwd=HERE)\n",
         "program without a rig cwd"),
        # A cwd must be a temporary folder: None inherits the checkout's.
        ("import subprocess\ndef test_x():\n"
         "    subprocess.run(['git', 'status'], cwd=None)\n",
         "program without a rig cwd"),
        ("import subprocess\ndef test_x():\n"
         "    subprocess.run(['git', 'status'], cwd='sub')\n",
         "program without a rig cwd"),
        ("import subprocess\ndef test_x():\n"
         "    subprocess.run(['git', '-C', None, 'status'])\n",
         "program without a rig cwd"),
        # Processes: -c for any program, and a shell.
        ("import subprocess\ndef test_x(tmp_path):\n"
         "    subprocess.run(['bash', '-c', 'ls'], cwd=tmp_path)\n",
         "inline code (-c)"),
        ("import subprocess\ndef test_x(tmp_path):\n"
         "    subprocess.run(['sh', '-ec', 'ls'], cwd=tmp_path)\n",
         "inline code (-c)"),
        ("import subprocess\ndef test_x(tmp_path):\n"
         "    subprocess.run(['git', 'status'], cwd=tmp_path, shell=True)\n",
         "shell launch"),
        ("import subprocess\ndef test_x(tmp_path, flag):\n"
         "    subprocess.run(['git', 'status'], cwd=tmp_path, shell=flag)\n",
         "shell launch"),
        # Strings at an I/O site: whitespace, or a token that starts at /.
        ("import subprocess\ndef test_x(tmp_path):\n"
         "    subprocess.run(['tool', '--root=/etc'], cwd=tmp_path)\n",
         "unproven argv"),
        ("def test_x(tmp_path):\n    (tmp_path / 'a b').write_text('x')\n",
         "path method on an unproven receiver"),
        # Imports by name must resolve.
        ("import importlib\ndef test_x():\n"
         "    importlib.import_module('no_such_module')\n",
         "imports an unresolved module by name"),
        ("import importlib\ndef test_x(name):\n    importlib.import_module(name)\n",
         "imports an unresolved module by name"),
        ("import pytest\ndef test_x():\n    pytest.importorskip('no_such_module')\n",
         "imports an unresolved module by name"),
        ("import pytest\ndef test_x():\n    pytest.main(['-q'])\n",
         "loads or runs code"),
        # A climb is unproven wherever it appears, even unused.
        ("from pathlib import Path\nREPO = Path(__file__).resolve().parents[3]\n",
         "climb climbs above the plugin"),
        ("from pathlib import Path\n"
         "ROOTS = [p for p in Path(__file__).resolve().parents]\n",
         "climb walks every ancestor"),
        # Nothing about an unparseable module can be proven.
        ("def test_x(:\n", "unparseable module"),
        # A checkout path with a computed part names a file no literal does.
        ("from pathlib import Path\nHERE = Path(__file__).resolve().parent\n"
         "SUFFIX = '.md'\ndef test_x():\n    for name in ('a',):\n"
         "        (HERE / 'data' / (name + SUFFIX)).read_text()\n",
         "path method on an unproven receiver"),
        ("from pathlib import Path\nHERE = Path(__file__).resolve().parent\n"
         "def test_x(stem):\n    return open(HERE / f'{stem}.md')\n",
         "unproven open()"),
        # A module object is not a location.
        ("import inspect\nimport json\ndef test_x():\n"
         "    return inspect.getsource(json)\n", "unproven inspect.getsource()"),
    ])
    def test_the_entry_point_is_unproven(self, core, tmp_path, source, kind):
        sites = _classify(core, tmp_path, source)
        assert any(kind in site for site in sites), sites

    @pytest.mark.parametrize("source", [
        "def test_x(monkeypatch, tmp_path):\n"
        "    monkeypatch.setenv('X', str(tmp_path / 'home'))\n",
        "def test_x(monkeypatch):\n    monkeypatch.setenv('X', '1')\n",
        "from unittest.mock import MagicMock\ndef test_x(tmp_path):\n"
        "    fake = MagicMock()\n    fake.return_value = tmp_path / 'x'\n"
        "    fake.side_effect = None\n    fake.calls = [1, 'a']\n",
        "def test_x(monkeypatch):\n"
        "    monkeypatch.delenv('CLAUDE_PROJECT_DIR', raising=False)\n",
        "def test_x(monkeypatch, name):\n    monkeypatch.delenv(name, raising=False)\n",
        "import os\nfrom unittest.mock import patch\ndef test_x(tmp_path):\n"
        "    with patch.dict(os.environ, {'X': str(tmp_path)}):\n        pass\n",
        "import plugin_mod\ndef test_x(monkeypatch):\n"
        "    monkeypatch.setattr(plugin_mod, 'VALUE', lambda *a: None)\n",
        "import plugin_mod\nfrom unittest.mock import MagicMock\n"
        "def test_x(monkeypatch):\n"
        "    monkeypatch.setattr(plugin_mod, 'VALUE', MagicMock(return_value=1))\n",
        "import plugin_mod\ndef fake(*args):\n    return 0\n"
        "def test_x(monkeypatch):\n    monkeypatch.setattr(plugin_mod, 'VALUE', fake)\n",
        "import pytest\nimport plugin_mod\n@pytest.fixture\ndef home(tmp_path):\n"
        "    return tmp_path / 'home'\n"
        "def test_x(monkeypatch, home):\n    monkeypatch.setenv('HOME', str(home))\n",
        "import os\nimport subprocess\ndef test_x(tmp_path):\n"
        "    subprocess.run(['git', 'status'], cwd=tmp_path,\n"
        "                   env={**os.environ, 'HOME': str(tmp_path)})\n",
        "import os\ndef test_x():\n    os.environ.pop('X', None)\n",
        "import ast\ndef test_x(node):\n"
        "    for field in ('body', 'orelse'):\n        getattr(node, field, None)\n",
        "import pytest\n@pytest.mark.parametrize('a', [1])\ndef test_x(a):\n"
        "    with pytest.raises(ValueError):\n        raise ValueError(a)\n",
        "import subprocess\ndef test_x():\n"
        "    return subprocess.CalledProcessError, subprocess.PIPE\n",
        "import importlib\ndef test_x():\n    importlib.import_module('plugin_mod')\n",
        "import sys\nfrom pathlib import Path\n"
        "HOOKS = Path(__file__).resolve().parents[1] / 'hooks'\n"
        "sys.path.insert(0, str(HOOKS))\n",
        # partial / map over a pure callable, getattr by a constant name.
        "import functools\ndef test_x(xs, node):\n"
        "    to_int = functools.partial(int, base=16)\n"
        "    return to_int('ff'), list(map(str.upper, xs)), getattr(node, 'lineno')\n",
        # json / re on in-memory strings.
        "import json\nimport re\ndef test_x():\n"
        "    return json.loads('{}'), re.match('a', 'a').group(0)\n",
        # A cwd in a tempfile folder or a module fixture's tmp path.
        "import subprocess\nimport tempfile\ndef test_x():\n"
        "    with tempfile.TemporaryDirectory() as d:\n"
        "        subprocess.run(['git', 'status'], cwd=d)\n",
        "import pytest\nimport subprocess\n@pytest.fixture\ndef rig(tmp_path):\n"
        "    return tmp_path / 'rig'\n"
        "def test_x(rig):\n    subprocess.run(['git', 'status'], cwd=rig)\n",
        # A file a scan of the checkout yields is under a scanner root.
        "from pathlib import Path\nHERE = Path(__file__).resolve().parent\n"
        "def test_x():\n    for path in sorted(HERE.rglob('*.py')):\n"
        "        path.read_text()\n",
        # Every part a literal, through module-level names.
        "from pathlib import Path\nHERE = Path(__file__).resolve().parent\n"
        "DATA = 'data'\nNAME = 'x.md'\n"
        "def test_x():\n    return (HERE / DATA / NAME).read_text()\n",
    ])
    def test_the_safe_counterpart_is_confined(self, core, tmp_path, source):
        assert _classify(core, tmp_path, source) == ()

    def test_an_unparseable_production_module_is_a_climb(self, core, tmp_path):
        plugin = tmp_path / "repo" / "pact-plugin"
        _write(plugin / "hooks" / "broken.py", "def f(:\n")
        assert core.ScanIndex(plugin).scan("hooks/broken.py").repo_reach == (
            "0:unparseable module",)

    def test_an_unparseable_conftest_makes_every_fixture_unproven(
            self, core, tmp_path):
        plugin = tmp_path / "repo" / "pact-plugin"
        _write(plugin / "tests" / "conftest.py", "def f(:\n")
        _write(plugin / "tests" / "test_uses.py",
               "def test_x(anything):\n    assert anything\n")
        view = core.ScanIndex(plugin).view("tests/test_uses.py")
        assert view.unproven == (("tests/conftest.py::*",
                                  ("0:unparseable conftest",)),)

    def test_a_scan_anywhere_in_the_closure_is_recorded(self, core, tmp_path):
        plugin = tmp_path / "repo" / "pact-plugin"
        _write(plugin / "hooks" / "lister.py",
               "def names(root):\n    return list(root.iterdir())\n")
        _write(plugin / "tests" / "test_lists.py", "import lister\n")
        _write(plugin / "tests" / "test_plain.py", "import plugin_mod\n")
        _write(plugin / "hooks" / "plugin_mod.py", "VALUE = 1\n")
        index = core.ScanIndex(plugin)
        assert index.view("tests/test_lists.py").scans_tree
        assert not index.view("tests/test_plain.py").scans_tree


class TestATrioStemAnywhereKeepsTheTrio:
    """Any string in the closure that contains a trio stem, however it is
    built, disables the trio carve-out; production modules count too."""

    @pytest.mark.parametrize("module,named", [
        ("REPO = 'x'\nNAME = 'READ' + 'ME.md'\n", True),
        ("STEM = 'changelog'\ndef f(stem=STEM):\n    return f'{stem}.md'\n", True),
        ("def f(name):\n    return f'see {name} in Marketplace.json'\n", True),
        ('def f():\n    """Reads README.md."""\n    return 1\n', False),
        ("NAME = 'notes.md'\n", False),
    ])
    def test_a_stem_in_any_closure_string(self, core, tmp_path, module, named):
        plugin = tmp_path / "repo" / "pact-plugin"
        _write(plugin / "hooks" / "helper.py", module)
        _write(plugin / "tests" / "test_uses.py", "import helper\n")
        assert core.ScanIndex(plugin).view("tests/test_uses.py").trio_named is named


class TestTheTrioCarveOutOnTheRealIndex:
    """The trio carve-out end to end: a real ScanIndex, gather_facts and
    select, not a hand-built view."""

    MODULE = "import fcntl\n\ndef test_ok():\n    assert {literal!r}\n"

    def _run(self, core, tmp_path, literal):
        repo, plugin, _ = _git_rig(tmp_path)
        _write(repo / "CHANGELOG.md", "# changes\n")
        (plugin / "tests" / "test_slow.py").write_text(
            self.MODULE.format(literal=literal), encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "rig")
        base = _git(repo, "rev-parse", "HEAD")
        (repo / "CHANGELOG.md").write_text("# changes\n\n- one\n",
                                           encoding="utf-8")
        _git(repo, "commit", "-q", "-am", "notes")
        manifest = _facts_manifest(core)
        changed = ["CHANGELOG.md"]
        facts = core.gather_facts(repo, manifest, changed, base)
        view = facts.views["tests/test_slow.py"]
        return view, core.select(core.discover(repo), manifest, changed, "ok",
                                 facts)

    def test_a_test_naming_a_trio_file_comes_back_on_a_trio_change(
            self, core, tmp_path):
        view, result = self._run(core, tmp_path, "CHANGELOG.md")
        assert view.trio_named
        assert _reasons(result) == [("tests/test_slow.py", "unproven_reach")]

    def test_a_test_naming_none_stays_out_on_a_trio_change(self, core,
                                                          tmp_path):
        view, result = self._run(core, tmp_path, "unrelated")
        assert not view.trio_named and not view.scans_tree
        assert core.broad_reasons(view, core.ChangeFacts(
            views={}, value_inert=frozenset(), conftest_verdicts={},
            conftest_imported=frozenset())), "the rig is not broad"
        assert result.added_back == ()


class TestTheTwoN7ProbesAreBroad:
    """C2: the two shapes that escaped the shape-specific rules."""

    def test_a_git_toplevel_root_joined_to_a_workflow_is_broad(
            self, core, tmp_path):
        sites = _classify(core, tmp_path,
                          "import subprocess\nfrom pathlib import Path\n"
                          "def test_x():\n"
                          "    root = Path(subprocess.check_output(\n"
                          "        ['git', 'rev-parse', '--show-toplevel'],\n"
                          "        text=True).strip())\n"
                          "    return (root / '.github' / 'workflows'"
                          " / 'tests.yml').read_text()\n")
        assert sites, "a git --show-toplevel join passed as confined"

    def test_a_rev_colon_path_literal_is_broad(self, core, tmp_path):
        sites = _classify(core, tmp_path,
                          "import subprocess\ndef test_x(tmp_path):\n"
                          "    return subprocess.run(['git', 'show',"
                          " 'HEAD:CHANGELOG.md'], cwd=tmp_path)\n")
        assert any("names a repository path 'HEAD:CHANGELOG.md'" in site
                   for site in sites), sites


class TestKnownSafeAccessIsConfined:
    """C3: the rules must not over-tighten silently."""

    @pytest.mark.parametrize("source", [
        "def test_x(tmp_path):\n    (tmp_path / 'a.txt').write_text('x')\n",
        "from pathlib import Path\nHERE = Path(__file__).resolve().parent\n"
        "def test_x():\n    return (HERE.parent / 'hooks' / 'plugin_mod.py')"
        ".read_text()\n",
        "import subprocess\nimport sys\nfrom pathlib import Path\n"
        "HOOK = Path(__file__).resolve().parents[1] / 'hooks' / 'plugin_mod.py'\n"
        "def test_x(tmp_path):\n"
        "    subprocess.run([sys.executable, str(HOOK)], cwd=tmp_path)\n",
        "import subprocess\ndef test_x(tmp_path):\n"
        "    subprocess.run(['git', '-C', str(tmp_path), 'init'])\n",
        "import tempfile\nfrom pathlib import Path\ndef test_x():\n"
        "    with tempfile.TemporaryDirectory() as d:\n"
        "        (Path(d) / 'x').write_text('y')\n",
        "import re\ndef test_x():\n    return re.match('a', 'a').group(0)\n",
        # A literal that names a plugin path which ALSO exists at the
        # repository root is a plugin path.
        "def test_x():\n    assert 'hooks/plugin_mod.py'\n",
    ])
    def test_a_known_safe_access_is_confined(self, core, tmp_path, source):
        assert _classify(core, tmp_path, source, extra={
            "../hooks/plugin_mod.py": ""}) == ()

    def test_another_modules_file_is_placed_through_its_import(
            self, core, tmp_path):
        """Path(mod.__file__).parent is the module's directory, so a scan
        from it has that root, not the whole plugin."""
        plugin = tmp_path / "repo" / "pact-plugin"
        _write(plugin / "hooks" / "mod.py", "")
        _write(plugin / "tests" / "test_reader.py",
               "import mod\nfrom pathlib import Path\n"
               "ROOT = Path(mod.__file__).resolve().parent\n"
               "def test_x():\n    return list(ROOT.rglob('*.py'))\n")
        scan = core.ScanIndex(plugin).scan("tests/test_reader.py")
        assert scan.scanner_roots == frozenset({"hooks"})

    def test_a_climb_above_the_plugin_is_not_confined(self, core, tmp_path):
        sites = _classify(core, tmp_path,
                          "from pathlib import Path\ndef test_x():\n"
                          "    return (Path(__file__).parents[2] / 'CHANGELOG.md')"
                          ".read_text()\n")
        assert sites

    @pytest.mark.parametrize("walk", [
        "for base in Path(__file__).resolve().parents:\n"
        "        if (base / '.claude-plugin').exists():\n            return base",
        "return Path('/x') in Path(__file__).parents",
    ])
    def test_a_walk_over_every_ancestor_is_not_confined(
            self, core, tmp_path, walk):
        sites = _classify(core, tmp_path,
                          f"from pathlib import Path\ndef test_x():\n    {walk}\n")
        assert sites


class TestProductionClimbsStayBroad:
    """C6: production code that climbs out of the plugin keeps an exclusion
    broad; the test-side rules do not judge shipped modules."""

    @pytest.mark.parametrize("climb,why", [
        ("ROOT = Path(__file__).resolve().parents[2]\n",
         "climbs above the plugin"),
        ("ROOT = Path(__file__).parent / '..' / '..'\n",
         "climbs above the plugin"),
        ("DEPTH = 2\nROOT = Path(__file__).parents[DEPTH]\n",
         "unresolved climb"),
        ("ROOT = [p for p in Path(__file__).parents]\n",
         "walks every ancestor"),
    ])
    def test_a_production_climb_is_a_broad_reason(
            self, core, tmp_path, climb, why):
        plugin = tmp_path / "repo" / "pact-plugin"
        _write(plugin / "hooks" / "climber.py",
               "from pathlib import Path\n" + climb)
        _write(plugin / "tests" / "test_uses.py", "import climber\n")
        index = core.ScanIndex(plugin)
        view = index.view("tests/test_uses.py")
        facts = core.ChangeFacts(views={}, value_inert=frozenset(),
                                 conftest_verdicts={},
                                 conftest_imported=frozenset())
        reasons = core.broad_reasons(view, facts)
        assert any("production climb" in reason and why in reason
                   for reason in reasons), reasons

    def test_a_production_climb_inside_the_plugin_is_not_one(
            self, core, tmp_path):
        plugin = tmp_path / "repo" / "pact-plugin"
        _write(plugin / "hooks" / "climber.py",
               "from pathlib import Path\n"
               "ROOT = Path(__file__).resolve().parents[0] / 'shared'\n")
        assert core.ScanIndex(plugin).scan("hooks/climber.py").repo_reach == ()

    def test_a_reviewed_test_side_climb_is_not_a_production_climb(
            self, core, tmp_path):
        """A climb in TEST code is a confinement site a review can clear;
        only production climbs are unreviewable broad reasons."""
        plugin = tmp_path / "repo" / "pact-plugin"
        _write(plugin / "tests" / "test_climbs.py",
               "from pathlib import Path\n"
               "ROOT = Path(__file__).resolve().parents[2]\n"
               "def test_x():\n    assert (ROOT / 'x').exists() or True\n")
        view = core.ScanIndex(plugin).view("tests/test_climbs.py")
        facts = core.ChangeFacts(views={}, value_inert=frozenset(),
                                 conftest_verdicts={},
                                 conftest_imported=frozenset(),
                                 reviewed=frozenset({"tests/test_climbs.py"}))
        assert view.unproven, "the climb was not flagged at all"
        assert core.broad_reasons(view, facts) == ()

    def test_shipped_code_is_not_judged_by_the_test_side_rules(
            self, core, tmp_path):
        plugin = tmp_path / "repo" / "pact-plugin"
        _write(plugin / "hooks" / "reader.py",
               'import os\nPATH = ".github/x.yml"\n'
               "def f():\n    return os.getcwd()\n")
        scan = core.ScanIndex(plugin).scan("hooks/reader.py")
        assert scan.unproven == () and scan.repo_reach == ()


class TestBroadSelection:
    """C7: a broad exclusion comes back on any change except value-inert
    keys and the bump trio; a confined one keeps the closure rules."""

    BROAD = ("tests/test_slow.py", ("3:unclassified import fcntl",))

    def _views(self, core, trio_named=False, scans_tree=False):
        return {"tests/test_slow.py": _view(
            core, closure=("tests/test_slow.py",), unproven=(self.BROAD,),
            trio_named=trio_named, scans_tree=scans_tree)}

    @pytest.mark.parametrize("changed", [
        "pact-plugin/hooks/unrelated.py", ".github/workflows/x.yml",
        "pact-plugin/commands/x.md",
    ])
    def test_any_non_trio_change_adds_a_broad_exclusion_back(
            self, core, changed):
        result = _select(core, changed=[changed],
                         facts={"views": self._views(core)})
        assert _reasons(result) == [("tests/test_slow.py", "unproven_reach")]
        assert result.added_back[0].evidence.startswith("tests/test_slow.py")

    def test_a_trio_only_change_adds_nothing_back(self, core):
        result = _select(core, changed=list(core.BUMP_TRIO),
                         facts={"views": self._views(core)})
        assert result.added_back == ()

    def test_the_trio_counts_when_the_test_names_a_trio_file(self, core):
        result = _select(core, changed=["CHANGELOG.md"],
                         facts={"views": self._views(core, trio_named=True)})
        assert _reasons(result) == [("tests/test_slow.py", "unproven_reach")]

    def test_the_trio_counts_when_the_closure_scans_a_tree(self, core):
        """A scan can reach a trio file that no literal names."""
        result = _select(core, changed=["README.md"],
                         facts={"views": self._views(core, scans_tree=True)})
        assert _reasons(result) == [("tests/test_slow.py", "unproven_reach")]

    def test_a_confined_scanning_exclusion_still_ignores_the_trio(self, core):
        view = _view(core, closure=("tests/test_slow.py",), scans_tree=True)
        result = _select(core, changed=list(core.BUMP_TRIO),
                         facts={"views": {"tests/test_slow.py": view}})
        assert result.added_back == ()

    def test_a_value_inert_bump_adds_nothing_back(self, core):
        path = "pact-plugin/.claude-plugin/plugin.json"
        result = _select(core, changed=[path], facts={
            "views": self._views(core), "value_inert": (path,)})
        assert result.added_back == ()

    def test_a_confined_exclusion_ignores_an_outside_change(self, core):
        result = _select(core, changed=[".github/workflows/x.yml"])
        assert result.added_back == ()

    def test_a_matching_review_makes_the_module_confined(self, core):
        result = _select(core, changed=[".github/workflows/x.yml"], facts={
            "views": self._views(core), "reviewed": ("tests/test_slow.py",)})
        assert result.added_back == ()

    @pytest.mark.parametrize("requested,added", [(True, True), (False, False)])
    def test_a_fixture_review_extra_read_follows_the_request(
            self, core, requested, added):
        """A 'conftest::fixture' key is never a closure path; its reads
        apply to the exclusions that request the fixture."""
        key = "tests/conftest.py::store"
        view = _view(core, closure=("tests/test_slow.py",),
                     names=("store",) if requested else (),
                     unproven=(((key, ("9:unproven open()",)),)))
        result = _select(core, changed=["pact-plugin/tests/data/x.bin"], facts={
            "views": {"tests/test_slow.py": view}, "reviewed": (key,),
            "review_reads": ((key, ("pact-plugin/tests/data/**",)),)})
        assert _reasons(result) == ([("tests/test_slow.py",
                                      "review_extra_read")] if added else [])

    def test_extra_reads_add_a_reviewed_exclusion_back(self, core):
        result = _select(core, changed=["pact-plugin/tests/data/x.bin"], facts={
            "views": self._views(core), "reviewed": ("tests/test_slow.py",),
            "review_reads": (("tests/test_slow.py",
                              ("pact-plugin/tests/data/**",)),)})
        assert _reasons(result) == [("tests/test_slow.py",
                                     "review_extra_read")]


class TestReachReviews:
    """C8: a review is bound to its module's bytes at runtime."""

    def _rig(self, tmp_path, sha=None, extra_keys=None):
        root, plugin, document = _build_rig(tmp_path)
        module = plugin / "tests" / "test_slow_0.py"
        digest = __import__("hashlib").sha256(module.read_bytes()).hexdigest()
        review = {"sha256": sha or digest, "reason": "reads only tmp_path",
                  "extra_reads": []}
        review.update(extra_keys or {})
        document["reach_reviews"] = {"tests/test_slow_0.py": review}
        return root, plugin, _write_manifest(root, document)

    def test_a_matching_review_counts(self, core, tmp_path):
        root, plugin, path = self._rig(tmp_path)
        manifest = core.load_manifest(path)
        reviewed, _ = core.current_reviews(plugin, manifest)
        assert reviewed == frozenset({"tests/test_slow_0.py"})

    def test_an_edited_module_is_unproven_again(self, core, tmp_path):
        root, plugin, path = self._rig(tmp_path)
        manifest = core.load_manifest(path)
        (plugin / "tests" / "test_slow_0.py").write_text(
            "def test_ok():\n    assert 1\n", encoding="utf-8")
        reviewed, _ = core.current_reviews(plugin, manifest)
        assert reviewed == frozenset()

    def test_an_unknown_review_key_is_a_manifest_error(self, core, tmp_path):
        root, plugin, path = self._rig(tmp_path, extra_keys={"surprise": 1})
        with pytest.raises(core.ManifestError) as excinfo:
            core.load_manifest(path)
        assert "unknown key 'surprise'" in "\n".join(excinfo.value.errors)

    @pytest.mark.parametrize("sha", ["abc", "G" * 64])
    def test_a_malformed_sha_is_a_manifest_error(self, core, tmp_path, sha):
        root, plugin, path = self._rig(tmp_path, sha=sha)
        with pytest.raises(core.ManifestError):
            core.load_manifest(path)


class TestFixtureReviews:
    """C8 at fixture grain: a 'module::function' review is bound to the
    function's source and every same-file name it uses, not the file."""

    CONFTEST = (
        "import pytest\n"
        "HELPER_ROOT = 'store'\n"
        "def _helper(base):\n    return base / HELPER_ROOT\n"
        "@pytest.fixture\n"
        "def store(tmp_path):\n    return _helper(tmp_path)\n"
        "@pytest.fixture\n"
        "def unrelated():\n    return 1\n"
    )

    def test_an_unrelated_edit_keeps_the_review(self, core):
        before = core.fixture_digest(self.CONFTEST, "store")
        after = core.fixture_digest(
            self.CONFTEST.replace("return 1", "return 2"), "store")
        assert before is not None and before == after

    @pytest.mark.parametrize("edit", [
        ("return _helper(tmp_path)", "return _helper(tmp_path) or 0"),  # body
        ("return base / HELPER_ROOT", "return base"),                    # helper
        ("HELPER_ROOT = 'store'", "HELPER_ROOT = '..'"),                 # constant
        ("@pytest.fixture\ndef store", "@pytest.fixture(scope='session')\ndef store"),
    ])
    def test_an_edit_the_fixture_depends_on_voids_the_review(self, core, edit):
        before = core.fixture_digest(self.CONFTEST, "store")
        changed = self.CONFTEST.replace(*edit, 1)
        assert changed != self.CONFTEST
        assert core.fixture_digest(changed, "store") != before

    def test_retargeting_an_import_the_fixture_uses_voids_the_review(
            self, core):
        source = ("import pytest\nfrom shared.paths import get_root as root\n"
                  "@pytest.fixture\ndef where():\n    return root()\n")
        before = core.fixture_digest(source, "where")
        retargeted = source.replace("get_root as root", "get_home as root")
        assert core.fixture_digest(retargeted, "where") != before

    def test_a_missing_function_has_no_digest(self, core):
        assert core.fixture_digest(self.CONFTEST, "absent") is None

    def test_a_review_of_a_missing_function_or_module_degrades(
            self, core, tmp_path):
        """A deleted or renamed reviewed fixture or module does not stop the
        loader: like a stale hash, the review just stops matching."""
        root, plugin, document = _build_rig(tmp_path)
        _write(plugin / "tests" / "conftest.py", self.CONFTEST)
        digest = core.fixture_digest(self.CONFTEST, "store")
        document["reach_reviews"] = {
            "tests/conftest.py::store": {"sha256": digest, "reason": "tmp only",
                                         "extra_reads": []},
            "tests/conftest.py::absent": {"sha256": digest, "reason": "x",
                                          "extra_reads": []},
            "tests/test_renamed_away.py": {"sha256": digest, "reason": "x",
                                           "extra_reads": []}}
        manifest = core.load_manifest(_write_manifest(root, document))
        reviewed, _ = core.current_reviews(plugin, manifest)
        assert reviewed == frozenset({"tests/conftest.py::store"})

    @pytest.mark.parametrize("key", ["tests/conftest.py::", "tests/x.txt",
                                     "tests/conftest.py::not-a-name"])
    def test_a_malformed_review_key_is_still_an_error(self, core, tmp_path,
                                                      key):
        root, plugin, document = _build_rig(tmp_path)
        document["reach_reviews"] = {key: {
            "sha256": "0" * 64, "reason": "x", "extra_reads": []}}
        with pytest.raises(core.ManifestError):
            core.load_manifest(_write_manifest(root, document))

    def test_a_current_fixture_review_clears_only_that_fixture(
            self, core, tmp_path):
        root, plugin, document = _build_rig(tmp_path)
        _write(plugin / "tests" / "conftest.py", self.CONFTEST)
        document["reach_reviews"] = {"tests/conftest.py::store": {
            "sha256": core.fixture_digest(self.CONFTEST, "store"),
            "reason": "tmp only", "extra_reads": []}}
        manifest = core.load_manifest(_write_manifest(root, document))
        reviewed, _ = core.current_reviews(plugin, manifest)
        assert reviewed == frozenset({"tests/conftest.py::store"})
        view = _view(core, closure=("tests/test_slow.py",), unproven=(
            ("tests/conftest.py::store", ("6:x",)),
            ("tests/conftest.py::unrelated", ("9:y",))))
        facts = core.ChangeFacts(views={}, value_inert=frozenset(),
                                 conftest_verdicts={},
                                 conftest_imported=frozenset(),
                                 reviewed=reviewed)
        assert core.broad_reasons(view, facts) == (
            "tests/conftest.py::unrelated:9:y",)
        (plugin / "tests" / "conftest.py").write_text(
            self.CONFTEST.replace("return _helper(tmp_path)",
                                  "return tmp_path"), encoding="utf-8")
        reviewed_after, _ = core.current_reviews(plugin, manifest)
        assert reviewed_after == frozenset()


class TestRequestedConftestFixtures:
    """A requested (non-autouse) conftest fixture is judged with the test;
    autouse fixtures are the pinned isolation layer."""

    def test_a_requested_fixture_with_an_unproven_site_makes_it_broad(
            self, core, tmp_path):
        plugin = tmp_path / "repo" / "pact-plugin"
        _write(plugin / "tests" / "conftest.py",
               "import pytest\n@pytest.fixture\n"
               "def home_reader():\n    import os\n"
               "    return os.environ['HOME']\n"
               "@pytest.fixture(autouse=True)\n"
               "def _isolate(monkeypatch):\n    import os\n"
               "    return os.environ['HOME']\n")
        _write(plugin / "tests" / "test_a.py",
               "def test_x(home_reader):\n    assert home_reader\n")
        # Naming the autouse fixture (usefixtures) does not pull it in: the
        # autouse isolation layer is pinned separately.
        _write(plugin / "tests" / "test_b.py",
               "import pytest\n@pytest.mark.usefixtures('_isolate')\n"
               "def test_x():\n    pass\n")
        index = core.ScanIndex(plugin)
        assert [module for module, _ in index.view("tests/test_a.py").unproven] == [
            "tests/conftest.py::home_reader"]
        assert index.view("tests/test_b.py").unproven == ()
