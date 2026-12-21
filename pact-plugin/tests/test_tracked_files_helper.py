"""Regression arms for fixtures/tracked_files.py population selection.

The helper's only unsafe branch is the filesystem fallback: it must serve a
gitless export and must refuse when the absence of git hides a real checkout.

``tracked_files`` and ``tracked_glob`` refuse a directory or pattern that is
blank or not a string before they ask git; ``.`` stays the request for a
repository's root.

A census directory the layout does not ship is answered by
``census_directory``, from the plugin directory's name. One arm drives it
in both layouts, and another runs the five census modules in a copy of the
plugin that ships no templates/.
"""

import io
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import xml.etree.ElementTree as ElementTree

import pytest

from fixtures.tracked_files import census_directory, tracked_files, tracked_glob
from helpers import CHILD_PYTHON, env_without_pytest_vars


def _repo(root):
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
    (root / "tracked.md").write_text("tracked\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "tracked.md"],
                   check=True, capture_output=True)
    return root


def _git_absent(monkeypatch):
    real_run = subprocess.run

    def fake_run(command, *args, **kwargs):
        if command and command[0] == "git":
            raise FileNotFoundError(2, "No such file or directory", "git")
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", fake_run)


def test_gitless_worktree_refuses_the_filesystem_fallback(tmp_path, monkeypatch):
    root = _repo(tmp_path / "repo")
    (root / "untracked.md").write_text("untracked\n", encoding="utf-8")
    _git_absent(monkeypatch)
    with pytest.raises(AssertionError, match="refusing the filesystem fallback"):
        tracked_files(root, ".", "*.md")


def test_gitless_export_still_uses_the_filesystem_fallback(tmp_path, monkeypatch):
    export = tmp_path / "export"
    export.mkdir()
    (export / "a.md").write_text("a\n", encoding="utf-8")
    _git_absent(monkeypatch)
    assert tracked_files(export, ".", "*.md") == [export / "a.md"]


def test_absolute_known_member_matches_a_relative_root(tmp_path, monkeypatch):
    root = _repo(tmp_path / "relative-repo")
    monkeypatch.chdir(tmp_path)
    relative = root.relative_to(tmp_path)
    # The root is made absolute before use, so returned paths are absolute and
    # the injected member stays comparable to them.
    assert tracked_files(relative, ".", "*.md",
                         known_member=str(root / "tracked.md")) == [
                             root / "tracked.md"]


def test_relative_root_below_a_checkout_still_refuses(tmp_path, monkeypatch):
    """A relative root's parents stop at the process cwd, so the .git marker
    walk must see the real checkout root: the root is made absolute first."""
    root = _repo(tmp_path / "repo")
    sub = root / "sub"
    sub.mkdir()
    (sub / "untracked.md").write_text("x\n", encoding="utf-8")
    _git_absent(monkeypatch)
    monkeypatch.chdir(sub)
    with pytest.raises(AssertionError, match="refusing the filesystem fallback"):
        tracked_files(Path("."), ".", "*.md")


def test_broken_git_dir_with_git_present_refuses(tmp_path):
    """git spawns but cannot answer for a broken .git directory: the marker
    still gates the fallback, so the population refuses rather than widening
    to untracked files."""
    root = tmp_path / "broken"
    (root / "agents").mkdir(parents=True)
    (root / "agents" / "a.md").write_text("x\n", encoding="utf-8")
    (root / ".git").mkdir()
    (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="refusing the filesystem fallback"):
        tracked_files(root, "agents", "*.md")


def test_unreadable_index_refuses_to_widen(tmp_path):
    """rev-parse succeeds but ls-files errors on a corrupt index: the
    population is refused, never widened to the filesystem."""
    root = _repo(tmp_path / "repo")
    (root / "untracked.md").write_text("u\n", encoding="utf-8")
    (root / ".git" / "index").write_bytes(b"\x00corrupt")
    with pytest.raises(AssertionError, match="Refusing to widen"):
        tracked_files(root, ".", "*.md")


def test_copy_inside_an_unrelated_repository_uses_the_fallback(tmp_path):
    """The supported install shape: a checkout-free copy with no .git inside a
    dotfiles-style repo. git ls-files succeeds against the OUTER index and
    finds nothing under the copy, which must not read as an empty checkout."""
    home = tmp_path / "home"
    subprocess.run(["git", "init", "-q", str(home)], check=True,
                   capture_output=True)
    copy = home / ".claude" / "plugins" / "cache" / "PACT" / "installed"
    (copy / "agents").mkdir(parents=True)
    (copy / "agents" / "x.md").write_text("x\n", encoding="utf-8")
    assert tracked_files(copy, "agents", "*.md") == [copy / "agents" / "x.md"]


def test_tracked_subdirectory_keeps_its_index_answer(tmp_path):
    """Only a root the enclosing repository tracks NOTHING under may fall back.
    A tracked subdirectory whose query matches nothing stays an empty index
    population, so an untracked needle cannot join."""
    root = _repo(tmp_path / "repo")
    sub = root / "sub"
    sub.mkdir()
    (sub / "tracked.md").write_text("t\n", encoding="utf-8")
    (sub / "untracked.py").write_text("u\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "sub/tracked.md"],
                   check=True, capture_output=True)
    with pytest.raises(AssertionError, match="empty tracked population"):
        tracked_files(sub, ".", "*.py")


def test_missing_root_is_an_assertion_error(tmp_path):
    with pytest.raises(AssertionError, match="not a directory"):
        tracked_files(tmp_path / "missing", ".", "*.md")


def test_gitless_export_locates_a_bare_double_star_population(tmp_path):
    """Path.glob("**") yields only directories, so bare ** must use rglob.

    A real ``git archive`` export, not a monkeypatched missing binary: git is
    present and positively reports no repository, which is the measured shape.
    """
    source = _repo(tmp_path / "repo")
    (source / "pkg" / "sub").mkdir(parents=True)
    (source / "pkg" / "a.md").write_text("a\n", encoding="utf-8")
    (source / "pkg" / "sub" / "b.md").write_text("b\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(source), "add", "-A"],
                   check=True, capture_output=True)
    tree = subprocess.run(["git", "-C", str(source), "write-tree"],
                          check=True, capture_output=True, text=True).stdout.strip()
    archive = subprocess.run(
        ["git", "-C", str(source), "archive", "--format=tar", tree],
        check=True, capture_output=True).stdout
    export = tmp_path / "export"
    export.mkdir()
    with tarfile.open(fileobj=io.BytesIO(archive)) as payload:
        payload.extractall(export, filter="data")
    assert not (export / ".git").exists()
    assert tracked_glob(export, "pkg/**") == [
        export / "pkg" / "a.md", export / "pkg" / "sub" / "b.md"]


def test_non_utf8_tracked_filename_is_enumerated(tmp_path):
    root = _repo(tmp_path / "repo")
    name = os.fsdecode(b"caf\xe9.md")
    (root / name).write_bytes(b"x")
    subprocess.run(["git", "-C", str(root), "add", "-A"],
                   check=True, capture_output=True)
    assert root / name in tracked_files(root, ".", "*.md")


def test_known_member_control_does_not_follow_symlinks(tmp_path):
    """An untracked symlink to a tracked file must not satisfy the control."""
    root = _repo(tmp_path / "repo")
    (root / "link.md").symlink_to("tracked.md")
    with pytest.raises(AssertionError, match="known member missing"):
        tracked_files(root, ".", "*.md", known_member="link.md")


def test_literal_directory_with_glob_characters_is_not_a_pattern(tmp_path):
    root = tmp_path / "repo"
    (root / "star*dir").mkdir(parents=True)
    (root / "starsXdir").mkdir()
    (root / "star*dir" / "a.md").write_text("a\n", encoding="utf-8")
    (root / "starsXdir" / "b.md").write_text("b\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(root)],
                   check=True, capture_output=True)
    subprocess.run(["git", "-C", str(root), "add", "-A"],
                   check=True, capture_output=True)
    assert tracked_files(root, "star*dir", "*.md") == [root / "star*dir" / "a.md"]
    assert tracked_files(root, "star*dir") == [root / "star*dir" / "a.md"]


def test_dangling_git_entry_refuses_the_filesystem_fallback(tmp_path, monkeypatch):
    """A broken .git symlink is still a checkout marker, not a gitless export."""
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / ".git").symlink_to(tmp_path / "missing-gitdir")
    (broken / "untracked.md").write_text("x\n", encoding="utf-8")
    _git_absent(monkeypatch)
    with pytest.raises(AssertionError, match="refusing the filesystem fallback"):
        tracked_files(broken, ".", "*.md")


def test_in_root_symlinks_still_enumerate(tmp_path):
    """Containment must not drop legitimate in-root symlinks: only a target
    that resolves outside the export is refused."""
    export = tmp_path / "export"
    real = export / "real"
    real.mkdir(parents=True)
    (real / "a.md").write_text("a\n", encoding="utf-8")
    (export / "alias").symlink_to(real, target_is_directory=True)
    assert tracked_files(export, "alias", "*.md") == [
        export / "alias" / "a.md"]


def test_symlinked_scan_root_must_stay_inside_the_export(tmp_path):
    export = tmp_path / "export"
    outside = tmp_path / "outside"
    export.mkdir()
    outside.mkdir()
    (outside / "secret.md").write_text("secret\n", encoding="utf-8")
    (export / "pkg").symlink_to(outside, target_is_directory=True)
    with pytest.raises(AssertionError, match="escapes the repository"):
        tracked_files(export, "pkg", "*.md")


def test_file_symlink_escaping_the_export_is_refused(tmp_path):
    export = tmp_path / "export"
    outside = tmp_path / "outside"
    export.mkdir()
    outside.mkdir()
    (outside / "secret.md").write_text("secret\n", encoding="utf-8")
    (export / "link.md").symlink_to(outside / "secret.md")
    (export / "a.md").write_text("a\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="outside the repository root"):
        tracked_files(export, ".", "*.md")


def _plugin_repo(root):
    """A plugin directory with tracked Markdown in three directories, one of
    them nested, and an empty fourth one."""
    subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
    for name in ("agents", "skills/pact-memory", "templates"):
        directory = root / "pact-plugin" / name
        directory.mkdir(parents=True)
        (directory / "a.md").write_text("a\n", encoding="utf-8")
    (root / "pact-plugin" / "reference").mkdir()
    subprocess.run(["git", "-C", str(root), "add", "--", "pact-plugin"],
                   check=True, capture_output=True)
    return root


def _count_git_calls(monkeypatch):
    """Record every git invocation made from here on."""
    git_calls = []
    real_run = subprocess.run

    def counting_run(command, *args, **kwargs):
        if command and command[0] == "git":
            git_calls.append(command)
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", counting_run)
    return git_calls


def test_the_git_call_counter_records_a_call_that_reaches_git(tmp_path, monkeypatch):
    """The control for every arm below that asserts git was not asked.

    Those arms read one list. If the counter recorded nothing, each would
    pass while git is asked. So: a populated repository, a call that must
    reach git, and that git call in the counter.
    """
    root = _plugin_repo(tmp_path / "repo")
    git_calls = _count_git_calls(monkeypatch)

    found = tracked_files(root, "pact-plugin/agents")

    assert found == [root / "pact-plugin" / "agents" / "a.md"]
    assert len(git_calls) == 1, git_calls
    assert git_calls[0][:3] == ["git", "ls-files", "-z"], git_calls[0]
    assert git_calls[0][-1].endswith("pact-plugin/agents"), git_calls[0]


def test_files_answers_a_file_path_and_refuses_a_pattern_it_cannot_answer(
        tmp_path):
    """An entry may name a file. ``tracked_files`` returns it, and refuses a
    pattern that no entry answers."""
    root = _plugin_repo(tmp_path / "repo")
    readme = root / "pact-plugin" / "README.md"
    readme.write_text("readme\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "--", "pact-plugin/README.md"],
                   check=True, capture_output=True)

    assert tracked_files(root, "pact-plugin/README.md") == [readme]
    with pytest.raises(AssertionError, match="empty tracked population"):
        tracked_files(root, "pact-plugin/README.md", "**")


def test_allow_empty_answers_with_nothing_where_the_default_refuses(tmp_path):
    """The one switch that answers instead of refusing. A directory with no
    tracked file is refused by default; a caller that asks for an empty
    answer gets exactly that, and nothing else changes."""
    root = _plugin_repo(tmp_path / "repo")
    with pytest.raises(AssertionError, match="empty tracked population"):
        tracked_files(root, "pact-plugin/reference", "**")
    assert tracked_files(
        root, "pact-plugin/reference", "**", allow_empty=True) == []
    assert tracked_files(root, "pact-plugin/agents", "**", allow_empty=True) == [
        root / "pact-plugin" / "agents" / "a.md"]


_NO_DIRECTORY = pytest.mark.parametrize(
    "entry", ["", "  ", "\t", None, 0, [], b"", 123, b"pact-plugin/agents",
              ["pact-plugin/agents"]],
    ids=["empty", "blank", "tab", "none", "zero", "empty-list", "empty-bytes",
         "int", "bytes", "list"])


@_NO_DIRECTORY
def test_entry_naming_no_directory_is_refused_before_git(
        tmp_path, monkeypatch, entry):
    """A blank or non-string directory is refused before git is asked.

    Left to the fixture, a falsy entry became ``.`` and the whole repository
    answered, a whitespace-only entry reached git and was refused only by its
    empty answer, and any other non-string raised TypeError from the path
    parser. The refusal comes before git is asked and names the entry.
    """
    root = _plugin_repo(tmp_path / "repo")
    git_calls = _count_git_calls(monkeypatch)

    with pytest.raises(AssertionError, match="empty tracked population") as exc_info:
        tracked_files(root, entry)
    assert git_calls == [], git_calls
    assert repr(entry) in str(exc_info.value)


def test_root_directory_is_still_answered(tmp_path):
    """``.`` names a directory, the repository's root, so it stays a request
    and is answered with the whole tracked tree."""
    root = _plugin_repo(tmp_path / "repo")
    everything = sorted(
        root / "pact-plugin" / name / "a.md"
        for name in ("agents", "skills/pact-memory", "templates"))

    assert tracked_files(root, ".") == everything
    assert tracked_glob(root, ".") == everything


def _plugin_tree_in(tmp_path, layout):
    """The plugin tree of ``_plugin_repo`` in each layout git can meet it in."""
    if layout == "checkout":
        return _plugin_repo(tmp_path / "repo")
    if layout == "copy-inside-unrelated-repository":
        home = tmp_path / "home"
        subprocess.run(["git", "init", "-q", str(home)], check=True,
                       capture_output=True)
        root = home / ".claude" / "plugins" / "cache" / "PACT" / "installed"
    else:
        root = tmp_path / "export"
    for name in ("agents", "skills/pact-memory", "templates"):
        directory = root / "pact-plugin" / name
        directory.mkdir(parents=True)
        (directory / "a.md").write_text("a\n", encoding="utf-8")
    return root


_NO_PATTERN = pytest.mark.parametrize(
    "pattern", ["", "  ", 0], ids=["empty", "blank", "non-string"])


@_NO_PATTERN
@pytest.mark.parametrize("layout", [
    "checkout", "gitless-tree", "copy-inside-unrelated-repository"])
def test_pattern_naming_nothing_is_refused_before_git_in_every_layout(
        tmp_path, monkeypatch, pattern, layout):
    """A pattern that is blank or not a string has one behaviour in every
    layout: refused before git is asked.

    Left to the fixture, an empty pattern was answered in a checkout, as the
    directory without a pattern, and raised ValueError from the path globber in
    a gitless tree or a copy inside an unrelated repository; a whitespace-only
    pattern reached git and was refused only by its empty answer; a non-string
    pattern raised TypeError from the path parser. None stays the request for a
    whole directory.
    """
    root = _plugin_tree_in(tmp_path, layout)
    git_calls = _count_git_calls(monkeypatch)

    with pytest.raises(AssertionError, match="empty tracked population") as exc_info:
        tracked_files(root, "pact-plugin/agents", pattern)
    assert git_calls == [], git_calls
    assert repr(pattern) in str(exc_info.value)


# None is refused by tracked_glob and is a whole-directory request for
# tracked_files, so it belongs to this list and not to the one above.
_NO_GLOB_PATTERN = pytest.mark.parametrize(
    "pattern", ["", "  ", 0, None],
    ids=["empty", "blank", "non-string", "none"])


@_NO_GLOB_PATTERN
def test_glob_naming_no_path_is_refused_before_git(tmp_path, monkeypatch, pattern):
    """``tracked_glob`` splits its pattern into a directory and a tail. An
    empty pattern has no parts, so it asked ``tracked_files`` for ``.`` — the
    whole repository — where a whitespace-only one was refused late, and a
    non-string one or None raised TypeError."""
    root = _plugin_repo(tmp_path / "repo")
    git_calls = _count_git_calls(monkeypatch)

    with pytest.raises(AssertionError, match="empty tracked population") as exc_info:
        tracked_glob(root, pattern)
    assert git_calls == [], git_calls
    assert repr(pattern) in str(exc_info.value)


def _answering(ask):
    """Run ``ask``; a skip escaping it is reported as the failure it hides."""
    try:
        return ask()
    except pytest.skip.Exception as exc:
        raise AssertionError(f"skipped instead of answering: {exc}") from exc


def test_absent_census_directory_raises_in_the_checkout_and_skips_elsewhere(
        tmp_path):
    """A directory the layout does not ship is answered from the plugin
    directory's name: the dev checkout raises, an installed layout skips and
    names the directory, and a shipped directory is returned as it is."""
    checkout = tmp_path / "pact-plugin"
    checkout.mkdir()
    with pytest.raises(
            AssertionError, match="the dev checkout ships no templates/ directory"):
        _answering(lambda: census_directory(checkout, "templates"))

    install = tmp_path / "PACT" / "installed"
    (install / "agents").mkdir(parents=True)
    with pytest.raises(
            pytest.skip.Exception,
            match=f"installed layout {re.escape(str(install))} ships no 'templates'"):
        census_directory(install, "templates")
    assert _answering(lambda: census_directory(install, "agents")) == install / "agents"


_PLUGIN_ROOT = Path(__file__).resolve().parent.parent

# The modules whose census is the six directories.
_CENSUS_MODULES = (
    "tests/test_skills_structure.py",
    "tests/test_planning_artifact_scrub.py",
    "tests/test_agent_memory_leaf_construction.py",
    "tests/test_prose_root_gate.py",
    "tests/test_test_run_scope_pins.py",
)
# The arms that ask census_directory for templates/, as module::test. Eight
# failed before the rule and three more passed without scanning the directory.
_TEMPLATE_ARMS = frozenset({
    "test_planning_artifact_scrub::test_census_reaches_each_loaded_directory[templates]",
    "test_planning_artifact_scrub::TestPlanningArtifactScrub::test_directory_is_clean[templates]",
    "test_planning_artifact_scrub::TestPlanningArtifactScrub::test_no_unmatched_block_markers[templates]",
    "test_agent_memory_leaf_construction::test_census_reaches_every_loaded_directory",
    "test_agent_memory_leaf_construction::test_no_shipped_file_constructs_an_agent_memory_leaf",
    "test_prose_root_gate::test_arm1_allowlist_is_exact_in_both_directions",
    "test_prose_root_gate::test_arm2_finds_no_unallowlisted_home_join",
    "test_prose_root_gate::test_arm3_finds_no_bare_config_root",
    "test_prose_root_gate::test_config_dir_is_defined_where_it_is_used",
    "test_prose_root_gate::test_each_config_dir_definition_matches_its_reader",
    "test_prose_root_gate::test_control_scan_population_is_non_empty",
    "test_prose_root_gate::test_census_reaches_each_loaded_directory",
    "test_prose_root_gate::test_lead_task_reads_lists_every_lead_file_that_reads_a_task",
    "test_prose_root_gate::test_control_a_shell_form_read_in_an_unlisted_lead_file_reds",
    "test_prose_root_gate::test_no_shipped_markdown_carries_the_cfg_compound",
    "test_prose_root_gate::test_control_cfg_ban_population_holds_its_known_carriers",
})
_SKIP_REASON = "ships no 'templates'"
# Set, in the nested child's environment, to the nested arm's own PID. A child
# that ever collects this module sees that PID as its parent and skips the arm.
_CHILD_RUN = "PACT_CENSUS_CHILD_RUN"
# Seconds the nested run may take before it is killed.
_CHILD_TIMEOUT = 60
_SUMMARY_LINE = re.compile(
    r"^(?:(\d+) failed, )?(\d+) passed"
    r"(?:, (\d+) skipped)?(?:, (\d+) warnings?)? in [\d.]+s$", re.M)


def _outcomes(output):
    """``(failed count, passed count)`` from the child's one summary line.

    A child that printed no summary line, or more than one, reported no
    outcome: that is refused here and never read as a pass.
    """
    summaries = _SUMMARY_LINE.findall(output)
    assert len(summaries) == 1, f"expected one pytest summary line:\n{output[-3000:]}"
    failed, passed, _, _ = summaries[0]
    return int(failed or 0), int(passed)


def _skipped_arms(report):
    """{module::test: skip message} for every skipped case of a junit report."""
    skipped = {}
    for case in report.iter("testcase"):
        for outcome in case:
            if outcome.tag == "skipped":
                module = case.get("classname", "").removeprefix("tests.")
                skipped[f"{module.replace('.', '::')}::{case.get('name')}"] = (
                    outcome.get("message", ""))
    return skipped


def _child_env():
    """The nested child's environment: this process's, without its PYTEST_*
    names, and marked with this process's own PID."""
    env = env_without_pytest_vars()
    env[_CHILD_RUN] = str(os.getpid())
    return env


def _child_of_this_arm():
    """True only in a child the nested arm started: there the marker is the PID
    of the child's parent. No value a shell exports equals the shell's own PID
    unless the shell exports it on purpose."""
    return os.environ.get(_CHILD_RUN) == str(os.getppid())


def _copy_without_templates(source, destination):
    """Copy the plugin at ``source`` to ``destination`` without its
    ``templates/`` directory.

    The directory is left out as the copy is made, and only at the plugin's
    root: a directory of that name deeper in the plugin is copied. A source
    that ships no ``templates/`` is copied as it is.
    """
    source = Path(source)

    def leave_out(directory, names):
        ignored = shutil.ignore_patterns("__pycache__", ".pytest_cache")(directory, names)
        if Path(directory) == source:
            ignored.add("templates")
        return ignored

    shutil.copytree(source, destination, ignore=leave_out)


@pytest.mark.parametrize("shipped", [False, True], ids=["absent", "shipped"])
def test_the_copy_without_templates_is_built_without_removing(tmp_path, shipped):
    """The copy leaves ``templates/`` out as it is made.

    An installed layout ships no ``templates/``. A copy that removed the
    directory after it was made raised there, in the nested arm and in every
    arm that calls it. Only the plugin root's directory is left out: one of
    that name deeper in the plugin is copied.
    """
    source = tmp_path / "pact-plugin"
    for directory in ("agents", "skills/demo/templates", "templates"):
        if directory != "templates" or shipped:
            (source / directory).mkdir(parents=True)
            (source / directory / "file.md").write_text("content\n", encoding="utf-8")
    copy = tmp_path / "copy"
    _copy_without_templates(source, copy)
    copied = sorted(path.relative_to(copy).as_posix() for path in copy.rglob("*.md"))
    assert copied == ["agents/file.md", "skills/demo/templates/file.md"], copied


def test_census_modules_pass_in_an_installed_layout_without_templates(tmp_path):
    """No failures across the five census modules in a copy of the plugin that
    ships no templates/, and the arms that need the directory skip, each
    naming it.

    Before the shared rule the scrub, leaf and prose-root modules met the
    absent directory three ways: eight arms failed and three more passed
    without scanning the directory. The claim is about what the modules do as
    a whole, so it is a child pytest in a real copy; a call into them with
    patched roots shows one skip and cannot show that nothing else failed.

    A child that ever collects this module cannot start a grandchild. Its
    environment carries the PID of the process that started it, and only
    that value skips the arm. No value a shell exports skips it: a shell
    would have to export its own PID on purpose, which is not an accident
    this guards against.
    """
    if _child_of_this_arm():
        pytest.skip("this arm is already the child of its own module")
    install = tmp_path / "PACT" / "installed"
    _copy_without_templates(_PLUGIN_ROOT, install)
    report = tmp_path / "child-report.xml"
    env = _child_env()
    try:
        child = subprocess.run(
            [CHILD_PYTHON, "-m", "pytest", "-q", "-rfEs", "-p", "no:cacheprovider",
             "-p", "no:randomly", f"--junitxml={report}", *_CENSUS_MODULES],
            cwd=install, env=env, capture_output=True, text=True,
            timeout=_CHILD_TIMEOUT)
    except subprocess.TimeoutExpired as exc:
        # What the killed child printed is bytes here, although the pipes were text.
        captured = (exc.stdout or b"") + (exc.stderr or b"")
        raise AssertionError(
            f"the nested run did not finish in {exc.timeout:g} s; what the child "
            f"printed:\n{captured.decode('utf-8', 'replace')[-3000:]}") from exc
    output = child.stdout + child.stderr
    reported = output[-3000:]

    failed, passed = _outcomes(output)
    assert child.returncode == 0 and not failed, (
        f"the nested run did not pass (rc {child.returncode}):\n{reported}")
    # The floor was set with 534 arms passing in this layout, 372 of them in
    # the retirement pin's module and 96 in the scope pins'. A collection
    # error that loses either of those whole takes the count under it; a
    # lost or extra skip in the three modules below shows in the set
    # comparison.
    assert passed >= 500, f"the nested run passed only {passed}:\n{reported}"

    # The report is the child's own output, written in this arm's directory.
    assert report.is_file(), f"the nested run wrote no report:\n{reported}"
    try:
        testsuites = ElementTree.parse(report).getroot()
    except ElementTree.ParseError as exc:
        raise AssertionError(
            f"the nested run wrote a report that is not well-formed XML: {exc}\n"
            f"{reported}") from exc
    skipped = _skipped_arms(testsuites)
    templates_arms = {arm for arm in skipped if arm.split("::")[0] in {
        "test_planning_artifact_scrub", "test_agent_memory_leaf_construction",
        "test_prose_root_gate"}}
    assert templates_arms == _TEMPLATE_ARMS, (
        f"the arms skipping for templates/ changed shape:\n"
        f"  no longer skipping: {sorted(_TEMPLATE_ARMS - templates_arms)}\n"
        f"  newly skipping: {sorted(templates_arms - _TEMPLATE_ARMS)}")
    assert all(_SKIP_REASON in skipped[arm] for arm in templates_arms), {
        arm: skipped[arm] for arm in templates_arms if _SKIP_REASON not in skipped[arm]}


@pytest.mark.parametrize("line,failed,passed", [
    ("535 passed in 7.2s", 0, 535),
    ("1 failed, 535 passed in 7s", 1, 535),
    ("535 passed, 18 skipped in 7.2s", 0, 535),
    ("3 failed, 535 passed, 18 skipped in 7s", 3, 535),
    ("535 passed, 18 skipped, 1 warning in 7.2s", 0, 535),
    ("3 failed, 535 passed, 18 skipped, 2 warnings in 7s", 3, 535),
    ("535 passed, 1 warning in 7.2s", 0, 535),
], ids=["passed", "failed-passed", "passed-skipped", "failed-passed-skipped",
        "passed-skipped-warning", "failed-passed-skipped-warnings",
        "passed-warning"])
def test_each_summary_line_shape_is_read(line, failed, passed):
    """The summary line pytest prints, with each count it may leave out.

    pytest prints the outcomes in one fixed order: failed, passed, skipped,
    then deselected, xfailed, xpassed, warnings and error. Each count it does
    not have is left out, so a warnings count follows the skipped one. A
    warning raised in the nested run changes no outcome and must not read as
    a missing summary line.
    """
    assert _outcomes(f"....\n{line}\n") == (failed, passed)


@pytest.mark.parametrize("output", [
    "", "535 passed in 7.2s\n535 passed in 7.2s\n"],
    ids=["no-summary-line", "two-summary-lines"])
def test_an_output_without_exactly_one_summary_line_is_refused(output):
    """No outcome is read from a child that printed no summary line, or two."""
    with pytest.raises(AssertionError, match="expected one pytest summary line"):
        _outcomes(output)


@pytest.mark.parametrize("quoted", [
    "E       535 passed, 18 skipped in 7.2s",
    "535 passed, 18 skipped in 7.2s, then it crashed",
], ids=["text-before", "text-after"])
def test_a_summary_quoted_inside_another_line_is_not_read(quoted):
    """The summary line is a whole line: with text before it or after it, the
    line is a quote and no outcome is read from it.

    pytest prints a failing arm's message line by line behind an ``E``
    prefix. An arm that puts a child's output in its message prints that
    child's summary line there, so a run's output can hold the summary line of
    a run an arm started. Read there, it stands in for a summary line the
    child never printed of its own.
    """
    with pytest.raises(AssertionError, match="expected one pytest summary line"):
        _outcomes(f"....\n{quoted}\n")


def test_a_summary_quoted_above_the_childs_line_leaves_that_line_read():
    """The reader still reads: with the quote above the child's own summary
    line, that one is the outcome and the quote is not a second summary line.
    """
    line = "1 failed, 535 passed, 18 skipped in 7.2s"
    assert _outcomes(f"E       {line}\n{line}\n") == (1, 535)


def test_a_timed_out_nested_run_reports_what_the_child_printed(tmp_path, monkeypatch):
    """The child is killed at the timeout. What it printed reaches the parent
    as bytes, although the pipes were text, and the failure carries it decoded.

    A module the child's Python imports at startup writes one line and then
    sleeps, so the real child never reaches its tests.
    """
    module = sys.modules[__name__]
    site = tmp_path / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_bytes(
        b"import sys, time\n"
        b"sys.stdout.buffer.write(b'caf\\xc3\\xa9 TIMEOUT-MARKER\\n')\n"
        b"sys.stdout.buffer.flush()\n"
        b"time.sleep(60)\n")
    real_env = env_without_pytest_vars
    monkeypatch.setattr(module, "env_without_pytest_vars",
                        lambda: dict(real_env(), PYTHONPATH=str(site)))
    monkeypatch.setattr(module, "_CHILD_TIMEOUT", 3)

    with pytest.raises(AssertionError, match="did not finish in 3 s") as exc_info:
        _answering(lambda: test_census_modules_pass_in_an_installed_layout_without_templates(
            tmp_path))

    message = str(exc_info.value)
    assert "caf\xe9 TIMEOUT-MARKER" in message


def _passed_child(output, report=None):
    """A stand-in ``subprocess.run``: the child passed and printed ``output``,
    and its report file holds ``report`` when that is given."""
    def run(command, **kwargs):
        if report is not None:
            path = next(argument.split("=", 1)[1] for argument in command
                        if argument.startswith("--junitxml="))
            Path(path).write_bytes(report)
        return subprocess.CompletedProcess(command, 0, stdout=output, stderr="")
    return run


def _nested_failure(monkeypatch, tmp_path, fake_run):
    """The message of the failure the nested arm raises when ``subprocess.run``
    is ``fake_run``. The nested arm passing is itself the failure."""
    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(AssertionError) as exc_info:
        _answering(lambda: test_census_modules_pass_in_an_installed_layout_without_templates(
            tmp_path))
    return str(exc_info.value)


def test_a_nested_run_that_wrote_no_report_reports_what_the_child_printed(
        tmp_path, monkeypatch):
    """The child passed but left no report: its own output says what it did."""
    message = _nested_failure(monkeypatch, tmp_path, _passed_child(
        "NO-REPORT-MARKER\n535 passed, 18 skipped in 7.2s\n"))
    assert "NO-REPORT-MARKER" in message


def test_a_report_that_is_not_xml_reports_what_the_child_printed(
        tmp_path, monkeypatch):
    """The report does not parse: the failure names the parse error and
    carries the child's output."""
    message = _nested_failure(monkeypatch, tmp_path, _passed_child(
        "MALFORMED-MARKER\n535 passed, 18 skipped in 7.2s\n", b"<testsuites><broken>"))
    assert "not well-formed" in message
    assert "MALFORMED-MARKER" in message


_NESTED_ARM = test_census_modules_pass_in_an_installed_layout_without_templates.__name__


class _ChildStarted(Exception):
    """Raised by a stand-in ``subprocess.run``: the nested arm got as far as
    starting its child."""


def _stop_at_the_child(monkeypatch):
    def run(command, **kwargs):
        raise _ChildStarted
    monkeypatch.setattr(subprocess, "run", run)


def test_the_child_the_nested_arm_started_skips_it(tmp_path, monkeypatch):
    """In a child of the nested arm the marker is the PID of the parent, the
    PID this process sees as its own: the arm skips before it starts a child
    of its own."""
    monkeypatch.setenv(_CHILD_RUN, str(os.getppid()))
    _stop_at_the_child(monkeypatch)
    with pytest.raises(pytest.skip.Exception, match="child of its own module"):
        test_census_modules_pass_in_an_installed_layout_without_templates(tmp_path)


@pytest.mark.parametrize("exported", ["1", "0", "true"])
def test_no_shell_export_skips_the_nested_arm(tmp_path, monkeypatch, exported):
    """A value a shell exports is not the parent's PID: the arm runs as far as
    starting its child.

    A skip escaping the arm is turned into a failure here. Left as a skip, an
    arm that is skipped by the export it forbids reports a green run without
    itself.
    """
    monkeypatch.setenv(_CHILD_RUN, exported)
    _stop_at_the_child(monkeypatch)
    with pytest.raises(_ChildStarted):
        _answering(lambda: test_census_modules_pass_in_an_installed_layout_without_templates(
            tmp_path))


def test_a_child_that_collects_this_module_does_not_start_a_grandchild(tmp_path):
    """The guard in a real child. This process starts a child pytest on the
    nested arm with the environment the nested arm gives its own child, so the
    child's parent is this process. The child collects the arm and skips it."""
    report = tmp_path / "child-report.xml"
    child = subprocess.run(
        [CHILD_PYTHON, "-m", "pytest", "-q", "-rfEs", "-p", "no:cacheprovider",
         "-p", "no:randomly", f"--junitxml={report}",
         f"tests/{Path(__file__).name}::{_NESTED_ARM}"],
        cwd=_PLUGIN_ROOT, env=_child_env(), capture_output=True, text=True,
        timeout=_CHILD_TIMEOUT)
    output = child.stdout + child.stderr
    assert child.returncode == 0 and report.is_file(), (
        f"the child did not finish cleanly (rc {child.returncode}):\n{output[-3000:]}")
    # By test name: the report's module part depends on where the child ran.
    skipped = {
        case.get("name"): case.find("skipped").get("message")
        for case in ElementTree.parse(report).getroot().iter("testcase")
        if case.find("skipped") is not None}
    assert skipped == {_NESTED_ARM: "this arm is already the child of its own module"}, (
        f"the child did not skip the nested arm:\n{output[-3000:]}")


# The three arms that call the nested arm for the failure it raises.
_FAILURE_ARMS = (
    test_a_timed_out_nested_run_reports_what_the_child_printed.__name__,
    test_a_nested_run_that_wrote_no_report_reports_what_the_child_printed.__name__,
    test_a_report_that_is_not_xml_reports_what_the_child_printed.__name__)


def test_the_failure_arms_fail_rather_than_skip_in_a_child_of_this_module(tmp_path):
    """The three failure arms where the nested arm's marker is set: each one
    fails and none of them skips.

    This process starts a child pytest on the three arms with the environment
    the nested arm gives its own child, so the child's parent is this process
    and the marker is its PID. There the nested arm skips before it starts a
    child of its own: that is its guard, and it stays. The three arms call the
    nested arm for the failure it raises, and when that skip reached them
    pytest recorded each one as skipped, a green run without the three arms.
    Their calls go through ``_answering``, which reports a skip as the failure
    it hides.

    The report is read by test name, as in the arm above.
    """
    report = tmp_path / "child-report.xml"
    child = subprocess.run(
        [CHILD_PYTHON, "-m", "pytest", "-q", "-rfEs", "-p", "no:cacheprovider",
         "-p", "no:randomly", f"--junitxml={report}",
         *[f"tests/{Path(__file__).name}::{arm}" for arm in _FAILURE_ARMS]],
        cwd=_PLUGIN_ROOT, env=_child_env(), capture_output=True, text=True,
        timeout=_CHILD_TIMEOUT)
    output = child.stdout + child.stderr
    assert child.returncode == 1 and report.is_file(), (
        f"the child did not finish with the three failures (rc {child.returncode}):"
        f"\n{output[-3000:]}")
    outcomes = {
        case.get("name"): [outcome.tag for outcome in case]
        for case in ElementTree.parse(report).getroot().iter("testcase")}
    assert outcomes == {arm: ["failure"] for arm in _FAILURE_ARMS}, (
        f"the three arms did not each fail:\n{outcomes}\n{output[-3000:]}")


# Every arm of this module that starts a child pytest.
_CHILD_STARTING_ARMS = (
    test_census_modules_pass_in_an_installed_layout_without_templates,
    test_a_child_that_collects_this_module_does_not_start_a_grandchild,
    test_the_failure_arms_fail_rather_than_skip_in_a_child_of_this_module,
)


@pytest.mark.parametrize("arm", _CHILD_STARTING_ARMS,
                         ids=["nested-run", "grandchild-guard", "failure-arms"])
def test_an_arm_that_starts_a_child_uses_the_import_time_constant(
        tmp_path, monkeypatch, arm):
    """The arm still starts its child by an absolute interpreter path when
    this process spells the interpreter relatively.

    A process found through a relative PATH entry spells ``sys.executable``
    relative to the directory it was started in, and a child started by that
    path from another working directory is not found. This process is moved
    to the arm's own temporary directory and ``sys.executable`` is
    monkeypatched to a relative spelling that cannot resolve from the arm's
    child cwd: a raw ``sys.executable`` launch would pass that spelling on,
    and the child could not start. The arm's launch uses the import-time
    ``CHILD_PYTHON`` constant, so the child receives an absolute path and
    runs to completion; the arm reads what the child reported. A skip
    escaping it is a failure here, as it is in the arms that forbid an export
    of the marker.

    The mocked spelling is a made-up relative path, not a relpath of the real
    interpreter: a relpath computed from this directory can climb to ``/``
    and then name the real absolute tail in a shallow checkout, which would
    let a raw launch resolve and the arm pass anyway. A made-up spelling
    cannot resolve from any child cwd, so the premise holds in every layout.

    The constant's resolution is pinned by ``test_child_python_constant.py``
    and the shipped-script launches by ``test_script_interpreter_pins.py``.
    Reverting a launch in one of these arms to raw ``sys.executable`` reddens
    that parametrization because the child cannot start from the mocked
    spelling.
    """
    child_cwds = {
        test_census_modules_pass_in_an_installed_layout_without_templates.__name__:
            tmp_path / "PACT" / "installed",
        test_a_child_that_collects_this_module_does_not_start_a_grandchild.__name__:
            _PLUGIN_ROOT,
        test_the_failure_arms_fail_rather_than_skip_in_a_child_of_this_module.__name__:
            _PLUGIN_ROOT,
    }
    child_cwd = child_cwds[arm.__name__]
    monkeypatch.chdir(tmp_path)
    relative = os.path.join(os.curdir, "no-such-interpreter-dir", "python3")
    assert not os.path.exists(os.path.join(child_cwd, relative))
    monkeypatch.setattr(sys, "executable", relative)
    _answering(lambda: arm(tmp_path))
