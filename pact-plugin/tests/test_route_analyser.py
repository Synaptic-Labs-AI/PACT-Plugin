"""The arms of the route census and value trace in
fixtures/route_analyser.py: every route entry condition is a route, no
git question takes a store-work value, and the analyser's own rows.

RUN TIME: most of this module's time is one build of the store-work trace
over the production code (`_store_work_taint_for`, one to four minutes by
machine load). It is built once for each process, keyed on the source it
reads, and every arm that needs it shares that build; the arm that runs
first pays for it, so a per-test timing names that arm, not a slow test.
The arms that need it sit in this module, so a parallel run that splits
by file, as the suite's runs do, builds it in one worker. A run that splits
by test builds it in each worker one of them lands on (an
`xdist_group` mark does not keep them together here: measured, the two
went to two workers under `--dist loadgroup`)."""
import contextlib
import functools

import pytest

from fixtures import route_analyser
from fixtures.route_analyser import (
    DETECTION_MODULES,
    PASS_SETUPS,
    PLUGIN_ROOT,
    SCRIPTS,
    _AFTER_DETECTION,
    _AFTER_DETECTION_ASKS,
    _ASK,
    _ASKS_ABOUT_RECORDED_DIRECTORY,
    _DetectionGraph,
    _INERT_BASE,
    _KIND_REASONS,
    _RecordingMonkeyPatch,
    _arguments_for,
    _class_names,
    _class_statement_names,
    _computed_callee_calls,
    _derived_reason,
    _derived_reasons_for,
    _env_reads,
    _field_values,
    _flow_allowed,
    _holds,
    _import_time_code,
    _imported_callable,
    _own_bindings,
    _module_bindings,
    _one_runner_problems,
    _own_class_values,
    _paragraph,
    _parse_files,
    _pass_entry_problems,
    _pass_openings,
    _renamed_local_rows,
    _script_module,
    _source_fingerprint,
    _store_reading_conditions,
    _store_work_git_taint,
    _table_callees,
    _traced_rows,
    _traced_sources,
    _two_askers,
    _unresolved_opening_locals,
    _value_sources,
    route_entry_conditions,
    route_inputs,
)


def test_the_census_root_holds_every_pass_opening():
    """Pin for the openings the census root (`route_inputs`) starts from,
    read through `_pass_openings` directly: it finds the
    places the memory scripts and the hooks open the detection pass,
    `cli.main`'s, a store's construction and `backlog.main`'s among them, and
    each of them and both `PASS_SETUPS` is a def the census reads, the block
    each opening runs included, and every method of the warning holder
    `backlog.main` builds there is a root. Each of `cli.main`'s two handler
    calls resolves, through the `_COMMANDS` table bound before the `with`
    (`_table_callees`), to every command function, and each of those is a
    def the opening's followed part calls, so the census reads the command
    work. If discovery finds nothing, drops a block or the holder's
    methods, or leaves a handler call unresolved, an environment read added
    there would pass unread, so this fails."""
    import ast

    graph = _DetectionGraph()
    for module in (*DETECTION_MODULES, *(module for module, _name in PASS_SETUPS)):
        graph.load(module)
    openings = _pass_openings(graph)
    assert {("cli", "main <pass opening>"), ("memory_api", "PACTMemory.__init__ <pass opening>"),
            ("memory_api", "PACTMemory.sync <pass opening>"),
            ("shared.backlog", "main <pass opening>")} <= set(openings)
    # Every opening a store method makes is one the census docstring names.
    named = " ".join(route_inputs.__doc__.split())
    assert [name for module, name in openings if module == "memory_api"
            and f"`{name.removesuffix(' <pass opening>')}`" not in named] == []
    assert [key for key in [*PASS_SETUPS, *openings] if key not in graph.defs] == []
    holder = graph.opening_classes.get(("shared.backlog", "_HeldWarnings"), [])
    assert {name for _module, name in holder} >= {"_HeldWarnings.__init__", "_HeldWarnings.__enter__",
                                                  "_HeldWarnings.__exit__", "_HeldWarnings.filter"}
    assert [key for key in holder if key not in graph.defs] == []
    key = ("cli", "main <pass opening>")
    handler_calls = [node for node in ast.walk(graph.defs[key])
                     if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "handler"]
    assert len(handler_calls) == 2  # the handler call in each of cli.main's two pass blocks
    resolved = {id(call): targets for call, targets in graph.opening_locals.get(key, [])}
    commands = graph.values["cli"]["_COMMANDS"]
    expected = sorted(graph.refers_to(value, "cli") for value in commands.values)
    assert len(expected) == len(set(expected)) >= 11 and None not in expected, expected  # control: the table
    for call in handler_calls:
        assert sorted(graph.refers_to(target, "cli") for target in resolved.get(id(call), [])) == expected
    followed = {graph.target(node, "cli") for node in ast.walk(openings[key]) if isinstance(node, ast.Call)}
    assert set(expected) <= followed and all(command in graph.defs for command in expected)


@pytest.mark.parametrize("prelude, binding, resolved", [
    ("TABLE = {'a': first, 'b': second}\n", "handler = TABLE.get(name)", ["first", "second"]),
    ("TABLE = {'a': first}\n", "handler = TABLE[name]", ["first"]),
    ("", "handler = first", ["first"]),
    ("TABLE = {'a': first}\nTABLE['b'] = second\n", "handler = TABLE.get(name)", []),
    ("TABLE = {'a': first, 'b': len}\n", "handler = TABLE.get(name)", []),
    ("TABLE = {'a': first}\n", "handler = make()", []),
    ("TABLE = {'a': first}\n", "handler = TABLE.get(name) or first", []),
], ids=[
    "table get", "table subscript", "a project function", "a table changed after its display",
    "a table holding a non-project function", "a local bound to a call", "a local bound to an expression",
])
def test_a_local_called_in_a_pass_block_resolves_through_its_table(tmp_path, monkeypatch, prelude, binding, resolved):
    """Rows for `_table_callees`: a call of a local bound before the `with`
    resolves to each project function a module-level dict display of them
    holds when the local looks the table up, or to the function itself;
    any other binding, and a table changed after its display, resolve to
    nothing, which `route_inputs` reports as a call of a local no table
    resolves."""
    import ast
    import sys

    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "m.py").write_text(
        "def first(args):\n    return args\n\ndef second(args):\n    return args\n\n"
        "def make():\n    return first\n\n" + prelude
        + f"\ndef main(name, args):\n    {binding}\n    return handler(args)\n"
    )
    monkeypatch.setattr(sys.modules[route_analyser.__name__], "_PROJECT_ROOTS", (tmp_path, PLUGIN_ROOT / "hooks"))
    graph = _DetectionGraph()
    assert graph.load("pkg.m")
    main = graph.defs[("pkg.m", "main")]
    call = next(node for node in ast.walk(main) if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "handler")
    targets = _table_callees(graph, "pkg.m", main, call)
    assert [graph.refers_to(target, "pkg.m")[1] for target in targets] == resolved
    graph.opening_locals = {("pkg.m", "main <pass opening>"): [(call, targets)]}
    reported = [condition for condition, _site in _unresolved_opening_locals(graph)]
    assert reported == ([] if resolved else [("call", "<call of a local no table resolves pkg.m: handler>")])


def test_a_scripts_package_import_names_the_script():
    """Row for `_script_module`: the memory scripts import one another through
    the `scripts` package (`from scripts.memory_api import PACTMemory` in
    `cli`), and the census names each by its file stem, so the package
    prefix is taken off a name that names a script, and kept on any other."""
    assert _script_module("scripts.memory_api.PACTMemory") == "memory_api.PACTMemory"
    assert _script_module("scripts.config") == "config"
    assert _script_module("scripts.no_such_script.f") == "scripts.no_such_script.f"
    assert _script_module("shared.backlog") == "shared.backlog"
    graph = _DetectionGraph()
    assert graph.load("cli")
    assert graph.project_name("PACTMemory", "cli") == ("memory_api", "PACTMemory")  # cli's own import


@pytest.mark.parametrize("source, init", [
    ("class Store:\n    def __init__(self):\n        pass\n", "Store.__init__"),
    ("class Store(Exception):\n    def __init__(self):\n        pass\n", "Store.__init__"),
    ("class Store:\n    pass\n", None),
    ("class Base:\n    pass\n\nclass Store(Base):\n    def __init__(self):\n        pass\n", "Store.__init__"),
    ("class Base:\n    def __init__(self):\n        pass\n\nclass Store(Base):\n    pass\n", "Base.__init__"),
    ("class Meta(type):\n    pass\n\nclass Base(metaclass=Meta):\n    pass\n\n"
     "class Store(Base):\n    def __init__(self):\n        pass\n", None),
    ("class Meta(type):\n    pass\n\nclass Store(metaclass=Meta):\n    def __init__(self):\n        pass\n", None),
    ("import functools\n\n@functools.total_ordering\nclass Store:\n    def __init__(self):\n        pass\n", None),
    ("class Store:\n    def __new__(cls):\n        return object.__new__(cls)\n"
     "    def __init__(self):\n        pass\n", None),
    ("import os\n\nclass Store:\n    def __init__(self):\n        self.root = 1\n\n"
     "    def __setattr__(self, name, value):\n        object.__setattr__(self, name, os.environ.get('X'))\n", None),
    ("import os\n\nclass Store:\n    def __init__(self):\n        self.root = 1\n\n"
     "    @property\n    def root(self):\n        return self._root\n\n"
     "    @root.setter\n    def root(self, value):\n        self._root = os.environ.get('X')\n", None),
    ("class Base:\n    def __setattr__(self, name, value):\n        object.__setattr__(self, name, value)\n\n"
     "class Store(Base):\n    def __init__(self):\n        self.root = 1\n", None),
], ids=[
    "a plain class", "a plain class on an outside base", "no __init__ to follow", "a plain project base",
    "an __init__ on a plain project base", "a project base with a metaclass",
    "a metaclass", "a decorator", "a __new__", "a __setattr__", "a property setter",
    "a project base with a __setattr__",
])
def test_a_plain_class_build_is_followed_into_its_init(tmp_path, monkeypatch, source, init):
    """Rows for `_DetectionGraph.callee`: a build of a `plain_class` is
    followed into the `__init__` its chain defines (`init_of`), its own or
    a plain project base's; a class with a class keyword, a decorator, a
    `__new__`, a `__setattr__` or a property setter (code that building it
    runs and the census does not follow), or a project base that has one, or
    one whose chain defines no `__init__`, is not followed, so its build
    gets no automatic reason. The build is reported either way
    (`_DetectionGraph.unread_call`), since a method called on an instance
    the census cannot type is not followed into the class."""
    import ast
    import sys

    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "m.py").write_text(source + "\n\ndef build():\n    return Store()\n")
    monkeypatch.setattr(sys.modules[route_analyser.__name__], "_PROJECT_ROOTS", (tmp_path, PLUGIN_ROOT / "hooks"))
    graph = _DetectionGraph()
    assert graph.load("pkg.m")
    build = graph.defs[("pkg.m", "build")]
    call = next(node for node in ast.walk(build) if isinstance(node, ast.Call))
    assert graph.callee(call, "pkg.m") == (None if init is None else ("pkg.m", init))
    assert graph.target(call, "pkg.m") is None and graph.unread_call(call, "pkg.m", build)  # still reported


_STORE = "class Store:\n    def read(self):\n        return 1\n\n"


@pytest.mark.parametrize("source, followed", [
    ("def helper(store):\n    return store.read()\n\ndef entry():\n    memory = Store()\n    helper(memory)\n", True),
    ("def helper(store):\n    return store.read()\n\ndef entry():\n    helper(store=Store())\n", True),
    ("def helper(store):\n    return store.read()\n\ndef middle(store):\n    helper(store)\n\n"
     "def entry():\n    middle(Store())\n", True),
    ("def helper(store):\n    return store.read()\n\ndef entry():\n    helper(Store())\n    helper(object())\n", False),
    ("def helper(store):\n    return store.read()\n\ndef make():\n    return Store()\n\n"
     "def entry():\n    helper(make())\n", False),
    ("def helper(store):\n    return store.read()\n\ndef entry():\n    helper(*[Store()])\n", False),
    ("def helper(first, store, last=None):\n    return store.read()\n\n"
     "def entry():\n    helper(*[1, object()], Store())\n", False),
    ("class Other:\n    def read(self):\n        return 2\n\ndef helper(store):\n    return store.read()\n\n"
     "def entry(flag):\n    memory = Store()\n    if flag:\n        memory = Other()\n    helper(memory)\n", False),
    ("def make():\n    return Store()\n\ndef helper(store):\n    return store.read()\n\n"
     "def entry(flag):\n    memory = Store()\n    if flag:\n        memory = make()\n    helper(memory)\n", False),
    ("def helper(store):\n    return store.read()\n\ndef entry():\n    helper(**{'store': Store()})\n", False),
    ("def helper(store):\n    return store.read()\n", False),
    ("def helper(store, *rest):\n    return store.read()\n\ndef entry():\n    helper(Store())\n", False),
    ("def helper(store):\n    return store.read()\n\ndef entry():\n    helper()\n", False),
    ("def helper(store):\n    return store.read()\n\ndef entry(store):\n    helper(store)\n", False),
], ids=[
    "a local built from the class", "a keyword build", "through a caller's typed parameter",
    "a caller passes another value", "a project function's result", "a starred argument",
    "a starred argument before it", "a local bound to two classes", "a local also bound to a result",
    "unpacked keywords", "no caller", "a variadic helper", "a caller passes nothing",
    "an untyped caller parameter",
])
def test_a_parameter_every_caller_passes_one_plain_class_is_followed(tmp_path, monkeypatch, source, followed):
    """Rows for `_DetectionGraph.parameter_class`: a method on a parameter of
    a top-level function is followed into the class when every call of the
    function passes a build of one `plain_class`, by position or keyword,
    directly, through a local or through a caller's parameter typed the
    same way. Any other caller, a starred or unpacked argument, a variadic
    helper, a missing argument or no caller at all leaves it untyped."""
    import ast
    import sys

    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "m.py").write_text(_STORE + source)
    monkeypatch.setattr(sys.modules[route_analyser.__name__], "_PROJECT_ROOTS", (tmp_path, PLUGIN_ROOT / "hooks"))
    graph = _DetectionGraph()
    assert graph.load("pkg.m")
    helper = graph.defs[("pkg.m", "helper")]
    call = next(node for node in ast.walk(helper) if isinstance(node, ast.Call))
    assert (graph.instance_target(call, "pkg.m", helper) == ("pkg.m", "Store.read")) is followed
    assert ({target for _node, target in graph.references(helper, "pkg.m")} == {("pkg.m", "Store.read")}) is followed


@pytest.mark.parametrize("source, reaches", [
    ("class Base:\n    def get(self):\n        return read_row()\n\nclass C(Base):\n    def get(self):\n"
     "        return super().get()\n\n    def ask(self):\n        return run(['git', '-C', self.get()])\n", True),
    ("def reads():\n    return read_row()\n\nfrom os import getcwd\n\n_TABLE = {'a': reads}\n\n"
     "def ask(k):\n    getcwd = _TABLE[k]\n    return run(['git', '-C', getcwd()])\n", True),
    ("def safe():\n    return 'x'\n\ndef reads():\n    return read_row()\n\n_TABLE = {'a': safe}\n\n"
     "def ask(k):\n    handler = _TABLE.get(k, reads)\n    return run(['git', '-C', handler()])\n", True),
    ("def ask():\n    def inner(p=read_row()):\n        return p\n    return run(['git', '-C', inner()])\n", True),
    ("def ask():\n    pick = lambda p: run(['git', '-C', p])\n    return pick(read_row())\n", True),
    ("def src():\n    return read_row()\n\nclass Store:\n    def __init__(self):\n        self.fn = src\n\n"
     "    def ask(self):\n        return run(['git', '-C', self.fn()])\n", True),
    ("def src():\n    return read_row()\n\nclass Store:\n    def __init__(self):\n        self.fn = src\n\n"
     "    def ask(self):\n        runner = self.fn\n        return run(['git', '-C', runner()])\n", True),
    ("def fill(lst):\n    lst.append(read_row())\n\n"
     "def ask(obj):\n    fill(obj.items)\n    return run(['git', '-C', obj.items[0]])\n", True),
    ("def ask(obj):\n    alias = obj.items\n    alias.append(read_row())\n    return run(['git', '-C', obj.items[0]])\n",
     True),
    ("def ask(a, b):\n    return run(['git', '-C', b])\n\n"
     "def entry(xs):\n    return ask(*xs, read_row())\n", True),
    # A node whose proof failed is not proved when it is met again.
    ("class Memory:\n    def me(self, other):\n        return other\n\n    def save(self):\n        return read_row()\n\n"
     "def ask():\n    x = Memory()\n    y = x.me(x)\n    return run(['git', '-C', y.save()])\n", True),
    ("class Memory:\n    def me(self, other):\n        return other\n\n    def save(self):\n        return read_row()\n\n"
     "def ask():\n    x = Memory()\n    y = x.me(Memory())\n    return run(['git', '-C', y.save()])\n", True),
    ("def ask(directory):\n    return run(['git', '-C', directory])\n\n"
     "def entry():\n    value = read_row()\n    return ask(value)\n", True),
    ("def ask(directory):\n    command = ['git', '-C', directory]\n    return run(command)\n\n"
     "def entry():\n    return ask(read_row())\n", True),
    ("class Store:\n    def load(self):\n        self.seen = read_row()\n\n"
     "    def ask(self):\n        return run(['git', '-C', self.seen])\n", True),
    ("def ask(directory):\n    return run(['git', '-C', directory])\n\n"
     "def entry():\n    value = read_row()\n    return ask(directory=value)\n", True),
    ("def ask(directory):\n    return run(['git', '-C', directory])\n\n"
     "def entry(root):\n    read_row()\n    return ask(root)\n", False),
    ("class Store:\n    def load(self):\n        self.seen = 'constant'\n        read_row()\n\n"
     "    def ask(self):\n        return run(['git', '-C', self.seen])\n", False),
    ("def helper():\n    return read_row()\n\n" + _ASK + "helper()])\n", True),
    ("def helper():\n    read_row()\n    return 'here'\n\n" + _ASK + "helper()])\n", False),
    ("def helper(value):\n    return value\n\n" + _ASK + "helper('here')])\n\n"
     "def other():\n    return helper(read_row())\n", False),
    ("def ask():\n    argv = ['git']\n    argv.append(read_row())\n    return run(argv)\n", True),
    ("def ask():\n    argv = ['git', '-C', '.']\n    argv[2] = read_row()\n    return run(argv)\n", True),
    ("def fill(items):\n    items.extend([read_row()])\n\n"
     "def ask():\n    argv = ['git']\n    fill(argv)\n    return run(argv)\n", True),
    ("def ask():\n    argv = ['git']\n    alias = argv\n    alias.append(read_row())\n    return run(argv)\n", True),
    ("def ask():\n    argv = ['git']\n    argv.append('status')\n    read_row()\n    return run(argv)\n", False),
    ("def ask():\n    table = {}\n    table['k'] = read_row()\n    return run(['git', '-C', table.get('k')])\n", True),
    ("def ask():\n    items = []\n    items.append(read_row())\n    return run(['git', '-C', items.pop()])\n", True),
    ("_SEEN = {}\n\ndef load():\n    _SEEN['root'] = read_row()\n\n" + _ASK + "_SEEN['root']])\n", True),
    ("def ask():\n    value0 = read_row()\n" + "".join(f"    value{n} = value{n - 1}\n" for n in range(1, 10))
     + "    return run(['git', '-C', value9])\n", True),
    ("def first(value):\n    return second(value)\n\n"
     "def second(value):\n    return first(value) if value else read_row()\n\n"
     + _ASK + "first('')])\n", True),
    ("def ask(*parts):\n    return run(['git', *parts])\n\ndef entry():\n    return ask(*[read_row()])\n", True),
    ("def ask(flag, directory):\n    return run(['git', '-C', directory])\n\n"
     "def entry():\n    return ask(*['-q', read_row()])\n", True),
    ("def ask(**options):\n    return run(['git', '-C', options['root']])\n\n"
     "def entry():\n    return ask(root=read_row())\n", True),
    ("def helper():\n    return read_row()\n\n"
     "def ask():\n    getter = helper\n    return run(['git', '-C', getter()])\n", True),
    ("def ask():\n    def nested():\n        return read_row()\n    return run(['git', '-C', nested()])\n", True),
    ("def ask():\n    key = 'here'\n    [key for key in [read_row()]]\n    return run(['git', '-C', key])\n", False),
    ("class Store:\n    def load(self):\n        self.a = read_row()\n        self.b = 'here'\n\n"
     "    def ask(self):\n        return run(['git', '-C', getattr(self, 'b')])\n", False),
    ("class Store:\n    def load(self):\n        self.a = read_row()\n\n"
     "    def ask(self):\n        return run(['git', '-C', getattr(self, 'a')])\n", True),
    ("class Store:\n    def __init__(self):\n        self.root = 'here'\n\n"
     "    def search(self):\n        self.status = read_row()\n        return ask(self)\n\n"
     "def ask(memory):\n    return run(['git', '-C', str(memory.root)])\n", False),
    ("class Store:\n    def __init__(self):\n        self.root = 'here'\n\n"
     "    def search(self):\n        self.root = read_row()\n        return ask(self)\n\n"
     "def ask(memory):\n    return run(['git', '-C', str(memory.root)])\n", True),
    ("class Store:\n    def __init__(self):\n        self.root = 'here'\n\n"
     "    def search(self):\n        self.status = read_row()\n        return ask(self)\n\n"
     "def ask(memory):\n    return run(['git', '-C', str(getattr(memory, 'root'))])\n", False),
    ("class Store:\n    def __init__(self):\n        self.root = 'here'\n\n"
     "    def search(self):\n        self.status = read_row()\n        return ask(self)\n\n"
     "def ask(memory):\n    return run(['git', '-C', memory.status])\n", True),
    ("def src():\n    return read_row()\n\nclass Store:\n    def __init__(self, fn):\n        self.fn = fn\n\n"
     "    def ask(self):\n        return run(['git', '-C', self.fn()])\n\ndef entry():\n    return Store(src)\n", True),
    ("def src():\n    return read_row()\n\nclass Store:\n    def __init__(self, fn):\n        self.fn = fn\n\n"
     "    def ask(self):\n        return run(['git', '-C', self.fn()])\n\ndef entry():\n    return Store(fn=src)\n", True),
    ("class Store:\n    def load(self):\n        self.seen, self.other = read_row(), 'x'\n\n"
     "    def ask(self):\n        return run(['git', '-C', self.seen])\n", True),
    ("class Store:\n    def load(self):\n        self.seen, self.other = 'x', read_row()\n\n"
     "    def ask(self):\n        return run(['git', '-C', self.seen])\n", False),
    ("class Store:\n    def load(self, pair):\n        self.seen, self.other = pair\n\n"
     "    def ask(self):\n        return run(['git', '-C', self.seen])\n\ndef entry(s):\n    s.load((read_row(), 1))\n", True),
    ("class Store:\n    def load(self):\n        for self.seen in [read_row()]:\n            pass\n\n"
     "    def ask(self):\n        return run(['git', '-C', self.seen])\n", True),
    ("class Store:\n    def load(self):\n        with read_row() as self.seen:\n            pass\n\n"
     "    def ask(self):\n        return run(['git', '-C', self.seen])\n", True),
    ("class Box:\n    def strip(self):\n        return read_row()\n\nclass Store:\n    def load(self):\n"
     "        [None for self.seen in [Box()]]\n\n    def ask(self):\n        return run(['git', '-C', self.seen.strip()])\n",
     True),
], ids=[
    "through a super() call",
    "through a table lookup bound to a local that shadows an import",
    "through a table lookup's default",
    "through a nested function's default", "through a lambda bound to a local and called",
    "through a function stored on an attribute and called there",
    "through a function stored on an attribute and called from a local",
    "through an attribute handed to a writer", "through a local bound to the attribute",
    "through a positional argument after a starred one",
    "a value whose proof failed met again", "control: the same call on another object",
    "through a caller's local", "through the callee's own local", "through a self attribute",
    "through a keyword argument", "a read beside the question", "an attribute bound to a constant",
    "through a helper's return", "a helper that returns a constant", "a helper called elsewhere with a read",
    "through a container's writer method", "through an item assignment", "through a write a callee makes",
    "through an alias of the container", "a container written only with constants",
    "through a container read back with get", "through a container read back with pop",
    "through a module-level table a function writes", "through a chain of nine steps",
    "through a cycle of two functions", "through a starred argument", "through a starred argument filling a named one", "through unpacked keywords", "through a local holding the function",
    "through a nested function's return", "a comprehension variable of the same name",
    "an attribute getattr names that holds a constant", "an attribute getattr names that holds the read",
    "a helper handed the object reads one field the work does not write",
    "a helper handed the object reads the field the work writes",
    "a helper handed the object reads one field through getattr",
    "a helper handed the object reads the field holding the read",
    "through a constructor's positional argument", "through a constructor's keyword argument",
    "through a tuple target's matching element", "a tuple target's other element",
    "through a tuple target unpacking a parameter", "through a for target", "through a with target",
    "through a method of an attribute bound only by a form the attribute listing misses",
])
def test_a_git_argument_is_traced_to_every_value_that_reaches_it(tmp_path, monkeypatch, source, reaches):
    """Rows for `_traced_sources`: a value that can reach an argument of a git
    command is found through a local, a caller's argument by position,
    keyword, star or unpacking, a `self` attribute (also named by a literal
    `getattr`), a helper's return, a local or nested function holding the
    callee, a module-level table a function writes, and every write into a
    container (a writer method, an item assignment, an alias, a callee),
    on a chain of any length and through a cycle, which ends. A helper's
    parameter read as `p.attr` carries only that attribute of the object
    handed to it, so a write into another attribute of that object is not
    followed. A constructor call binds its arguments after `self`; a tuple,
    `for` or `with` target binds each part; and an attribute that something
    stores but whose values the listing misses is not read as built-in. A
    read beside the question, a constant, a
    helper's own read it does not return, an argument another call passes
    (the trace enters a function through one call and reads that call's
    arguments), and a comprehension's own variable are not."""
    sources, unresolved = _traced_rows(tmp_path, monkeypatch, source)
    assert ("read_row" in sources) is reaches, sources
    assert unresolved == [], unresolved


@pytest.mark.parametrize("source, why", [
    ("def ask(table):\n    return run(['git', '-C', table['root']()])\n\n"
     "def entry():\n    return ask({'root': read_row})\n", "a call of a computed callee"),
    ("def make():\n    return object()\n\n"
     "def ask(getter):\n    return run(['git', '-C', getter()])\n\n"
     "def entry():\n    return ask(make())\n", "a callable that is neither a lambda nor a project function"),
    ("def ask(path):\n    return run(['git', '-C', path])\n\n"
     "def entry():\n    return sorted(['a'], key=ask)\n",
     "a parameter of a function used as a value whose calls cannot be seen"),
    ("def safe():\n    return 'x'\n\ndef reads():\n    return read_row()\n\n_TABLE = {'a': safe}\n\n"
     "def fill(t):\n    t['a'] = reads\n\ndef setup():\n    fill(_TABLE)\n\n"
     "def ask(k):\n    handler = _TABLE[k]\n    return run(['git', '-C', handler()])\n",
     "a callable that is neither a lambda nor a project function"),
    ("def safe():\n    return 'x'\n\ndef reads():\n    return read_row()\n\n_TABLE = {'a': safe}\n\n"
     "def setup():\n    dict.update(_TABLE, a=reads)\n\n"
     "def ask(k):\n    handler = _TABLE[k]\n    return run(['git', '-C', handler()])\n",
     "a callable that is neither a lambda nor a project function"),
    ("def safe():\n    return 'x'\n\ndef reads():\n    return read_row()\n\n_TABLE = {'a': safe}\n\n"
     "def setup():\n    other = _TABLE\n    other['a'] = reads\n\n"
     "def ask(k):\n    handler = _TABLE[k]\n    return run(['git', '-C', handler()])\n",
     "a callable that is neither a lambda nor a project function"),
], ids=["a computed callee", "a callable from a call no trace can name", "a function handed to the standard library",
        "a table a helper writes into", "a table dict.update writes into", "a table written through an alias"])
def test_a_git_argument_the_trace_cannot_follow_fails_closed(tmp_path, monkeypatch, source, why):
    """Rows for `_traced_sources`' fail-closed forms: a value the trace cannot
    follow is reported in `unresolved`, which fails the pin, rather than
    read as harmless."""
    _sources, unresolved = _traced_rows(tmp_path, monkeypatch, source)
    assert any(item.startswith(why) for item in unresolved), unresolved


# Each form `_traced_sources`' first ADVERSARIAL-ONLY list names (the anchor,
# as its docstring writes it), with a row the trace does not follow.
_NOT_FOLLOWED_ROWS = {
    "`setattr`": "class Box:\n    pass\n\ndef ask():\n    box = Box()\n    setattr(box, 'root', read_row())\n"
                 "    return run(['git', '-C', box.root])\n",
    "`vars()`": "class Box:\n    pass\n\ndef ask():\n    box = Box()\n    vars(box)['root'] = read_row()\n"
                "    return run(['git', '-C', box.root])\n",
    "`__dict__`": "class Box:\n    pass\n\ndef ask():\n    box = Box()\n    box.__dict__['root'] = read_row()\n"
                  "    return run(['git', '-C', box.root])\n",
    "`globals()`": "ROOT = 'here'\n\ndef load():\n    globals()['ROOT'] = read_row()\n\n" + _ASK + "ROOT])\n",
    "`locals()`": "def ask():\n    root = 'here'\n    locals()['root'] = read_row()\n    return run(['git', '-C', root])\n",
    "`list.append(argv, value)`": "def ask():\n    argv = ['git']\n    list.append(argv, read_row())\n    return run(argv)\n",
    "`operator.setitem`": "def ask():\n    argv = ['git', '-C', '.']\n    operator.setitem(argv, 2, read_row())\n"
                          "    return run(argv)\n",
    "a value carried out of a function by an exception it raises": "def ask():\n    try:\n        raise ValueError(read_row())\n    except ValueError as error:\n"
                 "        return run(['git', '-C', error.args[0]])\n",
}


# Each form `_traced_sources`' second ADVERSARIAL-ONLY list names, with a row
# read as the built-in only.
_READ_AS_BUILTIN_ROWS = {
    "`:=`": "def ask(item, holder):\n    if isinstance(item, dict):\n"
            "        [item := other for other in holder]\n        return run(['git', '-C', item.get('root')])\n",
    "nested function": "def ask(item, holder):\n    if isinstance(item, dict):\n        def swap():\n"
                       "            nonlocal item\n            item = holder[0]\n        swap()\n"
                       "        return run(['git', '-C', item.get('root')])\n",
    "reaches its class through a table": "class Found:\n    reason: dict = None\n\nKINDS = {'found': Found}\n\ndef make(holder):\n"
             "    return KINDS['found'](holder)\n\ndef ask(found):\n    return run(['git', '-C', found.reason.get('root')])\n",
    "`getattr`": "import sys\n\nclass Found:\n    reason: dict = None\n\ndef make(holder):\n"
                 "    return getattr(sys.modules[__name__], 'Found')(holder)\n\n"
                 "def ask(found):\n    return run(['git', '-C', found.reason.get('root')])\n",
}


# The honest forms beside them, each followed: a write by a method of the
# object or an attribute assignment; a narrowed local rebound in the
# function's own statements (in a branch, in a loop that reads it before the
# rebinding on its next pass); and a positional build by the class's name, a
# local bound to it or to a choice of classes, a classmethod's `cls`,
# `type(self)` and `self.__class__`.
_FOLLOWED_ROWS = {
    "an attribute assignment": "class Box:\n    pass\n\ndef ask():\n    box = Box()\n    box.root = read_row()\n"
                               "    return run(['git', '-C', box.root])\n",
    # Measured as followed, though a review read them as lost: a nested
    # function handed on as a value, and a callee unpacked from a tuple.
    "a nested function handed on": "def ask():\n    def inner():\n        return read_row()\n"
                                   "    return run(['git', '-C', call_it(inner)])\n\ndef call_it(fn):\n    return fn()\n",
    "a callee unpacked from a tuple": "def src():\n    return read_row()\n\ndef pair():\n    return src, None\n\n"
                                      "def ask():\n    getter, _ = pair()\n    return run(['git', '-C', getter()])\n",
    "a narrowed local rebound in its branch": "def ask(item, holder):\n    if isinstance(item, dict):\n"
                                              "        item = holder[0]\n        return run(['git', '-C', item.get('root')])\n",
    "a narrowed local rebound after an early return": "def ask(item, holder):\n    if not isinstance(item, dict):\n"
                                                       "        return None\n    item = holder[0]\n"
                                                       "    return run(['git', '-C', item.get('root')])\n",
    "a narrowed local rebound by a loop": "def ask(item, holder):\n    if isinstance(item, dict):\n"
                                          "        for item in holder:\n"
                                          "            return run(['git', '-C', item.get('root')])\n",
    "a narrowed local rebound later in a loop": "def ask(item, holder):\n    if isinstance(item, dict):\n"
                                                "        for other in holder:\n"
                                                "            run(['git', '-C', item.get('root')])\n            item = other\n",
    "a narrowed local rebound with a with item": "def ask(item, holder):\n    if isinstance(item, dict):\n"
                                                 "        with holder as item:\n"
                                                 "            return run(['git', '-C', item.get('root')])\n",
    "a build by the class's name": "class Found:\n    reason: dict = None\n\ndef make(holder):\n    return Found(holder)\n\n"
                                   "def ask(found):\n    return run(['git', '-C', found.reason.get('root')])\n",
    "a build through a local bound to the class": "class Found:\n    reason: dict = None\n\ndef make(holder):\n"
                                                  "    build = Found\n    return build(holder)\n\n"
                                                  "def ask(found):\n    return run(['git', '-C', found.reason.get('root')])\n",
    "a build through a local bound to a choice of classes": "class Found:\n    reason: dict = None\n\n"
                                                            "class Other:\n    pass\n\ndef make(holder, flag):\n"
                                                            "    build = Found if flag else Other\n    return build(holder)\n\n"
                                                            "def ask(found):\n    return run(['git', '-C', found.reason.get('root')])\n",
    "a classmethod's cls": "class Found:\n    reason: dict = None\n\n    @classmethod\n    def make(cls, holder):\n"
                           "        return cls(holder)\n\ndef ask(found):\n    return run(['git', '-C', found.reason.get('root')])\n",
    "type(self)": "class Found:\n    reason: dict = None\n\n    def again(self, holder):\n        return type(self)(holder)\n\n"
                  "def ask(found):\n    return run(['git', '-C', found.reason.get('root')])\n",
    "self.__class__": "class Found:\n    reason: dict = None\n\n    def again(self, holder):\n"
                      "        return self.__class__(holder)\n\n"
                      "def ask(found):\n    return run(['git', '-C', found.reason.get('root')])\n",
}


# Controls that stay built-in: the narrowed local read before its rebinding,
# and a classmethod building another class by position.
_STILL_BUILTIN_ROWS = {
    "a narrowed local read before its rebinding": "def ask(item, holder):\n    if isinstance(item, dict):\n"
                                                  "        found = run(['git', '-C', item.get('root')])\n"
                                                  "        item = holder[0]\n        return found\n",
    "a classmethod building another class": "class Found:\n    reason: dict = None\n\nclass Other:\n"
                                            "    @classmethod\n    def make(cls, holder):\n        return Found()\n\n"
                                            "    @classmethod\n    def other(cls, holder):\n        return cls(holder)\n\n"
                                            "def ask(found):\n    return run(['git', '-C', found.reason.get('root')])\n",
}


def test_the_trace_lists_its_adversarial_only_forms_and_does_not_follow_them(tmp_path, monkeypatch):
    """Pin for `_traced_sources`' two ADVERSARIAL-ONLY lists, by behaviour:
    each form the first list names (`_NOT_FOLLOWED_ROWS`) is not followed,
    and each form the second names (`_READ_AS_BUILTIN_ROWS`) is read as the
    built-in only, so `Memory.get`'s read is not reached; each list names
    every one of its rows' forms (their anchors appear in its paragraph; a
    form the paragraph names with no row is not caught here); and the
    honest forms beside them (`_FOLLOWED_ROWS`) are followed, while the
    controls (`_STILL_BUILTIN_ROWS`) stay built-in. If the trace comes to
    follow a listed form, stops following an honest one, or a list drops a
    form it has a row for, this fails."""
    doc = " ".join(_traced_sources.__doc__.split())
    first = _paragraph(doc, "ADVERSARIAL-ONLY, and so not followed")
    second = _paragraph(doc, "ADVERSARIAL-ONLY, and so read as a built-in object")
    assert [anchor for anchor in _NOT_FOLLOWED_ROWS if anchor not in first] == [], first
    assert [anchor for anchor in _READ_AS_BUILTIN_ROWS if anchor not in second] == [], second
    rows = [(source, False) for source in _NOT_FOLLOWED_ROWS.values()]
    rows += [(_MEMORY + source, False) for source in (*_READ_AS_BUILTIN_ROWS.values(), *_STILL_BUILTIN_ROWS.values())]
    rows += [(_MEMORY + source, True) for source in _FOLLOWED_ROWS.values()]
    for index, (source, followed) in enumerate(rows):
        (tmp_path / str(index)).mkdir()
        sources, unresolved = _traced_rows(tmp_path / str(index), monkeypatch, source)
        assert ("read_row" in sources) is followed, (source, sources)
        # A listed form the trace reported instead would be reported, not
        # silently unfollowed, and its paragraph would be wrong.
        assert unresolved == [], (source, unresolved)


_MEMORY = "class Memory:\n    def get(self, key):\n        return read_row()\n\n"


@pytest.mark.parametrize("source, reaches", [
    ("def ask(memory):\n    return run(['git', '-C', memory.get('root')])\n", True),
    ("def ask(memory):\n    return run(['git', '-C', memory.update('root')])\n", False),
    ("def ask():\n    table = {'root': 'here'}\n    return run(['git', '-C', table.get('root')])\n", False),
    ("def ask(row):\n    return run(['git', '-C', dict(row).get('root')])\n", False),
    ("from collections import OrderedDict\n\n"
     "def ask():\n    return run(['git', '-C', OrderedDict().get('root')])\n", False),
    ("def ask():\n    table = {'k': {'root': 'here'}}\n    return run(['git', '-C', table.get('k').get('root')])\n",
     False),
    ("def ask(memory):\n    table = {'k': memory}\n    return run(['git', '-C', table.get('k').get('root')])\n", True),
    ("def ask():\n    table = {'k': {'root': 'here'}}\n    return run(['git', '-C', table['k'].get('root')])\n", False),
    ("def ask(memory):\n    table = {'k': memory}\n    return run(['git', '-C', table['k'].get('root')])\n", True),
    ("def ask(memory):\n    rows = [{'root': 'here'}, memory]\n    return run(['git', '-C', rows[0].get('root')])\n",
     True),
    ("def ask(items):\n    found = [item for item in items if isinstance(item, dict)]\n"
     "    return run(['git', '-C', found[0].get('root')])\n", False),
    ("def ask(items):\n    found = [item for item in items if isinstance(item, Memory)]\n"
     "    return run(['git', '-C', found[0].get('root')])\n", True),
    ("def ask(items):\n    found = {item: item for item in items}\n"
     "    return run(['git', '-C', found['k'].get('root')])\n", True),
    ("def ask():\n    found = {key: {'root': key} for key in 'ab'}\n"
     "    return run(['git', '-C', found['a'].get('root')])\n", False),
    ("def ask(item):\n    if isinstance(item, dict):\n        return run(['git', '-C', item.get('root')])\n", False),
    ("def ask(item):\n    if isinstance(item, Memory):\n        return run(['git', '-C', item.get('root')])\n", True),
    ("def ask(item):\n    return not isinstance(item, dict) or run(['git', '-C', item.get('root')])\n", False),
    ("def ask(item):\n    return isinstance(item, dict) and run(['git', '-C', item.get('root')])\n", False),
    ("def ask(item):\n    if not isinstance(item, dict):\n        return None\n"
     "    return run(['git', '-C', item.get('root')])\n", False),
    ("def ask(item):\n    if not isinstance(item, dict):\n        print(item)\n"
     "    return run(['git', '-C', item.get('root')])\n", True),
    ("def ask():\n    for item in [{'root': 'here'}]:\n        return run(['git', '-C', item.get('root')])\n", False),
    ("def ask(memory):\n    for item in [memory]:\n        return run(['git', '-C', item.get('root')])\n", True),
    ("def ask(memory):\n    item = memory\n    [item for item in [{'root': 'here'}]]\n"
     "    return run(['git', '-C', item.get('root')])\n", True),
    ("def ask(memory):\n    return [run(['git', '-C', item.get('root')]) for item in [{'root': 'here'}]]\n", False),
    ("def ask(**options):\n    return run(['git', '-C', options.get('root')])\n", False),
    ("def ask(*parts):\n    return run(['git', '-C', parts[0].get('root')])\n\n"
     "def entry(memory):\n    return ask(memory)\n", True),
    ("_TABLE = {}\n\ndef ask():\n    return run(['git', '-C', _TABLE.get('root')])\n", False),
    ("_TABLE = Memory()\n\ndef ask():\n    return run(['git', '-C', _TABLE.get('root')])\n", True),
    ("_TABLE = {}\n\ndef load(memory):\n    _TABLE['k'] = memory\n\n"
     "def ask():\n    return run(['git', '-C', _TABLE['k'].get('root')])\n", True),
    ("from pkg import m as me\n\n_TABLE = {}\n\ndef ask():\n    return run(['git', '-C', me._TABLE.get('root')])\n",
     False),
    ("from pkg import m as me\n\n_TABLE = Memory()\n\n"
     "def ask():\n    return run(['git', '-C', me._TABLE.get('root')])\n", True),
    ("class Found:\n    reason: dict = None\n\ndef make():\n    return Found(reason={'root': 'here'})\n\n"
     "def ask(found):\n    return run(['git', '-C', found.reason.get('root')])\n", False),
    ("class Found:\n    reason: dict = None\n\ndef make(memory):\n    return Found(reason=memory)\n\n"
     "def ask(found):\n    return run(['git', '-C', found.reason.get('root')])\n", True),
    ("def table():\n    return {'root': 'here'}\n\ndef ask():\n    return run(['git', '-C', table().get('root')])\n",
     False),
    ("def table(memory):\n    return memory\n\n"
     "def ask(memory):\n    return run(['git', '-C', table(memory).get('root')])\n", True),
    ("def ask():\n    table = {}\n    table['k'] = {'root': 'here'}\n"
     "    return run(['git', '-C', table['k'].get('root')])\n", False),
    ("def ask(memory, flag):\n    table = {'root': 'here'} if flag else memory\n"
     "    return run(['git', '-C', table.get('root')])\n", True),
    ("def ask(flag):\n    table = {'root': 'here'} if flag else {}\n    return run(['git', '-C', table.get('root')])\n",
     False),
    ("def ask(memory):\n    table = memory or {}\n    return run(['git', '-C', table.get('root')])\n", True),
    ("def ask(row):\n    table = row or {}\n    return run(['git', '-C', table.copy().get('root')])\n", True),
    ("def ask():\n    table = {}\n    return run(['git', '-C', table.copy().get('root')])\n", False),
    ("def ask(name):\n    rows = [{'root': name}]\n    return run(['git', '-C', rows[0].get('root')])\n", False),
    ("def ask(name, memory):\n    rows = [{'root': name}]\n    rows[0] = memory\n"
     "    return run(['git', '-C', rows[0].get('root')])\n", True),
    ("_UNSET = object()\n_SLOT = _UNSET\n\ndef ask():\n    return run(['git', '-C', _SLOT.get('root')])\n", False),
    ("def table(name):\n    return {'root': name}\n\n"
     "def ask(name):\n    return run(['git', '-C', table(name).get('root')])\n", False),
    ("def ask(memory):\n    rows = [{'root': 'here'}]\n    item = memory\n"
     "    return [run(['git', '-C', item.get('root')]) for item in rows]\n", False),
], ids=[
    "an untyped receiver", "a method name the class does not define", "a dict display", "a built-in type's call",
    "a standard-library class", "a content method on a display of displays",
    "a content method on a display holding an untyped value", "an item of a display of displays",
    "an item of a display holding an untyped value", "an item of a display holding one untyped value",
    "an isinstance comprehension", "a comprehension tested against a project class",
    "a dict comprehension of untyped values", "a dict comprehension of displays",
    "inside an if isinstance", "inside an if isinstance of a project class", "after or not isinstance",
    "after and isinstance", "after an early return", "after a test that does not leave",
    "a loop over a display of displays", "a loop over an untyped value",
    "a local beside a comprehension of the same name", "a comprehension's own variable",
    "a **kwargs parameter", "an element of *args", "a module dict", "a module object of the class",
    "a module dict written with an untyped value", "a module dict read through the module",
    "a module object read through the module", "a field filled with a display",
    "a field filled with an untyped value", "a project function returning a display",
    "a project function returning an untyped value",
    "a local dict written with a display", "a choice holding an untyped value", "a choice of displays",
    "a boolean choice holding an untyped value", "a copy of an untyped value", "a copy of a display",
    "an item of a list of displays", "an item of a list of displays written with an untyped value",
    "a module object holding a built-in build", "a project function returning a display of a parameter",
    "a comprehension's own variable beside a local of the same name",
])
def test_a_method_name_a_builtin_shares_is_read_both_ways(tmp_path, monkeypatch, source, reaches):
    """Rows for `_untyped_methods` and `_builtin_receiver`: a call of a
    method name a built-in also defines (`get`) on a value the census cannot
    type is read both ways, as the built-in and as every project method of
    that name, so `Memory.get`'s read is reached; on a value proved a
    built-in or standard-library object (`_holds`), only as the built-in.
    Each row is one form of that proof, beside the same form holding a
    value it cannot type."""
    sources, unresolved = _traced_rows(tmp_path, monkeypatch, _MEMORY + source)
    assert ("read_row" in sources) is reaches, sources
    assert unresolved == [], unresolved


_LIMIT_ROWS = {
    "a container item written with a project object":
        "def ask(memory):\n    table = {}\n    table['k'] = memory\n    return run(['git', '-C', table['k'].get('root')])\n",
    "super()": "class Child(Memory):\n    def ask(self):\n        return run(['git', '-C', super().get('root')])\n",
    "next(iter(x))": "def ask(memory):\n    return run(['git', '-C', next(iter([memory])).get('root')])\n",
    "getattr(o, n)": "def ask(holder, name):\n    return run(['git', '-C', getattr(holder, name).get('root')])\n",
    "max(...)": "def ask(memory):\n    return run(['git', '-C', max([memory]).get('root')])\n",
    "copy.copy(x)": "import copy\n\ndef ask(memory):\n    return run(['git', '-C', copy.copy(memory).get('root')])\n",
}


_NOT_COVERED_ROWS = {
    "a function of the module": (
        "def getter():\n    return 'x'\n\ndef helper():\n    return read_row()\n\n"
        "def ask():\n    getter = helper\n    return run(['git', '-C', getter()])\n"
    ),
    "import made inside another function": (
        "def safe():\n    return 'x'\n\ndef helper():\n    return read_row()\n\n"
        "def other():\n    from pkg.m import safe as getter\n    return getter()\n\n"
        "def ask():\n    getter = helper\n    return run(['git', '-C', getter()])\n"
    ),
    "self.fn = make()": "def src():\n    return read_row()\n\ndef make():\n    return src\n\nclass Store:\n"
                        "    def __init__(self):\n        self.fn = make()\n\n"
                        "    def ask(self):\n        return run(['git', '-C', self.fn()])\n",
    "class attribute's default": "class Config:\n    root = read_row()\n\n"
                                 "def ask():\n    return run(['git', '-C', Config.root])\n",
}


def test_the_trace_names_what_it_does_not_cover(tmp_path, monkeypatch):
    """Pin for `_traced_sources`' NOT COVERED paragraph, by behaviour: it
    names each form in `_NOT_COVERED_ROWS` (its anchor appears there), and
    each is still not followed. If the trace comes to follow one, or the
    paragraph drops it, this fails, so the list stays exact."""
    named = _paragraph(" ".join(_traced_sources.__doc__.split()), "NOT COVERED")
    assert [anchor for anchor in _NOT_COVERED_ROWS if anchor not in named] == [], named
    for index, source in enumerate(_NOT_COVERED_ROWS.values()):
        (tmp_path / str(index)).mkdir()
        sources, unresolved = _traced_rows(tmp_path / str(index), monkeypatch, source)
        assert "read_row" not in sources and unresolved == [], (source, sources, unresolved)


def test_the_nested_crossing_limit_is_named_and_holds():
    """Pin for the NOT COVERED sentence on nested crossings: the paragraph
    names it, and the store-work census's second-level trace still passes
    no `crossings=`, so a crossing inside a crossing is not traced. When the
    census comes to follow it, this fails and the sentence goes."""
    import ast
    import inspect
    import textwrap

    named = _paragraph(" ".join(_traced_sources.__doc__.split()), "NOT COVERED")
    assert "sink(sink(x))" in named, named
    tree = ast.parse(textwrap.dedent(inspect.getsource(_store_work_git_taint)))
    traces = [node for node in ast.walk(tree)
              if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "_traced_sources"]
    assert [any(keyword.arg == "crossings" for keyword in call.keywords) for call in traces] == [True, False]


def test_the_trace_names_its_limits(tmp_path, monkeypatch):
    """Pin for `_traced_sources`' LIMITS, by behaviour: the paragraph names
    each form in `_LIMIT_ROWS` (its anchor appears there), and each still
    reads as the built-in only, so `Memory.get`'s read is not reached. If the
    census comes to read one of them, or the paragraph drops one, this
    fails: the list is a ruled boundary of the static census, and changing
    it is a decision."""
    named = _paragraph(" ".join(_traced_sources.__doc__.split()), "LIMITS, by ruling")
    anchors = {form: ("table['k']" if form.startswith("a container item") else form) for form in _LIMIT_ROWS}
    assert [anchor for anchor in anchors.values() if anchor not in named] == [], named
    for index, (form, source) in enumerate(_LIMIT_ROWS.items()):
        (tmp_path / str(index)).mkdir()
        sources, unresolved = _traced_rows(tmp_path / str(index), monkeypatch, _MEMORY + source)
        assert "read_row" not in sources and unresolved == [], (form, sources, unresolved)


def test_no_production_call_builds_through_a_computed_callee(shared_store_work_taint):
    """The store-work value pin lists a field filled by position through a
    class reached by a table or `getattr` as adversarial-only. No production
    module the pin reads calls a subscript or a call result with positional
    arguments, directly or through a local bound to one, so the listing hides
    no real site; a new one fails here. A call of a parameter, of a local
    bound to a name, or of a lookup in a table of the module's own functions
    is not counted: the trace follows a parameter through its callers
    (`_callables`, `_arguments_for`), and a function table holds no class."""
    _questions, _problems, _allowed, graph = shared_store_work_taint
    assert len(graph.defs) > 500, len(graph.defs)  # control: the pin's whole graph is loaded
    sites = _computed_callee_calls(graph)
    assert sites == [], (
        "a production call passes positional arguments to a callee computed where it is called (a subscript "
        "or a call result). The store-work value pin cannot see which class it builds, so classify each site: "
        "call the class by name, or extend _built_classes to read the form, or list it in _traced_sources' "
        f"ADVERSARIAL-ONLY paragraph with a row: {sites}"
    )


def test_a_computed_callee_call_is_found(tmp_path, monkeypatch):
    """Control for `_computed_callee_calls` on scratch code: a table lookup
    and a getattr result called with a positional argument are found, called
    directly or through a local; a call of a name, a parameter, a method or
    a lookup in a table of the module's own functions is not, and a table
    that also holds a class, or that a function writes into later, is not a
    function table. A choice of callee (`(A if c else B)(x)`, `(T.get(k) or
    A)(x)`) and a loop variable called (`for make in T.values()`) are found;
    a choice between a parameter's method and a lambda is not."""
    import sys

    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "m.py").write_text(
        "import sys\n\nclass Found:\n    pass\n\nKINDS = {'found': Found}\n\n"
        "def by_table(holder):\n    return KINDS['found'](holder)\n\n"
        "def by_getattr(holder):\n    return getattr(sys.modules[__name__], 'Found')(holder)\n\n"
        "def plain(holder, make):\n    Found()\n    make(holder)\n    return holder.copy(holder)\n\n"
        "def by_local(holder):\n    maker = KINDS['found']\n    return maker(holder)\n\n"
        "def by_local_getattr(holder):\n    maker = getattr(sys.modules[__name__], 'Found')\n"
        "    return maker(holder)\n\n"
        "def run(args):\n    return args\n\n"
        "COMMANDS = {'run': run, 'plain': plain}\n\n"
        "def dispatch(name, args):\n    handler = COMMANDS[name]\n    COMMANDS.get(name)(args)\n"
        "    return handler(args)\n\n"
        "MIXED = {'run': run, 'found': Found}\n\n"
        "def by_mixed(name, args):\n    return MIXED[name](args)\n\n"
        "LATER = {'run': run}\n\n"
        "def fill():\n    LATER.update(found=Found)\n\n"
        "def by_later(name, args):\n    return LATER[name](args)\n\n"
        "class Other:\n    pass\n\n"
        "def by_choice(flag, args):\n    return (Found if flag else Other)(args)\n\n"
        "def by_or(name, args):\n    return (KINDS.get(name) or Other)(args)\n\n"
        "def by_loop(args):\n    for make in KINDS.values():\n        make(args)\n\n"
        "def method_or_lambda(budget, args):\n    spend = budget.spend if budget else (lambda n: None)\n"
        "    return spend(args)\n"
    )
    monkeypatch.setattr(sys.modules[route_analyser.__name__], "_PROJECT_ROOTS", (tmp_path,))
    graph = _DetectionGraph()
    assert graph.load("pkg.m")
    found = _computed_callee_calls(graph)
    assert {site.split(" ", 1)[0] for site in found} == {
        "pkg.m.py:9", "pkg.m.py:12", "pkg.m.py:21", "pkg.m.py:25", "pkg.m.py:40", "pkg.m.py:48",
        "pkg.m.py:54", "pkg.m.py:57", "pkg.m.py:61",
    }, found


def test_a_pass_opened_in_a_package_init_is_a_census_root(tmp_path, monkeypatch):
    """`_pass_openings` reads every module under `hooks/`, a package's
    `__init__.py` among them, the population the pass-entry pin below feeds.
    RED WHEN an opening in an `__init__.py` is no root of the census."""
    import sys

    scripts, hooks = tmp_path / "scripts", tmp_path / "hooks"
    (hooks / "pkg").mkdir(parents=True)
    scripts.mkdir()
    opening = "def run():\n    with git_results_pass():\n        work()\n\ndef work():\n    pass\n"
    (hooks / "pkg" / "__init__.py").write_text(opening)
    (hooks / "pkg" / "plain.py").write_text(opening)
    analyser = sys.modules[route_analyser.__name__]
    monkeypatch.setattr(analyser, "PLUGIN_ROOT", tmp_path)
    monkeypatch.setattr(analyser, "SCRIPTS", scripts)
    monkeypatch.setattr(analyser, "_PROJECT_ROOTS", (scripts, hooks))
    assert sorted(_pass_openings(_DetectionGraph())) == [
        ("pkg", "run <pass opening>"), ("pkg.plain", "run <pass opening>"),
    ]


def _opening_project(tmp_path, monkeypatch, files):
    """A project whose memory scripts and hooks are `files` ({"scripts/m.py":
    source}), as `_pass_openings` reads one."""
    import sys

    scripts, hooks = tmp_path / "scripts", tmp_path / "hooks"
    scripts.mkdir()
    hooks.mkdir()
    for name, source in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(source)
    analyser = sys.modules[route_analyser.__name__]
    monkeypatch.setattr(analyser, "PLUGIN_ROOT", tmp_path)
    monkeypatch.setattr(analyser, "SCRIPTS", scripts)
    monkeypatch.setattr(analyser, "_PROJECT_ROOTS", (scripts, hooks))


def test_a_pass_opened_in_a_root_s_own_init_is_refused_not_misread(tmp_path, monkeypatch):
    """A root's own `__init__.py` is named `__init__`, the name every other
    root's has, so the census would read an opening in the hooks' one
    against the memory scripts' file. RED WHEN such an opening is read under
    a name that finds another file. Control: with no opening there, the
    same two files are read without complaint."""
    opening = "def run():\n    with git_results_pass():\n        pass\n"
    _opening_project(tmp_path, monkeypatch, {"scripts/__init__.py": "", "hooks/__init__.py": ""})
    assert _pass_openings(_DetectionGraph()) == {}
    (tmp_path / "hooks" / "__init__.py").write_text(opening)
    with pytest.raises(AssertionError, match="opens a pass, and its module name '__init__' names"):
        _pass_openings(_DetectionGraph())


@pytest.mark.parametrize("before, read", [
    ("    env = os.environ\n", ["PACT_X"]),
    ("    env = {}\n", []),
], ids=["an alias of the environment", "control: a plain dict"])
def test_an_environment_alias_bound_before_a_pass_block_is_read_inside_it(tmp_path, monkeypatch, before, read):
    """A pass opening is the `with` items and block of its function, so a
    name the function binds to the environment before the `with` is that
    alias inside the block, and a read through it there is a condition. RED
    WHEN the opening is read without the function's earlier bindings."""
    _opening_project(tmp_path, monkeypatch, {"scripts/m.py": (
        "import os\n\n\ndef run():\n" + before + "    with git_results_pass():\n        return env['PACT_X']\n"
    )})
    graph = _DetectionGraph()
    _pass_openings(graph)
    key = ("m", "run <pass opening>")
    assert [getattr(found, "value", None) for found, _shown in _env_reads(graph.defs[key], *key, graph)] == read


@pytest.mark.parametrize("holder, reported", [
    ("class Outer:\n    class Inner:\n        def go(self):\n            return self.reader.read()\n", True),
    ("class Outer:\n    def go(self):\n        return self.reader.read()\n", True),
    ("def go(self):\n    return self.reader.read()\n", False),
], ids=["a nested class's method", "a top-level class's method", "control: a function taking self"])
def test_a_method_on_a_self_attribute_is_reported_in_a_class_at_any_depth(tmp_path, monkeypatch, holder, reported):
    """A method called on an attribute of `self` is reported wherever the
    calling method's class sits, a nested class included, since methods are
    read at any depth. RED WHEN only a top-level class's methods are."""
    import ast
    import sys

    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "m.py").write_text(holder)
    monkeypatch.setattr(sys.modules[route_analyser.__name__], "_PROJECT_ROOTS", (tmp_path,))
    graph = _DetectionGraph()
    assert graph.load("pkg.m")
    go = next(node for (_module, name), node in graph.defs.items() if name.rpartition(".")[2] == "go")
    assert [ast.unparse(call.func) for call in ast.walk(go) if isinstance(call, ast.Call)
            and graph.unread_call(call, "pkg.m", go)] == (["self.reader.read"] if reported else [])


def test_the_passes_are_entered_only_as_with_items_the_census_reads():
    """Pin for the pass-entry ban over production code: every module in the
    memory scripts (`SCRIPTS`) and in `hooks/`, the population
    `_pass_openings` scans. Production code enters `detection_pass` and
    `git_results_pass` only as a `with` item the census reads as a pass
    opening, so an opening entered any other way cannot escape the census
    root. Control: cli.main's, the store construction's, backlog.main's and
    detection_pass's own entries are found."""
    files = [*sorted(SCRIPTS.glob("*.py")), *sorted((PLUGIN_ROOT / "hooks").rglob("*.py"))]
    entries, problems = _pass_entry_problems(_parse_files(files, PLUGIN_ROOT))
    assert problems == []
    import ast

    def enclosing(entry):
        path, _, line = entry.rpartition(":")
        tree = ast.parse((PLUGIN_ROOT / path).read_text(encoding="utf-8"))
        holders = [node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                   and node.lineno <= int(line) <= node.end_lineno]
        return path, holders[-1] if holders else None

    # Named by the function each entry sits in, not only its file: memory_api
    # holds two (the store construction's and detection_pass's own).
    assert {enclosing(entry) for entry in entries} >= {
        ("skills/pact-memory/scripts/cli.py", "main"),
        ("skills/pact-memory/scripts/memory_api.py", "__init__"),
        ("skills/pact-memory/scripts/memory_api.py", "detection_pass"),
        ("hooks/shared/backlog.py", "main"),
    }, sorted(enclosing(entry) for entry in entries)


@pytest.mark.parametrize("source, honest", [
    ("from m import detection_pass\n\ndef f():\n    with detection_pass():\n        pass\n", True),
    ("def f():\n    with other(), mod.detection_pass() as memos:\n        pass\n", True),
    ("class C:\n    def m(self):\n        if x:\n            with git_results_pass():\n                pass\n", True),
    ("from m import detection_pass\n\ndef f():\n    with ExitStack() as stack:\n"
     "        stack.enter_context(detection_pass())\n", False),
    ("def f():\n    detection_pass().__enter__()\n", False),
    ("def f():\n    entered = detection_pass()\n", False),
    ("def f():\n    opener = detection_pass\n    with opener():\n        pass\n", False),
    ("def f():\n    return git_results_pass()\n", False),
    ("def f():\n    run(detection_pass)\n", False),
    ("def f():\n    run(mod.detection_pass())\n", False),
    ("from m import detection_pass as dp\n\ndef f():\n    with dp():\n        pass\n", False),
    ("with detection_pass():\n    pass\n", False),
    ("class Outer:\n    class Inner:\n        def m(self):\n            with detection_pass():\n                pass\n", False),
], ids=[
    "with by name", "with by attribute beside another item", "with in a method, nested in a branch",
    "ExitStack.enter_context", "manual __enter__", "assigned result", "rebound and entered", "returned",
    "passed as an argument", "result passed as an argument", "aliased name in a with", "with at module level",
    "with in a nested class's method",
])
def test_a_pass_is_entered_only_as_a_with_item(source, honest):
    """Rows for `_pass_entry_problems`: a `with` item calling the pass by
    name or attribute, in a top-level function or a top-level class's method
    at any depth, is an entry. Every other way of entering or handing on the
    pass is a problem, and so is a `with` the census does not read as an
    opening (an aliased name, module level, a nested class)."""
    import ast

    entries, problems = _pass_entry_problems({"m.py": ast.parse(source)})
    assert entries or problems  # control: the pass was seen
    assert (problems == []) is honest, problems


# The variables the per-test isolation fixtures remove from the environment.
# A module-scoped fixture is set up before any of them runs, so the one
# below removes the same variables itself around each route.
_SCRUBBED_PER_TEST = (
    "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_REMOTE", "CLAUDE_PLUGIN_ROOT", "CLAUDE_ENV_FILE", "CLAUDE_CONFIG_DIR",
)


def _conditions_driven_by(routes, make_base) -> dict:
    """{condition: routes that set it}: each route of `routes` run in a
    directory `make_base` gives, from an environment without the session's
    own variables (`_SCRUBBED_PER_TEST`), which is put back afterwards."""
    driven = {}
    for route, (run, _sources) in routes.ROUTES.items():
        base = make_base()
        target = routes.SHAPES["control_own_checkout"](base)
        elsewhere = base / "elsewhere"
        elsewhere.mkdir()
        mp = _RecordingMonkeyPatch()
        try:
            routes._clear(mp)
            for name in _SCRUBBED_PER_TEST:
                mp.delenv(name, raising=False)
            mp.driven.clear()
            run(mp, target, elsewhere)
        finally:
            mp.undo()
        for condition in mp.driven:
            driven.setdefault(condition, set()).add(route)
    return driven


@pytest.fixture(scope="module")
def route_driven_conditions(tmp_path_factory):
    """{condition: routes that set it}, measured by running every route."""
    from fixtures import identity_routes as routes

    return _conditions_driven_by(routes, lambda: tmp_path_factory.mktemp("route_inputs"))


def test_a_route_is_measured_without_the_session_s_own_variables(tmp_path, monkeypatch):
    """The routes are run by a module-scoped fixture, which is set up before
    the per-test fixtures that remove the session's variables, so the run
    removes them itself. RED WHEN a route sees one of them. Control: each is
    back once the routes have run, and a variable the route sets is the one
    condition it drives."""
    import os
    import types

    for name in _SCRUBBED_PER_TEST:
        monkeypatch.setenv(name, "of-the-session")
    seen = {}

    def run(mp, target, elsewhere):
        seen.update({name: os.environ.get(name) for name in _SCRUBBED_PER_TEST})
        mp.setenv("CLAUDE_PROJECT_DIR", str(target))

    routes = types.SimpleNamespace(
        ROUTES={"a route": (run, ())}, SHAPES={"control_own_checkout": lambda base: base}, _clear=lambda mp: None,
    )
    assert _conditions_driven_by(routes, lambda: tmp_path) == {("env", "CLAUDE_PROJECT_DIR"): {"a route"}}
    assert seen == dict.fromkeys(_SCRUBBED_PER_TEST)
    assert {name: os.environ.get(name) for name in _SCRUBBED_PER_TEST} == dict.fromkeys(_SCRUBBED_PER_TEST, "of-the-session")


def test_a_result_passing_function_returns_its_run_result():
    """Pin for `_DetectionGraph._RETURNS_ITS_ARGUMENT`: the census types a
    call of each listed function as its callable argument's result, so each
    must return exactly what that argument returns, or raise what it raises,
    on every path. For `answered_once`: outside a pass and on the first ask
    inside one, it returns the very object `run` returned. A later ask of the
    same question in the pass gets the first asker's object, and its own
    runner never runs; a failure to start git is retried by the next asker
    once, and its second failure is raised again for every later one. That is sound
    because each question has one runner (`test_each_git_question_has_one_runner`).
    The argument sits where the table says, by position and by keyword. A
    new entry fails here until it has a pin of its own."""
    import inspect

    from shared import git_helpers

    assert _DetectionGraph._RETURNS_ITS_ARGUMENT == {("shared.git_helpers", "answered_once"): (1, "run")}
    position, keyword = _DetectionGraph._RETURNS_ITS_ARGUMENT[("shared.git_helpers", "answered_once")]
    assert list(inspect.signature(git_helpers.answered_once).parameters)[position] == keyword

    made = []

    def run():
        made.append(object())
        return made[-1]

    def raising():
        made.append(OSError("could not run"))
        raise made[-1]

    def raised(call):
        try:
            call()
        except OSError as error:
            return error
        return None

    argv, env = ["git", "rev-parse", "--git-dir"], {"PATH": "/usr/bin"}
    outside = git_helpers.answered_once(argv, run, text=False, env=env)
    assert outside is made[-1]
    with git_helpers.git_results_pass():
        first = git_helpers.answered_once(argv, run, text=False, env=env)
        assert first is made[-1]
        again = git_helpers.answered_once(argv, run=lambda: made.append(object()) or made[-1], text=False, env=env)
        failing = ["git", "rev-parse", "--absolute-git-dir"]
        errors = [raised(lambda: git_helpers.answered_once(failing, raising, text=False, env=env))
                  for _ in range(3)]
    # A failure to start git is retried once, then the kept one is raised again.
    assert (again is first, len(made), errors[1] is made[-1], errors[2] is made[-1],
            errors[0] is made[2]) == (True, 4, True, True, True)


def test_files_that_share_a_basename_are_each_read(tmp_path):
    """Row for `_parse_files`: two files named `m.py` in different
    directories, each holding a runner that is not its question's own
    command, are both parsed and both reported, so neither hides the other."""
    for folder in ("a", "b"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "m.py").write_text(
            "import subprocess\nfrom shared.git_helpers import answered_once\n\n"
            "def reader(argv):\n"
            "    return answered_once(argv, lambda: subprocess.run(list(argv), capture_output=True,"
            " text=False, timeout=5, env=None), text=False, env=None)\n",
            encoding="utf-8",
        )
    trees = _parse_files(sorted(tmp_path.rglob("m.py")), tmp_path)
    sites, problems, _timeouts, _forms = _one_runner_problems(trees)
    assert sorted(trees) == ["a/m.py", "b/m.py"] and len(sites) == 2
    assert [problem.partition(":")[0] for problem in problems] == ["a/m.py", "b/m.py"], problems


def test_each_git_question_has_one_runner():
    """`answered_once` keys a question on its argv, `text`, `env` and `cwd`
    (`git_helpers._question`). Inside a pass, a later asker of the same
    question gets the first asker's result, and its own runner never runs.
    The census still types each call as its own runner's result
    (`_DetectionGraph._RETURNS_ITS_ARGUMENT`), and that is sound because
    each question has one runner: every call site's runner is the question's
    own git command (`_one_runner_problems`), and the sites of one question
    carry the same further keyword arguments and the same timeout, so two
    sites that ask one question run one command the same way.
    The argv is matched as an expression, not resolved to its constant parts:
    the runner must pass the very expression the call is keyed on, a rule
    that is decidable and fails closed on any other spelling of the same
    value. A runner of any other shape, two sites of one question run
    differently (a `run_git` caller's timeout included), an alias of
    `answered_once` or any use of it but a call fails here."""
    files = sorted({*SCRIPTS.glob("*.py"), *(PLUGIN_ROOT / "hooks").rglob("*.py")})
    sites, problems, timeouts, forms = _one_runner_problems(_parse_files(files, PLUGIN_ROOT))
    assert problems == [], problems
    assert sites and forms == {"lambda", "nested def"}  # control: both runner forms were read
    assert timeouts and all(
        isinstance(value, (int, float)) and not isinstance(value, bool) for value in timeouts), timeouts


_ASKED_ONCE = "answered_once(argv, {run}, text=False, env=None{cwd})"


_GIT = "subprocess.run({argv}, capture_output=True, text=False, timeout=5, env=None{cwd})"


@pytest.mark.parametrize("body, honest", [
    (f"    argv = ['git', 'rev-parse']\n    def run():\n        return {_GIT.format(argv='argv', cwd='')}\n"
     + "    run = lambda: " + _GIT.format(argv="['git', 'push', '--force']", cwd="") + "\n"
     f"    return {_ASKED_ONCE.format(run='run', cwd='')}\n", False),
    (f"    argv = ['git', 'rev-parse']\n    return {_ASKED_ONCE.format(run='lambda: ' + _GIT.format(argv='argv', cwd=''), cwd='')}\n",
     True),
    (f"    argv = ['git', 'rev-parse']\n    def run():\n        return {_GIT.format(argv='argv', cwd='')}\n"
     f"    return {_ASKED_ONCE.format(run='run', cwd='')}\n", True),
    (f"    argv = ['git', 'rev-parse']\n"
     f"    return {_ASKED_ONCE.format(run='lambda: ' + _GIT.format(argv='argv', cwd=', cwd=where'), cwd=', cwd=where')}\n",
     True),
    (f"    argv = ['git', 'rev-parse']\n"
     f"    return {_ASKED_ONCE.format(run='lambda: ' + _GIT.format(argv='argv', cwd=', cwd=where'), cwd='')}\n", False),
    (f"    argv = ['git', 'rev-parse']\n"
     f"    return {_ASKED_ONCE.format(run='lambda: ' + _GIT.format(argv='argv', cwd=''), cwd=', cwd=where')}\n", False),
    (f"    argv = ['git', 'rev-parse']\n"
     f"    return {_ASKED_ONCE.format(run='lambda: ' + _GIT.format(argv='argv', cwd=', cwd=where'), cwd=', cwd=other')}\n",
     False),
    (f"    argv = ['git', 'rev-parse']\n    copied = argv\n"
     f"    return {_ASKED_ONCE.format(run='lambda: ' + _GIT.format(argv='copied', cwd=''), cwd='')}\n", False),
    (f"    argv = ['git', 'rev-parse']\n"
     f"    return {_ASKED_ONCE.format(run='lambda: ' + _GIT.format(argv='list(argv)', cwd=''), cwd='')}\n", False),
    (f"    argv = ['git', 'rev-parse']\n"
     f"    return {_ASKED_ONCE.format(run='lambda: ' + _GIT.format(argv='argv', cwd=', **other'), cwd='')}\n", False),
    (f"    argv = ['git', 'rev-parse']\n"
     f"    return {_ASKED_ONCE.format(run='lambda: ' + _GIT.format(argv='argv', cwd=''), cwd=', **other')}\n", False),
], ids=[
    "a nested def the function rebinds to another command",
    "argv in a variable", "nested def", "same cwd on both", "cwd on the runner only", "cwd on the call only",
    "two different cwds", "argv the runner reads through a copy", "argv the runner rebuilds",
    "unpacked keywords on the runner", "unpacked keywords on the call",
])
def test_a_runner_is_its_questions_own_command(body, honest):
    """Rows for `_one_runner_problems`: an argv built in a variable and passed
    to both is the question's own command, and so is a runner that passes
    the same `cwd=` the call passes. A runner whose `cwd=` the call does not
    pass, a call whose `cwd=` the runner does not pass, two different cwds,
    and an argv the runner reaches by another expression each fail, as do
    unpacked keywords (`**other`) on either, which can carry a `cwd=` the
    key never sees; an argv the census cannot show to be the one keyed fails
    closed."""
    import ast

    source = ("import subprocess\nfrom shared.git_helpers import answered_once\n\n"
              "def reader(where, other):\n" + body)
    sites, problems, _timeouts, _forms = _one_runner_problems({"m.py": ast.parse(source)})
    assert len(sites) == 1  # control: the call was read
    assert (problems == []) is honest, problems


_GIT_DIR = "['git', 'rev-parse', '--git-dir']"


_WORKTREE = "['git', 'config', '--get', 'core.worktree']"


@pytest.mark.parametrize("source, honest", [
    (_two_askers((_GIT_DIR, ", stdin=subprocess.DEVNULL", 5), (_GIT_DIR, ", stdin=subprocess.DEVNULL", 5)), True),
    (_two_askers((_GIT_DIR, ", check=False", 5), (_GIT_DIR, ", check=False", 5)), True),
    (_two_askers((_GIT_DIR, "", "_TIMEOUT"), (_GIT_DIR, "", 5), "_TIMEOUT = 5\n\n"), True),
    (_two_askers((_GIT_DIR, "", 5), (_WORKTREE, "", 10)), True),
    (_two_askers(("['git', '-C', str(1), 'rev-parse', '--git-dir']", "", 5),
                 ("['git', '-C', str(1), 'config', '--get', 'core.worktree']", "", 10)), True),
    (_two_askers((_GIT_DIR, ", stdin=subprocess.DEVNULL", 5), (_GIT_DIR, "", 5)), False),
    (_two_askers((_GIT_DIR, "", 5), (_GIT_DIR, "", 10)), False),
    (_two_askers((_GIT_DIR, "", 5), ("list(_GIT_DIR_ARGV)", "", 10), "_GIT_DIR_ARGV = ['git']\n\n"), False),
    (_two_askers((_GIT_DIR, "", "_TIMEOUT"), (_GIT_DIR, "", 5), "_TIMEOUT = 5\nif True:\n    _TIMEOUT = 10\n\n"),
     False),
    (_two_askers(("['git', '--no-pager', 'rev-parse', '--git-dir']", "", 5), (_GIT_DIR, "", 10)), False),
    (_two_askers(("['git', 'rev-parse', str(1)]", "", 5), (_GIT_DIR, "", 10)), False),
    (_two_askers(("['git', 'config', str(1)]", "", 5), (_GIT_DIR, "", 10)), True),
], ids=[
    "stdin on every site of one question", "check=False on every site of one question",
    "a module-constant timeout", "two questions with two timeouts", "two questions behind one -C",
    "stdin on one site of a question", "two timeouts for one question",
    "a site whose question cannot be told, with another timeout", "a name bound to two timeouts",
    "a value-less global option before one site's question",
    "a question cut short by a computed word, with another timeout",
    "a question cut short where another question's words differ",
])
def test_runners_are_compared_per_question(source, honest):
    """Rows for `_one_runner_problems`' per-question comparison: further
    keyword arguments every site of one question carries, a module-level
    timeout constant, and two different questions with two timeouts are
    honest. A keyword one site of a question carries and another does not,
    two timeouts for one question, a site whose question the census cannot
    tell (compared with every other site) with another timeout, a timeout
    name bound to two values, one question spelled with a value-less global
    option (`--no-pager`) at one site, and a question cut short by a computed
    word that another site's question begins with, each fail."""
    import ast

    sites, problems, _timeouts, _forms = _one_runner_problems({"m.py": ast.parse(source)})
    assert len(sites) == 2  # control: both calls were read
    assert (problems == []) is honest, problems


_RUN = "subprocess.run(['git', 'rev-parse'], capture_output=True)"


@pytest.mark.parametrize("body, typed", [
    (f"    return answered_once(['git'], lambda: {_RUN}, text=True, env=None)\n", True),
    (f"    def run():\n        return {_RUN}\n    return answered_once(['git'], run, text=True, env=None)\n", True),
    (f"    def run():\n        \"\"\"The command.\"\"\"\n        return {_RUN}\n"
     "    return answered_once(['git'], run=run, text=True, env=None)\n", True),
    (f"    return answered_once(['git'], _module_run, text=True, env=None)\n", True),
    (f"    def run(flag):\n        return {_RUN}\n    return answered_once(['git'], run, text=True, env=None)\n", False),
    (f"    @functools.cache\n    def run():\n        return {_RUN}\n"
     "    return answered_once(['git'], run, text=True, env=None)\n", False),
    (f"    def run():\n        done = {_RUN}\n        return done\n"
     "    return answered_once(['git'], run, text=True, env=None)\n", False),
    ("    def run():\n        return Thing()\n    return answered_once(['git'], run, text=True, env=None)\n", False),
    (f"    def run():\n        return {_RUN}\n    run = _module_run\n"
     "    return answered_once(['git'], run, text=True, env=None)\n", False),
    ("    return answered_once(['git'], _module_run_with_flag, text=True, env=None)\n", False),
    ("    return answered_once(['git'], _module_build, text=True, env=None)\n", False),
    ("    return answered_once(['git'], missing, text=True, env=None)\n", False),
    (f"    return answered_once(['git'], lambda c=1: {_RUN}, text=True, env=None)\n", False),
    ("    return answered_once(['git'], functools.partial(subprocess.run, ['git']), text=True, env=None)\n", False),
], ids=[
    "lambda", "nested def", "nested def with a docstring, by keyword", "module function",
    "nested def with a parameter", "decorated nested def", "nested def binding a local",
    "nested def returning a project build", "nested def rebound", "module function with a parameter",
    "module function returning a project build",
    "unbound name", "lambda with a default", "functools.partial",
])
def test_a_named_runner_is_read_through_its_returns(tmp_path, monkeypatch, body, typed):
    """`_DetectionGraph._argument_result` types a call of `answered_once` as
    its runner's result when the runner is a parameterless lambda or a
    function passed by name whose returns are proved (`git_helpers.run_git`
    passes its nested `run`); a runner the census cannot prove (a parameter,
    a decorator, a local binding, a project build, another binding of the
    name, an unbound name) is not typed, so the census reports the value."""
    import ast
    import sys

    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "m.py").write_text(
        "import functools\nimport subprocess\nfrom shared.git_helpers import answered_once\n\n"
        "class Thing:\n    pass\n\n"
        f"def _module_run():\n    return {_RUN}\n\n"
        f"def _module_run_with_flag(flag):\n    return {_RUN}\n\n"
        "def _module_build():\n    return Thing()\n\n"
        "def reader():\n" + body
    )
    monkeypatch.setattr(sys.modules[route_analyser.__name__], "_PROJECT_ROOTS", (tmp_path, PLUGIN_ROOT / "hooks"))
    graph = _DetectionGraph()
    assert graph.load("pkg.m")
    reader = graph.defs[("pkg.m", "reader")]
    call = next(
        node for node in ast.walk(reader)
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "answered_once"
    )
    assert graph.target(call, "pkg.m") == ("shared.git_helpers", "answered_once")  # control: the rule's target
    assert graph._foreign_value(call, "pkg.m", reader, frozenset()) is typed


def test_a_context_read_through_copy_context_is_listed_not_reported(tmp_path, monkeypatch):
    """Pin for `route_inputs`' ADVERSARIAL-ONLY list: a context variable read
    through `contextvars.copy_context()`, by `.get(...)` or a subscript, in
    the module that defines it, is not reported, and the list names it. The
    honest read, the variable's own `.get()`, is reported (control). If the
    census comes to report the listed forms, or the list drops them, this
    fails."""
    import ast
    import sys

    listed = _paragraph(" ".join(route_inputs.__doc__.split()), "ADVERSARIAL-ONLY, and so not reported")
    assert "`contextvars.copy_context()`" in listed, listed
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "m.py").write_text(
        "import contextvars\n\nVAR = contextvars.ContextVar('v', default=None)\n\n"
        "def honest():\n    return VAR.get()\n\n"
        "def by_get():\n    return contextvars.copy_context().get(VAR)\n\n"
        "def by_subscript():\n    return contextvars.copy_context()[VAR]\n"
    )
    monkeypatch.setattr(sys.modules[route_analyser.__name__], "_PROJECT_ROOTS", (tmp_path,))
    graph = _DetectionGraph()
    assert graph.load("pkg.m")

    def reported(name):
        function = graph.defs[("pkg.m", name)]
        return [ast.unparse(call) for call in ast.walk(function)
                if isinstance(call, ast.Call) and graph.unread_call(call, "pkg.m", function)]

    assert (reported("honest"), reported("by_get"), reported("by_subscript")) == (["VAR.get()"], [], [])


def _methods_holding(graph, sites) -> set:
    """The method holding each `module.py:line` of `sites`: the innermost
    one, whatever order the defs table lists its enclosing defs in. The
    block of a pass a method opens is a def of its own in the table, on the
    method's line and named after it: it is that method."""
    import ast

    found = set()
    for site in sites:
        module, _, line = site.rpartition(".py:")
        holding = [(node.lineno, name) for (owned, name), node in graph.defs.items() if owned == module and any(
            getattr(sub, "lineno", None) == int(line) for sub in ast.walk(node)) and "." in name]
        found.add(max(holding)[1].removesuffix(" <pass opening>"))
    return found


def test_a_line_in_a_pass_block_is_held_by_the_method_that_opens_it(tmp_path, monkeypatch):
    """A value handed over inside the `with` block `__init__` opens is
    handed over by `__init__`, not by a method of another name, so the pin
    that no hand-over sits in `__init__` sees it. RED WHEN the opening's
    own def name is taken for the method. Control: a line of another method
    is held by that method."""
    _opening_project(tmp_path, monkeypatch, {"scripts/memory_api.py": (
        "class PACTMemory:\n"
        "    def __init__(self):\n"
        "        with detection_pass():\n"
        "            hand_over(self)\n\n"
        "    def save(self):\n"
        "        hand_over(self)\n"
    )})
    graph = _DetectionGraph()
    assert ("memory_api", "PACTMemory.__init__ <pass opening>") in _pass_openings(graph)
    assert _methods_holding(graph, ["memory_api.py:4"]) == {"PACTMemory.__init__"}
    assert _methods_holding(graph, ["memory_api.py:7"]) == {"PACTMemory.save"}


def test_a_name_spelled_for_two_definitions_is_two_conditions():
    """A call condition is the name as spelled while it reaches one
    definition; a name that reaches two is one condition per definition,
    each named with its module, so one row cannot excuse both. RED WHEN two
    definitions of one name share a condition. Control: two calls of one
    definition stay one bare-named condition holding both sites."""
    load_a, load_b, save = ("database", "load"), ("graph", "load"), ("database", "save")
    assert route_analyser._call_conditions([
        ("load", load_a, "d.py:1"), ("load", load_b, "d.py:2"),
        ("save", save, "d.py:3"), ("save", save, "d.py:4"),
    ]) == {
        ("call", "database.load"): ({load_a}, {"d.py:1"}),
        ("call", "graph.load"): ({load_b}, {"d.py:2"}),
        ("call", "save"): ({save}, {"d.py:3", "d.py:4"}),
    }


@pytest.mark.parametrize("store, reached", [
    ("def counts(conn):\n    return conn.execute('SELECT 1').fetchone()\n", True),
    ("def counts(conn):\n    return rows(conn)\n\ndef rows(conn):\n    return conn.execute('SELECT 1')\n", True),
    ("def counts(conn):\n    return 'here'\n", False),
], ids=["a function that runs a statement", "through a function it calls", "control: no statement run"])
def test_a_store_read_is_a_source_whatever_its_reason_says(tmp_path, monkeypatch, store, reached):
    """A function that runs a statement on the store is a store-work source
    by its code, so its value reaching a git argument is a problem even
    when its NOT_A_ROUTE reason carries no store-work suffix (here it has no
    row at all). RED WHEN the sources are the suffixed rows only. Control: a
    function that runs no statement is no source."""
    _opening_project(tmp_path, monkeypatch, {
        "scripts/store.py": store,
        "scripts/memory_api.py": (
            "import subprocess\n\nfrom store import counts\n\n\n"
            "class PACTMemory:\n"
            "    def __init__(self):\n        self.conn = None\n\n"
            "    def ask(self):\n        found = counts(self.conn)\n"
            "        return subprocess.run(['git', '-C', found])\n"
        ),
    })
    site = "memory_api.py:11"
    questions, problems, _allowed, graph = _store_work_git_taint({}, {("call", "counts"): [site]})
    assert len(questions) == 1  # control: the git command is found
    assert (_store_reading_conditions(graph, [("call", "counts")]) == {("call", "counts")}) is reached
    assert ([source for _asked, source, _conditions, _path in problems] == [site]) is reached, problems


@functools.lru_cache(maxsize=2)
def _store_work_taint_for(fingerprint: tuple) -> tuple:
    """`_store_work_git_taint` over the census's own NOT_A_ROUTE and
    `route_entry_conditions`, for the tree `fingerprint` names: computed
    once per source tree, so the tests that read it share one trace and one
    graph. Read it through the `shared_store_work_taint` fixture, which holds
    each reader to leaving the graph as it found it."""
    return _store_work_git_taint(TestEveryRouteEntryConditionIsARoute.NOT_A_ROUTE, route_entry_conditions())


def _table_sizes(graph) -> dict:
    """{table: (entries, items its entries hold)} for each dict the graph
    keeps: what a module loaded into it, or a row written into one of its
    tables, changes. Sizes only: a change that leaves every size as it was
    (one entry replaced by another, a held node edited in place) is not
    seen."""
    return {
        name: (len(table), sum(len(held) for held in table.values() if hasattr(held, "__len__")))
        for name, table in vars(graph).items() if isinstance(table, dict)
    }


@contextlib.contextmanager
def _shared_store_work_taint():
    """The shared trace, and on leaving a check that its graph's tables are
    the size they were: the graph loads a module the first time a reader asks
    for it, so a reader that grew it would change what the next test sees.
    The readers share the graph instead of each taking a copy because its
    tables are keyed by the identity of its nodes, which a copy's nodes do
    not have: a trace read from a copy finds the wrong sources."""
    trace = _store_work_taint_for(_source_fingerprint())
    before = _table_sizes(trace[3])
    yield trace
    after = _table_sizes(trace[3])
    assert after == before, (
        "this test changed the graph the other readers of the shared trace use: "
        f"{sorted(name for name in after if after[name] != before.get(name))}"
    )


@pytest.fixture
def shared_store_work_taint():
    with _shared_store_work_taint() as trace:
        yield trace


def test_a_reader_that_changes_the_shared_graph_is_caught(monkeypatch):
    """RED WHEN a test that reads the shared trace can load a module into
    its graph, or write a row into one of its tables, and still pass.
    Control: a reader that changes nothing passes."""
    import sys
    import types

    graph = types.SimpleNamespace(_files={"m": None}, unresolved={"m": set()}, size=1)
    monkeypatch.setattr(sys.modules[__name__], "_store_work_taint_for", lambda fingerprint: ([], [], [], graph))
    with _shared_store_work_taint() as (_questions, _problems, _allowed, shared):
        assert shared is graph
    with pytest.raises(AssertionError, match=r"changed the graph .*\['_files'\]"):
        with _shared_store_work_taint():
            graph._files["other"] = None
    with pytest.raises(AssertionError, match=r"changed the graph .*\['unresolved'\]"):
        with _shared_store_work_taint():
            graph.unresolved["m"].add("name")


# The exact-text pins this census keeps, each with why a behaviour check
# cannot stand in for it. A function here that reads Python source or a
# docstring and looks a literal up in it (`source_text_pins`) must be listed,
# and a listed function must still do so: a pin that is not here is a change
# detector to replace with a check of the behaviour it states. Text read from
# SKILL.md or the secretary's prompt is the documented contract, not source.
_KEPT_TEXT_PINS = {
    "test_the_nested_crossing_limit_is_named_and_holds": (
        "the NOT COVERED sentence on nested crossings is tied to the one call shape that makes it true "
        "(the second-level trace passes no crossings=), so following them turns this red"
    ),
    "TestEveryRouteEntryConditionIsARoute.NOT_A_ROUTE": (
        "each row is a judgement that an input the resolver reads needs no route, which no code "
        "computes; a new or renamed input must fail until someone writes that judgement. A reason the "
        "code computes (`_derived_reason`) is not a row"
    ),
    "_AFTER_DETECTION": (
        "the store-work pin selects its conditions by this reason suffix, so the text is the selector; "
        "what it claims is pinned by behaviour (the identity attributes only __init__ sets, and no git "
        "question taking a store-work value)"
    ),
    "_AFTER_DETECTION_ASKS": "the same selector, for the one store-work flow allowed through a sink",
    "test_the_census_root_holds_every_pass_opening": (
        "`route_inputs`' docstring is read for the name of each method that opens a pass only, tied to the "
        "openings the census finds, so a method that starts opening one must be named there"
    ),
    "test_the_subprocess_runners_are_every_way_the_module_starts_a_command": (
        "`_store_work_git_questions`' NOT COVERED paragraph is read for the names of the launchers the scan "
        "does not read only, beside the pinned names of the ones it does"
    ),
    "test_the_trace_lists_its_adversarial_only_forms_and_does_not_follow_them": (
        "`_traced_sources`' ADVERSARIAL-ONLY paragraphs are read for each listed form's anchor only, "
        "tying each named form to the row that shows the trace does not follow it"
    ),
    "test_the_trace_names_what_it_does_not_cover": (
        "`_traced_sources`' NOT COVERED paragraph is read for each form's anchor only, tied to the row that "
        "shows the trace does not follow it"
    ),
    "test_the_trace_names_its_limits": (
        "`_traced_sources`' LIMITS paragraph is read for each form's anchor only, tied to the row that "
        "shows the census does not read it"
    ),
    "test_a_context_read_through_copy_context_is_listed_not_reported": (
        "`route_inputs`' ADVERSARIAL-ONLY paragraph is read for the `contextvars.copy_context()` anchor "
        "only, tied to the row that shows the read is not reported"
    ),
}


def test_each_kept_text_pin_names_a_pin_here():
    """Every function here that pins Python source or docstring text is in
    `_KEPT_TEXT_PINS` with a reason, and every function listed there still
    pins it, so the table and the module cannot drift apart. A row that
    names a data table rather than a function is checked for existence and
    a reason only."""
    import sys

    from fixtures.code_readers import kept_pin_mismatch

    assert kept_pin_mismatch(sys.modules[__name__], _KEPT_TEXT_PINS) == {"unlisted": [], "stale": []}
    assert kept_pin_mismatch(route_analyser, {}) == {"unlisted": [], "stale": []}


def test_a_renamed_local_s_row_is_named_with_its_new_spelling():
    """Control for `_renamed_local_rows`: a row whose local was renamed is
    paired with the condition of the new name, and a row whose method is
    gone is not paired."""
    stale = {("call", "<call to no function m: trimmed.startswith>"), ("call", "<call to no function m: gone.split>")}
    conditions = {("call", "<call to no function m: decoded.startswith>"): [], ("env", "HOME"): []}
    assert _renamed_local_rows(stale, conditions) == {
        ("call", "<call to no function m: trimmed.startswith>"): [("call", "<call to no function m: decoded.startswith>")],
    }


class TestEveryRouteEntryConditionIsARoute:
    """Every input that selects a resolver route is a route the matrices
    measure.

    `route_inputs` reads the inputs from the detection path's code, helper
    modules included, by the forms its docstring lists, and reports a use of
    the environment of those forms it cannot resolve to a variable; `route_driven_conditions` measures what
    each route in `identity_routes.ROUTES` sets. A call into a helper counts
    as driven only when a route replaces it: an input a route drives that is
    read inside a helper does not drive the helper's other inputs.
    Every input must be driven, have a reason the census computes from its
    code (`_derived_reason`), or be listed in NOT_A_ROUTE, and every route
    input must still be read. A new route through any rung, a new reader of
    a record or setting in another project module, or a new environment
    variable in any form therefore reds an arm here until a route drives it
    or an exclusion names it. A new reader of the process or home directory
    joins the one `("cwd",)` or `("home",)` condition already there and
    reds nothing here. A new rung call site is the rung-parity test's census
    (every `_root_guard` and `_identity_at_root` call site must run).
    """

    # Inputs the detection path reads that no route sets and whose reason the
    # census cannot compute (`_derived_reason`), each with the reason the
    # matrices do not need one to.
    NOT_A_ROUTE = {
        ("env", "GIT_DISCOVERY_ACROSS_FILESYSTEM"): (
            "read beside the driven GIT_CEILING_DIRECTORIES by both marker walks "
            "(find_git_marker and project_scope._git_metadata_at_or_above), to stop at a "
            "filesystem boundary; a real filesystem boundary cannot be built in a test"
        ),
        ("env", "CLAUDE_CODE_SESSION_ID"): (
            "names the session whose record the session-record readers open; the "
            "session-record and worktree identity record routes replace those readers"
        ),
        ("env", "PYTEST_CURRENT_TEST"): "the session-record readers' test-process guard",
        ("env", "PACT_TEST_MARKER_DIR"): (
            "the test harness's relocation of memory_init's embedding markers, read once at import; "
            "it chooses where a marker file is written, not which repository is resolved"
        ),
        ("env", "PACT_TEST_MEMORY_DIR"): (
            "read inside get_user_memory_dir, which the user-setting route replaces"
        ),
        ("env", "CLAUDE_CONFIG_DIR"): (
            "the config root under which _session_record_on_disk opens a session record, "
            "read through the session-record readers, which the session-record and "
            "worktree identity record routes replace"
        ),
        ("env", "<shared.project_scope.git_env_without_location: os.environ.items>"): (
            "the copy of the environment git_env_without_location builds for git "
            "subprocesses"
        ),
        ("home",): "a landing property, measured as the home_root shape",
        ("call", "get_worktree_identity_from_session_record"): (
            "its record is read by recorded_main_root, which the worktree identity record "
            "route replaces"
        ),
        ("call", "git_env_without_location"): "builds the environment of every git call",
        ("call", "git_dir_checkout"): (
            "the checkout a start inside a git dir belongs to, from git's answers about that "
            "start; it replaces the start the git rung and the declared rungs ask from, and "
            "its own body is read like any reached function"
        ),
        ("call", "<call to no function memory_api: PACTMemory._identity_at_root(...)._replace>"): (
            "_replace on the result of _identity_at_root"
        ),
        ("call", "<call to no function memory_api: a method of what PACTMemory._declared_dir_identity or PACTMemory._identity_at_root(...)._replace returns>"): (
            "a method of what _declared_dir_identity or _identity_at_root returned"
        ),
        ("call", "<call to no function memory_api: a method of what _root_guard returns>"): (
            "a method of what _root_guard returned"
        ),
        ("call", "<call to no function project_identity: a method of what loopfree_resolve returns>"): (
            "a method of a path loopfree_resolve gave back for a git dir the identity layer "
            "already read; a path step, it asks git nothing"
        ),
        ("call", "<call to no function working_memory: loopfree_resolve(...).relative_to>"): (
            "the containment step of a declared CLAUDE.md root against a path the caller "
            "already resolved; a path step, it asks git nothing"
        ),
        ("call", "<call to no function project_identity: f.startswith>"): (
            "a string method on a field of a worktree listing record, which git printed; "
            "the listing's non-record answers are their own type, so the record is not "
            "provably a builtin value. It asks git nothing"
        ),
        ("call", "loopfree_resolve"): (
            "git_helpers' one copy of a symlink-loop-aware resolve, of a path the identity "
            "layer already holds; it asks git nothing"
        ),
        ("call", "<call to no function shared.project_scope: sessions_root.glob>"): (
            "a method of sessions_root, built from get_claude_config_dir(), which the "
            "census cannot type"
        ),
        ("call", "<call to no function shared.project_scope: a method of what _discover_context_record returns>"): (
            "a method of _discover_context_record's result, which the census cannot type"
        ),
        ("call", "<call to no function config: _STORE_DB_PATH.set>"): (
            "get_user_memory_dir sets the store scope aside; the user-setting route "
            "replaces get_user_memory_dir"
        ),
        ("call", "<call to no function config: _STORE_DB_PATH.get>"): (
            "get_memory_dir reads the store scope, reached through get_user_memory_dir, "
            "which the user-setting route replaces"
        ),
        ("call", "<call to no function config: _STORE_DB_PATH.reset>"): (
            "get_user_memory_dir restores the store scope; the user-setting route "
            "replaces get_user_memory_dir"
        ),
        ("call", "<call to no function memory_api: _DETECTION_COMMON_DIRS.get>"): (
            "the constructor's per-pass common-dir memo"
        ),
        ("call", "<call to no function memory_api: _DETECTION_COMMON_DIRS.set>"): (
            "main_repo_common_dir sets the per-pass memo aside while it asks git"
        ),
        ("call", "<call to no function memory_api: _DETECTION_COMMON_DIRS.reset>"): (
            "main_repo_common_dir restores the per-pass memo after asking git"
        ),
        ("call", "<call to no function project_identity: DETECTION_GIT_DIRS.get>"): (
            "the constructor's per-pass git-dir memo"
        ),
        ("call", "<name imported from a project module memory_api: project_identity.DETECTION_GIT_DIRS>"): (
            "detection_pass names the identity layer's per-pass git-dir memo, to start it and to hand "
            "it back on a join"
        ),
        ("call", "<call to no function memory_api: project_identity.DETECTION_GIT_DIRS.get>"): (
            "detection_pass's join hands back the outer pass's git-dir memo"
        ),
        ("call", "<call to no function memory_api: project_identity.DETECTION_GIT_DIRS.set>"): (
            "detection_pass starts the per-pass git-dir memo empty in an outermost pass"
        ),
        ("call", "git_results_pass"): (
            "detection_pass opens the pass's memo of git results; git_results_pass is read as a root"
        ),
        ("call", "<call to no function shared.git_helpers: PASS_GIT_RESULTS.set>"): (
            "git_results_pass starts the pass's memo of git results empty in an outermost pass"
        ),
        ("call", "<call to no function shared.git_helpers: PASS_GIT_RESULTS.reset>"): (
            "git_results_pass ends the pass's memo of git results with the block"
        ),
        ("call", "<call to no function shared.backlog: self.logger.addFilter>"): (
            "the decline-warning holder attaches itself to the memory skill's logger while a backlog "
            "command runs"
        ),
        ("call", "<call to no function shared.backlog: self.logger.removeFilter>"): (
            "the decline-warning holder detaches itself from the memory skill's logger"
        ),
        ("call", "<call to no function shared.backlog: self.records.append>"): (
            "the decline-warning holder keeps a held record in its own list"
        ),
        ("call", "<call to no function shared.backlog: self.logger.handle>"): (
            "the decline-warning holder hands a held record back to the memory skill's logger"
        ),
        ("call", "<call to no function shared.backlog: _memory_api().detection_pass>"): (
            "backlog.main opens the memory skill's detection_pass through the backlog's lazy import of "
            "the skill; detection_pass is read as a root"
        ),
        ("call", "<call to no function shared.backlog: held.replay>"): (
            "backlog.main prints the held decline warnings when a command does not succeed; it hands "
            "logged records to the skill's logger and reads no input"
        ),
        ("call", "<call to no function memory_api: logger.debug>"): (
            "a logger method; every project object built on the path is a named build"
        ),
        ("call", "<call to no function memory_api: _PROJECT_ID_SHOW.get>"): (
            "the flag that marks a read as project-id show's; it only drops a warning's run-project-id-show remedy"
        ),
        ("call", "<call to no function memory_api: _PROJECT_ID_SHOW.set>"): (
            "project_id_show marks the reads inside as project-id show's"
        ),
        ("call", "<call to no function memory_api: _PROJECT_ID_SHOW.reset>"): (
            "project_id_show clears the mark when show's reads end"
        ),
        ("call", "<call to no function memory_api: logger.warning>"): (
            "a logger method; every project object built on the path is a named build"
        ),
        ("call", "<call to no function database: a method of what CANONICAL_ID_RE.fullmatch returns>"): (
            "a method of that pattern's match"
        ),
        ("call", "<call to no function project_identity: a method of what _SCHEME_PREFIX_RE.match returns>"): (
            "a method of that pattern's match"
        ),
        ("call", "<call to no function project_identity: a method of what _SCP_FORM_RE.match returns>"): (
            "a method of that pattern's match"
        ),
        ("call", "<call to no function project_identity: a method of what _scp_match returns>"): (
            "a method of _scp_match's result"
        ),
        ("call", "<call to no function project_identity: host.isascii>"): (
            "a method on a local the census cannot type; every project object built on "
            "the path is a named build"
        ),
        ("call", "<call to no function project_identity: host.isalpha>"): (
            "a method on a local the census cannot type; every project object built on "
            "the path is a named build"
        ),
        ("call", "<call to no function project_identity: trimmed.startswith>"): (
            "a method on a local the census cannot type; every project object built on "
            "the path is a named build"
        ),
        ("call", "<call to no function project_identity: trimmed.endswith>"): (
            "a method on a local the census cannot type; every project object built on "
            "the path is a named build"
        ),
        ("call", "store_scope"): (
            "the _with_store_scope decorator runs each PACTMemory method inside "
            "store_scope(self._db_path), which binds the store file; get_user_memory_dir, "
            "which the user-setting route replaces, sets that binding aside"
        ),
        ("call", "<name imported from a project module memory_api: ProjectScopeDisagreementError>"): (
            "pact_session's error class, the base of a class memory_api defines"
        ),
        ("call", "<name imported from a project module project_identity: SCHEME_DEFAULT_PORTS>"): (
            "database's fixed table of scheme default ports, which the remote grammar drops "
            "from a remote's id and the payload fold drops from a github.com id"
        ),
        ("call", "<name imported from a project module project_identity: CANONICAL_ID_MAX_LENGTH>"): (
            "database's id length constant, which the importing function returns"
        ),
        ("call", "<name imported from a project module shared.project_scope: _UNSAFE_SLUG_CHARS_RE>"): (
            "pact_context's compiled pattern, whose sub replaces unsafe characters in the session id"
        ),
        ("call", "<name imported from a project module graph: _connection_sqlite3>"): (
            "the sqlite3 module database imports, read for its IntegrityError class in a module-level tuple"
        ),
        ("call", "is_canonical_id"): "validates an id value",
        ("call", "validate_identifier_for_write"): "validates an id value",
        ("call", "github_folded_host"): (
            "database's one copy of GitHub's www-host fold, applied to a host the remote "
            "grammar already parsed; pure, it asks git nothing"
        ),
        ("call", "github_folded_segment"): (
            "database's one copy of GitHub's case fold for a path segment the remote grammar "
            "already parsed; pure, it asks git nothing"
        ),
        ("call", "canonical_escape"): (
            "database's one copy of the id spelling of a %XX escape in a segment the remote "
            "grammar already split; pure, it asks git nothing"
        ),
        ("call", "github_repo_path"): (
            "database's one copy of GitHub's owner/repo name rule and fold, applied to an id "
            "path the remote grammar already built; pure, it asks git nothing"
        ),
        ("call", "placed_memory_split"): (
            "database's read of which memories of a hidden legacy bucket lie wholly in this "
            "checkout, from the gate roots the verdict already used; it renders a rekey "
            "remedy and changes no read"
        ),
        ("call", "github_default_port"): (
            "database's one port rule for a GitHub host (a port some scheme takes as its "
            "default), applied to a port the remote grammar already parsed; pure, it asks git "
            "nothing"
        ),
        ("call", "pin_file_value"): (
            "classifies the bytes read_override already read from the pin file (database's one "
            "copy of the pin's text rule); it validates an id value and asks git nothing"
        ),
        ("call", "folded_github_id"): (
            "database's one copy of the github.com payload fold, applied to a project_id value "
            "a caller passed; pure, it asks git nothing"
        ),
        ("call", "validate_project_id_for_write"): (
            "database's write-ingress rule, applied to the folded project_id value a caller "
            "passed, so a url typed as an id is refused; pure, it asks git nothing"
        ),
        ("call", "is_git_directory"): (
            "shared.git_helpers' one copy of git's is_git_directory rule (a valid HEAD, objects "
            "and refs searchable in the common dir), read from files; it asks git nothing"
        ),
        ("call", "_valid_headref"): (
            "database's one copy of git's HEAD rule (validate_headref), read from the HEAD file "
            "git's discovery reads; it asks git nothing"
        ),
        ("call", "<call to no function database: hostport.isascii>"): (
            "pin_file_value's ASCII test on the host of a pin's text read_override already "
            "read; a string test, it asks git nothing"
        ),
        ("call", "<call to no function database: candidate.startswith>"): (
            "pin_file_value reads the text of a pin file read_override already read; a string "
            "test on that text, it asks git nothing"
        ),
        ("call", "<call to no function database: candidate.partition>"): (
            "pin_file_value and _github_folded_pin each split the pin's text "
            "at its host; a string split, it asks git nothing"
        ),
        ("call", "<call to no function database: hostport.lower>"): (
            "pin_file_value lower-cases the pin's host, as a remote's id does; it asks git nothing"
        ),
        ("call", "answered_once"): (
            "runs the reader's own git command once per detection pass and hands later "
            "askers of the same question its result; the command is the reader's input, "
            "and answered_once's own body is read like any reached function"
        ),
        ("call", "read_git_file"): (
            "the one bounded reader of a .git file or a worktree admin gitdir file, which "
            "the layout routes build; its own body is read like any reached function"
        ),
        ("call", "worktree_admin_gitdir"): (
            "trims the text read_git_file returned; its own body is read like any reached "
            "function"
        ),
        ("call", "<call to no function memory_api: project_identity.DETECTION_ANSWERS.get>"): (
            "the constructor's per-pass answer memo"
        ),
        ("call", "<call to no function memory_api: project_identity.DETECTION_LISTINGS.get>"): (
            "the constructor's per-pass worktree-listing memo"
        ),
        ("call", "<call to no function memory_api: project_identity.DETECTION_ANSWERS.set>"): (
            "detection_pass starts the per-pass answer memo empty in an outermost pass"
        ),
        ("call", "<call to no function memory_api: project_identity.DETECTION_LISTINGS.set>"): (
            "detection_pass starts the per-pass worktree-listing memo empty in an outermost pass"
        ),
        ("call", "<name imported from a project module cli: REMOTE_HELPER_DETAIL>"): (
            "the identity layer's fixed remote-helper sentence, which project-id show reports for a "
            "'remote helper' source"
        ),
        ("call", "<name imported from a project module memory_api: project_identity.REMOTE_HELPER_DETAIL>"): (
            "the identity layer's fixed remote-helper sentence, compared to a detected detail to "
            "disclose the source and warn once"
        ),
        ("call", "home_default_db_path"): (
            "render_rekey_command asks whether the store it prints is the home default, "
            "only to leave --db-path out of a printed command; it changes no id"
        ),
        ("call", "<name imported from a project module cli: LOOPBACK_ORIGIN_DETAIL>"): (
            "the identity layer's fixed loopback-origin sentence, which project-id show reports "
            "for a 'loopback origin' source"
        ),
        ("call", "<name imported from a project module memory_api: project_identity.LOOPBACK_ORIGIN_DETAIL>"): (
            "the identity layer's fixed loopback-origin sentence, compared to a detected detail to "
            "disclose the source and warn once"
        ),
        ("call", "<name imported from a project module cli: UNUSABLE_ORIGIN_DETAIL>"): (
            "the identity layer's fixed unusable-origin sentence, which project-id show reports "
            "for an 'unusable origin' source"
        ),
        ("call", "<name imported from a project module memory_api: project_identity.UNUSABLE_ORIGIN_DETAIL>"): (
            "the identity layer's fixed unusable-origin sentence, compared to a detected detail to "
            "disclose the source and warn once"
        ),
        ("call", "<call to no function memory_api: _LEGACY_NOTICES_QUIET.get>"): (
            "the legacy read notices check whether a rekey --apply read asked for quiet; it "
            "changes no answer, only whether a notice prints"
        ),
        ("call", "<call to no function memory_api: _LEGACY_NOTICES_QUIET.set>"): (
            "legacy_notices_quiet turns the legacy read notices off for the reads inside it"
        ),
        ("call", "<call to no function memory_api: _LEGACY_NOTICES_QUIET.reset>"): (
            "legacy_notices_quiet restores the legacy read notices when its block ends"
        ),
        ("call", "<name imported from a project module memory_api: project_identity.BARE_UNREAD_DETAIL>"): (
            "the core.bare decline's fixed sentence, compared to print it as the whole cause "
            "with its own remedy; it changes no answer"
        ),
        ("call", "git_dir_own_name"): (
            "names a --separate-git-dir repository's folder-name id from its git dir's path, "
            "which the identity already resolved; it reads no input"
        ),
        ("call", "bare_repository_name"): (
            "database's one copy of the name of a bare repository, from its git dir's path, "
            "which the identity already resolved; it reads no input"
        ),
        ("call", "core_bare_answer_from"): (
            "reads git's core.bare answer as git reads a boolean, to keep a bare hub's "
            "worktree at its own folder name"
        ),
        ("call", "<name imported from a project module project_identity: CORE_BARE_ARGS>"): (
            "the fixed core.bare question every reader asks git; a constant"
        ),
        ("call", "<name imported from a project module shared.project_scope: CORE_BARE_ARGS>"): (
            "the fixed core.bare question every reader asks git; a constant"
        ),
        ("call", "<call to no function shared.git_helpers: a method of what PASS_GIT_RESULTS.get returns>"): (
            "answered_once reads the pass's memo of git answers; it changes no answer"
        ),
        ("call", "<call to no function database: a method of what _CONFIG_HEADER_RE.match returns>"): (
            "the core.bare file reader reads a config header's text and end; it reads no identity input"
        ),
        ("call", "<call to no function memory_init: attempt_path.touch>"): (
            "the embedding catch-up records its attempt for the session; it changes no identity answer"
        ),
        ("call", "<call to no function memory_init: attempt_path.exists>"): (
            "the embedding catch-up checks its attempt marker; it changes no identity answer"
        ),
        ("call", "<call to no function memory_init: a method of what _get_embedding_attempted_path returns>"): (
            "the embedding catch-up checks the session marker; it changes no identity answer"
        ),
        ("call", "<call to no function memory_api: _REKEY_PREVIEW.get>"): (
            "a legacy read notice checks whether this run is the dry run it would "
            "preview; it changes no answer, only whether the notice's command prints"
        ),
        ("call", "<call to no function memory_api: _REKEY_PREVIEW.set>"): (
            "rekey_preview marks a rekey dry run's scope read with the move it previews"
        ),
        ("call", "<call to no function memory_api: _REKEY_PREVIEW.reset>"): (
            "rekey_preview unmarks the scope read when its block ends"
        ),
        ("call", "<call to no function cli: candidate.casefold>"): (
            "a rekey compares --from with an excluded legacy candidate only to refuse moving "
            "a case variant of it into this checkout's id; it changes no read"
        ),
        ("call", "<call to no function cli: legacy_name.casefold>"): (
            "a rekey dry run compares --from with this checkout's folder name only to decide "
            "whether its scope read prints the legacy notices; it changes no answer"
        ),
        ("call", "catchup_projects"): (
            "a read binds its read scope so its embedding catch-up embeds only those "
            "projects' memories; it changes no identity answer"
        ),
        ("call", "<call to no function config: _CATCHUP_PROJECTS.set>"): (
            "catchup_projects binds a read's scope for its embedding catch-up"
        ),
        ("call", "<call to no function config: _CATCHUP_PROJECTS.reset>"): (
            "catchup_projects unbinds the read's scope when its block ends"
        ),
        ("call", "<call to no function config: _CATCHUP_PROJECTS.get>"): (
            "the embedding catch-up reads the bound read scope to pick which memories to embed"
        ),
        ("call", "<name imported from a project module memory_api: project_identity.DETECTION_ANSWERS>"): (
            "detection_pass names the identity layer's per-pass answer memo, to start it and to hand it back on a join"
        ),
        ("call", "<name imported from a project module memory_api: project_identity.DETECTION_LISTINGS>"): (
            "detection_pass names the identity layer's per-pass worktree-listing memo, to start it and to hand it back on a join"
        ),
        ("call", "<name imported from a project module memory_api: project_identity.LISTING_UNASKED>"): (
            "the identity layer's sentinel for a listing the caller did not read, the default of the listing parameters"
        ),
        ("call", "<name imported from a project module memory_api: EMPTY_LISTING>"): (
            "the identity layer's answer for a worktree listing with no record, compared to name the redirect cause"
        ),
        ("call", "<name imported from a project module memory_api: UNREADABLE_LISTING>"): (
            "the identity layer's answer for a worktree listing that is no record list, compared to name the redirect cause"
        ),
        ("call", "<call to no function project_identity: DETECTION_ANSWERS.get>"): (
            "the per-pass answer memo, set only by detection_pass"
        ),
        ("call", "<call to no function project_identity: DETECTION_LISTINGS.get>"): (
            "the per-pass worktree-listing memo, set only by detection_pass"
        ),
        ("call", "<call to no function project_identity: _UNKEPT_ASK.get>"): (
            "the marks of the answer being asked, read to note a git timeout so the pass does not keep it; "
            "it asks git nothing"
        ),
        ("call", "<call to no function project_identity: _UNKEPT_ASK.set>"): (
            "opens the marks for one asked answer (unkept_ask); it asks git nothing"
        ),
        ("call", "<call to no function project_identity: _UNKEPT_ASK.reset>"): (
            "closes the marks for one asked answer (unkept_ask); it asks git nothing"
        ),
        ("call", "<call to no function project_identity: a method of what _UNKEPT_ASK.get returns>"): (
            "appends a mark to the marks of the answer being asked; it asks git nothing"
        ),
        ("call", "<call to no function project_identity: back.is_absolute>"): (
            "a method of the path a worktree's gitdir file names, which the census cannot type; it checks that a listed worktree points back at its marker, for the read scope" + _AFTER_DETECTION
        ),
        ("call", "<call to no function project_identity: resolved.is_absolute>"): (
            "a method of the path a .git file's gitdir line names, which the census cannot type; it finds where a redirected checkout's git dir is"
        ),
        ("call", "gitfile_target"): (
            "parses the text read_git_file returned as git reads a .git file; its own "
            "body is read like any reached function"
        ),
        ("call", "git_ceiling_directories"): (
            "parses GIT_CEILING_DIRECTORIES the way git does (the one shared parser); "
            "the variable is the input, and its own body is read like any reached function"
        ),
        ("call", "git_env_bool"): (
            "parses the value of a git boolean environment variable the way git does "
            "(the one shared reader); the variable is the input, and its own body is "
            "read like any reached function"
        ),
        ("call", "<call to no function shared.git_helpers: PASS_GIT_RESULTS.get>"): (
            "reads the pass's memo of git results, set only by git_results_pass"
        ),
        ("call", "<call to no function shared.git_helpers: exc.with_traceback>"): (
            "re-raises a git failure the pass kept, from the traceback it first had; "
            "it reads no input"
        ),
        ("env", "<shared.git_helpers._question: environment.items>"): (
            "the copy of the environment a git command runs with, scanned by prefix "
            "(git reads arbitrary GIT_* variables) only to key the pass's memo of that "
            "command's result"
        ),
        # The memory CLI's command work, run inside cli.main's detection pass.
        ("call", "<call to no function cli: r.to_dict>"): (
            "renders a search result the store returned for the command's envelope"
        ),
        ("call", "<call to no function cli: result.to_dict>"): (
            "renders the record the store returned for the command's envelope"
        ),
        ("call", "<call to no function cli: state.get>"): (
            "reads the legacy-bucket state the store last recorded, at construction or on a later read, "
            "for the rekey verdict"
        ),
        ("call", "<call to no function cli: db_sqlite3.connect>"): (
            "opens the temporary file copy a rekey dry run computes on; it asks git nothing"
        ),
        ("call", "<call to no function cli: a method of what db_sqlite3.connect returns>"): (
            "copies the store into that temporary file connection, sets its row factory and pragma, "
            "and closes it"
        ),
        ("call", "<call to no function cli: a method of what _stable_read_only or rekey_project returns>"): (
            "reads a counter of the rekey plan the store's rows produced"
        ),
        ("call", "submodule_admin_path"): (
            "database's one copy of the submodule admin dir path rule, which "
            "project_identity._submodule_admin_dir delegates to; it tests a path's shape and asks "
            "git nothing"
        ),
        ("call", "checkout_is_same_owner"): (
            "reads, from files and with no git, whether a checkout a store row or session record "
            "names is a plain clone carrying this session's id or origin url" + _AFTER_DETECTION
        ),
        ("call", "origin_url_in_config"): (
            "reads this repository's first origin url from the config file in the common dir git "
            "already reported, with no git, to compare sibling clones" + _AFTER_DETECTION
        ),
        ("call", "common_dir_parent_name"): (
            "database's one copy of the unsuppressed pre-change name of a common dir git already "
            "reported, for a suppressed candidate's disclosure and a decline's record; it asks git "
            "nothing"
        ),
        ("call", "<call to no function project_identity: data.decode>"): (
            "decodes the bytes read_user_setting read from the user-scope config file, a regular "
            "file it opened itself; it asks git nothing"
        ),
        ("call", "pre_change_name_of_common"): (
            "database's one copy of the pre-change name rule for a common dir git already "
            "reported; it asks git nothing"
        ),
        ("call", "<call to no function config: _READ_ONLY_SCOPE.set>"): (
            "read_only_scope declares the block read-only"
        ),
        ("call", "<call to no function config: _READ_ONLY_SCOPE.reset>"): (
            "read_only_scope restores the read-only declaration"
        ),
        ("call", "<call to no function config: _READ_ONLY_SCOPE.get>"): (
            "read_only_scope_active reads the read-only declaration"
        ),
        ("call", "<call to no function database: a method of what get_db_path returns>"): (
            "a method of the store path get_db_path returns, checked when the store is created"
        ),
        ("call", "<call to no function database: logger.debug>"): "database's module logger",
        ("call", "<call to no function database: logger.info>"): "database's module logger",
        ("call", "<call to no function database: logger.warning>"): "database's module logger",
        ("call", "<call to no function pact_session: _context_record_on_disk(...).get>"): (
            "reads the session id from the session's context record"
        ),
        ("call", "<call to no function pact_session: a method of what _context_file_path returns>"): (
            "reads the session's context file, for the session id a saved memory records"
        ),
        ("call", "<call to no function setup_memory: a method of what get_memory_dir returns>"): (
            "a method of the memory directory get_memory_dir returns, for the setup status"
        ),
        ("call", "<call to no function setup_memory: get_memory_dir().mkdir>"): (
            "creates the memory directory during setup"
        ),
        ("call", "<call to no function setup_memory: logger.error>"): "setup_memory's module logger",
        ("call", "<call to no function setup_memory: logger.info>"): "setup_memory's module logger",
        ("call", "<call to no function shared.claude_md_manager: a method of what managed_document_paths returns>"): (
            "a method of a candidate CLAUDE.md path, to find the session's managed document for a sync"
        ),
        ("call", "<call to no function shared.claude_md_manager: a method of what session_memory_root returns>"): (
            "_replace on the session-root record session_memory_root returned"
        ),
        ("call", "<call to no function shared.pact_context: candidate.resolve>"): (
            "a method of a session-directory path built from get_claude_config_dir(), which the "
            "census cannot type"
        ),
        ("call", "<call to no function shared.pact_context: sessions_root.resolve>"): (
            "a method of the sessions directory built from get_claude_config_dir(), which the "
            "census cannot type"
        ),
        ("call", "<call to no function shared.project_scope: _fsdecode(...).split>"): (
            "splits the text _fsdecode decodes from git's output"
        ),
        ("call", "<call to no function shared.project_scope: a method of what get_claude_config_dir returns>"): (
            "a method of the config directory get_claude_config_dir returns, which the census "
            "cannot type"
        ),
        ("call", "<call to no function shared.project_scope: located.absolute>"): (
            "a method of a located document path, which the census cannot type"
        ),
        ("call", "<name imported from a project module cli: SHARED_BUCKET_REASONS>"): (
            "the identity layer's fixed set of unproven reasons that place rows in another "
            "checkout, which the rekey refusal reads to refuse a shared bucket"
        ),
        ("call", "<name imported from a project module cli: PLACED_MEMORIES>"): (
            "the identity layer's fixed wording for which memories --only-placed-here "
            "moves, which the rekey messages print"
        ),
        ("call", "<name imported from a project module cli: AmbiguousPrefixError>"): (
            "database's error class, caught by a command"
        ),
        ("call", "<name imported from a project module cli: PrefixTooShortError>"): (
            "database's error class, caught by a command"
        ),
        ("call", "<name imported from a project module cli: LegacyBucketWriteRefusedError>"): (
            "memory_api's error class, caught by a command"
        ),
        ("call", "<name imported from a project module cli: PayloadIdRefusedError>"): (
            "memory_api's error class, caught by a command"
        ),
        ("call", "<name imported from a project module cli: ProjectIdentityUnresolvedError>"): (
            "memory_api's error class, caught by a command"
        ),
        ("call", "<name imported from a project module cli: ProjectScopeDisagreementError>"): (
            "pact_session's error class, caught by a command"
        ),
        ("call", "<name imported from a project module cli: CALLER_FACING_CREATE_FIELDS>"): (
            "the field names a caller may set on a save, shown in an error envelope"
        ),
        ("call", "<name imported from a project module cli: CALLER_FACING_UPDATE_FIELDS>"): (
            "the field names a caller may set on an update, shown in an error envelope"
        ),
        ("call", "<name imported from a project module cli: db_sqlite3>"): (
            "database's sqlite3 module, whose DatabaseError a command catches"
        ),
        ("call", "<name imported from a project module database: DERIVED_STORE_ORIGINS>"): (
            "the store-path origins config derives, a constant set"
        ),
        ("call", "<name imported from a project module shared.backlog: memory_api.logger>"): (
            "the memory skill's logger, which the decline-warning holder attaches to"
        ),
        ("call", "<name imported from a project module shared.claude_md_manager: ROOT_CAUSE_USER_GLOBAL>"): (
            "a root-cause constant project_scope names"
        ),
        ("call", "<name imported from a project module staleness: PACT_BOUNDARY_PREFIXES>"): (
            "a CLAUDE.md boundary-marker prefix constant"
        ),
        ("call", "<name imported from a project module staleness: SESSION_BOUNDARY_PREFIX>"): (
            "a CLAUDE.md boundary-marker prefix constant"
        ),
        ("call", "_unusable_identifier"): "validates an id value",
        ("call", "get_session_id_from_context_file"): (
            "detects the session id a saved memory records, not a project identity"
        ),
        ("call", "project_bucket_counts"): "counts the store's rows per project bucket for the census",
        ("env", "PWD"): (
            "session_anchor's fallback when the process directory is gone; it locates the session's "
            "CLAUDE.md for a sync, not a memory identity"
        ),
        # The store work a memory CLI command runs (`_DetectionGraph.instance_target`):
        # each runs after PACTMemory.__init__ has detected the identity
        # (`test_only_pact_memory_init_sets_the_identity_store_work_reads`), and no git
        # command that work runs takes a value one of these reads
        # (`test_no_git_question_takes_a_store_work_value`).
        ("call", "bucket_session_counts"): (
            "counts a legacy bucket's rows by the session id they carry, as evidence for the read scope; it reads the store, not git or the identity" + _AFTER_DETECTION
        ),
        ("call", "count_project_file_paths"): (
            "counts a bucket's tracked file paths in the store for the bucket census" + _AFTER_DETECTION
        ),
        ("call", "read_session_record"): (
            "reads a session folder's recorded project directory and start, as evidence for the read scope; "
            "it reads the session file, not git or the identity" + _AFTER_DETECTION
        ),
        ("call", "<call to no function shared.pact_context: data.decode>"): (
            "decodes the bounded bytes read_session_record read from a session folder's context file"
            + _AFTER_DETECTION
        ),
        ("call", "<call to no function shared.pact_context: head.split>"): (
            "splits the first line off the bounded head of a session folder's journal, to date the "
            "session's first start; it reads the session folder, not git or the identity"
            + _AFTER_DETECTION
        ),
        ("call", "count_project_memories"): (
            "counts a bucket's rows in the store for the bucket census" + _AFTER_DETECTION
        ),
        ("call", "create_memory"): (
            "writes a saved memory's row to the store" + _AFTER_DETECTION
        ),
        ("call", "db_connection"): (
            'opens a connection to the store' + _AFTER_DETECTION
        ),
        ("call", "delete_memory"): (
            "deletes a memory's row from the store" + _AFTER_DETECTION
        ),
        ("call", "ensure_initialized"): (
            "creates the store's schema if it is missing" + _AFTER_DETECTION
        ),
        ("call", "ensure_memory_ready"): (
            'prepares the memory system (dependencies, migration, embedding catch-up) before the store is used' + _AFTER_DETECTION
        ),
        ("call", "load_sqlite_vec"): (
            'loads the vector extension into a store connection' + _AFTER_DETECTION
        ),
        ("call", "env_record_project_dir_disagreement"): (
            "compares CLAUDE_PROJECT_DIR with the session record's project directory so a write can refuse when they disagree; it changes no answer the identity reads" + _AFTER_DETECTION_ASKS
        ),
        ("call", "format_project_dir_disagreement"): (
            'formats that disagreement for the refusal' + _AFTER_DETECTION_ASKS
        ),
        ("call", "generate_embedding"): (
            "computes a memory's embedding vector" + _AFTER_DETECTION
        ),
        ("call", "generate_embedding_text"): (
            "builds the text a memory's embedding is computed from" + _AFTER_DETECTION
        ),
        ("call", "get_db_path"): (
            "names the store's database file" + _AFTER_DETECTION
        ),
        ("call", "get_embedding_catchup_status"): (
            "reports the embedding catch-up's state for the status command" + _AFTER_DETECTION
        ),
        ("call", "get_files_for_memory"): (
            'reads the file paths linked to a memory from the store' + _AFTER_DETECTION
        ),
        ("call", "get_graph_stats"): (
            "counts the store's file-graph rows for the status command" + _AFTER_DETECTION
        ),
        ("call", "get_memory"): (
            "reads a memory's row from the store" + _AFTER_DETECTION
        ),
        ("call", "get_memory_count"): (
            "counts the store's rows in the read scope for the status command" + _AFTER_DETECTION
        ),
        ("call", "get_memory_init_status"): (
            "reports the memory initialization outcome for the status command" + _AFTER_DETECTION
        ),
        ("call", "get_search_capabilities"): (
            'reports which search modes the installed extensions allow' + _AFTER_DETECTION
        ),
        ("call", "graph_enhanced_search"): (
            "searches the store's rows" + _AFTER_DETECTION
        ),
        ("call", "bucket_evidence"): (
            "counts from the store's rows what a legacy bucket's file rows show about its owner, for the read scope; it asks git nothing" + _AFTER_DETECTION
        ),
        ("call", "<name imported from a project module cli: _LOCKED_READS_ONLY>"): (
            "the flag that says a read already repeats with locking, read so the rekey "
            "integrity check knows whether its open was immutable" + _AFTER_DETECTION
        ),
        ("call", "<call to no function cli: _LOCKED_READS_ONLY.get>"): (
            "reads whether the read repeats with locking, so the rekey integrity check "
            "trusts a locked open's answer" + _AFTER_DETECTION
        ),
        ("call", "<name imported from a project module cli: _UNPROVEN_WARNED>"): (
            "the set of legacy notices this process already printed, read so a rekey "
            "says its unattributed count once" + _AFTER_DETECTION
        ),
        ("call", "entry_memory_id"): (
            "reads the Memory ID a Working Memory entry names, to decide whether a stale section is emptied"
            + _AFTER_DETECTION
        ),
        ("call", "recorded_after"): (
            "database's one comparison of a recorded time against the description file's "
            "status-change time, reading a whole-second time as its whole second; pure, it asks "
            "git nothing" + _AFTER_DETECTION
        ),
        ("call", "_linked_after_description"): (
            "reads from the store whether a memory linked to a file row was saved after the repository's description changed, for the earlier-id notice; it asks git nothing" + _AFTER_DETECTION
        ),
        ("call", "<name imported from a project module memory_api: BUCKET_EVIDENCE_KEYS>"): (
            "database's tuple of the evidence count names a verdict carries"
        ),
        ("call", "pre_change_name"): (
            "reads the folder name the pre-change resolver gave a recorded session folder from its "
            "`.git` files, for the session census; it asks git nothing" + _AFTER_DETECTION
        ),
        ("call", "<name imported from a project module memory_api: UNKNOWN_NAME>"): (
            "database's marker for a pre-change name that could not be read"
        ),
        ("call", "link_memory_to_paths"): (
            'links a saved memory to its file paths in the store' + _AFTER_DETECTION
        ),
        ("call", "list_memories"): (
            "lists the store's rows in the read scope" + _AFTER_DETECTION
        ),
        ("call", "memory_from_db_row"): (
            'builds a memory object from a store row' + _AFTER_DETECTION
        ),
        ("call", "project_memories_to_claude_md"): (
            "writes the project's memories to the session's CLAUDE.md" + _AFTER_DETECTION
        ),
        ("call", "read_only_scope"): (
            'declares a block that must not write the store' + _AFTER_DETECTION
        ),
        ("call", "reconstruct_session_dir"): (
            "rebuilds a session's directory path from the config directory, to read the session's context record" + _AFTER_DETECTION
        ),
        ("call", "resolve_db_path"): (
            "names the store's database file" + _AFTER_DETECTION
        ),
        ("call", "resolve_memory_id_prefix"): (
            "resolves a memory id prefix against the store's rows" + _AFTER_DETECTION
        ),
        ("call", "store_path_origin"): (
            "names where the store's path came from (an override, the environment, the home)" + _AFTER_DETECTION
        ),
        ("call", "sync_retrieved_to_claude_md"): (
            "writes retrieved memories to the session's CLAUDE.md" + _AFTER_DETECTION
        ),
        ("call", "sync_to_claude_md"): (
            "writes a saved memory to the session's CLAUDE.md" + _AFTER_DETECTION
        ),
        ("call", "track_file"): (
            "records a file path in the store's file graph" + _AFTER_DETECTION
        ),
        ("call", "update_memory"): (
            "updates a memory's row in the store" + _AFTER_DETECTION
        ),
        ("call", "<call to no function database: a method of what _serialize_json_fields returns>"): (
            'reads the fields of the row dict _serialize_json_fields builds for an insert' + _AFTER_DETECTION
        ),
        ("call", "<call to no function database: current.get>"): (
            "reads an update's current list fields, to merge new items into them" + _AFTER_DETECTION
        ),
        ("call", "<call to no function database: normalized.items>"): (
            "iterates an update's normalized fields" + _AFTER_DETECTION
        ),
        ("call", "<call to no function database: normalized.keys>"): (
            "lists an update's normalized fields" + _AFTER_DETECTION
        ),
        ("call", "<call to no function database: working.items>"): (
            "iterates an update's fields to normalize them" + _AFTER_DETECTION
        ),
        ("call", "<name imported from a project module database: Decision>"): (
            "models' record class, registered as the class of a decisions field" + _AFTER_DETECTION
        ),
        ("call", "<name imported from a project module database: Entity>"): (
            "models' record class, registered as the class of an entities field" + _AFTER_DETECTION
        ),
        ("call", "<name imported from a project module database: TaskItem>"): (
            "models' record class, registered as the class of an active_tasks field" + _AFTER_DETECTION
        ),
        ("call", "<call to no function embedding_catchup: a method of what get_memory returns>"): (
            'reads a field of a memory row the store returned, to re-embed it' + _AFTER_DETECTION
        ),
        ("call", "<call to no function embedding_catchup: store_sqlite3.connect>"): (
            'opens a read-only connection to the store for its integrity check' + _AFTER_DETECTION
        ),
        ("call", "<call to no function embedding_catchup: a method of what store_sqlite3.connect returns>"): (
            "runs the store's integrity check on that connection and closes it" + _AFTER_DETECTION
        ),
        ("call", "<call to no function embedding_catchup: logger.debug>"): (
            "embedding_catchup's module logger" + _AFTER_DETECTION
        ),
        ("call", "<name imported from a project module embedding_catchup: MIN_CATCHUP_RAM_MB>"): (
            'the memory floor below which the embedding catch-up does not run, a constant' + _AFTER_DETECTION
        ),
        ("call", "<name imported from a project module embedding_catchup: SQLITE_EXTENSIONS_ENABLED>"): (
            "whether this Python's sqlite3 can load extensions, a constant" + _AFTER_DETECTION
        ),
        ("call", "<name imported from a project module embedding_catchup: store_sqlite3>"): (
            "database's sqlite3 module, used to open the store and catch its errors" + _AFTER_DETECTION
        ),
        ("call", "<call to no function embeddings: MemoryObject.from_dict>"): (
            'builds a memory object from a memory dict, to read its searchable text' + _AFTER_DETECTION
        ),
        ("call", "<call to no function embeddings: a method of what MemoryObject.from_dict returns>"): (
            "reads a memory object's searchable text" + _AFTER_DETECTION
        ),
        ("call", "<call to no function embeddings: get_embedding_service().generate>"): (
            'computes an embedding vector with the embedding service' + _AFTER_DETECTION
        ),
        ("call", "<call to no function embeddings: a method of what get_embedding_service returns>"): (
            'asks the embedding service whether it is available' + _AFTER_DETECTION
        ),
        ("call", "<name imported from a project module embeddings: MemoryObject>"): (
            "models' memory class, whose from_dict builds the object a memory dict describes" + _AFTER_DETECTION
        ),
        ("call", "<call to no function graph: logger.debug>"): (
            "graph's module logger" + _AFTER_DETECTION
        ),
        ("call", "<call to no function memory_api: a method of what get_memory returns>"): (
            'reads a field of a memory row the store returned' + _AFTER_DETECTION
        ),
        ("call", "<call to no function memory_api: a method of what get_search_capabilities returns>"): (
            'reads the search mode the extensions allow' + _AFTER_DETECTION
        ),
        ("call", "<call to no function memory_api: a method of what project_bucket_counts returns>"): (
            "reads a bucket's row count from the bucket census" + _AFTER_DETECTION
        ),
        ("call", "<call to no function memory_api: before_snapshot.get>"): (
            "reads a field of a memory's row from before an update" + _AFTER_DETECTION
        ),
        ("call", "<call to no function memory_api: bucket.casefold>"): (
            'compares a bucket name with the legacy name, ignoring case' + _AFTER_DETECTION
        ),
        ("call", "<call to no function memory_api: _UNPROVEN_CAUSES[reason].format>"): (
            "fills the clause an unproven bucket's warning prints with the bucket's session counts" + _AFTER_DETECTION
        ),
        ("call", "<call to no function memory_api: _HELD_NOTICES.set>"): (
            "_stable_read_only holds the notices of a first read it may throw away; it decides what is printed, not what is read"
        ),
        ("call", "<call to no function memory_api: _HELD_NOTICES.reset>"): (
            "_stable_read_only stops holding notices once the attempt ends"
        ),
        ("call", "<call to no function memory_api: logger.handle>"): (
            "a logger method; it prints the held notices of the attempt the retry keeps"
        ),
        ("call", "<call to no function memory_api: logger.addFilter>"): (
            "a logger method; the module installs the filter that holds a read's notices"
        ),
        ("call", "<call to no function memory_api: _HoldNotices>"): (
            "the logging filter that holds a read's notices while _HELD_NOTICES is a list; it decides what is printed, not what is read"
        ),
        ("call", "<call to no function memory_api: _LOCKED_READS_ONLY.get>"): (
            "the flag that makes a read-only open of the store use SQLite's locking; it chooses how the store is opened, not what is read"
        ),
        ("call", "<call to no function memory_api: _LOCKED_READS_ONLY.set>"): (
            "_stable_read_only sets the locking flag while it repeats a read the store moved under"
        ),
        ("call", "<call to no function memory_api: _LOCKED_READS_ONLY.reset>"): (
            "_stable_read_only clears the locking flag after the repeated read"
        ),
        ("call", "<call to no function memory_api: _STABLE_READ_ACTIVE.get>"): (
            "the flag that tells a self-wrapping read it already runs inside _stable_read_only"
        ),
        ("call", "<call to no function memory_api: _STABLE_READ_ACTIVE.set>"): (
            "_stable_read_only marks that a read runs inside it"
        ),
        ("call", "<call to no function memory_api: _STABLE_READ_ACTIVE.reset>"): (
            "_stable_read_only clears its mark after the read"
        ),
        ("call", "<call to no function memory_api: logger.info>"): (
            "memory_api's module logger" + _AFTER_DETECTION
        ),
        ("call", "<call to no function memory_api: memory_dict.get>"): (
            'reads a field of a memory row the store listed' + _AFTER_DETECTION
        ),
        ("call", "<call to no function memory_api: memory.get>"): (
            "reads a field of the payload save() was given, with a github.com project_id spelled as a pin is" + _AFTER_DETECTION
        ),
        ("call", "<call to no function memory_api: updates.get>"): (
            "reads a field of the payload update() was given, with a github.com project_id spelled as a pin is" + _AFTER_DETECTION
        ),
        ("call", "<call to no function memory_api: census.get>"): (
            "a dict lookup on the store's bucket census, already read; it asks git nothing"
        ),
        ("call", "<call to no function memory_api: a method of what _pass_bucket_census returns>"): (
            "a dict lookup on the store's bucket census, read once per pass; it asks git nothing"
        ),
        ("call", "<call to no function project_identity: _OVER_LENGTH.set>"): (
            "normalize_remote_url notes whether the id it refused was over the length an id "
            "can hold; a note about a string, it asks git nothing"
        ),
        ("call", "<call to no function project_identity: _OVER_LENGTH.get>"): (
            "the decline detail reads normalize_remote_url's over-length note; it asks git nothing"
        ),
        ("call", "<call to no function project_identity: a method of what DETECTION_ANSWERS.get returns>"): (
            "a dict lookup on the per-pass git-answer memo, for whether git already ran out "
            "of time in this pass; the lookup asks git nothing"
        ),
        ("call", "<name imported from a project module memory_api: AmbientSyncRefused>"): (
            "working_memory's error class, caught when a CLAUDE.md sync is refused" + _AFTER_DETECTION
        ),
        ("call", "<name imported from a project module memory_api: DERIVED_STORE_ORIGINS>"): (
            'the store-path origins config derives, a constant set' + _AFTER_DETECTION
        ),
        ("call", "<name imported from a project module memory_api: MAX_WORKING_MEMORIES>"): (
            'how many memories the Working Memory section holds, a constant' + _AFTER_DETECTION
        ),
        ("call", "<name imported from a project module memory_api: MEMORY_ID_LENGTH>"): (
            'the length of a full memory id, a constant' + _AFTER_DETECTION
        ),
        ("call", "<name imported from a project module memory_api: MIN_PREFIX_LENGTH>"): (
            'the shortest memory-id prefix a lookup accepts, a constant' + _AFTER_DETECTION
        ),
        ("call", "PrefixTooShortError"): (
            "database's error class, built and raised when a lookup is given a prefix shorter than "
            "MIN_PREFIX_LENGTH, before the read scope is judged" + _AFTER_DETECTION
        ),
        ("call", "<name imported from a project module memory_api: PRUNE_LEDGER_NAME>"): (
            "the prune ledger's file name, a constant" + _AFTER_DETECTION
        ),
        ("call", "<name imported from a project module memory_api: PRUNE_LEDGER_CUT_NAME>"): (
            "the prune ledger's cut-marker file name, a constant" + _AFTER_DETECTION
        ),
        ("call", "<name imported from a project module memory_api: SQLITE_EXTENSIONS_ENABLED>"): (
            "whether this Python's sqlite3 can load extensions, a constant" + _AFTER_DETECTION
        ),
        ("call", "<name imported from a project module memory_api: SyncResult>"): (
            "working_memory's sync-result class, whose status constants a save records" + _AFTER_DETECTION
        ),
        ("call", "<name imported from a project module memory_api: _UNSAFE_SLUG_CHARS_RE>"): (
            "pact_context's compiled literal pattern for unsafe slug characters" + _AFTER_DETECTION
        ),
        ("env", "CI"): (
            "memory_init's CI check, which skips installing dependencies in CI; it changes no answer the identity reads" + _AFTER_DETECTION
        ),
        ("call", "<call to no function memory_init: a method of what _UNSAFE_SLUG_CHARS_RE.sub returns>"): (
            "encodes the slug that pattern's substitution returns, to hash it" + _AFTER_DETECTION
        ),
        ("call", "<call to no function memory_init: a method of what get_embedding_service returns>"): (
            'computes an embedding vector with the embedding service, to re-embed a memory' + _AFTER_DETECTION
        ),
        ("call", "<call to no function memory_init: logger.debug>"): (
            "memory_init's module logger" + _AFTER_DETECTION
        ),
        ("call", "<call to no function memory_init: logger.info>"): (
            "memory_init's module logger" + _AFTER_DETECTION
        ),
        ("call", "<call to no function memory_init: logger.warning>"): (
            "memory_init's module logger" + _AFTER_DETECTION
        ),
        ("call", "<name imported from a project module memory_init: EMBEDDING_DIM>"): (
            "the embedding vector's dimension, a constant" + _AFTER_DETECTION
        ),
        ("call", "<name imported from a project module memory_init: _UNSAFE_SLUG_CHARS_RE>"): (
            "pact_context's compiled literal pattern for unsafe slug characters" + _AFTER_DETECTION
        ),
        ("call", "<call to no function models: a method of what _validate_from_dict_keys returns>"): (
            'reads a field of the dict _validate_from_dict_keys checked' + _AFTER_DETECTION
        ),
        ("call", "<call to no function models: logger.warning>"): (
            "models' module logger" + _AFTER_DETECTION
        ),
        ("call", "<call to no function search: a method of what check_embedding_availability returns>"): (
            "reads the embedding backend's status for the search capabilities" + _AFTER_DETECTION
        ),
        ("call", "<call to no function search: a method of what get_memory returns>"): (
            'reads a field of a memory row the store returned' + _AFTER_DETECTION
        ),
        ("call", "<call to no function search: logger.debug>"): (
            "search's module logger" + _AFTER_DETECTION
        ),
        ("call", "<call to no function search: logger.warning>"): (
            "search's module logger" + _AFTER_DETECTION
        ),
        ("call", "<name imported from a project module search: SQLITE_EXTENSIONS_ENABLED>"): (
            "whether this Python's sqlite3 can load extensions, a constant" + _AFTER_DETECTION
        ),
        ("call", "<call to no function shared.claude_md_markers: _COMMENT_START_RE.match>"): (
            'a method of the HTML comment start pattern, a compiled literal taken from the _HTML_BLOCKS '
            'table, matched against a CLAUDE.md line' + _AFTER_DETECTION
        ),
        ("call", "<call to no function shared.claude_md_markers: a method of what _LINE_RE.finditer returns>"): (
            "a method of that pattern's match" + _AFTER_DETECTION
        ),
        ("call", "<call to no function shared.claude_md_markers: a method of what _OPENER_RE.fullmatch returns>"): (
            "a method of that pattern's match" + _AFTER_DETECTION
        ),
        ("call", "<call to no function shared.claude_md_markers: content.startswith>"): (
            "tests a CLAUDE.md line's text for a byte-order mark" + _AFTER_DETECTION
        ),
        ("call", "<call to no function shared.claude_md_markers: end_re.search>"): (
            "a method of a CLAUDE.md fence's end pattern, built from the fence it closes" + _AFTER_DETECTION
        ),
        ("call", "<call to no function shared.claude_md_markers: html_end.search>"): (
            'a method of the HTML comment end pattern, built for the line scan' + _AFTER_DETECTION
        ),
        ("call", "<call to no function shared.claude_md_markers: start_re.match>"): (
            "a method of a CLAUDE.md fence's start pattern" + _AFTER_DETECTION
        ),
        ("call", "<call to no function working_memory: a method of what _resolve_display_claude_md_with_base returns>"): (
            'a method of the CLAUDE.md path a sync writes to, which the census cannot type' + _AFTER_DETECTION
        ),
        ("call", "<call to no function working_memory: a method of what parse returns>"): (
            'a method of the parsed CLAUDE.md document a sync edits' + _AFTER_DETECTION
        ),
        ("call", "<call to no function working_memory: after_section.startswith>"): (
            'tests the CLAUDE.md text after a section for a leading newline' + _AFTER_DETECTION
        ),
        ("call", "<call to no function working_memory: content.endswith>"): (
            "tests a section's text for a final newline" + _AFTER_DETECTION
        ),
        ("call", "<call to no function working_memory: logger.debug>"): (
            "working_memory's module logger" + _AFTER_DETECTION
        ),
        ("call", "<call to no function working_memory: logger.info>"): (
            "working_memory's module logger" + _AFTER_DETECTION
        ),
        ("call", "<call to no function working_memory: logger.warning>"): (
            "working_memory's module logger" + _AFTER_DETECTION
        ),
        ("call", "<call to no function working_memory: trimmed_entries.pop>"): (
            'drops the last retrieved-context entry to keep the section under its token budget' + _AFTER_DETECTION
        ),
        ("call", "<name imported from a project module working_memory: STORE_ORIGIN_HOME>"): (
            'the store-path origin that names the home directory, a constant' + _AFTER_DETECTION
        ),
        ("call", "<name imported from a project module working_memory: State>"): (
            "claude_md_markers' section-state constants, compared with a found section's state" + _AFTER_DETECTION
        ),
    }

    def test_the_table_names_only_what_the_code_cannot_explain(self, route_driven_conditions):
        """NOT_A_ROUTE holds only judgement: no row names a condition whose
        reason the census computes from its code (`_derived_reason`), and no
        row's reason is one the census computes (`_KIND_REASONS`), so a row
        cannot claim a build or a pattern the code is not. Control: the
        computed reasons cover a record build, a compiled pattern, a class in
        an annotation, a class of its own module and a class statement's
        base, and none is a condition a route drives."""
        derived = _derived_reasons_for(_source_fingerprint())
        assert set(self.NOT_A_ROUTE) & set(derived) == set(), sorted(set(self.NOT_A_ROUTE) & set(derived))
        claimed = {condition for condition, reason in self.NOT_A_ROUTE.items() if reason in _KIND_REASONS.values()}
        assert claimed == set(), claimed
        assert set(derived) & set(route_driven_conditions) == set(), set(derived) & set(route_driven_conditions)
        reasons = set(derived.values())
        assert {_KIND_REASONS["build"], _KIND_REASONS["pattern"], _INERT_BASE} <= reasons, reasons  # control
        assert any(reason.endswith("named in an annotation") for reason in reasons), reasons  # control
        assert any(reason.endswith("used as a value") for reason in reasons), reasons  # control

    def test_a_computed_reason_follows_the_code(self, tmp_path, monkeypatch):
        """`_derived_reason` on scratch code: a fields-only NamedTuple build,
        a compiled literal pattern's method and a hook-free class in an
        annotation get their reasons; the same build with a method, the
        pattern compiled from a non-literal, and the class with an
        `__init_subclass__` get none, so the census fails until NOT_A_ROUTE
        names them."""
        # The conditions are the ones the census reads from this code, so a
        # change in how it spells one is seen here.
        inputs = _single_module_inputs(tmp_path, monkeypatch, (
            "import re\nfrom typing import NamedTuple\n\nPATTERN = re.compile(r'x', re.I)\n"
            "SOURCE = 'x'\nLOOSE = re.compile(SOURCE)\n\n"
            "class Record(NamedTuple):\n    name: str = ''\n\n"
            "class Busy(NamedTuple):\n    name: str = ''\n\n    def size(self):\n        return 1\n\n"
            "class Plain:\n    pass\n\n"
            "class Hooked:\n    def __init_subclass__(cls):\n        pass\n\n"
            "def caller(plain: Plain, hooked: Hooked):\n    PATTERN.match('x')\n    LOOSE.match('x')\n"
            "    return Record(), Busy()\n"
        ))
        graph = _DetectionGraph()
        assert graph.load("pkg.m")
        _pass_openings(graph)
        own = "<class of its own module used as a value pkg.m: {} in an annotation>"
        rows = {
            "<call to no function pkg.m: Record>": _KIND_REASONS["build"],
            "<call to no function pkg.m: PATTERN.match>": _KIND_REASONS["pattern"],
            own.format("Plain"): "m's class, with no __init_subclass__, __class_getitem__ or metaclass in its "
                                 "project chain, named in an annotation",
            "<call to no function pkg.m: Busy>": None,
            "<call to no function pkg.m: LOOSE.match>": None,
            own.format("Hooked"): None,
        }
        assert {condition[1]: _derived_reason(graph, condition) for condition in inputs} == rows

    def test_a_class_statement_on_a_project_class_is_reported(self):
        """A base, keyword value or decorator of a class statement reached
        through a project name is reported: a class of the same module, an
        imported class, subscripted or not. A standard-library name is not,
        and neither is a project function, which `references` follows."""
        import ast

        graph = _DetectionGraph()
        assert graph.load("memory_api")
        function = next(name for module, name in sorted(graph.defs) if module == "memory_api" and "." not in name)

        def reported(source):
            node = ast.parse(source).body[0]
            return [graph.class_statement_name(expression, "memory_api")
                    for _role, expression in _class_statement_names(node)]

        assert "PACTMemory" in graph.classes["memory_api"]  # control: a same-module class
        assert reported("class X(PACTMemory): pass") == [True]
        assert reported("class X(PACTMemory[int]): pass") == [True]
        assert reported("class X(metaclass=PACTMemory): pass") == [True]
        assert reported("@PACTMemory\nclass X: pass") == [True]
        assert reported("class X(ProjectScopeDisagreementError): pass") == [True]
        assert reported("@dataclass\nclass X(RuntimeError, metaclass=type): pass") == [False, False, False]
        assert reported(f"@{function}\nclass X: pass") == [False]
        global_name = next(name for name in sorted(graph.globals["memory_api"]) if name not in graph.classes["memory_api"])
        assert reported(f"class X(*{global_name}): pass") == [True]
        assert reported("class X(*(RuntimeError,)): pass") == [False]

    def test_a_class_of_its_own_module_used_as_a_value_is_reported(self):
        """A load of any class the same module defines, at any depth and by
        its qualified name, is reported wherever it is not the callee of a
        call: handed to `type` or `types.new_class`, tested with
        `isinstance`, named in an annotation, or inside a class base,
        keyword or decorator expression. A name two classes share gives
        both. A standard-library class and a local are not."""
        import ast

        graph = _DetectionGraph()
        assert graph.load("memory_api")

        def loads(source, module="memory_api"):
            tree = ast.parse(source)
            callees = {id(sub.func) for sub in ast.walk(tree) if isinstance(sub, ast.Call)}
            return sorted(
                name
                for sub in ast.walk(tree)
                if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load) and id(sub) not in callees
                for name in graph.own_class_value(sub, module) or ["-"]
            )

        assert "PACTMemory" in graph.classes["memory_api"]  # control: a same-module class
        assert loads("X = type('X', (PACTMemory,), {})") == ["PACTMemory"]
        assert loads("X = types.new_class('X', (PACTMemory,))") == ["-", "PACTMemory"]
        assert loads("ok = isinstance(value, PACTMemory)") == ["-", "PACTMemory"]
        assert loads("def f(memory: PACTMemory): pass") == ["PACTMemory"]
        assert loads("class X(type(PACTMemory)): pass") == ["PACTMemory"]
        assert loads("class X(*(PACTMemory,)): pass") == ["PACTMemory"]
        assert loads("@wrap(PACTMemory)\nclass X: pass") == ["PACTMemory"]
        assert loads("X = type('X', (RuntimeError,), {})") == ["-"]
        assert loads("memory = PACTMemory()") == []

        nested = ast.parse(
            "class Outer:\n    class Inner:\n        pass\n"
            "def build():\n    class Inner:\n        pass\n    class Local:\n        pass\n"
        )
        graph.class_names["probe"] = _class_names(nested)
        graph.aliases["probe"] = {}
        assert {simple: sorted(found) for simple, found in graph.class_names["probe"].items()} == {
            "Outer": ["Outer"], "Inner": ["Outer.Inner", "build.Inner"], "Local": ["build.Local"],
        }
        assert loads("Made = type('Made', (Inner,), {})", "probe") == ["Outer.Inner", "build.Inner"]
        assert loads("class Sub(Local): pass", "probe") == ["build.Local"]
        assert graph.project_name("Local", "probe") == ("probe", "Local")

    def test_a_class_inside_a_class_head_expression_is_reported(self, tmp_path, monkeypatch):
        """The value scan (`_own_class_values`) reports a class of the same
        module wherever it stands inside a class base, keyword or decorator
        expression, nested classes included by qualified name; a callee is
        not a value."""
        import ast
        import sys

        package = tmp_path / "pkg"
        package.mkdir()
        (package / "__init__.py").write_text("")
        (package / "heads.py").write_text(
            "class Base:\n    pass\n\n"
            "def wrap(base):\n    return lambda cls: cls\n\n"
            "class X(type(Base)):\n    pass\n\n"
            "class Y(*(Base,)):\n    pass\n\n"
            "@wrap(Base)\nclass Z:\n    pass\n\n"
            "class Outer:\n    class Inner:\n        pass\n\n    class Sub(Inner):\n        pass\n\n"
            "    Made = type('Made', (Inner,), {})\n\n"
            "class Built(dict[str, Base]):\n    pass\n\n"
            "made = Base()\n"
        )
        monkeypatch.setattr(sys.modules[route_analyser.__name__], "_PROJECT_ROOTS", (tmp_path,))
        graph = _DetectionGraph()
        assert graph.load("pkg.heads")
        code = graph.import_time["pkg.heads"]
        callees = {id(sub.func) for sub in ast.walk(code) if isinstance(sub, ast.Call)}
        found = sorted((shown, line) for shown, line in _own_class_values(graph, "pkg.heads", code, callees, set()))
        assert found == [
            ("Base", 7), ("Base", 10), ("Base", 13), ("Base", 26),
            ("Outer.Inner", 21), ("Outer.Inner", 24),
        ], found

    def test_every_entry_condition_is_driven_or_excluded(self, route_driven_conditions):
        conditions = route_entry_conditions()
        covered = set(route_driven_conditions) | set(_derived_reasons_for(_source_fingerprint()))
        unclassified = {
            condition: sites for condition, sites in conditions.items()
            if condition not in covered and condition not in self.NOT_A_ROUTE
        }
        assert unclassified == {}, (
            f"the resolver reads an input no route drives and no exclusion names: {unclassified}"
        )

    def test_every_route_input_is_read_by_the_resolver(self, route_driven_conditions):
        conditions = route_entry_conditions()
        unread = {
            condition: sorted(routes) for condition, routes in route_driven_conditions.items()
            if condition not in conditions
        }
        assert unread == {}, f"a route sets an input the resolver no longer reads: {unread}"

    def test_no_exclusion_is_stale_or_driven(self, route_driven_conditions):
        conditions = route_entry_conditions()
        stale = set(self.NOT_A_ROUTE) - set(conditions)
        assert stale == set(), (
            f"an exclusion names an input the resolver no longer reads: {stale}. A row for a method on a "
            f"local is keyed on the local's spelling, so a pure rename of that local reads as stale here; "
            f"rename the row to match: {_renamed_local_rows(stale, conditions)}"
        )
        driven = set(self.NOT_A_ROUTE) & set(route_driven_conditions)
        assert driven == set(), f"an exclusion names an input a route drives: {driven}"

    def test_only_pact_memory_init_sets_the_identity_store_work_reads(self):
        """The pin under `_AFTER_DETECTION`: of the attributes
        `PACTMemory.__init__` sets, only the cwd repository's memo, the
        last-operation statuses and the read-scope disclosure are set again
        by another method, and no memory script names `setattr`, `delattr`
        or their kin, called or held under another name, or touches an
        object's `__dict__`. So the detected identity a command's store work
        reads is the one `__init__` detected. An identity attribute set or
        deleted anywhere else in the memory scripts or the hooks, on any
        object, fails here too.

        NOT COVERED: a setter reached through `getattr`, `exec` or a name
        built at run time (`getattr(builtins, "set" + "attr")`), and an
        attribute set by code outside the memory scripts and the hooks."""
        import ast

        tree = ast.parse((SCRIPTS / "memory_api.py").read_text(encoding="utf-8"))
        memory = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "PACTMemory")

        def assigned(node):
            for sub in ast.walk(node):
                # `:=` takes a plain name only, so it sets no attribute.
                targets = (
                    sub.targets if isinstance(sub, (ast.Assign, ast.Delete))
                    else [sub.target] if isinstance(sub, (ast.AugAssign, ast.AnnAssign))
                    else [item.optional_vars for item in sub.items] if isinstance(sub, (ast.With, ast.AsyncWith))
                    else [sub.target] if isinstance(sub, (ast.For, ast.AsyncFor, ast.comprehension))
                    else []
                )
                for target in targets:
                    for part in ast.walk(target) if target is not None else ():
                        if isinstance(part, ast.Attribute):
                            yield part

        # Control: each statement that sets or deletes an attribute is read,
        # one per arm of `assigned`, and a read of one is not.
        for form in (
            "m.a = 1", "m.a = other = 1", "m.a, other = 1, 2", "m.a += 1", "m.a: int = 1", "del m.a",
            "with opened() as m.a:\n    pass", "for m.a in rows:\n    pass", "[0 for m.a in rows]",
            "async def f():\n    async with opened() as m.a:\n        pass",
            "async def f():\n    async for m.a in rows:\n        pass",
        ):
            assert [ast.unparse(part) for part in assigned(ast.parse(form))] == ["m.a"], form
        for form in ("other = m.a", "m.a", "use(m.a)", "if (other := m.a):\n    pass"):
            assert list(assigned(ast.parse(form))) == [], form

        methods = [item for item in memory.body if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))]
        init = next(item for item in methods if item.name == "__init__")
        identity = {part.attr for part in assigned(init)
                    if isinstance(part.value, ast.Name) and part.value.id == "self"}
        again = {part.attr for item in methods if item is not init for part in assigned(item)
                 if isinstance(part.value, ast.Name) and part.value.id == "self"}
        assert again & identity == {
            "_cwd_cache_dir", "_cwd_repo_id", "_cwd_repo_root",
            "_last_cascade_skipped", "_last_embedding_status", "_last_project_scope", "_last_sync_status",
            "_legacy_scope_state",
        }, again & identity
        identity -= again
        assert {"_project_id", "_project_identity_root", "_project_common_dir",
                "_detection_common_dirs", "_detection_listings"} <= identity, identity  # control

        def setters(module):
            # Any naming of setattr, delattr or their kin, called or not (a
            # name bound to one is named where it is bound), and any use of
            # an object's `__dict__` (`self.__dict__["_project_id"] = ...`,
            # `.update`), which no memory script needs to read either.
            kin = ("setattr", "delattr", "__setattr__", "__delattr__", "vars", "__dict__")
            return [ast.unparse(node) for node in ast.walk(module)
                    if (isinstance(node, ast.Name) and node.id in kin)
                    or (isinstance(node, ast.Attribute) and node.attr in kin)]

        assert sorted(setters(ast.parse("setattr(memory, '_project_id', x)\nobject.__setattr__(m, 'a', 1)\n"
                                        "m.__dict__.update(a=1)\nself.__dict__['_project_id'] = None\n"
                                        "vars(memory)['_project_id'] = None\n"
                                        "delattr(memory, '_project_id')\nobject.__delattr__(m, 'a')\n"
                                        "put = builtins.setattr\n"
                                        "d.update(a=1)\n"))) == sorted([
            "setattr", "object.__setattr__", "m.__dict__", "self.__dict__", "vars",
            "delattr", "object.__delattr__", "builtins.setattr",
        ])  # control: each form is found, a plain dict update is not
        # The memory scripts and every hook, which import memory_api too (the
        # backlog writer builds a PACTMemory).
        files = sorted(SCRIPTS.rglob("*.py")) + sorted(
            path for path in (PLUGIN_ROOT / "hooks").rglob("*.py") if "__pycache__" not in path.parts
        )
        assert PLUGIN_ROOT / "hooks" / "shared" / "backlog.py" in files  # control: the hooks are read
        found = [f"{path.name}: {call}" for path in files
                 for call in setters(tree if path == SCRIPTS / "memory_api.py" else ast.parse(path.read_text(encoding="utf-8")))]
        assert found == [], found
        elsewhere = []
        for path in files:
            module = tree if path == SCRIPTS / "memory_api.py" else ast.parse(path.read_text(encoding="utf-8"))
            skip = {id(part) for part in assigned(init)} if module is tree else set()
            elsewhere += [f"{path.name}:{part.lineno} {ast.unparse(part)}" for part in assigned(module)
                          if part.attr in identity and id(part) not in skip]
        assert elsewhere == [], elsewhere

    def test_no_git_question_takes_a_store_work_value(self, shared_store_work_taint):
        """The pin under the second half of `_AFTER_DETECTION`: no argument
        of a git command the memory CLI's command work runs (argv, cwd or
        env) is reached by a value a store-work condition reads, that is, by
        a call at a site of a condition the code shows running a statement
        on the store (`_store_reading_conditions`, whatever its reason
        says) or whose NOT_A_ROUTE reason carries `_AFTER_DETECTION` or
        `_AFTER_DETECTION_ASKS`, and the trace back
        from each argument (`_traced_sources`: locals, writes into
        containers, attributes, parameters, project functions' returns,
        module-level names) meets none of the places it lists as unfollowable;
        forms outside its lists are its NOT COVERED limits. The one flow
        allowed, and measured here, is `_AFTER_DETECTION_ASKS`': the
        disagreement a write refuses on is handed to
        `format_project_dir_disagreement`, whose kind check asks git two
        questions about the recorded project directory, `rev-parse
        --show-toplevel` and then `--git-common-dir`. Each call handing it
        over sits in a
        `PACTMemory` method other than `__init__`, so it runs after the
        identity is detected, and only `__init__` sets the identity
        (`test_only_pact_memory_init_sets_the_identity_store_work_reads`).
        Its limits are the NOT COVERED and ADVERSARIAL-ONLY lists in
        `_traced_sources`."""
        import ast

        questions, problems, allowed, graph = shared_store_work_taint
        assert problems == [], problems
        # Control: the allowed flow is the measured one, at each write path's
        # refusal, and each hands the value over from a PACTMemory method
        # other than __init__.
        assert {condition for condition, _site in allowed} == {("call", "env_record_project_dir_disagreement")}, allowed
        handing = _methods_holding(graph, [site for _condition, site in allowed])
        assert handing and all(name.startswith("PACTMemory.") and name != "PACTMemory.__init__"
                               for name in handing), handing
        # Control: the sources are read from the code. A function that runs
        # a statement on the store is one whatever its reason says, the two
        # the detection itself calls included, and every such condition's
        # sites were traced above.
        reading = _store_reading_conditions(graph, route_entry_conditions())
        assert {("call", "project_bucket_counts"), ("call", "placed_memory_split")} <= reading, sorted(reading)
        assert len(reading) >= 20, sorted(reading)
        # Control: the git commands are found, and the read scope's question
        # traces back to its call in `PACTMemory._legacy_gate_roots`, which
        # `_read_project_scopes` calls.
        assert len(questions) >= 10, len(questions)
        common = [(module, key, call) for module, key, call in questions
                  if key == ("memory_api", "main_repo_common_dir") and ast.unparse(call.func) == "subprocess.run"]
        assert len(common) == 1, common
        module, key, call = common[0]
        caller = next(node for (owner, name), node in graph.defs.items()
                      if (owner, name) == ("memory_api", "PACTMemory._legacy_gate_roots"))
        site = next(sub.lineno for sub in ast.walk(caller) if isinstance(sub, ast.Call)
                    and ast.unparse(sub.func) == "main_repo_common_dir")
        sources = {f"{owner}.py:{source.lineno}" for owner, source in _value_sources(graph, module, graph.defs[key], call.args[0])}
        assert f"memory_api.py:{site}" in sources, sorted(sources)

    def test_the_recorded_directory_allowance_names_its_conditions(self):
        """Pin for `_flow_allowed`: the allowance is keyed to the exact
        conditions of `_ASKS_ABOUT_RECORDED_DIRECTORY`, whose reasons, and
        only theirs, carry `_AFTER_DETECTION_ASKS`. A third condition given
        the same reason text is not allowed through the sink, and a listed
        condition is not allowed through any other def."""
        carrying = {condition for condition, reason in self.NOT_A_ROUTE.items()
                    if reason.endswith(_AFTER_DETECTION_ASKS)}
        assert carrying == set(_ASKS_ABOUT_RECORDED_DIRECTORY), carrying
        sink = ("pact_session", "format_project_dir_disagreement")
        for condition in carrying:
            assert _flow_allowed(self.NOT_A_ROUTE, condition, sink)
            assert not _flow_allowed(self.NOT_A_ROUTE, condition, ("shared.project_scope", "recorded_main_root"))
        third = ("call", "count_project_memories")
        forged = {**self.NOT_A_ROUTE, third: "counts the rows" + _AFTER_DETECTION_ASKS}
        assert not _flow_allowed(forged, third, sink)
        unsuffixed = {**self.NOT_A_ROUTE, ("call", "env_record_project_dir_disagreement"): "compares" + _AFTER_DETECTION}
        assert not _flow_allowed(unsuffixed, ("call", "env_record_project_dir_disagreement"), sink)

    def test_the_census_reads_the_declaration_routes(self, route_driven_conditions):
        """Control: the known declaration inputs are found on both sides."""
        conditions = route_entry_conditions()
        for known in (("env", "CLAUDE_PROJECT_DIR"), ("call", "get_project_dir_from_session_record")):
            assert known in conditions and known in route_driven_conditions, known

    def test_only_the_exact_main_guard_is_left_out_of_import_time_code(self):
        """Control for `_import_time_code`: a read inside a module-level `if
        __name__ == "__main__":` with no else branch is not import-time
        code; the same read under any other test that mentions `__name__`,
        or in the guard's else branch, is."""
        import ast

        def reads(source):
            code = _import_time_code(ast.parse(source))
            return any(
                isinstance(node, ast.Call) and ast.unparse(node.func) == "os.environ.get"
                for node in ast.walk(code)
            )

        read = 'os.environ.get("X")'
        assert not reads(f'import os\nif __name__ == "__main__":\n    {read}\n')
        assert reads(f'import os\nif __name__ == "__main__" or X:\n    {read}\n')
        assert reads(f'import os\nif "__main__" == __name__:\n    {read}\n')
        assert reads(f'import os\nif __name__ == "__main__":\n    pass\nelse:\n    {read}\n')
        assert reads(f'import os\nif __name__ == "__main__":\n    pass\n{read}\n')

    @pytest.mark.parametrize(
        "source",
        [
            'NAMES = sorted(["A"], key=lambda name: os.environ.get("X", name))\n',
            'DEFAULT = (lambda: os.environ.get("X"))()\n',
            'class Box:\n    root = (lambda: os.environ.get("X"))()\n',
            '@(lambda cls: os.environ.get("X") and cls)\nclass Box:\n    pass\n',
            'BIGGEST = max([1], key=lambda _: bool(os.environ.get("X")))\n',
            'def f(value=(lambda: os.environ.get("X"))()):\n    return value\n',
            'TABLE = {"k": lambda: os.environ.get("X")}\nTABLE["k"]()\n',
            'class Box:\n    def method(self, value=(lambda: os.environ.get("X"))()):\n        pass\n',
        ],
        ids=[
            "sorted key", "called at once", "class body", "decorator", "max key",
            "function default", "table entry called at import", "method default",
        ],
    )
    def test_a_lambda_body_is_import_time_code(self, source):
        """A lambda's body is kept in `_import_time_code`, wherever the lambda
        stands in code that runs on import: a key function, a lambda called
        at once, a class body, a decorator, a default value, or a table
        entry called at import. A lambda inside a function body is not, since
        the function's body is not run on import."""
        import ast

        def reads(text):
            code = _import_time_code(ast.parse("import os\n" + text))
            return any(
                isinstance(node, ast.Call) and ast.unparse(node.func) == "os.environ.get"
                for node in ast.walk(code)
            )

        assert reads(source)
        # Control: a lambda inside a function body.
        assert not reads('def f():\n    return (lambda: os.environ.get("X"))()\n')

    def test_the_graph_resolves_relative_imports_and_fails_closed(self, tmp_path, monkeypatch):
        """Control for `_DetectionGraph.load`: a relative import resolves
        against the importing module's package, and one that names a missing
        module or climbs above the package is recorded as unresolved, which
        `route_inputs` turns into a condition no exclusion names. A call
        through a relative name that reaches no function (a class, a package
        re-export the graph cannot follow) is unread too, and so is a method
        of a module-level compiled pattern."""
        import ast
        import sys

        package = tmp_path / "pkg"
        package.mkdir()
        (package / "__init__.py").write_text("from os.path import join as reexported\n")
        (package / "helper.py").write_text(
            "import os\nimport re\n\nPATTERN = re.compile('x')\n\n"
            "class Thing:\n    pass\n\n"
            "def read():\n    return os.environ.get('X')\n"
        )
        (package / "main.py").write_text(
            "from .helper import read, Thing, PATTERN\n"
            "from . import helper, reexported\n"
            "from .missing import gone\n"
            "from ...outside import far\n\n"
            "def entry():\n"
            "    read()\n"
            "    helper.read()\n"
            "    gone()\n"
            "    far()\n"
            "    Thing()\n"
            "    helper.Thing()\n"
            "    reexported('a', 'b')\n"
            "    PATTERN.sub('', 'y')\n"
        )
        monkeypatch.setattr(sys.modules[route_analyser.__name__], "_PROJECT_ROOTS", (tmp_path,))
        graph = _DetectionGraph()
        assert graph.load("pkg.main")
        assert graph.aliases["pkg.main"]["read"] == "pkg.helper.read"
        assert graph.aliases["pkg.main"]["helper"] == "pkg.helper"
        assert graph.unresolved["pkg.main"] == {"gone", "far"}
        entry = graph.defs[("pkg.main", "entry")]
        targets = {target for _node, target in graph.references(entry, "pkg.main")}
        assert targets == {("pkg.helper", "read")}
        unread = {
            call.lineno for call in ast.walk(entry)
            if isinstance(call, ast.Call) and graph.unread_call(call, "pkg.main")
        }
        # Thing(), helper.Thing(), reexported() and PATTERN.sub(): lines 11-14.
        assert unread == {11, 12, 13, 14}, unread

    def test_only_a_literal_table_and_a_direct_call_are_read(self, tmp_path, monkeypatch):
        """Control for what the census admits: a method on a module-level
        literal table, and a direct call to a project function. Every other
        use of a project object is reported: a table built from the
        environment or rebound or captured, a compiled pattern (a literal one
        included), any project class build (a dataclass, a plain class, a
        class with a method), a method on a local or a `self` attribute that
        holds a project object otherwise, and a method on what a project
        function made. A method the class defines, called on a local whose every
        binding builds that plain class, is followed into the class."""
        import ast
        import sys

        package = tmp_path / "pkg"
        package.mkdir()
        (package / "__init__.py").write_text("")
        (package / "m.py").write_text(
            "import os\n"
            "import re\n"
            "from dataclasses import dataclass, field\n"
            "TABLE = {'k': os.environ.get('X')}\n"
            "PATTERN = re.compile(os.environ.get('X', 'x'))\n"
            "CLEAN = {'k': 1}\n"
            "CLEAN_RE = re.compile('x', re.I)\n"
            "REBOUND = {'k': 1}\n"
            "try:\n"
            "    pass\n"
            "except Exception as REBOUND:\n"
            "    pass\n"
            "CAPTURED = {'k': 1}\n"
            "match 0:\n"
            "    case CAPTURED if False:\n"
            "        pass\n\n"
            "@dataclass\n"
            "class Box:\n"
            "    value: str = field(default_factory=lambda: os.environ.get('X', ''))\n\n"
            "class Plain:\n"
            "    pass\n\n"
            "class Reader:\n"
            "    def read(self):\n"
            "        return os.environ.get('X')\n\n"
            "class Holder:\n"
            "    def __init__(self):\n"
            "        self.reader = Reader()\n\n"
            "    def go(self):\n"
            "        return self.reader.read()\n\n"
            "def make():\n"
            "    return Reader()\n\n"
            "def entry():\n"
            "    TABLE.get('k')\n"
            "    PATTERN.match('x')\n"
            "    CLEAN.get('k')\n"
            "    CLEAN_RE.match('x')\n"
            "    REBOUND.get('k')\n"
            "    CAPTURED.get('k')\n"
            "    Box()\n"
            "    Plain()\n"
            "    reader = Reader()\n"
            "    reader.read()\n"
            "    made = make()\n"
            "    made.read()\n"
        )
        monkeypatch.setattr(sys.modules[route_analyser.__name__], "_PROJECT_ROOTS", (tmp_path,))
        graph = _DetectionGraph()
        assert graph.load("pkg.m")
        entry = graph.defs[("pkg.m", "entry")]
        unread = sorted(
            ast.unparse(call.func) for call in ast.walk(entry)
            if isinstance(call, ast.Call) and graph.unread_call(call, "pkg.m", entry)
        )
        assert unread == [
            "Box", "CAPTURED.get", "CLEAN_RE.match", "PATTERN.match", "Plain", "REBOUND.get",
            "Reader", "TABLE.get", "made.read",
        ], unread
        followed = {target for _node, target in graph.references(entry, "pkg.m")}
        assert followed == {("pkg.m", "make"), ("pkg.m", "Reader.read")}, followed
        go = graph.defs[("pkg.m", "Holder.go")]
        assert [ast.unparse(call.func) for call in ast.walk(go)
                if isinstance(call, ast.Call) and graph.unread_call(call, "pkg.m", go)] == ["self.reader.read"]
        assert {target for _node, target in graph.references(go, "pkg.m")} == set()

    def test_a_local_method_is_read_only_when_every_binding_form_is(self, tmp_path, monkeypatch):
        """Control for `_DetectionGraph._bindings` and `instance_method`: a
        method on a local bound in any form (an annotated `=`, `:=`, `with
        ... as`, a loop or comprehension element, an unpacked part, `+=`,
        `except ... as`, a `match` capture, a nested `def`'s result) to what a
        project function made is reported, as is one on a name with no
        binding at all, one on any `self` attribute, and every build of a
        project class; the same forms over standard-library values, a
        parameter and an import are not, and neither is a method on a local
        whose one binding builds the plain class that defines it, which
        `instance_target` follows into the class."""
        import ast
        import sys

        package = tmp_path / "pkg"
        package.mkdir()
        (package / "__init__.py").write_text("")
        (package / "forms.py").write_text(
            "import os\n\n"
            "class Reader:\n"
            "    def read(self):\n"
            "        return os.environ.get('X')\n\n"
            "class ProjectError(Exception):\n"
            "    def read(self):\n"
            "        return os.environ.get('X')\n\n"
            "def make():\n"
            "    return Reader()\n\n"
            "def makes():\n"
            "    return [Reader()]\n\n"
            "def annotated():\n"
            "    reader: object = make()\n"
            "    reader.read()\n\n"
            "def walrus():\n"
            "    if (reader := make()):\n"
            "        reader.read()\n\n"
            "def with_as():\n"
            "    with make() as reader:\n"
            "        reader.read()\n\n"
            "def loop():\n"
            "    for reader in makes():\n"
            "        reader.read()\n\n"
            "def comprehension():\n"
            "    return [reader.read() for reader in makes()]\n\n"
            "def unpacked():\n"
            "    reader, _count = make(), 0\n"
            "    reader.read()\n\n"
            "def starred():\n"
            "    reader, *_rest = makes()\n"
            "    reader.read()\n\n"
            "def augmented():\n"
            "    reader = 0\n"
            "    reader += make()\n"
            "    reader.read()\n\n"
            "def except_as():\n"
            "    try:\n"
            "        pass\n"
            "    except ProjectError as reader:\n"
            "        reader.read()\n\n"
            "def match_capture():\n"
            "    match make():\n"
            "        case reader:\n"
            "            reader.read()\n\n"
            "def nested_def():\n"
            "    def helper():\n"
            "        return Reader()\n"
            "    reader = helper()\n"
            "    reader.read()\n\n"
            "def unbound():\n"
            "    nowhere.read()\n\n"
            "class WithHolder:\n"
            "    def __init__(self):\n"
            "        self.reader = Reader()\n\n"
            "    def reset(self):\n"
            "        with make() as self.reader:\n"
            "            pass\n\n"
            "    def go(self):\n"
            "        return self.reader.read()\n\n"
            "class PairHolder:\n"
            "    def __init__(self):\n"
            "        self.reader = Reader()\n\n"
            "    def reset(self):\n"
            "        self.reader, self.count = make(), 0\n\n"
            "    def go(self):\n"
            "        return self.reader.read()\n\n"
            "class AnnotatedHolder:\n"
            "    def __init__(self):\n"
            "        self.reader: Reader = Reader()\n\n"
            "    def go(self):\n"
            "        return self.reader.read()\n\n"
            "def controls(text: str, path):\n"
            "    name: str = text.strip()\n"
            "    name.upper()\n"
            "    if (size := len(text)):\n"
            "        size.bit_length()\n"
            "    with open(path) as handle:\n"
            "        handle.read()\n"
            "    for line in text.splitlines():\n"
            "        line.strip()\n"
            "    [part.strip() for part in text.split()]\n"
            "    first, second = text, path\n"
            "    first.lower()\n"
            "    total = 0\n"
            "    total += 1\n"
            "    total.bit_length()\n"
            "    try:\n"
            "        pass\n"
            "    except OSError as error:\n"
            "        error.with_traceback(None)\n"
            "    match text:\n"
            "        case captured:\n"
            "            captured.upper()\n"
            "    import json\n"
            "    json.dumps(1)\n"
            "    path.exists()\n"
            "    reader: Reader = Reader()\n"
            "    reader.read()\n"
        )
        monkeypatch.setattr(sys.modules[route_analyser.__name__], "_PROJECT_ROOTS", (tmp_path,))
        graph = _DetectionGraph()
        assert graph.load("pkg.forms")
        reported = {}
        for (owner, qualified), node in graph.defs.items():
            if owner != "pkg.forms":
                continue
            unread = sorted(
                ast.unparse(call.func) for call in ast.walk(node)
                if isinstance(call, ast.Call) and graph.unread_call(call, "pkg.forms", node)
            )
            if unread:
                reported[qualified] = unread
        forms = [
            "annotated", "walrus", "with_as", "loop", "comprehension", "unpacked", "starred",
            "augmented", "except_as", "match_capture", "nested_def",
        ]
        builds = ["make", "makes", "WithHolder.__init__", "PairHolder.__init__", "AnnotatedHolder.__init__"]
        assert reported == {
            **{name: ["reader.read"] for name in forms if name != "nested_def"},
            "nested_def": ["Reader", "reader.read"],
            **{name: ["Reader"] for name in builds},
            "unbound": ["nowhere.read"],
            **{f"{holder}.go": ["self.reader.read"] for holder in ("WithHolder", "PairHolder", "AnnotatedHolder")},
            "controls": ["Reader"],
        }, reported
        followed = {
            qualified for (owner, qualified), node in graph.defs.items() if owner == "pkg.forms"
            and ("pkg.forms", "Reader.read") in {target for _node, target in graph.references(node, "pkg.forms")}
        }
        assert followed == {"controls"}, followed

    def test_a_module_object_is_data_only_when_every_binding_is(self, tmp_path, monkeypatch):
        """Control for `_is_data`: a module-level name is a data object only
        when every binding of it (`_module_bindings`) is a literal, whichever
        binding comes last; a compiled pattern is not one."""
        import sys

        package = tmp_path / "pkg"
        package.mkdir()
        (package / "__init__.py").write_text("")
        (package / "binds.py").write_text(
            "import re\n"
            "ONE = {'k': 1}\n"
            "PATTERN = re.compile('x')\n"
            "TWICE = dict(a=1)\n"
            "TWICE = {'k': 1}\n"
            "AUG = {'k': 1}\n"
            "AUG |= {'j': 2}\n"
            "GLOBAL = {'k': 1}\n\n"
            "def rebind():\n"
            "    global GLOBAL\n"
            "    GLOBAL = dict()\n\n"
            "if ONE:\n"
            "    NESTED = {'k': 1}\n"
            "else:\n"
            "    NESTED = dict()\n"
            "STORED = {'k': 1}\n"
            "STORED['j'] = len\n"
            "LOOPED = {}\n"
            "for LOOPED in ():\n"
            "    pass\n"
            "PAIR, OTHER = {}, {}\n"
        )
        monkeypatch.setattr(sys.modules[route_analyser.__name__], "_PROJECT_ROOTS", (tmp_path,))
        graph = _DetectionGraph()
        assert graph.load("pkg.binds")
        names = ["ONE", "PATTERN", "TWICE", "AUG", "GLOBAL", "NESTED", "STORED", "LOOPED", "PAIR"]
        assert {name: graph._is_data("pkg.binds", name) for name in names} == {
            "ONE": True, "PATTERN": False, "TWICE": False, "AUG": False, "GLOBAL": False,
            "NESTED": False, "STORED": False, "LOOPED": False, "PAIR": False,
        }

    def test_every_environment_occurrence_is_read_or_reported(self, tmp_path, monkeypatch):
        """Control for `_env_reads`: each occurrence of the environment in
        the fixture is read as its constant key, accepted as an alias
        binding or an identity test, or reported, through a module alias set
        at module level or under `global` in another function; a same-named
        local, a string mentioning the anchor and a parameter key are not
        reports."""
        import ast
        import sys

        package = tmp_path / "pkg"
        package.mkdir()
        (package / "__init__.py").write_text("")
        (package / "envmod.py").write_text(
            "import os\n"
            "import string\n"
            "from os import environ as E\n"
            "_ENV = os.environ\n\n"
            "def setup():\n    global _G\n    _G = os.environ\n\n"
            "def f(env=None, key='K'):\n"
            "    env = os.environ if env is None else env\n"
            "    os.environ.get('A')\n"
            "    os.environb.get(b'B')\n"
            "    E['C']\n"
            "    'D' in os.environ\n"
            "    os.getenv('G')\n"
            "    os.getenvb(b'H')\n"
            "    os.path.expandvars('$I/${J}')\n"
            "    env.get('SECOND')\n"
            "    _ENV.pop('L', None)\n"
            "    _G.get('M')\n"
            "    os.environ.get(key)\n"
            "    dict(os.environ)\n"
            "    string.Template('$X').substitute(os.environ)\n"
            "    {**os.environ}\n"
            "    os.path.expandvars(key)\n"
            "    environ = {}\n"
            "    environ.get('Z')\n"
            "    'os.environ.get(Q) is text'\n"
        )
        monkeypatch.setattr(sys.modules[route_analyser.__name__], "_PROJECT_ROOTS", (tmp_path,))
        graph = _DetectionGraph()
        assert graph.load("pkg.envmod")
        yields = list(_env_reads(graph.defs[("pkg.envmod", "f")], "pkg.envmod", "f", graph))
        read = sorted(key.value for key, _shown in yields if isinstance(key, ast.Constant))
        assert read == ["A", "B", "C", "D", "G", "H", "I", "J", "L", "M", "SECOND"], read
        assert [key.id for key, _shown in yields if isinstance(key, ast.Name)] == ["key"]
        reported = sorted(shown for key, shown in yields if key is None)
        assert reported == sorted([
            "dict(os.environ)",
            "string.Template('$X').substitute(os.environ)",
            "{**os.environ}",
            "os.path.expandvars(key)",
        ]), reported


def test_a_static_methods_first_parameter_holds_the_first_argument(tmp_path, monkeypatch):
    """A `@staticmethod` binds nothing, so its first parameter takes the first
    argument of `C.s(x)`; a method's and a classmethod's first parameter is
    the object, and their next takes the first argument, except a plain
    method called on its class (`C.m(obj, v)`), which is handed the object."""
    import ast
    import sys

    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "m.py").write_text(
        "class C:\n"
        "    @staticmethod\n    def s(start, other=None):\n        return start\n\n"
        "    def m(self, a):\n        return a\n\n"
        "    @classmethod\n    def c(cls, a):\n        return a\n\n\n"
        "def caller(x, y, z, w, obj, v):\n"
        "    C.s(x, other=w)\n    C().m(y)\n    C.c(z)\n    C.m(obj, v)\n"
    )
    monkeypatch.setattr(sys.modules[route_analyser.__name__], "_PROJECT_ROOTS", (tmp_path,))
    graph = _DetectionGraph()
    assert graph.load("pkg.m")

    def held(method, parameter):
        node = graph.defs[("pkg.m", method)]
        return sorted(
            value.id for _module, _caller, value in _arguments_for(graph, "pkg.m", node, parameter, [])
            if isinstance(value, ast.Name)
        )

    assert held("C.s", "start") == ["x"]
    assert held("C.s", "other") == ["w"]
    assert held("C.m", "a") == ["v", "y"]
    assert held("C.c", "a") == ["z"]
    assert held("C.m", "self") == [] and held("C.c", "cls") == []


def _single_module_inputs(tmp_path, monkeypatch, source):
    """`route_inputs()` for a project of one module, `pkg.m` holding
    `source`, entered at `pkg.m.caller`, with no pass setups or openings."""
    import sys

    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "m.py").write_text(source)
    module = sys.modules[route_analyser.__name__]
    monkeypatch.setattr(module, "_PROJECT_ROOTS", (tmp_path,))
    monkeypatch.setattr(module, "DETECTION_MODULES", ("pkg.m",))
    monkeypatch.setattr(module, "DETECTION_ENTRY", ("pkg.m", "caller"))
    monkeypatch.setattr(module, "PASS_SETUPS", ())

    def no_openings(graph):
        graph.opening_classes, graph.opening_locals = {}, {}
        return {}

    monkeypatch.setattr(module, "_pass_openings", no_openings)
    return route_inputs()


def test_route_inputs_reads_both_key_parameters_and_a_self_call(tmp_path, monkeypatch):
    """End to end through `route_inputs`: from an entry that calls a
    two-key reader and a method on `self`, every key is a condition."""
    inputs = _single_module_inputs(tmp_path, monkeypatch, (
        "import os\n\n\n"
        "def two(a, b):\n    return os.environ.get(a), os.environ.get(b)\n\n\n"
        "class C:\n"
        "    def m(self, first, key):\n        return os.environ.get(key)\n\n"
        "    def run(self):\n        return self.m('NOT_A_KEY', 'M')\n\n\n"
        "def caller():\n    C().run()\n    return two('A', 'B')\n"
    ))
    envs = sorted(condition[1] for condition in inputs if condition[0] == "env")
    assert envs == ["A", "B", "M"], envs


def _env_conditions(tmp_path, monkeypatch, source):
    """The env conditions `route_inputs` finds from `pkg.m.caller` in `source`."""
    return sorted(
        condition[1] for condition in _single_module_inputs(tmp_path, monkeypatch, source)
        if condition[0] == "env"
    )


def test_a_rebound_key_parameter_is_reported_not_read_from_the_caller(tmp_path, monkeypatch):
    """A key parameter the reader rebinds before the read holds no caller's
    argument there, so the read is reported, not taken as the caller's key.
    RED WHEN the caller's argument is read through the rebinding."""
    envs = _env_conditions(tmp_path, monkeypatch, (
        "import os\n\n\n"
        "def r(key):\n    key = 'PACT_OTHER'\n    return os.environ.get(key)\n\n\n"
        "def caller():\n    return r('PACT_A')\n"
    ))
    assert "PACT_A" not in envs and any(env.startswith("<pkg.m.r") for env in envs), envs


def test_a_key_passed_by_keyword_is_the_one_read(tmp_path, monkeypatch):
    """A key parameter passed by name, keyword-only or not, is read from the
    keyword, not from the positional argument at its index. RED WHEN the
    keyword is ignored."""
    envs = _env_conditions(tmp_path, monkeypatch, (
        "import os\n\n\n"
        "def reader(first, *rest, key):\n    return os.environ.get(key)\n\n\n"
        "def named(a, b):\n    return os.environ.get(b)\n\n\n"
        "def caller():\n    named('x', b='PACT_B')\n    return reader('x', 'PACT_WRONG', key='PACT_REAL')\n"
    ))
    assert envs == ["PACT_B", "PACT_REAL"], envs


@pytest.mark.parametrize("call, envs", [
    ("reader(*extra, 'PACT_AFTER')", ["<pkg.m.reader: argument at pkg.m.py:9>"]),
    ("reader('x', *extra)", ["<pkg.m.reader: argument at pkg.m.py:9>"]),
    ("reader('x', 'PACT_REAL', *extra)", ["PACT_REAL"]),
], ids=["a starred argument before the key", "a starred argument at the key", "control: a starred argument after it"])
def test_a_key_behind_a_starred_argument_is_reported_not_read(tmp_path, monkeypatch, call, envs):
    """A starred argument fills an unknown number of parameters, so the
    argument at a later index is not the key parameter's: the call is
    reported, not read. RED WHEN the argument at the index is taken as the
    key whatever precedes it."""
    assert _env_conditions(tmp_path, monkeypatch, (
        "import os\n\n\n"
        "def reader(first, key, *rest):\n    return os.environ.get(key)\n\n\n"
        f"def caller(extra):\n    return {call}\n"
    )) == envs


@pytest.mark.parametrize("inner, envs", [
    ("    def inner(key):\n        return os.environ.get(key)\n    return inner('PACT_INNER')\n", False),
    ("    inner = lambda key: os.environ.get(key)\n    return inner('PACT_INNER')\n", False),
    ("    def inner():\n        return os.environ.get(key)\n    return inner()\n", True),
], ids=["a nested def takes the name", "a nested lambda takes the name", "control: a nested def reads the outer one"])
def test_a_nested_function_s_own_parameter_is_not_the_outer_one(tmp_path, monkeypatch, inner, envs):
    """A read of a name a nested def or lambda takes as its own parameter
    holds what that nested function is called with, not the outer
    function's argument, so the outer caller's key is not read for it and
    the read is reported. RED WHEN the nested parameter is read as the
    outer one."""
    found = _env_conditions(tmp_path, monkeypatch, (
        "import os\n\n\ndef r(key):\n" + inner + "\n\ndef caller():\n    return r('PACT_A')\n"
    ))
    assert (found == ["PACT_A"]) is envs, found
    assert envs or ("PACT_A" not in found and any(env.startswith("<pkg.m.r") for env in found)), found


def test_route_inputs_reads_home_through_a_path_s_expanduser(tmp_path, monkeypatch):
    """`Path(x).expanduser()` reads HOME as `os.path.expanduser` does, so an
    entry that calls only it has the home condition."""
    inputs = _single_module_inputs(tmp_path, monkeypatch, (
        "from pathlib import Path\n\n\n"
        "def caller(spelled):\n    return Path(spelled).expanduser()\n"
    ))
    assert ("home",) in inputs


def test_the_recording_monkeypatch_records_each_input_it_changes(monkeypatch):
    """`_RecordingMonkeyPatch` records an environment variable a route
    deletes (`delenv` deletes through `delitem`) or sets or deletes on
    `os.environ` as an item, and an attribute it deletes, as it records
    `setenv`, `setattr` and `chdir`; each change is undone."""
    import os

    from scripts import memory_api

    # Each of the six has a state before the patch that undoing must bring back.
    monkeypatch.setenv("PACT_TEST_RECORDED_ABSENT", "before")
    monkeypatch.setenv("PACT_TEST_RECORDED_DELETED", "before")
    monkeypatch.delenv("PACT_TEST_RECORDED_ITEM", raising=False)
    before = (memory_api.resolve_db_path, memory_api.PACTMemory.list, memory_api.is_canonical)
    patch = _RecordingMonkeyPatch()
    try:
        patch.delenv("PACT_TEST_RECORDED_ABSENT", raising=False)
        patch.setitem(os.environ, "PACT_TEST_RECORDED_ITEM", "1")
        patch.delitem(os.environ, "PACT_TEST_RECORDED_DELETED", raising=False)
        patch.delattr(memory_api, "resolve_db_path")
        patch.setattr(memory_api.PACTMemory, "list", lambda self: [])
        patch.setattr("scripts.memory_api.is_canonical", lambda value: True)
        patch.setattr(memory_api.PACTMemory, name="search", value=lambda self: [])  # both by keyword
        patch.setattr(memory_api.PACTMemory, "save", value=lambda self: None)
        assert patch.driven == {
            ("env", "PACT_TEST_RECORDED_ABSENT"), ("env", "PACT_TEST_RECORDED_ITEM"),
            ("env", "PACT_TEST_RECORDED_DELETED"), ("call", "resolve_db_path"), ("call", "list"),
            ("call", "is_canonical"), ("call", "search"), ("call", "save"),
        }, patch.driven
        # Control: all six changes were live.
        assert "PACT_TEST_RECORDED_ABSENT" not in os.environ and "PACT_TEST_RECORDED_DELETED" not in os.environ
        assert os.environ["PACT_TEST_RECORDED_ITEM"] == "1" and not hasattr(memory_api, "resolve_db_path")
        assert memory_api.PACTMemory.list is not before[1] and memory_api.is_canonical is not before[2]
    finally:
        patch.undo()
    assert os.environ["PACT_TEST_RECORDED_ABSENT"] == "before"
    assert os.environ["PACT_TEST_RECORDED_DELETED"] == "before"
    assert "PACT_TEST_RECORDED_ITEM" not in os.environ
    assert (memory_api.resolve_db_path, memory_api.PACTMemory.list, memory_api.is_canonical) == before


def test_a_patch_of_an_unrelated_object_drives_nothing():
    """A route that patches an attribute of an object no project module
    defines (a namespace, a standard-library module) is not recorded as
    driving the project function of the same name. RED WHEN a patch is
    recorded by its attribute name alone."""
    import os
    import types

    holder = types.SimpleNamespace(resolve_db_path=1, is_canonical=1)
    patch = _RecordingMonkeyPatch()
    try:
        patch.setattr(holder, "resolve_db_path", 2)
        patch.delattr(holder, "is_canonical")
        patch.setattr(os, "getcwd", os.getcwd)
        patch.setattr("os.path.realpath", os.path.realpath)
        assert patch.driven == set(), patch.driven
    finally:
        patch.undo()
    assert (holder.resolve_db_path, holder.is_canonical) == (1, 1)


def test_an_attribute_s_values_are_cached_under_their_own_key(tmp_path, monkeypatch):
    """`_field_values` caches its answer under (attribute, graph size): a
    second ask is served the same list. RED WHEN the method loop's variable
    takes over the cache key, so the answer is filed under a method's key
    and every ask recomputes it."""
    import sys

    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "m.py").write_text(
        "class Store:\n    def __init__(self):\n        self.root = 'here'\n\n"
        "    def root_of(self):\n        return self.root\n\n"
        "class Other:\n    def root(self):\n        return 'x'\n"
    )
    monkeypatch.setattr(sys.modules[route_analyser.__name__], "_PROJECT_ROOTS", (tmp_path,))
    graph = _DetectionGraph()
    assert graph.load("pkg.m")
    first = _field_values(graph, "root")
    assert first, first  # control: the attribute has values, and a method of its name
    assert _field_values(graph, "root") is first


def test_a_held_value_proof_does_not_reuse_a_freed_node(tmp_path, monkeypatch):
    """`_holds` remembers what it has proved by node identity. The name
    node it builds for `module.NAME` must stay alive for the proof, or the
    next one built can take its address and read as already proved: then
    `m2.GOOD + m2.BAD` would hold because `m2.GOOD` does."""
    import ast
    import sys

    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "m2.py").write_text(
        "class Box:\n    pass\n\n\ndef make():\n    return Box()\n\n\nGOOD = 'x'\nBAD = make()\n"
    )
    (package / "m.py").write_text(
        "from pkg import m2\n\n\ndef good():\n    return m2.GOOD\n\n\n"
        "def bad():\n    return m2.BAD\n\n\ndef both():\n    return m2.GOOD + m2.BAD\n"
    )
    monkeypatch.setattr(sys.modules[route_analyser.__name__], "_PROJECT_ROOTS", (tmp_path,))
    graph = _DetectionGraph()
    assert graph.load("pkg.m") and graph.load("pkg.m2")

    def holds(name):
        function = graph.defs[("pkg.m", name)]
        returned = next(node.value for node in ast.walk(function) if isinstance(node, ast.Return))
        return _holds(graph, "pkg.m", function, returned, 0, True, set())

    assert (holds("good"), holds("bad")) == (True, False)  # control
    assert holds("both") is False
    # Whether a freed node's address is reused is up to the allocator, so
    # pin the cause instead: every proof of `m2.GOOD` is handed one node,
    # kept alive, so no later node can share its address. The spy keeps a
    # reference to each node it sees, so two distinct nodes stay distinct.
    module = sys.modules[route_analyser.__name__]
    real = module._holds
    handed = []

    def spy(graph, where, scope, value, *rest):
        if isinstance(value, ast.Name) and value.id == "GOOD" and where == "pkg.m2":
            handed.append(value)
        return real(graph, where, scope, value, *rest)

    monkeypatch.setattr(module, "_holds", spy)
    for _ in range(3):
        holds("good")
    assert len(handed) >= 3 and len({id(node) for node in handed}) == 1, handed


@pytest.mark.parametrize("later", [
    "class B:\n    def set(self):\n        self.name = 'b'\n",
    "class B:\n    name: str = 'b'\n",
], ids=["a-def-that-writes-it", "a-field-default-and-no-def"])
def test_a_field_answer_is_read_again_once_more_modules_load(tmp_path, monkeypatch, later):
    """`_field_values` caches what an attribute can hold; a module loaded
    after the first answer can add a value of it, with a def or with none,
    so the answer is read again rather than served short."""
    import sys

    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "m.py").write_text("class A:\n    def set(self):\n        self.name = 'a'\n")
    (package / "m2.py").write_text(later)
    monkeypatch.setattr(sys.modules[route_analyser.__name__], "_PROJECT_ROOTS", (tmp_path,))
    graph = _DetectionGraph()
    assert graph.load("pkg.m")

    def held():
        return sorted(value.value for _module, _scope, value in _field_values(graph, "name"))

    assert held() == ["a"]  # control: one writer loaded
    assert graph.load("pkg.m2")
    assert held() == ["a", "b"]


def test_a_parameter_is_typed_by_callers_a_load_during_indexing_adds(tmp_path, monkeypatch):
    """`parameter_class` indexes the callers of every loaded def; resolving
    a call while indexing can load another module, whose calls are callers
    too, so the index is rebuilt until no load adds a def, and the answer
    does not depend on which module was loaded first."""
    import sys

    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "m.py").write_text(
        "from pkg import m2\n\n\ndef f(p):\n    return p\n\n\ndef g():\n    return m2.h()\n"
    )
    (package / "m2.py").write_text(
        "from pkg import m\n\n\nclass B:\n    pass\n\n\ndef h():\n    return m.f(B())\n"
    )
    monkeypatch.setattr(sys.modules[route_analyser.__name__], "_PROJECT_ROOTS", (tmp_path,))
    answers = []
    for first in ("pkg.m2", "pkg.m"):
        graph = _DetectionGraph()
        assert graph.load(first) and graph.load("pkg.m")
        answers.append(graph.parameter_class(graph.defs[("pkg.m", "f")], "p"))
    assert answers[0] is not None, answers  # control: the caller types it
    assert answers[0] == answers[1], answers


@pytest.mark.parametrize("annotation", ["ClassVar[int]", "ClassVar", "typing.ClassVar[int]", "'ClassVar[int]'"])
def test_a_class_var_takes_no_field_slot(tmp_path, monkeypatch, annotation):
    """A dataclass `ClassVar` declared before a field is a class attribute,
    so the field's slot in the generated `__init__` is still the first:
    `D(v)` fills `root` with `v`."""
    import sys

    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "m.py").write_text(
        "import typing\nfrom dataclasses import dataclass\nfrom typing import ClassVar\n\n\n"
        f"@dataclass\nclass D:\n    k: {annotation} = 0\n    root: str = ''\n\n\n"
        "def build(v):\n    return D(v)\n"
    )
    monkeypatch.setattr(sys.modules[route_analyser.__name__], "_PROJECT_ROOTS", (tmp_path,))
    graph = _DetectionGraph()
    assert graph.load("pkg.m")
    held = _field_values(graph, "root")
    assert held is not None
    assert "v" in {getattr(value, "id", None) for _module, _scope, value in held}, held


@pytest.mark.parametrize("annotation, stdlib", [
    ("str", True), ("Optional[Path]", True), ("re.Match", True), ("re.Match[str]", True),
    ("'re.Match'", True), ("Optional['str']", True), ("str | None", True), ("Dict[str, List[int]]", True),
    ("Optional['PACTMemory']", False), ("'Optional[PACTMemory]'", False), ("PACTMemory", False),
    ("os.PathLike", False), ("Optional[Callable]", False),
])
def test_a_standard_library_annotation_is_read_at_every_depth(annotation, stdlib):
    """`_stdlib_annotation` judges a dotted name whole and reads a string
    annotation at any depth, so `re.Match` is standard library and
    `Optional['PACTMemory']` is not."""
    import ast

    assert _DetectionGraph()._stdlib_annotation(ast.parse(annotation, mode="eval").body) is stdlib


def test_a_self_method_names_no_other_class_s_method(tmp_path, monkeypatch):
    """`refers_to` cannot see the class a `self.m()` call sits in, so with
    two classes defining `m` it names neither, instead of the first one
    (callers then read every method of that name); with one class defining
    `m` it names that method."""
    import ast
    import sys

    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "m.py").write_text(
        "from subprocess import run\n\n\ndef read_row():\n    return 'row'\n\n\n"
        "class A:\n    def m(self):\n        return 'x'\n\n\n"
        "class B:\n    def m(self):\n        return read_row()\n\n    def ask(self):\n        return self.m()\n\n\n"
        "class C:\n    def only(self):\n        return 'c'\n\n    def ask(self):\n        return self.only()\n"
    )
    monkeypatch.setattr(sys.modules[route_analyser.__name__], "_PROJECT_ROOTS", (tmp_path,))
    graph = _DetectionGraph()
    assert graph.load("pkg.m")

    def named(method):
        call = next(node for node in ast.walk(graph.defs[("pkg.m", method)]) if isinstance(node, ast.Call))
        return graph.refers_to(call.func, "pkg.m")

    assert named("C.ask") == ("pkg.m", "C.only")  # control: one class defines it
    assert named("B.ask") is None


def test_a_rebound_parameter_is_proved_only_by_every_binding(tmp_path, monkeypatch):
    """A parameter annotated with a standard-library type is a
    standard-library value only while nothing rebinds it: `p = Box()`
    makes it a project object too."""
    import ast
    import sys

    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "m.py").write_text(
        "class Box:\n    pass\n\n\n"
        "def kept(p: str):\n    return p\n\n\n"
        "def rebound(p: str):\n    p = Box()\n    return p\n\n\n"
        "def rebound_to_text(p: str):\n    p = p.strip()\n    return p\n"
    )
    monkeypatch.setattr(sys.modules[route_analyser.__name__], "_PROJECT_ROOTS", (tmp_path,))
    graph = _DetectionGraph()
    assert graph.load("pkg.m")

    def proved(name):
        function = graph.defs[("pkg.m", name)]
        returned = next(node.value for node in ast.walk(function) if isinstance(node, ast.Return))
        return graph._foreign_value(returned, "pkg.m", function, frozenset())

    assert proved("kept") is True  # control: the annotation proves it
    assert proved("rebound_to_text") is True  # control: a rebinding that stays text
    assert proved("rebound") is False


@pytest.mark.parametrize("write", [
    "def register():\n    _TABLE['b'] = reads\n",
    "def register():\n    _TABLE.update(b=reads)\n",
    "def register():\n    _TABLE.setdefault('b', reads)\n",
    "def register():\n    global _TABLE\n    _TABLE |= {'b': reads}\n",
    "_TABLE |= {'b': reads}\n",
    "_TABLE['b'] = reads\n",
])
def test_a_table_written_after_its_display_is_listed_unresolved(tmp_path, monkeypatch, write):
    """A table of functions that code writes into after its display can hold
    a function the display does not name, so a call through a lookup in it
    is listed unresolved rather than read as the display's functions."""
    source = (
        "def safe():\n    return 'x'\n\ndef reads():\n    return read_row()\n\n_TABLE = {'a': safe}\n\n"
        + write + "\ndef ask(k):\n    handler = _TABLE[k]\n    return run(['git', '-C', handler()])\n"
    )
    sources, unresolved = _traced_rows(tmp_path, monkeypatch, source)
    assert unresolved, (sources, unresolved)


def test_a_table_nothing_writes_after_its_display_is_read_as_displayed(tmp_path, monkeypatch):
    """Control for the arm above: with no write after the display, a lookup
    in the table is read as the display's functions, not listed unresolved."""
    source = (
        "def safe():\n    return 'x'\n\n_TABLE = {'a': safe}\n\n"
        "def ask(k):\n    handler = _TABLE[k]\n    return run(['git', '-C', handler()])\n"
    )
    sources, unresolved = _traced_rows(tmp_path, monkeypatch, source)
    assert not unresolved, (sources, unresolved)


def test_a_key_parameter_with_no_call_site_is_reported(tmp_path, monkeypatch):
    """A function reading the environment through a parameter, reached only
    as a value handed to `functools.partial`, has no call site the scan can
    read the key from, so the read is reported rather than dropped."""
    inputs = _single_module_inputs(tmp_path, monkeypatch, (
        "import functools\nimport os\n\n\n"
        "def reader(key):\n    return os.environ.get(key)\n\n\n"
        "def caller():\n    return functools.partial(reader, 'HIDDEN')()\n"
    ))
    envs = sorted(condition[1] for condition in inputs if condition[0] == "env")
    assert envs == ["<pkg.m.reader: a key parameter no call site passes>"], envs


def test_a_walrus_in_a_function_is_no_module_binding():
    """`_module_bindings` records a walrus at module level, a comprehension's
    included, and not one inside a function, lambda or class body, which
    binds in that scope."""
    import ast

    found = _module_bindings(ast.parse(
        "top = [(seen := 1)]\n\ndef f():\n    if (inner := 2):\n        pass\n\n"
        "g = lambda: (late := 3)\n\nclass C:\n    if (attr := 4):\n        pass\n"
    ))
    assert "seen" in found  # control: a module-level walrus binds
    assert not {"inner", "late", "attr"} & set(found), found


def test_a_relative_import_in_a_function_is_read_as_the_loader_reads_it():
    """`_imported_callable` reads a relative import against the importing
    module's package, by the rule `load` uses (`_relative_base`): a
    package's `__init__` (named by the package) is the package itself, an
    import that lands on the top names a top-level module, which is where a
    memory script named by its file stem finds its siblings, and one that
    climbs past the top names nothing it can follow. RED WHEN a plain
    module's import is read against the module's own name, an `__init__`'s
    one level above its package, or a script's `from .sibling import f` is
    refused."""
    import ast
    from pathlib import Path

    class Graph:
        def _path(self, module):
            return Path("/any/pkg/__init__.py" if module == "pkg" else "/any/m.py")

        def follow(self, name):
            return ("pkg", name)

    function = ast.parse(
        "def f():\n    from .. import helper\n    from . import local\n"
        "    from ... import far\n    from .sibling import fn\n"
    ).body[0]
    # control: an import inside the package is followed
    assert _imported_callable(Graph(), "pkg.m", function, "local") == [("pkg.m", function, ("pkg", "pkg.local"))]
    # one level above the package is the top: a top-level module, as `load` reads it
    assert _imported_callable(Graph(), "pkg.m", function, "helper") == [("pkg.m", function, ("pkg", "helper"))]
    assert _imported_callable(Graph(), "pkg.m", function, "far") is None
    # the package's `__init__`: `.` is the package, `..` is the top
    assert _imported_callable(Graph(), "pkg", function, "local") == [("pkg", function, ("pkg", "pkg.local"))]
    assert _imported_callable(Graph(), "pkg", function, "helper") == [("pkg", function, ("pkg", "helper"))]
    # a module named by its stem: its siblings are top-level modules
    assert _imported_callable(Graph(), "m", function, "fn") == [("m", function, ("pkg", "sibling.fn"))]
    assert _imported_callable(Graph(), "m", function, "local") == [("m", function, ("pkg", "local"))]
    assert _imported_callable(Graph(), "m", function, "helper") is None


def test_the_loader_and_the_function_reader_read_one_relative_import_alike(tmp_path, monkeypatch):
    """A real project of a package and a module named by its stem: a
    function-level relative import names the def that the same import at
    module level names. RED WHEN the two readers take different bounds, or
    a module imported from the top is read as a name from outside the
    project."""
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("")
    (tmp_path / "pkg" / "side.py").write_text("def fn():\n    return 1\n")
    (tmp_path / "side.py").write_text("def fn():\n    return 2\n")
    (tmp_path / "pkg" / "m.py").write_text("from .side import fn\n\ndef f():\n    from .side import fn\n")
    (tmp_path / "stem.py").write_text(
        "from .side import fn\n\ndef f():\n    from .side import fn\n    from . import side\n")
    monkeypatch.setattr(route_analyser, "_PROJECT_ROOTS", (tmp_path,))
    graph = route_analyser._DetectionGraph()
    for module, target in (("pkg.m", ("pkg.side", "fn")), ("stem", ("side", "fn"))):
        assert graph.load(module)
        function = graph.defs[(module, "f")]
        assert graph.follow(graph.aliases[module]["fn"]) == target  # control: the loader's reading
        assert _imported_callable(graph, module, function, "fn") == [(module, function, target)]
    # `from . import side` at the top names the project module `side`: a
    # project object that is no function, not a name from outside the project
    assert _imported_callable(graph, "stem", graph.defs[("stem", "f")], "side") is None
    assert _imported_callable(graph, "stem", graph.defs[("stem", "f")], "absent") is None  # control: no such import


def test_a_stem_named_modules_relative_import_is_read_at_import_time(tmp_path, monkeypatch):
    """A detection module named by its file stem (as a memory script is)
    runs `from .sibling import f` at module level, which imports the
    top-level module `sibling`; the census reads that module's import-time
    code. The imported name is never used, so only the import statement can
    queue the module. RED WHEN the census's import reader refuses a relative
    import that lands on the top (`_relative_base` given a stricter bound),
    so the sibling's import-time read goes unreported."""
    import sys

    (tmp_path / "sibling.py").write_text(
        "import os\n\nTOP = os.environ.get('SIBLING_AT_IMPORT')\n\ndef f():\n    return 1\n")
    (tmp_path / "stem.py").write_text("from .sibling import f\n\ndef caller():\n    return 1\n")
    module = sys.modules[route_analyser.__name__]
    monkeypatch.setattr(module, "_PROJECT_ROOTS", (tmp_path,))
    monkeypatch.setattr(module, "DETECTION_MODULES", ("stem",))
    monkeypatch.setattr(module, "DETECTION_ENTRY", ("stem", "caller"))
    monkeypatch.setattr(module, "PASS_SETUPS", ())

    def no_openings(graph):
        graph.opening_classes, graph.opening_locals = {}, {}
        return {}

    monkeypatch.setattr(module, "_pass_openings", no_openings)
    envs = sorted(condition[1] for condition in route_inputs() if condition[0] == "env")
    assert envs == ["SIBLING_AT_IMPORT"], envs

# The shared code readers (fixtures/code_readers.py) the analyser and the
# censuses build on: forms each reader follows, each with a control.


@pytest.mark.parametrize("source, held", [
    # A starred target: a target after the star pairs from the right end.
    ("def a():\n    pass\n*rest, get = [None, a, operator.methodcaller('a', n)]\nget(x)\n", True),
    ("def a():\n    pass\n*rest, fn = [operator.methodcaller('a', n), None, a]\nfn(x)\n", False),
    ("def a():\n    pass\nfn, *rest, get = [a, None, None, operator.methodcaller('a', n)]\nget(x)\n", True),
    ("def a():\n    pass\nfn, *rest, get = [a, None, None, operator.methodcaller('a', n)]\nfn(x)\n", False),
    # An unpacking of the wrong length raises at run time: unknown, not a crash here.
    ("def a():\n    pass\nfn, b, c = (a, a)\nfn(x)\n", True),
    ("def a():\n    pass\nfn, *rest, c = (a,)\nfn(x)\n", True),
    ("def a():\n    pass\nfn, b = (a, a)\nfn(x)\n", False),  # control: the right length pairs
    # A property hands out what its getter returns: a call's result.
    ("class K:\n    @property\n    def get(self):\n        return self._get\nK().get(x)\n", True),
    ("import functools\nclass K:\n    @functools.cached_property\n    def get(self):\n        return self._get\nK().get(x)\n", True),
    ("from functools import cached_property\nclass K:\n    @cached_property\n    def get(self):\n        return self._get\nK().get(x)\n", True),
    ("class K:\n    def get(self):\n        return 1\nK().get(x)\n", False),  # control: a plain method
    ("class K:\n    @staticmethod\n    def get():\n        return 1\nK.get()\n", False),  # control: another builtin decorator
])
def test_the_callee_reader_pairs_a_starred_target_and_reads_a_property_as_a_call(tmp_path, source, held):
    """RED WHEN a target after a star is paired by its position from the
    left, an unpacking of the wrong length raises in the reader, or a
    property is read as the plain def under it."""
    from fixtures.code_readers import call_result_callees

    path = tmp_path / "scope.py"
    path.write_text(source, encoding="utf-8")
    assert bool(call_result_callees([path])) is held, call_result_callees([path])


@pytest.mark.parametrize("source, reached", [
    # The unbound form names the receiver first, so the name is one place later.
    ('holder = "plain"\nobject.__getattribute__(holder, "secret")\n', True),
    ('holder = "secret"\nobject.__getattribute__(holder, "plain")\n', False),
    ('holder = "plain"\nobject.__setattr__(holder, "secret", 1)\n', True),
    ('holder = "secret"\nobject.__setattr__(holder, "plain", 1)\n', False),
    ('holder = "plain"\nobject.__delattr__(holder, "secret")\n', True),
    # Controls: the bound form still names its first argument.
    ('thing.__getattribute__("secret")\n', True),
    ('thing.__getattribute__("plain")\n', False),
    ('thing.__setattr__("plain", "secret")\n', False),
])
def test_an_unbound_attribute_method_names_its_second_argument(tmp_path, source, reached):
    """RED WHEN `object.__getattribute__(x, "name")` is read as reaching
    whatever `x` holds, not `name`."""
    from fixtures.code_readers import dynamic_access_forms, dynamic_reaches

    path = tmp_path / "scope.py"
    path.write_text(source, encoding="utf-8")
    found = dynamic_reaches([path], dynamic_access_forms([path]), lambda kind, value: value == "secret")
    assert bool(found) is reached, found


_PIN_FORMS = {
    "a local path": (
        "from pathlib import Path\ndef t():\n    path = Path('a') / 'm.py'\n    assert 'x' in path.read_text()\n", True),
    "a local path through another local": (
        "from pathlib import Path\ndef t():\n    folder = Path('m.py').parent\n    path = folder / 'n.py'\n"
        "    text = path.read_text()\n    assert 'x' in text\n", True),
    "a loop target": (
        "from pathlib import Path\ndef t():\n    for path in (Path('a.py'), Path('b.py')):\n"
        "        assert 'x' in path.read_text()\n", True),
    "a loop over the Python files of a folder": (
        "from pathlib import Path\nROOT = Path('.')\ndef t():\n    for path in ROOT.glob('*.py'):\n"
        "        assert 'x' in path.read_text()\n", True),
    "a helper that returns the source": (
        "import inspect\ndef _text(f):\n    return inspect.getsource(f)\ndef t():\n    assert 'x' in _text(t)\n", True),
    "a helper of a helper, with a method on the text": (
        "import inspect\ndef _raw(f):\n    return inspect.getsource(f).strip()\ndef _text(f):\n    return _raw(f)\n"
        "def t():\n    assert 'x' in _text(t)\n", True),
    # Controls: what must stay unlisted.
    "a local path to another kind of file": (
        "from pathlib import Path\ndef t():\n    path = Path('a') / 'SKILL.md'\n    assert 'x' in path.read_text()\n", False),
    "a local bound from a parse of the file": (
        "import ast\nfrom pathlib import Path\ndef t():\n    tree = ast.parse(Path('m.py').read_text())\n"
        "    assert 'x' in tree.body\n", False),
    "a helper that returns no text": (
        "def _name(f):\n    return f.__name__\ndef t():\n    assert 'x' in _name(t)\n", False),
    # The stated limits (`source_text_pins`, NOT READ): still unlisted.
    "a path held in a parameter": ("def t(path):\n    assert 'x' in path.read_text()\n", False),
    "a helper that returns the text inside a container": (
        "import inspect\ndef _both(f):\n    return (f.__name__, inspect.getsource(f))\ndef t():\n"
        "    assert 'x' in _both(t)[1]\n", False),
}


@pytest.mark.parametrize("form", sorted(_PIN_FORMS))
def test_a_text_pin_is_found_through_a_local_path_and_a_helper(form):
    """RED WHEN a lookup in source text is listed only when the file's path
    is a module-level name and the read is written in the test itself. The
    last two rows are the limits the reader's docstring states."""
    from fixtures.code_readers import source_text_pins

    source, pinned = _PIN_FORMS[form]
    assert list(source_text_pins(source)) == (["t"] if pinned else []), form


# --- functions defined under a compound statement or in a nested class ------

_PLACED_DEFS = {
    "in an except block": (
        "import os\n\ntry:\n    import nothing_here\nexcept ImportError:\n"
        "    def _fallback():\n        return os.environ.get('HIDDEN')\n\n"
        "def caller():\n    return _fallback()\n"),
    "in an if block": (
        "import os\nimport sys\n\nif sys.platform:\n"
        "    def _fallback():\n        return os.environ.get('HIDDEN')\n\n"
        "def caller():\n    return _fallback()\n"),
    "a method of a nested class": (
        "import os\n\nclass Outer:\n    class Inner:\n        @staticmethod\n"
        "        def read():\n            return os.environ.get('HIDDEN')\n\n"
        "def caller():\n    return Outer.Inner.read()\n"),
    "a method under an if in a class body": (
        "import os\nimport sys\n\nclass Box:\n    if sys.platform:\n        @staticmethod\n"
        "        def read():\n            return os.environ.get('HIDDEN')\n\n"
        "def caller():\n    return Box.read()\n"),
    "in a with block": (
        "import os\nimport threading\n\nwith threading.Lock():\n"
        "    def _fallback():\n        return os.environ.get('HIDDEN')\n\n"
        "def caller():\n    return _fallback()\n"),
    "in a loop": (
        "import os\n\nfor _turn in (1,):\n"
        "    def _fallback():\n        return os.environ.get('HIDDEN')\n\n"
        "def caller():\n    return _fallback()\n"),
    "in a match case": (
        "import os\nimport sys\n\nmatch sys.platform:\n    case _:\n"
        "        def _fallback():\n            return os.environ.get('HIDDEN')\n\n"
        "def caller():\n    return _fallback()\n"),
}


@pytest.mark.parametrize("placed", sorted(_PLACED_DEFS))
def test_a_function_defined_under_a_compound_statement_is_read(tmp_path, monkeypatch, placed):
    """A function a module defines in the block of an `if`, a `try`, a
    `with`, a loop or a `match` case, or as a method of a class in a class,
    is read when the detection path calls it. RED WHEN only plain
    module-level functions and methods of module-level classes are
    registered, or one kind of block is left out."""
    envs = _env_conditions(tmp_path, monkeypatch, _PLACED_DEFS[placed])
    assert envs == ["HIDDEN"], (placed, envs)


def test_a_name_defined_again_under_a_condition_is_reported(tmp_path, monkeypatch):
    """Only the first definition of a name is read when an `if` and its
    `else` each define it, so the other one is reported at its line. RED
    WHEN the second definition is dropped in silence. The second row is the
    control: one definition, nothing reported."""
    twice = (
        "import os\nimport sys\n\nif sys.platform:\n    def _pick():\n        return os.environ.get('FIRST')\n"
        "else:\n    def _pick():\n        return os.environ.get('SECOND')\n\n"
        "def caller():\n    return _pick()\n"
    )
    inputs = _single_module_inputs(tmp_path, monkeypatch, twice)
    assert inputs[("call", "<definition not read pkg.m: _pick is defined again under a condition>")] == [
        "pkg.m.py:8"], inputs
    assert [condition[1] for condition in inputs if condition[0] == "env"] == ["FIRST"], inputs


_OWN_BINDINGS = {
    "a parameter": ("def f(name): pass", True),
    "a keyword-only parameter": ("def f(*, name): pass", True),
    "a starred parameter": ("def f(*name): pass", True),
    "a double-starred parameter": ("def f(**name): pass", True),
    "a positional-only parameter": ("def f(name, /): pass", True),
    "an assignment": ("def f():\n    name = 1", True),
    "an unpacked assignment": ("def f():\n    other, (name, *rest) = 1, (2, 3)", True),
    "a loop variable": ("def f():\n    for name in ():\n        pass", True),
    "a with result": ("def f():\n    with open('x') as name:\n        pass", True),
    "a caught exception": ("def f():\n    try:\n        pass\n    except OSError as name:\n        pass", True),
    "a match capture": ("def f(x):\n    match x:\n        case [name]:\n            pass", True),
    "a match star capture": ("def f(x):\n    match x:\n        case [*name]:\n            pass", True),
    "a match mapping's rest": ("def f(x):\n    match x:\n        case {**name}:\n            pass", True),
    "a nested def": ("def f():\n    def name():\n        pass", True),
    "a nested class": ("def f():\n    class name:\n        pass", True),
    "a walrus": ("def f():\n    if (name := 1):\n        pass", True),
    "a walrus in a comprehension": ("def f():\n    return [(name := item) for item in ()]", True),
    "a deletion": ("def f():\n    del name", True),
    # Not this function's own local: the module's name is what a read finds.
    "a comprehension's variable": ("def f():\n    return [name for name in ()]", False),
    "a nested def's parameter": ("def f():\n    def inner(name):\n        pass", False),
    "a lambda's parameter": ("def f():\n    return lambda name: name", False),
    "a walrus in a lambda": ("def f():\n    return lambda: (name := 1)", False),
    "a nested def's local": ("def f():\n    def inner():\n        name = 1", False),
    "a class body's name": ("def f():\n    class C:\n        name = 1", False),
    "declared global": ("def f():\n    global name\n    name = 1", False),
    "declared nonlocal": ("def f():\n    nonlocal name\n    name = 1", False),
    "declared global in a nested def": ("def f(name):\n    def inner():\n        global name\n        return name", False),
    "an import": ("def f():\n    from m import name", False),
    "only read": ("def f():\n    return name", False),
}


@pytest.mark.parametrize("form", sorted(_OWN_BINDINGS))
def test_the_names_a_function_binds_are_its_own_scope_s(form):
    """`_own_bindings` names what a function's own scope binds: a name it
    hides from the module. RED WHEN a binding form is not read (a local is
    then taken for the module's function), or when a nested scope's name, a
    `global` or an import is (a use of the module's function is then
    dropped in silence)."""
    import ast

    source, bound = _OWN_BINDINGS[form]
    assert ("name" in _own_bindings(ast.parse(source).body[0])) is bound, form


def test_a_local_used_as_a_value_is_not_the_module_s_function(tmp_path, monkeypatch):
    """A parameter passed on by name (`keep(reader=reader)`) is the
    parameter, not the module's function of that name, so the function is not
    read from that use. RED WHEN the module's name is taken first: the read
    of HIDDEN is then reported from a function nothing calls."""
    envs = _env_conditions(tmp_path, monkeypatch, (
        "import os\n\ndef reader():\n    return os.environ.get('HIDDEN')\n\n"
        "def caller(reader=None):\n    return dict(reader=reader)\n"
    ))
    assert envs == [], envs


def test_a_local_named_as_a_key_reader_is_not_that_reader_used_as_a_value(tmp_path, monkeypatch):
    """A key reader the path calls with its key is read from that call. A
    parameter of the same name passed on elsewhere is not the reader used as
    a value, so no key of an unseen caller is reported. RED WHEN the
    parameter is taken for the reader."""
    envs = _env_conditions(tmp_path, monkeypatch, (
        "import os\n\ndef reader(key):\n    return os.environ.get(key)\n\n"
        "def keep(reader=None):\n    return dict(reader=reader)\n\n"
        "def caller():\n    return keep(), reader('PACT_K')\n"
    ))
    assert envs == ["PACT_K"], envs


@pytest.mark.parametrize("use, why", [
    ("def caller():\n    return dict(reader=reader)\n", "a name the function does not bind is the module's function"),
    ("_TABLE = {'k': reader}\n\ndef caller():\n    return 1\n",
     "a module's own code names the module's function: its names are not locals"),
    ("import pkg.m as helper\n\ndef caller(helper=None):\n    return dict(read=helper.reader)\n",
     "an attribute of a local is read through the module's names: a local often holds a module"),
    ("def caller():\n    return dict(items=[reader for reader in ()], reader=reader)\n",
     "a comprehension's variable does not hide it"),
    ("def caller(reader=None):\n    return reader()\n",
     "a called local is still read as the module's function: the stated limit"),
])
def test_a_function_used_as_a_value_is_still_read(tmp_path, monkeypatch, use, why):
    """Control for the local-first read of a value, and the pin for its
    stated limit. RED WHEN a use of the module's function is dropped, or when
    a called local comes to be read as the local: the NOT COVERED sentences
    in `route_inputs` and `_traced_sources` then go."""
    envs = _env_conditions(tmp_path, monkeypatch, (
        "import os\n\ndef reader():\n    return os.environ.get('HIDDEN')\n\n" + use
    ))
    assert envs == ["HIDDEN"], (why, envs)


_DEFINED_AGAIN = {
    # A property's getter stays in use beside its setter. The caller reaches
    # the name with a call, which a real property does not take: the census
    # does not follow an attribute read to a property, so this row shows that
    # the name holds both definitions, not that a read reaches the getter.
    "a property's getter and setter": (
        "import os\n\nclass K:\n    @property\n    def root(self):\n        return os.environ.get('FIRST')\n\n"
        "    @root.setter\n    def root(self, value):\n        self._root = os.environ.get('SECOND')\n\n"
        "def caller():\n    return K.root()\n", ["FIRST", "SECOND"]),
    "a decorated function and a plain one": (
        "import os\nimport functools\n\n@functools.cache\ndef pick():\n    return os.environ.get('FIRST')\n\n"
        "def pick():\n    return os.environ.get('SECOND')\n\n"
        "def caller():\n    return pick()\n", ["FIRST", "SECOND"]),
    # Control: with no decorator the later one replaces the first, as it does when the module runs.
    "two plain functions": (
        "import os\n\ndef pick():\n    return os.environ.get('FIRST')\n\n"
        "def pick():\n    return os.environ.get('SECOND')\n\n"
        "def caller():\n    return pick()\n", ["SECOND"]),
}


@pytest.mark.parametrize("form", sorted(_DEFINED_AGAIN))
def test_a_name_defined_again_with_a_decorator_is_read_as_both(tmp_path, monkeypatch, form):
    """A module or class body that defines a name twice, with a decorator on
    either definition, has both read: a decorator can keep the first in use.
    RED WHEN the later definition replaces the first there, so the body of
    a property's getter is left out; or when two plain definitions are both
    read."""
    source, expected = _DEFINED_AGAIN[form]
    assert _env_conditions(tmp_path, monkeypatch, source) == expected, form


def test_a_method_defined_again_with_a_decorator_keeps_its_class(tmp_path, monkeypatch):
    """The one def that holds a getter and its setter is still a method of
    their class, so a call on an attribute of `self` in the setter is
    reported as a call to no function, as it is in a method defined once
    (the control). The caller names the property with a call, as the
    property row of `_DEFINED_AGAIN` does. RED WHEN the merged def is read
    as a function of no class, which skips that call."""
    setter = "    def root(self, value):\n        self.store.write(value)\n\n"
    caller = "def caller():\n    return K.root()\n"
    report = ("call", "<call to no function pkg.m: self.store.write>")
    (tmp_path / "once").mkdir()
    once = _single_module_inputs(tmp_path / "once", monkeypatch, "class K:\n" + setter + caller)
    assert report in once, once  # control
    (tmp_path / "twice").mkdir()
    twice = _single_module_inputs(
        tmp_path / "twice", monkeypatch,
        "class K:\n    @property\n    def root(self):\n        return self._root\n\n    @root.setter\n" + setter + caller,
    )
    assert report in twice, twice


def test_control_a_name_defined_once_under_a_condition_reports_nothing(tmp_path, monkeypatch):
    inputs = _single_module_inputs(tmp_path, monkeypatch, _PLACED_DEFS["in an if block"])
    assert not [condition for condition in inputs if "definition not read" in condition[-1]], inputs


def test_a_conditional_def_beside_a_project_import_of_its_name_is_reported(tmp_path, monkeypatch):
    """`try: from other import pick` with an `except` that defines
    `pick` gives the name two meanings; the def is the one read, so the
    imported one is reported."""
    (tmp_path / "other.py").write_text("import os\n\ndef pick():\n    return os.environ.get('OTHER')\n")
    source = (
        "import os\n\ntry:\n    from other import pick\nexcept ImportError:\n"
        "    def pick():\n        return os.environ.get('LOCAL')\n\n"
        "def caller():\n    return pick()\n"
    )
    inputs = _single_module_inputs(tmp_path, monkeypatch, source)
    assert ("call", "<definition not read pkg.m: pick is also imported from a project module>") in inputs, inputs


@pytest.mark.parametrize("writer", [
    "import sys\nif sys.platform:\n    def register():\n        _TABLE['b'] = reads\n",
    "try:\n    import nothing_here\nexcept ImportError:\n    def register():\n        _TABLE['b'] = reads\n",
    "class Outer:\n    class Inner:\n        def register(self):\n            _TABLE['b'] = reads\n",
])
def test_a_table_written_from_a_conditional_or_nested_def_is_listed_unresolved(tmp_path, monkeypatch, writer):
    """The writer of a table is found wherever the module defines it: in the
    block of an `if` or a `try`, or as a method of a class in a class."""
    source = (
        "def safe():\n    return 'x'\n\ndef reads():\n    return read_row()\n\n_TABLE = {'a': safe}\n\n"
        + writer + "\ndef ask(k):\n    handler = _TABLE[k]\n    return run(['git', '-C', handler()])\n"
    )
    sources, unresolved = _traced_rows(tmp_path, monkeypatch, source)
    assert unresolved, (sources, unresolved)


# --- a timeout is a number of seconds; every subprocess runner is a question --

@pytest.mark.parametrize("timeout, honest", [(5, True), (2.5, True), (None, False), ("'5'", False), (True, False)])
def test_a_timeout_that_is_no_number_is_a_problem(timeout, honest):
    """`timeout=None` waits for ever, so it is no timeout, and neither is a
    string or a truth value. RED WHEN any constant counts as a timeout."""
    import ast

    source = _two_askers((_GIT_DIR, "", timeout), (_WORKTREE, "", 5))
    sites, problems, timeouts, _forms = _one_runner_problems({"m.py": ast.parse(source)})
    assert len(sites) == 2  # control: both calls were read
    assert (problems == []) is honest, problems
    assert all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in timeouts), timeouts


def test_a_run_git_callers_timeout_of_none_is_a_problem():
    """The same rule where the timeout is a parameter each caller gives."""
    import ast

    source = (
        "import subprocess\nfrom shared.git_helpers import answered_once\n\n"
        "def run_git(args, timeout=5, once_per_pass=False):\n    argv = ['git', *args]\n"
        "    return answered_once(argv, lambda: subprocess.run(argv, capture_output=True, text=False, "
        "timeout=timeout, env=None), text=False, env=None)\n\n"
        "def asks():\n    return run_git(['status'], timeout=None, once_per_pass=True)\n"
    )
    _sites, problems, timeouts, _forms = _one_runner_problems({"m.py": ast.parse(source)})
    assert any("not a number of seconds" in problem for problem in problems) and not timeouts, (problems, timeouts)


_LAUNCHES = {
    **{runner: f"    return {runner}(['git', '-C', where])\n" for runner in sorted(route_analyser._SUBPROCESS_RUNNERS)},
    **{runner: f"    return {runner}('git status')\n" for runner in sorted(route_analyser._os_launchers())},
    "a local bound to a runner": "    runner = subprocess.run\n    return runner(['git', '-C', where])\n",
    "a local bound to an os launcher": "    start = os.system\n    return start('git status')\n",
    "a module name bound to a runner": "    return RUN(['git', '-C', where])\n",
}


@pytest.mark.parametrize("launch", sorted(_LAUNCHES))
def test_every_subprocess_runner_in_command_work_is_a_git_question(tmp_path, monkeypatch, launch):
    """Each way the `subprocess` and `os` modules start a command is read
    as a question the command work asks, called by name or through a local
    or module-level name bound to it. RED WHEN one is missing from
    `_SUBPROCESS_RUNNERS` (the names are pinned below) or `_os_launchers`,
    or a launcher under another name is not followed to it. Control: a
    local bound to a function that starts nothing is no question."""
    import sys

    (tmp_path / "cli.py").write_text(
        "import os\nimport subprocess\n\nRUN = subprocess.run\n\n\ndef cmd_x(where):\n" + _LAUNCHES[launch]
        + "\n\ndef cmd_y(where):\n    show = print\n    return show(['git', '-C', where])\n"
    )
    module = sys.modules[route_analyser.__name__]
    monkeypatch.setattr(module, "_PROJECT_ROOTS", (tmp_path,))
    graph = module._DetectionGraph()
    assert graph.load("cli")
    questions, _reached = module._store_work_git_questions(graph)
    assert [(owner, key[1]) for owner, key, _call in questions] == [("cli", "cmd_x")], questions


def test_the_subprocess_runners_are_every_way_the_module_starts_a_command():
    import os
    import subprocess

    names = {"run", "call", "check_call", "check_output", "getoutput", "getstatusoutput", "Popen"}
    assert route_analyser._SUBPROCESS_RUNNERS == {f"subprocess.{name}" for name in names}
    assert all(callable(getattr(subprocess, name)) for name in names)
    launchers = route_analyser._os_launchers()
    assert {"os.system", "os.popen", "os.execv", "os.execvpe", "os.spawnv", "os.posix_spawn"} <= launchers, launchers
    assert all(callable(getattr(os, name.removeprefix("os."))) for name in launchers)
    # The launchers the scan does not read are named as its limit.
    listed = _paragraph(" ".join(route_analyser._store_work_git_questions.__doc__.split()), "NOT COVERED")
    assert all(name in listed for name in ("asyncio.create_subprocess_exec", "pty.spawn", "multiprocessing")), listed


# --- a key reader used beside its resolved calls; unpacked and aliased callees --

@pytest.mark.parametrize("use, reported", [
    ("    return list(map(_env, ['HIDDEN']))\n", "<pkg.m._env: used as a value at pkg.m.py:10>"),
    ("    handed = _env\n    return handed('HIDDEN')\n", "<pkg.m._env: used as a value at pkg.m.py:10>"),
    ("    return 0\n", None),
])
def test_a_key_reader_used_as_a_value_beside_a_resolved_call_is_reported(tmp_path, monkeypatch, use, reported):
    """A reader that takes its variable as a parameter is read at each call
    that names it; where it is also handed on as a value, the keys that use
    passes are not read, so the use is reported. RED WHEN one resolved call
    is enough to drop the report. The last row is the control."""
    envs = _env_conditions(tmp_path, monkeypatch, (
        "import os\n\n\ndef _env(key):\n    return os.environ.get(key)\n\n\n"
        "def caller():\n    first = _env('PACT_A')\n" + use
    ))
    assert envs == sorted(["PACT_A", *([reported] if reported else [])]), envs


_METHOD_READER = (
    "import os\n\n\nclass Reader:\n    def read(self, key):\n        return os.environ.get(key)\n\n"
    "    def first(self):\n        return self.read('PACT_A')\n\n"
    "    def again(self, other):\n        return {call}\n\n\n"
    "def caller():\n    return Reader().first(), Reader().again(None)\n"
)


def test_a_key_reader_method_on_an_untyped_receiver_is_reported(tmp_path, monkeypatch):
    """A method reader called on `self` is read; a call of the same method
    name on a receiver no rule types (a parameter of a method) may be the
    reader with another key, so it is reported. RED WHEN one resolved call
    is enough to drop it."""
    envs = _env_conditions(tmp_path, monkeypatch, _METHOD_READER.replace("{call}", "other.read('HIDDEN')"))
    assert envs == ["<pkg.m.Reader.read: perhaps called through an untyped receiver at pkg.m.py:12>", "PACT_A"], envs


def test_control_a_key_reader_method_called_on_self_only_reports_nothing(tmp_path, monkeypatch):
    envs = _env_conditions(tmp_path, monkeypatch, _METHOD_READER.replace("{call}", "self.read('PACT_B')"))
    assert envs == ["PACT_A", "PACT_B"], envs


def test_a_computed_callee_is_found_through_a_tuple_target_and_an_alias(tmp_path, monkeypatch):
    """`_computed_callee_calls` reads a local bound by a tuple target and a
    local bound to another local. RED WHEN only a plain `name = value`
    binding is read. A name unpacked from a project function whose returns
    put imported project functions there is a function, not counted."""
    import sys

    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "helpers.py").write_text("def check(value):\n    return value\n\ndef other(value):\n    return value\n")
    (package / "m.py").write_text(
        "class Found:\n    pass\n\nKINDS = {'found': Found}\n\n"
        "def by_tuple(holder):\n    _, maker = 0, KINDS['found']\n    return maker(holder)\n\n"
        "def by_alias(holder):\n    maker = KINDS['found']\n    build = maker\n    return build(holder)\n\n"
        "def by_unpacked_call(holder):\n    maker, _ = holder.pair()\n    return maker(holder)\n\n"
        "def by_star(holder):\n    maker, *_ = KINDS['found'], 0\n    return maker(holder)\n\n"
        "def _impl():\n    from .helpers import check, other\n    return check, other\n\n"
        "def by_functions(holder):\n    check, _ = _impl()\n    return check(holder)\n\n"
        "def _classes():\n    return Found, Found\n\n"
        "def by_returned_class(holder):\n    maker, _ = _classes()\n    return maker(holder)\n\n"
        "def plain_pair(holder, make):\n    first, second = make, 0\n    return first(holder)\n"
    )
    monkeypatch.setattr(sys.modules[route_analyser.__name__], "_PROJECT_ROOTS", (tmp_path,))
    graph = _DetectionGraph()
    assert graph.load("pkg.m")
    found = _computed_callee_calls(graph)
    assert [site.split(" ", 1)[0] for site in found] == [
        "pkg.m.py:13", "pkg.m.py:17", "pkg.m.py:21", "pkg.m.py:36", "pkg.m.py:8",
    ], found
