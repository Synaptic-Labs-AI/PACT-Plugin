"""
Location: pact-plugin/tests/test_backlog_loop_safe_census.py
Summary: backlog.py resolves every checkout, worktree, git dir and plan path
through shared.git_helpers.loopfree_resolve, which raises on a symlink loop on
every Python; a bare Path.resolve returns a looped path on 3.13 and can let it
pass a containment or equality test. Several of those sites give the same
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
# dir and the root (_lists_first), a .git directory, its common dir and a
# gitfile's target (_names_common_dir), and a plan's base and target
# (_plan_resolves).
FLOORS = {"checkout_roots": 2, "_lists_first": 3, "_names_common_dir": 4, "_plan_resolves": 2}


def _calls(tree):
    """({function: loopfree_resolve calls in its own body}, [line of each
    .resolve() call not made on Path(__file__), and of each os.path.realpath
    call, which returns a looped path as Path.resolve does on 3.13])."""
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
    bare = [
        node.lineno for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and (
            (node.func.attr == "resolve" and ast.unparse(node.func.value) != "Path(__file__)")
            or ast.unparse(node.func) in ("os.path.realpath", "path.realpath")
        )
    ]
    return loopfree, bare


def test_every_backlog_resolve_is_loop_safe():
    """RED WHEN a named site goes back to a bare Path.resolve: its function
    falls below its floor and the bare call is listed."""
    loopfree, bare = _calls(ast.parse(SOURCE.read_text(encoding="utf-8")))
    assert {name: loopfree[name] for name in FLOORS if loopfree[name] < FLOORS[name]} == {}, dict(loopfree)
    assert bare == [], f"backlog.py lines with a bare .resolve() (not loop-safe on 3.13): {bare}"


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
