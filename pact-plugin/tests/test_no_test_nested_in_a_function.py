"""
Location: pact-plugin/tests/test_no_test_nested_in_a_function.py
Summary: No test function or test class in the suite sits inside a function,
where pytest never collects it: a dropped class line turns every method
below it into a function nested in the test above, and the module still
runs green with those tests gone.
Used by: the test suite; no production code imports it.
"""

import ast
from pathlib import Path

TESTS = Path(__file__).resolve().parent


def _nested_tests(tree) -> list:
    """(line, name) of each `test_*` def or `Test*` class whose enclosing
    scopes include a function. A nested helper whose name only begins with
    "test" (`testable_migrate`) is not one of the suite's tests."""
    found = []

    def visit(node, in_function):
        for child in ast.iter_child_nodes(node):
            is_function = isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
            named = getattr(child, "name", "")
            is_test = (isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and named.startswith("test_")) or (
                isinstance(child, ast.ClassDef) and named.startswith("Test"))
            if in_function and is_test:
                found.append((child.lineno, named))
            visit(child, in_function or is_function)

    visit(tree, False)
    return found


def _test_modules():
    return sorted(path for path in TESTS.rglob("test_*.py") if "__pycache__" not in path.parts)


def test_no_test_is_nested_in_a_function():
    """RED WHEN a test function or test class anywhere in the suite sits
    inside a function body, where it is never collected."""
    modules = _test_modules()
    assert len(modules) > 300, len(modules)  # control: the suite's modules are read
    nested = {
        path.relative_to(TESTS).as_posix(): found
        for path in modules
        if (found := _nested_tests(ast.parse(path.read_text(encoding="utf-8"))))
    }
    assert nested == {}, nested


def test_the_scan_sees_a_test_nested_in_a_function():
    """Control: a method left behind by a dropped class line, a test class
    in a function and a test in a lambda's scope are found; a method of a
    class at module level and a nested helper are not."""
    source = (
        "def test_above():\n    assert True\n    def test_orphan(self):\n        pass\n\n"
        "def build():\n    class TestInside:\n        pass\n    return TestInside\n\n"
        "class TestKept:\n    def test_method(self):\n        def helper():\n            pass\n\n"
        "async def test_async():\n    async def test_inner():\n        pass\n"
    )
    assert _nested_tests(ast.parse(source)) == [(3, "test_orphan"), (7, "TestInside"), (17, "test_inner")]
