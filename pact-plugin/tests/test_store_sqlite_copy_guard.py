"""
Location: pact-plugin/tests/test_store_sqlite_copy_guard.py
Summary: Keeps every test that drives the memory store on the store's own
         SQLite module (`scripts.database.sqlite3`).
Used by: the suite; it reads the test modules' source.

`database.py` uses pysqlite3 when it is installed. Where pysqlite3 links
SQLite statically (CI's manylinux wheel), the standard `sqlite3` module is a
second copy of SQLite in the same process. Two copies do not share their POSIX
lock bookkeeping, and closing any descriptor on a file drops every lock the
process holds on it, so a standard-library connection held open beside the
store's can reset the WAL under it and leave the store reading as "database
disk image is malformed". A test module that imports the memory scripts
therefore imports `sqlite3` from `scripts.database`, never the standard
library, nor a plugin module that opens it itself (`STDLIB_SQLITE3_USERS`),
unless ALLOWED (tests/fixtures/sqlite_copy_probe.py) names why it is safe
there; the suite's conftest then runs that module's tests under
`CopyProbe`, which fails any test that breaks the stated condition.
"""

import ast
import functools
import os
from pathlib import Path

import pytest

from fixtures.sqlite_copy_probe import ALLOWED, STDLIB_SQLITE3, CopyProbe, allowed_module

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent / "skills" / "pact-memory" / "scripts"
HOOKS = TESTS.parent / "hooks"
MEMORY_MODULES = frozenset(path.stem for path in SCRIPTS.glob("*.py")) - {"__init__"}
# Memory scripts some tests import by their bare name (the scripts directory is
# on sys.path); the generic names (`config`, `cli`, `search`) are left out,
# since other modules share them.
BARE_MEMORY_MODULES = frozenset({
    "database", "memory_api", "memory_init", "embedding_catchup", "working_memory", "setup_memory",
})

def _tree(path):
    """The parsed module at `path`, or an empty module when the file is gone:
    another test process may plant and remove a file under `tests/` between a
    walk listing it and reading it, and a file that no longer exists holds no
    import. A name that is still there and cannot be read (a symlink whose
    target is missing) raises: what it imports cannot be read off."""
    try:
        return ast.parse(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if os.path.lexists(path):
            raise
        return ast.parse("")


def _imports(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name, None
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            for alias in node.names:
                yield node.module, alias.name


def _imports_a_store_fixture(tree, store_fixtures):
    for module, name in _imports(tree):
        parts = module.split(".")
        if parts[0] == "fixtures" and (
            (len(parts) > 1 and parts[1] in store_fixtures) or name in store_fixtures
        ):
            return True
    return False


def _store_fixtures(directory=None):
    """The fixtures modules (of `directory`, the suite's fixtures by default)
    that reach the store, directly or through another fixtures module."""
    directory = TESTS / "fixtures" if directory is None else directory
    trees = {path.stem: _tree(path) for path in directory.glob("*.py")}
    found = {stem for stem, tree in trees.items() if _reads_the_store(tree, frozenset(), {})}
    while True:
        more = {stem for stem, tree in trees.items() if stem not in found and _imports_a_store_fixture(tree, found)}
        if not more:
            return frozenset(found)
        found |= more


def _store_helpers(directory=None):
    """{module: the names in it that reach the store} for each support module
    beside the tests (`helpers.py` and its like, not a test module and not
    conftest, which no test imports). A top-level function reaches the store
    when its own body imports the memory scripts or a store fixture
    (`memory_cli_envelope.cli_envelope` imports `scripts.cli` where it runs); an import
    outside every function makes the whole module reach it (`"*"`)."""
    directory = TESTS if directory is None else directory
    fixtures = _store_fixtures(directory / "fixtures") if (directory / "fixtures").is_dir() else frozenset()
    found = {}
    for path in directory.glob("*.py"):
        if path.name.startswith("test_") or path.stem in ("conftest", "__init__"):
            continue
        tree = _tree(path)
        functions = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
        outside = ast.Module(body=[node for node in tree.body if node not in functions], type_ignores=[])
        names = {"*"} if _reads_the_store(outside, fixtures, {}) else {
            node.name for node in functions if _reads_the_store(node, fixtures, {})
        }
        if names:
            found[path.stem] = frozenset(names)
    return found


def _imports_the_memory_scripts(module, name):
    parts = module.split(".")
    return parts[0] == "scripts" and (
        (len(parts) > 1 and parts[1] in MEMORY_MODULES) or name in MEMORY_MODULES
    )


@functools.lru_cache(maxsize=None)
def _store_hooks(directory=None):
    """The hook modules that import the memory scripts anywhere, a function
    body included (`shared.backlog` imports `scripts.memory_api` where it
    writes), each named by its dotted path below `directory`, the plugin's
    `hooks/` by default (`shared.backlog`). `_reads_the_store` also takes
    the spelling from the plugin root (`hooks.shared.backlog`)."""
    directory = HOOKS if directory is None else directory
    found = set()
    for path in directory.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        tree = _tree(path)
        if any(_imports_the_memory_scripts(module, name) for module, name in _imports(tree)):
            found.add(".".join(path.relative_to(directory).with_suffix("").parts))
    return frozenset(found)


def _reads_the_store(tree, store_fixtures=None, store_helpers=None, store_hooks=None):
    """A module reads the store when it imports the memory scripts, a
    fixtures module that does, a name of a support module that does
    (`_store_helpers`; the whole module imported counts), or a hook module
    that does (`_store_hooks`), spelled from the hooks folder
    (`shared.backlog`) or from the plugin root (`hooks.shared.backlog`).
    NOT COVERED, kept as stated limits: a store reached only through a
    conftest fixture argument (this reader follows imports, and a fixture
    argument is not one); a store reached through a hook module that imports
    no memory script itself and gets there through another hook module; and
    a module imported by a name built at run time (`importlib.import_module`)
    or by a relative import."""
    if store_fixtures is None:
        store_fixtures = _store_fixtures()
    if store_helpers is None:
        store_helpers = _store_helpers()
    if store_hooks is None:
        store_hooks = _store_hooks()
    if _imports_a_store_fixture(tree, store_fixtures):
        return True
    for module, name in _imports(tree):
        spelled = [module] if name is None else [module, f"{module}.{name}"]
        if any(one.removeprefix("hooks.") in store_hooks for one in spelled):
            return True
        reaching = store_helpers.get(module)
        if reaching and (name is None or "*" in reaching or name in reaching):
            return True
        if _imports_the_memory_scripts(module, name):
            return True
        if "." not in module and module in BARE_MEMORY_MODULES:
            return True
    return False


# Plugin modules that open the standard sqlite3 themselves, so a test that
# imports one brings that copy in as surely as `import sqlite3` does.
STDLIB_SQLITE3_USERS = frozenset({"memory_repair.shred_detect"})


def _imports_stdlib_sqlite3(tree):
    return any(
        module.split(".")[0] == "sqlite3" or module in STDLIB_SQLITE3_USERS
        or (name is not None and f"{module}.{name}" in STDLIB_SQLITE3_USERS)
        for module, name in _imports(tree)
    )


def _offenders():
    found = set()
    store_fixtures, store_helpers = _store_fixtures(), _store_helpers()
    for path in sorted(TESTS.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = _tree(path)
        if _reads_the_store(tree, store_fixtures, store_helpers) and _imports_stdlib_sqlite3(tree):
            found.add(path.relative_to(TESTS).as_posix())
    return found


def test_no_store_test_imports_the_standard_sqlite3():
    """RED WHEN a module that imports the memory scripts imports the standard
    `sqlite3` (`import sqlite3`, `from sqlite3 import ...`) without an
    allowlisted reason."""
    unexplained = sorted(_offenders() - set(ALLOWED))
    assert not unexplained, (
        f"import sqlite3 from scripts.database in {unexplained}, or name the reason "
        "in ALLOWED: a second SQLite copy beside the store's corrupts its WAL"
    )


def test_an_allowed_name_in_another_folder_is_not_the_allowed_module(tmp_path):
    """RED WHEN the allowlist is matched on the file's name alone, so a test
    file of the same name elsewhere runs under the allowed module's probe."""
    name = sorted(ALLOWED)[0]
    assert allowed_module(TESTS / name) is True
    assert allowed_module(TESTS / "fixtures" / name) is False
    assert allowed_module(tmp_path / name) is False
    assert allowed_module(TESTS / "test_store_sqlite_copy_guard.py") is False


def test_every_allowlisted_module_states_why_it_is_safe():
    """RED WHEN an ALLOWED entry has no reason: an entry must name the
    condition under which its standard-library connections never overlap a
    store-code connection to the same file."""
    blank = sorted(path for path, reason in ALLOWED.items() if not str(reason or "").strip())
    assert not blank, blank


def test_every_allowlisted_module_still_needs_its_entry():
    """RED WHEN an allowlisted module no longer imports the standard module
    beside the memory scripts, so its entry has gone stale."""
    stale = sorted(set(ALLOWED) - _offenders())
    assert not stale, stale


def test_a_file_removed_after_it_was_listed_reads_as_an_empty_module(tmp_path):
    """RED WHEN a walk fails on a file another process removed after the walk
    listed it."""
    gone = tmp_path / "gone.py"
    gone.write_text("import sqlite3\n", encoding="utf-8")
    assert list(_imports(_tree(gone))) == [("sqlite3", None)]  # control: a file that exists is read
    gone.unlink()
    assert list(_imports(_tree(gone))) == []


def test_a_symlink_whose_target_is_missing_fails_the_walk(tmp_path):
    """A symlink under `tests/` or `hooks/` whose target is missing is
    still listed and cannot be read, so the walk fails on it. RED WHEN it
    reads as a module with no imports, which hides whatever it should hold."""
    target = tmp_path / "target.py"
    target.write_text("import sqlite3\n", encoding="utf-8")
    link = tmp_path / "link.py"
    link.symlink_to(target)
    assert list(_imports(_tree(link))) == [("sqlite3", None)]  # control: a live symlink is read
    target.unlink()
    with pytest.raises(FileNotFoundError):
        _tree(link)


def test_the_guard_sees_both_import_shapes():
    """Control: both import shapes, at module and function scope, are caught,
    and the store's own module is not."""
    cases = {
        "import sqlite3\nfrom scripts.database import db_connection\n": True,
        "from scripts import memory_api\ndef f():\n    from sqlite3 import connect\n": True,
        "from scripts.database import sqlite3, db_connection\n": False,
        "import sqlite3\n": False,
    }
    for source, offends in cases.items():
        tree = ast.parse(source)
        assert (_reads_the_store(tree) and _imports_stdlib_sqlite3(tree)) is offends, source


def test_the_guard_sees_a_store_reached_through_a_fixtures_module():
    """RED WHEN a module that imports a store-reaching fixtures module (in any
    import shape) and the standard `sqlite3` escapes, or a fixtures module
    that never reaches the store is counted."""
    store_fixtures = frozenset({"store_helper"})
    cases = {
        "import sqlite3\nfrom fixtures.store_helper import seed\n": True,
        "import sqlite3\nfrom fixtures import store_helper\n": True,
        "import sqlite3\nimport fixtures.store_helper\n": True,
        "import sqlite3\nfrom fixtures.other import seed\n": False,
    }
    for source, offends in cases.items():
        tree = ast.parse(source)
        assert (_reads_the_store(tree, store_fixtures) and _imports_stdlib_sqlite3(tree)) is offends, source


def test_the_guard_sees_a_store_reached_through_a_support_module(tmp_path):
    """RED WHEN a module that imports a store-reaching name of a support
    module (or the whole module) and the standard `sqlite3` escapes, or a
    name of it that never reaches the store is counted."""
    (tmp_path / "support.py").write_text(
        "import json\n\n"
        "def run_cli(argv):\n    from scripts.cli import main\n    return main(argv)\n\n"
        "def plain():\n    return json.dumps({})\n"
    )
    (tmp_path / "whole.py").write_text("from scripts.database import db_connection\n\ndef anything():\n    pass\n")
    (tmp_path / "test_not_support.py").write_text("from scripts.database import db_connection\n")
    helpers = _store_helpers(tmp_path)
    assert helpers == {"support": {"run_cli"}, "whole": {"*"}}
    cases = {
        "import sqlite3\nfrom support import run_cli\n": True,
        "import sqlite3\nimport support\n": True,
        "import sqlite3\nfrom support import plain\n": False,
        "import sqlite3\nfrom whole import anything\n": True,
        "import sqlite3\nfrom other import run_cli\n": False,
    }
    for source, offends in cases.items():
        tree = ast.parse(source)
        assert (_reads_the_store(tree, frozenset(), helpers) and _imports_stdlib_sqlite3(tree)) is offends, source


def test_the_guard_sees_a_store_reached_through_a_hook_module(tmp_path):
    """RED WHEN a module that imports a hook module that imports the memory
    scripts (in any import shape, spelled from the hooks folder or from the
    plugin root, the hook's import inside a function included) and the
    standard `sqlite3` escapes, or a hook module that never imports them,
    or one under another package of the same inner name (`other.shared`,
    `pkg.hooks.shared`), is counted."""
    (tmp_path / "shared").mkdir()
    (tmp_path / "shared" / "writer.py").write_text(
        "def save():\n    from scripts import memory_api\n    return memory_api\n"
    )
    (tmp_path / "shared" / "reader.py").write_text("import json\n")
    (tmp_path / "top_hook.py").write_text("from scripts.database import db_connection\n")
    hooks = _store_hooks(tmp_path)
    assert hooks == {"shared.writer", "top_hook"}
    cases = {
        "import sqlite3\nfrom shared import writer\n": True,
        "import sqlite3\nfrom shared.writer import save\n": True,
        "import sqlite3\nimport shared.writer\n": True,
        "import sqlite3\nimport top_hook\n": True,
        "import sqlite3\nfrom shared import reader\n": False,
        "import sqlite3\nfrom shared.reader import load\n": False,
        # The same modules spelled from the plugin root.
        "import sqlite3\nfrom hooks.shared import writer\n": True,
        "import sqlite3\nfrom hooks.shared.writer import save\n": True,
        "import sqlite3\nimport hooks.shared.writer\n": True,
        "import sqlite3\nfrom hooks import top_hook\n": True,
        "import sqlite3\nfrom hooks.shared import reader\n": False,
        "import sqlite3\nfrom hooks.shared.reader import load\n": False,
        "import sqlite3\nfrom other.shared.writer import save\n": False,
        # `hooks.` is taken off only as the leading part of the name.
        "import sqlite3\nfrom pkg.hooks.shared.writer import save\n": False,
        "import sqlite3\nimport pkg.hooks.shared.writer\n": False,
    }
    for source, offends in cases.items():
        tree = ast.parse(source)
        assert (_reads_the_store(tree, frozenset(), {}, hooks) and _imports_stdlib_sqlite3(tree)) is offends, source


def test_the_real_backlog_hook_is_a_store_hook():
    """Control on the real hooks: `shared.backlog` imports the memory API
    where it writes. RED WHEN the scan does not find it."""
    assert "shared.backlog" in _store_hooks()


def test_a_file_name_is_a_uri_only_when_the_open_says_so(tmp_path, monkeypatch):
    """The probe names the file SQLite opens: `file:store.db` is a URI with
    `uri=True` and a plain path, colon included, without it. RED WHEN the
    probe reads every `file:` name as a URI."""
    import os

    from fixtures.sqlite_copy_probe import _file_of

    monkeypatch.chdir(tmp_path)
    assert _file_of("file:store.db", True) == os.path.realpath("store.db")
    assert _file_of("file:store.db", False) == os.path.realpath("file:store.db")
    assert _file_of("file:store.db?mode=memory", True) is None


def test_the_real_cli_helper_is_a_store_helper():
    """Control on the real support modules: `memory_cli_envelope.cli_envelope`
    runs the memory CLI in process. RED WHEN the scan does not find it."""
    assert "cli_envelope" in _store_helpers().get("memory_cli_envelope", ())


def test_a_store_fixture_is_found_through_a_chain_of_fixtures(tmp_path):
    """The transitive pass: a fixtures module that imports one that imports
    the memory scripts reaches the store too, at any depth, and one that
    imports neither does not. RED WHEN the pass stops after the direct
    readers."""
    (tmp_path / "direct.py").write_text("from scripts.database import db_connection\n")
    (tmp_path / "once.py").write_text("from fixtures.direct import helper\n")
    (tmp_path / "twice.py").write_text("from fixtures import once\n")
    (tmp_path / "plain.py").write_text("import json\n")
    assert _store_fixtures(tmp_path) == {"direct", "once", "twice"}


def test_the_store_fixtures_include_a_fixture_that_reaches_the_store():
    """Control on the real fixtures directory: identity_routes imports the
    memory scripts, so it is a store fixture. RED WHEN the fixture scan finds
    none."""
    assert "identity_routes" in _store_fixtures()


def _fake_store_driver():
    """A second driver object over the standard module, so the probe sees two
    kinds wherever it runs (one SQLite copy or two)."""
    import types

    return types.SimpleNamespace(connect=STDLIB_SQLITE3.connect, Connection=STDLIB_SQLITE3.Connection)


def test_the_probe_catches_a_held_connection_across_a_store_open_and_close(tmp_path, monkeypatch):
    """The held-connection shape: a standard-library connection held open while the
    store code opens and closes its own connection to the same file. RED WHEN
    the probe records nothing, or does not name the file and both sites."""
    store_driver = _fake_store_driver()
    probe = CopyProbe(STDLIB_SQLITE3, store_driver)
    probe.install(monkeypatch)
    db = tmp_path / "store.db"
    held = STDLIB_SQLITE3.connect(str(db))
    held.execute("CREATE TABLE t (x)")
    held.commit()
    store = store_driver.connect(str(db))
    store.execute("SELECT * FROM t").fetchall()
    store.close()
    held.close()
    assert len(probe.overlaps) == 2, probe.overlaps
    assert all(str(db.resolve()) in line for line in probe.overlaps), probe.overlaps
    assert "store-code connection opened at test_store_sqlite_copy_guard.py:" in probe.overlaps[0], probe.overlaps
    assert "standard-library connection opened at test_store_sqlite_copy_guard.py:" in probe.overlaps[0], probe.overlaps
    assert "store-code connection closed at" in probe.overlaps[1], probe.overlaps


def test_the_probe_passes_connections_that_never_overlap(tmp_path, monkeypatch):
    """Control: one after the other on one file, and both at once on two
    files, record nothing."""
    store_driver = _fake_store_driver()
    probe = CopyProbe(STDLIB_SQLITE3, store_driver)
    probe.install(monkeypatch)
    first = STDLIB_SQLITE3.connect(str(tmp_path / "a.db"))
    first.close()
    store_driver.connect(str(tmp_path / "a.db")).close()
    other = STDLIB_SQLITE3.connect(str(tmp_path / "b.db"))
    store_driver.connect(str(tmp_path / "a.db")).close()
    other.close()
    assert probe.overlaps == [], probe.overlaps


# The driver modules whose `connect` the probe wraps, by import name.
_DRIVER_MODULES = frozenset({"sqlite3", "sqlite3.dbapi2", "pysqlite3", "pysqlite3.dbapi2"})
# Names a from-import may bind a driver module to.
_DRIVER_NAMES = frozenset({"sqlite3", "pysqlite3", "dbapi2"})


def _probe_bypasses(tree):
    """Every way an ALLOWED module could reach a `connect` the probe does not
    wrap: importing `connect` or `Connection` from a driver, importing a
    driver's `dbapi2` submodule (its own `connect` binding), and taking
    `<driver>.connect` at import time (a module-level alias, a default
    argument, a decorator), before the fixture installs the probe; binding a
    driver re-exported by another module, or importing one by name through
    `importlib.import_module` or `__import__`; and calling
    `<driver>.Connection(...)` anywhere, since the probe wraps `connect`
    only; calling `<driver>.connect(...)` at import time (module or class
    level, a default argument, a decorator), before the probe installs;
    reaching a driver's `dbapi2` attribute, whose `connect` is its own
    binding; and a session- or package-scoped fixture, which runs before the
    module's probe is installed. A driver is a name bound to one or a
    module's `sqlite3` or `pysqlite3` attribute (`database.sqlite3`), and
    `<driver>.Connection` taken at import time counts as `connect` does. A
    call `<driver>.connect(...)` inside a function runs after the probe
    installs, so it is wrapped. `getattr`, `sys.modules` and
    `importlib.import_module` with a variable are left out: no good-faith
    edit writes them to open a store."""
    found = []
    drivers = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in _DRIVER_MODULES:
                    drivers.add(alias.asname or alias.name.split(".")[0])
                if alias.name.endswith(".dbapi2"):
                    found.append(f"line {node.lineno}: import {alias.name}")
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            if node.module in _DRIVER_MODULES:
                found.append(f"line {node.lineno}: from {node.module} import ...")
            for alias in node.names:
                if (node.module, alias.name) == ("scripts.database", "sqlite3"):
                    drivers.add(alias.asname or alias.name)
                elif alias.name in _DRIVER_NAMES and node.module not in _DRIVER_MODULES:
                    # A driver re-exported by another module (`from scripts.graph
                    # import sqlite3`): only database's is the store driver.
                    found.append(f"line {node.lineno}: from {node.module} import {alias.name}")
        elif isinstance(node, ast.Call):
            func = node.func
            dynamic = (isinstance(func, ast.Name) and func.id in ("__import__", "import_module")) or (
                isinstance(func, ast.Attribute) and func.attr == "import_module"
            )
            if dynamic and node.args and isinstance(node.args[0], ast.Constant):
                name = node.args[0].value
                if isinstance(name, str) and (name in _DRIVER_MODULES or name.endswith(".dbapi2")):
                    found.append(f"line {node.lineno}: imports {name!r} by name")

    def is_driver(node):
        # A name bound to a driver, or a driver reached through a module's
        # attribute (`database.sqlite3`, `scripts.database.sqlite3`).
        return (isinstance(node, ast.Name) and node.id in drivers) or (
            isinstance(node, ast.Attribute) and node.attr in ("sqlite3", "pysqlite3")
        )

    def is_fixture_scope_wider_than_module(decorator):
        func = decorator.func if isinstance(decorator, ast.Call) else None
        named = (isinstance(func, ast.Attribute) and func.attr == "fixture") or (
            isinstance(func, ast.Name) and func.id == "fixture"
        )
        return named and any(
            keyword.arg == "scope" and isinstance(keyword.value, ast.Constant)
            and keyword.value.value in ("session", "package")
            for keyword in decorator.keywords
        )

    def import_time(node, called=False):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            for part in list(node.args.defaults) + [d for d in node.args.kw_defaults if d is not None]:
                import_time(part)
            for decorator in getattr(node, "decorator_list", []):
                import_time(decorator)
            return
        if isinstance(node, ast.Call):
            import_time(node.func, called=True)
            for part in list(node.args) + [keyword.value for keyword in node.keywords]:
                import_time(part)
            return
        if (
            isinstance(node, ast.Attribute)
            and node.attr in ("connect", "Connection")
            and is_driver(node.value)
        ):
            # Called or taken, it runs at import, before the probe installs.
            how = "called" if called else "taken"
            found.append(f"line {node.lineno}: {ast.unparse(node)} {how} at import time")
        for child in ast.iter_child_nodes(node):
            import_time(child)

    import_time(tree)
    for node in ast.walk(tree):
        func = getattr(node, "func", None)
        if (
            isinstance(node, ast.Call)
            and isinstance(func, ast.Attribute)
            and func.attr == "Connection"
            and is_driver(func.value)
        ):
            line = f"line {node.lineno}: {ast.unparse(func)}(...) called"
            if line not in found:
                found.append(line)
        if isinstance(node, ast.Attribute) and node.attr == "dbapi2" and is_driver(node.value):
            # `sqlite3.dbapi2.connect` is its own binding, which the probe
            # leaves unwrapped.
            found.append(f"line {node.lineno}: {ast.unparse(node)} reached")
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for decorator in node.decorator_list:
                if is_fixture_scope_wider_than_module(decorator):
                    # A session or package fixture runs before the module's
                    # probe is installed.
                    found.append(f"line {node.lineno}: fixture {node.name} is wider than the module")
    return found


def test_no_allowlisted_module_reaches_an_unwrapped_connect():
    """RED WHEN an ALLOWED module imports `connect` from a driver, imports a
    driver's `dbapi2`, or takes `<driver>.connect` at import time: the probe
    wraps the module attribute when a test starts, so those reach the real
    `connect` and an overlap would go unrecorded."""
    bypasses = {}
    for name in ALLOWED:
        found = _probe_bypasses(ast.parse((TESTS / name).read_text(encoding="utf-8")))
        if found:
            bypasses[name] = found
    assert not bypasses, bypasses


def test_the_bypass_scan_sees_each_form():
    """Control: each bypass form is caught, and a call inside a test is not."""
    cases = {
        "from sqlite3 import connect\n": True,
        "from sqlite3 import Connection\n": True,
        "from sqlite3.dbapi2 import connect\n": True,
        "import sqlite3.dbapi2\n": True,
        "import sqlite3\nconnect = sqlite3.connect\n": True,
        "import sqlite3 as std\nCONNECT = {'c': std.connect}\n": True,
        "import sqlite3\ndef f(c=sqlite3.connect):\n    return c\n": True,
        "from scripts.database import sqlite3 as store\nopen_store = store.connect\n": True,
        "import sqlite3\ndef test_x(tmp_path):\n    sqlite3.connect(str(tmp_path / 'a.db')).close()\n": False,
        "import sqlite3\ndef helper():\n    c = sqlite3.connect\n    return c(':memory:')\n": False,
        "from scripts.graph import sqlite3\n": True,
        "from scripts.search import pysqlite3\n": True,
        "from somewhere import dbapi2\n": True,
        "import importlib\ndef f():\n    return importlib.import_module('sqlite3')\n": True,
        "def f():\n    return __import__('pysqlite3.dbapi2')\n": True,
        "import sqlite3\ndef test_x(p):\n    sqlite3.Connection(str(p))\n": True,
        "from scripts.database import sqlite3 as store\nc = None\ndef f(p):\n    return store.Connection(p)\n": True,
        "from scripts.database import sqlite3\n": False,
        "import importlib\ndef f():\n    return importlib.import_module('json')\n": False,
        "import sqlite3\nConn = sqlite3.Connection\ndef f(p):\n    return Conn(p)\n": True,
        "import sqlite3\nclass Sub(sqlite3.Connection):\n    pass\n": True,
        "from importlib import import_module\ndef f():\n    return import_module('sqlite3')\n": True,
        "import sqlite3\ndef f(p):\n    return sqlite3.dbapi2.connect(p)\n": True,
        "from scripts import database\nopen_store = database.sqlite3.connect\n": True,
        "import scripts.database\nopen_store = scripts.database.sqlite3.connect\n": True,
        "from scripts import database\ndef f(p):\n    return database.sqlite3.Connection(p)\n": True,
        "import pytest\n@pytest.fixture(scope='session')\ndef s():\n    pass\n": True,
        "from pytest import fixture\n@fixture(scope='package')\ndef s():\n    pass\n": True,
        "import pytest\n@pytest.fixture(scope='module')\ndef s():\n    pass\n": False,
        "from scripts import database\ndef f(p):\n    return database.sqlite3.connect(p)\n": False,
        "import sqlite3\ndef f():\n    class Sub(sqlite3.Connection):\n        pass\n    return sqlite3.connect(':memory:', factory=Sub)\n": False,
        "import importlib\nNAME = 'sqlite3'\ndef f():\n    return importlib.import_module(NAME)\n": False,
        "import sqlite3\nCONN = sqlite3.connect('x')\n": True,
        "from scripts.database import sqlite3\nclass Rig:\n    conn = sqlite3.connect('x')\n": True,
    }
    for source, bypasses in cases.items():
        assert bool(_probe_bypasses(ast.parse(source))) is bypasses, source


def test_a_module_probe_reports_an_overlap_from_before_a_test_once(tmp_path, monkeypatch):
    """A module-scoped fixture's overlap happens before any test starts: the
    module probe holds it for the next test's report, which names it once.
    RED WHEN an overlap recorded before a test is dropped, or reported
    twice."""
    from fixtures.sqlite_copy_probe import ModuleProbe

    store_driver = _fake_store_driver()
    module_probe = ModuleProbe(STDLIB_SQLITE3, store_driver)
    module_probe.install(monkeypatch)
    db = tmp_path / "store.db"
    held = STDLIB_SQLITE3.connect(str(db))
    store_driver.connect(str(db)).close()
    held.close()
    first = module_probe.unreported()
    assert len(first) == 2 and all(str(db.resolve()) in line for line in first), first
    assert module_probe.unreported() == []


def test_the_probe_passes_a_positional_factory_through(tmp_path, monkeypatch):
    """connect's positional arguments, a factory among them, go through
    unchanged. RED WHEN a positional factory makes the probe raise TypeError,
    or the connection is not of the caller's class."""

    class SubConn(STDLIB_SQLITE3.Connection):
        pass

    store_driver = _fake_store_driver()
    probe = CopyProbe(STDLIB_SQLITE3, store_driver)
    probe.install(monkeypatch)
    connection = STDLIB_SQLITE3.connect(str(tmp_path / "a.db"), 5.0, 0, None, True, SubConn)
    try:
        assert isinstance(connection, SubConn)
        assert connection.isolation_level is None
    finally:
        connection.close()
    assert probe.overlaps == [], probe.overlaps


def test_the_probe_sees_a_hard_link_as_the_same_file(tmp_path, monkeypatch):
    """A file is one file by its device and inode. RED WHEN a store-code
    connection through a hard link escapes a standard-library connection held
    on the original name."""
    import os

    store_driver = _fake_store_driver()
    probe = CopyProbe(STDLIB_SQLITE3, store_driver)
    probe.install(monkeypatch)
    original = tmp_path / "store.db"
    held = STDLIB_SQLITE3.connect(str(original))
    held.execute("CREATE TABLE t (x)")
    held.commit()
    os.link(original, tmp_path / "linked.db")
    store_driver.connect(str(tmp_path / "linked.db")).close()
    held.close()
    assert len(probe.overlaps) == 2, probe.overlaps


def test_the_listed_plugin_modules_are_all_that_open_the_standard_sqlite3():
    """`STDLIB_SQLITE3_USERS` is whole: every plugin module outside the tests
    and the memory scripts whose own source imports the standard `sqlite3`
    is listed. RED WHEN a new one is not (a store test that imports it would
    run with no probe), or a listed one is gone.

    NOT READ: an import by a computed name, and the memory scripts
    themselves, which a store test reaches as the store."""
    plugin = TESTS.parent
    found = set()
    for path in plugin.rglob("*.py"):
        relative = path.relative_to(plugin)
        if (
            "__pycache__" in relative.parts or relative.parts[0] == "tests"
            or path.name.startswith("test_") or SCRIPTS in path.parents
        ):
            continue
        tree = _tree(path)
        if any(module.split(".")[0] == "sqlite3" for module, _name in _imports(tree)):
            found.add(relative.as_posix())
    listed = {"scripts/" + dotted.replace(".", "/") + ".py" for dotted in STDLIB_SQLITE3_USERS}
    assert found == listed, (sorted(found - listed), sorted(listed - found))


def test_a_plugin_module_that_opens_the_standard_sqlite3_counts():
    """Control: importing a plugin module that opens the standard sqlite3
    itself counts as importing it, and each such module listed still does.
    RED WHEN `from memory_repair import shred_detect` beside the store reads
    as safe."""
    source = "from scripts.database import db_connection\nfrom memory_repair import shred_detect\n"
    assert _imports_stdlib_sqlite3(ast.parse(source))
    plugin = TESTS.parent
    for dotted in STDLIB_SQLITE3_USERS:
        path = plugin / "scripts" / (dotted.replace(".", "/") + ".py")
        assert _imports_stdlib_sqlite3(_tree(path)), dotted
