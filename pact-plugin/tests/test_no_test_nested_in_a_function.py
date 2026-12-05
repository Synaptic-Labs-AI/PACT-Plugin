"""
Location: pact-plugin/tests/test_no_test_nested_in_a_function.py
Summary: No test the suite means to run is out of pytest's reach. Three
shapes lose one silently, and the module still runs green without it:
- a test function or test class inside a function (a dropped class line
  turns every method below it into a function nested in the test above);
- a test method in a class pytest does not collect: one whose name does not
  start with `Test` and that is no `unittest.TestCase` (a dropped class line
  under a helper class hands its methods to that class);
- a test defined twice in one scope, where the second hides the first. The
  lint legs select F401 and F821 only, not F811, so nothing else sees it.
Used by: the test suite; no production code imports it.
"""

import ast
from pathlib import Path

TESTS = Path(__file__).resolve().parent


def _collected_class(node) -> bool:
    """Whether pytest collects the class: its name starts with `Test`, or a
    base is spelled `TestCase` (`unittest.TestCase`), whatever its name."""
    return node.name.startswith("Test") or any(
        ast.unparse(base).rsplit(".", 1)[-1] == "TestCase" for base in node.bases
    )


def _collected_name(node) -> bool:
    """Whether pytest's default rules (`python_functions = test`,
    `python_classes = Test`) would collect `node` were it in reach: a def
    named `test_*`, or `test*` taking `self` (a method a dropped class line
    left behind), or a class pytest collects (`_collected_class`). A nested
    helper whose name only begins with "test" and takes no `self`
    (`testable_migrate`) is not one."""
    if isinstance(node, ast.ClassDef):
        return _collected_class(node)
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return False
    if node.name.startswith("test_"):
        return True
    first = node.args.posonlyargs[:1] or node.args.args[:1]
    return node.name.startswith("test") and [arg.arg for arg in first] == ["self"]


def _nested_tests(tree) -> list:
    """(line, name) of each test def or test class whose enclosing scopes
    include a function."""
    found = []

    def visit(node, in_function):
        for child in ast.iter_child_nodes(node):
            is_function = isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
            if in_function and _collected_name(child):
                found.append((child.lineno, child.name))
            visit(child, in_function or is_function)

    visit(tree, False)
    return found


def _tests_in_helper_classes(tree) -> list:
    """(line, name) of each test method in a class pytest does not collect
    (`_collected_class`), outside any function."""
    found = []

    def visit(node):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                continue
            if isinstance(child, ast.ClassDef) and not _collected_class(child):
                found.extend(
                    (method.lineno, f"{child.name}.{method.name}") for method in child.body
                    if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)) and _collected_name(method)
                )
            visit(child)

    visit(tree)
    return found


def _shadowed_tests(tree) -> list:
    """(line, name) of each test defined again in the same module or class
    body, where the later one hides it."""
    found = []

    def scan(body, owner):
        seen = {}
        for node in body:
            if isinstance(node, ast.ClassDef):
                scan(node.body, f"{owner}{node.name}.")
            # At module level pytest also collects a `test*` function that
            # takes no `self` (`def testfoo():`).
            module_test = not owner and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                and node.name.startswith("test")
            if _collected_name(node) or module_test:
                if node.name in seen:
                    found.append((seen[node.name], f"{owner}{node.name}"))
                seen[node.name] = node.lineno

    scan(tree.body, "")
    return found


def _unreached_tests(tree) -> dict:
    return {
        shape: rows for shape, rows in (
            ("nested in a function", _nested_tests(tree)),
            ("in a helper class", _tests_in_helper_classes(tree)),
            ("defined again in its scope", _shadowed_tests(tree)),
        ) if rows
    }


def _test_modules():
    return sorted(path for path in TESTS.rglob("test_*.py") if "__pycache__" not in path.parts)


def test_no_test_is_out_of_pytests_reach():
    """RED WHEN a test anywhere in the suite sits inside a function body, in
    a class pytest does not collect, or under a later definition of its own
    name."""
    modules = _test_modules()
    assert len(modules) > 300, len(modules)  # control: the suite's modules are read
    unreached = {
        path.relative_to(TESTS).as_posix(): found
        for path in modules
        if (found := _unreached_tests(ast.parse(path.read_text(encoding="utf-8"))))
    }
    assert unreached == {}, unreached


def test_the_scan_sees_a_test_nested_in_a_function():
    """Control: a method left behind by a dropped class line (`test_*` and a
    `test*` taking `self`), a test class in a function and a test in a nested
    async def are found; a method of a class at module level and nested
    helpers (one named `testable_*`) are not."""
    source = (
        "def test_above():\n    assert True\n    def test_orphan(self):\n        pass\n\n"
        "def build():\n    class TestInside:\n        pass\n    return TestInside\n\n"
        "class TestKept:\n    def test_method(self):\n        def helper():\n            pass\n\n"
        "async def test_async():\n    async def test_inner():\n        pass\n\n"
        "def test_last():\n    def testsuffix(self):\n        pass\n    def testable_helper():\n        pass\n"
    )
    assert _nested_tests(ast.parse(source)) == [
        (3, "test_orphan"), (7, "TestInside"), (17, "test_inner"), (21, "testsuffix"),
    ]


def test_the_scan_sees_a_test_in_a_helper_class():
    """Control: a test method under a class not named `Test*` is found, at
    module level and nested in another class; a `Test*` class's methods, a
    helper class's ordinary methods and the methods of a `TestCase` subclass
    of any name are not."""
    source = (
        "class _Rig:\n    def build(self):\n        pass\n    def test_lost(self):\n        pass\n\n"
        "class TestOuter:\n    def test_kept(self):\n        pass\n"
        "    class Helper:\n        def testcase(self):\n            pass\n"
        "class Store(unittest.TestCase):\n    def test_collected(self):\n        pass\n"
        "class Rows(TestCase):\n    def test_collected(self):\n        pass\n"
    )
    assert _tests_in_helper_classes(ast.parse(source)) == [(4, "_Rig.test_lost"), (11, "Helper.testcase")]


def test_the_scan_sees_a_test_defined_twice():
    """Control: a test redefined in the module and one redefined in a class
    are found at their hidden first line; one name in two classes is not."""
    source = (
        "def test_a():\n    pass\n\ndef test_a():\n    pass\n\n"
        "class TestOne:\n    def test_b(self):\n        pass\n    def test_b(self):\n        pass\n\n"
        "class TestTwo:\n    def test_b(self):\n        pass\n"
        "def testfoo():\n    pass\n\ndef testfoo():\n    pass\n"
    )
    assert _shadowed_tests(ast.parse(source)) == [(1, "test_a"), (8, "TestOne.test_b"), (16, "testfoo")]


def test_the_guard_runs_every_scan():
    """Control for `_unreached_tests`, the composite the guard runs: one
    source holding each shape gives all three, each with its row. RED WHEN
    a scan is dropped from the composite, or its rows are filed under
    another shape."""
    source = (
        "def test_above():\n    def test_orphan(self):\n        pass\n\n"
        "class _Rig:\n    def test_lost(self):\n        pass\n\n"
        "def test_a():\n    pass\n\ndef test_a():\n    pass\n"
    )
    assert _unreached_tests(ast.parse(source)) == {
        "nested in a function": [(2, "test_orphan")],
        "in a helper class": [(6, "_Rig.test_lost")],
        "defined again in its scope": [(9, "test_a")],
    }
