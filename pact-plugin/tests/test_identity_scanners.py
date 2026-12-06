"""The identity-caller census's scanners, checked on their own inputs.

Location: pact-plugin/tests/test_identity_scanners.py

test_identity_rung_parity.py reads the memory scripts with the scanners in
tests/fixtures/code_readers.py and its own census readers. The tests here
check those scanners against small sources and the compiler's grammar, so a
scanner failure is told apart from a rung-parity failure.
"""

from __future__ import annotations

import ast
import re
import sys

import pytest

# A truth test of NotImplemented warns now and raises from Python 3.14, so a
# profile function that reads a return value it has not checked fails here.
pytestmark = pytest.mark.filterwarnings(
    "error:NotImplemented should not be used in a boolean context:DeprecationWarning"
)

from fixtures.code_readers import (
    _CalleeReader,
    _DOTTED_FORMS,
    _IDENTIFIER_FORMS,
    _SCOPES,
    _SCOPE_WRAPPERS,
    _TYPE_PARAM_OWNERS,
    _TYPE_PARAM_SPELLINGS,
    _binding_probes,
    _code_objects,
    _implicit_bindings,
    _resolver_walk,
    _stored_names,
    call_result_callees,
    chooser_elements,
    dynamic_access_forms,
    dynamic_reaches,
    module_string_constants,
    name_values,
    named_anchor_strings,
    unread_bindings,
)
# The parity module is imported here under its bare name, as other test
# modules of this suite import one another, so pytest holds a second copy
# of it. Only its pure readers are taken (source text in, a value out): no
# fixture, and no state the two copies could disagree about.
from test_identity_rung_parity import (
    IDENTITY_FUNCTIONS,
    _bindings,
    _census_function_files,
    _identity_call_forms,
    _identity_caller_files,
    _is_refusal,
    _own_code,
    _return_kind,
)

# These read CPython's compiler error text. KNOWN LIMIT: a Python release
# that rewords those errors fails the grammar probes below with no change
# here; the patterns are then updated to the new wording.
_CONVERSION_MISSING = re.compile(r'required field "(\w+)" missing from (\w+)')
_CONVERSION_SORT = re.compile(r"expected some sort of (\w+)")
_CONVERSION_IDENTIFIER = "AST identifier must be of type str"


@pytest.mark.parametrize("source, flagged", [
    ("def make():\n    return print\n\nINNER = {'a': make()}\nTABLE = {**INNER}\n\ndef f():\n    TABLE['a']()\n",
     True),
    ("def make():\n    return print\n\nINNER = {'a': make()}\nTABLE = {**INNER}\n\ndef f():\n    TABLE.get('a')()\n",
     True),
    ("def plain():\n    return 1\n\nTABLE = {**{'a': plain}}\n\ndef f():\n    TABLE['a']()\n", False),
], ids=["an item of a spread mapping", "a get of a spread mapping", "control: a spread of functions"])
def test_a_spread_mapping_s_elements_are_read(tmp_path, source, flagged):
    """`{**other}` holds `other`'s elements, so a call result stored in
    `other` and called through the spreading table is a call-result callee,
    by subscript or by `.get`. RED WHEN the spread mapping is read as an
    element itself rather than for its elements."""
    path = tmp_path / "m.py"
    path.write_text(source, encoding="utf-8")
    assert bool(call_result_callees([path])) is flagged


def _modules(tmp_path, modules):
    for stem, source in modules.items():
        (tmp_path / f"{stem}.py").write_text(source, encoding="utf-8")
    return sorted(tmp_path.glob("*.py"))


def test_a_call_result_re_exported_through_a_module_is_read(tmp_path):
    """A module-level call result imported through a module that only
    re-exports it is a call-result callee where it is called. RED WHEN
    imports are followed one step only."""
    paths = _modules(tmp_path, {
        "origin": "def make():\n    return print\n\nRESULT = make()\n",
        "middle": "from origin import RESULT\n",
        "user": "from middle import RESULT\n\ndef f():\n    RESULT()\n",
    })
    assert [site[:2] for site in call_result_callees(paths)] == [("user.py", 4)]


def test_a_parameter_a_caller_in_another_file_fills_is_read(tmp_path):
    """A parameter filled only by a caller in another file is not one the
    reader can list, so it is read as possibly a call result (fail closed),
    as it is when the caller is in the same file."""
    paths = _modules(tmp_path, {
        "callee": "def call(fn):\n    return fn()\n",
        "caller": "from callee import call\n\ndef make():\n    return print\n\ncall(make())\n",
    })
    assert [site[:2] for site in call_result_callees(paths)] == [("callee.py", 2)]


@pytest.mark.parametrize("caller, reached", [
    ('from helper import look\n\nprefix, suffix = "se", "p"\nlook(prefix + suffix)\n', True),
    ('import helper\n\nhelper.look("se" + "p")\n', True),
    ('from helper import look\n\nkept = look\n', True),
    ('from helper import look\n\nlook("linesep")\n', False),
], ids=["a computed name", "a computed name through the module", "the function is passed on",
        "control: a constant name"])
def test_a_parameter_is_read_from_the_calls_of_every_scanned_file(tmp_path, caller, reached):
    """A helper's parameter is read from the calls in each scanned file that
    imports the helper, not only its own file's. The helper's own file calls
    it with a constant, so read alone its dynamic access reaches nothing; a
    second file that passes a computed name, or does more with the helper
    than call it, makes the access one that can reach the anchor. RED WHEN
    one constant call in the helper's own file makes the parameter fully
    known. Control: a second file passing another constant adds no reach."""
    paths = _modules(tmp_path, {
        "helper": 'import os\n\n\ndef look(name):\n    return getattr(os, name)\n\n\nSEP = look("pathsep")\n',
        "caller": caller,
    })
    reaches = lambda files: dynamic_reaches(files, dynamic_access_forms(files), lambda kind, value: value == "sep")
    assert reaches([tmp_path / "helper.py"]) == []
    assert [site[:2] for site in reaches(paths)] == ([("helper.py", 5)] if reached else [])


class TestEveryIdentityCallerIsCovered:
    def test_the_callee_reader_reads_every_binding_in_the_identity_scope(self):
        """The ban on a callee another call returned
        (`test_no_identity_scope_call_has_a_call_result_as_its_callee` in
        test_identity_rung_parity.py) is only as wide as its reader: every
        name the compiled identity-scope modules bind is read by some
        binding form."""
        assert unread_bindings(_identity_caller_files()) == []

    @pytest.mark.parametrize("source, held", [
        ("operator.methodcaller('a', n)(x)\n", True),
        ("get = operator.methodcaller('a', n)\nget(x)\n", True),
        ("def f():\n    get = operator.methodcaller('a', n)\n    return get(x)\n", True),
        ("table = {'k': operator.methodcaller('a', n)}\ntable['k'](x)\n", True),
        ("table = {'k': operator.methodcaller('a', n)}\nhandler = table.get('k')\nhandler(x)\n", True),
        ("class Holder:\n    get = operator.methodcaller('a', n)\nHolder.get(x)\n", True),
        ("holder.get = operator.methodcaller('a', n)\nholder.get(x)\n", True),
        ("def use(fn):\n    return fn(x)\nuse(operator.methodcaller('a', n))\n", True),
        ("def use(fn):\n    return fn(x)\n", True),
        ("rows[0](x)\n", True),
        ("(lambda fn: fn(x))(g)\n", True),
        ("get = cached or operator.methodcaller('a', n)\nget(x)\n", True),
        ("def a():\n    pass\ntable = {'a': a}\nhandler = table.get(k)\nhandler(x)\n", False),
        ("def a():\n    pass\ntable = {'a': a}\ntable['a'](x)\n", False),
        ("def a():\n    pass\na()\n", False),
        ("import os\nos.getcwd()\n", False),
        ("obj.method(x)\n", False),
        ("class K:\n    def m(self):\n        return self(1)\n", False),
        ("def use(fn):\n    return fn(x)\ndef a():\n    pass\nuse(a)\n", False),
        ("def wrap(method):\n    def inner(*a):\n        return method(*a)\n    return inner\n@wrap\ndef a():\n    pass\n",
         False),
        ("def wrap(method):\n    def inner(*a):\n        return method(*a)\n    return inner\nwrap(operator.methodcaller('a', n))\n",
         True),
        ("for get in [operator.methodcaller('a', n)]:\n    get(x)\n", True),
        ("async def f(rows):\n    async for get in rows:\n        get(x)\nf([operator.methodcaller('a', n)])\n", True),
        ("with operator.methodcaller('a', n) as get:\n    get(x)\n", True),
        ("[get(x) for get in [operator.methodcaller('a', n)]]\n", True),
        ("list(get(x) for get in [operator.methodcaller('a', n)])\n", True),
        ("{k: get(x) for k, get in [(1, operator.methodcaller('a', n))]}\n", True),
        ("{get(x) for get in (operator.methodcaller('a', n),)}\n", True),
        ("get, other = operator.methodcaller('a', n), None\nget(x)\n", True),
        ('get, other = make()\nget(x)\n', True),
        ("def make():\n    return operator.methodcaller('a', n), None\nget, other = make()\nget(x)\n", True),
        ("def make():\n    yield operator.methodcaller('a', n)\nfor get in make():\n    get(x)\n", True),
        ("*rest, get = [None, operator.methodcaller('a', n)]\nget(x)\n", True),
        ("first, *more = [None, operator.methodcaller('a', n)]\nmore[0](x)\n", True),
        ("a, (get, b) = 1, (operator.methodcaller('a', n), 2)\nget(x)\n", True),
        ("get: object = operator.methodcaller('a', n)\nget(x)\n", True),
        ("(get := operator.methodcaller('a', n))(x)\n", True),
        ("if (get := operator.methodcaller('a', n)):\n    get(x)\n", True),
        ("[get := operator.methodcaller('a', n) for _ in (1,)]\nget(x)\n", True),
        ("rows = []\nrows += [operator.methodcaller('a', n)]\nrows[0](x)\n", True),
        ("def deco(f):\n    return operator.methodcaller('a', n)\n@deco\ndef get():\n    pass\nget(x)\n", True),
        ("def deco(c):\n    return operator.methodcaller('a', n)\n@deco\nclass Get:\n    pass\nGet(x)\n", True),
        ("@lambda f: operator.methodcaller('a', n)\ndef get():\n    pass\nget(x)\n", True),
        ("def make():\n    def deco(f):\n        return operator.methodcaller('a', n)\n    return deco\n@make()\ndef get():\n    pass\nget(x)\n", True),
        ("match operator.methodcaller('a', n):\n    case get:\n        get(x)\n", True),
        ("match [operator.methodcaller('a', n)]:\n    case [get]:\n        get(x)\n", True),
        ("match {'k': operator.methodcaller('a', n)}:\n    case {'k': get}:\n        get(x)\n", True),
        ("match {'k': operator.methodcaller('a', n)}:\n    case {**rest}:\n        rest['k'](x)\n", True),
        ("match [operator.methodcaller('a', n)]:\n    case [*rest]:\n        rest[0](x)\n", True),
        ("match operator.methodcaller('a', n):\n    case object() as get:\n        get(x)\n", True),
        ("def use(fn=operator.methodcaller('a', n)):\n    return fn(x)\nuse()\n", True),
        ("def a():\n    pass\ndef use(fn=operator.methodcaller('a', n)):\n    return fn(x)\nuse(a)\n", True),
        ("def use(fn):\n    return fn(x)\nuse(*[operator.methodcaller('a', n)])\n", True),
        ("def use(fn):\n    return fn(x)\nuse(**{'fn': operator.methodcaller('a', n)})\n", True),
        ("def a():\n    pass\ndef use(fn):\n    return fn(x)\nuse(a)\nlist(map(use, [operator.methodcaller('a', n)]))\n", True),
        ("def f():\n    global get\n    get = operator.methodcaller('a', n)\nf()\nget(x)\n", True),
        ("def f():\n    get = None\n    def g():\n        nonlocal get\n        get = operator.methodcaller('a', n)\n    g()\n    return get(x)\n", True),
        ("class Holder:\n    get = operator.methodcaller('a', n)\nHolder().get(x)\n", True),
        ("class Base:\n    get = operator.methodcaller('a', n)\nclass Child(Base):\n    pass\nChild.get(x)\n", True),
        ("class Base:\n    def run(self):\n        return self.get(x)\nclass Child(Base):\n    get = operator.methodcaller('a', n)\n", True),
        ("class K:\n    get = staticmethod(dict.get)\nd = {}\nd.get('k')\nK.get(d, 'k')\n", False),
        ('class K:\n    make = classmethod(lambda cls: cls)\nK.make()\n', False),
        ('def a():\n    pass\nfor fn in [a]:\n    fn(x)\n', False),
        ('def a():\n    pass\nfn, other = a, None\nfn(x)\n', False),
        ("def a():\n    pass\nfn, other = a, operator.methodcaller('a', n)\nfn(x)\n", False),
        ('def a():\n    pass\ndef make():\n    return a, None\nfn, _ = make()\nfn(x)\n', False),
        ('with open(p) as handle:\n    handle.read()\n', False),
        ('import functools\n@functools.lru_cache\ndef a():\n    pass\na()\n', False),
        ('def a():\n    pass\nmatch a:\n    case fn:\n        fn(x)\n', False),
        ('try:\n    pass\nexcept Exception as err:\n    err.with_traceback(None)\n', False),
        ('def a():\n    pass\ndef use(fn=a):\n    return fn(x)\nuse()\n', False),
        ('def a():\n    pass\n[fn(x) for fn in (a,)]\n', False),
        ('rows = []\nrows += [len]\nrows[0](x)\n', False),
        ("import functools\nfunctools.partial(int, base=2)('10')\n", False),
        ("from functools import partial\npartial(int, base=2)('10')\n", False),
        ("import functools\nfunctools.partial(operator.methodcaller('a', n))(x)\n", True),
        ("from functools import partial\nget = partial(operator.methodcaller('a', n))\nget(x)\n", True),
        ("def partial(f):\n    return operator.methodcaller('a', n)\npartial(int)(x)\n", True),
        ("import functools\nfunctools.partial()(x)\n", True),
        # a container filled after its literal holds what the filling put in
        ("rows = []\nrows.append(operator.methodcaller('a', n))\nrows[0](x)\n", True),
        ("rows = []\nrows.append(operator.methodcaller('a', n))\nfor get in rows:\n    get(x)\n", True),
        ("rows = []\nrows.extend([operator.methodcaller('a', n)])\nrows[0](x)\n", True),
        ("rows = []\nrows.insert(0, operator.methodcaller('a', n))\nrows[0](x)\n", True),
        ("table = {}\ntable['k'] = operator.methodcaller('a', n)\ntable['k'](x)\n", True),
        ("table = {}\ntable['k'] = operator.methodcaller('a', n)\nhandler = table.get('k')\nhandler(x)\n", True),
        ("table = {}\ntable.update(k=operator.methodcaller('a', n))\ntable['k'](x)\n", True),
        ("table = {}\ntable.setdefault('k', operator.methodcaller('a', n))\ntable['k'](x)\n", True),
        ("table = {}\ntable |= {'k': operator.methodcaller('a', n)}\ntable['k'](x)\n", True),
        ("table = {}\ndef register():\n    table['k'] = operator.methodcaller('a', n)\ntable['k'](x)\n", True),
        ("def fill(t):\n    t['k'] = operator.methodcaller('a', n)\ntable = {}\nfill(table)\ntable['k'](x)\n", True),
        ("class H:\n    rows = []\nH.rows.append(operator.methodcaller('a', n))\nH.rows[0](x)\n", True),
        ("def a():\n    pass\nrows = []\nrows.append(a)\nrows[0](x)\n", True),
        # a nested fill: the item read is changed, so the container is too
        ("def f():\n    pass\nTABLE = {'k': [f]}\nTABLE['k'].append(operator.methodcaller('a', n))\nTABLE['k'][1](x)\n", True),
        ("def f():\n    pass\nTABLE = {'k': [f]}\nTABLE['k'][0] = operator.methodcaller('a', n)\nTABLE['k'][0](x)\n", True),
        ("def f():\n    pass\nTABLE = {'k': [f]}\nTABLE['k'].count(f)\nTABLE['k'][0](x)\n", True),
        ("def f():\n    pass\nTABLE = {'k': [f]}\nif TABLE['k']:\n    TABLE['k'][0](x)\n", False),
        # read in place only: the literal is what it holds
        ("def a():\n    pass\nrows = [a]\nif rows and len(rows) > 0:\n    rows[0](x)\n", False),
        ("def a():\n    pass\nrows = [a]\nfor fn in rows:\n    fn(x)\n", False),
        ("def a():\n    pass\ntable = {'k': a}\nif 'k' in table:\n    table.get('k')(x)\n", False),
    ])
    def test_a_callee_is_followed_to_where_it_comes_from(self, tmp_path, source, held):
        path = tmp_path / "scope.py"
        path.write_text(source, encoding="utf-8")
        assert bool(call_result_callees([path])) is held, call_result_callees([path])

    @pytest.mark.parametrize("use, held", [
        ("from scope import get\nget(x)\n", True),
        ("from scope import get as fetch\nfetch(x)\n", True),
        ("import scope\nscope.get(x)\n", True),
        ("import scope as other\nother.get(x)\n", True),
        ("from scope import plain\nplain(x)\n", False),
    ])
    def test_a_callee_imported_from_another_file_in_scope_is_followed(self, tmp_path, use, held):
        (tmp_path / "scope.py").write_text(
            "get = operator.methodcaller('a', n)\ndef plain():\n    pass\n", encoding="utf-8"
        )
        (tmp_path / "use.py").write_text(use, encoding="utf-8")
        found = call_result_callees([tmp_path / "scope.py", tmp_path / "use.py"])
        assert any(name == "use.py" for name, _line, _source in found) is held, found

    @pytest.mark.parametrize("source, held", [
        ("def f():\n    n = 'O_A'\n    return getattr(os, n)\n", ['O_A']),
        ("def f():\n    for n in ('O_A', 'O_B'):\n        getattr(os, n)\n", ['O_A', 'O_B']),
        ("N = 'O_A'\ndef f():\n    return getattr(os, N)\n", ['O_A']),
        ("def f(n):\n    return getattr(os, n)\nf('O_A')\n", ['O_A']),
        ("def f(n='O_A'):\n    return getattr(os, n)\nf()\n", ['O_A']),
        ("def f():\n    n, m = 'O_A', 0\n    return getattr(os, n)\n", ['O_A']),
        ("def f():\n    n = 'O_A'\n    n += 'X'\n    return getattr(os, n)\n", None),
        ("def f(c):\n    n = 'O_A'\n    with c as n:\n        return getattr(os, n)\n", None),
        ("def f(c):\n    n = 'O_A'\n    if (n := c()):\n        return getattr(os, n)\n", None),
        ("def f(c):\n    n = 'O_A'\n    n: str = c()\n    return getattr(os, n)\n", None),
        ("def f(c):\n    n = 'O_A'\n    n, m = c()\n    return getattr(os, n)\n", None),
        ("def f(c):\n    n = 'O_A'\n    for (n, m), k in c():\n        return getattr(os, n)\n", None),
        ("def f(c):\n    n = 'O_A'\n    try:\n        pass\n    except Exception as n:\n        return getattr(os, n)\n", None),
        ("def f(c):\n    n = 'O_A'\n    import os as n\n    return getattr(os, n)\n", None),
        ("def f(c):\n    n = 'O_A'\n    match c:\n        case [n]:\n            return getattr(os, n)\n", None),
        ("def f(c):\n    global n\n    n = 'O_A'\n    return getattr(os, n)\ndef g(c):\n    global n\n    n = c()\n", None),
        ("def f(c):\n    n = 'O_A'\n    return [getattr(os, n) for n in c()]\n", None),
        ("def f(c):\n    n = 'O_A'\n    def n():\n        pass\n    return getattr(os, n)\n", None),
        ('def f(n):\n    return getattr(os, n)\n', None),
        ("def f(n='O_A'):\n    return getattr(os, n)\nf(g())\n", None),
        ("NAMES = ['O_A']\ndef f():\n    for n in NAMES:\n        getattr(os, n)\n", ['O_A']),
        ("def f():\n    n: str\n    n = 'O_A'\n    return getattr(os, n)\n", ['O_A']),
        ("def f(c):\n    n: str\n    n = c()\n    return getattr(os, n)\n", None),
        ("NAMES = ['O_A']\nNAMES.append(g())\ndef f():\n    for n in NAMES:\n        getattr(os, n)\n", None),
        ("NAMES = ['O_A']\ndef add():\n    NAMES[0] = g()\ndef f():\n    for n in NAMES:\n        getattr(os, n)\n", None),
    ])
    def test_a_name_handed_to_a_lookup_is_read_from_every_binding(self, source, held):
        """A name is read as the strings it holds only when every binding of
        it, by any binding form, holds a known string; any other binding
        makes it unreadable, which the dynamic-access ban reds."""
        tree = ast.parse(source)
        call = next(n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "getattr")
        found = name_values(call.args[1], tree)
        assert (sorted(found) if found is not None else None) == held

    @pytest.mark.parametrize("source, table", [
        ("A = 'a'\n", {"A": "a"}),
        ("A: Final = 'a'\n", {"A": "a"}),
        ("A = 'a'\nA = 'a'\n", {"A": "a"}),
        ("A = B = 'a'\n", {"A": "a", "B": "a"}),
        ("A = 'a'\nA = 'b'\n", {}),
        ("A = 'a'\nA += 'b'\n", {}),
        ("A = 'a'\ndef f():\n    global A\n    A = g()\n", {}),
        ("A = 'a'\nfor A in ('a',):\n    pass\n", {}),
        ("A = 'a'\nfrom m import A\n", {}),
        ("A = 'a'\nA, B = g()\n", {}),
        ("A = 'a'\ndef f():\n    A = g()\n", {"A": "a"}),
        ("A: str\nA = 'a'\n", {"A": "a"}),
        ("A: str\n", {}),
        ("A: str\nA = g()\n", {}),
    ])
    def test_a_module_string_constant_is_read_from_every_binding(self, source, table):
        """A module name is a string constant only when every module-level
        binding of it, by any binding form, assigns that one string; a
        function's own local of the same name is not one of them."""
        assert module_string_constants(ast.parse(source)) == table

    @pytest.mark.parametrize("arm, texts, resolved", [
        ("def arm():\n    return 'a', None\n", {"a"}, True),
        ("A = 'a'\ndef arm():\n    return A, None\n", {"a"}, True),
        ("def arm():\n    r = 'a'\n    return r, None\n", {"a"}, True),
        ("A = 'a'\nB = 'b'\ndef arm(c):\n    if c:\n        return A, None\n    return B, None\n", {"a", "b"}, True),
        ("A = 'a'\nA = g()\ndef arm():\n    return A, None\n", set(), False),
        ("def arm():\n    return UNBOUND, None\n", set(), False),
        ("A = None\ndef arm():\n    return A, None\n", set(), False),
        ("def arm():\n    return str('a'), None\n", set(), False),
    ])
    def test_a_chosen_reason_is_read_from_every_binding(self, arm, texts, resolved):
        """`chooser_elements` reads a reason the chooser returns as a string
        or as a name each of whose bindings holds one; any other form is
        unresolved."""
        tree = ast.parse(arm + "def g2():\n    x = arm(1)\n    use(x[0])\n")
        node = next(n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "use").args[0]
        found, unresolved = chooser_elements(tree, node)
        assert found == texts and (not unresolved) is resolved, (found, unresolved)

    def test_the_reader_reads_every_binding_the_compiler_makes(self):
        """The population is the compiler's: every name a code object of each
        binding probe (`_binding_probes`: every binding form of the grammar,
        PEP 695 type parameters included, in every scope) stores is read by
        some form. Control: the forms of each table are compiled."""
        probes = _binding_probes()
        assert len(probes) > 100, len(probes)
        sources = {ast.unparse(tree) for tree, _code in probes}
        assert {"def f[X]():\n    pass", "type A[*X] = int", "def w():\n    import X"} <= sources, sources
        unread = [
            (ast.unparse(tree), sorted(_CalleeReader(tree, code).unread)) for tree, code in probes
            if _CalleeReader(tree, code).unread
        ]
        assert unread == [], unread

    def test_the_binding_probes_cover_the_grammar(self):
        """The probe tables are the grammar's: each type parameter kind the
        compiler defines, each node class that owns type parameters, and each
        statement that opens a scope of its own (`_SCOPES`)."""
        classes = _compiler_classes()
        assert set(_TYPE_PARAM_SPELLINGS) == {name for name, c in classes.items() if issubclass(c, ast.type_param)
                                              and c is not ast.type_param}
        assert set(_TYPE_PARAM_OWNERS) == {name for name, c in classes.items() if "type_params" in c._fields}
        assert set(_SCOPE_WRAPPERS) - {"Module"} == {
            name for name, c in classes.items() if issubclass(c, ast.stmt) and c in _SCOPES
        }
        refused = []
        _binding_probes(refused)
        # the one form the compiler refuses: a `nonlocal` with no binding to name
        assert len(refused) == len(_SCOPE_WRAPPERS) and all("nonlocal X" in s for s in refused), refused

    @pytest.mark.parametrize("source", [
        "def first[T](items: list[T]) -> T:\n    return items[0]\nfirst([1])\n",
        "def f[**P](g):\n    return g\nf(len)\n",
        "def f[*Ts](g):\n    return g\nf(len)\n",
        "def f[T: (int, str)](x: T) -> T:\n    return x\nf(1)\n",
        "class Box[T]:\n    def __init__(self, v: T):\n        self.v = v\nBox(1)\n",
        "class K:\n    def m[T](self, v: T) -> T:\n        return v\nK().m(1)\n",
        "type Pair[T] = tuple[T, T]\n",
        "import functools\n@functools.cache\ndef f[T](x: T) -> T:\n    return x\nf(1)\n",
        "def outer():\n    def inner[T](x: T) -> T:\n        return x\n    return inner(1)\nouter()\n",
    ])
    def test_a_generic_definition_is_read(self, tmp_path, source):
        """An honest generic def, class, method or type alias (PEP 695, on the
        3.12 floor) binds nothing the reader leaves unread, and no call in it
        is a hit."""
        path = tmp_path / "scope.py"
        path.write_text(source, encoding="utf-8")
        assert unread_bindings([path]) == [] and call_result_callees([path]) == []

    def test_a_binding_no_form_reads_is_unread_and_fails_closed(self):
        """Each name a binding probe binds, with what the reader read for it
        taken away, is reported unread, and a call through it is a hit."""
        checked = 0
        for tree, code in _binding_probes():
            names = {
                name for compiled in _code_objects(code) for name in _stored_names(compiled)
            } - _implicit_bindings()
            for name in sorted(names):

                class Unread(_CalleeReader):
                    def _collect(self):
                        super()._collect()
                        for key in [key for key in self.sources if key[1] == name]:
                            del self.sources[key]

                assert name in {n for _scope, n in Unread(tree, code).unread}, (name, ast.unparse(tree))
                checked += 1
        assert checked > 100, checked
        reader = _CalleeReader(ast.parse("get = len\nget(x)\n"), compile("get = len\nget(x)\n", "<t>", "exec"))
        assert not reader.may_be(ast.Name("get"), None)
        reader.unread.add((None, "get"))
        assert reader.may_be(ast.Name("get"), None)

    @pytest.mark.parametrize("source, named", [
        ("VALUE = 'detect_id_for_root'\n", True),
        ("VALUE = 'scripts.project_identity.detect_id_for_root'\n", True),
        ("VALUE = 'project_identity:detect_id_for_root'\n", True),
        ("VALUE = '{0.detect_id_for_root!r}'\n", False),
        ("VALUE = b'detect_id_for_root'\n", False),
        ("VALUE = ' detect_id_for_root '\n", True),
        ("def f():\n    'detect_id_for_root'\n", True),
        ("VALUE = f'{x}.detect_id_for_root'\n", True),
        ("VALUE = 'calls detect_id_for_root on the asked root'\n", False),
        ("VALUE = 'detect_id_for_roots'\n", False),
        ("VALUE = '_detect_id_for_root'\n", False),
        ("VALUE = '.detect_id_for_root'\n", True),
        ("VALUE = 'detect_id_for_root:'\n", True),
        ("VALUE = 'detect_id_for_root: the asked root'\n", False),
        ("def f():\n    '''Args:\n        detect_id_for_root: the asked root.\n    '''\n", False),
        ("VALUE = 'scripts.project_identity.detect_id_for_root is read here'\n", False),
        ("VALUE = 'Wraps project_identity.detect_id_for_root'\n", False),
        ("VALUE = 'see project_identity:detect_id_for_root'\n", False),
        ("VALUE = 'project_identity.detect_id_for_root'\n", True),
        ("VALUE = '..scripts.detect_id_for_root'\n", True),
    ])
    def test_a_string_names_an_anchor_only_as_a_whole_part(self, tmp_path, source, named):
        """A string a resolver takes as a name walking to the anchor names
        it; text no resolver takes as a name (prose around it, a longer name,
        a format field, bytes) does not."""
        path = tmp_path / "scope.py"
        path.write_text(source, encoding="utf-8")
        found = named_anchor_strings([path], IDENTITY_FUNCTIONS.__contains__)
        assert bool(found) is named, found

    def test_the_resolvers_are_run_and_import_nothing(self):
        """The accepted names are the resolvers' own: each part of a name
        `pkgutil.resolve_name` or `importlib.import_module` takes is walked,
        and the stand-in importer imports nothing and is put back."""
        import importlib

        real = importlib._bootstrap._find_and_load
        assert _resolver_walk("no_such_module_here.inner:attr.leaf") >= {
            "no_such_module_here", "inner", "attr", "leaf",
        }
        assert "no_such_module_here" not in sys.modules
        assert importlib._bootstrap._find_and_load is real
        dotted = [name for name in list(sys.modules) if all(part.isidentifier() for part in name.split("."))]
        assert len(dotted) > 50
        for name in dotted:
            assert set(name.split(".")) <= _resolver_walk(name), name
        assert _resolver_walk("two words") == set()
        assert _resolver_walk("calls os.O_NOFOLLOW") == set()
        assert _resolver_walk(b"bytes.name") == set()

    def test_the_stand_in_importer_answers_only_the_walking_thread(self, monkeypatch):
        """While a walk has its stand-in importer in place, an import made on
        another thread gets the real module, and the walk's lock is held.
        RED WHEN the other thread is handed a stand-in object, or two walks
        could swap the importer at once."""
        import pkgutil
        import threading
        import types

        import fixtures.code_readers as readers

        real_resolve = pkgutil.resolve_name
        seen = {}

        def resolve_while_another_thread_imports(name):
            if name == "walked.name":
                def other_thread():
                    sys.modules.pop("colorsys", None)
                    import colorsys

                    seen["module"] = colorsys

                worker = threading.Thread(target=other_thread)
                worker.start()
                worker.join(timeout=30)
                seen["locked"] = readers._RESOLVER_WALK_LOCK.locked()
            return real_resolve(name)

        monkeypatch.setattr(pkgutil, "resolve_name", resolve_while_another_thread_imports)
        assert {"walked", "name"} <= _resolver_walk("walked.name")  # control: the walk ran its resolvers
        assert isinstance(seen["module"], types.ModuleType) and hasattr(seen["module"], "rgb_to_hsv"), seen
        assert seen["locked"] is True
        assert not readers._RESOLVER_WALK_LOCK.locked()


def _compiler_classes() -> dict:
    """Every node class the compiler's own module (`_ast`) defines."""
    import _ast

    return {
        name: node for name, node in vars(_ast).items()
        if isinstance(node, type) and issubclass(node, ast.AST) and node is not ast.AST
    }


def _grammar_type(node_class) -> str:
    """The grammar type a node of `node_class` fills: its base class, or
    the class itself when it is a product type."""
    base = node_class.__bases__[0]
    return base.__name__ if base is not ast.AST else node_class.__name__


def _probe_module(*statements):
    return ast.Module(body=list(statements), type_ignores=[])


def _probe_name():
    return ast.Name(id="x", ctx=ast.Load())


def _probe_arguments(**lists):
    fields = {field: [] for field in ("posonlyargs", "args", "kwonlyargs", "kw_defaults", "defaults")}
    fields.update(lists)
    return ast.arguments(**fields)


# Where a node of each grammar type sits so that compile() converts it. A
# grammar type with no entry here leaves its fields unread, which fails the
# arm below.
_PROBE_PLACES = {
    "mod": lambda n: (n, {"Module": "exec", "Expression": "eval", "Interactive": "single",
                          "FunctionType": "func_type"}[type(n).__name__]),
    "expr": lambda n: (ast.Expression(body=n), "eval"),
    "stmt": lambda n: (_probe_module(n), "exec"),
    "expr_context": lambda n: (ast.Expression(body=ast.Name(id="x", ctx=n)), "eval"),
    "boolop": lambda n: (ast.Expression(body=ast.BoolOp(op=n, values=[_probe_name(), _probe_name()])), "eval"),
    "operator": lambda n: (ast.Expression(body=ast.BinOp(left=_probe_name(), op=n, right=_probe_name())), "eval"),
    "unaryop": lambda n: (ast.Expression(body=ast.UnaryOp(op=n, operand=_probe_name())), "eval"),
    "cmpop": lambda n: (
        ast.Expression(body=ast.Compare(left=_probe_name(), ops=[n], comparators=[_probe_name()])), "eval"
    ),
    "comprehension": lambda n: (ast.Expression(body=ast.ListComp(elt=_probe_name(), generators=[n])), "eval"),
    "excepthandler": lambda n: (
        _probe_module(ast.Try(body=[ast.Pass()], handlers=[n], orelse=[], finalbody=[])), "exec"
    ),
    "arguments": lambda n: (ast.Expression(body=ast.Lambda(args=n, body=_probe_name())), "eval"),
    "arg": lambda n: (ast.Expression(body=ast.Lambda(args=_probe_arguments(args=[n]), body=_probe_name())), "eval"),
    "keyword": lambda n: (ast.Expression(body=ast.Call(func=_probe_name(), args=[], keywords=[n])), "eval"),
    "alias": lambda n: (_probe_module(ast.Import(names=[n])), "exec"),
    "withitem": lambda n: (_probe_module(ast.With(items=[n], body=[ast.Pass()])), "exec"),
    "match_case": lambda n: (_probe_module(ast.Match(subject=_probe_name(), cases=[n])), "exec"),
    "pattern": lambda n: (
        _probe_module(ast.Match(subject=_probe_name(), cases=[ast.match_case(pattern=n, body=[ast.Pass()])])),
        "exec",
    ),
    "type_ignore": lambda n: (ast.Module(body=[], type_ignores=[n]), "exec"),
    "type_param": lambda n: (
        _probe_module(ast.TypeAlias(name=ast.Name(id="x", ctx=ast.Store()), type_params=[n], value=_probe_name())),
        "exec",
    ),
}


def _conversion_error(node_class, node):
    """The compiler's TypeError text converting `node` in its place, or None
    once it converts (a later check refusing the tree counts as converted).
    A grammar type with no place never converts."""
    place = _PROBE_PLACES.get(_grammar_type(node_class))
    if place is None:
        return f"no place for {_grammar_type(node_class)}"
    tree, mode = place(node)
    try:
        compile(ast.fix_missing_locations(tree), "<probe>", mode)
    except TypeError as error:
        return str(error)
    except (ValueError, SyntaxError):
        return None
    return None


def _probe_build(node_class, found, reached, depth=0):
    """A `node_class` node whose every field converts, built field by field
    in the order the compiler converts them. Handing each field an int first
    makes the compiler name the field's type; each field it names as an
    identifier goes in `found`, and each field it reached in `reached`.
    KNOWN LIMIT: it reads the compiler's error wording, so a Python release
    that rewords it fails this probe with no change in the scanned code."""
    if depth > 5:
        return None
    # Every field is passed (a call missing a required field is deprecated
    # from Python 3.13), then removed: the probe needs each field unset until
    # it hands that field a value.
    fields = list(node_class._fields)
    node = node_class(**dict.fromkeys(fields))
    for field in fields:
        delattr(node, field)
    classes = _compiler_classes()
    for index, field in enumerate(fields):
        later = set(fields[index + 1:])

        def converts_past(error):
            missing = _CONVERSION_MISSING.search(error or "")
            return error is None or bool(
                missing and missing.group(2) == node_class.__name__ and missing.group(1) in later
            )

        def trial(value):
            setattr(node, field, value)
            return _conversion_error(node_class, node)

        error = trial(1)
        missing = _CONVERSION_MISSING.search(error or "")
        if not (missing and missing.group(1) in fields[:index]):
            reached.add((node_class.__name__, field))
        if error and _CONVERSION_IDENTIFIER in error:
            found.add((node_class.__name__, field))
        if converts_past(error):
            continue
        as_list = bool(error and "must be a list" in error)
        if as_list:
            error = trial([1])
            if error and _CONVERSION_IDENTIFIER in error:
                found.add((node_class.__name__, field))
            if converts_past(error):
                continue
        value = None
        if error and "must be of type str" in error:
            value = "x"
        else:
            sort = _CONVERSION_SORT.search(error or "")
            missing = _CONVERSION_MISSING.search(error or "")
            kind = sort.group(1) if sort else missing.group(2) if missing else None
            if kind in classes and kind != node_class.__name__:
                base = classes[kind]
                choices = [c for c in classes.values() if c is not base and issubclass(c, base)] or [base]
                for choice in sorted(choices, key=lambda c: (len(c._fields), c.__name__)):
                    value = _probe_build(choice, found, set(), depth + 1)
                    if value is not None:
                        break
        if value is None or not converts_past(trial([value] if as_list else value)):
            return None
    return node


def _grammar_classes() -> dict:
    """{name: class} for every concrete node class the compiler defines. An
    abstract base (`expr`, `stmt`) has compiler subclasses; a concrete
    class's subclasses that only `ast` keeps (3.12's deprecated `Num` and
    `Str` under `Constant`) do not make it one."""
    classes = _compiler_classes()
    return {
        name: node_class for name, node_class in classes.items()
        if not any(classes.get(sub.__name__) is sub for sub in node_class.__subclasses__())
    }


def test_the_grammar_walk_keeps_a_class_with_deprecated_subclasses():
    """Control for `_grammar_classes`: `Constant` is walked whatever `ast`
    keeps under it, and an abstract base is not."""
    walked = _grammar_classes()
    assert "Constant" in walked and "Name" in walked, sorted(walked)
    assert "expr" not in walked and "stmt" not in walked, sorted(walked)


def _grammar_identifier_fields() -> tuple:
    """(identifier fields, fields the compiler was never made to convert):
    every (node class, field) of Python's grammar that holds an identifier,
    as the compiler itself answers when handed an int in that field. A form
    the grammar gains is a form the arms below must cover; a field the probe
    cannot reach is listed, never assumed not to be an identifier."""
    found, reached, every = set(), set(), set()
    for name, node_class in _grammar_classes().items():
        every |= {(name, field) for field in node_class._fields}
        if node_class._fields and _grammar_type(node_class) in _PROBE_PLACES:
            _probe_build(node_class, found, reached)
    return found, every - reached


# A Name in each context the grammar names (`expr_context`): stored and
# deleted names bind, a loaded one does not.
_NAME_CONTEXT_FORMS = {"Store": ("X = 1", 1), "Del": ("del X", 1), "Load": ("print(X)", 0)}


class TestEveryBindingFormOfADetailIsCounted:
    """`_bindings` counts every place the grammar lets a name be bound, and
    a detail constant bound anywhere a second time is not admitted as a
    refusal's detail. The forms are the grammar's own identifier fields."""

    def test_every_identifier_field_of_the_grammar_has_a_form(self):
        fields, unread = _grammar_identifier_fields()
        assert unread == set(), sorted(unread)  # every field of the grammar was converted
        assert ("Name", "id") in fields and ("alias", "asname") in fields  # control
        assert fields == set(_IDENTIFIER_FORMS) | {("alias", "asname")}, (
            fields ^ (set(_IDENTIFIER_FORMS) | {("alias", "asname")})
        )

    def test_every_expression_context_has_a_form(self):
        """The contexts are the ones the compiler accepts: each subclass of
        `ast.expr_context` the compiler's own module (`_ast`) defines, which
        `compile` takes on a Name in a load, store or delete position. The
        others (`ast` keeps deprecated ones in Python) it refuses in every
        position, so a context the compiler gains or drops changes this
        set."""
        import _ast

        def positions(context):
            name = ast.Name(id="x", ctx=context())
            trees = {
                "load": (ast.Expression(body=name), "eval"),
                "store": (ast.Module(body=[ast.Assign(targets=[name], value=ast.Constant(1))], type_ignores=[]), "exec"),
                "del": (ast.Module(body=[ast.Delete(targets=[name])], type_ignores=[]), "exec"),
            }
            accepted = set()
            for position, (tree, mode) in trees.items():
                try:
                    compile(ast.fix_missing_locations(tree), "<context>", mode)
                except (TypeError, ValueError, SyntaxError):
                    continue
                accepted.add(position)
            return accepted

        subclasses = ast.expr_context.__subclasses__()
        compiled = {c.__name__ for c in subclasses if vars(_ast).get(c.__name__) is c}
        assert "Store" in compiled, compiled  # control
        refused = {c.__name__: positions(c) for c in subclasses if c.__name__ not in compiled}
        assert all(not accepted for accepted in refused.values()), refused
        unplaced = {c.__name__ for c in subclasses if c.__name__ in compiled and not positions(c)}
        assert unplaced == set(), unplaced
        assert compiled == set(_NAME_CONTEXT_FORMS), compiled

    @pytest.mark.parametrize(
        "source",
        [*_IDENTIFIER_FORMS.values(), "import y as X", *_DOTTED_FORMS],
    )
    def test_each_form_counts_once(self, source):
        assert _bindings(ast.parse(source), "X") == 1, source

    def test_a_star_import_counts_for_every_name(self):
        """`from m import *` may bind any name, so it adds one to each
        count. RED WHEN a name bound once and then covered by a star import
        counts 1."""
        assert _bindings(ast.parse("X = 'a'\nfrom m import *\n"), "X") == 2
        assert _bindings(ast.parse("from m import *\n"), "X") == 1
        assert _bindings(ast.parse("X = 'a'\ny = 2 * 3\n"), "X") == 1  # control: a product is no star import

    @pytest.mark.parametrize("context", sorted(_NAME_CONTEXT_FORMS))
    def test_a_name_counts_in_a_binding_context_only(self, context):
        source, count = _NAME_CONTEXT_FORMS[context]
        assert _bindings(ast.parse(source), "X") == count, source

    @pytest.mark.parametrize(
        "source",
        [*_IDENTIFIER_FORMS.values(), "import y as X", *_DOTTED_FORMS, "del X"],
    )
    def test_a_detail_bound_again_is_not_a_refusal_detail(self, source):
        """A module whose refusal returns `X`, bound once as a string and
        again by `source`, has no refusal; bound once only, it has one."""
        once = 'X = "detail"\n\ndef refusal() -> Optional[str]:\n    return X\n'
        for module, expected in ((once, True), (once + "\n" + source + "\n", False)):
            tree = ast.parse(module)
            defined = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
            assert _is_refusal(defined["refusal"], defined, frozenset(), tree) is expected, module


@pytest.mark.parametrize("annotation, returned, kind", [
    ("Optional[str]", "return FOREIGN_GIT_DIR_DETAIL", "refusal"),  # control: a named detail
    ("str | None", "return FOREIGN_GIT_DIR_DETAIL", "refusal"),
    ("None | str", "return FOREIGN_GIT_DIR_DETAIL", "refusal"),
    ("Optional[str]", 'return "a detail"', None),
    ("Optional[str]", 'return f"a detail about {root}"', None),
    ("str | None", 'return "a detail"', None),
    ("Optional[str]", 'return FOREIGN_GIT_DIR_DETAIL if root else "a detail"', None),
    # THE STATED LIMIT of `_return_kind`: a detail that reaches its return
    # through a local name or a call is not told from an id or a path.
    ("Optional[str]", 'detail = "a detail"\n    return detail', "not a predicate"),
    ("Optional[str]", 'return "a detail about {}".format(root)', "not a predicate"),
])
def test_a_refusal_whose_detail_is_written_in_place_is_not_read_as_no_predicate(
    annotation, returned, kind
):
    """A check that answers None or a detail is a refusal in either spelling
    of its annotation; when its detail is a literal or an f-string written
    in place, the layout walk cannot name the detail and reports the
    function (kind None, with why). RED WHEN such a check is read as "not a
    predicate", so a new layout check of that shape needs no layout."""
    source = f"def check(root) -> {annotation}:\n    if root is None:\n        return None\n    {returned}\n"
    function = ast.parse(source).body[0]
    found, why = _return_kind(function, {"check": function})
    assert found == kind, (source, why)
    if kind is None:
        assert "written in place" in why, why


@pytest.mark.parametrize("form, body", [
    ("an alias of an alias", "def f():\n    a = main_repo_root\n    b = a\n    return b()\n"),
    ("a class attribute", "class C:\n    root = main_repo_root\n\n\ndef f():\n    return C.root()\n"),
    ("a global set in another function",
     "def bind():\n    global g\n    g = main_repo_root\n\n\ndef f():\n    return g()\n"),
    ("a plain alias", "def f():\n    r = main_repo_root\n    return r()\n"),
    ("a partial", "import functools\n\n\ndef f():\n    return functools.partial(main_repo_root)()\n"),
])
def test_an_identity_function_read_other_than_as_a_call_target_is_unresolved(tmp_path, form, body):
    """The census cannot list a call made through a name, a class attribute
    or a global an identity function was stored in, so the storing read
    itself is listed unresolved and fails the census arm. RED WHEN a read
    assigned to a plain name is followed instead, which reads one step and
    misses the next."""
    module = tmp_path / "m.py"
    module.write_text("from scripts.memory_api import main_repo_root\n\n\n" + body, encoding="utf-8")
    sites, unresolved = _identity_call_forms([module])
    assert len(unresolved) == 1 and "main_repo_root" in unresolved[0], (form, unresolved)
    assert sites == set(), (form, sites)
    # control: the direct call is a site and nothing is unresolved
    module.write_text(
        "from scripts.memory_api import main_repo_root\n\n\ndef f():\n    return main_repo_root()\n",
        encoding="utf-8",
    )
    sites, unresolved = _identity_call_forms([module])
    assert len(sites) == 1 and unresolved == []


def test_a_tracer_takes_a_same_named_function_elsewhere_for_no_census_function():
    """The tracers match a frame by its function's name and the file that
    defines it. RED WHEN the name alone is matched, so a helper of the same
    name in another file marks a predicate fired or a call site executed."""
    from scripts import memory_api

    def main_repo_root():
        return None

    owners = _census_function_files({"_is_git_directory"})
    assert main_repo_root.__code__.co_name in IDENTITY_FUNCTIONS  # control: the name alone would match
    assert not _own_code(main_repo_root.__code__, owners)
    assert _own_code(memory_api.main_repo_root.__code__, owners)
    assert set(owners) >= IDENTITY_FUNCTIONS | {"_root_guard", "_is_git_directory"}, sorted(owners)


def test_the_identity_call_census_lists_each_call_and_every_other_read(tmp_path):
    """A name an identity function is assigned to and an attribute it is
    stored on are each listed unresolved, and a call through that name is no
    site; two calls on one line are two sites."""
    module = tmp_path / "m.py"
    module.write_text(
        "from scripts.memory_api import main_repo_root\n\n\n"
        "def outer():\n    r = main_repo_root\n\n    def inner():\n        return r()\n    return inner\n\n\n"
        "class Holder:\n    def __init__(self):\n        self.f = main_repo_root\n\n\n"
        "def twice():\n    return main_repo_root(), main_repo_root()\n",
        encoding="utf-8",
    )
    sites, unresolved = _identity_call_forms([module])
    assert sorted((function, line) for _file, function, _callee, line, _end, _column in sites) == [
        ("twice", 18), ("twice", 18),
    ], sites
    assert [entry.split(": ", 1)[0] for entry in unresolved] == ["m.py:5", "m.py:14"], unresolved


def test_the_code_readers_not_covered_forms_are_named_and_missed(tmp_path):
    """Each form `code_readers.NOT_COVERED` lists is named in its module
    docstring and still missed by its reader. RED WHEN a reader starts to
    follow one (remove it from the list and the docstring), or a listed form
    loses its sentence."""
    from fixtures import code_readers
    from fixtures.code_readers import NOT_COVERED, call_result_callees, source_text_pins

    doc = " ".join(code_readers.__doc__.split())
    for phrase in ("(await g())(x)", "(a + b)(x)", "with open(<a .py file>) as fh"):
        assert phrase in doc, phrase
    for form, outer in (("an awaited callee", "(await g())(x)"), ("a binary operation's result called", "(a + b)(x)")):
        assert outer in NOT_COVERED[form], form  # the sample is the form named
        path = tmp_path / "scope.py"
        path.write_text(NOT_COVERED[form], encoding="utf-8")
        calls = [call for _file, _line, call in call_result_callees([path])]
        assert outer not in calls, (form, calls)
    assert source_text_pins(NOT_COVERED["a with-open handle's text"]) == {}


def test_the_reader_cache_keeps_a_bounded_number_of_trees():
    """`code_readers._reader_for` builds one reader per tree and holds the
    last `_READERS_KEPT` trees. RED WHEN every tree ever read is held, or
    the same tree is read twice."""
    from fixtures import code_readers

    first = ast.parse("def f():\n    return 1\n")
    reader = code_readers._reader_for(first)
    assert code_readers._reader_for(first) is reader  # control: built once
    for _ in range(code_readers._READERS_KEPT + 5):
        code_readers._reader_for(ast.parse("def f():\n    return 1\n"))
    assert len(code_readers._READERS) == code_readers._READERS_KEPT
    assert id(first) not in code_readers._READERS  # the oldest went first


# The exact-text pins this module keeps: a function here that reads Python
# source or a docstring and looks a literal up in it must be listed with why
# a behaviour check cannot stand in for it.
_KEPT_TEXT_PINS = {
    "_CONVERSION_MISSING": (
        "Python 3.12's ast records no field types, so the grammar's identifier fields are read from the "
        "compiler's own conversion errors; changed wording empties the result, which fails "
        "`test_every_identifier_field_of_the_grammar_has_a_form` (its `Name.id` control) instead of passing"
    ),
    "_CONVERSION_SORT": "the same compiler wording, read for the class a field expects",
    "_CONVERSION_IDENTIFIER": "the same compiler wording, read for a field that holds an identifier",
    "test_the_code_readers_not_covered_forms_are_named_and_missed": (
        "a reader's blind spot is known only from its module docstring; each named form is also run and "
        "seen to be missed, and the sentence is tied to that run"
    ),
}

def test_each_kept_text_pin_names_a_pin_here():
    """Every function here that pins Python source or docstring text is in
    `_KEPT_TEXT_PINS` with a reason, and every function listed there still
    pins it."""
    from fixtures.code_readers import kept_pin_mismatch

    assert kept_pin_mismatch(sys.modules[__name__], _KEPT_TEXT_PINS) == {"unlisted": [], "stale": []}
