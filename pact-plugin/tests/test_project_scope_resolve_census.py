"""Every resolve in project_scope.py is loop-aware and caught for a loop.

Location: pact-plugin/tests/test_project_scope_resolve_census.py

`Path.resolve()` raises RuntimeError on a symlink loop on Python 3.12, and
on 3.13 returns the looped path without raising (measured, 3.13.18).
project_scope resolves through `git_helpers.loopfree_resolve`, which raises
RuntimeError on a loop on every Python, and classifies directories for
writers, so a raise there would crash a hook instead of answering
"unknown". This census reads the module's syntax tree: no bare
`.resolve()` call is left, each `loopfree_resolve` call sits in the
body of a `try` that has a handler naming RuntimeError, and an
`os.path.realpath` call, which never raises on a loop on any Python and
returns the looped path, stands only where `REALPATH_SITES` says why a
looped answer is harmless there. A new call of any kind outside the rule
turns this red, outside every function too (module level and a class body
are counted as `<module>`), and so does the function handed over uncalled
(`map(os.path.realpath, paths)`, `key=Path.resolve`): a bare reference to
`resolve` counts as a bare call, one to `loopfree_resolve` is refused
because where it runs cannot be read off, and one to `realpath` counts in
its function's total.

NOT COVERED: a name reached as text (`getattr(os.path, "realpath")`), a star
import, and a reference kept under another name once bound (the binding
itself is counted; later uses of the new name are not).
"""
from __future__ import annotations

import ast
from pathlib import Path

SOURCE = (
    Path(__file__).resolve().parent.parent / "hooks" / "shared" / "project_scope.py"
)


def _names(node) -> set[str]:
    if node is None:
        return set()
    if isinstance(node, ast.Tuple):
        return {name for elt in node.elts for name in _names(elt)}
    if isinstance(node, ast.Name):
        return {node.id}
    if isinstance(node, ast.Attribute):
        return {node.attr}
    return set()


def _guarded_lines(tree) -> set[int]:
    """Lines inside a try body whose handlers name RuntimeError."""
    lines: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Try) and any(
            "RuntimeError" in _names(handler.type) for handler in node.handlers
        ):
            for stmt in node.body:
                lines.update(range(stmt.lineno, stmt.end_lineno + 1))
    return lines


def _called(tree) -> set[int]:
    """The ids of the nodes that are called."""
    return {id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}


def _named(node, name: str) -> bool:
    return (isinstance(node, ast.Name) and node.id == name) or (
        isinstance(node, ast.Attribute) and node.attr == name
    )


def _resolve_calls(tree) -> list[int]:
    """Lines of each `.resolve()` call and each `.resolve` handed over
    uncalled."""
    called = _called(tree)
    return sorted(
        [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            # With any arguments: `p.resolve()`, `p.resolve(True)`,
            # `p.resolve(strict=False)` and the unbound `Path.resolve(p)`.
            and node.func.attr == "resolve"
        ] + [
            node.lineno for node in ast.walk(tree)
            if isinstance(node, ast.Attribute) and node.attr == "resolve" and id(node) not in called
        ]
    )


def _loopfree_references(tree) -> list[int]:
    """Lines where `loopfree_resolve` is named without being called."""
    called = _called(tree)
    return sorted(
        node.lineno for node in ast.walk(tree)
        if _named(node, "loopfree_resolve") and id(node) not in called
    )


def _loopfree_calls(tree) -> list[int]:
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and (
            (isinstance(node.func, ast.Name) and node.func.id == "loopfree_resolve")
            or (isinstance(node.func, ast.Attribute) and node.func.attr == "loopfree_resolve")
        )
    ]


# The functions that may keep `os.path.realpath`, with how many calls and why
# a looped path there cannot pass a check it should fail.
REALPATH_SITES = {
    "_git_metadata_at_or_above": (
        1, "the looped path is stat'ed next, which raises OSError on the loop, "
           "and that handler answers True (metadata present): fail closed",
    ),
    "_record_worktree_identity": (
        2, "a looped project_dir never reaches either call: the function returns "
           "at its directory.is_dir() check, which is False for any path with a loop "
           "in it, and for every other path realpath and loopfree_resolve agree",
    ),
}


def _own_nodes(function):
    """Every node in `function`'s body, not descending into a function
    defined inside it, which is counted as its own."""
    stack = list(ast.iter_child_nodes(function))
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            stack.extend(ast.iter_child_nodes(node))


def _realpath_calls(tree) -> dict:
    """{function: uses of the name realpath in it, called or handed over
    uncalled, however imported or aliased}, a nested function's uses counted
    for it alone, and `<module>` for the uses outside every function: module
    level and class bodies, a lambda there included."""
    found: dict = {}
    scopes = [("<module>", tree)] + [
        (function.name, function) for function in ast.walk(tree)
        if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    for name, scope in scopes:
        count = sum(_named(node, "realpath") for node in _own_nodes(scope))
        if count:
            found[name] = found.get(name, 0) + count
    return found


def test_every_realpath_call_is_one_a_looped_answer_cannot_mislead():
    """RED WHEN a function gains an `os.path.realpath` call `REALPATH_SITES`
    does not list, or a listed site's count changes (a converted or stale
    entry), so each looped answer the module keeps is one named here."""
    found = _realpath_calls(ast.parse(SOURCE.read_text(encoding="utf-8")))
    assert found == {name: count for name, (count, _why) in REALPATH_SITES.items()}, found
    assert all(why for _count, why in REALPATH_SITES.values())


def test_the_realpath_census_sees_a_call():
    """Control: a call by its full name, nested in a function, is counted."""
    tree = ast.parse("import os\ndef f(p):\n    return [os.path.realpath(p), os.path.realpath(p)]\n")
    assert _realpath_calls(tree) == {"f": 2}


def test_the_realpath_census_sees_a_use_outside_every_function():
    """Control: a call at module level, one in a class body and one in a
    module-level lambda are counted as `<module>`, and a method's call stays
    the method's. RED WHEN the census reads function bodies only."""
    tree = ast.parse(
        "import os\nROOT = os.path.realpath('.')\n"
        "class Paths:\n    HOME = os.path.realpath('~')\n"
        "    def real(self, p):\n        return os.path.realpath(p)\n"
        "real = lambda p: os.path.realpath(p)\n"
    )
    assert _realpath_calls(tree) == {"<module>": 3, "real": 1}


def test_a_nested_functions_realpath_is_counted_once():
    """Control: a call in a function defined inside another is the inner
    function's alone. RED WHEN the census walks the nested body for the
    outer function too."""
    tree = ast.parse(
        "import os\ndef outer(p):\n    def inner(q):\n        return os.path.realpath(q)\n"
        "    return inner(p), os.path.realpath(p)\n"
    )
    assert _realpath_calls(tree) == {"outer": 1, "inner": 1}


def test_every_resolve_call_is_caught_for_a_symlink_loop():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    bare = _resolve_calls(tree)
    calls = _loopfree_calls(tree)
    # Control: the census sees the calls it is about.
    assert len(calls) >= 9, calls
    assert bare == [], f"project_scope.py lines with a bare .resolve() (not loop-aware on 3.13): {bare}"
    uncalled = _loopfree_references(tree)
    assert uncalled == [], f"project_scope.py lines naming loopfree_resolve without calling it: {uncalled}"

    unguarded = sorted(set(calls) - _guarded_lines(tree))

    assert not unguarded, f"project_scope.py lines with an uncaught loopfree_resolve(): {unguarded}"


def test_the_census_flags_a_resolve_outside_a_runtime_error_handler():
    """The detector against known shapes: an OSError-only handler and no
    handler are flagged; a tuple naming RuntimeError is not."""
    tree = ast.parse(
        "try:\n    a.resolve()\nexcept (OSError, RuntimeError):\n    pass\n"
        "try:\n    b.resolve()\nexcept OSError:\n    pass\n"
        "c.resolve()\n"
    )

    assert sorted(set(_resolve_calls(tree)) - _guarded_lines(tree)) == [6, 9]


def test_the_census_sees_the_other_spellings_of_each_call():
    """Control: the unbound `Path.resolve(p)`, a `loopfree_resolve` reached
    through its module, and a realpath imported by name or through an
    aliased module are each found. RED WHEN a matcher reads only one
    spelling."""
    tree = ast.parse(
        "from pathlib import Path\nfrom os.path import realpath\nimport os.path as osp\n"
        "from shared import git_helpers\n"
        "def f(p):\n"
        "    Path.resolve(p)\n"
        "    git_helpers.loopfree_resolve(p)\n"
        "    return realpath(p), osp.realpath(p)\n"
    )
    assert _resolve_calls(tree) == [6]
    assert _loopfree_calls(tree) == [7]
    assert _realpath_calls(tree) == {"f": 2}


def test_the_census_counts_a_function_handed_over_uncalled():
    """Control: each of the three names passed as a value, not called, is
    found. RED WHEN a matcher counts calls only."""
    tree = ast.parse(
        "import os\nfrom pathlib import Path\n"
        "def f(paths):\n"
        "    a = list(map(os.path.realpath, paths))\n"
        "    b = sorted(paths, key=Path.resolve)\n"
        "    c = list(map(loopfree_resolve, paths))\n"
        "    return a, b, c, loopfree_resolve(paths[0])\n"
    )
    assert _resolve_calls(tree) == [5]
    assert _loopfree_references(tree) == [6]
    assert _loopfree_calls(tree) == [7]
    assert _realpath_calls(tree) == {"f": 1}
