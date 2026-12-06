"""
Location: pact-plugin/tests/test_no_test_nested_in_a_function.py
Summary: No test the suite means to run is out of pytest's reach. Three
shapes lose one silently, and the module still runs green without it:
- a test function or test class inside a function (a dropped class line
  turns every method below it into a function nested in the test above);
- a test method in a class pytest does not collect: one whose name does not
  start with `Test` and that is no `unittest.TestCase` (a dropped class line
  under a helper class hands its methods to that class), or one pytest
  skips for its `__init__` or its `__test__ = False`, and a test class
  nested in such a class. A class a collected class of the same module
  inherits from is a mixin: its tests run there;
- a test defined twice in one scope, where the second hides the first, or
  hidden by a later assignment to its name. A scope's `if`, `try`, `with`,
  loop and `match` blocks are read as part of it; the two sides of an `if`,
  a `try` and its handlers, and the cases of a `match` are alternatives, so
  one name in two of them hides nothing. The lint legs select F401 and F821
  only, not F811, so nothing else sees it.

NOT COVERED: a base class is followed only inside its own module, by its
bare name. A mixin whose only collected subclass is in another module is
reported, a `TestCase` subclass reached through an imported base of another
name is not recognised, and an `__init__` or `__test__` inherited from an
imported base is not seen. A `python_classes` or `python_functions` setting
other than pytest's default is not read. Only files named `test_*.py` are
read: a test written in a `conftest.py` or a fixtures module is not seen
(by convention neither holds tests). A test name rebound by anything but a
`def`, a `class` or a plain assignment is not seen as hidden: an import of
that name, a `del`, a loop or `with` target, or a `global` assignment in a
function. An assignment whose value reads the name (`test_a = mark(test_a)`)
wraps the test and is not reported.
Used by: the test suite; no production code imports it.
"""

import ast
from pathlib import Path

TESTS = Path(__file__).resolve().parent


def _classes(tree) -> dict:
    """{name: class} for every class of the module, the first of a name."""
    found = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            found.setdefault(node.name, node)
    return found


def _ancestry(node, classes: dict) -> list:
    """The class and each base of it defined in the same module, nearest
    first, followed by bare name."""
    line, queue = [], [node]
    while queue:
        current = queue.pop(0)
        if current in line:
            continue
        line.append(current)
        queue.extend(
            classes[name] for name in (ast.unparse(base).rsplit(".", 1)[-1] for base in current.bases)
            if name in classes
        )
    return line


def _is_test_case(node, classes: dict) -> bool:
    """Whether the class, or a base of it in the module, names `TestCase`
    (`unittest.TestCase`) as a base."""
    return any(
        ast.unparse(base).rsplit(".", 1)[-1] == "TestCase"
        for ancestor in _ancestry(node, classes) for base in ancestor.bases
    )


def _skipped_by_pytest(node, classes: dict) -> bool:
    """Whether pytest passes the class over although its name fits: it or a
    base in the module sets `__test__ = False`, or it is no `TestCase` and
    defines `__init__`."""
    for ancestor in _ancestry(node, classes):
        for item in ancestor.body:
            if isinstance(item, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == "__test__" for target in item.targets
            ):
                return isinstance(item.value, ast.Constant) and item.value.value is False
    return not _is_test_case(node, classes) and any(
        isinstance(item, ast.FunctionDef) and item.name == "__init__"
        for ancestor in _ancestry(node, classes) for item in ancestor.body
    )


def _collected_class(node, classes: dict | None = None) -> bool:
    """Whether pytest collects the class: its name starts with `Test` or it
    is a `TestCase` (directly or through a base in the module), and pytest
    does not skip it (`_skipped_by_pytest`)."""
    classes = classes or {}
    return (node.name.startswith("Test") or _is_test_case(node, classes)) and not _skipped_by_pytest(node, classes)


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
    """(line, name) of each test method, and each test class, directly in a
    class pytest does not collect (`_collected_class`), outside any
    function. A class that a collected class of the module inherits from is
    left out: its methods run in the subclass."""
    found = []
    classes = _classes(tree)
    mixins = {
        id(ancestor) for node in classes.values() if _collected_class(node, classes)
        for ancestor in _ancestry(node, classes)[1:]
    }

    def visit(node):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                continue
            if isinstance(child, ast.ClassDef) and id(child) not in mixins and not _collected_class(child, classes):
                found.extend(
                    (item.lineno, f"{child.name}.{item.name}") for item in child.body
                    if (isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and _collected_name(item))
                    or (isinstance(item, ast.ClassDef) and _collected_class(item, classes))
                )
            visit(child)

    visit(tree)
    return found


def _alternatives(node) -> list:
    """The blocks of a compound statement, as lists of statements of which
    one runs: both sides of an `if`, a `try` (with its `else`) and each
    handler, each `match` case, and the one block of a `with` or a loop
    (with its `else`). Empty for any other statement. A `finally` block is
    not here: it always runs, after whichever of these did."""
    if isinstance(node, ast.If):
        return [node.body, node.orelse]
    if isinstance(node, (ast.Try, ast.TryStar)):
        return [node.body + node.orelse, *(handler.body for handler in node.handlers)]
    if isinstance(node, ast.Match):
        return [case.body for case in node.cases]
    if isinstance(node, (ast.With, ast.AsyncWith)):
        return [node.body]
    if isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
        return [node.body + node.orelse]
    return []


def _shadowed_tests(tree) -> list:
    """(line, name) of each test defined again in the same module or class
    body, or assigned to there, where the later binding hides it. The blocks
    of a compound statement belong to the body that holds it
    (`_alternatives`). A hidden test is listed once, however many later
    bindings hide it (one in a block and one after it, or one on each side
    of an `if`)."""
    found = []

    def scan(body, owner, seen):
        for node in body:
            blocks = _alternatives(node)
            if blocks:
                after = dict(seen)
                for block in blocks:
                    inside = dict(seen)
                    scan(block, owner, inside)
                    after.update(inside)
                seen.clear()
                seen.update(after)
                scan(getattr(node, "finalbody", []), owner, seen)
                continue
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                read = {name.id for name in ast.walk(node.value) if isinstance(name, ast.Name)}
                for target in targets:
                    if isinstance(target, ast.Name) and target.id in seen and target.id not in read:
                        found.append((seen.pop(target.id), f"{owner}{target.id}"))
                continue
            if isinstance(node, ast.ClassDef):
                scan(node.body, f"{owner}{node.name}.", {})
            # At module level pytest also collects a `test*` function that
            # takes no `self` (`def testfoo():`).
            module_test = not owner and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                and node.name.startswith("test")
            if _collected_name(node) or module_test:
                if node.name in seen:
                    found.append((seen[node.name], f"{owner}{node.name}"))
                seen[node.name] = node.lineno

    scan(tree.body, "", {})
    return sorted(set(found))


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


def test_the_scan_follows_bases_and_pytests_two_skip_rules():
    """Control: a mixin a collected class inherits and a `TestCase` reached
    through a base in the module are not reported; a `Test*` class pytest
    skips for its `__init__` or its `__test__ = False` is, and so is a mixin
    no collected class uses. A `TestCase` with an `__init__` is collected."""
    source = (
        "class _Shared:\n    def test_shared(self):\n        pass\n\n"
        "class TestUsesIt(_Shared):\n    pass\n\n"
        "class _Base(unittest.TestCase):\n    def test_in_base(self):\n        pass\n\n"
        "class Rows(_Base):\n    def test_rows(self):\n        pass\n\n"
        "class TestBuilt:\n    def __init__(self):\n        pass\n    def test_never_run(self):\n        pass\n\n"
        "class TestOff:\n    __test__ = False\n    def test_off(self):\n        pass\n\n"
        "class _Unused:\n    def test_unused(self):\n        pass\n\n"
        "class Case(unittest.TestCase):\n    def __init__(self, *a):\n        pass\n    def test_case(self):\n        pass\n\n"
        "class _OnlyAnOffClassUsesIt:\n    def test_lost_too(self):\n        pass\n\n"
        "class TestOffToo(_OnlyAnOffClassUsesIt):\n    __test__ = False\n"
    )
    assert _tests_in_helper_classes(ast.parse(source)) == [
        (19, "TestBuilt.test_never_run"), (24, "TestOff.test_off"), (28, "_Unused.test_unused"),
        (38, "_OnlyAnOffClassUsesIt.test_lost_too"),
    ]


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


def test_the_scan_sees_a_test_class_nested_in_a_helper_class():
    """Control: a `Test*` class directly in a class pytest does not collect
    is found, beside that class's own lost method; a `Test*` class nested in
    a collected class, which pytest does collect, is not."""
    source = (
        "class _Rig:\n    def test_lost(self):\n        pass\n"
        "    class TestInner:\n        def test_inner(self):\n            pass\n\n"
        "class TestOuter:\n    class TestNested:\n        def test_kept(self):\n            pass\n"
    )
    assert _tests_in_helper_classes(ast.parse(source)) == [(2, "_Rig.test_lost"), (4, "_Rig.TestInner")]


def test_the_scan_sees_a_test_hidden_under_a_block_or_by_an_assignment():
    """Control: a test defined twice in one block of an `if`, a `try`, a
    `with` or a loop, one defined before a block and again inside it, one
    defined in a block and again after it, one defined again in a `finally`,
    and one a later assignment rebinds are found at their hidden first line.
    One name on the two sides of an `if`, in a `try` and its handler, or
    rebound to a value that reads it, is not."""
    source = (
        "import sys\n"                                                        # 1
        "if sys.platform:\n    def test_a():\n        pass\n    def test_a():\n        pass\n"  # 2-6
        "try:\n    def test_b():\n        pass\n    def test_b():\n        pass\nexcept ImportError:\n    pass\n"  # 7-13
        "with open(__file__):\n    def test_c():\n        pass\n    def test_c():\n        pass\n"  # 14-18
        "def test_d():\n    pass\ntest_d = None\n"                             # 19-21
        "def test_e():\n    pass\nif sys.platform:\n    def test_e():\n        pass\n"  # 22-26
        "for _ in ():\n    def test_f():\n        pass\ndef test_f():\n    pass\n"  # 27-31
        "try:\n    def test_g():\n        pass\nfinally:\n    def test_g():\n        pass\n"  # 32-37
        "if sys.platform:\n    def test_h():\n        pass\nelse:\n    def test_h():\n        pass\n"  # 38-43
        "try:\n    def test_i():\n        pass\nexcept ImportError:\n    def test_i():\n        pass\n"  # 44-49
        "def test_j():\n    pass\ntest_j = mark(test_j)\n"                     # 50-52
        "class TestK:\n    def test_k(self):\n        pass\n    test_k = None\n"  # 53-56
    )
    assert _shadowed_tests(ast.parse(source)) == [
        (3, "test_a"), (8, "test_b"), (15, "test_c"), (19, "test_d"), (22, "test_e"),
        (28, "test_f"), (33, "test_g"), (54, "TestK.test_k"),
    ]


def test_a_test_hidden_by_several_later_bindings_is_listed_once():
    """A test rebound inside a block and defined again after the block, and
    one rebound on one side of an `if` and defined again on the other, are
    each one hidden test. RED WHEN each later binding adds its own row for
    the same test."""
    source = (
        "import sys\n"                                                        # 1
        "def test_a():\n    pass\n"                                           # 2-3
        "if sys.platform:\n    test_a = None\n"                               # 4-5
        "def test_a():\n    pass\n"                                           # 6-7
        "def test_b():\n    pass\n"                                           # 8-9
        "if sys.platform:\n    test_b = None\nelse:\n    def test_b():\n        pass\n"  # 10-14
    )
    assert _shadowed_tests(ast.parse(source)) == [(2, "test_a"), (8, "test_b")]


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
