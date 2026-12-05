"""
Location: pact-plugin/tests/test_backlog_loop_safe_census.py
Summary: backlog.py resolves every checkout, worktree, git dir and plan path
through a loop-safe resolver: shared.git_helpers.loopfree_resolve, which raises
on a symlink loop on every Python, or backlog_store._resolved, which hands a
looped path back unresolved (pinned in test_backlog_store_resolved_loop.py).
A bare Path.resolve returns a looped path on 3.13 and can let it pass a
containment or equality test. Several of those sites give the same
answer either way on today's inputs, so a revert would not show in behaviour:
this census reads the module's syntax tree instead.
Used by: the test suite; no production code imports it.
"""

import ast
import collections
from pathlib import Path

SOURCE = Path(__file__).resolve().parent.parent / "hooks" / "shared" / "backlog.py"

# The loop-safe resolves each function holds today: the checkout's root and a
# gone worktree's path (checkout_roots), the first listed worktree, the common
# dir and the root (_lists_first), a .git directory and the common dir it is
# compared with, then a gitfile's target and that common dir again
# (_names_common_dir), and a plan's base and target (_plan_resolves).
FLOORS = {"checkout_roots": 2, "_lists_first": 3, "_names_common_dir": 4, "_plan_resolves": 2}


def _calls(tree):
    """({function: loopfree_resolve calls in its own body}, [line of each
    .resolve() call not made on Path(__file__), and of each call named
    realpath, however imported, which returns a looped path as Path.resolve
    does on 3.13])."""
    loopfree = collections.Counter()

    def own_nodes(function):
        # The function's own body, not a def or lambda nested in it, so a
        # call there counts once, for the function it sits in.
        stack = list(ast.iter_child_nodes(function))
        while stack:
            node = stack.pop()
            yield node
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                stack.extend(ast.iter_child_nodes(node))

    for function in ast.walk(tree):
        if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            loopfree[function.name] += sum(
                isinstance(node, ast.Call) and getattr(node.func, "id", None) == "loopfree_resolve"
                for node in own_nodes(function)
            )
    def called_name(func):
        return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)

    # `realpath` by its called name, however it was imported or aliased
    # (`os.path.realpath`, `osp.realpath`, a bare `realpath`).
    bare = [
        node.lineno for node in ast.walk(tree)
        if isinstance(node, ast.Call) and (
            (isinstance(node.func, ast.Attribute) and node.func.attr == "resolve"
             and ast.unparse(node.func.value) != "Path(__file__)")
            or called_name(node.func) == "realpath"
        )
    ]
    return loopfree, bare


def test_every_backlog_resolve_is_loop_safe():
    """RED WHEN a named site goes back to a bare Path.resolve: its function
    falls below its floor and the bare call is listed."""
    loopfree, bare = _calls(ast.parse(SOURCE.read_text(encoding="utf-8")))
    assert {name: loopfree[name] for name in FLOORS if loopfree[name] < FLOORS[name]} == {}, dict(loopfree)
    assert bare == [], f"backlog.py lines with a bare .resolve() (not loop-safe on 3.13): {bare}"


# The path resolvers backlog.py may call by name, each loop-safe, and where
# that is pinned. A call to any other name of this shape is a resolver the
# census does not know, so it fails until it is judged and listed.
LOOP_SAFE_RESOLVERS = {
    "loopfree_resolve": "shared.git_helpers: raises on a symlink loop",
    "_resolved": "backlog_store: a looped path comes back as given (test_backlog_store_resolved_loop.py)",
}


def _resolver_calls(tree) -> dict:
    """{name: line} of each call to a function whose name reads as a path
    resolver (ends in `resolve` or `resolved`), called bare or as an
    attribute (`module.other_resolve(p)`), the `.resolve()` method aside
    (the census above reads it)."""
    found = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name):
            name = node.func.id
        elif isinstance(node.func, ast.Attribute) and node.func.attr != "resolve":
            name = node.func.attr
        else:
            continue
        if name.endswith(("resolve", "resolved")):
            found.setdefault(name, node.lineno)
    return found


def test_every_named_path_resolver_backlog_calls_is_loop_safe():
    """RED WHEN backlog.py calls a path resolver the table does not list, or
    takes `_resolved` from anywhere but backlog_store."""
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    calls = _resolver_calls(tree)
    assert "_resolved" in calls and "loopfree_resolve" in calls, calls  # control
    assert set(calls) <= set(LOOP_SAFE_RESOLVERS), {name: calls[name] for name in set(calls) - set(LOOP_SAFE_RESOLVERS)}
    sources = {
        alias.asname or alias.name: node.module
        for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) for alias in node.names
    }
    assert (sources.get("_resolved") or "").rsplit(".", 1)[-1] == "backlog_store", sources.get("_resolved")


def test_the_resolver_census_sees_an_unlisted_resolver():
    """Control: a call to a resolver the table does not list is found,
    called bare or through a module, and the `.resolve()` method is left to
    the other census. RED WHEN only a bare name is read."""
    source = "x = plain_resolve(p)\ny = _resolved(q)\nz = paths.other_resolve(r)\nw = Path(s).resolve()\n"
    assert _resolver_calls(ast.parse(source)) == {
        "plain_resolve": 1, "_resolved": 2, "other_resolve": 3,
    }


def test_the_census_sees_a_bare_resolve():
    """Control: a revert of one site is caught both ways, an os.path.realpath
    is caught too, a nested def's call is counted once, and the module's own
    location is not a site."""
    loopfree, bare = _calls(ast.parse(
        "import os\nfrom pathlib import Path\n"
        "HERE = Path(__file__).resolve()\n"
        "def checkout_roots(root):\n    return [str(Path(root).resolve()), loopfree_resolve(root)]\n"
        "def outer(p):\n    def inner(q):\n        return loopfree_resolve(q)\n    return os.path.realpath(p)\n"
    ))
    assert loopfree["checkout_roots"] == 1 and sorted(bare) == [5, 9], (loopfree, bare)
    # A call in a nested def counts for that def only.
    assert (loopfree["inner"], loopfree["outer"]) == (1, 0), loopfree


def test_the_census_sees_realpath_under_any_spelling():
    """Control: realpath imported by name or through an aliased module is
    caught as os.path.realpath is. RED WHEN the census matches only the
    dotted text."""
    _loopfree, bare = _calls(ast.parse(
        "from os.path import realpath\nimport os.path as osp\n"
        "def checkout_roots(root):\n    return [realpath(root), osp.realpath(root)]\n"
    ))
    assert bare == [4, 4], bare
