"""Inputs the memory scripts normalise before use: a read scope handed to
`search`, and the two directory variables a test harness sets.

Location: pact-plugin/tests/test_memory_scope_and_directory_inputs.py

- `search._scope_or_none` is `database.normalise_project_scopes`, so every
  search path refuses a value that is no scope by name.
- `PACT_TEST_MEMORY_DIR` (config.py) names a directory only as an absolute
  path; a set value that is not one is refused by name, never read as unset.
- `PACT_TEST_MARKER_DIR` (memory_init.py) counts only when absolute and
  otherwise falls back to `/tmp`.
"""

from __future__ import annotations

import ast
from helpers import CHILD_PYTHON
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from scripts import config, memory_init, search
from scripts.database import normalise_project_scopes

_SKILL_ROOT = Path(__file__).parent.parent / "skills" / "pact-memory"


@pytest.mark.parametrize(
    "scope", [None, "", "repo", (), [], ("a", "b"), ["a", "", "a"]],
    ids=["none", "empty-str", "str", "empty-tuple", "empty-list", "pair", "repeat-and-empty"],
)
def test_search_normalises_a_scope_as_the_database_does(scope):
    assert search._scope_or_none(scope) == normalise_project_scopes(scope)


@pytest.mark.parametrize("not_a_scope", [b"repo", 5], ids=["bytes", "int"])
def test_search_refuses_a_value_that_is_no_scope_by_name(not_a_scope):
    with pytest.raises(ValueError, match="a read scope is None, a project id"):
        search._scope_or_none(not_a_scope)


@pytest.fixture
def home_default(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return tmp_path / "home" / ".claude" / "pact-memory"


def test_an_absolute_memory_directory_is_used(monkeypatch, tmp_path, home_default):
    monkeypatch.setenv(config.MEMORY_DIR_ENV, str(tmp_path / "elsewhere"))
    assert config.get_memory_dir() == tmp_path / "elsewhere"
    assert config.get_user_memory_dir() == tmp_path / "elsewhere"
    assert config.store_path_origin() == config.STORE_ORIGIN_ENV
    assert config.home_default_db_path() is None


@pytest.mark.parametrize(
    "value", ["relative/dir", ".", "~pact-no-such-user-for-this-test/x"],
    ids=["relative", "dot", "unknown-user"],
)
@pytest.mark.parametrize(
    "resolver",
    ["memory_dir_override", "get_memory_dir", "get_user_memory_dir", "resolve_db_path",
     "store_path_origin", "home_default_db_path"],
)
def test_a_set_memory_directory_that_is_not_absolute_is_refused_by_name(
    monkeypatch, tmp_path, home_default, value, resolver
):
    """No resolver answers the home default, or a place under the working
    directory, for a variable somebody set."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(config.MEMORY_DIR_ENV, value)
    with pytest.raises(config.MemoryDirOverrideError) as refusal:
        getattr(config, resolver)()
    assert config.MEMORY_DIR_ENV in str(refusal.value) and repr(value) in str(refusal.value)
    assert isinstance(refusal.value, ValueError)


@pytest.mark.parametrize("resolver", ["get_memory_dir", "get_user_memory_dir"])
def test_an_empty_memory_directory_is_unset(monkeypatch, home_default, resolver):
    monkeypatch.setenv(config.MEMORY_DIR_ENV, "")
    assert getattr(config, resolver)() == home_default
    assert config.store_path_origin() == config.STORE_ORIGIN_HOME


def test_a_bound_store_scope_is_answered_without_reading_the_variable(monkeypatch, tmp_path):
    monkeypatch.setenv(config.MEMORY_DIR_ENV, "relative/dir")
    with config.store_scope(tmp_path / "s" / "store.db"):
        assert config.get_memory_dir() == tmp_path / "s"
        assert config.store_path_origin() == config.STORE_ORIGIN_SCOPE


_HOOKS = Path(__file__).parent.parent / "hooks"


@pytest.mark.parametrize("hook", ["session_init.py", "session_end.py"])
def test_a_hook_stays_alive_with_an_unusable_memory_directory(tmp_path, hook):
    """A guard, green before and after: the refusal is the CLI's to print, and
    a session hook run with the same variable must still exit as it does
    without it, with no traceback and nothing created under the cwd."""
    payload = '{"session_id": "s1", "source": "startup", "reason": "exit", "cwd": "%s"}' % tmp_path
    outcomes = []
    for value in (None, "relative/dir"):
        env = {
            "PATH": os.environ["PATH"], "HOME": str(tmp_path / "home"),
            "CLAUDE_CONFIG_DIR": str(tmp_path / "home" / ".claude"),
            "CLAUDE_PROJECT_DIR": str(tmp_path),
        }
        if value is not None:
            env[config.MEMORY_DIR_ENV] = value
        proc = subprocess.run(
            [CHILD_PYTHON, str(_HOOKS / hook)], input=payload, env=env,
            cwd=str(tmp_path), capture_output=True, text=True, timeout=120,
        )
        assert "Traceback" not in proc.stderr, proc.stderr
        outcomes.append(proc.returncode)
    assert outcomes[0] == outcomes[1] == 0, outcomes
    assert not (tmp_path / "relative").exists()


def _own_scope(node):
    """The nodes of `node`'s own scope: its body, without the bodies of a
    def, lambda or class nested in it."""
    pending = list(ast.iter_child_nodes(node))
    while pending:
        child = pending.pop()
        yield child
        if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            pending.extend(ast.iter_child_nodes(child))


def _hook_imports(path: Path, source: str | None = None) -> set[Path]:
    """The hook-tree files one hook file imports or loads by path,
    function-level imports included. An absolute name is looked up from the
    hook tree's root; a relative one (`from . import backlog`,
    `from .backlog import x`, `from ..shared import y`) from the importing
    file's folder, one folder up for each dot after the first. A package
    named on the way brings its `__init__.py`. A file loaded by path
    (`importlib.util.spec_from_file_location`) is named by the `.py` strings
    of that load's own path argument: of the expression itself, or, when it
    is a name, of every value the innermost function holding the load
    assigns that name in its own body, not in a def, lambda or class nested
    in it (the module's own assignments when the load is at module level).
    Every hook-tree file of such a name is taken, which can only widen the
    answer. A load whose path names no hook-tree file fails here, since what
    it loads cannot be read off: a parameter, a name bound to another name,
    a file outside the tree, a name assigned more than once where any one
    value names no hook-tree file, and a name the holding function (or, for
    a load at module level, the module) does not assign in its own body,
    such as a module-level name or one only a nested def assigns. So does a
    module loaded by a name built at run time (`import_module`,
    `__import__`) or through a loader this walk does not read
    (`SourceFileLoader`, `SourcelessFileLoader`, `ExtensionFileLoader`,
    `spec_from_loader`).
    NOT COVERED: source run some other way (`runpy`, `exec` of a file's
    text). `source` stands in for the file's text."""
    found = set()
    tree = ast.parse(path.read_text(encoding="utf-8") if source is None else source)
    calls = {
        getattr(node.func, "attr", getattr(node.func, "id", None)): node
        for node in ast.walk(tree) if isinstance(node, ast.Call)
    }
    for unread in (
        "import_module", "__import__", "SourceFileLoader", "SourcelessFileLoader",
        "ExtensionFileLoader", "spec_from_loader",
    ):
        assert unread not in calls, (
            f"{path.name}:{calls[unread].lineno} loads a module through {unread}, which this walk does not read"
        )
    loads = [
        node for node in ast.walk(tree) if isinstance(node, ast.Call)
        and getattr(node.func, "attr", getattr(node.func, "id", None)) == "spec_from_file_location"
    ]
    functions = [
        node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ] if loads else []
    for load in loads:
        # The innermost function that holds the load, or the module; only
        # the names its own body assigns, not a nested scope's.
        holders = [(len(list(ast.walk(function))), function) for function in functions if load in ast.walk(function)]
        holder = min(holders, key=lambda pair: pair[0], default=(0, tree))[1]
        scope = list(_own_scope(holder))
        given = load.args[1:2] + [keyword.value for keyword in load.keywords if keyword.arg == "location"]
        values = [
            value for argument in given for value in (
                [node.value for node in scope if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None
                 and any(isinstance(target, ast.Name) and target.id == argument.id
                         for target in getattr(node, "targets", [getattr(node, "target", None)]))]
                if isinstance(argument, ast.Name) else [argument]
            )
        ]
        # Each value on its own: one value that names no hook-tree file is
        # a load this walk cannot read, whatever the other values name.
        named = [
            {
                candidate
                for node in ast.walk(value)
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.endswith(".py")
                for candidate in _HOOKS.rglob(Path(node.value).name)
            }
            for value in values
        ]
        assert named and all(named), f"{path.name}:{load.lineno} loads a file by path that this walk cannot name"
        found |= set().union(*named)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            base, names = _HOOKS, [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = path.parents[node.level - 1] if node.level else _HOOKS
            module = node.module or ""
            names = ([module] if module else []) + [
                f"{module}.{alias.name}".lstrip(".") for alias in node.names
            ]
        else:
            continue
        for name in names:
            target = base.joinpath(*name.split("."))
            for candidate in (target.with_suffix(".py"), target / "__init__.py"):
                if candidate.is_file():
                    found.add(candidate)
    return found


@pytest.mark.parametrize(("line", "imported"), [
    ("from . import backlog", "shared/backlog.py"),
    ("from .backlog import main", "shared/backlog.py"),
    ("from .. import session_init", "session_init.py"),
    ("from ..shared import backlog", "shared/backlog.py"),
    ("from shared import backlog", "shared/backlog.py"),
    ("import shared.backlog", "shared/backlog.py"),
    ("def f():\n    from . import backlog", "shared/backlog.py"),
])
def test_the_hook_import_walk_follows_each_import_form(line, imported):
    """Control for `_hook_imports`: a file in `hooks/shared` that imports the
    backlog command (or a hook above it) in each form is seen to. RED WHEN a
    relative import is not followed, so a hook could reach the memory
    scripts through one unseen."""
    # Names are resolved against the real tree, as if a file holding the
    # line stood in hooks/shared; nothing is written there.
    found = _hook_imports(_HOOKS / "shared" / "importer.py", source=line + "\n")
    assert _HOOKS / imported in found, sorted(found)


def test_the_hook_import_walk_follows_a_file_loaded_by_path():
    """Control for `_hook_imports`: a file a function loads with
    `spec_from_file_location` is seen, the real loader in
    `stop_background_gate.py` among them, and a load that names no hook-tree
    file fails the walk. Each load is read from its own path: a function
    that loads one file by a constant and a second by a parameter fails for
    the second. RED WHEN a path load is not followed, or a load is credited
    with a `.py` string that belongs to another load of its function, so a
    hook could reach the memory scripts through one unseen."""
    load = (
        "import os\n\ndef _load():\n    import importlib.util\n"
        "    path = os.path.join(os.path.dirname(__file__), 'shared', {name!r})\n"
        "    return importlib.util.spec_from_file_location('_loaded', path)\n"
    )
    found = _hook_imports(_HOOKS / "importer.py", source=load.format(name="backlog.py"))
    assert found == {_HOOKS / "shared" / "backlog.py"}, sorted(found)
    assert _HOOKS / "shared" / "turn_end_jobs.py" in _hook_imports(_HOOKS / "stop_background_gate.py")
    with pytest.raises(AssertionError, match="importer.py:6 loads a file by path"):
        _hook_imports(_HOOKS / "importer.py", source=load.format(name="no_such_hook_file.py"))
    two_loads = load.format(name="backlog.py") + (
        "\ndef _load_both(other):\n    import importlib.util\n"
        "    path = os.path.join(os.path.dirname(__file__), 'shared', 'backlog.py')\n"
        "    first = importlib.util.spec_from_file_location('_first', path)\n"
        "    return first, importlib.util.spec_from_file_location('_second', {second})\n"
    )
    with pytest.raises(AssertionError, match="importer.py:12 loads a file by path"):
        _hook_imports(_HOOKS / "importer.py", source=two_loads.format(second="other"))
    # control: the same function with both paths readable, one given inline and by keyword
    inline = "location=os.path.join(os.path.dirname(__file__), 'session_init.py')"
    assert _hook_imports(_HOOKS / "importer.py", source=two_loads.format(second=inline)) == {
        _HOOKS / "shared" / "backlog.py", _HOOKS / "session_init.py",
    }


def test_the_hook_import_walk_fails_on_a_path_name_it_cannot_read_every_value_of():
    """A path name assigned twice, one value a hook-tree file and one a value
    the walk cannot read, fails the walk; so does a load in a function whose
    path name only the module assigns. RED WHEN the readable value is
    credited for the name, so the other value's load passes unseen."""
    twice = (
        "import os\n\ndef _load(other):\n    import importlib.util\n"
        "    path = os.path.join(os.path.dirname(__file__), 'shared', 'backlog.py')\n"
        "    path = other\n"
        "    return importlib.util.spec_from_file_location('_loaded', path)\n"
    )
    with pytest.raises(AssertionError, match="importer.py:7 loads a file by path"):
        _hook_imports(_HOOKS / "importer.py", source=twice)
    # control: both values name hook-tree files
    both = twice.replace("path = other", "path = os.path.join(os.path.dirname(__file__), 'session_init.py')")
    assert _hook_imports(_HOOKS / "importer.py", source=both) == {
        _HOOKS / "shared" / "backlog.py", _HOOKS / "session_init.py",
    }
    module_level = (
        "import os\n\nPATH = os.path.join(os.path.dirname(__file__), 'shared', 'backlog.py')\n\n"
        "def _load():\n    import importlib.util\n"
        "    return importlib.util.spec_from_file_location('_loaded', PATH)\n"
    )
    with pytest.raises(AssertionError, match="importer.py:7 loads a file by path"):
        _hook_imports(_HOOKS / "importer.py", source=module_level)


def test_the_hook_import_walk_reads_a_path_name_in_the_innermost_function():
    """A load in a nested function reads its path name from that function's
    own body: not from the function around it, which binds the same name to
    a value the walk cannot read, and not from a def nested in the holding
    function, whose value is not the one the load reads when it runs; a load
    at module level reads only the module's own assignments. RED WHEN the
    outer function's values are taken, or a nested scope's assignment is
    credited to the load."""
    nested = (
        "import os\n\ndef _outer(other):\n    path = other\n\n"
        "    def _load():\n        import importlib.util\n"
        "        path = os.path.join(os.path.dirname(__file__), 'shared', 'backlog.py')\n"
        "        return importlib.util.spec_from_file_location('_loaded', path)\n\n"
        "    return _load\n"
    )
    assert _hook_imports(_HOOKS / "importer.py", source=nested) == {_HOOKS / "shared" / "backlog.py"}
    only_nested_assigns = (
        "import os\n\ndef _load(other):\n    import importlib.util\n\n"
        "    def _pick():\n"
        "        path = os.path.join(os.path.dirname(__file__), 'shared', 'backlog.py')\n"
        "        return path\n\n"
        "    return importlib.util.spec_from_file_location('_loaded', path)\n"
    )
    with pytest.raises(AssertionError, match="importer.py:10 loads a file by path"):
        _hook_imports(_HOOKS / "importer.py", source=only_nested_assigns)
    only_a_class_assigns = (
        "import os\n\ndef _load(other):\n    import importlib.util\n\n"
        "    class Paths:\n"
        "        path = os.path.join(os.path.dirname(__file__), 'shared', 'backlog.py')\n\n"
        "    return importlib.util.spec_from_file_location('_loaded', path)\n"
    )
    with pytest.raises(AssertionError, match="importer.py:9 loads a file by path"):
        _hook_imports(_HOOKS / "importer.py", source=only_a_class_assigns)
    module_load = (
        "import importlib.util\nimport os\n\ndef _pick():\n"
        "    PATH = os.path.join(os.path.dirname(__file__), 'shared', 'backlog.py')\n"
        "    return PATH\n\nSPEC = importlib.util.spec_from_file_location('_loaded', PATH)\n"
    )
    with pytest.raises(AssertionError, match="importer.py:8 loads a file by path"):
        _hook_imports(_HOOKS / "importer.py", source=module_load)
    # control: the same module load with the module assigning PATH itself
    module_assigns = module_load.replace("\nSPEC =", "\nPATH = os.path.join(os.path.dirname(__file__), 'session_init.py')\nSPEC =")
    assert _hook_imports(_HOOKS / "importer.py", source=module_assigns) == {_HOOKS / "session_init.py"}


@pytest.mark.parametrize("line", [
    "import importlib\nmodule = importlib.import_module('shared.' + 'backlog')",
    "module = __import__('shared.backlog')",
    "from importlib.machinery import SourceFileLoader\nloader = SourceFileLoader('_loaded', path)",
    "from importlib.machinery import SourcelessFileLoader\nloader = SourcelessFileLoader('_loaded', path)",
    "import importlib.machinery\nloader = importlib.machinery.ExtensionFileLoader('_loaded', path)",
    "import importlib.util\nspec = importlib.util.spec_from_loader('_loaded', loader)",
])
def test_the_hook_import_walk_fails_on_a_load_it_does_not_read(line):
    """A hook that loads a module by a name built at run time, or through a
    loader the walk does not read (`SourceFileLoader`,
    `SourcelessFileLoader`, `ExtensionFileLoader`, `spec_from_loader`),
    could reach the memory scripts unseen, so the walk fails on it and names
    the call. RED WHEN such a load passes the walk."""
    with pytest.raises(AssertionError, match=r"importer.py:\d+ loads a module through"):
        _hook_imports(_HOOKS / "importer.py", source=line + "\n")


def test_no_registered_hook_can_reach_the_memory_scripts():
    """The memory scripts raise for an unusable directory variable, so a hook
    that loaded them could die on it. None does: the one hook-tree file that
    imports them is the backlog command, and no registered hook imports it or
    loads it by path."""
    registry = (_HOOKS / "hooks.json").read_text(encoding="utf-8")
    json.loads(registry)
    registered = {_HOOKS / name for name in re.findall(r"hooks/(\w+\.py)", registry)}
    assert len(registered) > 20 and all(path.is_file() for path in registered), sorted(registered)

    closure, pending = set(), list(registered)
    while pending:
        path = pending.pop()
        if path not in closure:
            closure.add(path)
            pending.extend(_hook_imports(path))
    assert _HOOKS / "shared" / "backlog_store.py" in closure  # the walk does follow imports

    loads_memory_scripts = {
        path for path in _HOOKS.rglob("*.py")
        if any(
            isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "scripts"
            or isinstance(node, ast.Import) and any(a.name.split(".")[0] == "scripts" for a in node.names)
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        )
    }
    assert loads_memory_scripts == {_HOOKS / "shared" / "backlog.py"}, sorted(loads_memory_scripts)
    assert not loads_memory_scripts & closure, sorted(loads_memory_scripts & closure)


def test_a_tilde_memory_directory_expands_to_an_absolute_path(monkeypatch, home_default):
    monkeypatch.setenv(config.MEMORY_DIR_ENV, "~/store")
    assert config.get_memory_dir() == home_default.parent.parent / "store"


@pytest.mark.parametrize(
    "value, expected",
    [(None, "/tmp"), ("", "/tmp"), ("markers", "/tmp"), ("./markers", "/tmp"), ("/abs/markers", "/abs/markers")],
    ids=["unset", "empty", "relative", "dot-relative", "absolute"],
)
def test_the_marker_directory_counts_only_when_absolute(value, expected):
    assert memory_init._marker_dir(value) == Path(expected)


def test_a_relative_marker_directory_does_not_follow_the_working_directory(tmp_path):
    """Read at import in a fresh interpreter, as the CLI's child processes do."""
    env = {**os.environ, memory_init.MARKER_DIR_ENV: "markers", "PYTHONPATH": str(_SKILL_ROOT)}
    proc = subprocess.run(
        [CHILD_PYTHON, "-c",
         "from scripts import memory_init; print(memory_init._MARKER_DIR)"],
        cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "/tmp"
