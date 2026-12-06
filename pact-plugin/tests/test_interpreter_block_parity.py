"""Behavioral parity pin across the eight interpreter-resolution entries:
the six blocks and the two test-census captures.

``pact-plugin/tests/helpers.py`` defines ``CHILD_PYTHON``; the shipped scripts
(``archive_pin.py``, ``run_fast_suite.py``, ``verify_full_collection.py``) and
runtime installers (``skills/pact-memory/scripts/memory_init.py``,
``telegram/deps.py``) define ``_ABSOLUTE_PYTHON``. The two test-census
captures (``child_pytest_census.py`` and ``clock_shift/clock_shift_census.py``)
define ``_PROCESS_INTERPRETER`` with the same derivation and are pinned here
too. The blocks share one formula, but a drift in one mirror stays invisible
while its spelling never diverges from the others.

This module launches one child per spelling -- clean absolute, relative PATH
entry, a relative argv[0] with a slash (which makes CPython report an
absolute-but-unnormalized ``sys.executable``), and the symlink-crossing
``../link/venvbin`` form -- imports all eight entries by explicit path in that
child, and asserts that they are the SAME absolute path and name the real
interpreter. Byte equality matters: under the symlink-crossing
spelling a lexical (``abspath``) result would still be the same file, so
``samefile`` alone would not see one mirror drift; under the unnormalized
spelling only the byte-identical passthrough reproduces the child's path.
"""

from __future__ import annotations

import ast
import os
import subprocess
from pathlib import Path

import pytest

import ci_contract
from helpers import CHILD_PYTHON

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PLUGIN_ROOT.parent


@pytest.fixture(autouse=True)
def _source_checkout():
    """The repo-level ``scripts/`` tree exists only in a source checkout.

    In an installed plugin cache ``run_fast_suite.py`` and
    ``verify_full_collection.py`` do not exist, so every arm skips loudly
    (``require_root``'s contract) instead of failing with a file error.
    """
    ci_contract.require_root("the eight interpreter-resolution mirrors")


BLOCKS = {
    "helpers": PLUGIN_ROOT / "tests" / "helpers.py",
    "archive_pin": PLUGIN_ROOT / "scripts" / "archive_pin.py",
    "run_fast_suite": REPO_ROOT / "scripts" / "run_fast_suite.py",
    "verify_full_collection": REPO_ROOT / "scripts" / "verify_full_collection.py",
    "memory_init": PLUGIN_ROOT / "skills" / "pact-memory" / "scripts" / "memory_init.py",
    "telegram_deps": PLUGIN_ROOT / "telegram" / "deps.py",
    "clock_shift_census": PLUGIN_ROOT / "tests" / "clock_shift" / "clock_shift_census.py",
    "child_pytest_census": PLUGIN_ROOT / "tests" / "child_pytest_census.py",
}
ATTRIBUTES = {
    "helpers": "CHILD_PYTHON",
    "archive_pin": "_ABSOLUTE_PYTHON",
    "run_fast_suite": "_ABSOLUTE_PYTHON",
    "verify_full_collection": "_ABSOLUTE_PYTHON",
    "memory_init": "_ABSOLUTE_PYTHON",
    "telegram_deps": "_ABSOLUTE_PYTHON",
    "clock_shift_census": "_PROCESS_INTERPRETER",
    "child_pytest_census": "_PROCESS_INTERPRETER",
}


CENSUS_SKIP = {".git", ".venv", ".worktrees", "node_modules", "docs",
               "build", "dist", "__pycache__"}
CENSUS_NAMES = {"_ABSOLUTE_PYTHON", "CHILD_PYTHON", "_PROCESS_INTERPRETER"}


def _mirror_files_by_formula() -> set[Path]:
    """Files that assign one of the three constants from the shared formula.

    The marker is the assignment VALUE, not the name alone: a module-level
    (or block-local) ``_ABSOLUTE_PYTHON``/``CHILD_PYTHON``/
    ``_PROCESS_INTERPRETER`` bound to ``_resolved_python`` or to a
    ``_capture_process_interpreter()`` call. ``None`` assignments in a lazy
    block's other branch are not the marker, but the file already matches
    through its real capture.
    """
    found: set[Path] = set()
    for dirpath, dirnames, filenames in os.walk(REPO_ROOT):
        dirnames[:] = sorted(
            name for name in dirnames if name not in CENSUS_SKIP)
        for name in sorted(filenames):
            if not name.endswith(".py"):
                continue
            path = Path(dirpath) / name
            try:
                source = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            if ("_resolved_python" not in source
                    and "_capture_process_interpreter" not in source):
                continue
            try:
                tree = ast.parse(source)
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                value = getattr(node, "value", None)
                if value is None:
                    continue
                if isinstance(node, ast.Assign):
                    targets = node.targets
                elif isinstance(node, ast.AnnAssign):
                    targets = [node.target]
                else:
                    continue
                names = {
                    target.id for target in targets
                    if isinstance(target, ast.Name)
                }
                if not names & CENSUS_NAMES:
                    continue
                if (isinstance(value, ast.Name)
                        and value.id == "_resolved_python"):
                    found.add(path.resolve())
                elif (isinstance(value, ast.Call)
                        and isinstance(value.func, ast.Name)
                        and value.func.id == "_capture_process_interpreter"):
                    found.add(path.resolve())
    return found


def test_the_parity_set_names_every_mirror() -> None:
    """The six blocks and the two test-census captures are the set. Removing
    one from BLOCKS would silently drop it from every spelling arm, and a new
    mirror file copied under one of the three constant names would run no arm.
    The tree census below discovers those files by their shared formula, so
    adding a ninth mirror reddens this test until it is registered here.

    Residual: a mirror copied under a FOURTH constant name is not discovered
    by this name-keyed census; only the three names above are searched.
    """
    assert set(BLOCKS) == {
        "helpers",
        "archive_pin",
        "run_fast_suite",
        "verify_full_collection",
        "memory_init",
        "telegram_deps",
        "clock_shift_census",
        "child_pytest_census",
    }
    assert set(ATTRIBUTES) == set(BLOCKS)
    registered = {path.resolve() for path in BLOCKS.values()}
    discovered = _mirror_files_by_formula()
    assert discovered == registered, (
        "interpreter-block mirrors not registered in BLOCKS: "
        f"{sorted(str(path) for path in discovered - registered)}; "
        "registered paths not found by the formula census: "
        f"{sorted(str(path) for path in registered - discovered)}")


def test_the_census_ignores_worktree_copies(
        tmp_path: Path, monkeypatch) -> None:
    """A sibling worktree holds a second copy of every mirror under
    ``.worktrees/<branch>``; the census walks REPO_ROOT, so that directory
    must be skipped or the registered set stops matching when the primary
    checkout is scanned."""
    root = tmp_path / "repo"
    mirror = root / "pact-plugin" / "tests" / "helpers.py"
    mirror.parent.mkdir(parents=True)
    mirror.write_text("CHILD_PYTHON = _resolved_python\n", encoding="utf-8")
    nested = (root / ".worktrees" / "other" / "pact-plugin" / "tests"
              / "helpers.py")
    nested.parent.mkdir(parents=True)
    nested.write_text("CHILD_PYTHON = _resolved_python\n", encoding="utf-8")
    monkeypatch.setitem(globals(), "REPO_ROOT", root)
    assert _mirror_files_by_formula() == {mirror.resolve()}


def _probe_source() -> str:
    lines = ["import importlib.util", "import sys", ""]
    for label, path in BLOCKS.items():
        lines += [
            f"spec = importlib.util.spec_from_file_location("
            f"{label!r}, {str(path)!r})",
            "module = importlib.util.module_from_spec(spec)",
            "sys.modules[spec.name] = module",
            "spec.loader.exec_module(module)",
            f"print('VALUE', {label!r}, "
            f"getattr(module, {ATTRIBUTES[label]!r}))",
        ]
    lines.append("print('EXECUTABLE', sys.executable)")
    return "\n".join(lines) + "\n"


def _printed(stdout: str, label: str) -> str:
    prefix = label + " "
    for line in stdout.splitlines():
        if line.startswith(prefix):
            return line[len(prefix):]
    raise AssertionError(f"child never printed {label!r}: {stdout!r}")


def _launch(spelling: str, tmp_path: Path) -> tuple[str, Path, str | None]:
    """(program, cwd, PATH entry) for one spelling; asserts the premise."""
    name = os.path.basename(CHILD_PYTHON)
    if spelling == "absolute":
        return str(CHILD_PYTHON), PLUGIN_ROOT, None
    if spelling == "relative":
        entry = os.path.relpath(
            os.path.dirname(CHILD_PYTHON), start=str(PLUGIN_ROOT))
        return name, PLUGIN_ROOT, entry
    if spelling == "relative-slash":
        # A relative argv[0] WITH a slash: CPython makes it absolute without
        # normalizing, so the child reports an absolute-but-unnormalized
        # sys.executable -- the spelling the passthrough branch must keep.
        relative = os.path.join(
            os.pardir,
            os.path.relpath(CHILD_PYTHON, start=str(PLUGIN_ROOT.parent)))
        return relative, PLUGIN_ROOT, None
    physical_bin = tmp_path / "deeper" / "anchor" / "venvbin"
    physical_bin.mkdir(parents=True)
    child_dir = tmp_path / "child"
    child_dir.mkdir()
    (tmp_path / "link").symlink_to(os.path.join("deeper", "anchor"))
    (physical_bin / name).symlink_to(CHILD_PYTHON)
    return name, child_dir, os.path.join(os.pardir, "link", "venvbin")


@pytest.mark.parametrize(
    "spelling", ["absolute", "relative", "relative-slash", "symlink"])
def test_the_blocks_agree_under_every_spelling(
        spelling: str, tmp_path: Path) -> None:
    program, cwd, path_entry = _launch(spelling, tmp_path)
    env = dict(os.environ)
    # Each block's directory is on PYTHONPATH because a module-level sibling
    # import (memory_init -> pact_session) resolves that way at runtime; the
    # imports themselves stay by explicit path.
    block_dirs = sorted({str(path.parent) for path in BLOCKS.values()})
    # child_pytest_census imports pytest at module level. Under the
    # symlink-crossing PATH spelling the child does not find its own
    # site-packages from argv[0], so name the parent's explicitly; this
    # changes module resolution only, not the interpreter the child runs.
    site_packages = str(Path(pytest.__file__).resolve().parents[1])
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = os.pathsep.join(
        block_dirs + [site_packages] + ([existing] if existing else []))
    if path_entry is not None:
        env["PATH"] = path_entry + os.pathsep + env.get("PATH", "")
    proc = subprocess.run(
        [program, "-c", _probe_source()], cwd=str(cwd),  # guard-allow-relative-program
        capture_output=True, text=True, timeout=120, env=env)

    assert proc.returncode == 0, proc.stderr
    executable = _printed(proc.stdout, "EXECUTABLE")
    values = {}
    for line in proc.stdout.splitlines():
        if line.startswith("VALUE "):
            _, label, value = line.split(" ", 2)
            values[label] = value
    assert set(values) == set(BLOCKS), (spelling, values)
    if spelling == "absolute":
        # CPython normalizes an absolute argv[0], so the child's spelling can
        # differ from an unnormalized CHILD_PYTHON while naming the same file.
        assert os.path.samefile(executable, CHILD_PYTHON), executable
    elif spelling == "relative-slash":
        # Premise: the child must report an ABSOLUTE but UNNORMALIZED path,
        # the spelling the passthrough branch has to keep byte-identically.
        assert os.path.isabs(executable), executable
        assert os.path.normpath(executable) != executable, executable
    else:
        # Premise: this spelling must not hand the child the clean absolute
        # path, or the constants are not exercised.
        assert executable != CHILD_PYTHON, executable
        assert not os.path.isabs(executable), executable
    if spelling == "symlink":
        assert os.pardir in Path(executable).parts, executable
    for label, value in values.items():
        assert os.path.isabs(value), (label, value)
        assert os.path.exists(value), (label, value)
        assert os.path.samefile(value, CHILD_PYTHON), (label, value)
    if spelling == "relative-slash":
        for label, value in values.items():
            assert value == executable, (label, value, executable)
    distinct = set(values.values())
    assert len(distinct) == 1, (
        f"the interpreter blocks disagree under the {spelling} "
        f"spelling: {values}")


def test_the_census_captures_refuse_an_absolute_nul() -> None:
    """Both census captures apply the component check the six mirrors share:
    an ABSOLUTE NUL passes ``os.path.isabs`` and would otherwise be stored as
    the process interpreter."""
    code = (
        "import importlib.util\n"
        "import sys\n"
        "sys.executable = '/a\\x00b/bin/python3'\n"
    )
    for label in ("clock_shift_census", "child_pytest_census"):
        path = BLOCKS[label]
        code += (
            f"spec = importlib.util.spec_from_file_location({label!r}, "
            f"{str(path)!r})\n"
            "module = importlib.util.module_from_spec(spec)\n"
            "sys.modules[spec.name] = module\n"
            "spec.loader.exec_module(module)\n"
            f"print('VALUE', {label!r}, repr(module._PROCESS_INTERPRETER))\n"
        )
    env = dict(os.environ)
    # child_pytest_census imports pytest at module level, and a census loaded
    # by explicit path needs its own directory for a sibling import.
    block_dirs = sorted({str(path.parent) for path in BLOCKS.values()})
    site_packages = str(Path(pytest.__file__).resolve().parents[1])
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = os.pathsep.join(
        block_dirs + [site_packages] + ([existing] if existing else []))
    proc = subprocess.run(
        [str(CHILD_PYTHON), "-c", code], cwd=str(PLUGIN_ROOT),
        capture_output=True, text=True, timeout=120, env=env)
    assert proc.returncode == 0, proc.stderr
    values = {}
    for line in proc.stdout.splitlines():
        if line.startswith("VALUE "):
            _, label, value = line.split(" ", 2)
            values[label] = value
    assert values == {
        "clock_shift_census": "None",
        "child_pytest_census": "None",
    }, values
