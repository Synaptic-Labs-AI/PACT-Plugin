"""The static route census and value trace of the identity detection:
which inputs each route reads, which git questions ask a store-work value,
and the helpers behind them. Its arms are in test_route_analyser.py.

KNOWN LIMIT: it reads the code by static rules, so a refactor its rules do
not follow can fail its arms with no change in behaviour, and a form outside
them is not seen; `route_inputs` and `_traced_sources` list the forms they
cover and the ones they do not. The helpers beside them state their own:
`_table_written` reads the import-time code and every function the module
defines, wherever it stands (`_DetectionGraph.load`);
`_computed_callee_calls` reads plain, tuple-target and local-to-local
bindings and loop variables, and not a callee bound by `with ... as`, an
`except ... as`, a `global` or an attribute."""
import functools
import re
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = PLUGIN_ROOT / "skills" / "pact-memory" / "scripts"


# --- every route entry condition is a route ---------------------------------
# The resolver chooses its route from a small set of inputs: an environment
# variable it reads, a record or setting a helper returns, the working
# directory. Each one is read here from the code of the detection path,
# helper modules included, and each must be driven by a route in
# `identity_routes.ROUTES` (so the route matrices of the rung-parity and
# skill-prose tests measure it) or be listed in
# NOT_A_ROUTE with the reason no route needs to set it. A route added through
# an EXISTING rung (a new variable handed to the declared rung) adds no rung
# call site, so only this census sees it.

DETECTION_MODULES = ("memory_api", "project_identity")


DETECTION_ENTRY = ("memory_api", "PACTMemory._detect_project_identity_with_legacy")


# The pass the detection path runs inside: its setup and the raw git-result
# pass it opens, each read from its `def` (the join branch included), and every
# place a memory script opens one (`_pass_openings`).
PASS_SETUPS = (("memory_api", "detection_pass"), ("shared.git_helpers", "git_results_pass"))


# Where a module the detection path imports is looked up, by dotted name.
_PROJECT_ROOTS = (SCRIPTS, PLUGIN_ROOT / "hooks")


# Mapping methods whose first argument names the variable they read.
_ENV_KEY_METHODS = frozenset({"get", "setdefault", "pop", "__getitem__", "__contains__"})


def _env_anchors() -> tuple:
    """(mappings, functions): the qualified names by which code reaches the
    process environment, read from the os module itself. The mappings are
    `os.environ*`; the functions are `os.getenv*`, `os.putenv`, `os.unsetenv`
    (a variable name first) and `os.path.expandvars` (a template)."""
    import os

    mappings = frozenset(f"os.{name}" for name in dir(os) if name.startswith("environ"))
    functions = frozenset(
        f"os.{name}" for name in dir(os)
        if name.startswith(("getenv", "putenv", "unsetenv")) and callable(getattr(os, name))
    ) | {"os.path.expandvars"}
    return mappings, functions


_ENV_MAPPINGS, _ENV_FUNCTIONS = _env_anchors()


@functools.lru_cache(maxsize=None)
def _own_bindings(function) -> frozenset:
    """The names `function`'s own scope binds other than by an import: its
    parameters, and each name its body assigns, deletes, loops over, catches,
    takes from a `with`, captures in a `match`, or defines as a nested
    `def` or class, less the names it declares `nonlocal` and the names it
    or a def nested in it declares `global` (a read in that nested def is
    the module's name). The body of a nested def, lambda or class and the
    targets of a comprehension bind in their own scopes and are not read,
    but a walrus inside a comprehension binds here. NOT READ: a walrus in a
    nested def's default (`def inner(x=(reader := None))`) binds here too
    and is left out; the name is then not read as a local, which only adds
    reports. An import is left out:
    the module's one alias table reads it. A pass opening
    (`_pass_openings`) is read as it is built: the parameters of its
    function and the statements of its block, not what the function binds
    outside that block, so such a name is read as the module's."""
    import ast

    args = function.args
    bound = {arg.arg for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg) if arg}
    outer = {name for node in ast.walk(function) if isinstance(node, ast.Global) for name in node.names}
    pending = list(function.body)
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(node.name)
        elif isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            bound.update(sub.target.id for sub in ast.walk(node) if isinstance(sub, ast.NamedExpr))
        elif not isinstance(node, ast.Lambda):
            if isinstance(node, ast.Nonlocal):
                outer.update(node.names)
            elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
                bound.add(node.id)
            elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and node.name:
                bound.add(node.name)
            elif isinstance(node, ast.MatchMapping) and node.rest:
                bound.add(node.rest)
            pending.extend(ast.iter_child_nodes(node))
    return frozenset(bound - outer)


def _both_definitions(first, later):
    """One def holding two definitions of a name: the statements of both in
    order, every decorator, and the parameters of the one that takes more
    (the later one when they take as many). It starts on the first one's
    line and ends on the later one's. It stands in no class body, so it
    keeps the later definition as `written_as`, which is how its class is
    found (`_DetectionGraph._owner_class`)."""
    import ast

    def taken(node):
        return len(node.args.posonlyargs + node.args.args + node.args.kwonlyargs)

    made = type(later)(
        name=later.name, args=(later if taken(later) >= taken(first) else first).args,
        decorator_list=first.decorator_list + later.decorator_list, returns=None, type_params=[],
        body=first.body + later.body,
    )
    ast.copy_location(made, first)
    made.end_lineno, made.end_col_offset = later.end_lineno, later.end_col_offset
    made.written_as = later
    return made


def _relative_base(package: list, level: int):
    """The name parts of the package a relative import of `level` dots
    names, read from a module whose own package is `package`; None when it
    climbs past the top. The top itself (no parts) is an answer: a memory
    script is named by its file stem, so its package has no parts and its
    `from .config import x` names the script `config`. The one reading of a
    relative import, for `_DetectionGraph.load`, `_imported_callable`, the
    import census of the detection modules and the read of a function that
    returns a tuple."""
    return package[: len(package) - (level - 1)] if level - 1 <= len(package) else None


def _script_module(name: str) -> str:
    """`name` with the `scripts.` package prefix taken off when it names a
    memory script: the scripts import one another both relatively
    (`from .config import ...`) and through the package
    (`from scripts.memory_api import PACTMemory` in `cli`), and the census
    names each script by its file stem."""
    head, _, rest = name.partition(".")
    if head == "scripts" and rest and (SCRIPTS / (rest.split(".")[0] + ".py")).is_file():
        return rest
    return name


# The node types `_DetectionGraph._bindings` reads; every other node falls
# through all of its branches.
_BINDING_NODE_TYPES = (
    "Assign", "AnnAssign", "NamedExpr", "AugAssign", "For", "AsyncFor", "comprehension",
    "With", "AsyncWith", "ExceptHandler", "Match", "FunctionDef", "AsyncFunctionDef",
    "Lambda", "ClassDef", "Import", "ImportFrom", "Global", "Nonlocal",
)


_BINDING_NODES: dict = {}


_BINDING_NODES_KEPT = 50_000


def _binding_nodes(scope) -> tuple:
    """The nodes of `scope` that can bind a name, in `ast.walk` order, found
    once per scope: `_bindings` is asked about one scope for many names. A
    scope is never changed after it is parsed, and it is held beside its
    nodes, so its id is never reused."""
    import ast

    entry = _BINDING_NODES.get(id(scope))
    if entry is None or entry[0] is not scope:
        if len(_BINDING_NODES) >= _BINDING_NODES_KEPT:
            # Bounded, so scratch modules' scopes are not held for the session.
            _BINDING_NODES.clear()
        kinds = tuple(getattr(ast, kind) for kind in _BINDING_NODE_TYPES)
        entry = _BINDING_NODES[id(scope)] = (
            scope, tuple(sub for sub in ast.walk(scope) if isinstance(sub, kinds)),
        )
    return entry[1]


class _DetectionGraph:
    """The project modules the detection path reaches, parsed on demand: each
    module's top-level functions and methods, its import aliases and its
    string constants."""

    def __init__(self):
        self.defs, self.aliases, self.constants, self._files = {}, {}, {}, {}
        # {module: names a relative import binds to a module that cannot be
        # found}; a use of one fails closed in `route_inputs`.
        self.unresolved = {}
        # {module: names a relative import binds}, and {module: names its
        # top-level statements assign}.
        self.relative, self.globals = {}, {}
        # {module: {top-level name: the value it is assigned}}, {module:
        # {class name: its ClassDef}}, and {module: top-level names bound to
        # the process environment} (`_ENV = os.environ`).
        self.values, self.classes, self.env_aliases = {}, {}, {}
        # {module: {simple name: {qualified name: ClassDef}}} for every class
        # the module defines, at any depth (`_class_names`).
        self.class_names = {}
        # {module: {module-level name: every value bound to it, None for a
        # binding that has no plain value}} (`_module_bindings`).
        self.bindings = {}
        # {module: the code the module runs when imported, as a function}
        # (`_import_time_code`).
        self.import_time = {}
        # {(module, name): lines of the further definitions of a name a
        # compound statement defines again}: only the first is in `defs`,
        # and `route_inputs` reports the rest when the name is reached.
        # {module: names a function is defined under by a compound statement}.
        self.redefined, self.conditional = {}, {}

    @staticmethod
    def _path(name: str):
        for root in _PROJECT_ROOTS:
            for candidate in (root / (name.replace(".", "/") + ".py"),
                              root / name.replace(".", "/") / "__init__.py"):
                if candidate.is_file():
                    return candidate
        return None

    def load(self, module: str) -> bool:
        import ast

        from fixtures.identity_git import import_aliases

        if module in self._files:
            return self._files[module] is not None
        path = self._path(module)
        self._files[module] = path
        if path is None:
            return False
        tree = ast.parse(path.read_text(encoding="utf-8"))
        aliases = {bound: _script_module(target) for bound, target in import_aliases(tree).items()}
        # A relative import names a module in the importing module's own
        # package (`from .paths import f` in `shared.project_scope` is
        # `shared.paths.f`), which `import_aliases` records without its dots.
        package = module.split(".")[:-1] if path.name != "__init__.py" else module.split(".")
        self.unresolved[module] = set()
        self.relative[module] = set()
        self.values[module] = {
            target.id: node.value for node in tree.body
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None
            for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
            if isinstance(target, ast.Name)
        }
        self.bindings[module] = _module_bindings(tree)
        self.import_time[module] = _import_time_code(tree)
        self.globals[module] = set(self.values[module]) | {
            name for name, values in self.bindings[module].items() if any(v is not None for v in values)
        }
        self.classes[module] = {
            node.name: node for node in tree.body if isinstance(node, ast.ClassDef)
        }
        self.class_names[module] = _class_names(tree)
        for node in ast.walk(tree):
            if not (isinstance(node, ast.ImportFrom) and node.level):
                continue
            base = _relative_base(package, node.level)
            for alias in node.names:
                bound = alias.asname or alias.name
                if base is None:
                    self.unresolved[module].add(bound)
                    continue
                owner = ".".join([*base, *([node.module] if node.module else [])])
                target = f"{owner}.{alias.name}" if owner else alias.name
                aliases[bound] = target
                if self._path(owner or alias.name) is None and self._path(target) is None:
                    self.unresolved[module].add(bound)
                else:
                    self.relative[module].add(bound)
        self.aliases[module] = aliases
        bound = set()
        # A function that declares a name `global` and binds it to the
        # environment (`global _E; _E = os.environ`) makes it an alias too.
        assigned = {name: list(values) for name, values in self.bindings[module].items()}
        for function in ast.walk(tree):
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            declared = {name for sub in ast.walk(function) if isinstance(sub, ast.Global) for name in sub.names}
            for sub in ast.walk(function):
                if isinstance(sub, ast.Assign):
                    for target in sub.targets:
                        if isinstance(target, ast.Name) and target.id in declared:
                            assigned.setdefault(target.id, []).append(sub.value)
        changed = True
        while changed:
            changed = False
            for name, values in assigned.items():
                if name not in bound and any(
                    value is not None and _evaluates_to_env(value, aliases, bound) for value in values
                ):
                    bound.add(name)
                    changed = True
        self.env_aliases[module] = bound
        self.conditional[module] = set()

        def register(statements, prefix, conditional):
            """Every function the module defines outside a function: at
            module level, in a class body at any depth (`Outer.Inner.m`),
            and in the blocks of a compound statement of either (`if`,
            `try`, `with`, a loop, `match`). A plain later `def` replaces
            an earlier one, as it does when the module runs, unless either
            carries a decorator: a decorator can keep the earlier one in
            use (a property's getter beside its setter, an overload), so
            the name then holds both (`_both_definitions`). A name a
            compound statement defines again keeps its first definition
            and the others are listed in `redefined`."""
            for node in statements:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    key = (module, prefix + node.name)
                    if conditional:
                        self.conditional[module].add(prefix + node.name)
                    if conditional and key in self.defs:
                        self.redefined.setdefault(key, []).append(node.lineno)
                    elif key in self.defs and (node.decorator_list or self.defs[key].decorator_list):
                        self.defs[key] = _both_definitions(self.defs[key], node)
                    else:
                        self.defs[key] = node
                elif isinstance(node, ast.ClassDef):
                    register(node.body, f"{prefix}{node.name}.", conditional)
                else:
                    for block in _statement_blocks(node):
                        register(block, prefix, True)

        register(tree.body, "", False)
        from fixtures.code_readers import module_string_constants

        # every module-level binding of a name, by any binding form, assigns this string
        self.constants[module] = module_string_constants(tree)
        return True

    def follow(self, qualified: str, depth: int = 0):
        """The (module, def) a dotted name refers to, through re-exports."""
        owner, _, name = _script_module(qualified).rpartition(".")
        if not owner or depth > 8 or not self.load(owner):
            return None
        if (owner, name) in self.defs:
            return owner, name
        again = self.aliases[owner].get(name)
        return self.follow(again, depth + 1) if again else None

    def target(self, call, module: str):
        """The (module, def) a call reaches in a project module: a function by
        name or through an import (re-exports followed), a method through its
        class, `self` or `cls`, or a dotted path through an imported package
        (`shared.project_scope.f()` after `import shared.project_scope`).
        None for anything else."""
        return self.refers_to(call.func, module)

    def plain_class(self, func, module: str, depth: int = 0):
        """(owning module, class name) when `func`, as `module` sees it, names
        a top-level project class whose building runs only code the census
        reads: no class keyword (`metaclass=`), no decorator, no
        `__new__`, `__init_subclass__` or `__class_getitem__`, no
        `__setattr__` and no property setter (either runs when `__init__`
        stores an attribute, and the census does not follow it), and every base
        either from outside the project (`Exception`,
        `sqlite3.OperationalError`; `NamedTuple` is left to the record-class
        reason) or itself a plain class. Building one runs the `__init__`
        `init_of` names, if any, and nothing else of the project's. None for
        anything else."""
        import ast

        if not isinstance(func, (ast.Name, ast.Attribute)):
            return None
        head = func.id if isinstance(func, ast.Name) else None
        owned = self.project_name(head, module) if head else None
        if owned is None and isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            base = self.aliases[module].get(func.value.id, "")
            owned = (base, func.attr) if base and self._path(base) is not None else None
        if owned is None or not owned[1] or depth > 8 or not self.load(owned[0]):
            return None
        node = self.classes.get(owned[0], {}).get(owned[1])
        if node is None or node.keywords or node.decorator_list:
            return None
        for base in node.bases:
            text = ast.unparse(base)
            root = base.id if isinstance(base, ast.Name) else (
                base.value.id if isinstance(base, ast.Attribute) and isinstance(base.value, ast.Name) else None)
            if root is None or text in ("NamedTuple", "typing.NamedTuple"):
                return None
            if self.project_name(root, owned[0]) is not None and self.plain_class(base, owned[0], depth + 1) is None:
                return None
        if any(isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
                   item.name in ("__new__", "__init_subclass__", "__class_getitem__", "__setattr__")
                   or any(isinstance(d, ast.Attribute) and d.attr == "setter" for d in item.decorator_list)
               ) for item in node.body):
            return None
        return owned

    def project_bases(self, owned) -> list:
        """(module, class) of each base of the class `owned` that is a project
        class (`plain_class` of the base, in the class's own module)."""
        node = self.classes.get(owned[0], {}).get(owned[1])
        return [found for found in (self.plain_class(base, owned[0]) for base in (node.bases if node else []))
                if found is not None] if node is not None else []

    def init_of(self, owned):
        """The (module, `<class>.__init__`) a build of the `plain_class`
        `owned` runs: its own `__init__`, else the first project base's, in
        base order. None when no class of the chain defines one."""
        key = (owned[0], f"{owned[1]}.__init__")
        if key in self.defs:
            return key
        for base in self.project_bases(owned):
            found = self.init_of(base)
            if found is not None:
                return found
        return None

    def callee(self, call, module: str, function=None):
        """The (module, def) a call runs, as `target`, and also the
        `__init__` of a `plain_class` it builds and an `instance_target`.
        Kept apart from `target`, which the standard-library typing uses: a
        build's result is the instance, not what `__init__` returns."""
        found = self.target(call, module)
        if found is not None:
            return found
        built = self.plain_class(call.func, module)
        if built is not None and self.init_of(built) is not None:
            return self.init_of(built)
        return self.instance_target(call, module, function)

    def instance_target(self, call, module: str, function=None):
        """The (module, method) a method call on a built object runs, when the
        census can type the object as a build of one `plain_class`
        (`value_class`) and that class defines the method: a build
        (`PACTMemory(...).save()`), a local of `function` whose every
        binding is such a build (`memory = PACTMemory(); memory.save()`), or
        a parameter of a top-level function whose every call the census
        finds passes such a value (`parameter_class`). None otherwise (a
        method on an attribute of `self`, on an untyped parameter, or on a
        local bound any other way)."""
        import ast

        func = call.func
        if not isinstance(func, ast.Attribute):
            return None
        owned = self.value_class(func.value, module, function)
        if owned is None:
            return None
        method = (owned[0], f"{owned[1]}.{func.attr}")
        return method if method in self.defs else None

    def value_class(self, value, module: str, function=None, depth: int = 0):
        """The (module, class) of the one `plain_class` `value` is a build
        of: a call building it, a local of `function` whose every binding
        (`_bindings`) is a call building that same class, or a parameter
        typed by `parameter_class`. None for anything else."""
        import ast

        if isinstance(value, ast.Call):
            return self.plain_class(value.func, module)
        if not isinstance(value, ast.Name) or function is None:
            return None
        found = self._bindings(function, name=value.id)
        if found and all(kind == "param" for kind, _expression in found):
            return self.parameter_class(function, value.id, depth)
        if not found or not all(kind == "value" and isinstance(expression, ast.Call)
                                for kind, expression in found):
            return None
        classes = {self.plain_class(expression.func, module) for _kind, expression in found}
        return classes.pop() if len(classes) == 1 and None not in classes else None

    def parameter_class(self, function, name: str, depth: int = 0):
        """The (module, class) parameter `name` of the top-level function
        `function` holds: the one `plain_class` every call of `function` in
        the loaded modules passes there (`value_class` at the caller, a
        caller's own parameter followed the same way, to a depth of four),
        by position or keyword. None for a method's parameter, a variadic
        function, a function no loaded code calls, a call that passes
        nothing there by name or position or unpacks arguments at or before
        it, or callers that pass anything else."""
        import ast

        if depth > 3:
            return None
        while getattr(self, "_callers_size", None) != len(self.defs):
            # {def key: [(caller module, caller def, call)]} and {id(def): key},
            # rebuilt whenever a load adds a def. Resolving a call below can
            # load a module, so the size is the one read before the walk, and
            # a walk that added defs is followed by another.
            size = len(self.defs)
            self._callers, self._keys, self._parameter_classes = {}, {}, {}
            for (owner, qualified), node in list(self.defs.items()):
                self._keys[id(node)] = (owner, qualified)
                for call in ast.walk(node):
                    if isinstance(call, ast.Call):
                        found = self.target(call, owner)
                        if found is not None:
                            self._callers.setdefault(found, []).append((owner, node, call))
            self._callers_size = size
        key = self._keys.get(id(function))
        if key is None or "." in key[1]:
            return None
        if (key, name, depth) in self._parameter_classes:
            return self._parameter_classes[(key, name, depth)]
        self._parameter_classes[(key, name, depth)] = None  # a call cycle types nothing
        positional = [argument.arg for argument in function.args.posonlyargs + function.args.args]
        keywords = positional + [argument.arg for argument in function.args.kwonlyargs]
        if name not in keywords or function.args.vararg is not None or function.args.kwarg is not None:
            return None
        index = positional.index(name) if name in positional else None
        classes = set()
        for owner, node, call in self._callers.get(key, ()):
            value = next((keyword.value for keyword in call.keywords if keyword.arg == name), None)
            if value is None and index is not None and index < len(call.args) and not any(
                    isinstance(argument, ast.Starred) for argument in call.args[:index + 1]):
                value = call.args[index]
            classes.add(None if value is None else self.value_class(value, owner, node, depth + 1))
        found = classes.pop() if len(classes) == 1 and None not in classes else None
        self._parameter_classes[(key, name, depth)] = found
        return found

    def _methods_named(self, module: str, method: str) -> list:
        """(owner, qualified, class) for every method of `module` named
        `method` (the name after the last dot; the class is what stands
        before it, `Outer.Inner` for a nested one), in `self.defs` order. The index is
        rebuilt whenever `self.defs` has grown, since `load` only adds."""
        if getattr(self, "_method_index_size", None) != len(self.defs):
            index: dict = {}
            for owner, qualified in self.defs:
                cls, dot, name = qualified.rpartition(".")
                if dot:
                    index.setdefault((owner, name), []).append((owner, qualified, cls))
            self._method_index, self._method_index_size = index, len(self.defs)
        return self._method_index.get((module, method), [])

    def hidden_by_a_local(self, func, function) -> bool:
        """Whether `func` is a bare name `function` binds in its own scope
        (`_own_bindings`), so it is that local and not the module's function
        or import of the name. False with no `function`; for the code a
        module runs at import (`_import_time_code`), whose names are the
        module's own; and for an attribute (`store.read`), whose base is read
        through the module's names as before: a local often holds the module
        it imports lazily (`memory_api = _memory_api()`), which that read
        gets right."""
        import ast

        return (function is not None and function.name != "<import>"
                and isinstance(func, ast.Name) and func.id in _own_bindings(function))

    def refers_to(self, func, module: str, function=None):
        """The (module, def) the expression `func` names, as `target`. A
        method on `self` or `cls` is named only when one class of the
        module defines it. Given the `function` the expression stands in, a
        name that function binds as a local (`hidden_by_a_local`) names
        nothing here: a parameter called `pre_change_name` is not the
        module's function of that name. The readers of a name USED AS A VALUE
        pass it (`references`, `_env_from_call_sites`). With no `function`
        the module's name is taken, as it is for a name bound only in a
        nested def or lambda; a CALL is read that way everywhere (`target`
        passes none), which `_traced_sources`' NOT COVERED paragraph states
        with its reason."""
        import ast

        from fixtures.identity_git import qualified_name

        if self.hidden_by_a_local(func, function):
            return None
        if isinstance(func, ast.Name):
            if (module, func.id) in self.defs:
                return module, func.id
            return self.follow(self.aliases[module].get(func.id, ""))
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            base = func.value.id
            methods = self._methods_named(module, func.attr)
            for owner, qualified, cls in methods:
                if base == cls:
                    return owner, qualified
            # `self.m()` names the method of the class it is called in, which
            # this lookup cannot see: it resolves only when one class here
            # defines `m`, and is left to the callers' untyped-method reading
            # when several do.
            if base in ("self", "cls") and len({cls for _owner, _qualified, cls in methods}) == 1:
                return methods[0][0], methods[0][1]
            other = self.aliases[module].get(base, "")
            if other:
                return self.follow(f"{other}.{func.attr}")
        if isinstance(func, ast.Attribute):
            # `Outer.Inner.m()`: a method of a class in a class, as spelled.
            parts, value = [func.attr], func.value
            while isinstance(value, ast.Attribute):
                parts.append(value.attr)
                value = value.value
            if isinstance(value, ast.Name) and (module, ".".join([value.id, *reversed(parts)])) in self.defs:
                return module, ".".join([value.id, *reversed(parts)])
            dotted = qualified_name(func, self.aliases[module])
            return self.follow(dotted) if dotted else None
        return None

    def project_name(self, name: str, module: str):
        """(owning module, name) when `name`, as `module` sees it, is one of
        a project module's own names: a top-level function or assigned
        object of `module`, a class it defines at any depth (`_class_names`),
        or a name it imports from a project module. None for anything else
        (the standard library, a local)."""
        if (module, name) in self.defs or name in self.globals.get(module, ()) or (
            name in self.class_names.get(module, {})
        ):
            return module, name
        imported = self.aliases[module].get(name)
        if not imported:
            return None
        if self._path(imported) is not None:
            return imported, ""
        owner, _, leaf = imported.rpartition(".")
        if owner and self._path(owner) is not None:
            return owner, leaf
        return None

    def _is_data(self, owner: str, name: str) -> bool:
        """EVERY module-level binding of `name` in `owner` (`_module_bindings`)
        is a LITERAL that `ast.literal_eval` accepts, so it holds constants
        only (a display holding a call or a name, which runs at import, is
        not). A name bound in any other way as well (a call, an augmented
        assignment, a loop target, an import, an `except ... as` or `match`
        capture, a `global` assignment in a function) is not data, whichever
        binding comes last. A built object (a compiled pattern, a logger, a
        context variable, a class instance) is never data: a method called on
        one is reported."""
        import ast

        if not self.load(owner):
            return False
        values = self.bindings.get(owner, {}).get(name, [])

        def literal(value):
            try:
                ast.literal_eval(value)
            except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
                return False
            return True

        return bool(values) and all(value is not None and literal(value) for value in values)

    def _owner_class(self, module: str, function):
        """The qualified name of the class of `module`, at any depth
        (`Outer.Inner`), whose body defines `function`, or defines the
        definition a merged `function` was made from (`_both_definitions`)."""
        written = getattr(function, "written_as", function)
        for classes in self.class_names.get(module, {}).values():
            for name, node in classes.items():
                if any(item is written for item in node.body):
                    return name
        return None

    @staticmethod
    def _bindings(scope, name=None, attribute=None) -> list:
        """Every binding in `scope` (walked whole, nested functions included)
        of the local `name`, or of `<receiver>.<attr>` for `attribute` =
        (receiver, attr), as (kind, expression):
        - "value": bound to the expression itself (`=`, an annotated `=`,
          `:=`, or an element of a same-length tuple or list display);
        - "from": bound to something derived from the expression (an
          augmented `+=`, a loop or comprehension element, a `with ... as`
          result, an unpacked part, an `except T as` exception of the type
          `T`, a `match` capture of the subject);
        - "param": a parameter of `scope` or of a function or lambda inside it;
        - "import" and "global": an import, or a `global`/`nonlocal`
          declaration;
        - "unknown": any other binding (a nested `def` or `class`, an
          `except` with no type)."""
        import ast

        found = []

        def hit(target):
            if name is not None:
                return isinstance(target, ast.Name) and target.id == name
            receiver, attr = attribute
            return (
                isinstance(target, ast.Attribute) and target.attr == attr
                and isinstance(target.value, ast.Name) and target.value.id == receiver
            )

        def unpack(target, expression, kind):
            if hit(target):
                found.append((kind, expression))
            elif isinstance(target, ast.Starred):
                unpack(target.value, expression, "from")
            elif isinstance(target, (ast.Tuple, ast.List)):
                paired = (
                    kind == "value" and isinstance(expression, (ast.Tuple, ast.List))
                    and len(expression.elts) == len(target.elts)
                    and not any(isinstance(e, ast.Starred) for e in [*target.elts, *expression.elts])
                )
                for index, element in enumerate(target.elts):
                    if paired:
                        unpack(element, expression.elts[index], "value")
                    else:
                        unpack(element, expression, "from")

        for sub in _binding_nodes(scope):
            if isinstance(sub, ast.Assign):
                for target in sub.targets:
                    unpack(target, sub.value, "value")
            elif isinstance(sub, (ast.AnnAssign, ast.NamedExpr)):
                if sub.value is not None:
                    unpack(sub.target, sub.value, "value")
            elif isinstance(sub, ast.AugAssign):
                unpack(sub.target, sub.value, "from")
            elif isinstance(sub, (ast.For, ast.AsyncFor, ast.comprehension)):
                unpack(sub.target, sub.iter, "from")
            elif isinstance(sub, (ast.With, ast.AsyncWith)):
                for item in sub.items:
                    if item.optional_vars is not None:
                        unpack(item.optional_vars, item.context_expr, "from")
            elif name is None:
                continue
            elif isinstance(sub, ast.ExceptHandler):
                if sub.name == name:
                    found.append(("from", sub.type) if sub.type is not None else ("unknown", None))
            elif isinstance(sub, ast.Match):
                for case in sub.cases:
                    for pattern in ast.walk(case.pattern):
                        if (
                            isinstance(pattern, (ast.MatchAs, ast.MatchStar)) and pattern.name == name
                        ) or (isinstance(pattern, ast.MatchMapping) and pattern.rest == name):
                            found.append(("from", sub.subject))
            elif isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                if sub is not scope and getattr(sub, "name", None) == name:
                    found.append(("unknown", None))
                arguments = sub.args
                every = [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs,
                         *(extra for extra in (arguments.vararg, arguments.kwarg) if extra)]
                if any(argument.arg == name for argument in every):
                    found.append(("param", None))
            elif isinstance(sub, ast.ClassDef):
                if sub.name == name:
                    found.append(("unknown", None))
            elif isinstance(sub, (ast.Import, ast.ImportFrom)):
                for alias in sub.names:
                    bound = alias.asname or (
                        alias.name.split(".")[0] if isinstance(sub, ast.Import) else alias.name
                    )
                    if bound == name:
                        found.append(("import", None))
            elif isinstance(sub, (ast.Global, ast.Nonlocal)):
                if name in sub.names:
                    found.append(("global", None))
        return found

    def instance_method(self, call, module: str, function) -> str:
        """How the census treats a method called on an object it cannot name
        at the call: a LOCAL of `function` (`reader = make(); reader.read()`)
        or an attribute of `self` (`self.reader.read()`). A method
        `instance_target` follows into a class never reaches this rule, and
        this rule follows none.

        "skip" (not this rule's to report): a local that is a parameter only
        (a method on a parameter `parameter_class` cannot type is not
        covered), a name the module rule
        reads (an import, a `global`, a module-level or builtin name with no
        binding here), or a local whose every binding (`_bindings`, every
        form) is a parameter or a value proved to be a standard-library one
        (`_foreign_value`). "report" for everything else: any method on an
        attribute of `self`, a local with any binding that is not proved (a
        project class build included), and a name with no binding the census
        can see."""
        import ast
        import builtins

        func = call.func
        if not isinstance(func, ast.Attribute) or function is None:
            return "skip"
        owner = func.value
        arguments = function.args.posonlyargs + function.args.args
        if (
            isinstance(owner, ast.Attribute) and isinstance(owner.value, ast.Name)
            and arguments and owner.value.id == arguments[0].arg
            and self._owner_class(module, function) is not None
        ):
            return "report"
        if not isinstance(owner, ast.Name):
            return "skip"
        found = self._bindings(function, name=owner.id)
        kinds = {kind for kind, _expression in found}
        if "global" in kinds or (found and kinds == {"import"}):
            return "skip"
        if not found:
            known = (
                self.project_name(owner.id, module) is not None
                or owner.id in self.aliases[module] or hasattr(builtins, owner.id)
            )
            return "skip" if known else "report"
        if all(
            kind == "param" or (
                kind in ("value", "from") and expression is not None
                and self._foreign_value(expression, module, function, frozenset(), parameters=True)
            )
            for kind, expression in found
        ):
            return "skip"
        return "report"

    def _produced_by_project(self, value, module: str) -> bool:
        """`value` is made by one of the project's own names: a call whose
        callee, followed through attributes, subscripts and inner calls,
        starts at a project name, or such a name itself. Not one: the result
        of a method called directly on a module-level literal table
        (`_is_data`), which is a standard-library value."""
        import ast

        if (
            isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute)
            and isinstance(value.func.value, ast.Name)
        ):
            owned = self.project_name(value.func.value.id, module)
            if owned is not None and owned[1] and self._is_data(*owned):
                return False
        head = value
        while isinstance(head, (ast.Attribute, ast.Subscript, ast.Call)):
            head = head.func if isinstance(head, ast.Call) else head.value
        return isinstance(head, ast.Name) and self.project_name(head.id, module) is not None

    _STDLIB_TYPES = frozenset({
        "str", "bytes", "bool", "int", "float", "dict", "list", "tuple", "set", "frozenset",
        "None", "Path", "PurePath", "Optional", "Union", "Dict", "List", "Tuple", "Set",
        "FrozenSet", "Match", "re.Match", "Pattern", "re.Pattern",
    })

    def _stdlib_annotation(self, annotation) -> bool:
        """`annotation` names only builtin and standard-library value types
        (`str`, `Optional[Path]`, `dict`, `re.Match[str]`), as code or as a
        string."""
        import ast

        def stdlib(node) -> bool:
            # A string is read as the annotation it spells, at any depth
            # (`Optional['PACTMemory']` names a project class); a dotted name
            # is judged whole, so `re` in `re.Match` is not a name of its own.
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                try:
                    return stdlib(ast.parse(node.value, mode="eval").body)
                except SyntaxError:
                    return False
            if isinstance(node, ast.Constant):
                return node.value is None
            if isinstance(node, ast.Name):
                return node.id in self._STDLIB_TYPES
            if isinstance(node, ast.Attribute):
                return ast.unparse(node) in self._STDLIB_TYPES
            if isinstance(node, ast.Subscript):
                return stdlib(node.value) and stdlib(node.slice)
            if isinstance(node, (ast.Tuple, ast.List)):
                return all(stdlib(item) for item in node.elts)
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
                return stdlib(node.left) and stdlib(node.right)
            return False

        return annotation is not None and stdlib(annotation)

    # PROJECT FUNCTIONS WHOSE RESULT IS THEIR CALLABLE ARGUMENT'S RESULT: the
    # (module, def), the argument's position and its keyword. A call of one
    # is a standard-library value exactly when that argument is a lambda with
    # no parameters whose body `_foreign_value` proves, evaluated in the
    # calling function, or a function passed by name whose returns it proves
    # (`_named_runner_result`). Inside a pass, a later asker of the same
    # question gets the first asker's result, not its own runner's: the typing
    # holds because each question has one runner
    # (`test_each_git_question_has_one_runner`).
    # `test_a_result_passing_function_returns_its_run_result` holds each entry
    # to that contract.
    _RETURNS_ITS_ARGUMENT = {("shared.git_helpers", "answered_once"): (1, "run")}

    def _argument_result(self, call, module: str, function, seen, depth: int, parameters: bool):
        """True when `call` reaches a `_RETURNS_ITS_ARGUMENT` function and
        its callable argument is a parameterless lambda whose body is a
        standard-library value, or a function passed by name whose returns
        are (`_named_runner_result`); False when it reaches one otherwise;
        None when it reaches none."""
        import ast

        target = self.target(call, module)
        if target not in self._RETURNS_ITS_ARGUMENT:
            return None
        rule = self._RETURNS_ITS_ARGUMENT[target]
        position, keyword = rule
        given = [kw.value for kw in call.keywords if kw.arg == keyword]
        argument = given[0] if given else call.args[position] if len(call.args) > position else None
        if isinstance(argument, ast.Name):
            return self._named_runner_result(argument, module, function, seen, depth, parameters)
        if not isinstance(argument, ast.Lambda):
            return False
        lambda_arguments = argument.args
        if (lambda_arguments.posonlyargs or lambda_arguments.args or lambda_arguments.kwonlyargs
                or lambda_arguments.vararg or lambda_arguments.kwarg):
            return False
        return self._foreign_value(argument.body, module, function, seen, depth + 1, parameters)

    def _named_runner_result(self, name, module: str, function, seen, depth: int, parameters: bool) -> bool:
        """A function passed by name as the callable argument of a
        `_RETURNS_ITS_ARGUMENT` function: True when it is a def of the calling
        function (the only binding of the name there, directly in its body,
        with no parameters and no decorator) whose body is a docstring and
        returns, each return value proved in the calling function, the scope
        it reads (`git_helpers.run_git`'s `run`); or a project function with no
        parameters that `returns_foreign`. False for anything else: a def that
        binds a local, takes a parameter, is decorated or has no return value,
        a name with another binding, or a name the census cannot resolve."""
        import ast

        def bare(definition):
            arguments = definition.args
            return not (arguments.posonlyargs or arguments.args or arguments.kwonlyargs
                        or arguments.vararg or arguments.kwarg or definition.decorator_list)

        if function is not None and self._bindings(function, name.id):
            own, pending = [], list(function.body)
            while pending:
                item = pending.pop()
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == name.id:
                    own.append(item)
                elif not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                    pending.extend(ast.iter_child_nodes(item))
            if len(own) != 1 or self._bindings(function, name.id) != [("unknown", None)]:
                return False
            definition = own[0]
            if not isinstance(definition, ast.FunctionDef) or not bare(definition):
                return False
            statements = [
                statement for statement in definition.body
                if not (isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant)
                        and isinstance(statement.value.value, str))
            ]
            if not statements or not all(
                isinstance(statement, ast.Return) and statement.value is not None for statement in statements
            ):
                return False
            return all(
                self._foreign_value(statement.value, module, function, seen, depth + 1, parameters)
                for statement in statements
            )
        target = self.refers_to(name, module)
        if target is None or target not in self.defs or not bare(self.defs[target]):
            return False
        return self.returns_foreign(target, seen)

    def returns_foreign(self, target, seen=frozenset()) -> bool:
        """PROVED: every value the project function `target` returns is a
        standard-library value, so methods called on its result run no
        project code. Each `return` expression must be `_foreign_value`, a
        function with no return value returns None, and a call into another
        project function must satisfy this in turn (cycles fail)."""
        import ast

        if target in seen or target not in self.defs:
            return False
        node = self.defs[target]
        returns, pending = [], list(node.body)
        while pending:
            item = pending.pop()
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            if isinstance(item, ast.Return):
                returns.append(item.value)
            pending.extend(ast.iter_child_nodes(item))
        return all(
            value is None or self._foreign_value(value, target[0], node, seen | {target})
            for value in returns
        )

    def _foreign_value(
        self, value, module: str, function, seen, depth: int = 0, parameters: bool = False
    ) -> bool:
        """`value`, evaluated in `function`, is a standard-library value:
        a literal; an f-string, comparison or boolean test; a parameter
        annotated with standard-library types (any parameter, with
        `parameters`); an operator, subscript, attribute or conditional over
        such values; a local whose every binding (`_bindings`, in any form)
        is or derives from one (a name declared `global` counts its module
        bindings too); a builtin or a module imported from outside the project; a
        module object that is data (`_is_data`); a call of a non-project
        callable (`json.loads(text)`, `p.strip()`) whose receiver is one and
        whose arguments name no project function, class or non-data object
        (a project callable passed in could run); a method of a data object;
        or a call into a project function that `returns_foreign`, or of a
        `_RETURNS_ITS_ARGUMENT` function whose callable argument is a
        parameterless lambda with a proved body. Anything else, a project
        class build or an unannotated parameter included, is not proved."""
        import ast

        if depth > 12:
            return False

        def again(inner):
            return self._foreign_value(inner, module, function, seen, depth + 1, parameters)

        try:
            ast.literal_eval(value)
            return True
        except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
            pass
        if isinstance(value, (ast.JoinedStr, ast.Compare)):
            return True
        if isinstance(value, ast.BoolOp):
            return all(again(item) for item in value.values)
        if isinstance(value, ast.UnaryOp):
            return again(value.operand)
        if isinstance(value, ast.BinOp):
            return again(value.left) and again(value.right)
        if isinstance(value, ast.IfExp):
            return again(value.body) and again(value.orelse)
        if isinstance(value, (ast.Subscript, ast.Attribute, ast.Starred)):
            return again(value.value)
        if isinstance(value, (ast.Tuple, ast.List, ast.Set)):
            return all(again(item) for item in value.elts)
        if isinstance(value, ast.Dict):
            return all(again(item) for item in [*value.keys, *value.values] if item is not None)
        if isinstance(value, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            made = [value.key, value.value] if isinstance(value, ast.DictComp) else [value.elt]
            return all(again(item) for item in made)
        if isinstance(value, ast.Name):
            arguments = function.args
            parameter = None
            for argument in arguments.posonlyargs + arguments.args + arguments.kwonlyargs:
                if argument.arg == value.id:
                    parameter = parameters or self._stdlib_annotation(argument.annotation)
            found = self._bindings(function, name=value.id)
            if parameter is not None and (
                    not parameter or all(kind == "param" for kind, _expression in found)):
                return parameter
            # A rebound parameter holds what each binding does, its argument
            # among them: every binding is proved below.
            if found:
                # A binding that reads the name itself (`path = path.resolve()`)
                # is proved on the assumption under test; every other binding
                # must still be proved, so a project value cannot enter.
                key = ("name", id(function), value.id)
                if key in seen:
                    return True
                sources = []
                for kind, expression in found:
                    if kind == "global":
                        outside = self.bindings.get(module, {}).get(value.id, [])
                        if not outside or any(item is None for item in outside):
                            return False
                        sources += outside
                    elif kind in ("value", "from") and expression is not None:
                        sources.append(expression)
                    elif kind == "import":
                        if self.project_name(value.id, module) is not None:
                            return False
                    elif not (kind == "param" and (parameters or parameter)):
                        return False
                return all(
                    self._foreign_value(item, module, function, seen | {key}, depth + 1, parameters)
                    for item in sources
                )
            owned = self.project_name(value.id, module)
            if owned is not None and owned[1] and owned[0] == module:
                return self._is_data(module, value.id)
            if owned is None:
                import builtins
                return hasattr(builtins, value.id) or value.id in self.aliases[module]
            return False
        if isinstance(value, ast.Call):
            passed_through = self._argument_result(value, module, function, seen, depth, parameters)
            if passed_through is not None:
                return passed_through
            target = self.target(value, module)
            if target is not None:
                return self.returns_foreign(target, seen)
            func = value.func
            # A callee bound inside the function (a nested def or class, a
            # local holding a callable) is proved like any other local.
            if isinstance(func, ast.Name) and self._bindings(function, name=func.id) and not again(func):
                return False
            if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
                owned = self.project_name(func.value.id, module)
                if owned is not None and owned[1] and self._is_data(*owned):
                    return True
            if self._produced_by_project(value, module) and not (
                isinstance(func, ast.Attribute) and again(func.value)
            ):
                return False
            receiver = func.value if isinstance(func, ast.Attribute) else None
            passed = [*value.args, *(kw.value for kw in value.keywords)]
            # A project function CALLED inside an argument hands over its
            # result, not itself: its callee name is not counted when it
            # `returns_foreign`.
            called = {
                id(inner.func) for argument in passed for inner in ast.walk(argument)
                if isinstance(inner, ast.Call) and self.target(inner, module) is not None
                and self.returns_foreign(self.target(inner, module), seen)
            }
            hands_project_code = any(
                isinstance(inner, ast.Name) and id(inner) not in called
                and self.project_name(inner.id, module) is not None
                and not (self.project_name(inner.id, module)[1] and self._is_data(*self.project_name(inner.id, module)))
                for argument in passed for inner in ast.walk(argument)
            )
            return (receiver is None or again(receiver)) and not hands_project_code
        return False

    def producer_of(self, call, module: str, function):
        """For a method called on a LOCAL of `function`, the project callee
        whose result some binding of the local holds, spelled as written
        (`find_git_marker`, `PACTMemory._declared_dir_identity`), so an
        unread method names what made its object; None otherwise."""
        import ast

        func = call.func
        if not (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)) or function is None:
            return None
        producers = sorted({
            _callee_text(expression.func)
            for _kind, expression in self._bindings(function, name=func.value.id)
            if isinstance(expression, ast.Call) and self._produced_by_project(expression, module)
        })
        return " or ".join(producers) if producers else None

    def unread_call(self, call, module: str, function=None) -> bool:
        """A call the census cannot read: its callee is reached through one
        of the project's own names (`project_name`) and does not resolve to a
        project function. The callee is followed through attributes,
        subscripts and inner calls to the name it starts from. Read, and so
        not reported: a call that resolves to a function, and a method
        called directly on a module-level literal (`_is_data`). A method on a
        local or a `self` attribute follows `instance_method`. Everything
        else through a project name is reported: every build of a project
        class (same module or imported, whatever the class defines), a
        method of a compiled pattern, a logger or a context variable, an
        instance's method, and a function pulled from a table."""
        import ast

        if self.target(call, module) is not None or self.instance_target(call, module, function) is not None:
            return False
        verdict = self.instance_method(call, module, function)
        if verdict != "skip":
            return verdict == "report"
        head, depth = call.func, 0
        while isinstance(head, (ast.Attribute, ast.Subscript, ast.Call)):
            head = head.func if isinstance(head, ast.Call) else head.value
            depth += 1
        if not isinstance(head, ast.Name):
            return False
        owned = self.project_name(head.id, module)
        if owned is None:
            return False
        owner, name = owned
        if depth == 1 and isinstance(call.func, ast.Attribute) and name and self._is_data(owner, name):
            return False
        return True

    def imported_name(self, node, module: str):
        """The dotted name, as written, when `node` loads a module-level name
        of another project module that is not a function: a name bound by
        `from <project module> import NAME`, or `<project module>.NAME` on a
        module imported by name. None for anything else (a function, which
        `references` follows, a submodule, a standard-library name)."""
        import ast

        if not isinstance(getattr(node, "ctx", None), ast.Load):
            return None
        if isinstance(node, ast.Name):
            target = self.aliases[module].get(node.id)
            shown = node.id
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            base = self.aliases[module].get(node.value.id)
            if not base or self._path(base) is None:
                return None
            target = f"{base}.{node.attr}"
            shown = f"{node.value.id}.{node.attr}"
        else:
            return None
        if not target or self._path(target) is not None:
            return None
        owner, _, leaf = target.rpartition(".")
        if not owner or self._path(owner) is None or not self.load(owner):
            return None
        if self.follow(target) is not None or (owner, leaf) in self.defs:
            return None
        return shown

    def class_statement_name(self, expression, module: str) -> bool:
        """Whether a base, keyword value or decorator of a class statement
        (`_class_statement_names`) is reached through one of the project's
        own names (`project_name`, any class the same module defines,
        nested ones included),
        followed through attribute, subscript, call and starred expressions
        to the name it starts from, and does not resolve to a project
        function. Defining the class runs that
        object's code (a base's `__init_subclass__`, a metaclass, a class
        decorator) with no call node, so the name is reported. A project
        function there is followed by `references` like any other use."""
        import ast

        found = self.target(expression, module) if isinstance(expression, ast.Call) else (
            self.refers_to(expression, module)
        )
        if found is not None:
            return False
        head = expression
        while isinstance(head, (ast.Attribute, ast.Subscript, ast.Call, ast.Starred)):
            head = head.func if isinstance(head, ast.Call) else head.value
        return isinstance(head, ast.Name) and self.project_name(head.id, module) is not None

    def own_class_value(self, node, module: str):
        """The qualified names of every class of `module` itself that a
        load of `node`'s name can mean, at any depth (`_class_names`), the
        same-module counterpart of `imported_name`: a class object handed to
        other code (`type(...)`, `types.new_class(...)`, an `isinstance`
        test, a raise, an annotation, a base, keyword or decorator
        expression) can run its hooks with no class statement of its own. A
        name two classes share gives both. None for anything else."""
        import ast

        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and (
                node.id in self.class_names.get(module, {})):
            return sorted(self.class_names[module][node.id])
        return None

    def references(self, node, module: str):
        """Yield (expression, (module, def)) for each call into a project
        function inside `node`, and for each project function used as a
        value there (passed, stored or returned), which is counted as a call
        because the scan cannot see where the value is called. A name the
        function binds as a local is that local, not a project function used
        as a value (`refers_to`)."""
        import ast

        callees, bases = set(), set()
        for sub in ast.walk(node):
            if isinstance(sub, ast.Call):
                callees.add(id(sub.func))
            elif isinstance(sub, ast.Attribute):
                bases.add(id(sub.value))
        function = node if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else None
        for sub in ast.walk(node):
            if isinstance(sub, ast.Call):
                found = self.callee(sub, module, function)
                if found is not None:
                    yield sub.func, found
            elif (
                isinstance(sub, (ast.Name, ast.Attribute)) and isinstance(sub.ctx, ast.Load)
                and id(sub) not in callees and id(sub) not in bases
            ):
                found = self.refers_to(sub, module, function)
                if found is not None:
                    yield sub, found


def _own_class_values(graph, module: str, node, callees: set, annotations: set):
    """(qualified class name, ' in an annotation' when it is one, line) for
    each load in `node` of a class of `module` itself
    (`_DetectionGraph.own_class_value`) that is not the callee of a call,
    wherever it stands: a class base, keyword or decorator expression
    included, so a class inside `type(Cls)`, `*(Cls,)` or `@wrap(Cls)` is
    reported as well as the statement's own head."""
    import ast

    for sub in ast.walk(node):
        if id(sub) in callees:
            continue
        for own in graph.own_class_value(sub, module) or ():
            yield f"{own}{' in an annotation' if id(sub) in annotations else ''}", sub.lineno


def _class_names(tree) -> dict:
    """{simple name: {qualified name: ClassDef}} for every class `tree`
    defines, at any depth: a class in a class body is `Outer.Inner`, one in
    a function is `function.Local`."""
    import ast

    found = {}

    def walk(node, prefix):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                qualified = f"{prefix}{child.name}"
                if isinstance(child, ast.ClassDef):
                    found.setdefault(child.name, {})[qualified] = child
                walk(child, qualified + ".")
            else:
                walk(child, prefix)

    walk(tree, "")
    return found


def _statement_blocks(statement) -> list:
    """The statement lists a compound statement holds: its body, `else` and
    `finally` blocks, its handlers and its `match` cases."""
    blocks = [getattr(statement, field) for field in ("body", "orelse", "finalbody")
              if isinstance(getattr(statement, field, None), list)]
    blocks += [handler.body for handler in getattr(statement, "handlers", ())]
    blocks += [case.body for case in getattr(statement, "cases", ())]
    return blocks


def _class_statement_names(node):
    """(role, expression) for each base, keyword value (`metaclass=`
    included) and decorator of the class statement `node`."""
    return (
        [("base", base) for base in node.bases]
        + [(f"keyword {keyword.arg}", keyword.value) for keyword in node.keywords]
        + [("decorator", decorator) for decorator in node.decorator_list]
    )


def _import_time_code(tree):
    """The code `tree` runs when it is imported, as one function the census
    reads like any other: every module-level statement, class bodies
    included, with each function's body removed (its decorators and
    defaults run at import and are kept). A lambda's body is kept,
    wherever the lambda stands, since a lambda called at import runs it.
    Left out: a
    module-level `if` whose test is exactly `__name__ == "__main__"` and
    which has no `else` branch, since on import `__name__` is the module's
    name. Any other test that mentions `__name__` (reversed operands, an
    `and` or `or`, a variable) and any `else` branch is read."""
    import ast
    import copy

    def main_guard(statement):
        test = getattr(statement, "test", None)
        return (
            isinstance(statement, ast.If) and not statement.orelse
            and isinstance(test, ast.Compare) and len(test.ops) == 1
            and isinstance(test.ops[0], ast.Eq)
            and isinstance(test.left, ast.Name) and test.left.id == "__name__"
            and isinstance(test.comparators[0], ast.Constant)
            and test.comparators[0].value == "__main__"
        )

    body = [statement for statement in copy.deepcopy(tree).body if not main_guard(statement)]
    for statement in body:
        for node in ast.walk(statement):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                node.body = [ast.Pass()]
    # `type_params` (a field of `FunctionDef` since Python 3.12) is given so
    # the built node carries every field its class declares; on 3.12
    # `ast.unparse`, `compile` and `ast.walk` accept the node without it, so
    # no arm fails when it is dropped.
    code = ast.FunctionDef(
        name="<import>",
        args=ast.arguments(posonlyargs=[], args=[], vararg=None, kwonlyargs=[],
                           kw_defaults=[], kwarg=None, defaults=[]),
        body=body or [ast.Pass()], decorator_list=[], returns=None, type_params=[],
    )
    return ast.fix_missing_locations(code)


def _module_bindings(tree) -> dict:
    """{name: [value, ...]}: every binding of a module-level name, in the
    module's own statements (descending into `if`, `try`, `with`, `match`
    and loop bodies, not into a function or class) and in any function that
    declares the name `global`. An assignment to a plain name in module code
    contributes its value; every other binding contributes None: a tuple,
    starred, subscript or attribute target (a store into the object), an
    augmented assignment, a loop or `with` target, a walrus, an `except ...
    as` name, a name a `match` pattern captures, an import, a `def` or
    `class`, and any assignment under `global`."""
    import ast

    found: dict = {}

    def statement(node, only=None):
        def take(target, value=None):
            names = [target] if isinstance(target, ast.Name) else [
                inner for inner in ast.walk(target) if isinstance(inner, ast.Name)
            ]
            for name in names:
                if only is None or name.id in only:
                    plain = only is None and name is target
                    found.setdefault(name.id, []).append(value if plain else None)

        if isinstance(node, ast.Assign):
            for target in node.targets:
                take(target, node.value)
        elif isinstance(node, ast.AnnAssign) and (node.value is not None or only is not None):
            take(node.target, node.value)
        elif isinstance(node, (ast.AugAssign, ast.For, ast.AsyncFor)):
            take(node.target)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if item.optional_vars is not None:
                    take(item.optional_vars)
        elif isinstance(node, (ast.Import, ast.ImportFrom)) and only is None:
            for alias in node.names:
                found.setdefault((alias.asname or alias.name).split(".")[0], []).append(None)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and only is None:
            found.setdefault(node.name, []).append(None)
        elif isinstance(node, ast.ExceptHandler) and node.name and (only is None or node.name in only):
            found.setdefault(node.name, []).append(None)
        elif isinstance(node, ast.Match):
            for case in node.cases:
                for pattern in ast.walk(case.pattern):
                    if isinstance(pattern, (ast.MatchAs, ast.MatchStar)):
                        captured = pattern.name
                    elif isinstance(pattern, ast.MatchMapping):
                        captured = pattern.rest
                    else:
                        captured = None
                    if captured and (only is None or captured in only):
                        found.setdefault(captured, []).append(None)
        # A walrus binds in the scope it runs in, so one inside a function,
        # lambda or class body is not a module-level binding.
        scopes = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
        stack = [] if isinstance(node, scopes) else [node]
        while stack:
            sub = stack.pop()
            if isinstance(sub, ast.NamedExpr):
                take(sub.target)
            stack.extend(child for child in ast.iter_child_nodes(sub) if not isinstance(child, scopes))

    pending = list(tree.body)
    while pending:
        node = pending.pop()
        statement(node)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for field in ("body", "orelse", "finalbody", "handlers"):
            pending.extend(getattr(node, field, None) or [])
        for case in getattr(node, "cases", None) or []:
            pending.extend(case.body)
    for function in ast.walk(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        declared = {name for sub in ast.walk(function) if isinstance(sub, ast.Global) for name in sub.names}
        for sub in ast.walk(function) if declared else ():
            if isinstance(sub, (ast.stmt, ast.ExceptHandler)) and not isinstance(
                sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
            ):
                statement(sub, declared)
    return found


def _callee_text(func) -> str:
    """The callee as written, with the arguments of any call inside it
    shown as `...`, so a condition names the callee and not its arguments."""
    import ast
    import copy

    shown = copy.deepcopy(func)
    for node in ast.walk(shown):
        if isinstance(node, ast.Call) and (node.args or node.keywords):
            node.args, node.keywords = [ast.Name(id="...", ctx=ast.Load())], []
    return ast.unparse(shown)


def _evaluates_to_env(value, aliases: dict, bound) -> bool:
    """`value` evaluates to an environment mapping or function itself: an
    anchor name (`_ENV_MAPPINGS`, `_ENV_FUNCTIONS`, through any import form),
    a name in `bound`, or a branch of a conditional or `or`/`and` that does."""
    import ast

    from fixtures.identity_git import qualified_name

    if isinstance(value, ast.Name) and value.id in bound:
        return True
    if isinstance(value, (ast.Name, ast.Attribute)):
        return (qualified_name(value, aliases) or "") in (_ENV_MAPPINGS | _ENV_FUNCTIONS)
    if isinstance(value, ast.IfExp):
        return _evaluates_to_env(value.body, aliases, bound) or _evaluates_to_env(value.orelse, aliases, bound)
    if isinstance(value, ast.BoolOp):
        return any(_evaluates_to_env(item, aliases, bound) for item in value.values)
    if isinstance(value, ast.NamedExpr):
        return _evaluates_to_env(value.value, aliases, bound)
    return False


def _env_reads(node, module: str, function: str, graph: "_DetectionGraph"):
    """Yield (key node or None, description) for every occurrence of the
    process environment in one function.

    THE ANCHOR is every reference to an environment mapping or function
    (`_ENV_MAPPINGS`, `_ENV_FUNCTIONS`, in any import form) and every name
    bound to one, in the module (`_ENV = os.environ`) or the function (an
    assignment, or a parameter default such as `env=os.environ`; for a pass
    opening, an assignment anywhere in the function that holds the `with`),
    followed to a fixed point. Each occurrence is READ, ACCEPTED or REPORTED:
    - READ: a mapping's subscript, the first argument of a lookup method
      (`_ENV_KEY_METHODS`), the left side of an `in` test, the first
      argument of a function anchor, or each `$NAME`/`${NAME}` of a constant
      `expandvars` template; the key node is yielded (bytes keys decoded);
    - ACCEPTED: the value of a binding that makes a name an anchor, whose
      own uses are checked in turn as a mapping's, and an identity test
      (`env is None`), which reads no variable; nothing is yielded. A name
      bound to an environment FUNCTION (`getenv = os.getenv`) is checked as
      a mapping too, so its call is REPORTED below rather than read;
    - REPORTED: any other occurrence (the mapping copied, iterated, passed
      or spliced; a key or template that is not a constant); None is
      yielded, so the census names it as an unreadable condition."""
    import ast
    import re as regex

    from fixtures.identity_git import qualified_name

    aliases = graph.aliases[module]
    parents = {}
    for parent in ast.walk(node):
        for child in ast.iter_child_nodes(parent):
            parents[id(child)] = parent
    bound = set(graph.env_aliases.get(module, ()))
    bindings = []
    # A pass opening is a part of its function (`_pass_openings`): a name the
    # function binds outside the `with` is the same name inside its block.
    opened_in = getattr(node, "opened_in", None)
    for sub in [*ast.walk(node), *(ast.walk(opened_in) if opened_in is not None else ())]:
        if isinstance(sub, (ast.Assign, ast.AnnAssign)) and sub.value is not None:
            targets = sub.targets if isinstance(sub, ast.Assign) else [sub.target]
            bindings.append(([t.id for t in targets if isinstance(t, ast.Name)], sub.value))
        elif isinstance(sub, ast.NamedExpr):
            bindings.append(([sub.target.id], sub.value))
    arguments = node.args
    positional = arguments.posonlyargs + arguments.args
    for argument, default in zip(positional[len(positional) - len(arguments.defaults):], arguments.defaults):
        bindings.append(([argument.arg], default))
    for argument, default in zip(arguments.kwonlyargs, arguments.kw_defaults):
        if default is not None:
            bindings.append(([argument.arg], default))
    changed = True
    while changed:
        changed = False
        for names, value in bindings:
            if names and _evaluates_to_env(value, aliases, bound) and not set(names) <= bound:
                bound.update(names)
                changed = True
    accepted = set()

    def accept(value):
        if isinstance(value, ast.IfExp):
            accept(value.body)
            accept(value.orelse)
        elif isinstance(value, ast.BoolOp):
            for item in value.values:
                accept(item)
        elif isinstance(value, ast.NamedExpr):
            accept(value.value)
        else:
            accepted.add(id(value))

    for names, value in bindings:
        if names and _evaluates_to_env(value, aliases, bound):
            accept(value)

    def kind(sub):
        if not isinstance(sub, (ast.Name, ast.Attribute)) or not isinstance(sub.ctx, ast.Load):
            return None
        if isinstance(sub, ast.Name) and sub.id in bound:
            return "mapping"
        qualified = qualified_name(sub, aliases) or ""
        if qualified in _ENV_MAPPINGS:
            return "mapping"
        if qualified in _ENV_FUNCTIONS:
            return qualified
        return None

    def as_text(key):
        if isinstance(key, ast.Constant) and isinstance(key.value, bytes):
            text = ast.Constant(value=key.value.decode("utf-8", "replace"))
            return ast.copy_location(text, key)
        return key

    for sub in ast.walk(node):
        anchor = kind(sub)
        if anchor is None or id(sub) in accepted:
            continue
        parent = parents.get(id(sub))
        shown = ast.unparse(parent if parent is not None else sub)
        if isinstance(parent, ast.Compare) and all(isinstance(op, (ast.Is, ast.IsNot)) for op in parent.ops):
            continue
        if anchor == "mapping":
            key = None
            if isinstance(parent, ast.Attribute) and parent.attr in _ENV_KEY_METHODS:
                call = parents.get(id(parent))
                if isinstance(call, ast.Call) and call.func is parent and call.args:
                    key = call.args[0]
            elif isinstance(parent, ast.Subscript) and parent.value is sub:
                key = parent.slice
            elif isinstance(parent, ast.Compare) and sub in parent.comparators and all(
                isinstance(op, (ast.In, ast.NotIn)) for op in parent.ops
            ):
                key = parent.left
            yield as_text(key), shown
            continue
        call = parent if isinstance(parent, ast.Call) and parent.func is sub else None
        first = call.args[0] if call is not None and call.args else None
        if anchor != "os.path.expandvars":
            yield as_text(first), shown
            continue
        template = as_text(first)
        if not (isinstance(template, ast.Constant) and isinstance(template.value, str)):
            yield None, shown
            continue
        for match in regex.finditer(r"\$(?:(\w+)|\{([^}]*)\})", template.value):
            name = ast.Constant(value=match.group(1) or match.group(2))
            yield ast.copy_location(name, template), shown


def _pass_with_statements(tree, setups) -> list:
    """[(owner name, owner def, [with statements])] for every function or
    method of the parsed module `tree` (a top-level def, or a method of a
    top-level class) holding a `with` or `async with`, at any depth, one of
    whose items calls a name in `setups` by name or attribute. This is the
    set of pass openings `_pass_openings` reads and the pass-entry ban
    (`_pass_entry_problems`) admits."""
    import ast

    owners = [(node.name, node) for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
    owners += [
        (f"{node.name}.{item.name}", item) for node in tree.body if isinstance(node, ast.ClassDef)
        for item in node.body if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    found = []
    for name, function in owners:
        statements = [
            node for node in ast.walk(function)
            if isinstance(node, (ast.With, ast.AsyncWith)) and any(
                isinstance(item.context_expr, ast.Call)
                and (getattr(item.context_expr.func, "id", None)
                     or getattr(item.context_expr.func, "attr", None)) in setups
                for item in node.items
            )
        ]
        if statements:
            found.append((name, function, statements))
    return found


def _table_written(graph, module: str, name: str) -> bool:
    """Whether code of `module`, at import or in any of its functions
    (wherever the module defines them: `_DetectionGraph.load`), writes
    into its module-level table `name` after the display that binds it, or
    could: an item assignment or deletion, an augmented assignment, or a
    writer method (`_CONTAINER_WRITERS`, `update` and `setdefault` among
    them); and, failing closed, the table handed to any call
    (`dict.update(T, ...)`, a helper) or bound to another name (an alias)."""
    import ast

    scopes = [graph.import_time.get(module)] + [node for (owner, _qualified), node in graph.defs.items()
                                                if owner == module]
    for scope in scopes:
        for node in ast.walk(scope) if scope is not None else ():
            if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign, ast.Delete)):
                targets = node.targets if isinstance(node, (ast.Assign, ast.Delete)) else [node.target]
                for target in targets:
                    if isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name) and (
                            target.value.id == name):
                        return True
                    if isinstance(node, ast.AugAssign) and isinstance(target, ast.Name) and target.id == name:
                        return True
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and (
                    node.func.attr in _CONTAINER_WRITERS or node.func.attr in ("update", "setdefault")) and (
                    isinstance(node.func.value, ast.Name) and node.func.value.id == name):
                return True
            if isinstance(node, ast.Call) and any(
                    isinstance(item, ast.Name) and item.id == name
                    for item in [*node.args, *(keyword.value for keyword in node.keywords)]):
                return True
            if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and isinstance(
                    node.value, ast.Name) and node.value.id == name:
                return True
    return False


def _table_callees(graph, module: str, function, call):
    """The project functions a call of a LOCAL of `function` can reach, when
    every binding of that local (`_DetectionGraph._bindings`) is a project
    function (`run = _reader`) or looks one up in a module-level dict
    display of project functions (`handler = _COMMANDS.get(args.command)`,
    or `_COMMANDS[...]`), each value of which resolves (`refers_to`), with
    a `.get` default that resolves too, every module-level binding of the
    table is that display, and no code writes into it (`_table_written`). None when the
    call is not of a local; [] when it is of a local the census cannot
    resolve this way, which `route_inputs` reports."""
    import ast
    import builtins

    func = call.func
    if not isinstance(func, ast.Name):
        return None
    found = graph._bindings(function, name=func.id)
    # A local the function binds is a local even when it shadows a module
    # name, an import or a builtin of the same name.
    shadows = any(kind not in ("import", "global") for kind, _expression in found)
    if not shadows and (graph.project_name(func.id, module) is not None or (
            func.id in graph.aliases[module] or hasattr(builtins, func.id))):
        return None
    if not found:
        return None
    targets = []
    for kind, expression in found:
        if kind == "value" and isinstance(expression, (ast.Name, ast.Attribute)) and (
                graph.refers_to(expression, module) is not None):
            targets.append(expression)  # `run = _reader`: the function itself
            continue
        getter = (kind == "value" and isinstance(expression, ast.Call) and isinstance(expression.func, ast.Attribute)
                  and expression.func.attr == "get")
        lookup = expression.func.value if getter else (
            expression.value if kind == "value" and isinstance(expression, ast.Subscript) else None)
        values = graph.bindings[module].get(lookup.id, []) if isinstance(lookup, ast.Name) else []
        if not values or not all(isinstance(value, ast.Dict) for value in values) or any(
                value is not values[0] for value in values) or _table_written(graph, module, lookup.id):
            return []
        if getter:
            # `.get(key, default)`: the default is a callee too.
            default = [*expression.args[1:2], *(item.value for item in expression.keywords if item.arg == "default")]
            for value in default:
                if not (isinstance(value, ast.Constant) and value.value is None):
                    if graph.refers_to(value, module) is None:
                        return []
                    targets.append(value)
        for value in values[0].values:
            if value is None or graph.refers_to(value, module) is None:
                return []
            targets.append(value)
    return targets


def _unresolved_opening_locals(graph) -> list:
    """[(condition, site)] for each call in a pass opening of a local that
    `_table_callees` cannot resolve, which `route_inputs` reports."""
    return [
        (("call", f"<call of a local no table resolves {module}: {_callee_text(call.func)}>"),
         f"{module}.py:{call.lineno}")
        for (module, _name), calls in graph.opening_locals.items() for call, targets in calls if not targets
    ]


def _package_parts(relative) -> tuple:
    """The dotted-name parts of a module file under a root: an `__init__.py`
    is its package (`shared/__init__.py` is `shared`); the root's own
    `__init__.py` keeps that name."""
    parts = relative.with_suffix("").parts
    return parts[:-1] if parts[-1] == "__init__" and len(parts) > 1 else parts


def _pass_openings(graph) -> dict:
    """Each place a memory script or a hook opens a pass, as a read root: for
    every function or method of a module in `SCRIPTS` or `hooks/` with a
    `with` whose item calls one of `PASS_SETUPS` (by name or attribute), a
    def named `<function> <pass opening>` in `graph.defs` holding every item
    of those `with` statements and the block each one runs, whose own reads
    the census reports. A call in the block of a local bound before the
    `with` is read as a call of each function `_table_callees` resolves it
    to (`cli.main`'s `handler`, every command in `_COMMANDS`); one it
    cannot resolve is kept in `graph.opening_locals` and reported. The rest
    of the function, such as `cli.main`'s argument parsing, is not part of
    the opening. Returns {key: the part of the opening whose calls are followed}:
    the items and block in a memory script; the items alone in a hook, whose
    block calls the hook command's own work (`backlog.main`'s `_main`). Each
    project class an item builds goes in `graph.opening_classes` with every
    method it defines, since `with` runs its code with no call node.
    `_pass_entry_problems` holds production code to entering a pass only
    this way."""
    import ast

    import copy

    setups = {name for _module, name in PASS_SETUPS}
    openings = {}
    graph.opening_classes, graph.opening_locals = {}, {}
    hooks = PLUGIN_ROOT / "hooks"
    sources = [(path, path.stem, True) for path in sorted(SCRIPTS.glob("*.py"))]
    # A package's `__init__.py` is read under the package's own name.
    sources += [(path, ".".join(_package_parts(path.relative_to(hooks))), False)
                for path in sorted(hooks.rglob("*.py"))]
    for path, module, memory_script in sources:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for name, function, statements in _pass_with_statements(tree, setups):
            items = [ast.Expr(value=item.context_expr) for node in statements for item in node.items]
            body = [statement for node in statements for statement in node.body]
            if not graph.load(module):
                continue
            # A module is read by its name (`_DetectionGraph._path`), and a
            # root's own `__init__.py` shares the name `__init__` with every
            # other root's: an opening there would be read against whichever
            # file the name finds first.
            assert graph._files[module] == path, (
                f"{path} opens a pass, and its module name {module!r} names {graph._files[module]}"
            )

            def opening_def(statements):
                made = ast.FunctionDef(
                    name=f"{name} <pass opening>", args=function.args, decorator_list=[], returns=None,
                    type_params=[], body=statements,
                )
                # `_env_reads` takes the environment aliases the function binds
                # outside the `with` from here.
                made.opened_in = function
                return ast.copy_location(made, function)

            key = (module, f"{name} <pass opening>")
            # A call of a local bound before the `with` (`cli.main`'s `handler`) is
            # read as a call of each function its table holds; one the census cannot
            # resolve is reported (`graph.opening_locals`).
            resolved = []
            for statement in body:
                for call in [node for node in ast.walk(statement) if isinstance(node, ast.Call)]:
                    targets = _table_callees(graph, module, function, call)
                    if targets is None:
                        continue
                    graph.opening_locals.setdefault(key, []).append((call, targets))
                    resolved += [ast.copy_location(ast.Expr(value=ast.copy_location(
                        ast.Call(func=copy.deepcopy(target), args=call.args, keywords=call.keywords), call)), call)
                        for target in targets]
            graph.defs[key] = opening_def(items + body + resolved)
            openings[key] = opening_def(items + body + resolved if memory_script else items)
            for item in items:
                built = item.value.func if isinstance(item.value, ast.Call) else None
                owned = graph.project_name(built.id, module) if isinstance(built, ast.Name) else None
                if owned is None or not owned[1] or not graph.load(owned[0]):
                    continue
                node = graph.classes.get(owned[0], {}).get(owned[1])
                if node is not None:
                    graph.opening_classes[owned] = [
                        (owned[0], f"{owned[1]}.{method.name}") for method in node.body
                        if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef))
                    ]
    return openings


_STORE_READ = "def read_row():\n    return 'row'\n\n"


_ASK = "def ask():\n    return run(['git', '-C', "


def _traced_rows(tmp_path, monkeypatch, source):
    """(source names the trace reaches, unresolved) for the `run` call in
    `ask` of a scratch module holding `source` (`_traced_sources`)."""
    import ast
    import sys

    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "m.py").write_text("import operator\nfrom subprocess import run\n\n" + _STORE_READ + source)
    monkeypatch.setattr(sys.modules[__name__], "_PROJECT_ROOTS", (tmp_path, PLUGIN_ROOT / "hooks"))
    graph = _DetectionGraph()
    assert graph.load("pkg.m")
    key = next(key for key in graph.defs if key[1].rpartition(".")[2] == "ask")
    asking = graph.defs[key]
    question = next(node for node in ast.walk(asking) if isinstance(node, ast.Call)
                    and ast.unparse(node.func) == "run")
    unresolved = []
    found = _traced_sources(graph, [("pkg.m", asking, argument) for argument in question.args], unresolved)
    return {ast.unparse(call.func) for _owner, call in found}, [why for _where, why, _origin in unresolved]


def _paragraph(doc: str, heading: str) -> str:
    """The paragraph of the whitespace-joined `doc` that opens with
    `heading`, up to the next list heading (`NOT COVERED`,
    `ADVERSARIAL-ONLY`, `LIMITS`) or the end."""
    import re

    start = doc.index(heading)
    rest = doc[start + len(heading):]
    following = re.search(r"\b(NOT COVERED|ADVERSARIAL-ONLY|LIMITS)\b", rest)
    return doc[start:start + len(heading) + (following.start() if following else len(rest))]


def _function_table(graph, owner: str, node) -> bool:
    """Whether `node` names a module-level dict display of `owner`, bound
    once, whose every value names a function `owner` defines: a command
    table such as the CLI's, from which no class can be built."""
    import ast

    if not (isinstance(node, ast.Name) and len(graph.bindings.get(owner, {}).get(node.id, ())) == 1):
        return False
    if _table_written(graph, owner, node.id):
        return False
    table = graph.values.get(owner, {}).get(node.id)
    return isinstance(table, ast.Dict) and bool(table.values) and all(
        isinstance(value, ast.Name) and (owner, value.id) in graph.defs
        and value.id not in graph.classes.get(owner, {})
        for value in table.values
    )


class _LOOP_ITEM:
    """A loop or comprehension variable, as `_computed_callee_calls` binds it."""


def _computed_callee_calls(graph) -> list:
    """`module.py:line` and source for each call with a positional argument
    whose callee is computed: a subscript (`KINDS[k](x)`), the result of
    another call (`getattr(m, "Found")(x)`), or a local the same function
    binds to either (`maker = KINDS[k]; maker(x)`), by a tuple target too
    (`_, maker = 0, KINDS[k]`; a name unpacked from anything but a display
    of the same length is an item of it, unless it is a project function's
    result whose every `return` puts an imported project function at that
    place) or through another local (`build = maker`),
    a conditional or boolean
    choice (`(A if c else B)(x)`, `(T.get(k) or A)(x)`), or a loop or
    comprehension variable (`for f in T.values(): f(x)`), in any def or
    module-level code of the loaded graph. `_field_values` cannot see which
    class such a call builds, so a field it fills by position is not read.
    A lookup in a function table (`_function_table`) is not counted, through
    a subscript or `.get`: it holds no class."""
    import ast

    methods = {name.rpartition(".")[2] for _owner, name in graph.defs if "." in name}

    def chosen(owner, part) -> bool:
        # A branch of a choice that can build a project class: a computed
        # callee, a name that is not one of the module's functions, or an
        # attribute of a project module's name that names no project method.
        # A method of a local or parameter (`budget.spend`) builds none.
        if isinstance(part, ast.Lambda):
            return False
        if isinstance(part, ast.Name):
            return (owner, part.id) not in graph.defs or part.id in graph.classes.get(owner, {})
        if isinstance(part, ast.Attribute):
            return part.attr not in methods and isinstance(part.value, ast.Name) and (
                graph.project_name(part.value.id, owner) is not None)
        return computed(owner, part)

    def computed(owner, value) -> bool:
        if isinstance(value, (ast.IfExp, ast.BoolOp)):
            # `(A if c else B)(x)`, `(T.get(k) or A)(x)`: the callee is chosen
            # where it is called, so a choice that can be a class is counted.
            return any(chosen(owner, part) for part in (
                [value.body, value.orelse] if isinstance(value, ast.IfExp) else value.values))
        if isinstance(value, _LOOP_ITEM):
            return True
        if isinstance(value, ast.Subscript):
            return not _function_table(graph, owner, value.value)
        if isinstance(value, ast.Call):
            func = value.func
            return not (isinstance(func, ast.Attribute) and func.attr == "get"
                        and _function_table(graph, owner, func.value))
        return False

    def returns_function(owner, value, place, count) -> bool:
        # `check, _ = _impl()`: the name at `place` holds a function when
        # `_impl` is a project function whose every `return` is a display of
        # `count` names and the one at `place` is bound there only by a
        # `from` import of a project function.
        target = graph.refers_to(value.func, owner) if isinstance(value, ast.Call) else None
        if target is None:
            return False
        function, path = graph.defs[target], graph._files[target[0]]
        package = target[0].split(".")[:-1] if path.name != "__init__.py" else target[0].split(".")
        returned = [sub.value for sub in ast.walk(function) if isinstance(sub, ast.Return)]
        names = set()
        for display in returned:
            if not (isinstance(display, ast.Tuple) and len(display.elts) == count
                    and isinstance(display.elts[place], ast.Name)):
                return False
            names.add(display.elts[place].id)
        for name in names:
            sources = []
            for sub in ast.walk(function):
                if isinstance(sub, ast.Name) and sub.id == name and not isinstance(sub.ctx, ast.Load):
                    return False
                base = (_relative_base(package, sub.level) if sub.level else []) if isinstance(sub, ast.ImportFrom) else None
                if base is not None:
                    origin = ".".join([*base, *([sub.module] if sub.module else [])])
                    sources += [f"{origin}.{alias.name}" for alias in sub.names if (alias.asname or alias.name) == name]
            found_all = sources and all(graph.follow(source) is not None for source in sources)
            if not found_all or any("." in graph.follow(source)[1] for source in sources):
                return False
        return bool(names)

    found = []
    scopes = [(owner, node) for (owner, _name), node in graph.defs.items()]
    scopes += list(graph.import_time.items())
    for owner, node in scopes:
        locals_ = {}
        for statement in ast.walk(node):
            targets = (
                statement.targets if isinstance(statement, ast.Assign)
                else [statement.target] if isinstance(statement, (ast.AnnAssign, ast.NamedExpr)) else []
            )
            for target in targets:
                if isinstance(target, ast.Name) and getattr(statement, "value", None) is not None:
                    locals_.setdefault(target.id, []).append(statement.value)
                elif isinstance(target, (ast.Tuple, ast.List)):
                    # `a, maker = 1, KINDS[k]`: each name takes the value at its
                    # place; with a star, a nested target or any other value it
                    # is an item of something, read as a loop variable is.
                    value = statement.value
                    paired = isinstance(value, (ast.Tuple, ast.List)) and len(value.elts) == len(target.elts) and not any(
                        isinstance(part, ast.Starred) for part in [*value.elts, *target.elts])
                    for place, part in enumerate(target.elts):
                        if paired and isinstance(part, ast.Name):
                            locals_.setdefault(part.id, []).append(value.elts[place])
                        elif isinstance(part, ast.Name) and returns_function(owner, value, place, len(target.elts)):
                            continue
                        else:
                            for name in ast.walk(part):
                                if isinstance(name, ast.Name):
                                    locals_.setdefault(name.id, []).append(_LOOP_ITEM())
            if isinstance(statement, (ast.For, ast.AsyncFor, ast.comprehension)):
                # `for f in T.values(): f(x)`: an item of a container.
                for target in ast.walk(statement.target):
                    if isinstance(target, ast.Name):
                        locals_.setdefault(target.id, []).append(_LOOP_ITEM())
        for call in ast.walk(node):
            if not (isinstance(call, ast.Call) and call.args):
                continue
            func = call.func

            def held(name, seen=()):
                # `build = maker`: a local bound to another local holds what it holds.
                return any(
                    computed(owner, value) or (
                        isinstance(value, ast.Name) and value.id not in seen and held(value.id, (*seen, name)))
                    for value in locals_.get(name, ())
                )

            if computed(owner, func) or (isinstance(func, ast.Name) and held(func.id)):
                found.append(f"{owner}.py:{call.lineno} {ast.unparse(call)[:80]}")
    return sorted(set(found))


def _pass_entry_problems(trees: dict) -> tuple:
    """(entries, problems) for the pass-entry ban over `trees` ({file path:
    parsed module}). "The pass" is `detection_pass` or `git_results_pass`
    (`PASS_SETUPS`): a name spelled as either, or as a local alias an
    `import ... as` gives either, and any attribute named either, whatever
    object it is read from. Each such reference must be the callee of a
    `with` item that `_pass_with_statements` records, which is exactly where
    `_pass_openings` reads a pass opening; that use is an entry. Every other
    reference is a problem: an `ExitStack().enter_context(...)` or other call
    of the pass's result, a manual `__enter__`, an assignment or rebinding of
    the pass object or its result, a return of either, passing either as an
    argument, an aliased name in a `with`, and a `with` outside a top-level
    function or a top-level class's method. The defining `def` and an import
    statement are not references, so they pass.

    ADVERSARIAL-ONLY, and so not reported: a pass reached through its name
    spelled as data (`getattr(module, "detection_pass")`, `globals()[...]`,
    `importlib`). It needs the name written as a string, which no honest
    caller does: every production entry today spells the call."""
    import ast

    setups = {name for _module, name in PASS_SETUPS}
    entries, problems = [], []
    for path, tree in trees.items():
        admitted = {
            id(item.context_expr)
            for _name, _function, statements in _pass_with_statements(tree, setups)
            for statement in statements for item in statement.items
        }
        names = setups | {
            alias.asname for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
            for alias in node.names if alias.name in setups and alias.asname
        }
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Name) and node.id in names
                    or isinstance(node, ast.Attribute) and node.attr in setups):
                continue
            parent = parents.get(node)
            if isinstance(parent, ast.Call) and parent.func is node and id(parent) in admitted:
                entries.append(f"{path}:{node.lineno}")
            else:
                problems.append(f"{path}:{node.lineno}: {ast.unparse(parent if parent is not None else node)}")
    return entries, problems


def route_inputs() -> dict:
    """{condition: sorted sites} for every input the detection path reads, from
    `_detect_project_identity_with_legacy`, the pass it runs inside
    (`PASS_SETUPS`: `detection_pass`, its join branch included, and
    `git_results_pass`) and every place a memory script or a hook opens that
    pass (`_pass_openings`: the `with` statements of `cli.main`,
    `PACTMemory.__init__`, `PACTMemory.sync` and `backlog.main`, with the blocks they run, the
    memory CLI's command handler read as every command `_COMMANDS` holds,
    and every method of a class one of them builds), through every function
    they call in the project's own modules (the memory scripts and
    `hooks/`, a `scripts.<module>` import included), helpers and re-exports
    included, and the `__init__` of every `plain_class` a reached function
    builds, and the code that runs when the modules it reaches
    are imported (`_import_time_code`: module statements and class bodies,
    with decorators, defaults and lambda bodies). The modules read at import are every
    module holding a reached function, every project module one of them
    imports (at module level, or inside a reached function), transitively,
    and the package of each dotted prefix of every such module's name; a
    project call in import-time code is followed like any other, to a fixed
    point.

    A condition is `("env", KEY)` for an environment read whose variable is a
    constant, a module constant, or a parameter resolved from the constant
    arguments at its call sites; `("cwd",)` and `("home",)` for the process
    and home directories; and `("call", NAME)` for every call from the two
    detection modules into another project module, NAME as spelled at the
    call, or the definition's `module.name` when one spelled name reaches
    two definitions (`_call_conditions`). `("cwd",)` is raised by an explicit `Path.cwd()` or `os.getcwd()`
    only: an implicit read of the working directory (a relative path
    resolved, git run with no `-C`) is not seen, a limit the explicit
    readers on the detection path keep moot today. Every occurrence of the environment is read or reported
    (`_env_reads`): one the census cannot read is `("env", "<...>")` naming
    the function and the expression. Every call through one of the project's
    own names that does not resolve to a function (`_DetectionGraph.unread_call`)
    is `("call", "<call to no function ...>")`, and every use of a
    module-level name of another project module that is not a function (a
    constant, a class, an object) is `("call", "<name imported from a
    project module ...>")`, marked when the use is an annotation. Every
    class statement, in a function or at import, whose base, keyword value
    (`metaclass=` included) or decorator is reached through a project name
    (any class the same module defines, nested ones included), through a
    starred, subscripted, attribute or call expression too, and does not
    resolve to a project
    function (`_DetectionGraph.class_statement_name`) is `("call", "<class
    statement on a project name ...>")`, since defining the class runs that
    object's code (a base's `__init_subclass__` or `__class_getitem__`, a
    metaclass, a class decorator) with no call node. Every use of a class
    the same module defines, at any depth (`_class_names`, keyed by
    qualified name such as `Outer.Inner`), other than as the callee of a
    call (`_own_class_values`: handed to `type` or `types.new_class`,
    tested with `isinstance`, an attribute read from it, or anywhere inside
    a class base, keyword or decorator expression) is `("call", "<class of
    its own module used as a value ...>")`, marked when the use is an
    annotation, as another module's classes are; a name two classes share
    is reported for both.
    Nothing classifies any of these unless NOT_A_ROUTE names it: for the
    forms listed here, the census reports what it cannot read rather than
    passing it; a form outside the lists (its NOT COVERED and ADVERSARIAL-ONLY
    paragraphs, and `_traced_sources`') is a limit, not a guarantee. A project
    function used as a value (passed, stored, returned) counts as a call
    where it is named, so the function it reaches is read even when the call
    is elsewhere.

    READ, and so not reported:
    - an environment read with a constant key, and an environment alias
      binding, whose every use is itself an anchor; an `is` test on the
      environment, which reads no variable (the other operand is followed);
    - a direct call to a project function or method that resolves to its
      `def`, which is then read in turn;
    - a method called directly on a module-level literal table
      (`_DetectionGraph._is_data`: every binding of the name is accepted by
      `ast.literal_eval`);
    - a method on a local whose every binding, in every form
      (`_DetectionGraph._bindings`), is a parameter or a value proved to be
      a standard-library one (`_DetectionGraph._foreign_value`, which counts
      a project function's result only when it `returns_foreign`, or, for a
      function in `_DetectionGraph._RETURNS_ITS_ARGUMENT`, when its callable
      argument is a parameterless lambda whose body is proved or a function
      passed by name whose returns are (`_named_runner_result`)).
    REPORTED, as a condition NOT_A_ROUTE must name with its reason: every
    other call through a project name. That is every build of a project
    class (a nested one included), in a function or at import, whatever
    the class defines, a `plain_class` build included although its
    `__init__` is read; a call in a pass opening of a local no table
    resolves (`_table_callees`); a method
    of any other project object (a compiled pattern, a logger, a context
    variable, an instance); a method on any `self` attribute; and a method
    on a local holding anything else; every class statement on a project
    name; and every use of a class the same module defines, at any depth,
    as a value. A method called on a build of a `plain_class`, on a local
    every binding of which is such a build (`memory = PACTMemory();
    memory.save(...)`), or on a parameter of a top-level function every
    call of which passes such a value (`_DetectionGraph.parameter_class`:
    `cli._project_candidates(memory, db_path)`), is followed into the class
    (`_DetectionGraph.instance_target`); no other method is.

    The process and home directories are each ONE condition, `("cwd",)` and
    `("home",)`, whichever function reads them, so a new reader of either is
    absorbed by the condition already there: a new rung keyed on the process
    directory is the rung-parity census's to catch, and a new setting read
    from the home directory is not caught here.

    WHERE A FUNCTION IS DEFINED: one a module defines at module level, in a
    class body at any depth, or in the block of a compound statement of
    either (`if`, `try`, a loop, `with`, `match`) is read when called
    (`_DetectionGraph.load`). A name a module or class body defines again
    with a decorator on either definition (a property's getter and setter)
    is read as both. When a compound statement defines a name
    again, the first definition is the one read and each other is
    `("call", "<definition not read ...>")` at its line; so is a name both
    defined under a condition and imported from a project module. A key
    reader also named as a value, or whose method name is called on a
    receiver no rule types, beside calls that resolve, is `("env", "<...
    used as a value ...>")` or `("env", "<... perhaps called through an
    untyped receiver ...>")` (`_env_from_call_sites`).

    NOT COVERED: a function defined inside another function and reached by
    a name outside it (a `def` under `global`); a call of a local that
    shares its name with a function or import of the module, read as a call
    of that function (`_traced_sources`' NOT COVERED paragraph has the
    reason), where the same name used as a value is read as the local; and a call of a nested
    class's method through anything but its spelled path
    (`Outer.Inner.m()`) or `self`; a conditional definition's owning class
    is not typed (`_owner_class` reads a class body's own statements); a
    call through `getattr`, `exec` or `importlib`; modules
    outside the plugin (the standard library, third-party packages); an
    environment read reached only through such a call; a read through a
    C extension (`ctypes`), which no source anchor can see; a method called
    on a parameter `parameter_class` cannot type (a method's parameter, or
    one a caller passes anything else to), or on a local proved a standard-library
    value only by taking a parameter as one, whose type the census cannot
    see; a class statement whose base, keyword value or decorator is a
    local or a parameter; a plain attribute read, `with`, `for` or
    formatting of an object a project function returned, which runs no code
    the census sees; and the functions a hook's pass block calls
    (`backlog.main`'s `_main`, the backlog command's own work), whose block
    is read but not followed.
    Each such object is built somewhere, and every project class build is
    reported, so its origin is a named condition. A condition names a
    callee, not a site: a further call of an already named callee is
    absorbed by that name.

    ADVERSARIAL-ONLY, and so not reported: a context variable read through
    `contextvars.copy_context()` (`.get(...)` or a subscript) in the module
    that defines it. Honest code reads one with its own `.get()`, which is
    reported (`test_a_context_read_through_copy_context_is_listed_not_reported`).
    """
    import ast

    from fixtures.identity_git import qualified_name

    graph = _DetectionGraph()
    for module in (*DETECTION_MODULES, *(module for module, _name in PASS_SETUPS)):
        graph.load(module)
    openings = _pass_openings(graph)
    reached, pending, outward = set(), [DETECTION_ENTRY, *PASS_SETUPS, *openings], []
    # A class a pass opening builds runs its code with no call node the walk sees
    # (`__init__`, `__enter__`, `__exit__`, a logging callback): read every method.
    pending += [method for methods in graph.opening_classes.values() for method in methods]
    imported, importing = set(), []

    def read_module(module):
        """Queue `module`, and the package of each dotted prefix of its name,
        for its import-time code: importing `a.b.c` runs `a`, `a.b` and
        `a.b.c`."""
        parts = module.split(".")
        for end in range(1, len(parts) + 1):
            name = ".".join(parts[:end])
            if name not in imported and graph.load(name):
                imported.add(name)
                importing.append(name)

    def imports_in(module, scope):
        """The project modules an import statement in `scope` names: the
        module itself, and a submodule a `from` import names."""
        path = graph._files[module]
        package = module.split(".")[:-1] if path.name != "__init__.py" else module.split(".")
        named = set()
        for node in ast.walk(scope):
            if isinstance(node, ast.Import):
                named.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    base = _relative_base(package, node.level)
                    if base is None:
                        continue
                    owner = ".".join([*base, *([node.module] if node.module else [])])
                else:
                    owner = _script_module(node.module or "")
                named.add(owner)
                named.update(f"{owner}.{alias.name}" if owner else alias.name for alias in node.names)
        return {name for name in named if name and graph._path(name) is not None}

    def follow(module, scope):
        for expression, target in graph.references(scope, module):
            if module in DETECTION_MODULES and target[0] not in DETECTION_MODULES:
                spelled = (qualified_name(expression, graph.aliases[module]) or "").rpartition(".")[2]
                outward.append((spelled, target, f"{module}.py:{expression.lineno}"))
            pending.append(target)
        for name in imports_in(module, scope):
            read_module(name)

    while pending or importing:
        if importing:
            module = importing.pop()
            follow(module, graph.import_time[module])
            continue
        key = pending.pop()
        if key in reached:
            continue
        reached.add(key)
        if key not in openings:  # an opening is part of its function, not its module's import
            read_module(key[0])
        follow(key[0], openings.get(key, graph.defs[key]))  # a hook's pass block is read, not followed

    def params(node):
        return [arg.arg for arg in node.args.posonlyargs + node.args.args + node.args.kwonlyargs]

    found, parameter_keys = {}, {}

    def add(condition, site):
        found.setdefault(condition, set()).add(site)

    scanned = [(key, graph.defs[key]) for key in sorted(reached)] + [
        ((module, "<import>"), graph.import_time[module]) for module in sorted(imported)
    ]
    for key, node in scanned:
        module = key[0]
        names = graph.aliases[module]
        site = f"{module}.py"
        callees = {id(sub.func) for sub in ast.walk(node) if isinstance(sub, ast.Call)}
        annotations = {
            id(inner) for sub in ast.walk(node) for field in ("annotation", "returns")
            if isinstance(getattr(sub, field, None), ast.AST)
            for inner in ast.walk(getattr(sub, field))
        }
        for shown, line in _own_class_values(graph, module, node, callees, annotations):
            add(("call", f"<class of its own module used as a value {module}: {shown}>"), f"{site}:{line}")
        for sub in ast.walk(node):
            imported_name = graph.imported_name(sub, module) if id(sub) not in callees else None
            if imported_name is not None:
                place = " in an annotation" if id(sub) in annotations else ""
                add(("call", f"<name imported from a project module {module}: {imported_name}{place}>"),
                    f"{site}:{sub.lineno}")
            if isinstance(sub, ast.Name) and sub.id in graph.unresolved.get(module, ()):
                add(("call", f"<unresolved relative import {module}: {sub.id}>"),
                    f"{site}:{sub.lineno}")
            elif isinstance(sub, ast.Call) and graph.unread_call(sub, module, node):
                producer = graph.producer_of(sub, module, node)
                shown = f"{module}: {_callee_text(sub.func)}" if producer is None else (
                    f"{module}: a method of what {producer} returns"
                )
                add(("call", f"<call to no function {shown}>"), f"{site}:{sub.lineno}")
            if isinstance(sub, ast.ClassDef):
                for role, expression in _class_statement_names(sub):
                    if graph.class_statement_name(expression, module):
                        add(("call", f"<class statement on a project name {module}: "
                                     f"{sub.name} {role} {ast.unparse(expression)}>"),
                            f"{site}:{sub.lineno}")
        for read, shown in _env_reads(node, module, key[1], graph):
            if isinstance(read, ast.Constant) and isinstance(read.value, str):
                add(("env", read.value), f"{site}:{read.lineno}")
            elif isinstance(read, ast.Name) and read.id in graph.constants[module] and (
                key[1] == "<import>" or not graph._bindings(node, name=read.id)
            ):
                add(("env", graph.constants[module][read.id]), f"{site}:{read.lineno}")
            elif isinstance(read, ast.Name) and read.id in params(node) and all(
                kind == "param" for kind, _value in graph._bindings(node, name=read.id)
            ) and not _taken_by_a_nested_def(node, read):
                # A parameter the function never rebinds holds what its
                # callers pass; a rebound one is reported below instead.
                parameter_keys.setdefault(key, set()).add(params(node).index(read.id))
            else:
                add(("env", f"<{module}.{key[1]}: {shown}>"), site)
        for sub in ast.walk(node):
            if not isinstance(sub, ast.Call):
                continue
            called = qualified_name(sub.func, names) or ""
            if called in ("pathlib.Path.cwd", "Path.cwd", "os.getcwd"):
                add(("cwd",), f"{site}:{sub.lineno}")
            elif called in ("pathlib.Path.home", "Path.home", "os.path.expanduser") or (
                    isinstance(sub.func, ast.Attribute) and sub.func.attr == "expanduser"):
                # `Path(x).expanduser()` reads HOME as `os.path.expanduser` does.
                add(("home",), f"{site}:{sub.lineno}")
    for condition, site, target in _env_from_call_sites(graph, scanned, parameter_keys):
        add(condition, site)
    for module, name in sorted(reached):
        for line in graph.redefined.get((module, name), ()):
            add(("call", f"<definition not read {module}: {name} is defined again under a condition>"),
                f"{module}.py:{line}")
        imported_as = graph.aliases[module].get(name, "") if name in graph.conditional.get(module, ()) else ""
        if imported_as and graph.follow(imported_as) is not None:
            add(("call", f"<definition not read {module}: {name} is also imported from a project module>"),
                f"{module}.py")
    for condition, site in _unresolved_opening_locals(graph):
        add(condition, site)
    for condition, (_targets, sites) in _call_conditions(outward).items():
        found.setdefault(condition, set()).update(sites)
    return {condition: sorted(sites) for condition, sites in found.items()}


def _call_conditions(calls) -> dict:
    """{("call", NAME): ({definition}, {site, ...})} for calls given as
    (name as spelled, definition, site). NAME is the name as spelled while
    every call spelled so reaches one definition. When one spelled name
    reaches two (`database.load` and `graph.load`, both called `load`),
    each is named `module.name`, so a NOT_A_ROUTE row judges one definition
    and a first call to a second definition of a listed name leaves the old
    row naming nothing and two conditions unjudged.

    LIMIT: a test drives a condition by the bare name it patches
    (`_RecordingMonkeyPatch`), so a `module.name` condition is never read
    as driven and always needs its own row."""
    by_name = {}
    for spelled, target, site in calls:
        by_name.setdefault(spelled, {}).setdefault(target, set()).add(site)
    return {
        ("call", spelled if len(targets) == 1 else ".".join(target)): ({target}, sites)
        for spelled, targets in by_name.items() for target, sites in targets.items()
    }


def _taken_by_a_nested_def(function, read) -> bool:
    """Whether the name `read` sits in a def or lambda nested in `function`
    that takes a parameter of that name: there it holds what the nested
    function's callers pass, not `function`'s own parameter."""
    import ast

    def inside(scope, taken):
        for child in ast.iter_child_nodes(scope):
            if child is read:
                return taken
            here = taken
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                declared = child.args
                here = taken or read.id in {
                    arg.arg for arg in [*declared.posonlyargs, *declared.args, *declared.kwonlyargs,
                                        *filter(None, (declared.vararg, declared.kwarg))]
                }
            found = inside(child, here)
            if found is not None:
                return found
        return None

    return bool(inside(function, False))


def _env_from_call_sites(graph, scanned, parameter_keys: dict) -> list:
    """(condition, site, target) for every call in `scanned` of a function
    in `parameter_keys`, once for each parameter of it that names an
    environment key: the constant or module-constant argument there, or a
    report naming the call; and a report for each such function no scanned
    call passes a key to (one reached as a value, through `partial` or
    `map`), and for each such use beside calls that do resolve: the reader
    named as a value, or a method of its name called on a receiver no rule
    types. A method called on an attribute binds its first
    parameter (`_binds_its_first`), so its arguments start at the next."""
    import ast

    found, passed, loose = [], set(), []
    methods = {name.rpartition(".")[2]: (owner, name) for owner, name in parameter_keys if "." in name}
    for key, scope in scanned:
        constants = graph.constants[key[0]]
        function = scope if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)) else None
        callees = {id(node.func) for node in ast.walk(scope) if isinstance(node, ast.Call)}
        for node in ast.walk(scope):
            if isinstance(node, (ast.Name, ast.Attribute)) and id(node) not in callees and isinstance(
                    node.ctx, ast.Load) and graph.refers_to(node, key[0], function) in parameter_keys:
                # `map(reader, [...])`: the keys are whatever the receiver passes.
                loose.append((graph.refers_to(node, key[0], function), "used as a value", f"{key[0]}.py:{node.lineno}"))
            if not isinstance(node, ast.Call):
                continue
            target = graph.target(node, key[0])
            if target is None and isinstance(node.func, ast.Attribute) and node.func.attr in methods:
                # `other.read(key)`: a method of that name on a receiver no rule
                # types. Keyed on the method name alone, so a call of another
                # class's method of that name is reported too: over-reporting
                # is the fail-closed direction, and the row is then named.
                loose.append((methods[node.func.attr], "perhaps called through an untyped receiver",
                              f"{key[0]}.py:{node.lineno}"))
            if target not in parameter_keys:
                continue
            site = f"{key[0]}.py:{node.lineno}"
            passed.add(target)
            shift = _call_shift(target, graph.defs[target], node)
            declared = graph.defs[target].args
            positional = [arg.arg for arg in declared.posonlyargs + declared.args]
            names = positional + [arg.arg for arg in declared.kwonlyargs]
            keywords = {keyword.arg: keyword.value for keyword in node.keywords if keyword.arg}
            for position in sorted(parameter_keys[target]):
                # Passed by name, the keyword is the argument; a keyword-only
                # parameter has no positional argument at all.
                index = position - shift
                if names[position] in keywords:
                    argument = keywords[names[position]]
                elif position < len(positional):
                    # A starred argument at or before the index fills an
                    # unknown number of parameters, so no argument is paired.
                    argument = node.args[index] if 0 <= index < len(node.args) and not any(
                        isinstance(given, ast.Starred) for given in node.args[:index + 1]) else None
                else:
                    argument = None
                if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                    found.append((("env", argument.value), site, target))
                elif isinstance(argument, ast.Name) and argument.id in constants and (
                    key[1] == "<import>" or not graph._bindings(scope, name=argument.id)
                ):
                    found.append((("env", constants[argument.id]), site, target))
                else:
                    found.append((("env", f"<{target[0]}.{target[1]}: argument at {site}>"), site, target))
    # A reader reached with no call the scan can see (handed to `partial`,
    # `map` or another function as a value) reads keys nobody here names.
    for target in sorted(set(parameter_keys) - passed):
        found.append((("env", f"<{target[0]}.{target[1]}: a key parameter no call site passes>"),
                      f"{target[0]}.py", target))
    # The same, beside calls that do resolve: their keys are read above, and
    # the keys of this use are not.
    for target, how, site in loose:
        if target in passed:
            found.append((("env", f"<{target[0]}.{target[1]}: {how} at {site}>"), site, target))
    return found


def _source_fingerprint() -> tuple:
    """The roots `route_inputs` reads, with every `.py` file under them and
    its content digest, so a changed, added or removed file, or another
    root, gives another fingerprint."""
    import hashlib

    return tuple(_PROJECT_ROOTS) + tuple(
        (str(path), hashlib.sha256(path.read_bytes()).hexdigest())
        for root in _PROJECT_ROOTS for path in sorted(Path(root).rglob("*.py"))
    )


@functools.lru_cache(maxsize=4)
def _route_inputs_for(fingerprint: tuple) -> dict:
    """`route_inputs` for the tree `fingerprint` names."""
    return route_inputs()


def route_entry_conditions() -> dict:
    """{condition: sorted sites}: `route_inputs`, computed once per source
    tree (the import closure it reads makes it slow); a changed tree
    computes afresh."""
    return _route_inputs_for(_source_fingerprint())


class _RecordingMonkeyPatch(pytest.MonkeyPatch):
    """A MonkeyPatch that also records which inputs a route sets."""

    def __init__(self):
        super().__init__()
        self.driven = set()

    def setenv(self, name, value, prepend=None):
        self.driven.add(("env", name))
        super().setenv(name, value, prepend)

    @staticmethod
    def _project_owned(owner) -> bool:
        """Whether `owner` (a module, a class or an instance) comes from a
        module under `_PROJECT_ROOTS`: only an attribute of such an object
        can be a function the census names. An unrelated object's attribute
        of the same name drives nothing."""
        import inspect
        import sys

        module = owner if inspect.ismodule(owner) else sys.modules.get(
            getattr(owner if inspect.isclass(owner) else type(owner), "__module__", ""))
        origin = getattr(module, "__file__", None)
        if not origin:
            return False
        path = Path(origin).resolve()
        return any(path.is_relative_to(Path(root).resolve()) for root in _PROJECT_ROOTS)

    def _record_attribute(self, target, name) -> None:
        if isinstance(target, str):
            from _pytest.monkeypatch import derive_importpath

            name, target = derive_importpath(target, raising=False)
        if self._project_owned(target):
            self.driven.add(("call", name))

    def setattr(self, target, *args, **kwargs):
        # `setattr("module.name", value)` or `setattr(obj, "name", value)`,
        # with `name` and `value` by position or by keyword.
        dotted = isinstance(target, str) and len(args) <= 1 and "value" not in kwargs
        self._record_attribute(target, None if dotted else args[0] if args else kwargs["name"])
        super().setattr(target, *args, **kwargs)

    def chdir(self, path):
        self.driven.add(("cwd",))
        super().chdir(path)

    def setitem(self, dic, name, value):
        import os

        if dic is os.environ:
            self.driven.add(("env", name))
        super().setitem(dic, name, value)

    def delitem(self, dic, name, raising=True):
        import os

        if dic is os.environ:
            self.driven.add(("env", name))
        super().delitem(dic, name, raising)

    def delattr(self, target, name=None, raising=True):
        self._record_attribute(target, name)
        super().delattr(target, name, raising) if name is not None else super().delattr(target, raising=raising)


def _parse_files(paths, root) -> dict:
    """{path relative to `root`: parsed module} for each file at `paths`. A
    file's path is its identity: `hooks/__init__.py`, `hooks/shared/__init__.py`
    and the memory scripts' `__init__.py` share a basename, so a map keyed by
    the basename would keep one and drop the others unread."""
    import ast

    return {path.relative_to(root).as_posix(): ast.parse(path.read_text(encoding="utf-8")) for path in paths}


_GIT_OPTIONS_WITH_A_VALUE = frozenset({"-C", "--git-dir", "--work-tree", "-c"})


def _question_signature(argv, function):
    """The literal git words of `argv` after its leading global options
    (`-C <dir>`, `--git-dir <dir>`, `-c <name=value>`, and value-less ones
    such as `--no-pager`), up to the first word that is not a string
    constant: `("rev-parse", "--git-dir")` for `["git", "-C", str(root),
    "rev-parse", "--git-dir"]`. A signature cut short by such a word ends in
    `_OPEN`: it may be any question its words begin (`_same_question`).
    None when the census cannot tell: an argv that is not a list display, a
    local of `function` bound other than once to one, or no literal word."""
    import ast

    if isinstance(argv, ast.Name) and function is not None:
        found = _DetectionGraph._bindings(function, name=argv.id)
        argv = found[0][1] if len(found) == 1 and found[0][0] == "value" else None
    if not isinstance(argv, ast.List):
        return None
    words = list(argv.elts)
    if words and isinstance(words[0], ast.Constant) and words[0].value == "git":
        words = words[1:]
    while words and isinstance(words[0], ast.Constant) and isinstance(words[0].value, str) and (
            words[0].value.startswith("-")):
        # A global option before the subcommand, with its value when it takes one.
        words = words[2:] if words[0].value in _GIT_OPTIONS_WITH_A_VALUE else words[1:]
    signature = []
    for word in words:
        if not (isinstance(word, ast.Constant) and isinstance(word.value, str)):
            signature.append(_OPEN)
            break
        signature.append(word.value)
    return tuple(signature) if signature and signature[0] is not _OPEN else None


_OPEN = "<any further words>"


def _same_question(first, second) -> bool:
    """Whether two signatures can name one question: equal, or one cut short
    (`_OPEN`) where the other begins with its words."""
    def opened(signature):
        return signature[:-1] if signature and signature[-1] == _OPEN else None

    if first == second:
        return True
    for short, other in ((first, second), (second, first)):
        head = opened(short)
        if head is not None and tuple(other[:len(head)]) == head:
            return True
    return False


def _module_number(tree, name):
    """The int or float every module-level binding of `name` in `tree` assigns,
    or None when it is bound any other way or to different values."""
    import ast

    values = _module_bindings(tree).get(name, [])
    numbers = {value.value for value in values if isinstance(value, ast.Constant)
               and isinstance(value.value, (int, float)) and not isinstance(value.value, bool)}
    return numbers.pop() if values and len(numbers) == 1 and all(
        isinstance(value, ast.Constant) for value in values) else None


def _one_runner_problems(trees: dict) -> tuple:
    """(sites, problems, timeouts, forms) for every call of `answered_once`
    in `trees` ({file path: parsed module}). A call's runner must be
    `subprocess.run(<the argv it is keyed by>, capture_output=True,
    text=<its text>, timeout=<a timeout>, env=<its env>)`, read from a
    parameterless lambda or a nested def that returns it, with any further
    keyword arguments (`stdin=subprocess.DEVNULL`, `check=False`); a runner
    that passes `cwd=` is valid only when that same call passes
    `answered_once` the same `cwd=`, and a runner with no `cwd=` must not
    pass one. Each argument is compared as written, so an argv, text, env
    or cwd the runner reaches by another expression fails, even when it
    holds the same value. A timeout is a number (`None`, which waits for
    ever, is not one), a module-level name bound only to one number, or a parameter of the enclosing def resolved at each
    caller that asks once per pass (`run_git`'s).

    The sites of one question must then run it the same way: the same
    further keyword arguments, as written, and the same timeout. Two sites
    ask different questions when their `_question_signature`s differ; a
    site whose signature the census cannot tell is compared with every
    other site, so it fails closed."""
    import ast

    def called(func):
        return func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None

    def is_def(node):
        return isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))

    sites, problems, timeouts, forms, asked = [], [], set(), set(), []
    for path, tree in trees.items():
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call) and called(node.func) == "answered_once"]
        heads = {call.func for call in calls}
        for node in ast.walk(tree):
            named = (isinstance(node, ast.Name) and node.id == "answered_once"
                     or isinstance(node, ast.Attribute) and node.attr == "answered_once")
            if named and node not in heads or isinstance(node, ast.alias) and node.name == "answered_once" and node.asname:
                problems.append(f"{path}:{getattr(node, 'lineno', '?')}: answered_once used but not called")
        for call in calls:
            sites.append(f"{path}:{call.lineno}")
            function = parents.get(call)
            while function is not None and not is_def(function):
                function = parents.get(function)
            given = {keyword.arg: keyword.value for keyword in call.keywords}
            argv = call.args[0] if call.args else given.get("argv")
            run = call.args[1] if len(call.args) > 1 else given.get("run")
            runner = None
            if isinstance(run, ast.Lambda):
                arguments = run.args
                if not (arguments.posonlyargs or arguments.args or arguments.kwonlyargs
                        or arguments.vararg or arguments.kwarg):
                    runner, form = run.body, "lambda"
            elif isinstance(run, ast.Name) and function is not None:
                found = [node for node in ast.walk(function) if is_def(node) and node.name == run.id]
                body = [statement for statement in found[0].body if not (
                    isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant)
                    and isinstance(statement.value.value, str))] if len(found) == 1 else []
                arguments = found[0].args if found else None
                # Any other binding of the name (`run = lambda: ...` after the
                # def) can replace the runner the call is handed.
                rebound = any(
                    isinstance(node, ast.Name) and node.id == run.id and not isinstance(node.ctx, ast.Load)
                    or isinstance(node, ast.alias) and (node.asname or node.name.partition(".")[0]) == run.id
                    or isinstance(node, (ast.ClassDef, ast.AsyncFunctionDef)) and node.name == run.id
                    for node in ast.walk(function)
                )
                if (len(body) == 1 and not rebound and isinstance(body[0], ast.Return)
                        and isinstance(found[0], ast.FunctionDef)
                        and not found[0].decorator_list
                        and not (arguments.posonlyargs or arguments.args or arguments.kwonlyargs
                                 or arguments.vararg or arguments.kwarg)):
                    runner, form = body[0].value, "nested def"
            keywords = {keyword.arg: keyword.value for keyword in getattr(runner, "keywords", [])}
            if not (isinstance(runner, ast.Call) and ast.unparse(runner.func) == "subprocess.run"
                    and len(runner.args) == 1 and not isinstance(runner.args[0], ast.Starred)
                    and len(keywords) == len(runner.keywords)
                    # `**extra` can carry a `cwd=` (or anything) the key never sees.
                    and None not in keywords and None not in given
                    and {"capture_output", "text", "timeout", "env"} <= set(keywords)
                    and isinstance(keywords["capture_output"], ast.Constant)
                    and keywords["capture_output"].value is True
                    and argv is not None and "text" in given and "env" in given
                    and ast.unparse(runner.args[0]) == ast.unparse(argv)
                    and ast.unparse(keywords["text"]) == ast.unparse(given["text"])
                    and ast.unparse(keywords["env"]) == ast.unparse(given["env"])
                    and ("cwd" in keywords) == ("cwd" in given)
                    and ("cwd" not in keywords or ast.unparse(keywords["cwd"]) == ast.unparse(given["cwd"]))):
                problems.append(f"{path}:{call.lineno}: the runner is not the question's own git command")
                continue
            forms.add(form)
            timeout = keywords["timeout"]
            extras = tuple(sorted(
                (name, ast.unparse(value)) for name, value in keywords.items()
                if name not in ("capture_output", "text", "timeout", "env", "cwd")
            ))
            signature = _question_signature(argv, function)
            parameters = [*function.args.posonlyargs, *function.args.args] if function is not None else []
            number = _module_number(tree, timeout.id) if isinstance(timeout, ast.Name) and timeout.id not in [
                parameter.arg for parameter in parameters] else None
            if isinstance(timeout, ast.Constant) or number is not None:
                value = timeout.value if isinstance(timeout, ast.Constant) else number
                if not _is_seconds(value):
                    # `timeout=None` waits for ever: it is no timeout.
                    problems.append(f"{path}:{call.lineno}: the timeout is {value!r}, not a number of seconds")
                    continue
                timeouts.add(value)
                asked.append((f"{path}:{call.lineno}", signature, extras, value))
            elif isinstance(timeout, ast.Name) and timeout.id in [parameter.arg for parameter in parameters]:
                # A parameter: the timeout each caller that asks once per pass gives.
                index = [parameter.arg for parameter in parameters].index(timeout.id)
                defaults = function.args.defaults
                default = defaults[index - (len(parameters) - len(defaults))] if index >= len(parameters) - len(defaults) else None
                for other in trees.values():
                    for caller in ast.walk(other):
                        if not (isinstance(caller, ast.Call) and called(caller.func) == function.name):
                            continue
                        flags = {keyword.arg: keyword.value for keyword in caller.keywords}
                        if "once_per_pass" not in flags:
                            continue
                        if not isinstance(flags["once_per_pass"], ast.Constant):
                            problems.append(f"{function.name} call at line {caller.lineno}: once_per_pass is not a constant")
                        elif flags["once_per_pass"].value is True:
                            value = flags.get(timeout.id, caller.args[index] if len(caller.args) > index else default)
                            if isinstance(value, ast.Constant) and not _is_seconds(value.value):
                                problems.append(f"{function.name} call at line {caller.lineno}: the timeout is "
                                                f"{value.value!r}, not a number of seconds")
                            elif isinstance(value, ast.Constant):
                                timeouts.add(value.value)
                                words = caller.args[0] if caller.args else flags.get("args")
                                asked.append((
                                    f"{function.name} call at line {caller.lineno}",
                                    _question_signature(
                                        ast.List(elts=[ast.Constant("git"), *words.elts]) if isinstance(words, ast.List)
                                        else None, None),
                                    extras, value.value,
                                ))
                            else:
                                problems.append(f"{function.name} call at line {caller.lineno}: timeout is not a constant")
            else:
                problems.append(f"{path}:{call.lineno}: the timeout is neither a constant nor a parameter")
    known = sorted({signature for _site, signature, _extras, _timeout in asked if signature is not None})
    unknown = [entry for entry in asked if entry[1] is None]
    for group in [*([entry for entry in asked if entry[1] is not None and _same_question(entry[1], signature)]
                    + unknown for signature in known), unknown]:
        ways = {(extras, timeout) for _site, _signature, extras, timeout in group}
        # Sorted only so the message reads the same on every run (a set has
        # no order); the order of the ways says nothing about them.
        if len(ways) > 1:
            problems.append(
                f"{', '.join(site for site, *_rest in group)}: sites of one question run it different ways: "
                f"{sorted(ways, key=repr)}"
            )
    return sites, sorted(set(problems), key=problems.index), timeouts, forms


def _is_seconds(value) -> bool:
    """Whether a constant is a timeout: a number, so not `None` (which
    waits for ever), a string or a truth value."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _two_askers(first, second, prelude=""):
    """A module with two readers, each asking `answered_once` its own argv
    (`first` and `second` are (argv display, extra runner keywords,
    timeout))."""
    def reader(name, argv, extra, timeout):
        return (f"def {name}():\n    argv = {argv}\n"
                f"    return answered_once(argv, lambda: subprocess.run(argv, capture_output=True, text=False, "
                f"timeout={timeout}, env=None{extra}), text=False, env=None)\n\n")
    return ("import subprocess\nfrom shared.git_helpers import answered_once\n\n" + prelude
            + reader("first", *first) + reader("second", *second))


_GIT_RUNNERS = frozenset({"answered_once", "run_git"})


_SUBPROCESS_RUNNERS = frozenset({
    "subprocess.run", "subprocess.check_output", "subprocess.Popen", "subprocess.call",
    "subprocess.check_call", "subprocess.getoutput", "subprocess.getstatusoutput",
})


def _os_launchers() -> frozenset:
    """Each way the `os` module starts a command: `system`, `popen` and
    every `exec*`, `spawn*` and `posix_spawn*` this Python defines."""
    import os

    return frozenset(
        f"os.{name}" for name in dir(os)
        if name in ("system", "popen") or name.startswith(("exec", "spawn", "posix_spawn"))
    )


def _store_work_git_questions(graph) -> tuple:
    """(questions, reached) for the memory CLI's command work: `reached` is
    every def the census graph reaches from each PACTMemory method other than
    `__init__` and each `cli` command handler (`cmd_*`), loading modules as it
    goes; `questions` is each call there that runs git, as (module, def key,
    call): a call of `answered_once`, `run_git`, a subprocess runner or an
    `os` launcher (`_os_launchers`), by its name or through a local or
    module-level name bound to one (`runner = subprocess.run`).

    NOT COVERED: `asyncio.create_subprocess_exec` and
    `asyncio.create_subprocess_shell`, `pty.spawn`, `multiprocessing`, and
    a launcher held in an attribute or a container (`self.run =
    subprocess.run`, `RUNNERS["git"]`); no memory script or hook uses one."""
    import ast

    from fixtures.identity_git import qualified_name

    os_launchers = _os_launchers()

    def calls(key):
        node = graph.defs[key]
        by_func = {id(call.func): call for call in ast.walk(node) if isinstance(call, ast.Call)}
        for func, target in graph.references(node, key[0]):
            if id(func) in by_func:
                yield by_func[id(func)], target

    def launcher(expression, module):
        name = qualified_name(expression, graph.aliases.get(module, {})) or ast.unparse(expression)
        return name.rpartition(".")[2] in _GIT_RUNNERS or name in _SUBPROCESS_RUNNERS or name in os_launchers

    def runs_git(call, module, scope):
        if launcher(call.func, module):
            return True
        if not isinstance(call.func, ast.Name):
            return False
        held = [value for _kind, value in graph._bindings(scope, name=call.func.id)]
        held += graph.bindings.get(module, {}).get(call.func.id, [])
        return any(isinstance(value, (ast.Name, ast.Attribute)) and launcher(value, module) for value in held)

    roots = [key for key in list(graph.defs) if key[0] == "memory_api"
             and key[1].startswith("PACTMemory.") and key[1] != "PACTMemory.__init__"]
    roots += [key for key in list(graph.defs) if key[0] == "cli" and key[1].startswith("cmd_")]
    reached, pending = set(), list(roots)
    while pending:
        key = pending.pop()
        if key in reached or not graph.load(key[0]) or key not in graph.defs:
            continue
        reached.add(key)
        pending += [target for _call, target in calls(key)]
    questions = []
    for key in sorted(reached):
        for call in ast.walk(graph.defs[key]):
            if isinstance(call, ast.Call) and runs_git(call, key[0], graph.defs[key]):
                questions.append((key[0], key, call))
    return questions, reached


# How many calls a trace remembers having entered a function through: a
# parameter read inside an entered function holds that call's arguments, and
# beyond this depth it holds every argument any call passes there.
_CONTEXT_DEPTH = 4


# Methods that write into the object they are called on (a context variable's
# `set` included).
_CONTAINER_WRITERS = frozenset({
    "append", "extend", "insert", "add", "update", "setdefault", "appendleft", "extendleft", "__setitem__",
    "set",
})


def _value_sources(graph, module: str, function, expression) -> set:
    """{(module, call)} for every call whose result can reach `expression` in
    `function` (`_traced_sources`, from that one start)."""
    return set(_traced_sources(graph, [(module, function, expression)]))


def _traced_sources(graph, starts, unresolved=None, parents=None, barriers=frozenset(), crossings=None) -> dict:
    """{(module, call): (index of the start it was reached from, the
    trace state it was found in)} for every call whose result can reach one
    of `starts`, each a (module, def or None for module scope, expression);
    `parents` records, for each trace state, (the state it was reached
    from, its site), so a hit can be explained. A parameter of a def in
    `barriers` is not followed to its arguments: each (module, def, argument)
    and the barrier def's key is appended to `crossings` instead, as
    (module, def, argument, barrier), for the caller to trace on its own
    terms. Every (expression, context)
    is visited once, so the trace ends on any chain length and on cycles:
    there is no depth bound. From each expression it follows:
    - each call inside it, and the values that call returns: every `return`
      and `yield` of the project function it runs (`_DetectionGraph.callee`,
      a local looked up in a table, `_table_callees`, or a callable a local
      or parameter holds, `_callables`), entered through that call; for a
      `_RETURNS_ITS_ARGUMENT` function, its callable argument's body or
      returns; for a method on a value not proved a built-in or
      standard-library object (`_builtin_receiver`) that no call resolves,
      the returns of every loaded project method of that name
      (`_untyped_methods`), a name a built-in also defines (`get`,
      `update`) included. A call's receiver and arguments are part of the
      expression, so a standard-library call is followed through them;
    - each local it names: every binding visible there (`_visible_bindings`,
      a comprehension's variable only inside it) and every write into the
      object the local holds (`_writes_into`; only into the attribute read,
      for `x.attr` or a literal `getattr(x, "attr")`);
    - each parameter: inside a function entered through a call, that call's
      arguments (up to `_CONTEXT_DEPTH` calls deep); otherwise its default
      and every argument any call passes there, a starred or unpacked one
      included (`_arguments_for`); where the parameter is read as
      `p.attr` (or `getattr(p, "attr")`), only that attribute of each
      argument, read as `argument.attr`;
    - each attribute it reads on a local not proved a built-in or
      standard-library object (`_builtin_receiver`): every assignment of and write into an attribute of that name,
      on any receiver, in the loaded modules (`_attribute_values`), and the
      returns of every project method of that name (a property);
    - each module-level name it reads that is not a function or class:
      every module-level binding, and every write into it in the loaded
      modules (`_module_values`).
    The trace covers the forms listed above. Each of these places it
    meets and cannot follow is appended to `unresolved` as (site, why, start
    index), and the pin fails on it: a call of a project
    object that is not a function, a call of a computed callee, a callable a
    local or parameter holds that is neither a lambda nor a project function
    (`_callables`), and a parameter of a function the loaded code uses as a
    value whose calls it cannot see (`_calls_of`).

    NOT COVERED: a parameter of a function no loaded code calls or uses as
    a value holds only what code outside the loaded modules passes; and a
    callable an attribute holds as a call's result (`self.fn = make()`, then
    `self.fn()`) is not followed to what that call returns, since the values
    the attribute listing gives a name include what a method of that name
    returns, which is data, not a callee; and a local that is CALLED and
    shares its name with a function of the module (`getter = helper` beside
    a module-level `def getter`), or with an import made inside another
    function of the module (`getter = helper` where `other()` does `from m
    import safe as getter`), is read as that function or import, through
    the module's own names and its one alias table, not through its own
    binding. Reading the called local instead (a scope-aware table) also
    follows a callable unpacked from a call's tuple (`is_canonical_id, _ =
    _server_identity_impl()` in project_identity) into both of the tuple's
    functions, which adds flows the store-work census cannot resolve
    (measured: about a hundred of them, and the trace ran more than twice
    as long). A local
    USED AS A VALUE is read as the local (`_DetectionGraph.refers_to`). A
    class attribute's default (`class Config: root = read_row()`, read as
    `Config.root`) is not followed to the expression the class body binds,
    and is not listed unresolved either. A crossing found while tracing a
    crossing's own argument (`sink(sink(x))`) is not traced again: the
    store-work census follows one level of crossings.

    ADVERSARIAL-ONLY, and so not followed: a write into an object through
    `setattr`, `vars()`, `__dict__`, `globals()` or `locals()`; a
    standard-library function that writes into an object passed to it
    (`list.append(argv, value)`, `operator.setitem`); and a value carried
    out of a function by an exception it raises. Honest code writes with a
    method of the object or an item or attribute assignment, which is
    followed (`test_the_trace_lists_its_adversarial_only_forms_and_does_not_follow_them`).

    ADVERSARIAL-ONLY, and so read as a built-in object: a local an
    `isinstance` test has proved a built-in, rebound before the read only
    by a `:=` inside a comprehension or from a nested function
    (`_rebindings`); and a field filled by position in a call that reaches
    its class through a table or `getattr` (`_built_classes`). A rebinding
    in the function's own statements, and a build by the class's name, a
    local bound to it, or a method's `cls`, `type(self)` or
    `self.__class__`, are followed.

    LIMITS, by ruling: a method called on a value `_foreign` proves a
    standard-library one is read as the built-in only, so a project method
    of the same name that the value could still run is not read. Two such
    forms are named: a container an item of which holds a project object
    written into it (`table['k'] = memory`, then `table['k'].get(...)`;
    the limit is the local dict written by key: a list item written the
    same way, `rows[0] = memory`, and a module-level table are read both
    ways),
    and the result of a non-project callable that hands back what it is
    given (`super().get(...)`, `next(iter(x))`, `getattr(o, n)`,
    `max(...)`, `copy.copy(x)`). The values themselves are still traced
    through the container and the call; only that method's own returns are
    not (`test_the_trace_names_its_limits`)."""
    import ast

    _memoize(graph)
    unresolved = [] if unresolved is None else unresolved
    parents = {} if parents is None else parents
    crossings = [] if crossings is None else crossings
    found, seen, synthetic = {}, set(), {}

    def narrowed(value, attr):
        # A parameter read only as `p.attr` (or `getattr(p, "attr")`) carries
        # that one attribute of its argument, not the whole object: the
        # argument is traced as `argument.attr`. One node per (argument,
        # attribute), kept for the whole trace, so a revisit is seen.
        if attr is None:
            return value
        key = (id(value), attr)
        if key not in synthetic:
            synthetic[key] = ast.copy_location(ast.Attribute(value=value, attr=attr, ctx=ast.Load()), value)
        return synthetic[key]

    pending = [(module, function, expression, (), index, None)
               for index, (module, function, expression) in enumerate(starts)]

    while pending:
        module, function, expression, context, origin, parent = pending.pop()
        state = (id(expression), context)
        if state in seen:
            continue
        seen.add(state)
        parents[state] = (parent, f"{module}.py:{getattr(expression, 'lineno', '?')}")
        problems, more = [], []

        def returns_of(target, call=None):
            # Entering a function through one call: its parameters, read in
            # there, hold that call's arguments (`_CONTEXT_DEPTH` frames kept).
            node = graph.defs[target]
            entered = (((id(node), call, module, function),) + context)[:_CONTEXT_DEPTH]
            return [(target[0], node, value, entered) for value in _returned_values(node)]

        def add(items):
            # A value read in this same function keeps this context; one read
            # in another function holds whatever any call passes there.
            for item in items:
                if len(item) == 4:
                    more.append(item)
                else:
                    owner, scope, value = item
                    more.append((owner, scope, value, context if scope is function else ()))

        # `obj.name` read as a value reads that one attribute; `obj.method(...)` reads
        # the object itself (`d.get(k)` returns what was written into `d`), so it is
        # not narrowed.
        called = {id(sub.func) for sub in ast.walk(expression) if isinstance(sub, ast.Call)}
        read_from = {id(sub.value): sub.attr for sub in ast.walk(expression)
                     if isinstance(sub, ast.Attribute) and isinstance(sub.ctx, ast.Load)
                     and isinstance(sub.value, ast.Name) and id(sub) not in called}
        # `getattr(obj, "name", ...)` reads that one attribute, like `obj.name`.
        read_from.update({id(sub.args[0]): sub.args[1].value for sub in ast.walk(expression)
                          if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name) and sub.func.id == "getattr"
                          and len(sub.args) >= 2 and isinstance(sub.args[0], ast.Name)
                          and isinstance(sub.args[1], ast.Constant) and isinstance(sub.args[1].value, str)})
        for sub in ast.walk(expression):
            if isinstance(sub, ast.Call):
                found.setdefault((module, sub), (origin, state))
                add(_call_results(graph, module, function, sub, problems, returns_of))
                if id(sub.args[0] if sub.args else None) in read_from and isinstance(sub.func, ast.Name) and (
                        sub.func.id == "getattr"):
                    add(_attribute_values(graph, read_from[id(sub.args[0])]))
            elif isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load):
                bindings = _visible_bindings(graph, function, sub)
                if not bindings:
                    add(_module_values(graph, module, sub.id))
                    continue
                barred = _def_key(graph, function) if barriers and _def_key(graph, function) in barriers else None
                for kind, bound in bindings:
                    if kind in ("value", "from") and bound is not None:
                        more.append((module, function, bound, context))
                    elif kind == "param" and barred:
                        crossings += [(owner, caller, value, barred) for owner, caller, value
                                      in _arguments_for(graph, module, function, sub.id, problems)
                                      if caller is not None]
                    elif kind == "param" and context and context[0][0] == id(function) and context[0][1] is not None:
                        _frame, call, caller_module, caller = context[0]
                        more += [(caller_module, caller, narrowed(value, read_from.get(id(sub))), context[1:])
                                 for value in _passed(graph, function, sub.id, call)]
                        add(_default_of(graph, function, sub.id))
                    elif kind == "param":
                        add([(owner, scope, narrowed(value, read_from.get(id(sub))))
                             for owner, scope, value in _arguments_for(graph, module, function, sub.id, problems)])
                    elif kind in ("global", "import"):
                        add(_module_values(graph, module, sub.id))
                add(_writes_into(graph, module, function, sub.id, read_from.get(id(sub))))
            elif (isinstance(sub, ast.Attribute) and isinstance(sub.ctx, ast.Load)
                  and isinstance(sub.value, ast.Name) and _bound(graph, function, sub.value.id)
                  and not _builtin_receiver(graph, module, function, sub.value)):
                add(_attribute_values(graph, sub.attr))
                for target in _untyped_methods(graph, sub.attr):
                    add(returns_of(target))
        unresolved += [(where, why, origin) for where, why in problems]
        pending += [(owner, scope, value, entered, origin, state) for owner, scope, value, entered in more]
    return found


def _memoize(graph) -> None:
    """Cache, on this graph instance, the lookups a trace repeats: the
    bindings of a name in a scope and the def a call runs. The graph's
    loaded modules do not change while a trace runs; a load that adds defs
    clears the call cache."""
    if getattr(graph, "_memoized", False):
        return
    bindings, callees = {}, {}
    plain_bindings, plain_callee = graph._bindings, graph.callee

    def cached_bindings(scope, name=None, attribute=None):
        key = (id(scope), name, attribute)
        if key not in bindings:
            bindings[key] = plain_bindings(scope, name=name, attribute=attribute)
        return bindings[key]

    def cached_callee(call, module, function=None):
        key = (id(call), module, id(function), len(graph.defs))
        if key not in callees:
            callees[key] = plain_callee(call, module, function)
        return callees[key]

    graph._bindings, graph.callee, graph._memoized = cached_bindings, cached_callee, True


def _def_key(graph, function):
    """The (module, def) key of the def node `function`; None for a nested
    def, a lambda or module scope."""
    if function is None:
        return None
    graph.parameter_class(function, "")  # builds the def-key index
    return graph._keys.get(id(function))


def _visible_bindings(graph, function, name) -> list:
    """`_bound` of the Name node `name`, without the bindings a
    comprehension makes of a variable of the same name elsewhere in
    `function`: a comprehension's loop variable is visible only inside it."""
    import ast

    bindings = _bound(graph, function, name.id)
    if function is None or not bindings or not any(kind == "from" for kind, _value in bindings):
        return bindings
    cache = graph.__dict__.setdefault("_comprehension_cache", {})
    if id(function) not in cache:
        cache[id(function)] = [
            ({id(inner) for inner in ast.walk(node)},
             [(id(generator.iter), {target.id for target in ast.walk(generator.target) if isinstance(target, ast.Name)})
              for generator in node.generators])
            for node in ast.walk(function) if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp))]
    hidden = {iter_id for inside, generators in cache[id(function)] if id(name) not in inside
              for iter_id, targets in generators if name.id in targets}
    return [(kind, value) for kind, value in bindings if not (kind == "from" and id(value) in hidden)]


def _bound(graph, function, name: str) -> list:
    """`_DetectionGraph._bindings` of `name` in `function`, cached; [] at
    module scope."""
    if function is None:
        return []
    cache = graph.__dict__.setdefault("_bound_cache", {})
    key = (id(function), name)
    if key not in cache:
        cache[key] = graph._bindings(function, name=name)
    return cache[key]


def _call_results(graph, module: str, function, call, unresolved: list, returns_of) -> list:
    """(module, def, value) for each value `call`'s result can come from
    (`_value_sources`)."""
    import ast

    where = f"{module}.py:{call.lineno}"
    target = graph.target(call, module)
    if target in graph._RETURNS_ITS_ARGUMENT:
        position, keyword = graph._RETURNS_ITS_ARGUMENT[target]
        runner = next((item.value for item in call.keywords if item.arg == keyword), None)
        if runner is None and position < len(call.args):
            runner = call.args[position]
        return _callable_results(graph, module, function, runner, where, unresolved, returns_of)
    callee = graph.callee(call, module, function)
    if callee is not None:
        return returns_of(callee, call)
    func = call.func
    if isinstance(func, ast.Name):
        if _bound(graph, function, func.id):
            return _callable_results(graph, module, function, func, where, unresolved, returns_of)
        owned = graph.project_name(func.id, module)
        if owned is None or owned[1] in graph.class_names.get(owned[0], {}) or (
                not owned[1] and graph._path(owned[0]) is not None):
            return []  # a builtin, a standard-library name or a project class build
        unresolved.append((where, f"a call of a project object that is not a function: {func.id}"))
        return []
    if isinstance(func, ast.Attribute):
        if _builtin_receiver(graph, module, function, func.value):
            return []
        found = []
        for method in _untyped_methods(graph, func.attr):
            found += returns_of(method)
        # A function stored on an attribute (`self.fn = src`) and called
        # through it runs that function too.
        for owner, scope, runner in _attribute_callables(graph, func.attr, where, unresolved):
            found += returns_of(runner) if isinstance(runner, tuple) else [(owner, scope, runner)]
        return found
    unresolved.append((where, f"a call of a computed callee: {_callee_text(func)}"))
    return []


def _attribute_callables(graph, attr: str, where, unresolved):
    """(module, def, body expression or def key) for each callable stored on
    an attribute named `attr` (`self.fn = src`, `self.fn = lambda: ...`):
    the callables (`_callables`) of each value the attribute can hold
    (`_field_values`) that is a function or a lambda. A value that is not
    callable (a stored string, a built object) is data, not a callee. When
    the attribute's values cannot be listed, it appends to `unresolved`
    (None when there is no list to append to, so the caller fails closed)."""
    import ast

    held = _field_values(graph, attr)
    if held is None:
        if unresolved is None:
            return None
        unresolved.append((where, f"a call of an attribute whose values cannot be listed: {attr}"))
        return []
    found = []
    for owner, scope, value in held:
        if not isinstance(value, (ast.Name, ast.Attribute, ast.Lambda)):
            continue
        runners = _callables(graph, owner, scope, value, set())
        found += [runner for runner in runners or () if isinstance(runner[2], tuple) or isinstance(value, ast.Lambda)]
    return found


def _callable_results(graph, module: str, function, runner, where: str, unresolved: list, returns_of) -> list:
    """The values a call of `runner` returns, for each callable it can hold
    (`_callables`); appends to `unresolved` when it holds anything else."""
    runners = _callables(graph, module, function, runner, set())
    if runners is None:
        unresolved.append((where, "a callable that is neither a lambda nor a project function"))
        return []
    found = []
    for owner, scope, value in runners:
        if isinstance(value, tuple):
            found += returns_of(value)
        else:
            found.append((owner, scope, value))
    return found


def _callables(graph, module: str, function, runner, seen: set):
    """[(module, def, body expression) or (module, def, def key)] for the
    callable `runner` holds: a lambda (its body, read in the def it sits
    in); either side of a conditional or boolean expression, and each
    element of a display; a project function (its key), named directly, through an import
    inside `function` or as a table lookup (`_table_callees`); a method
    reached through an attribute chain (`x().Store.method`: every loaded
    project method of that name); a function nested in `function` (each
    value it returns, read in `function`, whose locals it closes over); or a
    local or parameter every binding, loop element or argument of which is
    one of these. A class nested in `function`, a standard-library callable
    and a literal hold no project code, so they give []. None for anything
    else."""
    import ast

    if runner is None:
        return None
    if id(runner) in seen:
        return []
    seen.add(id(runner))
    if isinstance(runner, ast.Lambda):
        return [(module, function, runner.body)]
    if isinstance(runner, ast.Constant):
        return []
    if isinstance(runner, (ast.Tuple, ast.List, ast.Set, ast.IfExp, ast.BoolOp)):
        found = []
        items = runner.elts if isinstance(runner, (ast.Tuple, ast.List, ast.Set)) else (
            [runner.body, runner.orelse] if isinstance(runner, ast.IfExp) else runner.values)
        for item in items:
            inner = _callables(graph, module, function, item, seen)
            if inner is None:
                return None
            found += inner
        return found
    named = graph.refers_to(runner, module)
    if named is not None:
        return [(module, function, named)]
    if isinstance(runner, ast.Call):
        maker = graph.callee(runner, module, function)
        if maker is None:
            return None
        found = []
        for value in _returned_values(graph.defs[maker]):
            inner = _callables(graph, maker[0], graph.defs[maker], value, seen)
            if inner is None:
                return None
            found += inner
        return found
    if isinstance(runner, ast.Subscript):
        return _callables(graph, module, function, runner.value, seen)
    if isinstance(runner, ast.Attribute):
        head = runner
        while isinstance(head, ast.Attribute):
            head = head.value
        if _builtin_receiver(graph, module, function, runner.value):
            return []  # a standard-library callable (`os.path.join`, `text.strip`)
        stored = _attribute_callables(graph, runner.attr, None, None)
        if stored is None:
            return None
        return [(module, function, key) for key in _untyped_methods(graph, runner.attr)] + stored or (
            [] if not isinstance(head, ast.Name) or graph.project_name(head.id, module) is None else None)
    if not isinstance(runner, ast.Name):
        return None
    if function is None or not _bound(graph, function, runner.id):
        owned = graph.project_name(runner.id, module)
        if owned is None or owned[1] in graph.class_names.get(owned[0], {}):
            return []  # a builtin, a standard-library name or a project class build
        return None
    found = []
    for kind, bound in _bound(graph, function, runner.id):
        if kind == "value":
            inner = _callables(graph, module, function, bound, seen)
            if inner is None and isinstance(bound, (ast.Call, ast.Subscript)):
                call = ast.Call(func=runner, args=[], keywords=[])
                tabled = _table_callees(graph, module, function, call)
                inner = [(module, function, graph.refers_to(value, module)) for value in tabled] if tabled else None
        elif kind == "from":
            inner = _callables(graph, module, function, bound, seen)
        elif kind == "param":
            inner = []
            for owner, caller, argument in _arguments_for(graph, module, function, runner.id, []):
                more = _callables(graph, owner, caller, argument, seen)
                if more is None:
                    return None
                inner += more
        elif kind == "import":
            inner = _imported_callable(graph, module, function, runner.id)
        elif kind == "unknown":
            nested = [node for node in ast.walk(function) if node is not function and isinstance(
                node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == runner.id]
            inner = [] if nested and all(isinstance(node, ast.ClassDef) for node in nested) else [
                (module, function, value) for node in nested if not isinstance(node, ast.ClassDef)
                for value in _returned_values(node)] if nested else None
        else:
            inner = None
        if inner is None:
            return None
        found += inner
    return found


def _imported_callable(graph, module: str, function, name: str):
    """[(module, def, def key)] for a name an import inside `function` binds
    to a project function; [] for one bound to a standard-library or
    third-party name; None when it names a project object that is not a
    function. A relative import is resolved against `module`'s package, as
    `load` reads it (`_relative_base`): a package's `__init__` (named by
    the package) is the package itself, and a plain module's package is its
    dotted name less the last part. An import that lands on the top names a
    top-level module (`from . import config` in a memory script is the
    script `config`); one that climbs past the top answers None."""
    import ast

    for node in ast.walk(function):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        for alias in node.names:
            bound = alias.asname or (alias.name.split(".")[0] if isinstance(node, ast.Import) else alias.name)
            if bound != name:
                continue
            if isinstance(node, ast.Import):
                return [] if graph._path(alias.name) is None else None
            base = node.module or ""
            if node.level:
                path = graph._path(module)
                package = module.split(".")
                if path is None or path.name != "__init__.py":
                    package = package[:-1]
                parts = _relative_base(package, node.level)
                if parts is None:
                    # Past the top: nothing this read can follow.
                    return None
                base = ".".join([*parts, *([base] if base else [])])
            source = _script_module(base)
            # With no package left the imported name is itself the module.
            dotted = f"{source}.{alias.name}" if source else alias.name
            if graph._path(source or alias.name) is None:
                return []
            target = graph.follow(dotted)
            return [(module, function, target)] if target is not None else None
    return None


def _returned_values(node) -> list:
    """Every `return` value and every `yield` value of the def `node`, not
    counting functions, lambdas and classes nested in it."""
    import ast

    values, pending = [], list(node.body)
    while pending:
        item = pending.pop()
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(item, (ast.Return, ast.Yield, ast.YieldFrom)) and item.value is not None:
            values.append(item.value)
        pending.extend(ast.iter_child_nodes(item))
    return values


def _untyped_methods(graph, name: str) -> list:
    """The project methods a call of `<value>.name(...)` can run when the
    census cannot type `<value>`: every loaded project method of that name.
    A name a built-in container or string also defines (`dict.get`,
    `PACTMemory.get`) is read both ways: as the built-in, through the
    receiver and arguments the expression already holds, and as every
    project method of that name."""
    return _methods_named(graph, name)


def _methods_named(graph, name: str) -> list:
    """The key of every loaded project method called `name`."""
    cache = getattr(graph, "_methods_cache", None)
    if cache is None or cache[0] != len(graph.defs):
        index = {}
        for key in list(graph.defs):
            if "." in key[1]:
                index.setdefault(key[1].rpartition(".")[2], []).append(key)
        cache = graph._methods_cache = (len(graph.defs), index)
    return cache[1].get(name, [])


def _module_values(graph, module: str, name: str) -> list:
    """(module, def or None, value) for a name `module` reads at module
    level that is one of a project module's own objects other than a
    function or class (`project_name`): each module-level binding (read at
    module scope, so with no def), each write into it in a function of the
    owning module (`_writes_into`) or through a `global` declaration, and
    each write into an attribute of that name elsewhere (`_attribute_values`).
    [] for a function, a class, a module, a builtin and a standard-library
    name."""
    cache = graph.__dict__.setdefault("_module_values_cache", {})
    if (module, name) in cache:
        return cache[(module, name)]
    found = []
    owned = graph.project_name(name, module)
    if owned is not None and owned[1] and graph.load(owner := owned[0]) and (owner, owned[1]) not in graph.defs and (
            owned[1] not in graph.class_names.get(owner, {})):
        leaf = owned[1]
        found = [(owner, None, value) for value in graph.bindings.get(owner, {}).get(leaf, []) if value is not None]
        for node in _defs_naming(graph, owner, leaf):
            bindings = _bound(graph, node, leaf)
            if not bindings:
                found += _writes_into(graph, owner, node, leaf)
            elif any(kind == "global" for kind, _value in bindings):
                found += [(owner, node, value) for kind, value in bindings
                          if kind in ("value", "from") and value is not None]
                found += _writes_into(graph, owner, node, leaf)
        found += _attribute_values(graph, leaf)
    cache[(module, name)] = found
    return found


def _defs_naming(graph, module: str, name: str) -> list:
    """Every def of `module` that reads or binds the name `name`."""
    import ast

    cache = getattr(graph, "_names_cache", None)
    if cache is None or cache[0] != len(graph.defs):
        index = {}
        for (owner, _qualified), node in list(graph.defs.items()):
            for used in {sub.id for sub in ast.walk(node) if isinstance(sub, ast.Name)} | {
                    name for sub in ast.walk(node) if isinstance(sub, (ast.Global, ast.Nonlocal))
                    for name in sub.names}:
                index.setdefault((owner, used), []).append(node)
        cache = graph._names_cache = (len(graph.defs), index)
    return cache[1].get((module, name), [])


def _base(node):
    """The name or attribute an item, attribute or method chain starts from
    (`groups.setdefault(k, [])[0]` -> `groups`)."""
    import ast

    while True:
        if isinstance(node, ast.Subscript):
            node = node.value
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            node = node.func.value
        elif isinstance(node, ast.Attribute) and not isinstance(node.value, ast.Name):
            node = node.value
        else:
            return node


def _attribute_values(graph, attr: str) -> list:
    """(module, def, value) for every assignment of an attribute named
    `attr`, on any receiver, in a function of the loaded modules, and every
    write into such an attribute (an item or attribute assignment, or a
    writer method, `_CONTAINER_WRITERS`, on a chain that starts from it)."""
    import ast

    cache = getattr(graph, "_attribute_cache", None)
    if cache is None or cache[0] != len(graph.defs):
        index = {}
        for (owner, _qualified), node in list(graph.defs.items()):
            for sub in ast.walk(node):
                for target, value in _stores(sub):
                    if isinstance(target, ast.Attribute):
                        index.setdefault(target.attr, []).append((owner, node, value))
                    base = _base(target.value) if isinstance(target, (ast.Subscript, ast.Attribute)) else None
                    if isinstance(base, ast.Attribute):
                        index.setdefault(base.attr, []).append((owner, node, value))
                if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) and (
                        sub.func.attr in _CONTAINER_WRITERS):
                    base = _base(sub.func.value)
                    if isinstance(base, ast.Attribute):
                        for value in [*sub.args, *(item.value for item in sub.keywords)]:
                            index.setdefault(base.attr, []).append((owner, node, value))
        cache = graph._attribute_cache = (len(graph.defs), index)
    return cache[1].get(attr, [])


def _attribute_stored(graph, attr: str) -> bool:
    """Some function of the loaded modules binds or deletes an attribute
    named `attr` (any assignment, loop or `with` target, `del`, or a
    literal `setattr`), by any form, read or not by `_stores`."""
    import ast

    cache = graph.__dict__.setdefault("_stored_attributes", {})
    if cache.get("size") != len(graph.defs):
        names = set()
        for node in list(graph.defs.values()):
            for sub in ast.walk(node):
                if isinstance(sub, ast.Attribute) and isinstance(sub.ctx, (ast.Store, ast.Del)):
                    names.add(sub.attr)
                elif (isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name) and sub.func.id == "setattr"
                      and len(sub.args) > 1 and isinstance(sub.args[1], ast.Constant)):
                    names.add(sub.args[1].value)
        cache.update(size=len(graph.defs), names=names)
    return attr in cache["names"]


def _stores(node) -> list:
    """(target, value) for each name, attribute or item `node` binds: a plain,
    annotated, augmented or walrus assignment, a `for` target (bound to what
    the loop iterates) and a `with ... as` target (bound to the context
    expression). A tuple or list target binds each of its parts: to the
    matching element of a tuple or list value of the same length, else to
    the whole value."""
    import ast

    def unpack(target, value):
        if isinstance(target, ast.Starred):
            return unpack(target.value, value)
        if not isinstance(target, (ast.Tuple, ast.List)):
            return [(target, value)]
        if (isinstance(value, (ast.Tuple, ast.List)) and len(value.elts) == len(target.elts)
                and not any(isinstance(part, ast.Starred) for part in [*target.elts, *value.elts])):
            return [pair for part, item in zip(target.elts, value.elts) for pair in unpack(part, item)]
        return [pair for part in target.elts for pair in unpack(part, value)]

    if isinstance(node, ast.Assign):
        return [pair for target in node.targets for pair in unpack(target, node.value)]
    if isinstance(node, (ast.AugAssign, ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
        return unpack(node.target, node.value)
    if isinstance(node, (ast.For, ast.AsyncFor)):
        return unpack(node.target, node.iter)
    if isinstance(node, (ast.With, ast.AsyncWith)):
        return [pair for item in node.items if item.optional_vars is not None
                for pair in unpack(item.optional_vars, item.context_expr)]
    return []


def _writes_into(graph, module: str, function, name: str, attr=None) -> list:
    """`_writes_into_uncached`, cached."""
    cache = graph.__dict__.setdefault("_writes_cache", {})
    key = (id(function), name, attr)
    if key not in cache:
        cache[key] = _writes_into_uncached(graph, module, function, name, attr, set())
    return cache[key]


def _writes_into_uncached(graph, module: str, function, name: str, attr, seen) -> list:
    """(module, def, value) for each value `function` writes into the
    object its local `name` holds, or into a local bound to that same
    object (`alias = name`); with `attr`, only into that attribute of it,
    a local bound to that attribute (`alias = name.attr`) included, and
    the attribute handed to a function (`fill(name.attr)`) is the whole
    of that function's parameter.
    A write is an item or attribute assignment, or a writer method
    (`_CONTAINER_WRITERS`), on a chain that starts from the object
    (`_base`); and, when the object is passed to a project function, each
    write that function makes into its parameter, or, passed to a method no
    call resolves on a receiver not proved a standard-library value
    (`_foreign`), each write every loaded project method of that name makes
    into the parameter at that place."""
    import ast

    if function is None or (id(function), name, attr) in seen:
        return []
    seen.add((id(function), name, attr))
    names, pending = set(), [name]
    while pending:
        current = pending.pop()
        if current in names:
            continue
        names.add(current)
        for sub in ast.walk(function):
            for target, value in _stores(sub):
                if isinstance(target, ast.Name) and isinstance(value, ast.Name) and value.id == current:
                    pending.append(target.id)
    found = []

    def holds(node):
        base = _base(node)
        if attr is None:
            return isinstance(base, ast.Name) and base.id in names
        return (isinstance(base, ast.Attribute) and base.attr == attr and isinstance(base.value, ast.Name)
                and base.value.id in names)

    def held(node):
        base = _base(node)
        return isinstance(base, ast.Name) and base.id in names

    def the_attribute(node):
        # `obj.attr` itself, so what is written into it is any write into it.
        return (attr is not None and isinstance(node, ast.Attribute) and node.attr == attr
                and isinstance(node.value, ast.Name) and node.value.id in names)

    for sub in ast.walk(function):
        for target, value in _stores(sub):
            if isinstance(target, ast.Name) and the_attribute(value):
                # `alias = obj.attr`: a write into the alias writes into the attribute.
                found += _writes_into_uncached(graph, module, function, target.id, None, seen)
    for sub in ast.walk(function):
        for target, value in _stores(sub):
            if isinstance(target, ast.Attribute) and attr is not None and target.attr == attr and held(target.value):
                found.append((module, function, value))
            elif isinstance(target, (ast.Subscript, ast.Attribute)) and holds(target.value):
                found.append((module, function, value))
        if not isinstance(sub, ast.Call):
            continue
        if isinstance(sub.func, ast.Attribute) and sub.func.attr in _CONTAINER_WRITERS and holds(sub.func.value):
            found += [(module, function, value) for value in [*sub.args, *(item.value for item in sub.keywords)]]
            continue
        handed = [(index, None, None if the_attribute(value) else attr)
                  for index, value in enumerate(sub.args) if held(value) or the_attribute(value)] + [
            (None, item.arg, None if the_attribute(item.value) else attr)
            for item in sub.keywords if item.arg is not None and (held(item.value) or the_attribute(item.value))]
        if not handed:
            continue
        callee = graph.callee(sub, module, function)
        callees = [callee] if callee is not None else (
            _untyped_methods(graph, sub.func.attr) if isinstance(sub.func, ast.Attribute)
            and not _builtin_receiver(graph, module, function, sub.func.value) else [])
        for key in callees:
            node = graph.defs[key]
            positional = [argument.arg for argument in node.args.posonlyargs + node.args.args]
            offset = _call_shift(key, node, sub)
            for index, keyword, inner in handed:
                parameter = keyword if keyword is not None else (
                    positional[index + offset] if index + offset < len(positional) else None)
                if parameter is not None:
                    found += _writes_into_uncached(graph, key[0], node, parameter, inner, seen)
    return found


def _foreign(graph, module: str, function, value, seen=None, deep=True) -> bool:
    """`value` is a standard-library value: `_DetectionGraph._foreign_value`
    proves it one, or it is an attribute, item or method chain on one, or a
    local every binding of which is one, or a parameter that holds some
    value and every value of which (its default, and its argument at every
    call `_calls_of` finds) is one, or it
    starts from a builtin or a module imported from outside the project
    (`os.environ`, `sys.stderr`). A method called on it, or an attribute
    read from it, runs no project code. Without `deep`, locals and
    parameters are judged by `_foreign_value` alone (used while the call
    index `_calls_of` reads is being built)."""
    import ast

    seen = set() if seen is None else seen
    if id(value) in seen:
        return True  # a cycle adds no value of its own
    seen.add(id(value))
    parts = (
        [value.body, value.orelse] if isinstance(value, ast.IfExp) else value.values if isinstance(value, ast.BoolOp)
        else [value.left, value.right] if isinstance(value, ast.BinOp)
        else value.elts if isinstance(value, (ast.Tuple, ast.List, ast.Set)) else None)
    if parts is not None:
        return all(_foreign(graph, module, function, part, seen, deep) for part in parts)
    head = value
    while isinstance(head, (ast.Attribute, ast.Subscript)) or (
            isinstance(head, ast.Call) and isinstance(head.func, ast.Attribute)
            and graph.callee(head, module, function) is None):
        head = head.func.value if isinstance(head, ast.Call) else head.value
    if isinstance(head, (ast.Constant, ast.JoinedStr, ast.Compare)):
        answer = True
    elif isinstance(head, ast.Name) and not _bound(graph, function, head.id):
        answer = graph.project_name(head.id, module) is None
    elif function is None:
        answer = False
    else:
        try:
            answer = bool(graph._foreign_value(head, module, function, frozenset()))
        except RecursionError:
            answer = False
        if not answer and deep and isinstance(head, ast.Name):
            answer = True
            for kind, bound in _bound(graph, function, head.id):
                if kind in ("value", "from") and bound is not None:
                    answer = _foreign(graph, module, function, bound, seen)
                elif kind == "param":
                    held = _arguments_for(graph, module, function, head.id, [])
                    answer = bool(held) and all(_foreign(graph, owner, scope, argument, seen)
                                                for owner, scope, argument in held)
                elif kind == "import":
                    answer = graph.project_name(head.id, module) is None
                else:
                    answer = False
                if not answer:
                    break
    return answer


def _enter_proof(graph) -> bool:
    """Count one more nested step of a `_holds` proof, or refuse it past
    `_PROOF_DEPTH` nested steps: a proof deeper than that is not a proof,
    and its False only widens what the census reads."""
    active = graph.__dict__.get("_active_proofs", 0)
    if active >= _PROOF_DEPTH:
        return False
    graph._active_proofs = active + 1
    return True


# Nested proof steps allowed at once, well inside the interpreter's stack.
_PROOF_DEPTH = 120


_FRESH_BUILTIN_FUNCTIONS = frozenset({
    "sorted", "len", "repr", "ascii", "format", "isinstance", "issubclass", "hasattr", "callable", "open",
    "id", "hash", "abs", "round", "divmod", "ord", "chr", "hex", "oct", "bin", "any", "all", "input"})


def _makes_builtin(graph, module: str, function, call) -> bool:
    """`call` makes a fresh built-in or standard-library object: it calls a
    built-in type other than `type` and `super` (which hand back a project
    class or method), a built-in of `_FRESH_BUILTIN_FUNCTIONS`, or a class
    imported from the standard library (`ContextVar`, `Path`)."""
    import ast
    import builtins
    import importlib
    import sys

    if not isinstance(call.func, ast.Name) or _bound(graph, function, call.func.id):
        return False
    name = call.func.id
    imported = graph.aliases.get(module, {}).get(name)
    if imported is None and graph.project_name(name, module) is None:
        made = getattr(builtins, name, None)
        return name in _FRESH_BUILTIN_FUNCTIONS or (
            isinstance(made, type) and name not in ("type", "super"))
    if imported is None or imported.partition(".")[0] not in sys.stdlib_module_names:
        return False
    owner, _, leaf = imported.rpartition(".")
    try:
        made = getattr(importlib.import_module(owner), leaf) if owner else None
    except (ImportError, AttributeError):
        return False
    return isinstance(made, type) and made is not type


def _builtin_receiver(graph, module: str, function, value, deep=True, seen=None) -> bool:
    """`value` is itself a built-in or standard-library object, whatever it
    holds, so a method called on it is that object's own method and no
    project method of the name (`_holds` at level 0). A proof begun outside
    any other is cached; one begun inside another can be cut short by
    `_PROOF_DEPTH`, so it is not."""
    if seen is not None or graph.__dict__.get("_active_proofs", 0):
        return _holds(graph, module, function, value, 0, deep, set() if seen is None else seen)
    cache = graph.__dict__.setdefault("_receiver_cache", {})
    key = (id(value), id(function), deep)
    if key not in cache:
        cache[key] = _holds(graph, module, function, value, 0, deep, set())
    return cache[key]


# Methods of a built-in container that hand back what it holds (or a
# default the call passes).
_CONTENT_METHODS = frozenset({"get", "pop", "setdefault", "popitem", "popleft"})


def _holds(graph, module: str, function, value, level: int, deep, seen) -> bool:
    """At level 0, `value` is a built-in or standard-library object: it is
    `_foreign`; or a literal, display or comprehension; or a call that
    `_makes_builtin`; or a method of one that is not a content method
    (`_CONTENT_METHODS`: `d.get(k)` is what `d` holds, or its default); or
    an item of a container (`x[k]`), or the result of a content method, that
    holds such values only; or a `*args` or `**kwargs` parameter.
    At level n > 0, everything `value` holds n steps down (by iteration,
    item or content method) is one: it is `_foreign`, or a display or
    comprehension of such values, or a built-in call on such arguments
    (`dict(row)`, `sorted(items)`).
    At every level, an operator, conditional or boolean choice over such
    values; a local every binding of which is one, a loop, comprehension or
    unpacking target counting as one step into its source and a `with`
    target as its context, and everything written into which
    (`_writes_into`) is one step up; a project module-level object every
    assigned and written value of which is; and, with `deep`, a parameter
    every argument and the default of which is, and the result of a project
    function every returned value of which is. A cycle adds no value of its
    own; a level past 4 is not proved."""
    if level > 4:
        return False
    key = (id(value), level)
    if key in seen:
        return True
    seen.add(key)
    if not _enter_proof(graph):
        seen.discard(key)
        return False
    try:
        held = _foreign(graph, module, function, value, deep=deep) or _holds_by_form(
            graph, module, function, value, level, deep, seen)
    finally:
        graph._active_proofs -= 1
    if not held:
        # A node is in `seen` only while its proof runs, so that a cycle
        # back to it adds nothing; one whose proof failed is not a cycle, and
        # a later visit must not read it as proved.
        seen.discard(key)
    return held


def _holds_by_form(graph, module: str, function, value, level: int, deep, seen) -> bool:
    """`_holds` by the form of `value`, once `_foreign` has not proved it."""
    import ast

    def again(where, scope, item, depth=level):
        return _holds(graph, where, scope, item, depth, deep, seen)

    if isinstance(value, (ast.Constant, ast.JoinedStr, ast.Compare)):
        return True
    if isinstance(value, ast.BinOp):
        return again(module, function, value.left) and again(module, function, value.right)
    if isinstance(value, ast.UnaryOp):
        return again(module, function, value.operand)
    if isinstance(value, (ast.List, ast.Tuple, ast.Set)):
        return level == 0 or all(
            again(module, function, part.value if isinstance(part, ast.Starred) else part,
                  level if isinstance(part, ast.Starred) else level - 1) for part in value.elts)
    if isinstance(value, ast.Dict):
        return level == 0 or all(
            again(module, function, part, level - 1) for part in value.keys if part is not None) and all(
            again(module, function, part, level if key is None else level - 1)
            for key, part in zip(value.keys, value.values))
    if isinstance(value, ast.DictComp):
        return level == 0 or (again(module, function, value.key, level - 1)
                              and again(module, function, value.value, level - 1))
    if isinstance(value, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
        if level == 0:
            return True
        element = value.elt
        return again(module, function, element, level - 1)
    if isinstance(value, ast.IfExp):
        return again(module, function, value.body) and again(module, function, value.orelse)
    if isinstance(value, ast.BoolOp):
        return all(again(module, function, part) for part in value.values)
    if isinstance(value, ast.Subscript):
        return again(module, function, value.value, level + 1)
    if isinstance(value, ast.Attribute) and isinstance(value.ctx, ast.Load):
        package = graph.project_name(value.value.id, module) if isinstance(value.value, ast.Name) and not _bound(
            graph, function, value.value.id) else None
        if package is not None and not package[1]:
            # `project_module.name`
            # One node per module and name, kept on the graph: `_holds` keys
            # what it proved by node identity, so a node freed after its proof
            # would hand its address to the next one built.
            names = graph.__dict__.setdefault("_module_names", {})
            node = names.setdefault((package[0], value.attr), ast.Name(id=value.attr, ctx=ast.Load()))
            return bool(graph.load(package[0])) and again(package[0], None, node)
        held = _field_values(graph, value.attr)
        if held == [] and _attribute_stored(graph, value.attr):
            # Stored somewhere, yet no value listed: a form the listing misses
            # bound it, so an empty list proves nothing.
            return False
        return held is not None and all(again(where, scope, item) for where, scope, item in held)
    if isinstance(value, ast.Call):
        func = value.func
        passed = [*value.args, *(item.value for item in value.keywords)]
        if _makes_builtin(graph, module, function, value):
            return level == 0 or all(
                again(module, function, item.value if isinstance(item, ast.Starred) else item, level)
                for item in value.args) and all(
                again(module, function, item.value, level if item.arg is None else level - 1)
                for item in value.keywords)
        if isinstance(func, ast.Attribute) and again(module, function, func.value, 0):
            if func.attr in _CONTENT_METHODS:
                return again(module, function, func.value, level + 1) and all(
                    again(module, function, item) for item in passed)
            return level == 0 or (again(module, function, func.value) and all(
                again(module, function, item) for item in passed))
        made = graph.callee(value, module, function)
        if deep and made is not None and not made[1].endswith(".__init__"):
            returned = _returned_values(graph.defs[made])
            return bool(returned) and all(again(made[0], graph.defs[made], item) for item in returned)
        return False
    if not isinstance(value, ast.Name):
        return False
    if level == 0 and _narrowed(graph, module, function, value):
        return True
    bindings = _scoped_bindings(graph, function, value)
    if not bindings or any(kind in ("global", "import") for kind, _bound_value in bindings):
        owned = graph.project_name(value.id, module)
        if owned is None or not owned[1] or not graph.load(owned[0]) or owned in graph.defs or (
                owned[1] in graph.class_names.get(owned[0], {})):
            return False
        owner, leaf = owned
        held = [(owner, None, item, level) for item in graph.bindings.get(owner, {}).get(leaf, []) if item is not None]
        for node in _defs_naming(graph, owner, leaf):
            rebinds = _bound(graph, node, leaf)
            if not rebinds or any(kind == "global" for kind, _bound_value in rebinds):
                held += [(owner, node, item, level) for kind, item in rebinds if kind not in ("global", "import")]
                if level:
                    held += [(where, scope, item, level - 1) for where, scope, item in _writes_into(graph, owner, node, leaf)]
        held += [(where, scope, item, level) for where, scope, item in _attribute_values(graph, leaf)]
        return bool(held) and all(item is not None and again(where, scope, item, depth)
                                  for where, scope, item, depth in held)
    arguments = function.args if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)) else None
    packed = {item.arg for item in (arguments.vararg, arguments.kwarg) if item is not None} if arguments else set()
    for kind, bound in bindings:
        if kind == "value" and bound is not None:
            if not again(module, function, bound):
                return False
        elif kind == "param" and deep:
            held = _arguments_for(graph, module, function, value.id, [])
            if value.id in packed:
                if level and not all(again(where, scope, item, level - 1) for where, scope, item in held):
                    return False
            elif not held or not all(again(where, scope, item) for where, scope, item in held):
                return False
        elif kind == "from" and bound is not None:
            entered = any(item.context_expr is bound for node in ast.walk(function)
                          if isinstance(node, (ast.With, ast.AsyncWith)) for item in node.items)
            if not again(module, function, bound, level if entered else level + 1):
                return False
        else:
            return False
    return not level or all(again(where, scope, item, level - 1)
                            for where, scope, item in _writes_into(graph, module, function, value.id))


def _scoped_bindings(graph, function, name) -> list:
    """`_visible_bindings` of the Name node `name`; inside a comprehension
    that binds the name, only that comprehension's own binding."""
    import ast

    bindings = _visible_bindings(graph, function, name)
    if function is None:
        return bindings
    innermost = None
    for node in ast.walk(function):
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            for generator in node.generators:
                if name.id in {target.id for target in ast.walk(generator.target) if isinstance(target, ast.Name)} and (
                        any(sub is name for sub in ast.walk(node)) and not any(sub is name for sub in ast.walk(generator.iter))):
                    if innermost is None or any(sub is node for sub in ast.walk(innermost[0])):
                        innermost = (node, generator)
    if innermost is None:
        return bindings
    return [(kind, value) for kind, value in bindings if kind == "from" and value is innermost[1].iter]


def _builtin_test(graph, module: str, function, test, name: str):
    """True when `test` is `isinstance(name, T)` and every T is a built-in
    type other than `type` and `super`; "not" when it is `not` such a test;
    None otherwise. An instance of a subclass of T passes the test too, so a
    value of a project class that subclasses a built-in is read as that
    built-in."""
    import ast
    import builtins

    negated = isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not)
    call = test.operand if negated else test
    if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "isinstance"
            and len(call.args) == 2 and isinstance(call.args[0], ast.Name) and call.args[0].id == name):
        return None
    kinds = call.args[1].elts if isinstance(call.args[1], ast.Tuple) else [call.args[1]]
    if all(isinstance(kind, ast.Name) and not _bound(graph, function, kind.id)
           and graph.project_name(kind.id, module) is None and kind.id not in ("type", "super")
           and isinstance(getattr(builtins, kind.id, None), type) for kind in kinds):
        return "not" if negated else True
    return None


def _narrowed(graph, module: str, function, name) -> bool:
    """The Name node `name` is read where an `isinstance` test against
    built-in types (`_builtin_test`) has just held for it: after `and` the
    test, after `or not` the test, in the body of an `if` or `while` whose
    test (or one `and` part of it) is the test, in the element and later
    conditions of a comprehension with the test as a condition, or in a
    statement after `if not <test>:` whose body ends in `return`, `raise`,
    `continue` or `break`; and not rebound there before the read
    (`_rebindings`): a read after the name is assigned again inside that
    reach, or inside a loop there that also assigns it, holds the new value
    and is not narrowed."""
    import ast

    scope = function if function is not None else None
    if scope is None:
        return False
    cache = graph.__dict__.setdefault("_narrowed_cache", {})
    if id(scope) not in cache:
        covered = {}

        def cover(names, nodes):
            parents = {id(child): sub for node in nodes for sub in ast.walk(node)
                       for child in ast.iter_child_nodes(sub)}
            stores = _rebindings(names, nodes, parents)
            for node in nodes:
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load):
                        loops = _enclosing_loops(sub, parents)
                        covered.setdefault(id(sub), set()).update(
                            name for name in names if not any(
                                position < (sub.lineno, sub.col_offset) or loops & inside
                                for position, inside in stores.get(name, ())))

        def held(test, wanted):
            parts = test.values if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And) else [test]
            return {part_name for part in parts for part_name in {
                sub.id for sub in ast.walk(part) if isinstance(sub, ast.Name)}
                if _builtin_test(graph, module, function, part, part_name) is wanted}

        for node in ast.walk(scope):
            if isinstance(node, ast.BoolOp):
                for index, part in enumerate(node.values):
                    names = {sub.id for sub in ast.walk(part) if isinstance(sub, ast.Name)}
                    wanted = True if isinstance(node.op, ast.And) else "not"
                    hit = {candidate for candidate in names
                           if _builtin_test(graph, module, function, part, candidate) == wanted}
                    cover(hit, node.values[index + 1:])
            elif isinstance(node, (ast.If, ast.While, ast.IfExp)):
                cover(held(node.test, True), node.body if isinstance(node.body, list) else [node.body])
            elif isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
                for generator in node.generators:
                    for index, test in enumerate(generator.ifs):
                        hit = held(test, True)
                        rest = [*generator.ifs[index + 1:],
                                *([node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt])]
                        cover(hit, rest)
            for field in ("body", "orelse", "finalbody"):
                statements = getattr(node, field, None)
                if not isinstance(statements, list):
                    continue
                for index, statement in enumerate(statements):
                    if (isinstance(statement, ast.If) and not statement.orelse and statement.body
                            and isinstance(statement.body[-1], (ast.Return, ast.Raise, ast.Continue, ast.Break))):
                        test = statement.test
                        parts = test.values if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.Or) else [test]
                        hit = {candidate for part in parts for candidate in {
                            sub.id for sub in ast.walk(part) if isinstance(sub, ast.Name)}
                            if _builtin_test(graph, module, function, part, candidate) == "not"}
                        cover(hit, statements[index + 1:])
        cache[id(scope)] = covered
    return name.id in cache[id(scope)].get(id(name), set())


def _enclosing_loops(node, parents) -> set:
    """The ids of the `for` and `while` loops around `node` that `parents`
    (child id to parent, over one reach of statements) holds."""
    import ast

    loops = set()
    while id(node) in parents:
        node = parents[id(node)]
        if isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
            loops.add(id(node))
    return loops


def _rebindings(names, nodes, parents) -> dict:
    """{name: [(position, loops)]} for each assignment of one of `names`
    in `nodes`, in their own scope (not in a nested def, lambda, class or
    comprehension): `position` is where the new value takes hold (the end
    of the assignment, of a `for` loop's iterable, of a `with` item's
    expression, of a `:=`), and `loops` the loops around it
    (`_enclosing_loops`), whose next pass the new value also reaches."""
    import ast

    nested = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef,
              ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)
    found = {}
    for node in nodes:
        for sub in ast.walk(node):
            if not (isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store) and sub.id in names):
                continue
            chain, node_above = [], parents.get(id(sub))
            while node_above is not None:
                chain.append(node_above)
                node_above = parents.get(id(node_above))
            if any(isinstance(above, nested) for above in chain):
                continue
            child, holder = sub, None
            for above in chain:
                if isinstance(above, (ast.stmt, ast.NamedExpr, ast.withitem)):
                    holder = above
                    break
                child = above
            if holder is None:
                continue
            end = (holder.iter if isinstance(holder, (ast.For, ast.AsyncFor)) and child is holder.target
                   else holder.context_expr if isinstance(holder, ast.withitem) else holder)
            found.setdefault(sub.id, []).append(((end.end_lineno, end.end_col_offset), _enclosing_loops(sub, parents)))
    return found


def _is_class_var(annotation) -> bool:
    """Whether an annotation is `ClassVar` or `ClassVar[...]`, spelled bare,
    as `typing.ClassVar`, or as a string."""
    import ast

    if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
        try:
            annotation = ast.parse(annotation.value, mode="eval").body
        except SyntaxError:
            return False
    if isinstance(annotation, ast.Subscript):
        annotation = annotation.value
    return (isinstance(annotation, ast.Name) and annotation.id == "ClassVar") or (
        isinstance(annotation, ast.Attribute) and annotation.attr == "ClassVar")


def _field_values(graph, attr: str):
    """(module, def, value) for every value an attribute named `attr` of any
    object can hold, or None when one cannot be listed: each assignment of
    or write into such an attribute (`_attribute_values`); each class-level
    default of a field of that name; each keyword argument of that name in
    any call (a dataclass or record build, `replace(obj, attr=...)`); each
    positional argument of a call that builds a class declaring the field
    (`_built_classes`: by its name, a local bound to it, or its own
    method's `cls`, `type(self)` or `self.__class__`; only the field's own slot for a class without its own
    `__init__` or a base); and each value a project method of that name
    returns (a property). A `*` or `**` argument in a call of such a class
    is None."""
    import ast

    cache = graph.__dict__.setdefault("_field_cache", {})
    # Keyed on the graph's size too: a module loaded mid-trace can add a
    # writer of the attribute, and the answer read before it is then short.
    # The module count is in the key because a module can add a value and
    # no def (a class-level field default).
    key = (attr, len(graph._files), len(graph.defs))
    if key in cache:
        return cache[key]
    declaring, found = {}, list(_attribute_values(graph, attr))
    for owner in list(graph.class_names):
        for classes in graph.class_names[owner].values():
            for _qualified, node in classes.items():
                # A `ClassVar` is a class attribute, not a field: it takes no slot.
                fields = [statement.target.id for statement in node.body
                          if isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name)
                          and not _is_class_var(statement.annotation)]
                for statement in node.body:
                    target = statement.target if isinstance(statement, ast.AnnAssign) else (
                        statement.targets[0] if isinstance(statement, ast.Assign) and len(statement.targets) == 1
                        else None)
                    if isinstance(target, ast.Name) and target.id == attr:
                        # The positional slot a generated `__init__` gives the field; None (every slot)
                        # for a class with its own `__init__` or a base, whose order is not read here.
                        own = any(isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                                  and item.name == "__init__" for item in node.body)
                        slot = fields.index(attr) if attr in fields and not own and not node.bases else None
                        declaring.setdefault(node.name, set()).add(slot)
                        if statement.value is not None:
                            found.append((owner, None, statement.value))
    for (owner, qualified), node in list(graph.defs.items()):
        for call in ast.walk(node):
            if not isinstance(call, ast.Call):
                continue
            found += [(owner, node, item.value) for item in call.keywords if item.arg == attr]
            built = _built_classes(graph, qualified, node, call.func) & set(declaring)
            if built:
                if any(isinstance(item, ast.Starred) for item in call.args) or any(
                        item.arg is None for item in call.keywords):
                    cache[key] = None
                    return None
                slots = set().union(*(declaring[name] for name in built))
                found += [(owner, node, item) for index, item in enumerate(call.args)
                          if None in slots or index in slots]
    for method in _methods_named(graph, attr):
        found += [(method[0], graph.defs[method], item) for item in _returned_values(graph.defs[method])]
    cache[key] = found
    return found


def _built_classes(graph, qualified: str, function, func) -> set:
    """The names of the classes a call of `func` in the def `function`
    (named `qualified`) can build, as far as a field's slot is read: a class
    named plainly (`Found(...)`, `module.Found(...)`); a local bound to a
    class name, or to a choice of class names (`build = Found`, `build =
    Found if flag else Other`, then `build(...)`); and, in a method of a
    class, the method's own class through its first parameter (`cls(...)`
    in a classmethod, `type(self)(...)`, `self.__class__(...)`). Empty for
    any other callee."""
    import ast

    def names(value):
        if isinstance(value, ast.Name):
            return {value.id}
        if isinstance(value, ast.IfExp):
            return names(value.body) | names(value.orelse)
        if isinstance(value, ast.BoolOp):
            return set().union(*(names(item) for item in value.values))
        return set()

    if isinstance(func, ast.Attribute) and func.attr != "__class__":
        return {func.attr}
    positional = [argument.arg for argument in function.args.posonlyargs + function.args.args]
    first = positional[0] if positional and "." in qualified else None
    owner = {qualified.rpartition(".")[0].rpartition(".")[2]} if first else set()
    if isinstance(func, ast.Attribute):
        return owner if isinstance(func.value, ast.Name) and func.value.id == first else set()
    if isinstance(func, ast.Call):
        return owner if (isinstance(func.func, ast.Name) and func.func.id == "type" and len(func.args) == 1
                         and isinstance(func.args[0], ast.Name) and func.args[0].id == first) else set()
    if not isinstance(func, ast.Name):
        return set()
    if func.id == first and any(isinstance(item, ast.Name) and item.id == "classmethod"
                                for item in function.decorator_list):
        return owner
    return {func.id}.union(*(names(bound) for kind, bound in _bound(graph, function, func.id) if kind == "value"))


def _arguments_for(graph, module: str, function, name: str, unresolved: list) -> list:
    """(module, def, value) for each value the parameter `name` can hold.
    For a parameter of `function` itself: its default, and each argument a
    call of the function in the loaded modules passes there (`_calls_of`),
    by position or keyword; a starred or unpacked argument that could fill
    the parameter counts, and so does every extra argument for `*args` or
    `**kwargs`. The first parameter of a method (`self`, `cls`) holds the
    object, whose attributes are followed where they are read. A function
    no loaded code calls and that is never used as a value is called only
    from outside the loaded modules, so its parameters hold nothing the
    store work computes. One the loaded code uses as a value in a way whose
    calls cannot be seen (`_calls_of`) is appended to `unresolved`.
    For a parameter of a function or lambda nested in `function`: every
    argument of every call in `function` of the nested function's name, or,
    for a lambda passed to a call, every other argument of that call (a key
    function's element)."""
    graph.parameter_class(function, name)  # builds the def-key index
    key = graph._keys.get(id(function))
    arguments = function.args
    own = [argument.arg for argument in (
        *arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs,
        *(extra for extra in (arguments.vararg, arguments.kwarg) if extra))]
    if key is None or name not in own:
        return _nested_arguments(module, function, name)
    positional = [argument.arg for argument in arguments.posonlyargs + arguments.args]
    if _binds_its_first(key, function) and positional[:1] == [name]:
        return []
    found = list(_default_of(graph, function, name))
    calls, unseen = _calls_of(graph, key)
    if unseen:
        unresolved.append((f"{key[0]}.py:{function.lineno}",
                           f"a parameter of a function used as a value whose calls cannot be seen: {name}"))
    for owner, caller, call in calls:
        found += [(owner, caller, value) for value in _passed(graph, function, name, call)]
    return found


def _binds_its_first(key, function) -> bool:
    """A method whose first parameter the call binds (`self`, `cls`): a def
    in a class body that is not a `@staticmethod`, whose parameters all
    take the call's arguments."""
    import ast

    static = any(
        (isinstance(decorator, ast.Name) and decorator.id == "staticmethod")
        or (isinstance(decorator, ast.Attribute) and decorator.attr == "staticmethod")
        for decorator in function.decorator_list
    )
    return "." in key[1] and not static


def _call_shift(key, function, call) -> int:
    """How many parameters of the def `function` (keyed `key`) `call`
    binds before its first argument: one for a method called on an
    attribute (`self.m(x)`, `obj.m(x)`, `C.c(x)` for a classmethod), none
    for a static method, a plain call, or a plain method called on its own
    class (`C.m(obj, x)`, which passes the object itself)."""
    import ast

    func = call.func
    name = key[1].rsplit(".", 1)[-1]
    if name in ("__init__", "__new__") and _binds_its_first(key, function):
        # `Store(src)` binds the new object (or the class) first; the
        # explicit `Store.__init__(obj, src)` and `super().__new__(cls)`
        # pass it themselves.
        explicit = isinstance(func, ast.Attribute) and func.attr == name
        if not explicit:
            return 1
        if name == "__new__":
            return 0
    if not (_binds_its_first(key, function) and isinstance(func, ast.Attribute)):
        return 0
    owner = func.value.attr if isinstance(func.value, ast.Attribute) else (
        func.value.id if isinstance(func.value, ast.Name) else None)
    classmethod_ = any(
        (isinstance(decorator, ast.Name) and decorator.id == "classmethod")
        or (isinstance(decorator, ast.Attribute) and decorator.attr == "classmethod")
        for decorator in function.decorator_list
    )
    on_its_class = owner == key[1].rsplit(".", 1)[0].rsplit(".", 1)[-1]
    return 0 if on_its_class and not classmethod_ else 1


def _default_of(graph, function, name: str) -> list:
    """[(module, None, default)] for the default of the parameter `name` of
    the def `function`, read at module scope; [] when it has none."""
    graph.parameter_class(function, name)  # builds the def-key index
    key = graph._keys.get(id(function))
    arguments = function.args
    positional = [argument.arg for argument in arguments.posonlyargs + arguments.args]
    defaults = dict(zip(positional[len(positional) - len(arguments.defaults):], arguments.defaults))
    defaults.update({argument.arg: value for argument, value in zip(arguments.kwonlyargs, arguments.kw_defaults)
                     if value is not None})
    return [(key[0], None, defaults[name])] if key is not None and name in defaults else []


def _passed(graph, function, name: str, call) -> list:
    """The argument expressions `call`, a call of the def `function`, can pass
    to its parameter `name`: by position or keyword; a starred or unpacked
    argument that could fill it, and a positional one after a starred one
    that could; every extra argument for `*args` or `**kwargs`. A method's
    position counts `self` when it is called on an attribute."""
    import ast

    graph.parameter_class(function, name)  # builds the def-key index
    key = graph._keys.get(id(function))
    arguments = function.args
    positional = [argument.arg for argument in arguments.posonlyargs + arguments.args]
    method = key is not None and _binds_its_first(key, function)
    star = arguments.vararg.arg if arguments.vararg else None
    double = arguments.kwarg.arg if arguments.kwarg else None
    named = set(positional) | {argument.arg for argument in arguments.kwonlyargs}
    shift = _call_shift(key, function, call) if method else 0
    if name == star:
        passed = [item.value if isinstance(item, ast.Starred) else item
                  for item in call.args[max(len(positional) - shift, 0):]]
        return passed + [item.value for item in call.args if isinstance(item, ast.Starred)]
    if name == double:
        return [item.value for item in call.keywords if item.arg is None or item.arg not in named]
    passed = [item.value for item in call.keywords if item.arg == name or item.arg is None]
    if name in positional:
        index = positional.index(name) - shift
        for position, item in enumerate(call.args):
            if isinstance(item, ast.Starred):
                if position <= index:
                    passed.append(item.value)
                continue
            # After a starred argument a positional one lands at its count of
            # plain arguments before it or later, as far as the unpacking
            # reaches, so it can fill any parameter from there on.
            plain_before = sum(not isinstance(earlier, ast.Starred) for earlier in call.args[:position])
            after_star = plain_before != position
            if position == index if not after_star else plain_before <= index:
                passed.append(item)
    return passed


def _nested_arguments(module: str, function, name: str) -> list:
    """(module, def, value) for a parameter `name` of a function or lambda
    nested in `function` (`_arguments_for`): its default, each argument a
    call of the nested def by its name passes, each argument of a call
    through a local bound to the lambda, and each other argument of a call
    the lambda is handed to."""
    import ast

    found, holders = [], []
    for node in ast.walk(function):
        if node is function or not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        every = node.args
        if any(argument.arg == name for argument in (
                *every.posonlyargs, *every.args, *every.kwonlyargs,
                *(extra for extra in (every.vararg, every.kwarg) if extra))):
            holders.append(node)
    for holder in holders:
        # The parameter's default, evaluated where the nested def stands.
        every = holder.args
        positional = [*every.posonlyargs, *every.args]
        defaults = dict(zip([argument.arg for argument in positional[len(positional) - len(every.defaults):]],
                            every.defaults))
        defaults.update({argument.arg: value for argument, value in zip(every.kwonlyargs, every.kw_defaults)
                         if value is not None})
        if name in defaults:
            found.append((module, function, defaults[name]))
    # The names a lambda is bound to, so a call through one is a call of it.
    lambda_names = {
        target.id: node.value for node in ast.walk(function) if isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Lambda) for target in node.targets if isinstance(target, ast.Name)
    }
    for call in (node for node in ast.walk(function) if isinstance(node, ast.Call)):
        passed = [*call.args, *(item.value for item in call.keywords)]
        for holder in holders:
            if isinstance(holder, ast.Lambda) and (
                    isinstance(call.func, ast.Name) and lambda_names.get(call.func.id) is holder):
                found += [(module, function, item.value if isinstance(item, ast.Starred) else item)
                          for item in passed]
            elif isinstance(holder, ast.Lambda) and any(item is holder for item in passed):
                found += [(module, function, item) for item in passed if item is not holder]
            elif not isinstance(holder, ast.Lambda) and isinstance(call.func, ast.Name) and (
                    call.func.id == holder.name):
                found += [(module, function, item.value if isinstance(item, ast.Starred) else item)
                          for item in passed]
    return found


def _calls_of(graph, key) -> tuple:
    """(calls, unseen) for the def `key`. `calls` is (caller module, caller
    def, call) for every call of it the loaded modules make: a call
    `_DetectionGraph.callee` or `_table_callees` resolves to it; for a
    method, a call of a method of that name on an object no call resolves;
    a call of a local or parameter that holds it (`_callables`, so a
    function passed as an argument is found where the receiving function
    calls its parameter). `unseen` is True when the def is used as a value
    (`references` on a name that is not called) and some such use is an
    argument of a call that resolves to no project function (a
    standard-library higher-order call such as `sorted(key=...)` or
    `functools.partial`), or is stored anywhere but a local, a loop display
    or a module-level table, or returned; or when it is used as a value and
    the loaded code calls some local, parameter or computed callee whose
    callables `_callables` cannot name, since that call could be one of
    it."""
    import ast

    cache = getattr(graph, "_calls_cache", None)
    if cache is None or cache[0] != len(graph.defs):
        resolved, untyped, local_calls, foreign_uses, value_uses = {}, {}, [], set(), set()
        for (owner, _qualified), node in list(graph.defs.items()):
            arguments_of = {}
            for call in ast.walk(node):
                if not isinstance(call, ast.Call):
                    continue
                for item in [*call.args, *(keyword.value for keyword in call.keywords)]:
                    arguments_of[id(item.value if isinstance(item, ast.Starred) else item)] = call
                found = graph.callee(call, owner, node)
                if found is not None:
                    resolved.setdefault(found, []).append((owner, node, call))
                    continue
                tabled = _table_callees(graph, owner, node, call)
                if tabled:
                    for value in tabled:
                        resolved.setdefault(graph.refers_to(value, owner), []).append((owner, node, call))
                elif (isinstance(call.func, ast.Name) and _bound(graph, node, call.func.id)) or isinstance(
                        call.func, (ast.Call, ast.Subscript)):
                    local_calls.append((owner, node, call))
                elif isinstance(call.func, ast.Attribute) and not _builtin_receiver(
                        graph, owner, node, call.func.value, deep=False):
                    untyped.setdefault(call.func.attr, []).append((owner, node, call))
            called = {id(call.func) for call in ast.walk(node) if isinstance(call, ast.Call)}
            held = {id(value) for sub in ast.walk(node) for target, value in _stores(sub)
                    if isinstance(target, ast.Name)}
            held |= {id(item) for sub in ast.walk(node) if isinstance(sub, (ast.For, ast.comprehension))
                     for item in ast.walk(sub.iter)}
            held |= {id(item) for value in _returned_values(node)
                     for item in (value.elts if isinstance(value, (ast.Tuple, ast.List)) else [value])}
            for expression, target in graph.references(node, owner):
                if id(expression) not in called:
                    value_uses.add(target)
                if id(expression) in called or id(expression) in held or (
                        isinstance(expression, ast.Name) and any(
                            kind != "import" for kind, _value in _bound(graph, node, expression.id))):
                    continue
                receiver = arguments_of.get(id(expression))
                if receiver is None or (graph.callee(receiver, owner, node) is None
                                        and not _table_callees(graph, owner, node, receiver)):
                    foreign_uses.add(target)
        cache = graph._calls_cache = [len(graph.defs), resolved, untyped, local_calls, foreign_uses, None, value_uses]
    if cache[5] is None:
        cache[5], graph._unknown_callable_calls = {}, []
        for owner, node, call in cache[3]:
            held = _callables(graph, owner, node, call.func, set())
            if held is None:
                graph._unknown_callable_calls.append(f"{owner}.py:{call.lineno} {_callee_text(call.func)}")
            for _module, _scope, value in held or ():
                if isinstance(value, tuple):
                    cache[5].setdefault(value, []).append((owner, node, call))
    calls = list(cache[1].get(key, [])) + list(cache[5].get(key, []))
    if "." in key[1]:
        calls += cache[2].get(key[1].rpartition(".")[2], [])
    return calls, key in cache[4] or (key in cache[6] and bool(graph._unknown_callable_calls))


def _flow_allowed(not_a_route: dict, condition, sink) -> bool:
    """A store-work condition's value may reach a git question as an argument
    of the def `sink` only when the condition is a key of
    `_ASKS_ABOUT_RECORDED_DIRECTORY` naming that sink and its NOT_A_ROUTE
    reason ends with `_AFTER_DETECTION_ASKS`."""
    return (_ASKS_ABOUT_RECORDED_DIRECTORY.get(condition) == sink
            and not_a_route.get(condition, "").endswith(_AFTER_DETECTION_ASKS))


# The connection and cursor methods that run a statement on the store.
_STORE_STATEMENTS = frozenset({"execute", "executemany", "executescript"})


def _store_reading_conditions(graph, conditions) -> set:
    """Each `("call", NAME)` of `conditions` that reads or writes the store,
    read from the code and not from its NOT_A_ROUTE reason: a call from a
    detection module to a function of another project module that runs a
    statement on the store (`_STORE_STATEMENTS`), itself or through any
    function it reaches (`_DetectionGraph.references`).

    NOT COVERED: a condition that names no function (`<call to no function
    ...>`, a method on an object the census cannot type), whose store work
    is known by its reason alone; and a statement run through another
    method name, or by a function reached only as a value the graph does
    not follow."""
    import ast

    from fixtures.identity_git import qualified_name

    calls = []
    for (module, _name), node in list(graph.defs.items()):
        if module not in DETECTION_MODULES:
            continue
        for expression, target in graph.references(node, module):
            if target[0] not in DETECTION_MODULES:
                spelled = (qualified_name(expression, graph.aliases[module]) or "").rpartition(".")[2]
                calls.append((spelled, target, None))
    targets = {condition: found for condition, (found, _sites) in _call_conditions(calls).items()}
    runs, reads = {}, set()

    def runs_statement(key):
        if key not in runs:
            runs[key] = any(isinstance(node, ast.Attribute) and node.attr in _STORE_STATEMENTS
                            for node in ast.walk(graph.defs[key]))
        return runs[key]

    for condition in conditions:
        seen, pending = set(), list(targets.get(condition, ()))
        while pending:
            key = pending.pop()
            if key in seen or not graph.load(key[0]) or key not in graph.defs:
                continue
            seen.add(key)
            if runs_statement(key):
                reads.add(condition)
                break
            pending += [target for _expression, target in graph.references(graph.defs[key], key[0])]
    return reads


def _store_work_git_taint(not_a_route: dict, inputs: dict) -> tuple:
    """(questions, problems, allowed, graph): each git question the memory
    CLI's command work asks (`_store_work_git_questions`); each problem, as
    (question site, source site, conditions, trace path); and each allowed
    flow, as (condition, sink call site). A problem is a call at a site
    (`route_inputs`' `module.py:line`) of a store-work condition (one the
    code shows reading the store, `_store_reading_conditions`, whatever its
    reason says, or one whose NOT_A_ROUTE reason ends with `_AFTER_DETECTION`
    or `_AFTER_DETECTION_ASKS`) that one trace back from every question's
    arguments reaches (`_traced_sources`), or a place that trace cannot
    follow, whose conditions are `(("unresolved", why),)`. One trace serves
    every question, so a source is reported once, under the first question
    that reached it. `graph` is the loaded census graph the trace read. The
    trace stops at the parameters of each sink of
    `_ASKS_ABOUT_RECORDED_DIRECTORY` and traces each argument a call passes
    there on its own: a condition `_flow_allowed` for that sink is an
    allowed flow there; every other store-work condition is a problem."""
    graph = _DetectionGraph()
    for module in (*DETECTION_MODULES, *(module for module, _name in PASS_SETUPS)):
        graph.load(module)
    _pass_openings(graph)
    questions, _reached = _store_work_git_questions(graph)
    store_work = {condition for condition, reason in not_a_route.items()
                  if reason.endswith(_AFTER_DETECTION) or reason.endswith(_AFTER_DETECTION_ASKS)}
    store_work |= _store_reading_conditions(graph, inputs)
    tainted_sites = {}
    for condition, sites in inputs.items():
        if condition in store_work:
            for site in sites:
                tainted_sites.setdefault(site, set()).add(condition)
    starts, asked = [], []
    for module, key, call in questions:
        for argument in [*call.args, *(keyword.value for keyword in call.keywords)]:
            starts.append((module, graph.defs[key], argument))
            asked.append(f"{module}.py:{call.lineno}")
    sinks = frozenset(_ASKS_ABOUT_RECORDED_DIRECTORY.values())
    unresolved, parents, problems, crossings, allowed = [], {}, [], [], set()

    def path(step):
        sites = []
        while step is not None:
            step, site = parents[step]
            sites.append(site)
        return " <- ".join(sites)

    for (owner, source), (origin, step) in _traced_sources(
            graph, starts, unresolved, parents, barriers=sinks, crossings=crossings).items():
        hit = tainted_sites.get(f"{owner}.py:{source.lineno}")
        if hit:
            problems.append((asked[origin], f"{owner}.py:{source.lineno}", tuple(sorted(hit)), path(step)))
    problems += [(asked[origin], where, (("unresolved", why),), "") for where, why, origin in unresolved]
    for owner, caller, argument, sink in crossings:
        crossing_unresolved, crossing_parents = [], {}
        handed = f"{owner}.py:{argument.lineno}"
        for (module, source), (_origin, step) in _traced_sources(
                graph, [(owner, caller, argument)], crossing_unresolved, crossing_parents,
                barriers=sinks).items():
            site = f"{module}.py:{source.lineno}"
            for condition in tainted_sites.get(site, ()):
                if _flow_allowed(not_a_route, condition, sink):
                    allowed.add((condition, handed))
                else:
                    problems.append((handed, site, (condition,), "through a sink of _ASKS_ABOUT_RECORDED_DIRECTORY"))
        problems += [(handed, where, (("unresolved", why),), "") for where, why, _o in crossing_unresolved]
    return questions, sorted(set(problems)), sorted(allowed), graph


# The second half of each NOT_A_ROUTE reason for a memory CLI command's store work.
# Each half is pinned: `test_only_pact_memory_init_sets_the_identity_store_work_reads`
# and `test_no_git_question_takes_a_store_work_value`.
_AFTER_DETECTION = (
    "; it runs after PACTMemory.__init__ has detected the identity, which only __init__ sets, "
    "and no git question takes its value"
)


# The second half of the NOT_A_ROUTE reason of each condition whose value the
# refusal check hands to git, and the def through which alone it may reach a
# git question (`_flow_allowed`): `format_project_dir_disagreement`'s kind check
# asks `recorded_main_root` two questions about the recorded project directory,
# `rev-parse --show-toplevel` and then `--git-common-dir`. Pinned by
# `test_no_git_question_takes_a_store_work_value` and
# `test_the_recorded_directory_allowance_names_its_conditions`.
_AFTER_DETECTION_ASKS = (
    "; it runs after PACTMemory.__init__ has detected the identity, which only __init__ sets, "
    "and a git question takes its value only in the refusal check `format_project_dir_disagreement`, "
    "which asks git two questions about the recorded project directory (`recorded_main_root`): "
    "`rev-parse --show-toplevel`, then `--git-common-dir`, each keyed on that directory"
)


_ASKS_ABOUT_RECORDED_DIRECTORY = {
    ("call", "env_record_project_dir_disagreement"): ("pact_session", "format_project_dir_disagreement"),
    ("call", "format_project_dir_disagreement"): ("pact_session", "format_project_dir_disagreement"),
}


# The reasons `_derived_reason` computes for a build or a method call, by the
# kind of code it finds.
_KIND_REASONS = {
    "opening class": "a class a pass opening builds; the census reads every method it defines",
    "build": "builds a record class (fields only)",
    "pattern": "a method of a compiled literal pattern",
    "method-free build": (
        "builds a method-free class whose chain ends in outside bases, so neither the build nor an "
        "instance runs project code"
    ),
    "followed build": (
        "builds a plain class; the census follows the build into its __init__, and a method the class "
        "defines into the class wherever it types the object as that build (instance_target)"
    ),
}


_INERT_BASE = "a base whose project classes define no __init_subclass__ or __class_getitem__ and name no metaclass"


_SHAPE_CALL = re.compile(r"<call to no function ([\w.]+): (\w+)(?:\.(\w+))?>")


_SHAPE_ANNOTATED = re.compile(r"<name imported from a project module ([\w.]+): (\w+) in an annotation>")


_SHAPE_STATEMENT = re.compile(r"<class statement on a project name ([\w.]+): \w+ (base|keyword \w+|decorator) (\w+)>")


_SHAPE_OWN = re.compile(r"<class of its own module used as a value ([\w.]+): ([\w.]+?)( in an annotation)?>")


def _derived_graph():
    """The census graph `route_inputs` reads, with the pass openings read."""
    graph = _DetectionGraph()
    for module in (*DETECTION_MODULES, *(module for module, _name in PASS_SETUPS)):
        graph.load(module)
    _pass_openings(graph)
    return graph


def _call_kind(graph, condition):
    """The kind of code a `<call to no function m: X[.method]>` condition
    names, as a key of `_KIND_REASONS`, or None for any other code:
    - "opening class": a class a pass opening builds (`_pass_openings`),
      whose methods `route_inputs` reads as roots;
    - "build": a NamedTuple whose body holds only annotated fields with
      literal defaults and a docstring (no method, decorator or keyword);
    - "method-free build": a `plain_class` that defines no method, nor does
      any project base of it;
    - "followed build": a `plain_class` with an `__init__` in its chain
      (`init_of`);
    - "pattern": a method called on a module name (followed through
      imports) whose every binding is `re.compile` of literals or `re`
      flags."""
    import ast

    from fixtures.identity_git import qualified_name

    found = _SHAPE_CALL.fullmatch(condition[1]) if condition[0] == "call" else None
    if not found:
        return None
    module, name, method = found.groups()
    assert graph.load(module), module
    owned = graph.project_name(name, module)
    if owned is None or not owned[1]:
        return None

    def literal(value):
        try:
            ast.literal_eval(value)
        except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
            return False
        return True

    owner, leaf = owned
    graph.load(owner)
    node = graph.classes.get(owner, {}).get(leaf)
    if method is not None:
        aliases = graph.aliases[owner]
        values = graph.bindings[owner].get(leaf, [])

        def flag(value):
            if isinstance(value, ast.BinOp) and isinstance(value.op, ast.BitOr):
                return flag(value.left) and flag(value.right)
            return (qualified_name(value, aliases) or "").startswith("re.")

        return "pattern" if values and all(
            isinstance(value, ast.Call) and qualified_name(value.func, aliases) == "re.compile"
            and all(literal(argument) or flag(argument) for argument in [*value.args, *(kw.value for kw in value.keywords)])
            for value in values
        ) else None
    if node is None:
        return None
    plain = graph.plain_class(ast.Name(id=name, ctx=ast.Load()), module) == owned

    def methods(of):
        return [item for item in of.body if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))]

    if owned in graph.opening_classes:
        return "opening class"
    if ([ast.unparse(base) for base in node.bases] in (["NamedTuple"], ["typing.NamedTuple"])
            and not node.decorator_list and not node.keywords and all(
                (isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name)
                 and (item.value is None or literal(item.value)))
                or (isinstance(item, ast.Expr) and isinstance(item.value, ast.Constant))
                for item in node.body)):
        return "build"
    if plain and not methods(node) and all(
            not methods(graph.classes[base[0]][base[1]]) for base in graph.project_bases(owned)):
        return "method-free build"
    if plain and graph.init_of(owned) is not None:
        return "followed build"
    return None


def _class_reason(graph, condition):
    """The reason a class condition's code gives, or None for a form this
    does not read: for a name used in an annotation, the class's module, its
    form (a NamedTuple, an Enum, a @dataclass, a plain class or a class
    whose every base is from outside the project, such as Exception) and
    whether its body defines a method; for a class statement on a project
    base, that the base and every project class it derives from define no
    `__init_subclass__` or `__class_getitem__` and name no metaclass; for a
    class of its own module used as a value, its form as for an annotation,
    that same hook-free chain, and whether the use is an annotation."""
    import ast

    text = condition[1] if condition[0] == "call" and len(condition) > 1 else ""

    def class_node(name, module):
        assert graph.load(module), module
        owned = graph.project_name(name, module)
        if owned is None or not owned[1] or not graph.load(owned[0]):
            return None, None
        return owned[0], graph.classes.get(owned[0], {}).get(owned[1])

    def described(owner, node):
        bases = [ast.unparse(base) for base in node.bases]
        decorators = [ast.unparse(decorator) for decorator in node.decorator_list]
        outside = all(
            isinstance(base, ast.Name) and graph.project_name(base.id, owner) is None
            or isinstance(base, ast.Attribute) and isinstance(base.value, ast.Name)
            and graph.project_name(base.value.id, owner) is None
            for base in node.bases
        )
        form = (
            "NamedTuple " if bases in (["NamedTuple"], ["typing.NamedTuple"]) and not decorators
            else "Enum " if bases in (["Enum"], ["enum.Enum"]) and not decorators
            else "@dataclass " if decorators in (["dataclass"], ["dataclasses.dataclass"]) and not bases
            else "" if not bases and not decorators
            else f"{' and '.join(bases)}-based " if outside and not decorators
            else None
        )
        if form is None or node.keywords:
            return None
        short = owner.rpartition(".")[2]
        has_methods = any(isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) for item in node.body)
        return (f"{short}{chr(39) if short.endswith('s') else chr(39) + 's'} {form}class"
                f"{' with methods' if has_methods else ''}")

    def no_hooks(owner, node, depth=0):
        if depth > 8 or any(keyword.arg == "metaclass" for keyword in node.keywords) or any(
            isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
            and item.name in ("__init_subclass__", "__class_getitem__")
            for item in node.body
        ):
            return False
        for base in node.bases:
            if isinstance(base, ast.Name):
                parent_owner, parent = class_node(base.id, owner)
                if parent is not None and not no_hooks(parent_owner, parent, depth + 1):
                    return False
                if parent is None and graph.project_name(base.id, owner) is not None:
                    return False
            elif not (isinstance(base, ast.Attribute) and isinstance(base.value, ast.Name)
                      and graph.project_name(base.value.id, owner) is None):
                return False
        return True

    found = _SHAPE_ANNOTATED.fullmatch(text)
    if found:
        owner, node = class_node(found.group(2), found.group(1))
        described_text = described(owner, node) if node is not None else None
        return None if described_text is None else f"{described_text}, named in an annotation"
    found = _SHAPE_STATEMENT.fullmatch(text)
    if found:
        module, role, name = found.groups()
        owner, node = class_node(name, module)
        return _INERT_BASE if role == "base" and node is not None and no_hooks(owner, node) else None
    found = _SHAPE_OWN.fullmatch(text)
    if found:
        module, name, in_annotation = found.groups()
        assert graph.load(module), module
        node = next((names[name] for names in graph.class_names.get(module, {}).values() if name in names), None)
        described_text = described(module, node) if node is not None and no_hooks(module, node) else None
        return None if described_text is None else (
            f"{described_text}, with no __init_subclass__, __class_getitem__ or metaclass in its project chain, "
            + ("named in an annotation" if in_annotation else "used as a value")
        )
    return None


def _derived_reason(graph, condition):
    """The reason the census computes from the code a condition names, or
    None when it computes none and NOT_A_ROUTE must name the condition: a
    build or a compiled pattern's method (`_call_kind`, `_KIND_REASONS`),
    or a class used in an annotation, as a value or as a base
    (`_class_reason`)."""
    kind = _call_kind(graph, condition)
    return _KIND_REASONS[kind] if kind is not None else _class_reason(graph, condition)


@functools.lru_cache(maxsize=2)
def _derived_reasons_for(fingerprint: tuple) -> dict:
    """{condition: reason} for each condition `route_entry_conditions`
    finds whose reason `_derived_reason` computes, for the tree
    `fingerprint` names."""
    graph = _derived_graph()
    reasons = {condition: _derived_reason(graph, condition) for condition in route_entry_conditions()}
    return {condition: reason for condition, reason in reasons.items() if reason is not None}


def _renamed_local_rows(stale, conditions) -> dict:
    """{stale row: current condition} for a stale `<call to no function M:
    NAME.method>` row whose module and method a current condition shares
    with another receiver name: most likely the local was renamed."""
    import re

    shape = re.compile(r"<call to no function (\S+): (\w+)\.(\w+)>$")
    current = {}
    for condition in conditions:
        found = shape.match(condition[1]) if len(condition) == 2 and condition[0] == "call" else None
        if found:
            current.setdefault((found[1], found[3]), []).append(condition)
    renamed = {}
    for row in stale:
        found = shape.match(row[1]) if len(row) == 2 and row[0] == "call" else None
        if found and current.get((found[1], found[3])):
            renamed[row] = current[(found[1], found[3])]
    return renamed
