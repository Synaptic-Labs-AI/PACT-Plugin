"""Guard: no child launch in ``pact-plugin/tests/`` may carry raw
``sys.executable``.

Location: pact-plugin/tests/test_absolute_interpreter_launches.py

A process started through a relative PATH entry spells ``sys.executable``
relative to its start directory. Any child launched by that spelling from a
different directory cannot find the interpreter, whether the difference comes
from an explicit ``cwd`` or from a fixture that chdir'd before the launch.
The raw spelling includes its one-level import aliases: ``import sys as s``
(``s.executable``) and ``from sys import executable [as E]`` (a bare
``executable``/``E``), and it reaches a Name bound in the same file to
``sys.executable`` or to one of those aliases. Raw-reference detection follows
same-file bindings for up to two hops, so ``abspath(PY)``, ``dirname(PY)``,
``#!{PY}`` and ``executable=PY`` are in the class wherever they appear.
``tests/helpers.py`` exports ``CHILD_PYTHON``, the absolute path captured at
import; in-scope launches must use it, or ``helpers.CHILD_PYTHON`` while the
file binds ``helpers`` with a module import and does not shadow it.

THE GUARD'S POPULATION AND LIMITS: the scan reads every ``*.py`` under
``pact-plugin/tests/`` plus the test modules the fast lane discovers elsewhere,
and only statically visible launches in the nine shapes below; shapes outside
its model -- a raw reference passed as a scalar positional or keyword argument
to an imported helper, a launch assembled at runtime, a dynamically built
argv -- are enumerated under DOCUMENTED BLIND SPOTS.

THE GUARD REFUSES NINE SHAPES:

  direct      a launch whose program is raw ``sys.executable`` or a one-level
              import alias of it, including the constant-string dynamic reads
              (``getattr(sys, 'executable')``, ``sys.__dict__['executable']``,
              ``vars(sys)['executable']``, ``__import__('sys').executable``;
              a same-file bound Name is ``alias`` below)
  alias       the same, reached through one level of same-file name
              resolution (``PY = sys.executable``; ``cmd = [sys.executable,
              ...]``). A raw-valued binding is refused AT THE BINDING even
              when the defining file never launches it, because another file
              can import the name. A binding read in the launch's PROGRAM
              position is reported at the launch instead, so the two do not
              double-count; a name used only in a non-program argument
              (``cwd=``, ``env=``, another keyword) does not suppress the
              definition-site finding. Among the keyword arguments only
              ``env=`` has a launch-side category (an interpreter in the
              mapping, or a child ``PATH`` entry); written shebang text has
              its own. ``cwd=`` and unmodeled keywords get only the
              definition-site finding. The program read resolves in the
              innermost enclosing scope that binds the name, so a shadowed
              same-spelling binding stays its own definition-site finding
  executable  the program is the ``executable=`` keyword and carries a raw
              interpreter reference (``subprocess`` runs the keyword in place
              of argv[0], so this is the same launch; precedent:
              tests/child_pytest_census.py:488-497)
  shebang     a written f-string, string concatenation, ``%`` substitution,
              or ``str.format`` call whose text begins ``#!`` and
              interpolates a raw interpreter reference; the kernel resolves a
              relative shebang interpreter from the exec'ing process's cwd (a
              plain string constant carries the token as data, not as an
              expression, and is not flagged)
  env         a launch whose ``env=`` mapping carries a raw interpreter
              reference, or ``os.path.dirname(<raw reference>)`` as a child
              PATH entry (a grandchild then resolves that spelling against its
              own cwd). The mapping is read from a dict literal, a name bound
              to one, subscript writes, and
              ``.update({...})``/``|=``/``.setdefault(key, value)`` merges;
              mutation-only scopes are walked outward until a rebinding
  delegation  a raw interpreter reference in a list/tuple argument passed to
              a call that is neither a recognized launch nor an accepted path
              consumer (``backlog._run_capture([sys.executable, ...])``)
  class       a class-body assignment whose value carries a raw interpreter
   attribute  reference; the assignment alone is refused, read or not
  match       a match whose subject carries a raw interpreter reference and
   capture    whose cases bind names (``match sys.executable: case PY:``)
  relative    one of the NAMED program-position derivations this bullet
              lists, which strip absoluteness from an accepted absolute
              constant: ``os.path.basename(<accepted>)``
              or ``os.path.relpath(<accepted>)``, or an f-string, ``%``
              substitution or string concatenation carrying such a constant.
              A derivation outside that list is not judged, even when it
              strips the absolute prefix; the blind-spot inventory below
              names measured examples.
              The structural proof does not evaluate string composition, so
              that group is refused even when its literal prefix happens to
              be absolute. A ``+`` chain with ANY List/Tuple operand is list
              assembly: only the leftmost NON-EMPTY container's first element
              (or the leftmost non-empty position's Name bindings) supplies
              argv[0], so ``[CHILD_PYTHON] + argv`` and
              ``argv + [CHILD_PYTHON]`` stay accepted while a leading empty
              literal is skipped and the next container is judged. A chain
              with NO container operand is string concatenation, and every
              operand is scanned for an accepted form, wherever it sits. An
              ``IfExp`` in program position is judged arm by arm in program
              position: a List/Tuple arm by its first element, an empty
              literal arm as supplying nothing (the other arm is then the
              only supplier), and a bare arm as written; either non-empty arm
              carrying a relative derivation refuses it.
              ``Path(<accepted>).name`` and
              ``Path(<accepted>).stem`` (``Path`` or ``pathlib.Path``) keep
              one component and are refused; ``.parent`` keeps the whole
              prefix and is not. An ``os.path`` call is recognized when it is
              rooted at a bare ``os`` name, a literal ``__import__('os')``
              call, a name imported from ``os.path`` (``from os.path import
              <fn> [as <name>]``), or a module alias (``import os.path as
              <name>``); the import marks are formed once per file.
              ``os.path.split(<accepted>)[i]``
              keeps the absolute directory at index 0 and is the basename
              elsewhere.
              ``<accepted>.split('/', m)[i]`` is clean only at ``m == 0``
              (the whole string); otherwise every literal index is relative,
              since index 0 is ''. ``<accepted>.rsplit('/', m)[i]`` is clean
              at ``m == 0``; at ``m >= 1`` index 0 is the absolute prefix and
              other indices are the tail; an absent or negative ``m`` is
              unlimited, so index 0 is '' and every literal index is
              relative. A literal ``maxsplit=`` keyword replaces the
              positional value; a non-literal keyword is unmodelled and
              keeps the fail-closed unlimited path. The scan reads the direct
              program
              through two same-file Name bindings (``program = ...``,
              ``argv = [program, ...]``), a Name unpacked from a same-file
              call's returned tuple, a pytest-fixture parameter's same-file
              fixture returns, the leftmost Name of a ``+`` chain after any
              leading empty literal, an index-0 container mutation, the
              first element an EMPTY container receives from
              ``append``/``extend``/``+=``, and a call-site argument for a
              helper that launches it. A bare Name counts as an accepted
              absolute form when EVERY same-file binding of it is an accepted
              form (zero bindings or any non-accepted binding does not), so
              ``real = CHILD_PYTHON`` then ``os.path.basename(real)`` is
              refused too. An
              ``os.path.join`` is relative when no component is provably
              absolute and one component carries a relative derivation
              (``os.pardir``, ``'..'``, or basename/relpath of an accepted
              form); a ``/``-prefixed literal, an accepted form or a dirname
              of one is a provably absolute component. A launch whose
              relative program IS the measurement carries the marker
              ``# guard-allow-relative-program`` on one of its lines; the
              marker sanctions only this category for that call, never a raw
              reference, and the complete sanctioned inventory is pinned by
              test.

ACCEPTED ABSOLUTE FORMS: ``CHILD_PYTHON`` by bare name only while the file
establishes it -- an allow-listed ``from helpers import CHILD_PYTHON``, or
every same-file assignment of that name is a provably accepted absolute form
(the real ``<scan_root>/helpers.py`` is exempt from THIS allow-list rule
because it defines the constant; a same-named file elsewhere is not, and the
definition-site raw-binding scan below still applies to that file, with its
two capture statements carrying the statement marker) -- ``helpers.CHILD_PYTHON``
only while the file binds ``helpers`` by module import and binds it in no
other way, and ``os.path.dirname(<accepted absolute form>)``.
``os.path.abspath(<raw sys.executable>)`` is refused: it absolutizes at call
time, so a launch after a chdir resolves against the wrong directory. A form
accepted as absolute is not a licence to DERIVE a relative spelling from it
(``os.path.basename``/``os.path.relpath``); that is the ``relative`` category.

A launch is a call to ``run``/``Popen``/``call``/``check_call``/
``check_output`` bound by ``import subprocess [as X]`` or ``from subprocess
import <name> [as local]``, an ``asyncio.create_subprocess_exec``/
``create_subprocess_shell`` call bound the same way by ``import asyncio [as
X]`` or a from-import, or an ``os`` ``exec*``/``spawn*``/``posix_spawn*``
call (through ``import os [as X]``, ``import os.path`` or ``from os import
<name> [as local]``), whose program argument is ``exec*`` first, ``spawn*``
second and ``posix_spawn*`` first. For a subprocess launch the program is ``executable=``
when present, else the first positional argument or ``args=``; a list/tuple's
first element is argv[0]. ``create_subprocess_exec`` takes its program at
positional 0 or ``program=`` and treats every later positional argument as
one argv word, each scanned as its own target; ``create_subprocess_shell``
takes one command string at positional 0 or ``cmd=``, judged as an
expression in the program position: a literal command is
clean, a raw reference is refused, and a bare accepted absolute form is
accepted (a composed command obeys the ``relative`` rule below). A literal ``**{...}`` keyword spread with constant string keys
is read as the same launch keywords; a non-literal spread is not. Raw-reference
detection follows same-file bindings for up to two hops, in the program,
``executable=``, env and shebang positions alike. ``from sys import *`` binds
the name ``executable`` (the one sys attribute modelled as an interpreter
spelling).

DOCUMENTED BLIND SPOTS (accepted, not closed):
  - an argv assembled by a function outside the same-file return resolution
    described below (a method, a lambda, another module's function), or
    through a rebound alias (one level only). A program container mutated by a
    subscript assignment, ``+=`` with a list/tuple literal, or
    ``.insert``/``.append``/``.extend``/``.remove`` before the call's source
    position IS inspected; mutations through another local, an
    attribute-held container, a nested function, or after the call are not
  - name resolution is conservative: every assignment to a resolved name in
    the enclosing scope chain is inspected, so a raw binding in any branch is
    a violation even when another branch binds the name to CHILD_PYTHON, the
    walker also descends into class bodies, so a class-body assignment can
    reach the same over-approximation, and a parameter named CHILD_PYTHON in
    ANY function disables the bare-name allow-list for the WHOLE file (the
    binding-form scan treats that parameter as a non-assignment binding of
    the name). The definition-site dedupe suppresses only the innermost
    enclosing binding of a program name, so an outer same-spelling raw
    definition stays refused even while shadowed. This is deliberate: a
    false positive costs one conversion, a false negative costs the class
  - three or more name hops and dict-held program aliases are not resolved.
    Tuple-unpacking from a same-file call's returned list/tuple is resolved
    by BOTH checks (the raw walk and the relative check); tuple-unpacking
    from a Name, an attribute, another call's result or a non-call expression
    remains unresolved
  - a program or literal argv element that is a Call to a same-file
    FunctionDef has that function's own-scope ``return`` expressions
    inspected, plus one local binding of a returned name; bare names inside
    them resolve in the HELPER's scope. A call with arguments binds the
    helper's parameters to the call-site expressions, and a parameter
    substituted into the PROGRAM position is judged in the CALLER's scope.
    Methods, lambdas, other-module functions, a return of a global name, an
    attribute-held local (``self.path``), a local bound by a non-assignment
    form, a ``*``/``**`` spread (the parameter map is then empty), an omitted
    default, and a parameter inside a larger expression
    (``return [prefix + prog, ...]``) are not resolved
  - a same-file pytest fixture supplies a test parameter only while the
    fixture is a FunctionDef with the same name and a decorator named
    ``fixture`` (``@pytest.fixture``/``@fixture``, called or not). A fixture
    injected under another name (``@pytest.fixture(name=...)``), an indirect
    fixture, and a fixture whose return is an attribute or an unresolvable
    global are not resolved
  - a pytest fixture in ANOTHER file (a conftest, a plugin, or an imported
    fixture module) is not resolved at all: the fixture model is same-file
    only, so a test parameter it supplies is an ordinary unresolved name and
    a raw interpreter it returns is not seen
  - launch keywords are read from explicit keywords and from a ``**`` dict
    literal with constant string keys; the ``os.path`` basename/relpath path
    argument is read the same way; a non-literal spread (``**kwargs``, a
    name, a computed dict) is not read on either surface
  - ``from sys import *`` binds only the name ``executable``; another sys
    attribute imported by star (or an aliased import of one) is not modelled
  - the ``helpers.CHILD_PYTHON`` attribute form is accepted only while the
    file binds ``helpers`` with a module import and binds that name in no
    other way; the check is file-wide, like the bare-name allow-list, so a
    parameter or local named ``helpers`` in ANY function disables the form
    for the WHOLE file. ``import helpers as h`` / ``h.CHILD_PYTHON`` is not
    an accepted spelling (the alias form stays a blind spot)
  - delegation is scanned only in list/tuple arguments to a call that is not
    a recognized launch or an accepted path consumer: a raw reference passed
    as a scalar positional or a keyword argument to such a call is not
    covered, and a raw reference reached through a same-file alias has no
    token in the argument expression and is not followed
  - the class-attribute scan reads class-body assignments, annotated
    assignments and walrus bindings; a class-body augmented assignment
    (``PY += sys.executable``) is not one of the forms it reads
  - a shebang template held in a name is not followed: ``TEMPLATE = "#!{}"``
    then ``write(TEMPLATE.format(sys.executable))`` is clean, because the
    scan reads only a literal ``#!`` prefix in the expression itself
  - an attribute write reached through a dynamic ``getattr`` (for example
    ``getattr(helpers, 'CHILD_PYTHON')`` used as a write target) is not
    followed; ``vars(helpers)[...] = ...`` IS modelled as an attribute write,
    as is a write through a same-file alias bound by
    ``import helpers as <alias>``
  - the relative scan follows two same-file Name hops (including a Name
    unpacked from a same-file call's returned tuple, a pytest-fixture
    parameter's fixture returns, the leftmost Name of a ``+`` chain after any
    leading empty literal, and a Name in either ``IfExp`` arm), an index-0
    container mutation, the first element an EMPTY container receives from
    ``append``/``extend``/``+=``, and a call-site argument for a same-file
    helper that launches it. An ``IfExp`` arm whose program element is not a
    Name is judged as written; a derivation hidden inside a non-Name wrapper
    (``str(real)``) in an arm is not followed. The
    empty-container state is tracked per enclosing scope in source order; a
    scope starts unknown, a rebinding is read only when it occurs in that
    scope, and a loop's iteration count is not modelled (source order is).
    ``clear()`` returns the state to empty; ``pop``, ``remove``, ``sort`` and
    ``reverse`` make argv[0] unprovable; a slice or other subscript
    assignment is not modelled. ``Path`` is recognized only through a direct
    ``Path``/``pathlib.Path`` constructor for ``.name``/``.stem``; a Path
    held in a name, a ``PurePath`` or another path class is not. The
    split/rsplit derivations are recognized only for ``os.path.split`` and
    the string methods ``split``/``rsplit`` with a literal ``'/'``
    separator, an optional literal integer maxsplit, and a literal index; a
    non-literal index, separator or positional maxsplit is not followed; a
    non-literal ``maxsplit=`` keyword follows the unlimited path, and a call
    carrying both a positional and a keyword maxsplit (a runtime TypeError)
    is modelled by the keyword. An ``os.path`` call rooted at a non-literal
    ``__import__`` argument is not recognized. An ``os.path`` alias bound by
    ``from os import path as <name>`` is not recognized either, and a name
    imported from ``os.path`` and then rebound locally is still treated as
    ``os.path`` (fail-closed). At ``maxsplit == 0`` any
    literal index is treated as the whole string, so an index outside the
    single-element list is not separately refused. A bare Name
    counts as an accepted absolute form only when every same-file binding of
    it is accepted; a mixed binding is not accepted, and a name chained
    through a second name bound to an accepted form is not followed. A
    derived relative value reached through a star/slice, another index, a
    dict-held program, an attribute-held container, a deeper binding chain, a
    bare-Name return from a helper, or a join component spread through
    ``*args`` is not followed. Nor is a relative derivation through a method
    or part-scope that is not a named form:
    ``Path(<accepted>).parts[i]``, ``<accepted>.removeprefix('/')`` and
    ``<accepted>.partition('/')[2]`` all yield a relative spelling that the
    scan does not judge
  - capture timing: the constant is absolute only when it is imported. A
    module imported AFTER a chdir in a relative-spelled process captures the
    working directory's spelling, which no import-time capture can prevent
  - multi-level aliasing of the interpreter import (for example a second
    binding of the module or of the imported name) is not resolved
  - launches that are neither the five subprocess functions above,
    ``asyncio.create_subprocess_exec``/``create_subprocess_shell``, nor the os
    exec/spawn/posix_spawn family (``os.system``, ``os.popen``, a ``fork``
    followed by an exec) are not scanned. For the exec/spawn family only the
    program position is scanned; the env argument of ``execve``/``spawnve``
    and the argv tail beyond the program are not. A shell command string
    whose raw reference is assembled behind a non-literal expression (a
    runtime ``format``, a name holding the text) is not evaluated
  - a launch reached through ``getattr`` or a re-export, and a PROGRAM-position
    dynamic read with a non-literal key or a non-literal ``__import__``
    argument (``getattr(sys, key)``, ``sys.__dict__[key]``, ``vars(sys)[key]``,
    ``__import__(name).executable``). The ``getattr`` above names the launch
    function, not the program expression
  - a raw interpreter binding defined in ANOTHER file and imported (for
    example ``constants.py: PYTHON = sys.executable``, then
    ``from constants import PYTHON`` and a launch): the DEFINING file is now
    refused at the binding, which is what closes the cross-file class -- a
    defining file named ``helpers.py`` included, because the allow-list
    exemption above does not skip its definition-site scan -- but
    the importing file carries neither scan token and is still skipped, so
    the import site and its launch are not reported. A binding whose value is
    built dynamically (no literal ``sys.executable`` in the source) is not
    seen at the definition either
  - the process-environment scan covers string-keyed ``os.environ[...]`` /
    ``environ[...]`` assignments, ``os.environ.setdefault`` calls,
    ``os.environ |= {literal dict}`` merges, and ``monkeypatch.setenv`` /
    ``os.putenv`` calls with a constant string key, in positional or
    ``name=``/``value=``/``default=`` spelling. The keyword forms of the
    built-ins ``os.putenv`` and ``dict.setdefault`` are positional-only at
    runtime, so they are parsed defensively and are unreachable.
    ``os.environ.update({...})``, ``os.environb``, a name bound to
    ``os.environ``, non-constant keys and ``from os import putenv`` are not
    resolved. An ``os.environ |=`` RHS that is a call result (for example a
    same-file helper returning a raw derivation) is not followed and scans
    clean; a child mapping's ``.setdefault`` value follows the same
    static-binding rule
  - the relative-derivation rule is PROGRAM-POSITION only. A relative PATH
    entry or shebang text derived from the accepted constant is not judged:
    ``subprocess.run(['x'], env={'PATH':
    os.path.relpath(os.path.dirname(CHILD_PYTHON))})`` and
    ``open('s', 'w').write(f'#!{os.path.basename(CHILD_PYTHON)}\\n')`` are
    both clean, and a future test that does so after a chdir would fail at
    launch with the guard green
  - helper-argument flow follows direct Name calls to a same-file function
    whose launch program is a parameter or one local rebinding from one, and
    whose ``env=`` value is a parameter or reaches an env ``.update``/``|=``
    through one parameter of that call; calls through aliases/attributes,
    ``*args``/``**kwargs`` spreads, defaults, deeper forwarding and recursion
    are not followed, and multiple same-name definitions resolve to the last
  - non-test scripts under ``pact-plugin/`` outside the fast lane's test
    population are not scanned. The population is ``pact-plugin/tests/``, the
    root ``conftest.py`` pytest loads for every run rooted at or below the
    plugin, plus every test module the selector discovers elsewhere; the two
    skills test modules are included, and neither contains ``subprocess`` or
    ``sys.executable`` at the sweep. The repo's ``bench/`` tree is outside the
    population BY SCOPE: it is the evaluation harness, with its own workflow
    (``.github/workflows/bench-harness.yml``) and its own environment
    (``bench/.venv``, built by ``bench/bootstrap.sh``), so its raw
    ``sys.executable`` launches -- for example the cwd-carrying launch in
    ``bench/tests/test_bench_tasks.py`` -- are not reported here
  - runtime-generated code

The population is the working tree: every ``*.py`` under
``pact-plugin/tests/``, the root ``pact-plugin/conftest.py`` that pytest loads
for every run rooted at or below the plugin, plus every test module the fast
lane's ``discover()`` finds elsewhere under ``pact-plugin/``. An untracked
test file under the scan root is scanned too, unlike index-based census
tests; CI checkouts are clean.

An unparsable or undecodable file is reported as an ``error`` entry, never
skipped. ``scan()`` raises ``ScanError`` on a root with zero Python files, so a
wrong root is a refusal and never a green.
"""

from __future__ import annotations

import ast
import importlib.util
import sys
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

import ci_contract


@pytest.fixture(scope="module", autouse=True)
def _source_checkout():
    """The population scan loads the repo-level selector.

    ``_discovered_out_of_root_files`` executes
    ``<repo>/scripts/fast_suite_selection.py``, which does not exist in an
    installed plugin cache. Both the shared ``project_scan`` fixture and the
    tmp-rig population arms reach it, so the whole module skips loudly there
    (``require_root``'s contract) instead of erroring. MODULE scope is
    load-bearing: ``project_scan`` is module-scoped, and a function-scoped
    autouse fixture is instantiated after a higher-scoped fixture, so the
    scan would error before the skip could fire.
    """
    ci_contract.require_root("the absolute-interpreter launch guard")


LAUNCH_FUNCTIONS = frozenset({"run", "Popen", "call", "check_call", "check_output"})
# asyncio's process family: exec takes the program at positional 0, shell takes
# one command string, which is scanned as an expression (see the launch model).
ASYNCIO_LAUNCH_FUNCTIONS = frozenset({
    "create_subprocess_exec", "create_subprocess_shell",
})


class ScanError(Exception):
    """The scan could not answer the question (zero files, bad root)."""


@dataclass(frozen=True)
class Violation:
    """One refused site, with the source spans a fixer should rewrite."""

    path: Path
    line: int
    category: str
    detail: str
    spans: tuple[tuple[int, int], ...] = ()


# ---------------------------------------------------------------------------
# AST helpers
# ---------------------------------------------------------------------------


def _is_string_literal(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _is_sys_binding(node: ast.AST, module_names: set[str]) -> bool:
    return isinstance(node, ast.Name) and (
        node.id == "sys" or node.id in module_names)


def _is_sys_expression(node: ast.AST, module_names: set[str]) -> bool:
    """A sys/module-alias Name or the literal ``__import__('sys')`` call."""
    if _is_sys_binding(node, module_names):
        return True
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "__import__"
        and len(node.args) == 1
        and _is_string_literal(node.args[0])
        and node.args[0].value == "sys"
    )


def _is_raw_sys_executable(
    node: ast.AST, module_names: set[str], exec_names: set[str]
) -> bool:
    """Raw ``sys.executable`` or a one-level aliased spelling of it.

    ``import sys as s`` makes ``s.executable`` raw; ``from sys import
    executable [as E]`` makes a bare ``executable``/``E`` raw. The
    constant-string dynamic reads of the same attribute are raw too:
    ``getattr(sys, 'executable')``, ``sys.__dict__['executable']``,
    ``vars(sys)['executable']`` and ``__import__('sys').executable``. A
    non-literal key or a non-literal ``__import__`` argument is not matched
    (a documented blind spot). Only names actually bound by those statements
    count, so an unrelated identifier is not matched.
    """
    if isinstance(node, ast.Attribute) and node.attr == "executable":
        if _is_sys_binding(node.value, module_names):
            return True
        base = node.value
        if (
            isinstance(base, ast.Call)
            and isinstance(base.func, ast.Name)
            and base.func.id == "__import__"
            and len(base.args) == 1
            and _is_string_literal(base.args[0])
            and base.args[0].value == "sys"
        ):
            return True
    if isinstance(node, ast.Name) and node.id in exec_names:
        return True
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "getattr"
        and len(node.args) >= 2
        and _is_sys_expression(node.args[0], module_names)
        and _is_string_literal(node.args[1])
        and node.args[1].value == "executable"
    ):
        return True
    if (
        isinstance(node, ast.Subscript)
        and _is_string_literal(node.slice)
        and node.slice.value == "executable"
    ):
        base = node.value
        if (
            isinstance(base, ast.Attribute)
            and base.attr == "__dict__"
            and _is_sys_expression(base.value, module_names)
        ):
            return True
        if (
            isinstance(base, ast.Call)
            and isinstance(base.func, ast.Name)
            and base.func.id == "vars"
            and len(base.args) == 1
            and _is_sys_expression(base.args[0], module_names)
        ):
            return True
    return False


_RAW_BINDING_PATH_CALLS = (
    "abspath", "realpath", "normpath", "dirname", "basename", "join",
    "relpath")


def _is_raw_binding_value(
    value: ast.AST,
    raw_names: set[str],
    sys_modules: set[str],
    sys_executables: set[str],
) -> bool:
    """A value that IS a raw interpreter path, or a path derivation of one.

    A container, an arbitrary call result or a value that merely contains the
    reference is not a shared interpreter binding; only the reference itself,
    an alias of it, and the ``os.path`` derivations that keep it a path
    count. This is what keeps ``argv = _launched(executable, argv)`` from
    being read as an interpreter binding.
    """
    if _is_raw_sys_executable(value, sys_modules, sys_executables):
        return True
    if isinstance(value, ast.Name):
        return value.id in raw_names
    if isinstance(value, ast.IfExp):
        return (
            _is_raw_binding_value(
                value.body, raw_names, sys_modules, sys_executables)
            or _is_raw_binding_value(
                value.orelse, raw_names, sys_modules, sys_executables))
    if isinstance(value, ast.Call) and any(
            _is_os_path_call(value, name)
            for name in _RAW_BINDING_PATH_CALLS):
        return any(
            _is_raw_binding_value(
                argument, raw_names, sys_modules, sys_executables)
            for argument in value.args)
    return False


def _container_carries_raw(
    value: ast.AST,
    raw_names: set[str],
    sys_modules: set[str],
    sys_executables: set[str],
) -> bool:
    """A literal list/tuple whose argv[0] position is a raw interpreter
    reference.

    This is the same container treatment the launch scan applies: the first
    element of a literal container, after any leading empty literal containers
    are skipped (``_program_values``). A call result is not a container, so
    the exclusion that keeps ``argv = _launched(executable, argv)`` out of the
    definition-site rule still holds.
    """
    if isinstance(value, ast.IfExp):
        return any(
            _is_raw_binding_value(
                arm, raw_names, sys_modules, sys_executables)
            or _container_carries_raw(
                arm, raw_names, sys_modules, sys_executables)
            for arm in (value.body, value.orelse)
        )
    if not isinstance(value, (ast.List, ast.Tuple)):
        return False
    element = _program_element(value)
    return element is not None and _is_raw_binding_value(
        element, raw_names, sys_modules, sys_executables)


def _simple_binding_names(statement: ast.AST) -> set[str]:
    """Names bound by a simple assignment, annotated assignment or walrus."""
    if isinstance(statement, ast.Assign):
        return {
            target.id for target in statement.targets
            if isinstance(target, ast.Name)
        }
    target = getattr(statement, "target", None)
    return {target.id} if isinstance(target, ast.Name) else set()


def _is_os_expression(node: ast.AST) -> bool:
    """A bare ``os`` name or the literal ``__import__('os')`` call."""
    if isinstance(node, ast.Name):
        return node.id == "os"
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "__import__"
        and len(node.args) == 1
        and _is_string_literal(node.args[0])
        and node.args[0].value == "os"
    )


_OS_PATH_FUNCTIONS = frozenset({
    "abspath", "realpath", "normpath", "dirname",
    "basename", "join", "relpath", "split",
})


def _mark_os_path_calls(tree: ast.AST) -> None:
    """Mark calls bound to an os.path function through a file import.

    ``from os.path import basename [as b]`` binds a bare name and
    ``import os.path as osp`` binds the module under another name; both are
    the same path derivation as ``os.path.basename``. The marks live on the
    parsed nodes because the predicates that ask the question do not carry
    the tree. File-level, like the other allow-lists: a name imported from
    os.path is treated as that function even if something later rebinds it,
    which is fail-closed.
    """
    if getattr(tree, "_pact_os_path_marked", False):
        return
    functions: dict[str, str] = {}
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "os.path":
            for alias in node.names:
                if alias.name in _OS_PATH_FUNCTIONS:
                    functions[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "os.path" and alias.asname:
                    modules.add(alias.asname)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id in functions:
            node._pact_os_path_name = functions[func.id]  # type: ignore[attr-defined]
        elif (
            isinstance(func, ast.Attribute)
            and func.attr in _OS_PATH_FUNCTIONS
            and isinstance(func.value, ast.Name)
            and func.value.id in modules
        ):
            node._pact_os_path_name = func.attr  # type: ignore[attr-defined]
    tree._pact_os_path_marked = True  # type: ignore[attr-defined]


def _is_os_path_call(node: ast.AST, name: str) -> bool:
    """``os.path.<name>``, ``__import__('os').path.<name>``, or a call bound
    through an ``os.path`` import (``from os.path import <name>`` or
    ``import os.path as <alias>``; the per-file marks carry the binding)."""
    if getattr(node, "_pact_os_path_name", None) == name:
        return True
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == name
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "path"
        and _is_os_expression(node.func.value.value)
    )


def _contains_raw(node: ast.AST, module_names: set[str], exec_names: set[str]) -> bool:
    return any(
        _is_raw_sys_executable(child, module_names, exec_names)
        for child in ast.walk(node)
    )


def _is_accepted_absolute(
    node: ast.AST,
    child_python_raw: bool = False,
    helpers_raw: bool = False,
    resolve: Callable[[ast.Name], bool] | None = None,
) -> bool:
    """True when every raw sys.executable in ``node`` is made absolute.

    ``child_python_raw`` is the file-level flag for a same-file assignment to
    the bare name ``CHILD_PYTHON`` whose value is not a provably accepted
    absolute form; when set, the name is not an accepted form.
    ``helpers_raw`` is the file-level flag for an attribute spelling whose
    ``helpers`` root is not a module import or is rebound or shadowed
    anywhere in the file; when set, the attribute is not an accepted form.
    ``resolve``, when given, answers whether a bare Name's same-file bindings
    are all accepted forms; the file-level allow-list computation passes none,
    so its behaviour is unchanged.
    """
    if isinstance(node, ast.Name):
        if node.id == "CHILD_PYTHON":
            return not child_python_raw
        return bool(resolve is not None and resolve(node))
    if (
        isinstance(node, ast.Attribute)
        and node.attr == "CHILD_PYTHON"
        and isinstance(node.value, ast.Name)
        and node.value.id == "helpers"
    ):
        return not helpers_raw
    if _is_os_path_call(node, "dirname") and node.args:
        return _is_accepted_absolute(
            node.args[0], child_python_raw, helpers_raw, resolve)
    return False


_RELATIVE_PROGRAM_SANCTION = "# guard-allow-relative-program"
_RAW_BINDING_SANCTION = "# guard-allow-raw-binding"


def _accepted_name_resolver(
    anchor: ast.AST,
    parents: dict[ast.AST, ast.AST],
    child_python_raw: bool,
    helpers_raw: bool,
) -> Callable[[ast.Name], bool]:
    """A Name is accepted only when EVERY same-file binding of it is an
    accepted absolute form.

    ``anchor`` is the expression that contains the Name, so
    ``_bindings_for_name`` reads the scopes around the USE (a helper-,
    fixture- or tuple-return expression resolves in its own scope). Zero
    bindings, a mixed binding, a non-accepted binding and a binding that is
    itself a Name (one hop only) are all not accepted; the raw walk still
    sees a raw binding.
    """

    def resolve(node: ast.Name) -> bool:
        bindings = _bindings_for_name(node.id, anchor, parents)
        if not bindings:
            return False
        return all(
            _is_accepted_absolute(
                value, child_python_raw, helpers_raw)
            for value, _binding_anchor in bindings
        )

    return resolve


def _contains_accepted_absolute(
    node: ast.AST,
    child_python_raw: bool = False,
    helpers_raw: bool = False,
    resolve: Callable[[ast.Name], bool] | None = None,
) -> bool:
    """True when any sub-expression is an accepted absolute interpreter form."""
    return any(
        _is_accepted_absolute(child, child_python_raw, helpers_raw, resolve)
        for child in ast.walk(node)
    )


def _is_os_path_join(node: ast.AST) -> bool:
    return _is_os_path_call(node, "join")


def _is_provably_absolute_component(
    node: ast.AST,
    child_python_raw: bool = False,
    helpers_raw: bool = False,
    resolve: Callable[[ast.Name], bool] | None = None,
) -> bool:
    """A join component that proves the joined value absolute.

    A ``/``-prefixed string literal, an accepted absolute form (which
    includes ``os.path.dirname(<accepted>)``), or a nested join with at least
    one such component. ``os.path.join`` returns a joined path unchanged from
    its last absolute component, so one is enough.
    """
    if (isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and node.value.startswith("/")):
        return True
    if _is_accepted_absolute(node, child_python_raw, helpers_raw, resolve):
        return True
    if _is_os_path_join(node):
        return any(
            _is_provably_absolute_component(
                argument, child_python_raw, helpers_raw, resolve)
            for argument in node.args)
    return False


def _is_relative_component(
    node: ast.AST,
    child_python_raw: bool = False,
    helpers_raw: bool = False,
    resolve: Callable[[ast.Name], bool] | None = None,
) -> bool:
    """A join component that carries a relative derivation of an accepted
    form: ``os.pardir``, ``'..'``, ``os.path.basename``/``relpath`` of an
    accepted form, or a nested join that is itself relative."""
    if (isinstance(node, ast.Attribute)
            and node.attr == "pardir"
            and isinstance(node.value, ast.Name)
            and node.value.id == "os"):
        return True
    if isinstance(node, ast.Constant) and node.value == "..":
        return True
    if _is_os_path_join(node):
        return _is_relative_join(
            node, child_python_raw, helpers_raw, resolve)
    return _is_relative_program(
        node, child_python_raw, helpers_raw, resolve)


def _is_relative_join(
    node: ast.AST,
    child_python_raw: bool = False,
    helpers_raw: bool = False,
    resolve: Callable[[ast.Name], bool] | None = None,
) -> bool:
    """True when a join has no provably absolute component and at least one
    relative derivation among its components."""
    if not _is_os_path_join(node) or not node.args:
        return False
    if any(
        _is_provably_absolute_component(
            argument, child_python_raw, helpers_raw, resolve)
        for argument in node.args
    ):
        return False
    return any(
        _is_relative_component(
            argument, child_python_raw, helpers_raw, resolve)
        for argument in node.args)


def _add_operands(node: ast.BinOp) -> list[ast.AST]:
    """A ``+`` chain flattened left to right."""
    operands: list[ast.AST] = []
    stack: list[ast.AST] = [node]
    while stack:
        current = stack.pop()
        if isinstance(current, ast.BinOp) and isinstance(current.op, ast.Add):
            stack.append(current.right)
            stack.append(current.left)
        else:
            operands.append(current)
    return operands


def _is_path_constructor(node: ast.AST) -> bool:
    """``Path(...)`` or ``pathlib.Path(...)``."""
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Name):
        return func.id == "Path"
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "Path"
        and isinstance(func.value, ast.Name)
        and func.value.id == "pathlib"
    )


def _literal_int(node: ast.AST) -> int | None:
    """A literal integer, including a negated one; bools are not ints here."""
    if (
        isinstance(node, ast.Constant)
        and isinstance(node.value, int)
        and not isinstance(node.value, bool)
    ):
        return node.value
    if (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, ast.USub)
        and isinstance(node.operand, ast.Constant)
        and isinstance(node.operand.value, int)
        and not isinstance(node.operand.value, bool)
    ):
        return -node.operand.value
    return None


def _os_path_call_value(
        node: ast.Call, keyword_names: tuple[str, ...]) -> ast.AST | None:
    """The path argument of an ``os.path`` call: the first positional
    argument, else the documented keyword spelling, read through the same
    literal constant-key ``**{...}`` spread reader the launch keywords use.
    A non-literal spread is not read (a documented blind spot)."""
    if node.args:
        return node.args[0]
    keywords = _launch_keywords(node)
    for name in keyword_names:
        if name in keywords:
            return keywords[name]
    return None


def _is_relative_program(
    node: ast.AST,
    child_python_raw: bool = False,
    helpers_raw: bool = False,
    resolve: Callable[[ast.Name], bool] | None = None,
) -> bool:
    """A program expression that strips absoluteness from an accepted form.

    ``os.path.basename(<accepted>)`` (positional, ``p=`` or ``path=``) and
    ``os.path.relpath(<accepted>)`` (positional or ``path=``; ``start=`` is
    not the path) return a relative spelling by construction; a literal
    constant-key ``**{...}`` spread of those names is read as the keyword. An f-string, ``%``
    substitution or string concatenation is refused whenever it carries an
    accepted form: absoluteness here is proved structurally, and string
    composition is not evaluated, so even a literal absolute prefix is not
    accepted. A LIST concatenation is judged by its first element instead:
    ``[CHILD_PYTHON] + argv`` keeps the absolute program and is accepted,
    while ``[f'{CHILD_PYTHON}/x'] + argv`` is refused through that element.
    An ``os.path.join`` is relative when it has no provably absolute
    component and at least one component is a relative derivation of an
    accepted form. Leading EMPTY literal containers are skipped before the
    leftmost-container rule is applied, because a container that is empty
    before the assembly takes argv[0] from the first element it receives.
    An ``IfExp`` is judged arm by arm in program position: a literal
    container arm by its first element, an empty literal arm as supplying
    nothing, and a bare arm as written; either non-empty arm being a relative
    derivation refuses it.
    ``Path(<accepted>).name`` and ``Path(<accepted>).stem`` keep one
    component and are refused; ``.parent`` keeps the absolute prefix and is
    not. An ``os.path`` call is recognized when it is rooted at a bare
    ``os`` name or a literal ``__import__('os')`` call.
    ``os.path.split(<accepted>)[i]`` is the absolute directory at index 0
    and the basename elsewhere. ``<accepted>.split('/', m)[i]`` is
    clean only at ``m == 0`` (the whole string); otherwise index 0 is '' and
    other indices are components, so every literal index is relative.
    ``<accepted>.rsplit('/', m)[i]`` is clean at ``m == 0``; at ``m >= 1``
    index 0 is the absolute prefix and other indices are the tail; an absent
    or negative ``m`` is unlimited, so index 0 is '' and every literal index
    is relative. ``m`` may be positional or the literal ``maxsplit=``
    keyword; a literal keyword replaces the positional value, and a
    non-literal keyword is unmodelled and keeps the fail-closed unlimited
    path. A call that merely wraps the constant (``str(<accepted>)``) is not
    judged; only the named forms are.
    """
    if _is_os_path_join(node):
        return _is_relative_join(
            node, child_python_raw, helpers_raw, resolve)
    if _is_os_path_call(node, "basename"):
        value = _os_path_call_value(node, ("path", "p"))
        return value is not None and _contains_accepted_absolute(
            value, child_python_raw, helpers_raw, resolve)
    if _is_os_path_call(node, "relpath"):
        value = _os_path_call_value(node, ("path",))
        return value is not None and _contains_accepted_absolute(
            value, child_python_raw, helpers_raw, resolve)
    if isinstance(node, ast.IfExp):
        # Each arm supplies argv[0] when it runs: a literal container arm is
        # judged by its first element, an empty literal arm supplies nothing
        # (the other arm is then the only supplier), and a bare arm is judged
        # as written.
        elements = (
            _program_element(node.body),
            _program_element(node.orelse),
        )
        return any(
            element is not None
            and _is_relative_program(
                element, child_python_raw, helpers_raw, resolve)
            for element in elements
        )
    if isinstance(node, ast.Attribute) and node.attr in ("name", "stem"):
        # Path(<accepted>).name / .stem drop every directory component;
        # .parent keeps the absolute prefix and is not this shape.
        constructor = node.value
        return (
            _is_path_constructor(constructor)
            and bool(constructor.args)
            and _contains_accepted_absolute(
                constructor.args[0], child_python_raw, helpers_raw, resolve)
        )
    if isinstance(node, ast.Subscript):
        # Split results are indexed by their maxsplit semantics, not by a
        # uniform index-0 rule.
        index = _literal_int(node.slice)
        if index is None:
            return False
        value = node.value
        if _is_os_path_call(value, "split"):
            # split(x) is (dirname, basename): index 0 keeps the absolute
            # directory, any other literal index is the basename.
            return index != 0 and bool(value.args) and _contains_accepted_absolute(
                value.args[0], child_python_raw, helpers_raw, resolve)
        if not (
            isinstance(value, ast.Call)
            and isinstance(value.func, ast.Attribute)
            and value.func.attr in ("split", "rsplit")
            and value.args
            and _is_string_literal(value.args[0])
            and value.args[0].value == "/"
            and len(value.args) <= 2
        ):
            return False
        # maxsplit may be positional or the literal ``maxsplit=`` keyword. A
        # literal keyword wins; a NON-literal keyword is unmodelled and keeps
        # the fail-closed unlimited path (None), never a clean result. Both
        # present is a runtime TypeError, so no launch reaches it.
        has_keyword = any(
            keyword.arg == "maxsplit" for keyword in value.keywords)
        if has_keyword:
            maxsplit = next(
                (_literal_int(keyword.value)
                 for keyword in value.keywords
                 if keyword.arg == "maxsplit"),
                None)
        elif len(value.args) == 1:
            maxsplit = None  # absent means unlimited
        else:
            maxsplit = _literal_int(value.args[1])
            if maxsplit is None:
                return False
        accepted = _contains_accepted_absolute(
            value.func.value, child_python_raw, helpers_raw, resolve)
        if maxsplit == 0:
            # The list holds the whole accepted string at every valid index.
            return False
        unlimited = maxsplit is None or maxsplit < 0
        if value.func.attr == "split" or unlimited:
            # split m != 0: index 0 is ''; other indices are components.
            # rsplit unlimited/negative: index 0 is ''; others are the tail.
            return accepted
        # rsplit m >= 1: index 0 is the absolute prefix, others the tail.
        return index != 0 and accepted
    if (isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "format"):
        # str.format is the same composition class as an f-string, a %
        # substitution or a concatenation: an accepted form anywhere in the
        # receiver or the arguments makes the programme non-provable.
        return _contains_accepted_absolute(
            node, child_python_raw, helpers_raw, resolve)
    if isinstance(node, ast.JoinedStr):
        return _contains_accepted_absolute(
            node, child_python_raw, helpers_raw, resolve)
    if isinstance(node, ast.BinOp):
        if isinstance(node.op, ast.Mod):
            return _contains_accepted_absolute(
                node, child_python_raw, helpers_raw, resolve)
        if not isinstance(node.op, ast.Add):
            return False
        operands = _add_operands(node)
        if any(isinstance(operand, (ast.List, ast.Tuple))
               for operand in operands):
            # List assembly: only the leftmost NON-EMPTY container's first
            # element supplies argv[0]. A leading empty literal contributes
            # no element, so the next operand supplies index 0.
            index = 0
            while (index < len(operands)
                   and isinstance(operands[index], (ast.List, ast.Tuple))
                   and not operands[index].elts):
                index += 1
            if index >= len(operands):
                return False
            leftmost = operands[index]
            if isinstance(leftmost, (ast.List, ast.Tuple)):
                return _is_relative_program(
                    leftmost.elts[0], child_python_raw, helpers_raw, resolve)
            return _contains_accepted_absolute(
                leftmost, child_python_raw, helpers_raw, resolve)
        # String concatenation: any operand can make the resulting program
        # non-provable, so scan the whole chain.
        return _contains_accepted_absolute(
            node, child_python_raw, helpers_raw, resolve)
    return False


def _program_element(program: ast.AST) -> ast.AST | None:
    """The argv[0] expression: first element of a literal container, else the
    expression itself."""
    values = _program_values(program)
    return values[0] if values else None


def _enclosing_call(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> ast.AST:
    """The nearest enclosing call, so a marker on a wrapped helper call line
    sanctions the launch-shaped argument inside it. Falls back to ``node``."""
    current = parents.get(node)
    while current is not None:
        if isinstance(current, ast.Call):
            return current
        current = parents.get(current)
    return node


def _sanctions_relative_program(source_lines: list[str], call: ast.AST) -> bool:
    """True when any line of the launch call carries the sanction marker.

    The marker is a comment, so it is read from the source lines the call
    spans rather than from the AST. It sanctions only the ``relative``
    refusal for this call; a raw reference on the same line is still refused.
    """
    start = getattr(call, "lineno", None)
    if start is None:
        return False
    end = getattr(call, "end_lineno", None) or start
    return any(
        _RELATIVE_PROGRAM_SANCTION in source_lines[line - 1]
        for line in range(start, end + 1)
    )


def _tuple_return_elements(
    name: str,
    call: ast.AST,
    parents: dict[ast.AST, ast.AST],
    tree: ast.AST,
) -> list[tuple[ast.AST, ast.AST]]:
    """(element, Return anchor) for ``name`` unpacked from a same-file call.

    ``program, cwd, entry = _launch(...)`` binds each name to the same-index
    element of every tuple/list the helper returns. The Return node is the
    anchor, so names inside the element resolve in the HELPER's scope, never
    the caller's. A helper with several same-name definitions resolves to the
    last, like the other same-file walks; a bare-Name return is not indexed.
    """
    found: list[tuple[ast.AST, ast.AST]] = []
    for scope in _enclosing_scopes(call, parents):
        for statement in _assignments_in_scope(scope):
            if not isinstance(statement, ast.Assign):
                continue
            value = statement.value
            if not (
                isinstance(value, ast.Call)
                and isinstance(value.func, ast.Name)
            ):
                continue
            index: int | None = None
            for target in statement.targets:
                if not isinstance(target, (ast.Tuple, ast.List)):
                    continue
                for position, element in enumerate(target.elts):
                    if isinstance(element, ast.Name) and element.id == name:
                        index = position
            if index is None:
                continue
            definitions = [
                node
                for node in ast.walk(tree)
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name == value.func.id
            ]
            if not definitions:
                continue
            for node in _scope_nodes(definitions[-1]):
                if (
                    isinstance(node, ast.Return)
                    and isinstance(node.value, (ast.Tuple, ast.List))
                    and index < len(node.value.elts)
                ):
                    found.append((node.value.elts[index], node))
    return found


def _relative_candidates(
    node: ast.AST,
    anchor: ast.AST,
    parents: dict[ast.AST, ast.AST],
    tree: ast.AST,
    hops: int,
) -> list[ast.AST]:
    """Program expressions to judge, through same-file Name bindings.

    Follows ``name = <program>`` and ``argv = [<program>, ...]`` bindings, a
    Name unpacked from a same-file call's return tuple, the leftmost Name of
    a ``+`` chain after any leading empty literal (that position is the
    operand that supplies the program), and a Name in either ``IfExp`` arm,
    for ``hops`` levels. Mirrors the raw scan's bounded binding walk; a
    deeper chain, a dict-held program, an attribute-held container and a
    star/slice are the documented residuals.
    """
    found: list[ast.AST] = [node]
    if hops <= 0:
        return found
    if isinstance(node, ast.Name):
        for binding, binding_anchor in _bindings_for_name(
                node.id, anchor, parents):
            element = _program_element(binding)
            if element is not None:
                found.extend(
                    _relative_candidates(
                        element, binding_anchor, parents, tree, hops - 1))
        for element, element_anchor in _tuple_return_elements(
                node.id, anchor, parents, tree):
            found.extend(
                _relative_candidates(
                    element, element_anchor, parents, tree, hops - 1))
        for element, element_anchor in _fixture_return_values(
                node.id, anchor, parents, tree):
            found.extend(
                _relative_candidates(
                    element, element_anchor, parents, tree, hops - 1))
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        operands = _add_operands(node)
        index = 0
        while (index < len(operands)
               and isinstance(operands[index], (ast.List, ast.Tuple))
               and not operands[index].elts):
            index += 1
        if index < len(operands) and isinstance(operands[index], ast.Name):
            leftmost = operands[index]
            for binding, binding_anchor in _bindings_for_name(
                    leftmost.id, anchor, parents):
                element = _program_element(binding)
                if element is not None:
                    found.extend(
                        _relative_candidates(
                            element, binding_anchor, parents, tree, hops - 1))
    elif isinstance(node, ast.IfExp):
        # A Name in either arm can be bound to a derivation. Extracting the
        # arm's program element is structural, not a binding follow, so the
        # Name keeps the full hop budget. A non-Name arm is judged in
        # program position by _is_relative_program; adding it here would
        # report the same site twice.
        for arm in (node.body, node.orelse):
            element = _program_element(arm)
            if isinstance(element, ast.Name):
                found.extend(
                    _relative_candidates(
                        element, anchor, parents, tree, hops))
    return found


def _relative_program_violations(
    path: Path,
    program: ast.AST,
    launch: ast.AST,
    source_lines: list[str],
    parents: dict[ast.AST, ast.AST],
    tree: ast.AST,
    sys_modules: set[str],
    sys_executables: set[str],
    child_python_raw: bool,
    helpers_raw: bool,
    sanctioned: list[tuple[Path, str]] | None,
) -> list[Violation]:
    """Refused derived-relative programs for one launch call.

    Reads the direct program element through two same-file binding hops
    (including a Name unpacked from a same-file call's return tuple), the
    first element of a same-file helper's return, and an index-0 container
    mutation or the first element an EMPTY container receives from
    ``append``/``extend``/``+=`` before the call. The marker is read from the
    launch call's own lines, so it sanctions the launch it annotates and
    nothing else.
    """
    element = _program_element(program)
    if element is None:
        return []
    candidates = _relative_candidates(element, launch, parents, tree, hops=2)
    for returned, helper_anchor in _returned_program_values(element, tree):
        returned_element = _program_element(returned)
        if returned_element is not None:
            candidates.extend(
                _relative_candidates(
                    returned_element, helper_anchor, parents, tree, hops=2))
    container = _container_name(element)
    if container is not None:
        for mutated, _mutation_anchor in _container_program_mutation_values(
                container, launch, parents):
            candidates.extend(
                _relative_candidates(
                    mutated, launch, parents, tree, hops=2))
    violations: list[Violation] = []
    seen: set[tuple[int, int]] = set()
    for expression in candidates:
        resolve = _accepted_name_resolver(
            expression, parents, child_python_raw, helpers_raw)
        if not _is_relative_program(
                expression, child_python_raw, helpers_raw, resolve):
            continue
        key = (expression.lineno, expression.col_offset)
        if key in seen:
            continue
        seen.add(key)
        if _sanctions_relative_program(source_lines, launch):
            if sanctioned is not None:
                sanctioned.append((path, ast.unparse(expression)))
            continue
        violations.append(
            Violation(
                path,
                expression.lineno,
                "relative",
                f"{ast.unparse(expression)}",
                ((expression.lineno, expression.col_offset),),
            )
        )
    return violations


def _binding_raw_nodes(
    node: ast.AST,
    module_names: set[str],
    exec_names: set[str],
    parents: dict[ast.AST, ast.AST],
    anchor: ast.AST,
    hops: int,
    child_python_raw: bool = False,
    helpers_raw: bool = False,
) -> list[ast.AST]:
    """Raw references reached through a Name's same-file bindings, one hop.

    Plain assignments are read by the binding walk; a Name unpacked from a
    same-file call's returned tuple/list is resolved through
    ``_tuple_return_elements``, so a raw interpreter in the program element
    reaches the launch. A tuple target fed by anything else (a Name, an
    attribute, another call's result, a non-call expression) is not.
    """
    if hops <= 0 or not isinstance(node, ast.Name):
        return []
    tree = anchor
    while tree in parents:
        tree = parents[tree]
    found: list[ast.AST] = []
    for binding, binding_anchor in _bindings_for_name(node.id, anchor, parents):
        found.extend(
            _disallowed_raw(
                binding,
                module_names,
                exec_names,
                parents,
                binding_anchor,
                hops - 1,
                child_python_raw=child_python_raw,
                helpers_raw=helpers_raw,
            )
        )
        # A bound argv gets the same helper-return resolution as an inline
        # launch: `cmd = [_interpreter(), ...]; run(cmd)`.
        for element in _program_values(binding):
            for returned, helper_anchor in _returned_program_values(element, tree):
                found.extend(
                    _disallowed_raw(
                        returned,
                        module_names,
                        exec_names,
                        parents,
                        helper_anchor,
                        hops - 1,
                        child_python_raw=child_python_raw,
                        helpers_raw=helpers_raw,
                    )
                )
    # `program, cwd = _launch()` binds each name to the same-index element of
    # every tuple/list the helper returns; the Return is the anchor so names
    # inside resolve in the helper's scope.
    for element, element_anchor in _tuple_return_elements(
            node.id, anchor, parents, tree):
        found.extend(
            _disallowed_raw(
                element,
                module_names,
                exec_names,
                parents,
                element_anchor,
                hops - 1,
                child_python_raw=child_python_raw,
                helpers_raw=helpers_raw,
            )
        )
    # A pytest-fixture parameter (`def test_x(py)` with a same-file
    # `@pytest.fixture def py()`): inspect the fixture's returns.
    for element, element_anchor in _fixture_return_values(
            node.id, anchor, parents, tree):
        found.extend(
            _disallowed_raw(
                element,
                module_names,
                exec_names,
                parents,
                element_anchor,
                hops - 1,
                child_python_raw=child_python_raw,
                helpers_raw=helpers_raw,
            )
        )
    return found


def _disallowed_raw(
    node: ast.AST,
    module_names: set[str],
    exec_names: set[str],
    parents: dict[ast.AST, ast.AST],
    anchor: ast.AST,
    hops: int = 2,
    child_python_raw: bool = False,
    helpers_raw: bool = False,
) -> list[ast.AST]:
    """Raw interpreter references in ``node`` not wrapped in an absolute form.

    Alias-aware everywhere it is used: a Name bound in the enclosing scope
    chain to a raw reference is itself raw, so ``os.path.abspath(PY)``,
    ``os.path.dirname(PY)``, ``#!{PY}`` and ``executable=PY`` are all in the
    class. ``hops`` bounds the binding chain (two), leaving three or more
    hops unresolved. ``child_python_raw`` invalidates the bare-name
    ``CHILD_PYTHON`` allow-list for a file that assigns the name a raw value.
    ``helpers_raw`` invalidates the ``helpers.CHILD_PYTHON`` attribute form
    for a file whose ``helpers`` root is not an unshadowed module import.
    """
    if _is_accepted_absolute(node, child_python_raw, helpers_raw):
        return []
    found: list[ast.AST] = []
    if _is_raw_sys_executable(node, module_names, exec_names):
        found.append(node)
    elif (
        child_python_raw
        and isinstance(node, ast.Name)
        and node.id == "CHILD_PYTHON"
    ):
        # The file binds the name in a form the value scan cannot see; the
        # bare name itself is the violation.
        found.append(node)
    elif (
        helpers_raw
        and isinstance(node, ast.Attribute)
        and node.attr == "CHILD_PYTHON"
        and isinstance(node.value, ast.Name)
        and node.value.id == "helpers"
    ):
        # The file does not establish `helpers` as the imported module; the
        # attribute spelling itself is the violation.
        found.append(node)
    else:
        found.extend(
            _binding_raw_nodes(
                node,
                module_names,
                exec_names,
                parents,
                anchor,
                hops,
                child_python_raw=child_python_raw,
                helpers_raw=helpers_raw,
            )
        )
    for child in ast.iter_child_nodes(node):
        found.extend(
            _disallowed_raw(
                child,
                module_names,
                exec_names,
                parents,
                anchor,
                hops,
                child_python_raw=child_python_raw,
                helpers_raw=helpers_raw,
            )
        )
    return found


def _launch_bindings(
        tree: ast.AST) -> tuple[dict[str, str], dict[str, str]]:
    """(module aliases by module, imported launch names by original name).

    ``modules`` maps each local module alias to the module it names
    (``subprocess`` or ``asyncio``); ``functions`` maps each local name bound
    by a from-import of a launch function to its ORIGINAL name, so an aliased
    import keeps its family and program position.
    """
    modules: dict[str, str] = {}
    functions: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in ("subprocess", "asyncio"):
                    modules[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.module in (
                "subprocess", "asyncio"):
            names = (LAUNCH_FUNCTIONS if node.module == "subprocess"
                     else ASYNCIO_LAUNCH_FUNCTIONS)
            for alias in node.names:
                if alias.name == "*":
                    # A star import exposes every public launch name as a
                    # bare call; fail closed and treat them all as launches.
                    for name in names:
                        functions[name] = name
                elif alias.name in names:
                    functions[alias.asname or alias.name] = alias.name
    return modules, functions


def _sys_bindings(tree: ast.AST) -> tuple[set[str], set[str]]:
    """(module aliases, imported executable names) bound in this file.

    One level only: ``import sys as s``, ``from sys import executable
    [as E]`` and ``from sys import *`` (which binds only ``executable``).
    Multi-level aliasing, a non-literal ``getattr`` key and re-exports are
    blind spots.
    """
    modules: set[str] = set()
    executables: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "sys":
                    modules.add(alias.asname or "sys")
        elif isinstance(node, ast.ImportFrom) and node.module == "sys":
            for alias in node.names:
                if alias.name == "executable":
                    executables.add(alias.asname or "executable")
                elif alias.name == "*":
                    # Only `executable` is modelled as an interpreter name;
                    # another sys attribute imported by star is not.
                    executables.add("executable")
    return modules, executables


def _is_launch_call(
        node: ast.AST, modules: dict[str, str],
        functions: dict[str, str]) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        module = modules.get(func.value.id)
        return (
            (module == "subprocess" and func.attr in LAUNCH_FUNCTIONS)
            or (module == "asyncio" and func.attr in ASYNCIO_LAUNCH_FUNCTIONS)
        )
    return isinstance(func, ast.Name) and func.id in functions


def _asyncio_launch_name(
        call: ast.Call, modules: dict[str, str],
        functions: dict[str, str]) -> str | None:
    """The original asyncio launch function ``call`` names, else None."""
    func = call.func
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        if (modules.get(func.value.id) == "asyncio"
                and func.attr in ASYNCIO_LAUNCH_FUNCTIONS):
            return func.attr
        return None
    if isinstance(func, ast.Name):
        name = functions.get(func.id)
        if name in ASYNCIO_LAUNCH_FUNCTIONS:
            return name
    return None


_SCOPE_TYPES = (
    ast.Module,
    ast.ClassDef,
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.Lambda,
)


def _enclosing_scopes(node: ast.AST, parents: dict[ast.AST, ast.AST]):
    """The scope nodes around ``node``; expressions such as IfExp are not scopes."""
    current = parents.get(node)
    while current is not None:
        if isinstance(current, _SCOPE_TYPES):
            yield current
        current = parents.get(current)


def _assignments_in_scope(scope: ast.AST) -> list[ast.AST]:
    """Assignments executed by this scope, not by a nested function."""
    if isinstance(scope, ast.Lambda):
        statements: list[ast.AST] = [scope.body]
    else:
        body = getattr(scope, "body", [])
        statements = body if isinstance(body, list) else [body]
    found: list[ast.AST] = []
    for statement in statements:
        stack = [statement]
        while stack:
            current = stack.pop()
            if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                continue
            if (
                isinstance(current, ast.Assign)
                or (isinstance(current, ast.AnnAssign)
                    and current.value is not None)
                or isinstance(current, ast.NamedExpr)
            ):
                found.append(current)
            stack.extend(ast.iter_child_nodes(current))
    return found


def _assigned_to_name(node: ast.AST, name: str) -> bool:
    if isinstance(node, ast.Assign):
        return any(isinstance(t, ast.Name) and t.id == name for t in node.targets)
    if isinstance(node, ast.NamedExpr):
        return isinstance(node.target, ast.Name) and node.target.id == name
    return (
        isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id == name
    )


def _subscribed_to_name(node: ast.AST, name: str) -> bool:
    return (
        isinstance(node, ast.Assign)
        and any(
            isinstance(t, ast.Subscript)
            and isinstance(t.value, ast.Name)
            and t.value.id == name
            for t in node.targets
        )
    )


def _assigned_values(tree: ast.AST, name: str) -> list[ast.AST]:
    """Values assigned to the bare name ``name`` anywhere in this file."""
    values: list[ast.AST] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == name
            for target in node.targets
        ):
            values.append(node.value)
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == name
            and node.value is not None
        ):
            values.append(node.value)
    return values


def _target_names(node: ast.AST) -> list[str]:
    """Names bound by an assignment-compatible target expression."""
    names: list[str] = []
    if isinstance(node, ast.Name):
        names.append(node.id)
    elif isinstance(node, (ast.Tuple, ast.List)):
        for element in node.elts:
            names.extend(_target_names(element))
    elif isinstance(node, ast.Starred):
        names.extend(_target_names(node.value))
    return names


def _module_aliases(tree: ast.AST, module: str) -> set[str]:
    """Same-file names bound to ``module`` by ``import <module> as <alias>``."""
    aliases: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Import):
            continue
        for alias in node.names:
            if alias.name == module and alias.asname:
                aliases.add(alias.asname)
    return aliases


def _attribute_write_target(target: ast.AST, names: set[str]) -> bool:
    """A write to an attribute of any of ``names``.

    Covers a plain ``name.attr`` target, ``name.__dict__[...]`` and
    ``vars(name)[...]``. ``names`` holds the module root and every same-file
    alias bound by ``import <module> as <alias>``. The subscript forms refuse
    every key: a dynamic key can name any attribute, so the allow-list cannot
    survive it.
    """
    if (isinstance(target, ast.Attribute)
            and isinstance(target.value, ast.Name)
            and target.value.id in names):
        return True
    if (isinstance(target, ast.Subscript)
            and isinstance(target.value, ast.Attribute)
            and target.value.attr == "__dict__"
            and isinstance(target.value.value, ast.Name)
            and target.value.value.id in names):
        return True
    return (isinstance(target, ast.Subscript)
            and isinstance(target.value, ast.Call)
            and isinstance(target.value.func, ast.Name)
            and target.value.func.id == "vars"
            and len(target.value.args) == 1
            and isinstance(target.value.args[0], ast.Name)
            and target.value.args[0].id in names)


def _dynamic_namespace_target(
        target: ast.AST, parents: dict[ast.AST, ast.AST]) -> bool:
    """A write through ``globals()``, ``locals()`` or no-argument ``vars()``
    subscripting. ``globals()`` names the module namespace at any scope;
    ``locals()`` and no-argument ``vars()`` name it only at module scope,
    because a function or class body's ``locals()`` is that scope's own
    namespace. An unknown enclosing scope counts as module, so a
    module-namespace write cannot escape. ``vars(obj)`` names another
    object's namespace and is not modelled."""
    if not (
        isinstance(target, ast.Subscript)
        and isinstance(target.value, ast.Call)
        and isinstance(target.value.func, ast.Name)
        and target.value.func.id in {"globals", "locals", "vars"}
        and not target.value.args
        and not target.value.keywords
    ):
        return False
    if target.value.func.id == "globals":
        return True
    enclosing = next(_enclosing_scopes(target, parents), None)
    return enclosing is None or isinstance(enclosing, ast.Module)


def _module_namespace_expression(
        node: ast.AST, parents: dict[ast.AST, ast.AST],
        sys_modules: set[str]) -> bool:
    """An expression naming the module's own namespace: ``globals()`` at any
    scope, ``locals()``/no-argument ``vars()`` at module scope, and
    ``sys.modules[__name__]``."""
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in {"globals", "locals", "vars"}
        and not node.args
        and not node.keywords
    ):
        if node.func.id == "globals":
            return True
        enclosing = next(_enclosing_scopes(node, parents), None)
        return enclosing is None or isinstance(enclosing, ast.Module)
    return (
        isinstance(node, ast.Subscript)
        and isinstance(node.slice, ast.Name)
        and node.slice.id == "__name__"
        and isinstance(node.value, ast.Attribute)
        and node.value.attr == "modules"
        and isinstance(node.value.value, ast.Name)
        and node.value.value.id in sys_modules
    )


def _dynamic_namespace_call_write(
        node: ast.AST, parents: dict[ast.AST, ast.AST],
        sys_modules: set[str]) -> bool:
    """A module-namespace write through ``.update(...)``, ``.setdefault(...)``,
    ``.__setitem__(...)`` or ``setattr(...)``. Fail-closed like the subscript
    spelling: every key or name the call may bind counts."""
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Attribute) and func.attr in (
            "update", "setdefault", "__setitem__"):
        return _module_namespace_expression(
            func.value, parents, sys_modules)
    return (
        isinstance(func, ast.Name)
        and func.id == "setattr"
        and bool(node.args)
        and _module_namespace_expression(node.args[0], parents, sys_modules)
    )


def _setattr_write(node: ast.AST, names: set[str]) -> bool:
    """``setattr(name, ...)`` or ``X.setattr(name, ...)``: an attribute write
    on any of ``names`` (the module root or one of its aliases)."""
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    is_setattr = (
        (isinstance(func, ast.Name) and func.id == "setattr")
        or (isinstance(func, ast.Attribute) and func.attr == "setattr")
    )
    return (
        is_setattr
        and len(node.args) >= 2
        and isinstance(node.args[0], ast.Name)
        and node.args[0].id in names
        and isinstance(node.args[1], ast.Constant)
        and isinstance(node.args[1].value, str)
    )


def _dict_update_write(node: ast.AST, names: set[str]) -> bool:
    """``name.__dict__.update(...)`` writes module attributes; any key."""
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "update"
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "__dict__"
        and isinstance(node.func.value.value, ast.Name)
        and node.func.value.value.id in names
    )


def _other_binding_forms(
        tree: ast.AST, name: str, parents: dict[ast.AST, ast.AST],
        sys_modules: set[str]) -> list[str]:
    """Binding forms of ``name`` other than its allow-listed import.

    A plain same-file assignment stays subject to the separate value scan
    (``CHILD_PYTHON``); every other binding form invalidates the allow-list
    because the value it supplies is not visible to that scan. The
    allow-listed imports are ``from helpers import CHILD_PYTHON`` for the
    bare constant and ``import helpers`` for the module root. An attribute
    write on ``name`` (``name.attr =``, ``name.__dict__[...] =``,
    ``vars(name)[...] =``, ``setattr(name, '<constant>', ...)``,
    ``X.setattr(name, '<constant>', ...)`` or ``name.__dict__.update(...)``)
    is a binding form too, and a module-scope ``globals()``, ``locals()`` or
    no-argument ``vars()`` subscript write may bind any name; the same write
    inside a function or class body binds that scope's namespace, not the
    module. A write through a same-file alias of the module (``import module
    as alias``) is the same attribute write and counts the same way.
    """
    attribute_names = {name} | _module_aliases(tree, name)
    forms: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name == name:
                forms.append("def name")
            arguments = node.args
            declared = [
                *arguments.posonlyargs,
                *arguments.args,
                *arguments.kwonlyargs,
            ]
            if arguments.vararg is not None:
                declared.append(arguments.vararg)
            if arguments.kwarg is not None:
                declared.append(arguments.kwarg)
            if any(argument.arg == name for argument in declared):
                forms.append("parameter")
        elif isinstance(node, ast.Lambda):
            arguments = node.args
            declared = [
                *arguments.posonlyargs,
                *arguments.args,
                *arguments.kwonlyargs,
            ]
            if arguments.vararg is not None:
                declared.append(arguments.vararg)
            if arguments.kwarg is not None:
                declared.append(arguments.kwarg)
            if any(argument.arg == name for argument in declared):
                forms.append("parameter")
        elif isinstance(node, ast.ClassDef) and node.name == name:
            forms.append("class name")
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            if name in _target_names(node.target):
                forms.append("for target")
        elif isinstance(node, ast.withitem):
            if node.optional_vars is not None and name in _target_names(
                node.optional_vars
            ):
                forms.append("with-as")
        elif isinstance(node, ast.NamedExpr):
            if isinstance(node.target, ast.Name) and node.target.id == name:
                forms.append("walrus")
        elif isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            for generator in node.generators:
                if name in _target_names(generator.target):
                    forms.append("comprehension target")
        elif isinstance(node, ast.ExceptHandler) and node.name == name:
            forms.append("except-as")
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if not (
                    isinstance(target, ast.Name) and target.id == name
                ) and name in _target_names(target):
                    forms.append("unpacking")
                if _attribute_write_target(target, attribute_names):
                    forms.append("attribute write")
                if _dynamic_namespace_target(target, parents):
                    forms.append("dynamic namespace write")
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            target = node.target
            if isinstance(target, ast.Name) and target.id == name:
                if isinstance(node, ast.AugAssign):
                    forms.append("augassign")
            elif _attribute_write_target(target, attribute_names):
                forms.append("attribute write")
            if _dynamic_namespace_target(target, parents):
                forms.append("dynamic namespace write")
        elif isinstance(node, ast.Call):
            if _setattr_write(node, attribute_names):
                forms.append("setattr write")
            if _dict_update_write(node, attribute_names):
                forms.append("dict update write")
            if _dynamic_namespace_call_write(node, parents, sys_modules):
                forms.append("dynamic namespace write")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                bound = alias.asname or alias.name.split(".")[0]
                if bound != name:
                    continue
                if (
                    name == "helpers"
                    and alias.name == "helpers"
                    and alias.asname in (None, "helpers")
                ):
                    continue
                forms.append("import binding")
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == "*":
                    # A star import may bind any name, so it disproves every
                    # allow-list in this file.
                    forms.append("star import")
                    continue
                if (alias.asname or alias.name) != name:
                    continue
                if (
                    name == "CHILD_PYTHON"
                    and node.module == "helpers"
                    and alias.name == "CHILD_PYTHON"
                    and alias.asname in (None, "CHILD_PYTHON")
                ):
                    continue
                forms.append("import binding")
        elif isinstance(node, ast.MatchAs) and node.name == name:
            forms.append("match-as")
        elif isinstance(node, ast.MatchStar) and node.name == name:
            forms.append("match-star")
        elif isinstance(node, ast.MatchMapping) and node.rest == name:
            forms.append("match-rest")
    return forms


def _child_python_established(tree: ast.AST, helpers_raw: bool) -> bool:
    """True when the file supplies the bare name itself: an allow-listed
    ``from helpers import CHILD_PYTHON``, or a same-file assignment whose
    value is a provably accepted absolute form. A star import establishes
    nothing the scan can see."""
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "helpers":
            for alias in node.names:
                if (alias.name == "CHILD_PYTHON"
                        and alias.asname in (None, "CHILD_PYTHON")):
                    return True
    return any(
        _is_accepted_absolute(value, helpers_raw=helpers_raw)
        for value in _assigned_values(tree, "CHILD_PYTHON")
    )


def _helpers_module_imported(tree: ast.AST) -> bool:
    """True when the file binds the literal name ``helpers`` to its module."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if (alias.name == "helpers"
                        and alias.asname in (None, "helpers")):
                    return True
    return False


def _position(node: ast.AST) -> tuple[int, int]:
    """Source position, so two statements on one line still order correctly."""
    return (node.lineno, node.col_offset)


def _env_update_values(
    scope: ast.AST, name: str, before: tuple[int, int]
) -> list[ast.AST]:
    """Values merged into ``name`` by ``.update(...)``, ``|=`` or a subscript
    write before a launch.

    ``env = os.environ.copy()`` then ``env.update({...})``, ``env |= {...}``,
    or ``env['PATH'] += ...`` is a common way to assemble a child environment
    without ever rebinding the name; the merge values are the only place the
    raw spelling can appear. ``before`` is the call's position, so a mutation
    on the call's own line still orders by column.
    """
    if isinstance(scope, ast.Lambda):
        statements: list[ast.AST] = [scope.body]
    else:
        body = getattr(scope, "body", [])
        statements = body if isinstance(body, list) else [body]
    found: list[ast.AST] = []
    for statement in statements:
        stack = [statement]
        while stack:
            current = stack.pop()
            if isinstance(
                current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
            ):
                continue
            if (
                isinstance(current, ast.Call)
                and isinstance(current.func, ast.Attribute)
                and current.func.attr == "update"
                and isinstance(current.func.value, ast.Name)
                and current.func.value.id == name
                and _position(current) < before
            ):
                for argument in current.args:
                    found.extend(
                        argument.values
                        if isinstance(argument, ast.Dict)
                        else [argument]
                    )
                for keyword in current.keywords:
                    found.extend(
                        keyword.value.values
                        if isinstance(keyword.value, ast.Dict)
                        else [keyword.value]
                    )
            elif (
                isinstance(current, ast.Call)
                and isinstance(current.func, ast.Attribute)
                and current.func.attr == "setdefault"
                and isinstance(current.func.value, ast.Name)
                and current.func.value.id == name
                and _position(current) < before
            ):
                # setdefault writes its value when the key is absent, which
                # the scan cannot rule out; a call-result value is not
                # followed.
                default = _call_argument(current, 1, "default")
                if default is not None:
                    found.append(default)
            elif (
                isinstance(current, ast.AugAssign)
                and isinstance(current.op, ast.BitOr)
                and isinstance(current.target, ast.Name)
                and current.target.id == name
                and _position(current) < before
            ):
                found.extend(
                    current.value.values
                    if isinstance(current.value, ast.Dict)
                    else [current.value]
                )
            elif (
                isinstance(current, ast.AugAssign)
                and isinstance(current.target, ast.Subscript)
                and isinstance(current.target.value, ast.Name)
                and current.target.value.id == name
                and _position(current) < before
            ):
                found.append(current.value)
            stack.extend(ast.iter_child_nodes(current))
    return found


def _loop_bindings(scope: ast.AST, name: str) -> list[tuple[ast.AST, ast.AST]]:
    """(iterable, anchor) for loop and comprehension targets binding ``name``.

    The element value is unknown, so binding the name to the iterable is the
    conservative approximation; it catches a tuple/list of raw values. The
    iterable is evaluated in the scope containing the loop or comprehension,
    so the loop node is the anchor.
    """
    if isinstance(scope, ast.Lambda):
        statements: list[ast.AST] = [scope.body]
    else:
        body = getattr(scope, "body", [])
        statements = body if isinstance(body, list) else [body]
    found: list[tuple[ast.AST, ast.AST]] = []
    for statement in statements:
        stack = [statement]
        while stack:
            current = stack.pop()
            if isinstance(
                current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
            ):
                continue
            if isinstance(current, (ast.For, ast.AsyncFor, ast.comprehension)):
                if name in _target_names(current.target):
                    found.append((current.iter, current))
            stack.extend(ast.iter_child_nodes(current))
    return found


def _parameter_default(scope: ast.AST, name: str) -> ast.AST | None:
    """The default expression binding parameter ``name`` in ``scope``, if any."""
    if not isinstance(
        scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
    ):
        return None
    arguments = scope.args
    positional = [*arguments.posonlyargs, *arguments.args]
    first_default = len(positional) - len(arguments.defaults)
    for index, argument in enumerate(positional):
        if argument.arg == name and index >= first_default:
            return arguments.defaults[index - first_default]
    for argument, default in zip(arguments.kwonlyargs, arguments.kw_defaults):
        if argument.arg == name:
            return default
    return None


def _bindings_for_name(
    name: str, call: ast.AST, parents: dict[ast.AST, ast.AST]
) -> list[tuple[ast.AST, ast.AST]]:
    """(value, anchor) for every binding of ``name`` in the scope chain.

    Assignments, annotated assignments and walrus targets bind a value.
    A parameter default binds the parameter inside the function when the
    caller omits the argument, so it counts too; it is evaluated in the
    function's ENCLOSING scope, so it is anchored at the function definition,
    while an assignment is anchored at the launch call. Container mutations
    (subscript assignments, ``+=`` with a list/tuple literal, and
    ``.insert``/``.append``/``.extend``/``.remove``) are inspected separately
    by ``_container_mutation_values``. Conservative by design: a raw binding
    in any branch is a violation even when another branch binds the name to
    CHILD_PYTHON. A false positive costs one conversion; a false negative
    costs the class.
    """
    found: list[tuple[ast.AST, ast.AST]] = []
    for scope in _enclosing_scopes(call, parents):
        for node in _assignments_in_scope(scope):
            if _assigned_to_name(node, name):
                found.append((node.value, call))  # type: ignore[attr-defined]
        default = _parameter_default(scope, name)
        if default is not None:
            found.append((default, scope))
        found.extend(_loop_bindings(scope, name))
    return found


def _function_body_values(call: ast.AST, tree: ast.AST) -> list[ast.AST]:
    """Assignments and returns of a same-file function called by ``call``."""
    if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)):
        return []
    definitions = [
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == call.func.id
    ]
    if not definitions:
        return []
    body: list[ast.AST] = []
    for node in _assignments_in_scope(definitions[-1]):
        body.append(node.value)  # type: ignore[attr-defined]
    for node in ast.walk(definitions[-1]):
        if isinstance(node, ast.Return) and node.value is not None:
            body.append(node.value)
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "update"
            and isinstance(node.func.value, ast.Name)
        ):
            # env.update({...}) inside a same-file env helper.
            for argument in node.args:
                body.extend(
                    argument.values
                    if isinstance(argument, ast.Dict)
                    else [argument]
                )
            for keyword in node.keywords:
                body.extend(
                    keyword.value.values
                    if isinstance(keyword.value, ast.Dict)
                    else [keyword.value]
                )
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "setdefault"
            and isinstance(node.func.value, ast.Name)
        ):
            # env.setdefault(key, value) inside a same-file env helper.
            default = _call_argument(node, 1, "default")
            if default is not None:
                body.append(default)
        elif (
            isinstance(node, ast.AugAssign)
            and isinstance(node.op, ast.BitOr)
            and isinstance(node.target, ast.Name)
        ):
            # env |= {...} inside a same-file env helper.
            body.extend(
                node.value.values
                if isinstance(node.value, ast.Dict)
                else [node.value]
            )
    return body


def _same_file_function(
    name: str, tree: ast.AST
) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    """The last same-file definition named ``name``, or None."""
    definitions = [
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == name
    ]
    return definitions[-1] if definitions else None


def _call_parameter_arguments(
    call: ast.Call, definition: ast.FunctionDef | ast.AsyncFunctionDef
) -> dict[str, list[ast.AST]]:
    """Call-site expressions by the helper parameter they bind.

    Spreads are not followed: ``*args``/``**kwargs`` make the mapping
    ambiguous, so the caller gets an empty map.
    """
    if any(isinstance(argument, ast.Starred) for argument in call.args):
        return {}
    if any(keyword.arg is None for keyword in call.keywords):
        return {}
    arguments = definition.args
    positional = [
        argument.arg
        for argument in (*arguments.posonlyargs, *arguments.args)
    ]
    mapping: dict[str, list[ast.AST]] = {}
    for index, argument in enumerate(call.args):
        if index < len(positional):
            mapping.setdefault(positional[index], []).append(argument)
    for keyword in call.keywords:
        if keyword.arg is not None:
            mapping.setdefault(keyword.arg, []).append(keyword.value)
    return mapping


def _enclosing_parameter_arguments(
    name: str, call: ast.AST, parents: dict[ast.AST, ast.AST], tree: ast.AST
) -> list[ast.AST]:
    """Call-site expressions bound to an env parameter of the enclosing helper.

    The launch's ``env=`` value is a parameter here, so the value comes from
    the callers of the helper that contains the launch. Direct Name calls
    only; spreads and defaults are not followed, matching the launch-program
    flow.
    """
    for scope in _enclosing_scopes(call, parents):
        if not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        arguments = scope.args
        positional = [
            argument.arg
            for argument in (*arguments.posonlyargs, *arguments.args)
        ]
        keyword = {argument.arg for argument in arguments.kwonlyargs}
        if name not in set(positional) | keyword:
            continue
        found: list[ast.AST] = []
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == scope.name
            ):
                continue
            found.extend(
                _call_parameter_arguments(node, scope).get(name, ()))
        return found
    return []


def _env_values(
    env: ast.AST | None, call: ast.Call, parents: dict[ast.AST, ast.AST], tree: ast.AST
) -> list[tuple[ast.AST, ast.AST]]:
    """(value, anchor) expressions that supply a launch's environment.

    The anchor is where the value's names resolve: the launch call for
    helper-body values, and the call-site argument node itself for an
    argument forwarded through a helper, so a caller-local name is resolved
    in the caller's scope rather than the helper's. Helper-scope mutations
    are combined with the forwarded arguments, never replaced by them.
    """
    if env is None:
        return []
    if isinstance(env, ast.Dict):
        return [(value, call) for value in env.values]
    if isinstance(env, ast.Call) and isinstance(env.func, ast.Name):
        body = _function_body_values(env, tree)
        if body:
            definition = _same_file_function(env.func.id, tree)
            mapping = (
                _call_parameter_arguments(env, definition)
                if definition is not None else {}
            )
            expanded: list[tuple[ast.AST, ast.AST]] = []
            for value in body:
                if isinstance(value, ast.Name) and value.id in mapping:
                    expanded.extend(
                        (argument, argument) for argument in mapping[value.id])
                else:
                    expanded.append((value, call))
            return expanded
    if isinstance(env, ast.Name):
        from_parameter = [
            (argument, argument)
            for argument in _enclosing_parameter_arguments(
                env.id, call, parents, tree)
        ]
        mutations: list[ast.AST] = []
        call_position = _position(call)
        for scope in _enclosing_scopes(call, parents):
            plain = [
                node
                for node in _assignments_in_scope(scope)
                if _assigned_to_name(node, env.id)
                and _position(node) < call_position
            ]
            mutations.extend(
                node.value  # type: ignore[attr-defined]
                for node in _assignments_in_scope(scope)
                if _subscribed_to_name(node, env.id)
                and _position(node) < call_position
            )
            mutations.extend(_env_update_values(scope, env.id, call_position))
            if plain:
                # A rebinding starts a new mapping; mutations seen so far all
                # apply to this object, so stop at this scope. EVERY plain
                # assignment is a source: an if/else can bind the mapping on
                # more than one path and the highest line is not the only one
                # that can run. A helper call binding is expanded through its
                # same-file body.
                bindings = [
                    node.value  # type: ignore[attr-defined]
                    for node in sorted(plain, key=lambda item: item.lineno)
                ]
                values = [
                    value
                    for binding in bindings
                    for value in (binding, *_function_body_values(binding, tree))
                ]
                return [
                    *from_parameter,
                    *((value, call) for value in values),
                    *((mutation, call) for mutation in mutations),
                ]
        if mutations:
            # Mutations do not rebind: an inner raw-less update must not hide
            # an outer raw mutation on the same mapping.
            return [
                *from_parameter,
                *((mutation, call) for mutation in mutations),
            ]
        only = [
            node
            for scope in _enclosing_scopes(call, parents)
            for node in _assignments_in_scope(scope)
            if _assigned_to_name(node, env.id)
        ]
        if len(only) == 1:
            value = only[0].value  # type: ignore[attr-defined]
            return [
                *from_parameter,
                (value, call),
                *((body, call) for body in _function_body_values(value, tree)),
            ]
        if from_parameter:
            return from_parameter
    return [(env, call)]


def _is_environ_expression(node: ast.AST) -> bool:
    """``os.environ`` or a bare ``environ`` Name."""
    if isinstance(node, ast.Attribute):
        return (
            node.attr == "environ"
            and isinstance(node.value, ast.Name)
            and node.value.id == "os"
        )
    return isinstance(node, ast.Name) and node.id == "environ"


def _environ_subscript(node: ast.AST) -> bool:
    """True for a string-keyed ``os.environ[...]`` or ``environ[...]``."""
    if not isinstance(node, ast.Subscript):
        return False
    if not (
        isinstance(node.slice, ast.Constant)
        and isinstance(node.slice.value, str)
    ):
        return False
    return _is_environ_expression(node.value)


def _is_setenv_call(node: ast.Call) -> bool:
    return isinstance(node.func, ast.Attribute) and node.func.attr == "setenv"


def _is_putenv_call(node: ast.Call) -> bool:
    return (
        isinstance(node.func, ast.Attribute)
        and node.func.attr == "putenv"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "os"
    )


def _is_environ_setdefault_call(node: ast.Call) -> bool:
    return (
        isinstance(node.func, ast.Attribute)
        and node.func.attr == "setdefault"
        and (
            (
                isinstance(node.func.value, ast.Attribute)
                and node.func.value.attr == "environ"
                and isinstance(node.func.value.value, ast.Name)
                and node.func.value.value.id == "os"
            )
            or (
                isinstance(node.func.value, ast.Name)
                and node.func.value.id == "environ"
            )
        )
    )


def _call_argument(
        node: ast.Call, position: int, keyword: str) -> ast.AST | None:
    """An argument by position, else by keyword.

    ``monkeypatch.setenv`` accepts ``name=``/``value=``; the built-in
    ``os.putenv`` and ``dict.setdefault`` are positional-only, so their
    keyword spellings are parsed but unreachable at runtime.
    """
    if len(node.args) > position:
        return node.args[position]
    keywords = {k.arg: k.value for k in node.keywords if k.arg}
    return keywords.get(keyword)


def _process_env_raw_nodes(
    node: ast.AST,
    module_names: set[str],
    exec_names: set[str],
    parents: dict[ast.AST, ast.AST],
    child_python_raw: bool = False,
    helpers_raw: bool = False,
) -> list[ast.AST]:
    """Raw interpreter references written into the PROCESS environment.

    A child inherits ``os.environ``, so ``os.environ['PATH'] = ...`` and
    ``monkeypatch.setenv(...)``/``os.putenv(...)`` recreate the same child-PATH
    bug as an explicit ``env=`` mapping. Any string key qualifies: a raw
    reference in the value is the condition, not the key name.
    """
    anchor: ast.AST | None = None
    value: ast.AST | None = None
    if isinstance(node, ast.Assign):
        if any(_environ_subscript(target) for target in node.targets):
            anchor, value = node, node.value
    elif isinstance(node, ast.AugAssign):
        if _environ_subscript(node.target):
            anchor, value = node, node.value
        elif (
            isinstance(node.op, ast.BitOr)
            and _is_environ_expression(node.target)
        ):
            # ``os.environ |= {...}`` merges the values into the inherited
            # environment, the same hazard as a subscript write. A literal
            # container, a same-file Name and an expression carrying the
            # token are judged; a call result is the documented residual.
            anchor, value = node, node.value
    elif isinstance(node, ast.AnnAssign):
        if node.value is not None and _environ_subscript(node.target):
            anchor, value = node, node.value
    elif isinstance(node, ast.Call):
        if _is_setenv_call(node) or _is_putenv_call(node):
            key = _call_argument(node, 0, "name")
            candidate = _call_argument(node, 1, "value")
        elif _is_environ_setdefault_call(node):
            key = _call_argument(node, 0, "key")
            candidate = _call_argument(node, 1, "default")
        else:
            key = candidate = None
        if (
            isinstance(key, ast.Constant)
            and isinstance(key.value, str)
            and candidate is not None
        ):
            anchor, value = node, candidate
    if anchor is None or value is None:
        return []
    return _disallowed_raw(
        value,
        module_names,
        exec_names,
        parents,
        anchor,
        child_python_raw=child_python_raw,
        helpers_raw=helpers_raw,
    )


def _launch_keywords(call: ast.Call) -> dict[str, ast.AST]:
    """Keyword values, including a literal ``**`` dict spread.

    A ``**{'args': ..., 'executable': ...}`` spread with constant string keys
    is the same launch as the exploded keywords. A non-literal spread
    (``**kwargs``, a name, a call) is not read.
    """
    keywords = {k.arg: k.value for k in call.keywords if k.arg}
    for keyword in call.keywords:
        if keyword.arg is not None:
            continue
        value = keyword.value
        if not isinstance(value, ast.Dict):
            continue
        for key, item in zip(value.keys, value.values):
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                keywords.setdefault(key.value, item)
    return keywords


def _program_expression(call: ast.Call) -> tuple[ast.AST | None, str]:
    keywords = _launch_keywords(call)
    if "executable" in keywords:
        executable = keywords["executable"]
        # A literal None is the documented "use argv[0]" value, not a
        # program: it must not suppress the args scan.
        if not (
            isinstance(executable, ast.Constant) and executable.value is None
        ):
            return executable, "executable"
    # asyncio.create_subprocess_exec names its first parameter ``program``;
    # asyncio.create_subprocess_shell names it ``cmd``; every other modelled
    # launch takes it positionally or through args=.
    program = keywords.get("program") or (
        call.args[0] if call.args else keywords.get("args"))
    if program is None:
        program = keywords.get("cmd")
    return program, "positional"


def _program_values(program: ast.AST) -> list[ast.AST]:
    """Every argv expression to inspect; element 0 is the program.

    A raw interpreter reference anywhere in a literal argv can reach the
    interpreter (for example ``["bash", "-c", f"{sys.executable} run.py"]``),
    so all elements are scanned while element 0 keeps the program semantics.
    """
    if isinstance(program, (ast.List, ast.Tuple)):
        return list(program.elts)
    return [program]


def _program_binding_statements(
    call: ast.Call, parents: dict[ast.AST, ast.AST]
) -> list[ast.AST]:
    """Assignments that supply the launch's program-position reads.

    The launch scan resolves every Name in the program expression (and in
    the positional argv when ``executable=`` carries the program) through
    the enclosing scope chain. Python resolves a name in the innermost scope
    that binds it, so only that scope's assignments are the read the launch
    makes; an outer same-spelling binding is shadowed and stays its own
    definition-site finding. A parameter default or loop target in the
    nearest binding scope is not an assignment statement and supplies no
    statement to suppress. Callers collect this only for a target whose
    scan produced a finding: an ACCEPTED read leaves nothing to duplicate.
    """
    keywords = _launch_keywords(call)
    program, origin = _program_expression(call)
    targets: list[ast.AST] = []
    if program is not None:
        targets.append(program)
    if origin == "executable":
        args_program = call.args[0] if call.args else keywords.get("args")
        if args_program is not None:
            targets.append(args_program)
    statements: list[ast.AST] = []
    for target in targets:
        for value in _program_values(target):
            for child in ast.walk(value):
                if isinstance(child, ast.Name):
                    statements.extend(
                        _nearest_binding_scope_assignments(
                            child.id, call, parents))
    return statements


def _nearest_binding_scope_assignments(
    name: str, launch: ast.AST, parents: dict[ast.AST, ast.AST]
) -> list[ast.AST]:
    """Assignments to ``name`` in the innermost scope that binds it."""
    for scope in _enclosing_scopes(launch, parents):
        assignments = [
            statement
            for statement in _assignments_in_scope(scope)
            if _assigned_to_name(statement, name)
        ]
        if assignments:
            return assignments
        if _parameter_default(scope, name) is not None:
            return []
        if _loop_bindings(scope, name):
            return []
    return []


def _returned_program_values(
        value: ast.AST, tree: ast.AST) -> list[tuple[ast.AST, ast.AST]]:
    """(expression, anchor) pairs from a same-file helper call.

    ``subprocess.run([_interpreter(), ...])`` hides the interpreter behind a
    call that a Name scan cannot resolve. The helper's own-scope ``return``
    values are inspected instead. Each value carries the node IN THE HELPER'S
    SCOPE that supplies it -- the ``Return`` for a compound expression, the
    assignment for an expanded local Name -- so a bare Name inside the
    expression resolves through the helper's scopes, never the caller's;
    anchoring at the launch call would read an unrelated caller binding.

    A call WITH arguments is resolved too. A parameter bound at the call site
    is substituted only when it IS the returned program element (the first
    element of a list/tuple, else the expression), and the call-site argument
    is its own anchor so its names resolve in the CALLER's scope. Keywords are
    mapped by ``_call_parameter_arguments``. A ``*``/``**`` spread (whose map
    is empty), a default the call omits, a parameter inside a larger
    expression (``return [prefix + prog, ...]``), a returned global Name, an
    attribute-held local, methods, lambdas and other-module functions are
    residuals named in the module docstring.
    """
    if not (isinstance(value, ast.Call) and isinstance(value.func, ast.Name)):
        return []
    definitions = [
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == value.func.id
    ]
    if not definitions:
        return []
    function = definitions[-1]
    mapping = _call_parameter_arguments(value, function)
    if (value.args or value.keywords) and not mapping:
        return []
    expanded: list[tuple[ast.AST, ast.AST]] = []
    for node in _scope_nodes(function):
        if not (isinstance(node, ast.Return) and node.value is not None):
            continue
        if isinstance(node.value, ast.Name):
            expanded.extend(
                (assignment.value, assignment)
                for assignment in _assignments_in_scope(function)
                if _assigned_to_name(assignment, node.value.id)
            )
            if node.value.id in mapping:
                expanded.extend(
                    (argument, argument)
                    for argument in mapping[node.value.id])
            continue
        expanded.append((node.value, node))
        program = _program_element(node.value)
        if isinstance(program, ast.Name) and program.id in mapping:
            expanded.extend(
                (argument, argument) for argument in mapping[program.id])
    return expanded


def _is_fixture_decorator(node: ast.AST) -> bool:
    """``@pytest.fixture``, ``@fixture`` or a call of either."""
    target = node.func if isinstance(node, ast.Call) else node
    if isinstance(target, ast.Attribute):
        return target.attr == "fixture"
    return isinstance(target, ast.Name) and target.id == "fixture"


def _fixture_definitions(tree: ast.AST) -> dict[str, ast.AST]:
    """Same-file fixture-decorated functions by name, computed once per tree.

    The walk is memoized on the parsed Module because the raw scan asks this
    question for every resolved Name.
    """
    cached = getattr(tree, "_pact_fixture_definitions", None)
    if cached is not None:
        return cached
    defined: dict[str, ast.AST] = {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if any(
            _is_fixture_decorator(decorator)
            for decorator in node.decorator_list
        ):
            defined[node.name] = node
    setattr(tree, "_pact_fixture_definitions", defined)
    return defined


def _fixture_return_values(
    name: str,
    call: ast.AST,
    parents: dict[ast.AST, ast.AST],
    tree: ast.AST,
) -> list[tuple[ast.AST, ast.AST]]:
    """(expression, anchor) from a same-file fixture supplying a parameter.

    A pytest test parameter named ``name`` is bound by pytest from a same-file
    ``FunctionDef`` of that name decorated as a fixture. That fixture's
    own-scope ``return`` expressions are inspected the way a helper call's
    are, each anchored at its ``Return`` so names resolve in the FIXTURE's
    scope. Only a parameter of an enclosing function qualifies; a plain local
    named like a fixture is not a pytest injection. A fixture injected under
    another name (``@pytest.fixture(name=...)``), an indirect fixture, and a
    return that is an attribute or an unresolvable global are residuals.
    """
    if not isinstance(call, ast.AST):
        return []
    is_parameter = False
    for scope in _enclosing_scopes(call, parents):
        if not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        arguments = scope.args
        declared = [
            *arguments.posonlyargs,
            *arguments.args,
            *arguments.kwonlyargs,
        ]
        if arguments.vararg is not None:
            declared.append(arguments.vararg)
        if arguments.kwarg is not None:
            declared.append(arguments.kwarg)
        if any(argument.arg == name for argument in declared):
            is_parameter = True
            break
    if not is_parameter:
        return []
    function = _fixture_definitions(tree).get(name)
    if function is None:
        return []
    expanded: list[tuple[ast.AST, ast.AST]] = []
    for node in _scope_nodes(function):
        if not (isinstance(node, ast.Return) and node.value is not None):
            continue
        if isinstance(node.value, ast.Name):
            expanded.extend(
                (assignment.value, assignment)
                for assignment in _assignments_in_scope(function)
                if _assigned_to_name(assignment, node.value.id)
            )
        else:
            expanded.append((node.value, node))
    return expanded


def _scope_nodes(scope: ast.AST):
    """Every node executed by this scope, not by a nested function."""
    if isinstance(scope, ast.Lambda):
        statements: list[ast.AST] = [scope.body]
    else:
        body = getattr(scope, "body", [])
        statements = body if isinstance(body, list) else [body]
    for statement in statements:
        stack = [statement]
        while stack:
            current = stack.pop()
            if isinstance(
                current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
            ):
                continue
            yield current
            stack.extend(ast.iter_child_nodes(current))


_CONTAINER_MUTATION_METHODS = ("insert", "append", "extend", "remove")


def _container_name(value: ast.AST) -> str | None:
    """The Name whose container a program expression reads, if any.

    Covers a bare Name, a starred element (``[*cmd]``) and a subscript
    (``cmd[0:]``), including their nesting.
    """
    if isinstance(value, ast.Name):
        return value.id
    if isinstance(value, ast.Starred):
        return _container_name(value.value)
    if isinstance(value, ast.Subscript):
        return _container_name(value.value)
    return None


def _container_mutation_values(
    name: str,
    call: ast.AST,
    parents: dict[ast.AST, ast.AST],
) -> list[tuple[ast.AST, ast.AST]]:
    """(value, anchor) pairs written into a program container before ``call``.

    Covers ``cmd[i] = ...`` / ``cmd[i] += ...`` at any index, ``cmd += [...]``
    with a list/tuple literal, and ``cmd.insert/append/extend/remove(...)`` in
    the enclosing scope chain before the call's source position. Mutations
    through another local, an attribute-held container, a nested function, or
    after the call are not resolved.
    """
    found: list[tuple[ast.AST, ast.AST]] = []
    call_position = (call.lineno, call.col_offset)
    for scope in _enclosing_scopes(call, parents):
        for statement in _scope_nodes(scope):
            position = (
                getattr(statement, "lineno", call.lineno),
                getattr(statement, "col_offset", call.col_offset),
            )
            if position >= call_position:
                continue
            if isinstance(statement, ast.Assign):
                if any(
                    isinstance(target, ast.Subscript)
                    and isinstance(target.value, ast.Name)
                    and target.value.id == name
                    for target in statement.targets
                ):
                    found.append((statement.value, statement))
            elif isinstance(statement, (ast.AnnAssign, ast.AugAssign)):
                target = statement.target
                if (
                    isinstance(target, ast.Subscript)
                    and isinstance(target.value, ast.Name)
                    and target.value.id == name
                    and statement.value is not None
                ):
                    found.append((statement.value, statement))
                elif (
                    isinstance(statement, ast.AugAssign)
                    and isinstance(target, ast.Name)
                    and target.id == name
                    and isinstance(statement.value, (ast.List, ast.Tuple))
                ):
                    found.append((statement.value, statement))
            elif (
                isinstance(statement, ast.Call)
                and isinstance(statement.func, ast.Attribute)
                and statement.func.attr in _CONTAINER_MUTATION_METHODS
                and isinstance(statement.func.value, ast.Name)
                and statement.func.value.id == name
            ):
                for argument in statement.args:
                    found.append((argument, statement))
    return found


_CONTAINER_EMPTY = "empty"
_CONTAINER_NONEMPTY = "nonempty"
_CONTAINER_UNKNOWN = "unknown"


def _zero_subscript_target(target: ast.AST, name: str) -> bool:
    """``name[0]`` as an assignment target."""
    return (
        isinstance(target, ast.Subscript)
        and isinstance(target.value, ast.Name)
        and target.value.id == name
        and isinstance(target.slice, ast.Constant)
        and target.slice.value == 0
    )


def _container_literal_state(value: ast.AST | None) -> str:
    """Provable emptiness after a rebinding: a literal's element count."""
    if isinstance(value, (ast.List, ast.Tuple)):
        return _CONTAINER_EMPTY if not value.elts else _CONTAINER_NONEMPTY
    return _CONTAINER_UNKNOWN


def _container_state_after(
    name: str,
    statement: ast.AST,
    state: str,
    found: list[tuple[ast.AST, ast.AST]],
) -> str:
    """Advance the empty/nonempty/unknown state for one statement.

    A value is appended to ``found`` when the statement supplies argv[0]:
    always for an ``insert(0, ...)`` or a ``name[0]`` write, and for
    ``append``/``extend``/``+=`` only when the state BEFORE the mutation
    proves the container was empty.
    """
    if isinstance(statement, ast.Assign):
        targets = statement.targets
        if any(
            isinstance(target, ast.Name) and target.id == name
            for target in targets
        ):
            return _container_literal_state(statement.value)
        if any(_zero_subscript_target(target, name) for target in targets):
            found.append((statement.value, statement))
            return _CONTAINER_NONEMPTY
        if any(
            isinstance(target, ast.Subscript)
            and isinstance(target.value, ast.Name)
            and target.value.id == name
            for target in targets
        ):
            return _CONTAINER_NONEMPTY
        return state
    if isinstance(statement, ast.AnnAssign):
        if statement.value is None:
            return state
        if isinstance(statement.target, ast.Name) and statement.target.id == name:
            return _container_literal_state(statement.value)
        if _zero_subscript_target(statement.target, name):
            found.append((statement.value, statement))
            return _CONTAINER_NONEMPTY
        if (
            isinstance(statement.target, ast.Subscript)
            and isinstance(statement.target.value, ast.Name)
            and statement.target.value.id == name
        ):
            return _CONTAINER_NONEMPTY
        return state
    if isinstance(statement, ast.AugAssign):
        target = statement.target
        if isinstance(target, ast.Name) and target.id == name:
            if (
                isinstance(statement.op, ast.Add)
                and isinstance(statement.value, (ast.List, ast.Tuple))
            ):
                if state == _CONTAINER_EMPTY and statement.value.elts:
                    found.append((statement.value.elts[0], statement))
                return (
                    _CONTAINER_NONEMPTY
                    if statement.value.elts
                    else state
                )
            # Any other in-place op can change or empty the contents.
            return _CONTAINER_UNKNOWN
        if _zero_subscript_target(target, name):
            found.append((statement.value, statement))
            return _CONTAINER_NONEMPTY
        if (
            isinstance(target, ast.Subscript)
            and isinstance(target.value, ast.Name)
            and target.value.id == name
        ):
            return _CONTAINER_NONEMPTY
        return state
    if (
        isinstance(statement, ast.Call)
        and isinstance(statement.func, ast.Attribute)
        and isinstance(statement.func.value, ast.Name)
        and statement.func.value.id == name
    ):
        attribute = statement.func.attr
        if (
            attribute == "insert"
            and len(statement.args) >= 2
            and isinstance(statement.args[0], ast.Constant)
            and statement.args[0].value == 0
        ):
            found.append((statement.args[1], statement))
            return _CONTAINER_NONEMPTY
        if attribute == "append" and statement.args:
            if state == _CONTAINER_EMPTY:
                found.append((statement.args[0], statement))
            return _CONTAINER_NONEMPTY
        if attribute == "extend" and statement.args:
            argument = statement.args[0]
            if isinstance(argument, (ast.List, ast.Tuple)):
                if state == _CONTAINER_EMPTY and argument.elts:
                    found.append((argument.elts[0], statement))
                return (
                    _CONTAINER_NONEMPTY if argument.elts else state)
            return (
                _CONTAINER_NONEMPTY
                if state == _CONTAINER_NONEMPTY
                else _CONTAINER_UNKNOWN)
        if attribute == "clear":
            return _CONTAINER_EMPTY
        if attribute in ("remove", "pop", "sort", "reverse"):
            # These can change or remove argv[0]; a later append must not be
            # read as supplying index 0.
            return _CONTAINER_UNKNOWN
        return state
    return state


def _container_program_mutation_values(
    name: str,
    call: ast.AST,
    parents: dict[ast.AST, ast.AST],
) -> list[tuple[ast.AST, ast.AST]]:
    """(value, anchor) pairs written into argv[0] of ``name`` before ``call``.

    A container provably EMPTY before a mutation takes argv[0] from that
    mutation's first element, so ``argv = []; argv.append(x)`` supplies
    ``x``, as do ``extend([x, ...])`` and ``+= [x, ...]`` with elements on
    an empty container; ``insert(0, ...)`` and ``name[0] =`` always supply
    index 0. The state is tracked per enclosing scope in source order and a
    scope starts UNKNOWN, so a mutation is never attributed to a binding
    outside the scope being read. ``clear`` returns to empty; ``pop``,
    ``remove``, ``sort`` and ``reverse`` make argv[0] unprovable. Positions
    after the call are not read.
    """
    found: list[tuple[ast.AST, ast.AST]] = []
    call_position = (call.lineno, call.col_offset)

    def order(node: ast.AST) -> tuple[int, int]:
        # Context nodes (Load/Store) carry no position; they are inert here.
        return (getattr(node, "lineno", 0), getattr(node, "col_offset", 0))

    for scope in _enclosing_scopes(call, parents):
        state = _CONTAINER_UNKNOWN
        for statement in sorted(_scope_nodes(scope), key=order):
            if order(statement) >= call_position:
                continue
            state = _container_state_after(name, statement, state, found)
    return found


def _add_operands(node: ast.AST) -> list[ast.AST]:
    """The operands of a nested Add chain, in source order."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return [*_add_operands(node.left), *_add_operands(node.right)]
    return [node]


def _shebang_raw_nodes(
    node: ast.AST,
    module_names: set[str],
    exec_names: set[str],
    parents: dict[ast.AST, ast.AST],
    child_python_raw: bool = False,
    helpers_raw: bool = False,
) -> list[ast.AST]:
    """Raw interpreter references interpolated after a literal ``#!`` in text."""
    if isinstance(node, ast.JoinedStr):
        values = node.values
        if not values:
            return []
        first = values[0]
        starts = (
            isinstance(first, ast.Constant)
            and isinstance(first.value, str)
            and first.value.startswith("#!")
        )
        if not starts:
            return []
        found: list[ast.AST] = []
        for value in values[1:]:
            if isinstance(value, ast.FormattedValue):
                found.extend(
                    _disallowed_raw(
                        value.value,
                        module_names,
                        exec_names,
                        parents,
                        node,
                        child_python_raw=child_python_raw,
                        helpers_raw=helpers_raw,
                    )
                )
        return found
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        operands = _add_operands(node)
        prefix = ""
        index = 0
        while index < len(operands):
            operand = operands[index]
            if (isinstance(operand, ast.Constant)
                    and isinstance(operand.value, str)):
                prefix += operand.value
                index += 1
                continue
            break
        if prefix.startswith("#!"):
            found: list[ast.AST] = []
            for operand in operands[index:]:
                found.extend(
                    _disallowed_raw(
                        operand,
                        module_names,
                        exec_names,
                        parents,
                        node,
                        child_python_raw=child_python_raw,
                        helpers_raw=helpers_raw,
                    )
                )
            return found
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        left, right = node.left, node.right
        starts = (
            isinstance(left, ast.Constant)
            and isinstance(left.value, str)
            and left.value.startswith("#!")
        )
        if starts:
            values = (
                list(right.elts) if isinstance(right, ast.Tuple)
                else list(right.values) if isinstance(right, ast.Dict)
                else [right]
            )
            found: list[ast.AST] = []
            for value in values:
                found.extend(
                    _disallowed_raw(
                        value,
                        module_names,
                        exec_names,
                        parents,
                        node,
                        child_python_raw=child_python_raw,
                        helpers_raw=helpers_raw,
                    )
                )
            return found
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "format"
        and isinstance(node.func.value, ast.Constant)
        and isinstance(node.func.value.value, str)
        and node.func.value.value.startswith("#!")
    ):
        found = []
        for argument in node.args:
            found.extend(
                _disallowed_raw(
                    argument,
                    module_names,
                    exec_names,
                    parents,
                    node,
                    child_python_raw=child_python_raw,
                    helpers_raw=helpers_raw,
                )
            )
        for keyword in node.keywords:
            found.extend(
                _disallowed_raw(
                    keyword.value,
                    module_names,
                    exec_names,
                    parents,
                    node,
                    child_python_raw=child_python_raw,
                    helpers_raw=helpers_raw,
                )
            )
        return found
    return []


def _assignment_target_names(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Assign):
        names: list[str] = []
        for target in node.targets:
            names.extend(_target_names(target))
        return names
    if isinstance(node, ast.AnnAssign):
        return _target_names(node.target)
    return []


def _launch_helper_arguments(
    tree: ast.AST, modules: dict[str, str], functions: dict[str, str]
) -> list[ast.AST]:
    """Call-site arguments for same-file helpers that launch a parameter.

    Covers a parameter used directly as the launch program, as one of an
    asyncio exec call's argv words, and one local rebinding from a parameter.
    Only calls that ARE launches by the ``_is_launch_call`` predicate count;
    an ordinary call (``json.dumps``, ``Path``) must not make its parameter
    look like a launch program. Calls through aliases/attributes, spreads,
    defaults, deeper forwarding, recursion and multiple same-name definitions
    are documented blind spots, not followed here.
    """
    helpers: dict[str, tuple[list[str], set[str]]] = {}
    for function in ast.walk(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        arguments = function.args
        positional = [
            argument.arg
            for argument in (*arguments.posonlyargs, *arguments.args)
        ]
        keyword = {argument.arg for argument in arguments.kwonlyargs}
        parameters = set(positional) | keyword
        if not parameters:
            continue
        launch_names: set[str] = set()
        for node in ast.walk(function):
            if not _is_launch_call(node, modules, functions):
                continue
            values: list[ast.AST] = []
            program, _ = _program_expression(node)
            if program is not None:
                values.extend(_program_values(program))
            if _asyncio_launch_name(node, modules, functions) == (
                    "create_subprocess_exec"):
                tail_start = 0 if "program" in _launch_keywords(node) else 1
                for argument in node.args[tail_start:]:
                    values.extend(_program_values(argument))
            for value in values:
                if isinstance(value, ast.Name):
                    launch_names.add(value.id)
        launched = {name for name in launch_names if name in parameters}
        for node in _assignments_in_scope(function):
            value = getattr(node, "value", None)
            if not isinstance(value, ast.Name) or value.id not in parameters:
                continue
            if any(
                target in launch_names
                for target in _assignment_target_names(node)
            ):
                launched.add(value.id)
        if launched:
            helpers[function.name] = (positional, launched)
    found: list[ast.AST] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
            continue
        info = helpers.get(node.func.id)
        if info is None:
            continue
        positional, launched = info
        if any(isinstance(argument, ast.Starred) for argument in node.args):
            continue
        if any(keyword.arg is None for keyword in node.keywords):
            continue
        for index, argument in enumerate(node.args):
            if index < len(positional) and positional[index] in launched:
                found.append(argument)
        for keyword in node.keywords:
            if keyword.arg in launched:
                found.append(keyword.value)
    return found


# ---------------------------------------------------------------------------
# File and tree scan
# ---------------------------------------------------------------------------


def _dotted_name(node: ast.AST) -> str | None:
    """'os.path.dirname' for an attribute chain rooted at a Name."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    parts.append(node.id)
    return ".".join(reversed(parts))


_OS_LAUNCH_FUNCTIONS = frozenset({
    "execv", "execve", "execl", "execle", "execlp", "execlpe",
    "execvp", "execvpe",
    "spawnv", "spawnve", "spawnl", "spawnle", "spawnlp", "spawnlpe",
    "spawnvp", "spawnvpe",
    "posix_spawn", "posix_spawnp",
})


def _os_bindings(tree: ast.AST) -> tuple[set[str], dict[str, str]]:
    """(module aliases, imported launch names) that name the os launch family.

    ``import os`` and the unaliased ``import os.path`` bind the top-level
    ``os`` name; ``import os as o`` binds ``o``. The function map is local
    name -> original os function, so an aliased from-import keeps its
    program position (``from os import spawnv as sp`` is still a spawn). A
    star import may bind any family member, so it adds them all, matching
    ``_launch_bindings``.
    """
    modules: set[str] = set()
    functions: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "os":
                    modules.add(alias.asname or "os")
                elif alias.name.startswith("os.") and alias.asname is None:
                    # `import os.path` binds the top-level package name.
                    modules.add("os")
        elif isinstance(node, ast.ImportFrom) and node.module == "os":
            for alias in node.names:
                if alias.name == "*":
                    functions.update(
                        {name: name for name in _OS_LAUNCH_FUNCTIONS})
                elif alias.name in _OS_LAUNCH_FUNCTIONS:
                    functions[alias.asname or alias.name] = alias.name
    return modules, functions


def _os_launch_name(
    func: ast.AST, os_modules: set[str], os_functions: dict[str, str]
) -> str | None:
    """The original os launch function a call names, or None."""
    if isinstance(func, ast.Attribute):
        if (
            func.attr in _OS_LAUNCH_FUNCTIONS
            and isinstance(func.value, ast.Name)
            and func.value.id in os_modules
        ):
            return func.attr
        return None
    if isinstance(func, ast.Name):
        return os_functions.get(func.id)
    return None


def _is_os_launch_function(
    func: ast.AST, os_modules: set[str], os_functions: dict[str, str]
) -> bool:
    """A call to the os exec/spawn family, in any file-bound spelling."""
    return _os_launch_name(func, os_modules, os_functions) is not None


def _is_launchish(
    node: ast.AST,
    modules: dict[str, str],
    functions: dict[str, str],
    os_modules: set[str],
    os_functions: dict[str, str],
) -> bool:
    """A recognized process launch, including the os exec/spawn family."""
    if not isinstance(node, ast.Call):
        return False
    if _is_launch_call(node, modules, functions):
        return True
    return _is_os_launch_function(node.func, os_modules, os_functions)


def _os_launch_program(
    call: ast.AST, os_modules: set[str], os_functions: dict[str, str]
) -> tuple[ast.AST | None, str]:
    """The program argument of an os exec*/spawn*/posix_spawn* call.

    ``exec*`` takes the program first, ``spawn*`` takes the mode first and
    ``posix_spawn*`` takes the path first. The call may be spelled through a
    module alias or an aliased from-import, so the position is derived from
    the ORIGINAL function name, not the local one. Only this position is
    modelled; the env argument of ``execve``/``spawnve`` and the argv tail
    are documented residuals.
    """
    if not isinstance(call, ast.Call):
        return None, ""
    name = _os_launch_name(call.func, os_modules, os_functions)
    if name is None:
        return None, ""
    if name.startswith("posix_spawn"):
        index = 0
    elif name.startswith("spawn"):
        index = 1
    else:
        index = 0
    if len(call.args) <= index:
        return None, ""
    return call.args[index], "positional"


_DELEGATION_CONSUMERS = frozenset({"str"})


def _delegation_consumer(func: ast.AST) -> bool:
    """A callee whose argument is an accepted path consumer, not a launch."""
    dotted = _dotted_name(func)
    return dotted is not None and (
        dotted in _DELEGATION_CONSUMERS or dotted.startswith("os.path.")
    )


def _contains_interpreter_token(
    node: ast.AST, module_names: set[str], exec_names: set[str]
) -> bool:
    """A cheap pre-check so the delegation walk runs on candidates only.

    A bare alias (``f(PY)`` with ``PY = sys.executable``) has no token in
    the argument expression and stays a documented blind spot; without this
    gate every call argument in every scanned file would pay the binding
    resolution walk.
    """
    for sub in ast.walk(node):
        if _is_raw_sys_executable(sub, module_names, exec_names):
            return True
        if isinstance(sub, ast.Name) and sub.id == "CHILD_PYTHON":
            return True
        if isinstance(sub, ast.Attribute) and sub.attr == "CHILD_PYTHON":
            return True
    return False


def _pattern_captures(pattern: ast.AST) -> bool:
    """True when a match pattern binds at least one name."""
    for node in ast.walk(pattern):
        if isinstance(node, ast.MatchAs) and node.name:
            return True
        if isinstance(node, ast.MatchStar) and node.name:
            return True
        if isinstance(node, ast.MatchMapping) and node.rest:
            return True
    return False


def _violations_in_file(
        path: Path, source: str, root: Path,
        tree: ast.AST | None = None,
        sanctioned: list[tuple[Path, str]] | None = None,
        binding_sanctions: list[tuple[Path, str]] | None = None) -> list[Violation]:
    tree = ast.parse(source, filename=str(path)) if tree is None else tree
    _mark_os_path_calls(tree)
    source_lines = source.splitlines()
    parents: dict[ast.AST, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent
    modules, functions = _launch_bindings(tree)
    sys_modules, sys_executables = _sys_bindings(tree)
    os_modules, os_functions = _os_bindings(tree)
    # A bare ``CHILD_PYTHON`` is the imported constant only while every
    # same-file assignment of the name is a provably accepted absolute form.
    # The real definition site, ``<scan_root>/helpers.py``, is exempt; a
    # same-named file elsewhere under the scan root is not.
    is_helpers_definition = path.resolve() == (root / "helpers.py").resolve()
    # The attribute spelling is accepted only while the file binds the
    # literal name ``helpers`` with a module import and binds it in no other
    # way. File-wide, like the bare-name allow-list below: one shadowed
    # ``helpers`` anywhere disables the form for the whole file.
    helpers_raw = (
        not _helpers_module_imported(tree)
        or bool(_other_binding_forms(tree, "helpers", parents, sys_modules))
        or bool(_assigned_values(tree, "helpers"))
    )
    child_python_raw = False if is_helpers_definition else (
        not _child_python_established(tree, helpers_raw)
        or bool(_other_binding_forms(tree, "CHILD_PYTHON", parents,
                                     sys_modules))
        or any(
            # Only a provably accepted absolute form keeps the name usable;
            # a non-raw value of unknown provenance is as untrusted as a raw
            # one for this allow-list.
            not _is_accepted_absolute(value, helpers_raw=helpers_raw)
            for value in _assigned_values(tree, "CHILD_PYTHON")
        )
    )
    found: list[Violation] = []
    # Raw spans the launch scan reports for PROGRAM-position targets. Only
    # these cover a definition-site binding; an env or shebang span does not.
    program_raw_lines: set[int] = set()
    # Definition-site statements covered by a launch finding: the launch
    # REFUSED this NAME, so reporting its binding too would be a duplicate.
    # An ACCEPTED bare ``CHILD_PYTHON`` read in the definition root is not
    # covered -- nothing else reports it, and suppressing it was the
    # definition-root false negative.
    program_binding_statements: set[int] = set()

    for node in ast.walk(tree):
        is_launch = _is_launch_call(node, modules, functions)
        # The os exec/spawn family is a launch too: its program argument is
        # scanned like a subprocess program, and the delegation scan already
        # skips it.
        os_launch = not is_launch and _is_launchish(
            node, modules, functions, os_modules, os_functions)
        if is_launch or os_launch:
            if os_launch:
                keywords = {}
                program, origin = _os_launch_program(
                    node, os_modules, os_functions)
            else:
                keywords = _launch_keywords(node)
                program, origin = _program_expression(node)
            targets: list[tuple[ast.AST, str]] = []
            if program is not None:
                targets.append((program, origin))
            if (is_launch
                    and _asyncio_launch_name(node, modules, functions)
                    == "create_subprocess_exec"):
                # create_subprocess_exec takes the program first, or through
                # ``program=`` while every positional argument then still
                # lands in ``*args``; each such word is scanned as its own
                # dynamic target, so an interpreter in any word is reported.
                # The subprocess list form reports one violation for the same
                # payload because its whole list is one target; here each
                # word is a target of its own.
                tail_start = 0 if "program" in keywords else 1
                for argument in node.args[tail_start:]:
                    targets.append((argument, "positional"))
            if origin == "executable":
                # `executable=` replaces argv[0]; the positional list / args=
                # value is still the executed argv, so it is scanned too.
                args_program = node.args[0] if node.args else keywords.get("args")
                if args_program is not None:
                    targets.append((args_program, "positional"))
            reported: set[tuple[int, int]] = set()
            for target_index, (target, target_origin) in enumerate(targets):
                raw: list[ast.AST] = []
                for value in _program_values(target):
                    raw.extend(
                        _disallowed_raw(
                            value,
                            sys_modules,
                            sys_executables,
                            parents,
                            node,
                            child_python_raw=child_python_raw,
                            helpers_raw=helpers_raw,
                        )
                    )
                    for returned, helper_anchor in _returned_program_values(
                            value, tree):
                        raw.extend(
                            _disallowed_raw(
                                returned,
                                sys_modules,
                                sys_executables,
                                parents,
                                helper_anchor,
                                child_python_raw=child_python_raw,
                                helpers_raw=helpers_raw,
                            )
                        )
                    container = _container_name(value)
                    if container is not None:
                        for mutated, mutation_anchor in _container_mutation_values(
                                container, node, parents):
                            raw.extend(
                                _disallowed_raw(
                                    mutated,
                                    sys_modules,
                                    sys_executables,
                                    parents,
                                    mutation_anchor,
                                    child_python_raw=child_python_raw,
                                    helpers_raw=helpers_raw,
                                )
                            )
                if target_index == 0:
                    found.extend(
                        _relative_program_violations(
                            path, target, node, source_lines, parents, tree,
                            sys_modules, sys_executables,
                            child_python_raw, helpers_raw, sanctioned))
                raw_nodes = [
                    raw_node
                    for raw_node in {
                        (raw_node.lineno, raw_node.col_offset): raw_node
                        for raw_node in raw
                    }.values()
                    if (raw_node.lineno, raw_node.col_offset) not in reported
                ]
                if not raw_nodes:
                    continue
                program_raw_lines.update(
                    raw_node.lineno for raw_node in raw_nodes)
                # This target produced a launch finding, so the binding its
                # program names read is already reported at the launch;
                # suppress the definition site. A target with NO finding (an
                # accepted bare CHILD_PYTHON in the definition root) must
                # suppress nothing -- that was the false negative.
                program_binding_statements.update(
                    id(statement)
                    for statement in _program_binding_statements(
                        node, parents))
                reported.update(
                    (raw_node.lineno, raw_node.col_offset)
                    for raw_node in raw_nodes)
                category = "executable" if target_origin == "executable" else (
                    "direct" if _contains_raw(
                        target, sys_modules, sys_executables) else "alias"
                )
                found.append(
                    Violation(
                        path,
                        raw_nodes[0].lineno,
                        category,
                        f"{ast.unparse(target)}",
                        tuple(
                            (raw_node.lineno, raw_node.col_offset)
                            for raw_node in raw_nodes
                        ),
                    )
                )
            env = keywords.get("env")
            for value, anchor in _env_values(env, node, parents, tree):
                for raw_node in _disallowed_raw(
                    value,
                    sys_modules,
                    sys_executables,
                    parents,
                    anchor,
                    child_python_raw=child_python_raw,
                    helpers_raw=helpers_raw,
                ):
                    found.append(
                        Violation(
                            path,
                            raw_node.lineno,
                            "env",
                            "interpreter path reaches a child environment",
                            ((raw_node.lineno, raw_node.col_offset),),
                        )
                    )
        raw_shebang = _shebang_raw_nodes(
            node,
            sys_modules,
            sys_executables,
            parents,
            child_python_raw=child_python_raw,
            helpers_raw=helpers_raw,
        )
        for raw_node in raw_shebang:
            found.append(
                Violation(
                    path,
                    raw_node.lineno,
                    "shebang",
                    "written shebang interpolates a raw interpreter reference",
                    ((raw_node.lineno, raw_node.col_offset),),
                )
            )

    for node in ast.walk(tree):
        for raw_node in _process_env_raw_nodes(
            node,
            sys_modules,
            sys_executables,
            parents,
            child_python_raw=child_python_raw,
            helpers_raw=helpers_raw,
        ):
            found.append(
                Violation(
                    path,
                    raw_node.lineno,
                    "env",
                    "interpreter path written into the process environment",
                    ((raw_node.lineno, raw_node.col_offset),),
                )
            )

    for argument in _launch_helper_arguments(tree, modules, functions):
        helper_raw = _disallowed_raw(
            argument,
            sys_modules,
            sys_executables,
            parents,
            argument,
            child_python_raw=child_python_raw,
            helpers_raw=helpers_raw,
        )
        # A helper argument feeds the helper's program position, so the span
        # is a program read for the definition-site dedupe.
        program_raw_lines.update(raw_node.lineno for raw_node in helper_raw)
        for raw_node in helper_raw:
            found.append(
                Violation(
                    path,
                    raw_node.lineno,
                    "alias",
                    "interpreter path reaches a launch helper argument",
                    ((raw_node.lineno, raw_node.col_offset),),
                )
            )
        element = _program_element(argument)
        if element is None:
            continue
        seen: set[tuple[int, int]] = set()
        for candidate in _relative_candidates(
                element, argument, parents, tree, hops=2):
            resolve = _accepted_name_resolver(
                candidate, parents, child_python_raw, helpers_raw)
            if not _is_relative_program(
                    candidate, child_python_raw, helpers_raw, resolve):
                continue
            key = (candidate.lineno, candidate.col_offset)
            if key in seen:
                continue
            seen.add(key)
            if _sanctions_relative_program(
                    source_lines, _enclosing_call(argument, parents)):
                if sanctioned is not None:
                    sanctioned.append((path, ast.unparse(candidate)))
            else:
                found.append(
                    Violation(
                        path,
                        candidate.lineno,
                        "relative",
                        f"{ast.unparse(candidate)}",
                        ((candidate.lineno, candidate.col_offset),),
                    )
                )

    # A raw reference passed to a call that is neither a recognized launch nor
    # an accepted path consumer is a delegation refusal: the callee may start
    # the program (``backlog._run_capture([sys.executable, ...])``).
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if _is_launchish(
                node, modules, functions, os_modules, os_functions):
            continue
        if _delegation_consumer(node.func):
            continue
        # Only a container argument is program-like. A scalar first argument
        # is how ordinary consumers call (``isinstance(sys.executable, str)``,
        # an error message, ``os.path.realpath(sys.executable)``), and the
        # real tree shows the scalar rule over-flags all of them.
        targets: list[ast.AST] = []
        for argument in node.args:
            if isinstance(argument, (ast.List, ast.Tuple)):
                targets.extend(argument.elts)
        for target in targets:
            if not _contains_interpreter_token(
                    target, sys_modules, sys_executables):
                continue
            raw = _disallowed_raw(
                target,
                sys_modules,
                sys_executables,
                parents,
                node,
                child_python_raw=child_python_raw,
                helpers_raw=helpers_raw,
            )
            if raw:
                found.append(
                    Violation(
                        path,
                        raw[0].lineno,
                        "delegation",
                        f"{ast.unparse(target)}",
                        tuple(
                            (raw_node.lineno, raw_node.col_offset)
                            for raw_node in raw
                        ),
                    )
                )

    # A class-body assignment holding a raw reference launders it through an
    # attribute (``class C: PY = sys.executable`` then ``C.PY``).
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        # Every assignment executed by the class body (nested functions
        # excluded), so a conditional class-body binding is covered too.
        for statement in _assignments_in_scope(node):
            value = getattr(statement, "value", None)
            if value is None:
                continue
            raw = _disallowed_raw(
                value,
                sys_modules,
                sys_executables,
                parents,
                statement,
                child_python_raw=child_python_raw,
                helpers_raw=helpers_raw,
            )
            if raw:
                found.append(
                    Violation(
                        path,
                        statement.lineno,
                        "class attribute",
                        f"{node.name}: {ast.unparse(statement)}",
                        tuple(
                            (raw_node.lineno, raw_node.col_offset)
                            for raw_node in raw
                        ),
                    )
                )

    # A module-scope dynamic namespace write can bind any name, so the VALUE
    # is judged at the write: ``globals()['PY'] = sys.executable`` carries the
    # raw spelling even when the name is never launched from this file, and
    # the write itself can be imported by another file.
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            targets: list[ast.AST] = list(node.targets)
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            targets = [node.target]
        else:
            continue
        value = getattr(node, "value", None)
        if value is None:
            continue
        if not any(_dynamic_namespace_target(target, parents)
                   for target in targets):
            continue
        for raw_node in _disallowed_raw(
            value,
            sys_modules,
            sys_executables,
            parents,
            node,
            child_python_raw=child_python_raw,
            helpers_raw=helpers_raw,
        ):
            found.append(
                Violation(
                    path,
                    raw_node.lineno,
                    "alias",
                    f"{ast.unparse(node)}",
                    ((raw_node.lineno, raw_node.col_offset),),
                )
            )

    # A module-scope method-call write is judged by the values it supplies:
    # ``globals().update(PY=sys.executable)`` and
    # ``setattr(globals(), 'PY', sys.executable)`` bind a raw spelling under
    # any name, the same hazard as the subscript spelling.
    for node in ast.walk(tree):
        if not _dynamic_namespace_call_write(node, parents, sys_modules):
            continue
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr == "update":
            values = [*node.args,
                      *(keyword.value for keyword in node.keywords)]
        elif isinstance(func, ast.Attribute) and func.attr in (
                "setdefault", "__setitem__"):
            values = list(node.args[1:])
        else:
            values = list(node.args[2:])
        for value in values:
            for raw_node in _disallowed_raw(
                value,
                sys_modules,
                sys_executables,
                parents,
                node,
                child_python_raw=child_python_raw,
                helpers_raw=helpers_raw,
            ):
                found.append(
                    Violation(
                        path,
                        raw_node.lineno,
                        "alias",
                        f"{ast.unparse(node)}",
                        ((raw_node.lineno, raw_node.col_offset),),
                    )
                )

    # A raw interpreter binding is refused at its own definition. A binding
    # shared through an import reaches a file that carries no scan token, so
    # no launch in the defining file is needed for the hazard. A binding
    # whose raw NAME the launch scan actually REFUSED is already that
    # finding (recorded during the program scan above); a non-program use
    # such as env= does not cover it, and neither does an ACCEPTED read --
    # the definition-root false negative: helpers.py accepts the bare
    # constant in a launch, so a raw definition there must still be reported.
    # Class-body bindings are the `class attribute` category.
    # The launch scan resolves a program Name through the nearest
    # enclosing binding; that binding is the read the launch makes and
    # its definition is the only one the launch finding covers.
    binding_statements: list[
        tuple[ast.AST, set[str], ast.AST]] = []
    for statement in ast.walk(tree):
        if not isinstance(
                statement, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
            continue
        value = getattr(statement, "value", None)
        if value is None:
            continue
        # The first enclosing scope decides whether this is a class-body
        # binding, which the `class attribute` scan above already reads.
        current = parents.get(statement)
        in_class = False
        while current is not None:
            if isinstance(current, ast.ClassDef):
                in_class = True
                break
            if isinstance(
                    current,
                    (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef)):
                break
            current = parents.get(current)
        if in_class:
            continue
        targets = _simple_binding_names(statement)
        if targets:
            binding_statements.append((statement, targets, value))
    # The raw-valued names of this file, to a fixed point, so an alias of
    # a raw binding is itself raw.
    raw_names: set[str] = set()
    changed = True
    while changed:
        changed = False
        for _statement, targets, value in binding_statements:
            if not (
                _is_raw_binding_value(
                    value, raw_names, sys_modules, sys_executables)
                or _container_carries_raw(
                    value, raw_names, sys_modules, sys_executables)
            ):
                continue
            new = targets - raw_names
            if new:
                raw_names.update(new)
                changed = True
    seen_binding_lines: set[int] = set()
    for statement, targets, value in binding_statements:
        if not (
            _is_raw_binding_value(
                value, raw_names, sys_modules, sys_executables)
            or _container_carries_raw(
                value, raw_names, sys_modules, sys_executables)
        ):
            continue
        if id(statement) in program_binding_statements:
            continue
        # A binding whose own value carries a launch (an IfExp arm, a
        # lambda body) is already covered by the launch scan.
        if any(
            _is_launch_call(child, modules, functions)
            for child in ast.walk(statement)
        ):
            continue
        if statement.lineno in program_raw_lines:
            continue
        if statement.lineno in seen_binding_lines:
            continue
        seen_binding_lines.add(statement.lineno)
        line_text = (
            source_lines[statement.lineno - 1]
            if statement.lineno - 1 < len(source_lines) else "")
        if _RAW_BINDING_SANCTION in line_text:
            if binding_sanctions is not None:
                binding_sanctions.append(
                    (path, ast.unparse(statement)))
            continue
        found.append(
            Violation(
                path,
                statement.lineno,
                "alias",
                f"{ast.unparse(statement)}",
                ((statement.lineno, statement.col_offset),),
            )
        )

    # A match whose subject is raw and whose cases capture names hands the
    # reference to the capture (``match sys.executable: case PY:``).
    for node in ast.walk(tree):
        if not isinstance(node, ast.Match):
            continue
        raw = _disallowed_raw(
            node.subject,
            sys_modules,
            sys_executables,
            parents,
            node,
            child_python_raw=child_python_raw,
            helpers_raw=helpers_raw,
        )
        if not raw:
            continue
        if any(_pattern_captures(case.pattern) for case in node.cases):
            found.append(
                Violation(
                    path,
                    node.lineno,
                    "match capture",
                    f"match {ast.unparse(node.subject)}",
                    tuple(
                        (raw_node.lineno, raw_node.col_offset)
                        for raw_node in raw
                    ),
                )
            )

    # A delegation site already served by the argv/env/shebang rules is not
    # reported twice: the existing category keeps the finding.
    served = {
        span
        for violation in found
        if violation.category != "delegation"
        for span in violation.spans
    }
    if served:
        found = [
            violation
            for violation in found
            if violation.category != "delegation"
            or not all(span in served for span in violation.spans)
        ]

    unique: dict[tuple[int, str, tuple[tuple[int, int], ...]], Violation] = {}
    for violation in found:
        unique.setdefault((violation.line, violation.category, violation.spans), violation)
    return list(unique.values())


_SCAN_TOKENS = ("executable", "CHILD_PYTHON")


def _carries_scan_token(source: str, tree: ast.AST) -> bool:
    """True when the raw source or a DECODED string constant names a token.

    A string spelled with a unicode escape (``'\\u0065xecutable'``) carries
    no token in the source text but its VALUE does, and the analysis reads
    constant values. Testing only the raw source would skip such a file
    before the analysis that can see it.
    """
    if any(token in source for token in _SCAN_TOKENS):
        return True
    return any(
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and any(token in node.value for token in _SCAN_TOKENS)
        for node in ast.walk(tree)
    )


def find_violations(root: Path) -> list[Violation]:
    """Every refused site under ``root``, sorted by path and line.

    Every shape this guard refuses contains one of two literal tokens. A raw
    reference (``sys.executable``, an alias import, a name bound from it, or an
    interpolation of it) carries ``executable``. The file-level provenance rule
    -- a bare ``CHILD_PYTHON`` whose same-file bindings are not provably
    accepted absolute forms -- carries ``CHILD_PYTHON`` at the binding site.
    The source is ALWAYS parsed -- an unparsable file stays an ``error``
    violation, never a skip -- and only files carrying a token in the raw
    source or in a decoded string constant get the full analysis.
    """
    files = sorted(root.rglob("*.py"))
    if not files:
        raise ScanError(f"zero Python files under {root}")
    violations: list[Violation] = []
    for path in files:
        violations.extend(_file_violations(path, root))
    return sorted(violations, key=lambda item: (str(item.path), item.line, item.category))


def _file_violations(
        path: Path, source_root: Path,
        sanctioned: list[tuple[Path, str]] | None = None,
        analyzed: list[Path] | None = None,
        binding_sanctions: list[tuple[Path, str]] | None = None) -> list[Violation]:
    """Violations in one file; ``source_root`` is the exemption root.

    ``sanctioned``, when given, collects ``(path, expression)`` for each
    derived-relative program the launch-line marker sanctioned. ``analyzed``,
    when given, collects every path that passed the token prefilter and was
    handed to the full analysis.
    """
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return [Violation(path, 1, "error", f"{type(exc).__name__}: {exc}", ())]
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError as exc:
        return [Violation(
            path, exc.lineno or 1, "error", f"SyntaxError: {exc.msg}", ())]
    if not _carries_scan_token(source, tree):
        return []
    if analyzed is not None:
        analyzed.append(path)
    return _violations_in_file(
        path, source, source_root, tree=tree, sanctioned=sanctioned,
        binding_sanctions=binding_sanctions)


_SELECTION_PATH = (
    Path(__file__).resolve().parents[2] / "scripts" / "fast_suite_selection.py"
)


def _discovered_out_of_root_files(plugin_root: Path) -> list[Path]:
    """Test modules the fast lane discovers outside ``pact-plugin/tests/``.

    The selector's ``discover()`` is the SSOT for the fast-lane population,
    so the guard scans the same files instead of freezing a list.
    """
    spec = importlib.util.spec_from_file_location(
        "_pact_guard_fast_selection", _SELECTION_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(spec.name, None)
        raise
    found: list[Path] = []
    for relative in sorted(module.discover(plugin_root.parent)):
        parts = Path(relative).parts
        if parts and parts[0] == "tests":
            continue
        found.append(plugin_root / relative)
    return found


def _project_scan(
        plugin_root: Path,
) -> tuple[
        list[Violation], list[str], list[str], list[Path], list[Path]]:
    """One pass over the fast lane's test population.

    The population is every ``*.py`` under ``tests/``, the root
    ``conftest.py`` that pytest loads for every run rooted at or below the
    plugin, and the selector-discovered test modules outside ``tests/``.
    Every file is parsed once; the same pass yields the refused sites, the
    sanctioned derived-relative inventory, the sanctioned raw-binding
    inventory, the scanned population and the token-bearing analyzed set.
    The real-tree tests share this result through a module-scoped fixture, so
    the module walks the tree once.
    """
    tests_root = plugin_root / "tests"
    files = sorted(tests_root.rglob("*.py"))
    if not files:
        raise ScanError(f"zero Python files under {tests_root}")
    # pytest loads this file for every run rooted at or below the plugin, so
    # it is part of the population like a test module, not an out-of-root
    # discovery.
    conftest = plugin_root / "conftest.py"
    if conftest.is_file():
        files.append(conftest)
    files.extend(_discovered_out_of_root_files(plugin_root))
    violations: list[Violation] = []
    sanctioned: list[tuple[Path, str]] = []
    binding_sanctions: list[tuple[Path, str]] = []
    analyzed: list[Path] = []
    for path in files:
        violations.extend(
            _file_violations(
                path, tests_root, sanctioned=sanctioned, analyzed=analyzed,
                binding_sanctions=binding_sanctions))
    return (
        sorted(
            violations,
            key=lambda item: (str(item.path), item.line, item.category)),
        sorted(
            f"{path.relative_to(plugin_root)}: {expression}"
            for path, expression in sanctioned),
        sorted(
            f"{path.relative_to(plugin_root)}: {expression}"
            for path, expression in binding_sanctions),
        files,
        analyzed,
    )


def find_project_violations(plugin_root: Path) -> list[Violation]:
    """Every refused site in the fast lane's test population.

    The population is the working tree: every ``*.py`` under
    ``pact-plugin/tests/``, the root ``pact-plugin/conftest.py`` that pytest
    loads for every run rooted at or below the plugin, plus every test module
    the selector discovers elsewhere under ``pact-plugin/``. The ``tests/``
    root stays the definition-site exemption root for every file.
    """
    return _project_scan(plugin_root)[0]


def find_sanctioned_project(plugin_root: Path) -> list[str]:
    """The sanctioned derived-relative launches, as ``path: expression``.

    Shares ``_project_scan``'s single pass, so the population and the parse
    are the same ones the violation scan reads. The launch-line marker
    suppresses only the ``relative`` refusal, so this inventory is the
    complete set of deliberate relative program spellings in the tree. It is
    pinned by test: adding a marker is a visible change, never a quiet one.
    """
    return _project_scan(plugin_root)[1]


def scan(root: Path) -> list[str]:
    """Violations as ``path:line: category: detail`` strings; empty means clean."""
    return [
        f"{violation.path}:{violation.line}: {violation.category}: {violation.detail}"
        for violation in find_violations(root)
    ]


# ---------------------------------------------------------------------------
# Probe arms
# ---------------------------------------------------------------------------

TESTS_DIR = Path(__file__).resolve().parent

_SEEDED = {
    # name: (source, expected category). Every seed is cwd-free: a regression
    # that reintroduces the cwd condition must redden its own arm.
    "direct": (
        "import subprocess, sys\n"
        "subprocess.run([sys.executable, 'x.py'])\n",
        "direct",
    ),
    "abspath": (
        "import os, subprocess, sys\n"
        "subprocess.run([os.path.abspath(sys.executable), 'x.py'])\n",
        "direct",
    ),
    "alias": (
        "import subprocess, sys\n"
        "PY = sys.executable\n"
        "subprocess.run([PY, 'x.py'])\n",
        "alias",
    ),
    "executable": (
        "import subprocess, sys\n"
        "PY = sys.executable\n"
        "subprocess.Popen(['shown'], executable=PY)\n",
        "executable",
    ),
    "shebang": (
        "import sys\n"
        "from pathlib import Path\n"
        "Path('script').write_text(f'#!{sys.executable}\\nprint(1)\\n')\n",
        "shebang",
    ),
    "shebang_concat_chain": (
        "import sys\n"
        "from pathlib import Path\n"
        "Path('runner').write_text('#!' + ' ' + sys.executable + '\\n')\n",
        "shebang",
    ),
    "star_import_shadow": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "from constants import *\n"
        "def test_x(tmp_path):\n"
        "    subprocess.run([CHILD_PYTHON, 'x.py'], cwd=tmp_path)\n",
        "alias",
    ),
    "star_import_subprocess_shadow": (
        "from subprocess import *\n"
        "from helpers import CHILD_PYTHON\n"
        "run([CHILD_PYTHON, 'x.py'])\n",
        "alias",
    ),
    "env": (
        "import os, subprocess, sys\n"
        "env = dict(os.environ)\n"
        "env['PATH'] = os.path.dirname(sys.executable) + os.pathsep + env.get('PATH', '')\n"
        "subprocess.run(['bash', '-c', 'x'], env=env)\n",
        "env",
    ),
    "lambda_alias": (
        "import subprocess, sys\n"
        "PY = sys.executable\n"
        "f = lambda: subprocess.run([PY, 'x.py'])\n",
        "alias",
    ),
    "ifexp_alias": (
        "import subprocess, sys\n"
        "PY = sys.executable\n"
        "flag = True\n"
        "y = subprocess.run([PY, 'x.py']) if flag else None\n",
        "alias",
    ),
    "branch_shadow": (
        "import subprocess, sys\n"
        "from helpers import CHILD_PYTHON\n"
        "def run(prelude):\n"
        "    if prelude is None:\n"
        "        argv = [sys.executable, 'x.py']\n"
        "    else:\n"
        "        argv = [CHILD_PYTHON, 'x.py']\n"
        "    return subprocess.run(argv)\n",
        "alias",
    ),
    "alias_module": (
        "import subprocess\n"
        "import sys as s\n"
        "subprocess.run([s.executable, 'x.py'])\n",
        "direct",
    ),
    "helpers_shadow": (
        "import subprocess\n"
        "from types import SimpleNamespace\n"
        "helpers = SimpleNamespace(CHILD_PYTHON='python3')\n"
        "subprocess.run([helpers.CHILD_PYTHON, 'x.py'], cwd='/tmp')\n",
        "alias",
    ),
    "env_same_line": (
        "import os, subprocess, sys\n"
        "env = os.environ.copy(); env['PATH'] = "
        "os.path.dirname(sys.executable); "
        "subprocess.run(['bash', '-c', 'x'], env=env)\n",
        "env",
    ),
    "env_augmented_subscript": (
        "import os, subprocess, sys\n"
        "env = os.environ.copy()\n"
        "env['PATH'] += os.path.dirname(sys.executable)\n"
        "subprocess.run(['bash', '-c', 'x'], env=env)\n",
        "env",
    ),
    "env_helper_update": (
        "import os, subprocess, sys\n"
        "def make_env():\n"
        "    env = os.environ.copy()\n"
        "    env.update({'PATH': os.path.dirname(sys.executable)})\n"
        "    return env\n"
        "subprocess.run(['bash', '-c', 'x'], env=make_env())\n",
        "env",
    ),
    "env_helper_argument": (
        "import os, subprocess, sys\n"
        "def _env(extra):\n"
        "    env = os.environ.copy()\n"
        "    env.update(extra)\n"
        "    return env\n"
        "subprocess.run(['bash', '-c', 'x'], env=_env("
        "{'PATH': os.path.dirname(sys.executable) + ':/usr/bin'}))\n",
        "env",
    ),
    "env_helper_parameter": (
        "import os, subprocess, sys\n"
        "def _run(env):\n"
        "    subprocess.run(['bash', '-c', 'x'], env=env)\n"
        "_run(env={'PATH': os.path.dirname(sys.executable)})\n",
        "env",
    ),
    "env_helper_mutation_subscript": (
        "import os, subprocess, sys\n"
        "def _run(env):\n"
        "    env['PATH'] = os.path.dirname(sys.executable) + ':/usr/bin'\n"
        "    subprocess.run(['bash', '-c', 'x'], env=env)\n"
        "_run(env={'PATH': '/usr/bin'})\n",
        "env",
    ),
    "env_helper_mutation_update": (
        "import os, subprocess, sys\n"
        "def _run(env):\n"
        "    env.update({'PATH': os.path.dirname(sys.executable)})\n"
        "    subprocess.run(['bash', '-c', 'x'], env=env)\n"
        "_run(env={'PATH': '/usr/bin'})\n",
        "env",
    ),
    "env_helper_caller_local": (
        "import os, subprocess, sys\n"
        "def _run(env):\n"
        "    subprocess.run(['bash', '-c', 'x'], env=env)\n"
        "def test_x():\n"
        "    extra = {'PATH': os.path.dirname(sys.executable)}\n"
        "    _run(env=extra)\n",
        "env",
    ),
    "attribute_write_helpers": (
        "import subprocess, sys\n"
        "import helpers\n"
        "helpers.CHILD_PYTHON = sys.executable\n"
        "subprocess.run([helpers.CHILD_PYTHON, 'x.py'])\n",
        "alias",
    ),
    "attribute_write_helpers_dict": (
        "import subprocess, sys\n"
        "import helpers\n"
        "helpers.__dict__['CHILD_PYTHON'] = sys.executable\n"
        "subprocess.run([helpers.CHILD_PYTHON, 'x.py'])\n",
        "alias",
    ),
    "attribute_write_setattr": (
        "import subprocess, sys\n"
        "import helpers\n"
        "setattr(helpers, 'CHILD_PYTHON', sys.executable)\n"
        "subprocess.run([helpers.CHILD_PYTHON, 'x.py'])\n",
        "alias",
    ),
    "dynamic_global_write": (
        "import subprocess, sys\n"
        "from helpers import CHILD_PYTHON\n"
        "globals()['CHILD_PYTHON'] = sys.executable\n"
        "subprocess.run([CHILD_PYTHON, 'x.py'])\n",
        "alias",
        2,
    ),
    "dynamic_locals_write": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "locals()['CHILD_PYTHON'] = 'git'\n"
        "subprocess.run([CHILD_PYTHON, 'x.py'])\n",
        "alias",
    ),
    "dynamic_vars_write": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "vars()['CHILD_PYTHON'] = 'git'\n"
        "subprocess.run([CHILD_PYTHON, 'x.py'])\n",
        "alias",
    ),
    "function_globals_write": (
        "import subprocess, sys\n"
        "from helpers import CHILD_PYTHON\n"
        "def f():\n"
        "    globals()['CHILD_PYTHON'] = sys.executable\n"
        "subprocess.run([CHILD_PYTHON, 'x.py'])\n",
        "alias",
        2,
    ),
    "dynamic_update_method": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "globals().update(CHILD_PYTHON='python3')\n"
        "subprocess.run([CHILD_PYTHON, 'x.py'])\n",
        "alias",
    ),
    "dynamic_setdefault_method": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "globals().setdefault('CHILD_PYTHON', 'python3')\n"
        "subprocess.run([CHILD_PYTHON, 'x.py'])\n",
        "alias",
    ),
    "dynamic_setattr_modules_name": (
        "import subprocess, sys\n"
        "from helpers import CHILD_PYTHON\n"
        "setattr(sys.modules[__name__], 'CHILD_PYTHON', 'python3')\n"
        "subprocess.run([CHILD_PYTHON, 'x.py'])\n",
        "alias",
    ),
    "dynamic_update_raw_value": (
        "import subprocess, sys\n"
        "globals().update(PY=sys.executable)\n"
        "subprocess.run([PY, 'x.py'])\n",
        "alias",
    ),
    "dynamic_setattr_raw_value": (
        "import subprocess, sys\n"
        "setattr(globals(), 'PY', sys.executable)\n"
        "subprocess.run([PY, 'x.py'])\n",
        "alias",
    ),
    "function_globals_update": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "def f():\n"
        "    globals().update(CHILD_PYTHON='python3')\n"
        "subprocess.run([CHILD_PYTHON, 'x.py'])\n",
        "alias",
    ),
    "container_binding": (
        "import sys\n"
        "PYTEST = [sys.executable, '-m', 'pytest']\n",
        "alias",
    ),
    "container_binding_alias": (
        "import sys\n"
        "PY = [sys.executable, '-x']\n"
        "Q = PY\n",
        "alias",
        2,
    ),
    "container_binding_launched": (
        "import subprocess, sys\n"
        "PYTEST = [sys.executable, '-m', 'pytest']\n"
        "subprocess.run(PYTEST)\n",
        "alias",
    ),
    "container_ifexp_body": (
        "import sys\n"
        "flag = True\n"
        "PYTEST = [sys.executable, '-m', 'pytest'] if flag else ['x']\n",
        "alias",
    ),
    "container_ifexp_orelse": (
        "import sys\n"
        "flag = True\n"
        "PYTEST = ['x'] if flag else [sys.executable, '-m', 'pytest']\n",
        "alias",
    ),
    "container_ifexp_nested": (
        "import sys\n"
        "flag = True\n"
        "PYTEST = ([sys.executable, '-x'] if flag else ['x']) "
        "if flag else ['y']\n",
        "alias",
    ),
    "container_ifexp_launched": (
        "import subprocess, sys\n"
        "flag = True\n"
        "PYTEST = [sys.executable, '-m', 'pytest'] if flag else ['x']\n"
        "subprocess.run(PYTEST)\n",
        "alias",
    ),
    "asyncio_exec_raw": (
        "import asyncio, sys\n"
        "async def f():\n"
        "    await asyncio.create_subprocess_exec(sys.executable, "
        "'-m', 'pytest')\n",
        "direct",
    ),
    "asyncio_shell_raw": (
        "import asyncio, sys\n"
        "async def f():\n"
        "    await asyncio.create_subprocess_shell("
        "f'{sys.executable} -m pytest')\n",
        "direct",
    ),
    "asyncio_exec_module_alias": (
        "import asyncio as a, sys\n"
        "async def f():\n"
        "    await a.create_subprocess_exec(sys.executable, '-m', 'x')\n",
        "direct",
    ),
    "asyncio_exec_from_import_alias": (
        "import sys\n"
        "from asyncio import create_subprocess_exec as cse\n"
        "async def f():\n"
        "    await cse(sys.executable, '-m', 'x')\n",
        "direct",
    ),
    "asyncio_shell_child_python_composed": (
        "import asyncio\n"
        "from helpers import CHILD_PYTHON\n"
        "async def f():\n"
        "    await asyncio.create_subprocess_shell("
        "f'{CHILD_PYTHON} -m pytest')\n",
        "relative",
    ),
    "asyncio_exec_raw_tail": (
        "import asyncio, sys\n"
        "async def f():\n"
        "    await asyncio.create_subprocess_exec("
        "'/bin/bash', '-c', f'{sys.executable} -m pytest')\n",
        "direct",
    ),
    "asyncio_exec_raw_tail_program_keyword": (
        "import asyncio, sys\n"
        "async def f():\n"
        "    await asyncio.create_subprocess_exec("
        "f'{sys.executable} -m pytest', '-c', program='/bin/bash')\n",
        "direct",
    ),
    "asyncio_exec_from_import_alias_raw_tail": (
        "import sys\n"
        "from asyncio import create_subprocess_exec as cse\n"
        "async def f():\n"
        "    await cse('/bin/bash', '-c', f'{sys.executable} -m pytest')\n",
        "direct",
    ),
    "asyncio_shell_cmd_raw": (
        "import asyncio, sys\n"
        "async def f():\n"
        "    await asyncio.create_subprocess_shell("
        "cmd=f'{sys.executable} -m pytest')\n",
        "direct",
    ),
    "asyncio_shell_cmd_child_python_composed": (
        "import asyncio\n"
        "from helpers import CHILD_PYTHON\n"
        "async def f():\n"
        "    await asyncio.create_subprocess_shell("
        "cmd=f'{CHILD_PYTHON} -m pytest')\n",
        "relative",
    ),
    "asyncio_exec_helper_tail_argument": (
        "import asyncio, sys\n"
        "async def _run(cmd):\n"
        "    await asyncio.create_subprocess_exec('/bin/bash', '-c', cmd)\n"
        "async def f():\n"
        "    await _run(f'{sys.executable} -m pytest')\n",
        "alias",
    ),
    "asyncio_exec_helper_tail_child_python_composed": (
        "import asyncio\n"
        "from helpers import CHILD_PYTHON\n"
        "async def _run(cmd):\n"
        "    await asyncio.create_subprocess_exec('/bin/bash', '-c', cmd)\n"
        "async def f():\n"
        "    await _run(f'{CHILD_PYTHON} -m pytest')\n",
        "relative",
    ),
    "dynamic_setitem_method": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "globals().__setitem__('CHILD_PYTHON', 'python3')\n"
        "subprocess.run([CHILD_PYTHON, 'x.py'])\n",
        "alias",
    ),
    "dynamic_setitem_raw_value": (
        "import subprocess, sys\n"
        "globals().__setitem__('PY', sys.executable)\n"
        "subprocess.run([PY, 'x.py'])\n",
        "alias",
    ),
    "relative_basename_spread_p": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([os.path.basename(**{'p': CHILD_PYTHON}), "
        "'x.py'])\n",
        "relative",
    ),
    "relative_relpath_spread_path": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([os.path.relpath(**{'path': CHILD_PYTHON}), "
        "'x.py'])\n",
        "relative",
    ),
    "relative_basename_p_keyword": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([os.path.basename(p=CHILD_PYTHON), 'x.py'])\n",
        "relative",
    ),
    "relative_basename_path_keyword": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([os.path.basename(path=CHILD_PYTHON), 'x.py'])\n",
        "relative",
    ),
    "relative_relpath_path_keyword": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([os.path.relpath(path=CHILD_PYTHON), 'x.py'])\n",
        "relative",
    ),
    "dynamic_global_raw_name": (
        "import subprocess, sys\n"
        "globals()['PY'] = sys.executable\n"
        "subprocess.run([PY, 'x.py'])\n",
        "alias",
    ),
    "dynamic_locals_raw_name": (
        "import subprocess, sys\n"
        "locals()['PY'] = sys.executable\n"
        "subprocess.run([PY, 'x.py'])\n",
        "alias",
    ),
    "dynamic_vars_raw_name": (
        "import subprocess, sys\n"
        "vars()['PY'] = sys.executable\n"
        "subprocess.run([PY, 'x.py'])\n",
        "alias",
    ),
    "delegation": (
        "import sys\n"
        "backlog._run_capture([sys.executable, '-c', 'pass'])\n",
        "delegation",
    ),
    "class_attribute": (
        "import subprocess, sys\n"
        "class C:\n"
        "    PY = sys.executable\n"
        "subprocess.run([C.PY, 'x'])\n",
        "class attribute",
    ),
    "match_capture": (
        "import subprocess, sys\n"
        "match sys.executable:\n"
        "    case PY:\n"
        "        subprocess.run([PY, 'x'])\n",
        "match capture",
    ),
    "indirect_dict_update_write": (
        "import subprocess\n"
        "import helpers\n"
        "helpers.__dict__.update(CHILD_PYTHON='git')\n"
        "subprocess.run([helpers.CHILD_PYTHON, 'x.py'])\n",
        "alias",
    ),
    "indirect_setattr_write": (
        "import subprocess\n"
        "import helpers\n"
        "monkeypatch.setattr(helpers, 'CHILD_PYTHON', 'git')\n"
        "subprocess.run([helpers.CHILD_PYTHON, 'x.py'])\n",
        "alias",
    ),
    "star_import_child_python": (
        "import subprocess\n"
        "from constants import *\n"
        "subprocess.run([CHILD_PYTHON, 'x.py'])\n",
        "alias",
    ),
    "unbound_child_python": (
        "import subprocess\n"
        "subprocess.run([CHILD_PYTHON, 'x.py'])\n",
        "alias",
    ),
    "executable_with_args_fstring": (
        "import subprocess, sys\n"
        "subprocess.run(args=['bash', '-c', f'{sys.executable} run.py'], "
        "executable='/bin/bash')\n",
        "direct",
    ),
    "executable_with_args_direct": (
        "import subprocess, sys\n"
        "subprocess.run(['bash', '-c', sys.executable], "
        "executable='/bin/bash')\n",
        "direct",
    ),
    "walrus": (
        "import subprocess, sys\n"
        "if (PY := sys.executable):\n"
        "    subprocess.run([PY, 'x.py'])\n",
        "alias",
    ),
    "parameter_default": (
        "import subprocess, sys\n"
        "def _run(program=sys.executable):\n"
        "    subprocess.run([program, 'x.py'])\n",
        "alias",
    ),
    "parameter_default_two_hop": (
        "import subprocess, sys\n"
        "PY = sys.executable\n"
        "def _run(program=PY):\n"
        "    subprocess.run([program, 'x.py'])\n",
        "alias",
    ),
    "star_import": (
        "from subprocess import *\n"
        "import sys\n"
        "run([sys.executable, 'x.py'])\n",
        "direct",
    ),
    "for_target": (
        "import subprocess, sys\n"
        "for PY in (sys.executable,):\n"
        "    subprocess.run([PY, 'x.py'])\n",
        "alias",
    ),
    "comprehension_target": (
        "import subprocess, sys\n"
        "[subprocess.run([PY, 'x.py']) for PY in (sys.executable,)]\n",
        "alias",
    ),
    "bound_helper": (
        "import subprocess, sys\n"
        "def _interpreter():\n"
        "    return sys.executable\n"
        "cmd = [_interpreter(), 'x.py']\n"
        "subprocess.run(cmd)\n",
        "alias",
    ),
    "alias_import": (
        "import subprocess\n"
        "from sys import executable\n"
        "subprocess.run([executable, 'x.py'])\n",
        "direct",
    ),
    "alias_import_as": (
        "import subprocess\n"
        "from sys import executable as E\n"
        "subprocess.run([E, 'x.py'])\n",
        "direct",
    ),
    "two_hop_list_name": (
        "import subprocess, sys\n"
        "PY = sys.executable\n"
        "cmd = [PY, 'x.py']\n"
        "subprocess.run(cmd)\n",
        "alias",
    ),
    "two_hop_inline": (
        "import subprocess, sys\n"
        "PY = sys.executable\n"
        "subprocess.run([PY, 'x.py'])\n",
        "alias",
    ),
    "family_abspath_list_name": (
        "import os, subprocess, sys\n"
        "PY = sys.executable\n"
        "cmd = [os.path.abspath(PY), 'x.py']\n"
        "subprocess.run(cmd)\n",
        "alias",
    ),
    "family_abspath_inline": (
        "import os, subprocess, sys\n"
        "PY = sys.executable\n"
        "subprocess.run([os.path.abspath(PY), 'x.py'])\n",
        "alias",
    ),
    "family_tuple_name": (
        "import subprocess, sys\n"
        "PY = sys.executable\n"
        "cmd = (PY, 'x.py')\n"
        "subprocess.run(cmd)\n",
        "alias",
    ),
    "shebang_percent": (
        "import sys\n"
        "from pathlib import Path\n"
        "Path('s').write_text('#!%s\\nprint(1)\\n' % sys.executable)\n",
        "shebang",
    ),
    "shebang_format": (
        "import sys\n"
        "from pathlib import Path\n"
        "Path('s').write_text('#!{}\\nprint(1)\\n'.format(sys.executable))\n",
        "shebang",
    ),
    "env_update": (
        "import os, subprocess, sys\n"
        "env = os.environ.copy()\n"
        "env.update({'PATH': os.path.dirname(sys.executable) + ':/usr/bin'})\n"
        "subprocess.run(['bash', '-c', 'x'], env=env)\n",
        "env",
    ),
    "env_or": (
        "import os, subprocess, sys\n"
        "env = os.environ.copy()\n"
        "env |= {'PATH': os.path.dirname(sys.executable) + ':/usr/bin'}\n"
        "subprocess.run(['bash', '-c', 'x'], env=env)\n",
        "env",
    ),
    "child_python_rebinding": (
        "import subprocess, sys\n"
        "from helpers import CHILD_PYTHON\n"
        "CHILD_PYTHON = sys.executable\n"
        "subprocess.run([CHILD_PYTHON, 'x.py'])\n",
        "alias",
    ),
    "child_python_parameter": (
        "import subprocess, sys\n"
        "def launch(CHILD_PYTHON):\n"
        "    subprocess.run([CHILD_PYTHON, 'x.py'])\n"
        "launch(sys.executable)\n",
        "alias",
        2,  # the untrusted binding and the raw call-site argument
    ),
    "child_python_walrus": (
        "import subprocess, sys\n"
        "if (CHILD_PYTHON := sys.executable):\n"
        "    subprocess.run([CHILD_PYTHON, 'x.py'])\n",
        "alias",
    ),
    "child_python_provenance_which": (
        "import shutil, subprocess\n"
        "CHILD_PYTHON = shutil.which('python3')\n"
        "subprocess.run([CHILD_PYTHON, 'x.py'])\n",
        "alias",
    ),
    "child_python_provenance_abspath": (
        "import os, subprocess\n"
        "CHILD_PYTHON = os.path.abspath('python3')\n"
        "subprocess.run([CHILD_PYTHON, 'x.py'])\n",
        "alias",
    ),
    "env_branch_raw_binding": (
        "import os, subprocess, sys\n"
        "if os.environ.get('X'):\n"
        "    env = {'PATH': os.path.dirname(sys.executable)}\n"
        "else:\n"
        "    env = dict(os.environ)\n"
        "subprocess.run(['bash', '-c', 'x'], env=env)\n",
        "env",
    ),
    "executable_none_falls_back_to_args": (
        "import subprocess, sys\n"
        "subprocess.run(args=[sys.executable, 'x.py'], executable=None)\n",
        "direct",
    ),
    "helper_parameter_positional": (
        "import subprocess, sys\n"
        "def _run_child(program):\n"
        "    subprocess.run([program, 'x.py'])\n"
        "_run_child(sys.executable)\n",
        "alias",
    ),
    "helper_parameter_keyword": (
        "import subprocess, sys\n"
        "def _run_child(program):\n"
        "    subprocess.run([program, 'x.py'])\n"
        "_run_child(program=sys.executable)\n",
        "alias",
    ),
    "env_outer_mutation_inner_update": (
        "import os, subprocess, sys\n"
        "env = os.environ.copy()\n"
        "env['PATH'] = os.path.dirname(sys.executable)\n"
        "def helper():\n"
        "    env.update({'X': '1'})\n"
        "    subprocess.run(['bash', '-c', 'x'], env=env)\n",
        "env",
    ),
    "env_helper_via_name": (
        "import os, subprocess, sys\n"
        "def make_env():\n"
        "    return {'PATH': os.path.dirname(sys.executable)}\n"
        "env = make_env()\n"
        "subprocess.run(['bash', '-c', 'x'], env=env)\n",
        "env",
    ),
    "argv_later_element_fstring": (
        "import subprocess, sys\n"
        "subprocess.run(['bash', '-c', f'{sys.executable} run.py'])\n",
        "direct",
    ),
    "argv_later_element_raw": (
        "import subprocess, sys\n"
        "subprocess.run(['bash', '-c', sys.executable])\n",
        "direct",
    ),
    "interpreter_helper": (
        "import os, subprocess, sys\n"
        "def _interpreter():\n"
        "    return os.path.abspath(sys.executable)\n"
        "subprocess.run([_interpreter(), '-m', 'pytest'], cwd='/tmp')\n",
        "alias",
    ),
    "interpreter_helper_local": (
        "import subprocess, sys\n"
        "def _interpreter():\n"
        "    path = sys.executable\n"
        "    return path\n"
        "subprocess.run([_interpreter(), '-m', 'pytest'], cwd='/tmp')\n",
        "alias",
    ),
    "environ_subscript": (
        "import os, subprocess, sys\n"
        "os.environ['PATH'] = os.path.dirname(sys.executable) + ':/usr/bin'\n"
        "subprocess.run(['bash', '-c', 'python3 x'])\n",
        "env",
    ),
    "monkeypatch_setenv": (
        "import os, sys\n"
        "def test_x(monkeypatch):\n"
        "    monkeypatch.setenv('PATH', os.path.dirname(sys.executable))\n",
        "env",
    ),
    "setenv_keyword": (
        "import os, sys\n"
        "def test_x(monkeypatch):\n"
        "    monkeypatch.setenv('PATH', value=os.path.dirname(sys.executable))\n",
        "env",
    ),
    "setenv_all_keyword": (
        "import os, sys\n"
        "def test_x(monkeypatch):\n"
        "    monkeypatch.setenv(name='PATH', value=os.path.dirname(sys.executable))\n",
        "env",
    ),
    "environ_setdefault": (
        "import os, sys\n"
        "os.environ.setdefault('PATH', os.path.dirname(sys.executable))\n",
        "env",
    ),
    "container_insert": (
        "import subprocess, sys\n"
        "cmd = ['-m', 'pytest']\n"
        "cmd.insert(0, sys.executable)\n"
        "subprocess.run(cmd)\n",
        "alias",
    ),
    "container_iaug": (
        "import subprocess, sys\n"
        "cmd = []\n"
        "cmd += [sys.executable, 'x.py']\n"
        "subprocess.run(cmd)\n",
        "alias",
    ),
    "container_subscript": (
        "import subprocess, sys\n"
        "cmd = ['x.py']\n"
        "cmd[0] = sys.executable\n"
        "subprocess.run(cmd)\n",
        "alias",
    ),
    "container_same_line": (
        "import subprocess, sys\n"
        "cmd = ['x.py']; cmd.insert(0, sys.executable); subprocess.run(cmd)\n",
        "alias",
    ),
    "container_starred": (
        "import subprocess, sys\n"
        "cmd = ['x.py']\n"
        "cmd[0] = sys.executable\n"
        "subprocess.run([*cmd])\n",
        "alias",
    ),
    "container_slice": (
        "import subprocess, sys\n"
        "cmd = ['x.py']\n"
        "cmd[0] = sys.executable\n"
        "subprocess.run(cmd[0:])\n",
        "alias",
    ),
    "container_executable_element": (
        "import subprocess, sys\n"
        "cmd = ['x.py']\n"
        "cmd[0] = sys.executable\n"
        "subprocess.run(['shown'], executable=cmd[0])\n",
        "executable",
    ),
    "relative_basename": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([os.path.basename(CHILD_PYTHON), 'x.py'])\n",
        "relative",
    ),
    "relative_relpath": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([os.path.relpath(CHILD_PYTHON), 'x.py'])\n",
        "relative",
    ),
    "relative_fstring": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([f'{CHILD_PYTHON}/x', 'x.py'])\n",
        "relative",
    ),
    "relative_percent": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run(['%s/x' % CHILD_PYTHON])\n",
        "relative",
    ),
    "relative_concat": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([CHILD_PYTHON + '/x'])\n",
        "relative",
    ),
    "relative_bound_argv": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "cmd = [os.path.basename(CHILD_PYTHON), 'x.py']\n"
        "subprocess.run(cmd)\n",
        "relative",
    ),
    "relative_container_subscript": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "cmd = ['x.py']\n"
        "cmd[0] = os.path.basename(CHILD_PYTHON)\n"
        "subprocess.run(cmd)\n",
        "relative",
    ),
    "relative_helper_argument": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "def _run(program):\n"
        "    subprocess.run([program, 'x.py'])\n"
        "_run(os.path.basename(CHILD_PYTHON))\n",
        "relative",
    ),
    "vars_write": (
        "import subprocess\n"
        "import helpers\n"
        "vars(helpers)['CHILD_PYTHON'] = '/usr/bin/python3'\n"
        "subprocess.run([helpers.CHILD_PYTHON, 'x.py'])\n",
        "alias",
    ),
    "vars_write_dynamic_key": (
        "import subprocess\n"
        "import helpers\n"
        "key = 'CHILD_PYTHON'\n"
        "vars(helpers)[key] = '/usr/bin/python3'\n"
        "subprocess.run([helpers.CHILD_PYTHON, 'x.py'])\n",
        "alias",
    ),
    "relative_two_hop_argv": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "program = os.path.basename(CHILD_PYTHON)\n"
        "argv = [program, '-m', 'pytest']\n"
        "subprocess.run(argv)\n",
        "relative",
    ),
    "relative_join": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "relative_bin = os.path.join(os.pardir, 'venvbin')\n"
        "subprocess.run(\n"
        "    [os.path.join(relative_bin, os.path.basename(CHILD_PYTHON))])\n",
        "relative",
    ),
    "relative_join_pardir": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run(\n"
        "    [os.path.join(os.pardir, os.path.basename(CHILD_PYTHON))])\n",
        "relative",
    ),
    "relative_join_nested": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run(\n"
        "    [os.path.join(\n"
        "        os.path.join('rel', os.path.basename(CHILD_PYTHON)), 'x')])\n",
        "relative",
    ),
    "tuple_unpack_program": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "def _launch():\n"
        "    name = os.path.basename(CHILD_PYTHON)\n"
        "    return name, '/tmp'\n"
        "program, cwd = _launch()\n"
        "subprocess.run([program, '-c', 'x'], cwd=cwd)\n",
        "relative",
    ),
    "helper_argument_raw": (
        "import subprocess, sys\n"
        "def _cmd(extra):\n"
        "    return [sys.executable, *extra]\n"
        "subprocess.run(_cmd(['-m', 'pytest']))\n",
        "alias",
    ),
    "helper_argument_relative": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "def _cmd(prog):\n"
        "    return [prog, '-m', 'pytest']\n"
        "subprocess.run(_cmd(os.path.basename(CHILD_PYTHON)))\n",
        "relative",
    ),
    "helper_zero_arg_return": (
        "import subprocess, sys\n"
        "def _cmd():\n"
        "    return [sys.executable]\n"
        "subprocess.run(_cmd())\n",
        "alias",
    ),
    "concat_relative_left_name": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "argv = [os.path.basename(CHILD_PYTHON), '-m']\n"
        "subprocess.run(argv + ['pytest'])\n",
        "relative",
    ),
    "tuple_return_raw": (
        "import subprocess, sys\n"
        "def _launch():\n"
        "    return sys.executable, '/tmp'\n"
        "program, cwd = _launch()\n"
        "subprocess.run([program], cwd=cwd)\n",
        "alias",
    ),
    "tuple_return_raw_list": (
        "import subprocess, sys\n"
        "def _launch():\n"
        "    return [sys.executable, '/tmp']\n"
        "program, cwd = _launch()\n"
        "subprocess.run([program], cwd=cwd)\n",
        "alias",
    ),
    "concat_right_dotdot": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run(['..' + CHILD_PYTHON])\n",
        "relative",
    ),
    "concat_right_bin": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run(['bin/' + CHILD_PYTHON])\n",
        "relative",
    ),
    "fixture_return_raw": (
        "import subprocess, sys\n"
        "import pytest\n"
        "@pytest.fixture\n"
        "def py():\n"
        "    return sys.executable\n"
        "def test_x(py, tmp_path):\n"
        "    subprocess.run([py, 'x.py'], cwd=tmp_path)\n",
        "alias",
    ),
    "fixture_return_bare_decorator": (
        "import subprocess, sys\n"
        "from pytest import fixture\n"
        "@fixture\n"
        "def py():\n"
        "    return sys.executable\n"
        "def test_x(py, tmp_path):\n"
        "    subprocess.run([py, 'x.py'], cwd=tmp_path)\n",
        "alias",
    ),
    "fixture_return_called_decorator": (
        "import subprocess, sys\n"
        "import pytest\n"
        "@pytest.fixture()\n"
        "def py():\n"
        "    return sys.executable\n"
        "def test_x(py, tmp_path):\n"
        "    subprocess.run([py, 'x.py'], cwd=tmp_path)\n",
        "alias",
    ),
    "spread_args_dict": (
        "import subprocess, sys\n"
        "subprocess.run(**{'args': [sys.executable]})\n",
        "direct",
    ),
    "spread_executable_dict": (
        "import subprocess, sys\n"
        "subprocess.run(['x'], **{'executable': sys.executable})\n",
        "executable",
    ),
    "sys_star_direct": (
        "import subprocess\n"
        "from sys import *\n"
        "subprocess.run([executable])\n",
        "direct",
    ),
    "sys_star_two_hop": (
        "import subprocess\n"
        "from sys import *\n"
        "PY = executable\n"
        "subprocess.run([PY])\n",
        "alias",
    ),
    "alias_basename": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "real = CHILD_PYTHON\n"
        "subprocess.run([os.path.basename(real), '-c', 'pass'])\n",
        "relative",
    ),
    "alias_relpath": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "real = CHILD_PYTHON\n"
        "subprocess.run([os.path.relpath(real), '-c', 'pass'])\n",
        "relative",
    ),
    "alias_helper_argument": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "def _run_child(program, code):\n"
        "    subprocess.run([program, '-c', code])\n"
        "real = CHILD_PYTHON\n"
        "_run_child(os.path.basename(real), 'x')\n",
        "relative",
    ),
    "relative_format_argument": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run(\n"
        "    ['{}'.format(os.path.basename(CHILD_PYTHON)), 'x.py'])\n",
        "relative",
    ),
    "relative_format_receiver": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run(['{}'.format(CHILD_PYTHON)])\n",
        "relative",
    ),
    "alias_attribute_write": (
        "import subprocess\n"
        "import helpers\n"
        "import helpers as h\n"
        "h.CHILD_PYTHON = 'git'\n"
        "subprocess.run([helpers.CHILD_PYTHON, 'x.py'])\n",
        "alias",
    ),
    "alias_setattr_write": (
        "import subprocess\n"
        "import helpers\n"
        "import helpers as h\n"
        "setattr(h, 'CHILD_PYTHON', 'git')\n"
        "subprocess.run([helpers.CHILD_PYTHON, 'x.py'])\n",
        "alias",
    ),
    "dynamic_getattr": (
        "import subprocess, sys\n"
        "subprocess.run([getattr(sys, 'executable'), 'x.py'])\n",
        "direct",
    ),
    "dynamic_getattr_alias": (
        "import subprocess\n"
        "import sys as s\n"
        "subprocess.run([getattr(s, 'executable'), 'x.py'])\n",
        "direct",
    ),
    "dynamic_dict": (
        "import subprocess, sys\n"
        "subprocess.run([sys.__dict__['executable'], 'x.py'])\n",
        "direct",
    ),
    "dynamic_vars": (
        "import subprocess, sys\n"
        "subprocess.run([vars(sys)['executable'], 'x.py'])\n",
        "direct",
    ),
    "dynamic_import": (
        "import subprocess\n"
        "subprocess.run([__import__('sys').executable, 'x.py'])\n",
        "direct",
    ),
    "dynamic_getattr_import": (
        "import subprocess\n"
        "subprocess.run(\n"
        "    [getattr(__import__('sys'), 'executable'), '-c', 'pass'])\n",
        "direct",
    ),
    "dynamic_vars_import": (
        "import subprocess\n"
        "subprocess.run(\n"
        "    [vars(__import__('sys'))['executable'], '-c', 'pass'])\n",
        "direct",
    ),
    "dynamic_dict_import": (
        "import subprocess\n"
        "subprocess.run(\n"
        "    [__import__('sys').__dict__['executable'], '-c', 'pass'])\n",
        "direct",
    ),
    "relative_empty_list_concat": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([] + [os.path.basename(CHILD_PYTHON), 'x.py'])\n",
        "relative",
    ),
    "relative_empty_concat_name": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "argv = [os.path.basename(CHILD_PYTHON)]\n"
        "subprocess.run([] + argv)\n",
        "relative",
    ),
    "relative_empty_append": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "argv = []\n"
        "argv.append(os.path.basename(CHILD_PYTHON))\n"
        "subprocess.run(argv)\n",
        "relative",
    ),
    "relative_empty_extend": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "argv = []\n"
        "argv.extend([os.path.basename(CHILD_PYTHON), 'x.py'])\n"
        "subprocess.run(argv)\n",
        "relative",
    ),
    "relative_cleared_append": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "argv = ['git']\n"
        "argv.clear()\n"
        "argv.append(os.path.basename(CHILD_PYTHON))\n"
        "subprocess.run(argv)\n",
        "relative",
    ),
    "relative_empty_iadd": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "argv = []\n"
        "argv += [os.path.basename(CHILD_PYTHON), 'x.py']\n"
        "subprocess.run(argv)\n",
        "relative",
    ),
    "relative_ifexp": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "flag = True\n"
        "subprocess.run(\n"
        "    [os.path.basename(CHILD_PYTHON) if flag else 'git'])\n",
        "relative",
    ),
    "relative_ifexp_list_inline": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "flag = True\n"
        "subprocess.run(\n"
        "    [os.path.basename(CHILD_PYTHON)] if flag else ['git', 'x'])\n",
        "relative",
    ),
    "relative_ifexp_list_name": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "flag = True\n"
        "real = os.path.basename(CHILD_PYTHON)\n"
        "subprocess.run([real] if flag else ['git'])\n",
        "relative",
    ),
    "relative_ifexp_list_path_name": (
        "import subprocess\n"
        "from pathlib import Path\n"
        "from helpers import CHILD_PYTHON\n"
        "flag = True\n"
        "subprocess.run(\n"
        "    [Path(CHILD_PYTHON).name] if flag else ['git'])\n",
        "relative",
    ),
    "relative_ifexp_list_relpath": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "flag = True\n"
        "subprocess.run(\n"
        "    [os.path.relpath(CHILD_PYTHON)] if flag else ['git'])\n",
        "relative",
    ),
    "relative_ifexp_empty_first_arm": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "flag = True\n"
        "subprocess.run(\n"
        "    [] if flag else [os.path.basename(CHILD_PYTHON)])\n",
        "relative",
    ),
    "relative_split_index_one": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([os.path.split(CHILD_PYTHON)[1]])\n",
        "relative",
    ),
    "relative_split_index_minus_one": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([os.path.split(CHILD_PYTHON)[-1]])\n",
        "relative",
    ),
    "relative_rsplit_basename": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([CHILD_PYTHON.rsplit('/', 1)[-1]])\n",
        "relative",
    ),
    "relative_split_method_basename": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([CHILD_PYTHON.split('/')[-1]])\n",
        "relative",
    ),
    "relative_split_method_index_zero": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([CHILD_PYTHON.split('/')[0]])\n",
        "relative",
    ),
    "relative_rsplit_unlimited_index_zero": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([CHILD_PYTHON.rsplit('/')[0]])\n",
        "relative",
    ),
    "relative_split_maxsplit_positive_index_zero": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([CHILD_PYTHON.split('/', 1)[0]])\n",
        "relative",
    ),
    "relative_import_os_path_split": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run(\n"
        "    [__import__('os').path.split(CHILD_PYTHON)[1], 'x.py'])\n",
        "relative",
    ),
    "relative_import_os_path_basename": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run(\n"
        "    [__import__('os').path.basename(CHILD_PYTHON)])\n",
        "relative",
    ),
    "relative_rsplit_kw_maxsplit_one_tail": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run(\n"
        "    [CHILD_PYTHON.rsplit('/', maxsplit=1)[-1]])\n",
        "relative",
    ),
    "relative_split_kw_maxsplit_negative_index_zero": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run(\n"
        "    [CHILD_PYTHON.split('/', maxsplit=-1)[0]])\n",
        "relative",
    ),
    "relative_nonliteral_kw_maxsplit": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "m = 1\n"
        "subprocess.run([CHILD_PYTHON.rsplit('/', maxsplit=m)[0]])\n",
        "relative",
    ),
    "binding_module_level": (
        "import sys\n"
        "PY = sys.executable\n",
        "alias",
    ),
    "binding_function_local": (
        "import sys\n"
        "def f():\n"
        "    PY = sys.executable\n"
        "    return PY\n",
        "alias",
    ),
    "relative_ifexp_name_chain": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "flag = True\n"
        "real = os.path.basename(CHILD_PYTHON)\n"
        "argv = [real]\n"
        "subprocess.run(argv if flag else ['git'])\n",
        "relative",
    ),
    "relative_path_name": (
        "import subprocess\n"
        "from pathlib import Path\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([Path(CHILD_PYTHON).name])\n",
        "relative",
    ),
    "relative_path_stem": (
        "import pathlib, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([pathlib.Path(CHILD_PYTHON).stem])\n",
        "relative",
    ),
    "dynamic_escaped_executable": (
        "import subprocess, sys\n"
        "subprocess.run([getattr(sys, '\\u0065xecutable'), 'x.py'])\n",
        "direct",
    ),
}

_LEGITIMATE = {
    "child_python": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([CHILD_PYTHON, 'x.py'])\n"
    ),
    "helpers_attribute": (
        "import subprocess\n"
        "import helpers\n"
        "subprocess.run([helpers.CHILD_PYTHON, 'x.py'])\n"
    ),
    "args_with_executable_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run(args=['bash', '-c', f'{CHILD_PYTHON} run.py'], "
        "executable='/bin/bash')\n"
    ),
    "walrus_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "if (PY := CHILD_PYTHON):\n"
        "    subprocess.run([PY, 'x.py'])\n"
    ),
    "parameter_default_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "def _run(program=CHILD_PYTHON):\n"
        "    subprocess.run([program, 'x.py'])\n"
    ),
    "for_target_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "for PY in (CHILD_PYTHON,):\n"
        "    subprocess.run([PY, 'x.py'])\n"
    ),
    "comprehension_target_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "[subprocess.run([PY, 'x.py']) for PY in (CHILD_PYTHON,)]\n"
    ),
    "bound_helper_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "def _interpreter():\n"
        "    return CHILD_PYTHON\n"
        "cmd = [_interpreter(), 'x.py']\n"
        "subprocess.run(cmd)\n"
    ),
    "bash_launch": (
        "import subprocess\n"
        "subprocess.run(['bash', '-c', 'x'])\n"
    ),
    "asyncio_exec_literal_bash_clean": (
        "import asyncio\n"
        "async def f():\n"
        "    await asyncio.create_subprocess_exec("
        "'/bin/bash', '-c', 'python3 -m pytest')\n"
    ),
    "asyncio_shell_cmd_literal_clean": (
        "import asyncio\n"
        "async def f():\n"
        "    await asyncio.create_subprocess_shell("
        "cmd='python3 -m pytest')\n"
    ),
    "asyncio_shell_cmd_child_python_clean": (
        "import asyncio\n"
        "from helpers import CHILD_PYTHON\n"
        "async def f():\n"
        "    await asyncio.create_subprocess_shell(cmd=CHILD_PYTHON)\n"
    ),
    "asyncio_exec_child_python_tail_clean": (
        "import asyncio\n"
        "from helpers import CHILD_PYTHON\n"
        "async def f():\n"
        "    await asyncio.create_subprocess_exec("
        "'/bin/bash', '-c', f'{CHILD_PYTHON} -m pytest')\n"
    ),
    "asyncio_exec_helper_tail_child_python_clean": (
        "import asyncio\n"
        "from helpers import CHILD_PYTHON\n"
        "async def _run(cmd):\n"
        "    await asyncio.create_subprocess_exec('/bin/bash', '-c', cmd)\n"
        "async def f():\n"
        "    await _run(CHILD_PYTHON)\n"
    ),
    "data_only": (
        "import subprocess, sys\n"
        "EXAMPLE = \"subprocess.run([sys.executable, 'x.py'])\"\n"
        "# subprocess.run([sys.executable, 'x.py'])\n"
        "subprocess.run(['bash', '-c', 'x'])\n"
    ),
    "interpreter_helper_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "def _interpreter():\n"
        "    return CHILD_PYTHON\n"
        "subprocess.run([_interpreter(), '-m', 'pytest'], cwd='/tmp')\n"
    ),
    "shebang_concat_chain_clean": (
        "from pathlib import Path\n"
        "from helpers import CHILD_PYTHON\n"
        "Path('runner').write_text('#!' + ' ' + CHILD_PYTHON + '\\n')\n"
    ),
    "star_import_unused_clean": (
        "import subprocess\n"
        "from constants import *\n"
        "subprocess.run(['bash', '-c', 'x'])\n"
    ),
    "interpreter_helper_local_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "def _interpreter():\n"
        "    path = CHILD_PYTHON\n"
        "    return path\n"
        "subprocess.run([_interpreter(), '-m', 'pytest'], cwd='/tmp')\n"
    ),
    "environ_subscript_clean": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "os.environ['PATH'] = os.path.dirname(CHILD_PYTHON) + ':/usr/bin'\n"
        "subprocess.run(['bash', '-c', 'x'])\n"
    ),
    "monkeypatch_setenv_clean": (
        "import os\n"
        "from helpers import CHILD_PYTHON\n"
        "def test_x(monkeypatch):\n"
        "    monkeypatch.setenv('PATH', os.path.dirname(CHILD_PYTHON))\n"
    ),
    "setenv_keyword_clean": (
        "import os\n"
        "from helpers import CHILD_PYTHON\n"
        "def test_x(monkeypatch):\n"
        "    monkeypatch.setenv(name='PATH', value=os.path.dirname(CHILD_PYTHON))\n"
    ),
    "environ_setdefault_clean": (
        "import os\n"
        "from helpers import CHILD_PYTHON\n"
        "os.environ.setdefault('PATH', os.path.dirname(CHILD_PYTHON))\n"
    ),
    "env_helper_argument_clean": (
        "import os, subprocess\n"
        "def _env(extra):\n"
        "    env = os.environ.copy()\n"
        "    env.update(extra)\n"
        "    return env\n"
        "subprocess.run(['bash', '-c', 'x'], env=_env({'PATH': '/usr/bin'}))\n"
    ),
    "env_helper_parameter_clean": (
        "import os, subprocess\n"
        "def _run(env):\n"
        "    subprocess.run(['bash', '-c', 'x'], env=env)\n"
        "_run(env={'PATH': '/usr/bin'})\n"
    ),
    "env_helper_mutation_subscript_clean": (
        "import os, subprocess\n"
        "def _run(env):\n"
        "    env['PATH'] = '/usr/bin'\n"
        "    subprocess.run(['bash', '-c', 'x'], env=env)\n"
        "_run(env={'PATH': '/usr/bin'})\n"
    ),
    "env_helper_mutation_update_clean": (
        "import os, subprocess\n"
        "def _run(env):\n"
        "    env.update({'PATH': '/usr/bin'})\n"
        "    subprocess.run(['bash', '-c', 'x'], env=env)\n"
        "_run(env={'PATH': '/usr/bin'})\n"
    ),
    "env_helper_caller_local_clean": (
        "import os, subprocess\n"
        "def _run(env):\n"
        "    subprocess.run(['bash', '-c', 'x'], env=env)\n"
        "def test_x():\n"
        "    extra = {'PATH': '/usr/bin'}\n"
        "    _run(env=extra)\n"
    ),
    "attribute_write_clean": (
        "import subprocess\n"
        "import helpers\n"
        "subprocess.run([helpers.CHILD_PYTHON, 'x.py'])\n"
    ),
    "dynamic_global_write_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([CHILD_PYTHON, 'x.py'])\n"
    ),
    "dynamic_vars_argument_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "class Box:\n"
        "    pass\n"
        "box = Box()\n"
        "vars(box)['CHILD_PYTHON'] = 'git'\n"
        "subprocess.run([CHILD_PYTHON, 'x.py'])\n"
    ),
    "function_locals_write_clean": (
        "import subprocess, sys\n"
        "from helpers import CHILD_PYTHON\n"
        "def f():\n"
        "    locals()['PY'] = sys.executable\n"
        "subprocess.run([CHILD_PYTHON, 'x.py'])\n"
    ),
    "function_vars_write_clean": (
        "import subprocess, sys\n"
        "from helpers import CHILD_PYTHON\n"
        "def f():\n"
        "    vars()['PY'] = sys.executable\n"
        "subprocess.run([CHILD_PYTHON, 'x.py'])\n"
    ),
    "class_body_locals_write_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "class C:\n"
        "    locals()['CHILD_PYTHON'] = 'git'\n"
        "subprocess.run([CHILD_PYTHON, 'x.py'])\n"
    ),
    "function_locals_update_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "def f():\n"
        "    locals().update(CHILD_PYTHON='git')\n"
        "subprocess.run([CHILD_PYTHON, 'x.py'])\n"
    ),
    "dynamic_update_plain_dict_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "box = {}\n"
        "box.update(CHILD_PYTHON='git')\n"
        "subprocess.run([CHILD_PYTHON, 'x.py'])\n"
    ),
    "dynamic_setattr_plain_object_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "class Box:\n"
        "    pass\n"
        "box = Box()\n"
        "setattr(box, 'CHILD_PYTHON', 'git')\n"
        "subprocess.run([CHILD_PYTHON, 'x.py'])\n"
    ),
    "dynamic_setitem_plain_dict_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "box = {}\n"
        "box.__setitem__('CHILD_PYTHON', 'git')\n"
        "subprocess.run([CHILD_PYTHON, 'x.py'])\n"
    ),
    "container_call_result_clean": (
        "import sys\n"
        "PYTEST = _launched(sys.executable, ['-m', 'pytest'])\n"
    ),
    "container_literal_clean": (
        "MARKER = 'executable'\n"
        "PYTEST = ['python3', '-m', 'pytest']\n"
    ),
    "container_ifexp_literal_clean": (
        "MARKER = 'executable'\n"
        "flag = True\n"
        "PYTEST = ['python3'] if flag else ['x']\n"
    ),
    "asyncio_exec_child_python_clean": (
        "import asyncio\n"
        "from helpers import CHILD_PYTHON\n"
        "async def f():\n"
        "    await asyncio.create_subprocess_exec(CHILD_PYTHON, "
        "'-m', 'pytest')\n"
    ),
    "asyncio_shell_literal_clean": (
        "import asyncio\n"
        "async def f():\n"
        "    await asyncio.create_subprocess_shell('python3 -m pytest')\n"
    ),
    "asyncio_shell_child_python_bare_clean": (
        "import asyncio\n"
        "from helpers import CHILD_PYTHON\n"
        "async def f():\n"
        "    await asyncio.create_subprocess_shell(CHILD_PYTHON)\n"
    ),
    "asyncio_run_clean": (
        "import asyncio\n"
        "async def go():\n"
        "    pass\n"
        "asyncio.run(go())\n"
    ),
    # asyncio.run is not a process launch; a raw argument is still not a
    # child launch. This arm pins the module/function pairing (a name-only
    # match would treat asyncio.run as subprocess.run and report it).
    "asyncio_run_raw_argument_clean": (
        "import asyncio, sys\n"
        "asyncio.run(sys.executable)\n"
    ),
    "basename_spread_clean": (
        "import os, subprocess\n"
        "subprocess.run([os.path.basename(**{'p': 'relative/tool'}), "
        "'x.py'])\n"
    ),
    "basename_spread_nonliteral_clean": (
        "import os, subprocess\n"
        "kw = {'p': 'relative/tool'}\n"
        "subprocess.run([os.path.basename(**kw), 'x.py'])\n"
    ),
    "basename_keyword_clean": (
        "import os, subprocess\n"
        "subprocess.run([os.path.basename(p='relative/tool'), 'x.py'])\n"
    ),
    "relpath_keyword_clean": (
        "import os, subprocess\n"
        "subprocess.run([os.path.relpath(path='relative/tool'), 'x.py'])\n"
    ),
    "delegation_clean": (
        "from helpers import CHILD_PYTHON\n"
        "backlog._run_capture([CHILD_PYTHON, '-c', 'pass'])\n"
    ),
    "class_attribute_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "class C:\n"
        "    PY = CHILD_PYTHON\n"
        "subprocess.run([C.PY, 'x'])\n"
    ),
    "match_capture_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "match 'x':\n"
        "    case PY:\n"
        "        subprocess.run([CHILD_PYTHON, 'x'])\n"
    ),
    "indirect_attribute_write_clean": (
        "import subprocess\n"
        "import helpers\n"
        "helpers.__dict__.get('CHILD_PYTHON')\n"
        "subprocess.run([helpers.CHILD_PYTHON, 'x.py'])\n"
    ),
    "container_insert_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "cmd = ['-m', 'pytest']\n"
        "cmd.insert(0, CHILD_PYTHON)\n"
        "subprocess.run(cmd)\n"
    ),
    "container_iaug_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "cmd = []\n"
        "cmd += [CHILD_PYTHON, 'x.py']\n"
        "subprocess.run(cmd)\n"
    ),
    "container_subscript_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "cmd = ['x.py']\n"
        "cmd[0] = CHILD_PYTHON\n"
        "subprocess.run(cmd)\n"
    ),
    "container_same_line_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "cmd = ['x.py']; cmd.insert(0, CHILD_PYTHON); subprocess.run(cmd)\n"
    ),
    "container_starred_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "cmd = ['x.py']\n"
        "cmd[0] = CHILD_PYTHON\n"
        "subprocess.run([*cmd])\n"
    ),
    "container_slice_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "cmd = ['x.py']\n"
        "cmd[0] = CHILD_PYTHON\n"
        "subprocess.run(cmd[0:])\n"
    ),
    "container_executable_element_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "cmd = ['x.py']\n"
        "cmd[0] = CHILD_PYTHON\n"
        "subprocess.run(['shown'], executable=cmd[0])\n"
    ),
    # The helper's `path` must resolve in the HELPER's scope: the calling
    # function's same-named LOCAL is not the value the helper returns.
    "helper_local_shadowed_by_caller": (
        "import os, subprocess, sys\n"
        "def _interpreter():\n"
        "    path = '/usr/bin'\n"
        "    return os.path.join(path, 'python3')\n"
        "def _caller():\n"
        "    path = '/nowhere'\n"
        "    subprocess.run([_interpreter(), 'x.py'])\n"
    ),
    "basename_not_a_launch": (
        "import os\n"
        "from helpers import CHILD_PYTHON\n"
        "name = os.path.basename(CHILD_PYTHON)\n"
        "(Path('/tmp') / name).symlink_to(CHILD_PYTHON)\n"
    ),
    "dirname_join_absolute": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([os.path.join(os.path.dirname(CHILD_PYTHON), 'x')])\n"
    ),
    "list_concat_absolute": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "argv = ['-c', 'pass']\n"
        "subprocess.run([CHILD_PYTHON] + argv)\n"
    ),
    "vars_write_other_name_clean": (
        "import subprocess\n"
        "import helpers\n"
        "vars(other)['CHILD_PYTHON'] = '/usr/bin/python3'\n"
        "subprocess.run([helpers.CHILD_PYTHON, 'x.py'])\n"
    ),
    "join_absolute_literal": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run(\n"
        "    [os.path.join('/usr/bin', os.path.basename(CHILD_PYTHON))])\n"
    ),
    "join_plain_relative": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([os.path.join('rel', 'x')])\n"
    ),
    "tuple_return_absolute": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "def _launch():\n"
        "    return str(CHILD_PYTHON), '/tmp'\n"
        "program, cwd = _launch()\n"
        "subprocess.run([program], cwd=cwd)\n"
    ),
    "helper_parameter_not_program": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "def _cmd(extra):\n"
        "    return [CHILD_PYTHON, *extra]\n"
        "subprocess.run(_cmd(['-m', 'pytest']))\n"
    ),
    "concat_clean_left_then_constant": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "argv = ['-m', 'pytest']\n"
        "subprocess.run(argv + [CHILD_PYTHON])\n"
    ),
    "nested_return_not_resolved": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "def _outer():\n"
        "    def _inner():\n"
        "        return os.path.basename(CHILD_PYTHON), '/tmp'\n"
        "    return CHILD_PYTHON, '/tmp'\n"
        "program, cwd = _outer()\n"
        "subprocess.run([program, '-c', 'x'], cwd=cwd)\n"
    ),
    "tuple_return_child_python_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "def _launch():\n"
        "    return CHILD_PYTHON, '/tmp'\n"
        "program, cwd = _launch()\n"
        "subprocess.run([program], cwd=cwd)\n"
    ),
    "fixture_return_child_python_clean": (
        "import subprocess\n"
        "import pytest\n"
        "from helpers import CHILD_PYTHON\n"
        "@pytest.fixture\n"
        "def py():\n"
        "    return CHILD_PYTHON\n"
        "def test_x(py, tmp_path):\n"
        "    subprocess.run([py, 'x.py'], cwd=tmp_path)\n"
    ),
    "fixture_ordinary_param_clean": (
        "import subprocess, sys\n"
        "def py():\n"
        "    return sys.executable\n"
        "def test_x(py, tmp_path):\n"
        "    subprocess.run([py, 'x.py'], cwd=tmp_path)\n"
    ),
    "spread_other_keys_clean": (
        "import subprocess, sys\n"
        "subprocess.run(**{'env': {}})\n"
    ),
    "other_star_import_clean": (
        "import subprocess\n"
        "from fractions import *\n"
        "subprocess.run([executable])\n"
    ),
    "alias_nonaccepted_clean": (
        "import os, subprocess\n"
        "real = 'git'\n"
        "subprocess.run([os.path.basename(real)])\n"
    ),
    "alias_mixed_binding_clean": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "real = CHILD_PYTHON\n"
        "real = 'git'\n"
        "subprocess.run([os.path.basename(real)])\n"
    ),
    "format_no_accepted_clean": (
        "import subprocess\n"
        "subprocess.run(['{}'.format('x')])\n"
    ),
    "alias_write_other_module_clean": (
        "import subprocess\n"
        "import helpers\n"
        "import other as o\n"
        "o.X = 'git'\n"
        "subprocess.run([helpers.CHILD_PYTHON, 'x.py'])\n"
    ),
    "dynamic_getattr_version_clean": (
        "import subprocess, sys\n"
        "subprocess.run([getattr(sys, 'version'), 'x.py'])\n"
    ),
    "dynamic_getattr_other_module_clean": (
        "import subprocess, sys\n"
        "import os\n"
        "subprocess.run([getattr(os, 'executable'), 'x.py'])\n"
    ),
    "dynamic_dict_version_clean": (
        "import subprocess, sys\n"
        "subprocess.run([sys.__dict__['version'], 'x.py'])\n"
    ),
    "dynamic_import_os_clean": (
        "import subprocess\n"
        "subprocess.run([__import__('os').executable, 'x.py'])\n"
    ),
    "dynamic_getattr_import_os_clean": (
        "import subprocess\n"
        "subprocess.run(\n"
        "    [getattr(__import__('os'), 'executable'), '-c', 'pass'])\n"
    ),
    "empty_mutation_nonempty_clean": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "argv = ['git']\n"
        "argv.append(os.path.basename(CHILD_PYTHON))\n"
        "subprocess.run(argv)\n"
    ),
    "empty_mutation_after_append_clean": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "argv = []\n"
        "argv.append('git')\n"
        "argv.append(os.path.basename(CHILD_PYTHON))\n"
        "subprocess.run(argv)\n"
    ),
    "ifexp_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "flag = True\n"
        "subprocess.run([CHILD_PYTHON if flag else 'git'])\n"
    ),
    "ifexp_list_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "flag = True\n"
        "subprocess.run(['git'] if flag else ['git', 'x'])\n"
    ),
    "ifexp_list_accepted_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "flag = True\n"
        "subprocess.run([CHILD_PYTHON] if flag else ['git'])\n"
    ),
    "ifexp_empty_arm_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "flag = True\n"
        "subprocess.run([] if flag else ['git'])\n"
    ),
    "split_index_zero_clean": (
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([os.path.split(CHILD_PYTHON)[0]])\n"
    ),
    "rsplit_one_index_zero_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([CHILD_PYTHON.rsplit('/', 1)[0]])\n"
    ),
    "rsplit_kw_maxsplit_one_index_zero_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([CHILD_PYTHON.rsplit('/', maxsplit=1)[0]])\n"
    ),
    "split_kw_maxsplit_zero_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([CHILD_PYTHON.split('/', maxsplit=0)[0]])\n"
        "subprocess.run([CHILD_PYTHON.split('/', maxsplit=0)[-1]])\n"
    ),
    "split_maxsplit_zero_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([CHILD_PYTHON.split('/', 0)[0]])\n"
        "subprocess.run([CHILD_PYTHON.split('/', 0)[-1]])\n"
    ),
    "import_os_path_split_index_zero_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run(\n"
        "    [__import__('os').path.split(CHILD_PYTHON)[0]])\n"
    ),
    "import_os_path_nonliteral_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "name = 'os'\n"
        "subprocess.run([__import__(name).path.basename(CHILD_PYTHON)])\n"
    ),
    "binding_child_python_clean": (
        "from helpers import CHILD_PYTHON\n"
        "PY = CHILD_PYTHON\n"
    ),
    "binding_version_clean": (
        "import sys\n"
        "from helpers import CHILD_PYTHON\n"
        "PY = sys.version\n"
    ),
    "binding_dirname_clean": (
        "import os\n"
        "from helpers import CHILD_PYTHON\n"
        "PY = os.path.dirname(CHILD_PYTHON)\n"
    ),
    "rsplit_maxsplit_zero_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([CHILD_PYTHON.rsplit('/', 0)[0]])\n"
        "subprocess.run([CHILD_PYTHON.rsplit('/', 0)[-1]])\n"
    ),
    "ifexp_name_chain_clean": (
        "import subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "flag = True\n"
        "real = 'git'\n"
        "argv = [real]\n"
        "subprocess.run(argv if flag else ['git'])\n"
    ),
    "subscript_not_split_clean": (
        "import subprocess, sys\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([sys.argv[1], 'x'])\n"
    ),
    "path_parent_clean": (
        "import subprocess\n"
        "from pathlib import Path\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([Path(CHILD_PYTHON).parent])\n"
    ),
    "escaped_non_program_clean": (
        "import subprocess, sys\n"
        "subprocess.run([getattr(sys, '\\u0076ersion'), 'x.py'])\n"
    ),
}


def _write_corpus(root: Path, files: dict[str, str]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (root / f"{name}.py").write_text(text, encoding="utf-8")


_POPULATION_FLOOR = 190  # measured 208 token-bearing files at this head

_PROJECT_SCAN = tuple[
    list[Violation], list[str], list[str], list[Path], list[Path]]


@pytest.fixture(scope="module")
def project_scan() -> _PROJECT_SCAN:
    """One full-tree pass shared by both real-tree tests.

    ``test_the_real_tree_is_clean`` and the inventory pin used to call
    independent entry points, walking the population twice per fast run.
    """
    return _project_scan(TESTS_DIR.parent)


def test_the_real_tree_is_clean(project_scan: _PROJECT_SCAN) -> None:
    violations, _sanctioned, _binding_sanctions, population, analyzed = project_scan
    assert violations == []
    # Non-vacuity: discovery must keep the out-of-root skills modules in the
    # scanned population, and the token prefilter must hand at least the
    # enforced floor of 190 files to the analyzer; 208 token-bearing files
    # were measured at this head, and the 18-file headroom is deliberate so
    # legitimate churn does not redden. The skills modules and the root
    # conftest are token-free, so they are population members, not analyzed
    # ones; a prefilter regression that analyzes none still falls below the
    # floor.
    names = {str(path.relative_to(TESTS_DIR.parent)) for path in population}
    assert "skills/pact-handoff-harvest/test_skill_loading_harvest.py" in names
    assert "skills/pact-agent-teams/test_skill_loading_agent_teams.py" in names
    assert len(analyzed) >= _POPULATION_FLOOR, len(analyzed)


_SANCTIONED_RELATIVE_LAUNCHES = [
    "tests/test_archive_pin_interpreter.py: os.path.basename(CHILD_PYTHON)",
    "tests/test_archive_pin_interpreter.py: os.path.basename(real)",
    "tests/test_archive_pin_interpreter.py: os.path.basename(real)",
    "tests/test_archive_pin_interpreter.py: os.path.join(os.pardir, os.path.relpath(real, start=str(PLUGIN_ROOT.parent)))",
    "tests/test_interpreter_block_parity.py: os.path.basename(CHILD_PYTHON)",
    "tests/test_interpreter_block_parity.py: os.path.join(os.pardir, os.path.relpath(CHILD_PYTHON, start=str(PLUGIN_ROOT.parent)))",
    "tests/test_memory_init.py: os.path.basename(CHILD_PYTHON)",
    "tests/test_script_interpreter_pins.py: os.path.basename(CHILD_PYTHON)",
    "tests/test_telegram_deps.py: os.path.basename(CHILD_PYTHON)",
    "tests/test_verify_fast_summary.py: os.path.basename(CHILD_PYTHON)",
    "tests/test_verify_fast_summary.py: os.path.basename(CHILD_PYTHON)",
    "tests/test_verify_fast_summary.py: os.path.join(relative_bin, os.path.basename(CHILD_PYTHON))",
]


def test_the_sanctioned_relative_launch_inventory_is_pinned(
        project_scan: _PROJECT_SCAN) -> None:
    """The marker is the only way a relative program spelling is accepted, so
    the complete inventory is pinned: a new sanctioned probe is a visible
    diff, never a quiet widening of the guard."""
    _violations, sanctioned, _binding_sanctions, _population, _analyzed = project_scan
    assert sanctioned == _SANCTIONED_RELATIVE_LAUNCHES


_SANCTIONED_RAW_BINDINGS = [
    "tests/child_pytest_census.py: executable = sys.executable",
    "tests/child_pytest_census.py: executable = sys.executable",
    "tests/child_pytest_census.py: resolved = os.path.join(os.path.realpath(os.path.dirname(executable)), os.path.basename(executable))",
    "tests/clock_shift/clock_shift_census.py: executable = sys.executable",
    "tests/clock_shift/clock_shift_census.py: executable = sys.executable",
    "tests/clock_shift/clock_shift_census.py: resolved = os.path.join(os.path.realpath(os.path.dirname(executable)), os.path.basename(executable))",
    "tests/helpers.py: CHILD_PYTHON = _resolved_python",
    "tests/helpers.py: _resolved_python = sys.executable if os.path.isabs(sys.executable) else os.path.join(os.path.realpath(os.path.dirname(sys.executable)), os.path.basename(sys.executable))",
    "tests/test_child_python_constant.py: bindir = os.path.basename(real_dir)",
    "tests/test_child_python_constant.py: original = sys.executable",
    "tests/test_child_python_constant.py: original = sys.executable",
    "tests/test_child_python_constant.py: original_executable = sys.executable",
    "tests/test_child_python_constant.py: physical = os.path.join(os.path.realpath(real_dir), os.path.basename(real))",
    "tests/test_child_python_constant.py: real = os.path.abspath(original)",
    "tests/test_child_python_constant.py: real = os.path.abspath(sys.executable)",
    "tests/test_child_python_constant.py: real = os.path.abspath(sys.executable)",
    "tests/test_child_python_constant.py: real_dir = os.path.dirname(real)",
    "tests/test_child_python_constant.py: relative = os.path.join(os.curdir, os.path.relpath(real))",
    "tests/test_child_python_constant.py: spelling = os.path.join(base, 'link', os.pardir, bindir, os.path.basename(real))",
    "tests/test_memory_init.py: beside = os.path.join(os.path.dirname(sys.executable), 'python3')",
]


def test_the_raw_binding_sanction_inventory_is_pinned(
        project_scan: _PROJECT_SCAN) -> None:
    """A raw interpreter binding is refused wherever it is defined -- the
    defining ``tests/helpers.py`` included, whose two capture statements
    carry the marker like the census captures. The marker is the only way a
    legitimate capture or save/restore site is accepted, so the complete
    inventory is pinned: a new sanctioned binding is a visible diff, never a
    quiet widening of the guard."""
    _violations, _sanctioned, binding_sanctions, _population, _analyzed = project_scan
    assert binding_sanctions == _SANCTIONED_RAW_BINDINGS


def test_the_relative_sanction_marker_covers_only_its_launch(
        tmp_path: Path) -> None:
    """The marker suppresses the relative refusal for the call whose span
    carries it and nothing else: a bare launch, a marked raw launch and a
    marker on a neighbouring line all stay refused."""
    plugin = tmp_path / "repo" / "pact-plugin"
    tests = plugin / "tests"
    tests.mkdir(parents=True)
    (tests / "helpers.py").write_text(
        "CHILD_PYTHON = '/usr/bin/python3'\n", encoding="utf-8")
    (tests / "test_sanctioned.py").write_text(
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run(\n"
        "    [os.path.basename(CHILD_PYTHON), 'x.py'])  "
        "# guard-allow-relative-program\n", encoding="utf-8")
    (tests / "test_unsanctioned.py").write_text(
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "subprocess.run([os.path.basename(CHILD_PYTHON), 'x.py'])\n",
        encoding="utf-8")
    (tests / "test_marker_elsewhere.py").write_text(
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "# guard-allow-relative-program\n"
        "subprocess.run([os.path.basename(CHILD_PYTHON), 'x.py'])\n",
        encoding="utf-8")
    (tests / "test_raw_marked.py").write_text(
        "import subprocess, sys\n"
        "subprocess.run([sys.executable, 'x.py'])  "
        "# guard-allow-relative-program\n", encoding="utf-8")
    (tests / "test_sanctioned_helper.py").write_text(
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "def _run(program, code):\n"
        "    subprocess.run([program, '-c', code])\n"
        "_run(  # guard-allow-relative-program\n"
        "    os.path.basename(CHILD_PYTHON),\n"
        "    'x')\n", encoding="utf-8")
    (tests / "test_unsanctioned_helper.py").write_text(
        "import os, subprocess\n"
        "from helpers import CHILD_PYTHON\n"
        "def _run(program, code):\n"
        "    subprocess.run([program, '-c', code])\n"
        "# guard-allow-relative-program\n"
        "_run(os.path.basename(CHILD_PYTHON), 'x')\n", encoding="utf-8")
    report = find_project_violations(plugin)
    assert [(violation.category, violation.path.name) for violation in report] == [
        ("relative", "test_marker_elsewhere.py"),
        ("direct", "test_raw_marked.py"),
        ("relative", "test_unsanctioned.py"),
        ("relative", "test_unsanctioned_helper.py"),
    ], report
    assert find_sanctioned_project(plugin) == [
        "tests/test_sanctioned.py: os.path.basename(CHILD_PYTHON)",
        "tests/test_sanctioned_helper.py: os.path.basename(CHILD_PYTHON)",
    ], find_sanctioned_project(plugin)


def test_an_out_of_root_discovered_test_module_is_scanned(tmp_path: Path) -> None:
    """The fast lane discovers skills tests too; a raw launch there is caught
    with the tests/ root still supplying the definition-site exemption."""
    plugin = tmp_path / "repo" / "pact-plugin"
    (plugin / "tests").mkdir(parents=True)
    (plugin / "tests" / "helpers.py").write_text(
        "CHILD_PYTHON = '/usr/bin/python3'\n", encoding="utf-8")
    (plugin / "tests" / "test_ok.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8")
    (plugin / "skills" / "x").mkdir(parents=True)
    (plugin / "skills" / "x" / "test_raw.py").write_text(
        "import subprocess, sys\n"
        "subprocess.run([sys.executable, 'x.py'])\n", encoding="utf-8")
    report = find_project_violations(plugin)
    assert any(
        violation.path.name == "test_raw.py" and violation.category == "direct"
        for violation in report
    ), report


def test_a_raw_launch_in_the_root_conftest_is_scanned(tmp_path: Path) -> None:
    """pytest loads ``pact-plugin/conftest.py`` for every run rooted at or
    below the plugin, so it is part of the fast lane's population even though
    it is not under ``tests/``; a session-scoped fixture launching the raw
    spelling there must be reported like any other launch."""
    plugin = tmp_path / "repo" / "pact-plugin"
    (plugin / "tests").mkdir(parents=True)
    (plugin / "tests" / "helpers.py").write_text(
        "CHILD_PYTHON = '/usr/bin/python3'\n", encoding="utf-8")
    (plugin / "tests" / "test_ok.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8")
    (plugin / "conftest.py").write_text(
        "import subprocess, sys\n"
        "subprocess.run([sys.executable, 'x.py'])\n", encoding="utf-8")
    report = find_project_violations(plugin)
    assert any(
        violation.path.name == "conftest.py" and violation.category == "direct"
        for violation in report
    ), report


def test_the_token_prefilter_keeps_errors_and_violations(tmp_path: Path) -> None:
    """A token-free file is still parsed (a syntax error stays an ``error``)
    and is skipped before the analysis; token-bearing violations are unchanged
    and a token-free clean file produces nothing.

    ``d_child.py`` carries no literal ``executable``: it violates through the
    file-level ``CHILD_PYTHON`` provenance rule, which is why the prefilter
    tests both tokens.
    """
    corpus = tmp_path / "prefilter"
    corpus.mkdir()
    (corpus / "a_broken.py").write_text("def broken(\n", encoding="utf-8")
    (corpus / "b_clean.py").write_text("print('clean')\n", encoding="utf-8")
    (corpus / "c_raw.py").write_text(
        "import subprocess, sys\n"
        "subprocess.run([sys.executable, 'x.py'])\n",
        encoding="utf-8",
    )
    (corpus / "d_child.py").write_text(
        "import shutil, subprocess\n"
        "CHILD_PYTHON = shutil.which('python3')\n"
        "subprocess.run([CHILD_PYTHON, 'x.py'])\n",
        encoding="utf-8",
    )
    reported = find_violations(corpus)
    assert [
        (violation.category, violation.path.name) for violation in reported
    ] == [
        ("error", "a_broken.py"),
        ("direct", "c_raw.py"),
        ("alias", "d_child.py"),
    ], reported


def test_the_token_prefilter_reads_decoded_string_constants(
        tmp_path: Path) -> None:
    """A token present only as a decoded escape still selects the file.

    ``e_escaped.py`` spells the attribute with ``\\u0065xecutable``: its
    source text carries no scan token while the constant VALUE does, and the
    analysis reads values, so the prefilter must too. The control carries the
    same escape shape with a non-token value and stays unanalyzed.
    """
    corpus = tmp_path / "prefilter_decoded"
    corpus.mkdir()
    (corpus / "e_escaped.py").write_text(
        "import subprocess, sys\n"
        "subprocess.run([getattr(sys, '\\u0065xecutable'), 'x.py'])\n",
        encoding="utf-8",
    )
    (corpus / "f_escaped_control.py").write_text(
        "import subprocess, sys\n"
        "subprocess.run([getattr(sys, '\\u0076ersion'), 'x.py'])\n",
        encoding="utf-8",
    )
    analyzed: list[Path] = []
    for path in sorted(corpus.glob("*.py")):
        _file_violations(path, corpus, analyzed=analyzed)
    assert [path.name for path in analyzed] == ["e_escaped.py"]
    assert [
        (violation.category, violation.path.name)
        for violation in find_violations(corpus)
    ] == [("direct", "e_escaped.py")]


def test_a_binding_shared_across_files_is_refused_at_its_definition(
        tmp_path: Path) -> None:
    """A raw binding imported by another file is invisible to the launch
    scan: the defining file has no launch and the importing file carries no
    token. The binding itself is refused, which closes the cross-file path
    at its definition."""
    corpus = tmp_path / "shared_binding"
    _write_corpus(corpus, {
        "interp": (
            "import sys\n"
            "PYTHON = sys.executable\n"
        ),
        "test_uses": (
            "import subprocess\n"
            "from interp import PYTHON\n"
            "subprocess.run([PYTHON, '-c', 'pass'])\n"
        ),
    })
    assert [
        (violation.category, violation.path.name, violation.line)
        for violation in find_violations(corpus)
    ] == [("alias", "interp.py", 2)]


def test_the_helpers_definition_file_is_refused_for_an_unmarked_binding(
        tmp_path: Path) -> None:
    """The allow-list exemption for <scan_root>/helpers.py does not skip the
    definition-site raw-binding scan: an unmarked raw binding there is
    refused, which is what keeps the cross-file class closed for the defining
    file as well."""
    corpus = tmp_path / "helpers_unmarked"
    _write_corpus(corpus, {
        "helpers": (
            "import sys\n"
            "PYTHON = sys.executable\n"
        ),
        "test_uses": (
            "import subprocess\n"
            "from helpers import PYTHON\n"
            "subprocess.run([PYTHON, '-c', 'pass'])\n"
        ),
    })
    assert [
        (violation.category, violation.path.name, violation.line)
        for violation in find_violations(corpus)
    ] == [("alias", "helpers.py", 2)]


def test_a_marked_raw_binding_in_the_helpers_definition_is_clean(
        tmp_path: Path) -> None:
    corpus = tmp_path / "helpers_marked"
    _write_corpus(corpus, {
        "helpers": (
            "import sys\n"
            "PYTHON = sys.executable  # guard-allow-raw-binding\n"
        ),
    })
    assert scan(corpus) == []


def test_a_binding_used_only_outside_the_program_position_is_still_refused(
        tmp_path: Path) -> None:
    """A `cwd=`, `env=` or shebang use is not a program read.

    The launch scan reports the launch-side site where it has one, and the
    definition site is refused beside it. The dedupe keys on the program
    position only, so neither report masks the other: a file-wide name set
    dropped the binding for all four shapes.
    """
    corpus = tmp_path / "outside_program"
    _write_corpus(corpus, {
        "cwd_only": (
            "import subprocess, sys\n"
            "PYTHON = sys.executable\n"
            "subprocess.run(['/bin/true'], cwd=PYTHON)\n"
        ),
        "env_only": (
            "import subprocess, sys\n"
            "PYTHON = sys.executable\n"
            "subprocess.run(['/bin/true'], env={'X': PYTHON})\n"
        ),
        "env_dirname": (
            "import os, subprocess, sys\n"
            "PY = sys.executable\n"
            "env = {'PATH': os.path.dirname(PY) + ':/usr/bin'}\n"
            "subprocess.run(['bash', '-c', 'x'], env=env)\n"
        ),
        "shebang": (
            "import sys\n"
            "from pathlib import Path\n"
            "PY = sys.executable\n"
            "Path('s').write_text(f'#!{PY}\\nprint(1)\\n')\n"
        ),
    })
    assert sorted(
        (violation.path.name, violation.category, violation.line,
         violation.detail)
        for violation in find_violations(corpus)
    ) == [
        ("cwd_only.py", "alias", 2, "PYTHON = sys.executable"),
        ("env_dirname.py", "alias", 2, "PY = sys.executable"),
        ("env_dirname.py", "env", 2,
         "interpreter path reaches a child environment"),
        ("env_only.py", "alias", 2, "PYTHON = sys.executable"),
        ("env_only.py", "env", 2,
         "interpreter path reaches a child environment"),
        ("shebang.py", "alias", 3, "PY = sys.executable"),
        ("shebang.py", "shebang", 3,
         "written shebang interpolates a raw interpreter reference"),
    ], scan(corpus)


def test_a_program_position_binding_is_reported_once(tmp_path: Path) -> None:
    """The launch scan already reports the raw value a program Name resolves
    to, so the definition site must not add a second violation.

    The multiline assignment keeps the statement line away from the reported
    raw span, so the statement-level dedupe, not the raw-span line check, is
    the clause that suppresses the definition site there.
    """
    corpus = tmp_path / "program_read"
    _write_corpus(corpus, {
        "direct": (
            "import subprocess, sys\n"
            "PYTHON = sys.executable\n"
            "subprocess.run([PYTHON])\n"
        ),
        "helper_argument": (
            "import subprocess, sys\n"
            "def helper(prog):\n"
            "    subprocess.run([prog])\n"
            "PY = sys.executable\n"
            "helper(PY)\n"
        ),
        "multiline": (
            "import subprocess, sys\n"
            "PYTHON = (\n"
            "    sys.executable\n"
            ")\n"
            "subprocess.run([PYTHON])\n"
        ),
    })
    assert sorted(
        (violation.path.name, violation.category, violation.line,
         violation.detail)
        for violation in find_violations(corpus)
    ) == [
        ("direct.py", "alias", 2, "[PYTHON]"),
        ("helper_argument.py", "alias", 4,
         "interpreter path reaches a launch helper argument"),
        ("multiline.py", "alias", 3, "[PYTHON]"),
    ], scan(corpus)


def test_a_scope_shadowed_same_name_binding_stays_reported(
        tmp_path: Path) -> None:
    """A differently-scoped binding must not mask the module binding.

    The innermost binding is the one the launch reads, so the scoped dedupe
    suppresses only that definition. The module-level raw binding stays in
    the launch scan's conservative scope-chain read and is reported: with a
    local accepted constant as the sole remaining violation, and with a raw
    local as a second span on the launch violation. The multiline module
    value keeps its statement line away from the raw span, so the module
    definition is reported as its own violation: a name-wide or union-of-
    scopes dedupe would suppress it.
    """
    corpus = tmp_path / "shadowed_binding"
    _write_corpus(corpus, {
        "accepted_local": (
            "import subprocess, sys\n"
            "from helpers import CHILD_PYTHON\n"
            "PYTHON = sys.executable\n"
            "def f():\n"
            "    PYTHON = CHILD_PYTHON\n"
            "    subprocess.run([PYTHON])\n"
        ),
        "multiline_accepted_local": (
            "import subprocess, sys\n"
            "from helpers import CHILD_PYTHON\n"
            "PYTHON = (\n"
            "    sys.executable\n"
            ")\n"
            "def f():\n"
            "    PYTHON = CHILD_PYTHON\n"
            "    subprocess.run([PYTHON])\n"
        ),
        "raw_local": (
            "import subprocess, sys\n"
            "PYTHON = sys.executable\n"
            "def f():\n"
            "    PYTHON = sys.executable\n"
            "    subprocess.run([PYTHON])\n"
        ),
    })
    violations = find_violations(corpus)
    assert sorted(
        (violation.path.name, violation.category, violation.line,
         violation.detail)
        for violation in violations
    ) == [
        ("accepted_local.py", "alias", 3, "[PYTHON]"),
        ("multiline_accepted_local.py", "alias", 3,
         "PYTHON = sys.executable"),
        ("multiline_accepted_local.py", "alias", 4, "[PYTHON]"),
        ("raw_local.py", "alias", 4, "[PYTHON]"),
    ], scan(corpus)
    assert sorted(
        violation.spans for violation in violations
    ) == [((3, 0),), ((3, 9),), ((4, 4),), ((4, 13), (2, 9))], scan(corpus)


def test_a_global_or_nonlocal_rebinding_is_refused_at_its_definition(
        tmp_path: Path) -> None:
    """A `global`/`nonlocal` write inside a function is the binding the
    launch reads after the call.

    The launch scan resolves names by lexical scope, so the module-level
    ``PY = None`` it finds is not raw and the launch reports nothing; the
    definition-site scan must still refuse the raw assignment inside the
    function. A name-wide dedupe keyed on the launch call hid both shapes.
    """
    corpus = tmp_path / "scope_override"
    _write_corpus(corpus, {
        "global_write": (
            "import subprocess, sys\n"
            "PY = None\n"
            "def f():\n"
            "    global PY\n"
            "    PY = sys.executable\n"
            "f()\n"
            "subprocess.run([PY, 'x'])\n"
        ),
        "nonlocal_write": (
            "import subprocess, sys\n"
            "def outer():\n"
            "    PY = None\n"
            "    def inner():\n"
            "        nonlocal PY\n"
            "        PY = sys.executable\n"
            "    inner()\n"
            "    subprocess.run([PY, 'x'])\n"
        ),
    })
    assert sorted(
        (violation.path.name, violation.category, violation.line,
         violation.detail)
        for violation in find_violations(corpus)
    ) == [
        ("global_write.py", "alias", 5, "PY = sys.executable"),
        ("nonlocal_write.py", "alias", 6, "PY = sys.executable"),
    ], scan(corpus)


def test_the_remaining_process_and_child_env_writes_are_refused(
        tmp_path: Path) -> None:
    """`os.environ |= {...}` and a mapping's `.setdefault` write the same raw
    PATH a subscript or `.update` does, in the process environment and in a
    child mapping (including through a same-file env helper); benign values
    stay clean."""
    corpus = tmp_path / "env_writes"
    _write_corpus(corpus, {
        "process_or": (
            "import os, sys\n"
            "os.environ |= {'PATH': os.path.dirname(sys.executable)}\n"
        ),
        "process_or_copy": (
            "import os\n"
            "os.environ |= {'PA': os.environ['PA']}\n"
        ),
        "child_setdefault": (
            "import os, subprocess, sys\n"
            "env = os.environ.copy()\n"
            "env.setdefault('PATH', os.path.dirname(sys.executable))\n"
            "subprocess.run(['bash', '-c', 'x'], env=env)\n"
        ),
        "helper_setdefault": (
            "import os, subprocess, sys\n"
            "def make_env():\n"
            "    env = os.environ.copy()\n"
            "    env.setdefault('PATH', os.path.dirname(sys.executable))\n"
            "    return env\n"
            "subprocess.run(['bash', '-c', 'x'], env=make_env())\n"
        ),
        "clean_twins": (
            "import os, subprocess\n"
            "os.environ |= {'X': '1'}\n"
            "env = os.environ.copy()\n"
            "env.setdefault('X', '1')\n"
            "subprocess.run(['bash', '-c', 'x'], env=env)\n"
        ),
    })
    assert sorted(
        (violation.path.name, violation.category, violation.line)
        for violation in find_violations(corpus)
    ) == [
        ("child_setdefault.py", "env", 3),
        ("helper_setdefault.py", "env", 4),
        ("process_or.py", "env", 2),
    ], scan(corpus)


def test_os_path_import_aliases_are_resolved(tmp_path: Path) -> None:
    """`from os.path import basename` and `import os.path as osp` are the
    same relative derivation as `os.path.basename`. A local function of the
    same spelling and an alias join over an accepted absolute stay clean."""
    corpus = tmp_path / "os_path_aliases"
    _write_corpus(corpus, {
        "from_import": (
            "import subprocess\n"
            "from os.path import basename\n"
            "from helpers import CHILD_PYTHON\n"
            "subprocess.run([basename(CHILD_PYTHON), 'x'])\n"
        ),
        "from_import_alias": (
            "import subprocess\n"
            "from os.path import basename as base\n"
            "from helpers import CHILD_PYTHON\n"
            "subprocess.run([base(CHILD_PYTHON), 'x'])\n"
        ),
        "from_import_relpath": (
            "import subprocess\n"
            "from os.path import relpath\n"
            "from helpers import CHILD_PYTHON\n"
            "subprocess.run([relpath(CHILD_PYTHON), 'x'])\n"
        ),
        "module_alias": (
            "import os.path as osp\n"
            "import subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "subprocess.run([osp.basename(CHILD_PYTHON), 'x'])\n"
        ),
        "clean_twins": (
            "import os.path as osp\n"
            "import subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "def basename(path):\n"
            "    return path\n"
            "subprocess.run([basename(CHILD_PYTHON), 'x'])\n"
            "subprocess.run([osp.join(CHILD_PYTHON, 'x'), 'y'])\n"
        ),
    })
    assert sorted(
        (violation.path.name, violation.category, violation.line)
        for violation in find_violations(corpus)
    ) == [
        ("from_import.py", "relative", 4),
        ("from_import_alias.py", "relative", 4),
        ("from_import_relpath.py", "relative", 4),
        ("module_alias.py", "relative", 4),
    ], scan(corpus)


def test_os_exec_and_spawn_are_launches(tmp_path: Path) -> None:
    """The delegation scan treats the os exec/spawn family as launches in
    every file-bound spelling, and their program argument is scanned: a raw
    program is direct (a relative derivation is relative), while the accepted
    constant is accepted rather than a delegation refusal. A local function
    of the same spelling is not a launch, so its container argument is still
    a delegation refusal."""
    corpus = tmp_path / "os_exec_family"
    _write_corpus(corpus, {
        "exec_accepted": (
            "import os\n"
            "from helpers import CHILD_PYTHON\n"
            "os.execv(CHILD_PYTHON, ['x'])\n"
        ),
        "exec_raw": (
            "import os, sys\n"
            "os.execv(sys.executable, ['x'])\n"
        ),
        "spawn_accepted": (
            "import os\n"
            "from helpers import CHILD_PYTHON\n"
            "os.spawnv(os.P_WAIT, CHILD_PYTHON, ['x'])\n"
        ),
        "spawn_raw": (
            "import os, sys\n"
            "os.spawnv(os.P_WAIT, sys.executable, ['x'])\n"
        ),
        "posix_spawn_raw": (
            "import os, sys\n"
            "os.posix_spawn(sys.executable, ['x'], {'PATH': '/usr/bin'})\n"
        ),
        "module_alias_raw": (
            "import os as o\n"
            "import sys\n"
            "o.execv(sys.executable, ['x'])\n"
        ),
        "module_alias_relative": (
            "import os as o\n"
            "import os.path as osp\n"
            "from helpers import CHILD_PYTHON\n"
            "o.execv(osp.basename(CHILD_PYTHON), ['x'])\n"
        ),
        "from_import_raw": (
            "from os import execv\n"
            "import sys\n"
            "execv(sys.executable, ['x'])\n"
        ),
        "from_import_alias_raw": (
            "from os import execv as launch\n"
            "import sys\n"
            "launch(sys.executable, ['x'])\n"
        ),
        "from_import_posix_alias_raw": (
            "from os import posix_spawn as ps\n"
            "import sys\n"
            "ps(sys.executable, ['x'], {'PATH': '/usr/bin'})\n"
        ),
        "from_import_spawn_alias_raw": (
            "from os import spawnv as sp\n"
            "import os, sys\n"
            "sp(os.P_WAIT, sys.executable, ['x'])\n"
        ),
        "from_import_spawn_alias_accepted": (
            "from os import spawnv as sp\n"
            "import os\n"
            "from helpers import CHILD_PYTHON\n"
            "sp(os.P_WAIT, CHILD_PYTHON, ['x'])\n"
        ),
        "from_import_relative": (
            "from os import execv\n"
            "import os.path as osp\n"
            "from helpers import CHILD_PYTHON\n"
            "execv(osp.basename(CHILD_PYTHON), ['x'])\n"
        ),
        "import_os_path_raw": (
            "import os.path\n"
            "import sys\n"
            "os.execv(sys.executable, ['x'])\n"
        ),
        "star_import_raw": (
            "from os import *\n"
            "import sys\n"
            "execv(sys.executable, ['x'])\n"
        ),
        "aliases_accepted": (
            "import os as o\n"
            "from os import execv\n"
            "from helpers import CHILD_PYTHON\n"
            "o.execv(CHILD_PYTHON, ['x'])\n"
            "execv(CHILD_PYTHON, ['x'])\n"
        ),
        "local_execv_clean": (
            "from helpers import CHILD_PYTHON\n"
            "def execv(program, argv):\n"
            "    return program\n"
            "execv(CHILD_PYTHON, ['x'])\n"
        ),
        "local_execv_delegation": (
            "import sys\n"
            "def execv(argv):\n"
            "    return argv\n"
            "execv([sys.executable, '--version'])\n"
        ),
    })
    assert sorted(
        (violation.path.name, violation.category, violation.line)
        for violation in find_violations(corpus)
    ) == [
        ("exec_raw.py", "direct", 2),
        ("from_import_alias_raw.py", "direct", 3),
        ("from_import_posix_alias_raw.py", "direct", 3),
        ("from_import_raw.py", "direct", 3),
        ("from_import_relative.py", "relative", 4),
        ("from_import_spawn_alias_raw.py", "direct", 3),
        ("import_os_path_raw.py", "direct", 3),
        ("local_execv_delegation.py", "delegation", 4),
        ("module_alias_raw.py", "direct", 3),
        ("module_alias_relative.py", "relative", 4),
        ("posix_spawn_raw.py", "direct", 2),
        ("spawn_raw.py", "direct", 2),
        ("star_import_raw.py", "direct", 3),
    ], scan(corpus)


@pytest.mark.parametrize("name", sorted(_SEEDED))
def test_a_seeded_violation_is_reported_with_its_exact_category_count(
    tmp_path: Path, name: str
) -> None:
    source, expected, *rest = _SEEDED[name]
    expected_count = rest[0] if rest else 1
    corpus = tmp_path / "bad"
    _write_corpus(corpus, {name: source})
    counts = Counter(violation.category for violation in find_violations(corpus))
    assert counts == {expected: expected_count}, (name, counts, scan(corpus))


def test_the_legitimate_forms_are_clean(tmp_path: Path) -> None:
    corpus = tmp_path / "good"
    _write_corpus(corpus, _LEGITIMATE)
    assert scan(corpus) == []


def test_a_container_binding_is_refused_at_its_definition(
        tmp_path: Path) -> None:
    """A literal container whose argv[0] is the raw interpreter is a shared
    binding even when the defining file never launches it: a second file can
    import it, and that file carries no scan token of its own."""
    corpus = tmp_path / "cross_file"
    _write_corpus(corpus, {
        "helper": (
            "import sys\n"
            "PYTEST = [sys.executable, '-m', 'pytest']\n"),
        "user": (
            "import subprocess\n"
            "from helper import PYTEST\n"
            "subprocess.run(PYTEST)\n"),
    })
    assert [
        (violation.path.name, violation.line, violation.category)
        for violation in find_violations(corpus)
    ] == [("helper.py", 2, "alias")], scan(corpus)


def test_cold_round_bypass_twins_are_clean(tmp_path: Path) -> None:
    corpus = tmp_path / "good_cold"
    _write_corpus(corpus, {
        "env_branch": (
            "import os, subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "if os.environ.get('X'):\n"
            "    env = {'PATH': os.path.dirname(CHILD_PYTHON)}\n"
            "else:\n"
            "    env = dict(os.environ)\n"
            "subprocess.run(['bash', '-c', 'x'], env=env)\n"
        ),
        "executable_none": (
            "import subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "subprocess.run(args=[CHILD_PYTHON, 'x.py'], executable=None)\n"
        ),
        "helper_parameter": (
            "import subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "def _run_child(program):\n"
            "    subprocess.run([program, 'x.py'])\n"
            "_run_child(CHILD_PYTHON)\n"
            "_run_child(program=CHILD_PYTHON)\n"
        ),
    })
    assert scan(corpus) == []


def test_a_non_launch_helper_does_not_flag_its_argument(tmp_path: Path) -> None:
    # Only calls that ARE launches may make a parameter look like a launch
    # program: json.dumps(value) must not turn render(sys.executable) into a
    # launch-helper violation.
    corpus = tmp_path / "non_launch_helper"
    _write_corpus(corpus, {
        "render": (
            "import json, sys\n"
            "def render(value):\n"
            "    return json.dumps(value)\n"
            "render(sys.executable)\n"
        ),
    })
    assert scan(corpus) == []


def test_a_rebinding_to_the_imported_constant_is_clean(tmp_path: Path) -> None:
    corpus = tmp_path / "good_rebind"
    _write_corpus(corpus, {
        "rebound": (
            "import subprocess\n"
            "import helpers\n"
            "CHILD_PYTHON = helpers.CHILD_PYTHON\n"
            "subprocess.run([CHILD_PYTHON, 'x.py'])\n"
        ),
    })
    assert scan(corpus) == []


@pytest.mark.parametrize("definition", [
    "CHILD_PYTHON = sys.executable",
    "CHILD_PYTHON = os.path.abspath(sys.executable)",
], ids=["raw", "abspath"])
@pytest.mark.parametrize("argv", [
    "[CHILD_PYTHON, 'x.py']",
    "['true', CHILD_PYTHON]",
], ids=["program-position", "later-element"])
def test_a_raw_child_python_definition_in_helpers_is_still_refused(
        tmp_path: Path, definition: str, argv: str) -> None:
    """The definition root must not launder the binding it defines.

    The launch scan accepts a bare ``CHILD_PYTHON`` in ``helpers.py`` because
    that file is the definition root, while the definition-site scan used to
    suppress the binding whenever ANY same-file launch mentioned the name in
    an argv. A raw definition plus a launch therefore scanned clean. Only a
    NAME the launch scan actually REFUSED may suppress its binding, so the
    definition is refused here in both argv positions.
    """
    corpus = tmp_path / "helpers_raw"
    _write_corpus(corpus, {
        "helpers": (
            "import os, subprocess, sys\n"
            f"{definition}\n"
            f"subprocess.run({argv})\n"
        ),
    })
    report = find_violations(corpus)
    assert [(violation.category, violation.line) for violation in report] == [
        ("alias", 2)
    ], report


def test_the_helpers_definition_file_accepts_the_constant_in_a_launch(
        tmp_path: Path) -> None:
    """``helpers.py`` is the DEFINITION ROOT for the bare constant.

    A launch inside that file is accepted without the import/establishment
    proof required elsewhere, because the constant it names is defined here.
    The fixture's value is a literal absolute path -- not a spelling the
    module docstring refuses -- so this arm pins the root exemption, not a
    capture derivation.
    """
    corpus = tmp_path / "helpers_def"
    _write_corpus(corpus, {
        "helpers": (
            "import subprocess\n"
            "CHILD_PYTHON = '/usr/bin/python3'\n"
            "subprocess.run([CHILD_PYTHON, 'x.py'])\n"
        ),
    })
    assert scan(corpus) == []


def test_later_argv_elements_with_the_accepted_absolute_are_clean(
        tmp_path: Path) -> None:
    corpus = tmp_path / "good_argv"
    _write_corpus(corpus, {
        "later": (
            "import subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "subprocess.run(['bash', '-c', f'{CHILD_PYTHON} run.py'])\n"
            "subprocess.run(['bash', '-c', CHILD_PYTHON])\n"
        ),
    })
    assert scan(corpus) == []


def test_documented_relative_derivations_stay_unseen(tmp_path: Path) -> None:
    """Accepted misses, pinned so a future widening updates the inventory.

    Each expression strips the absolute prefix, but none is one of the named
    forms the relative scan judges. The blind-spot inventory in the module
    docstring lists them; if one starts being refused, move it into the
    category summary and the refused-arm corpus rather than leaving the
    inventory claiming it is unseen.
    """
    corpus = tmp_path / "relative_misses"
    _write_corpus(corpus, {
        "path_parts": (
            "from pathlib import Path\n"
            "import subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "subprocess.run([Path(CHILD_PYTHON).parts[-1], '-m', 'pytest'])\n"
        ),
        "removeprefix": (
            "import subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "subprocess.run([CHILD_PYTHON.removeprefix('/'), '-m', 'pytest'])\n"
        ),
        "partition": (
            "import subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "subprocess.run([CHILD_PYTHON.partition('/')[2], '-m', 'pytest'])\n"
        ),
    })
    assert scan(corpus) == []


def test_percent_and_format_shebangs_with_the_accepted_absolute_are_clean(
        tmp_path: Path) -> None:
    corpus = tmp_path / "good_shebang"
    _write_corpus(corpus, {
        "percent": (
            "from pathlib import Path\n"
            "from helpers import CHILD_PYTHON\n"
            "Path('s').write_text('#!%s\\nprint(1)\\n' % CHILD_PYTHON)\n"
        ),
        "format": (
            "from pathlib import Path\n"
            "from helpers import CHILD_PYTHON\n"
            "Path('s').write_text('#!{}\\nprint(1)\\n'.format(CHILD_PYTHON))\n"
        ),
    })
    assert scan(corpus) == []


def test_a_decoy_helpers_file_does_not_inherit_the_exemption(
        tmp_path: Path) -> None:
    # Only <scan_root>/helpers.py is the definition site. A same-named file
    # under fixtures/ gets the rebinding rule like any other module. The
    # definition site's own raw binding is sanctioned by the statement
    # marker, as the real tests/helpers.py does.
    corpus = tmp_path / "decoy"
    _write_corpus(corpus, {
        "helpers": (
            "import os, sys\n"
            "CHILD_PYTHON = os.path.abspath(sys.executable)  # guard-allow-raw-binding\n"
        ),
    })
    (corpus / "fixtures").mkdir()
    (corpus / "fixtures" / "helpers.py").write_text(
        "import subprocess, sys\n"
        "CHILD_PYTHON = sys.executable\n"
        "subprocess.run([CHILD_PYTHON, 'x.py'])\n",
        encoding="utf-8",
    )
    reported = scan(corpus)
    assert len(reported) == 1, reported
    assert str(corpus / "fixtures" / "helpers.py") in reported[0], reported[0]
    assert ":3: alias: " in reported[0], reported[0]


def test_env_updates_without_a_raw_reference_are_clean(tmp_path: Path) -> None:
    # Non-vacuity for the .update()/|= arms: the same assembly with the
    # accepted constant must not be flagged.
    corpus = tmp_path / "good_env"
    _write_corpus(corpus, {
        "update": (
            "import os, subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "env = os.environ.copy()\n"
            "env.update({'PATH': os.path.dirname(CHILD_PYTHON) + ':/usr/bin'})\n"
            "subprocess.run(['bash', '-c', 'x'], env=env)\n"
        ),
        "or_merge": (
            "import os, subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "env = os.environ.copy()\n"
            "env |= {'PATH': os.path.dirname(CHILD_PYTHON) + ':/usr/bin'}\n"
            "subprocess.run(['bash', '-c', 'x'], env=env)\n"
        ),
        "outer_mutation": (
            "import os, subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "env = os.environ.copy()\n"
            "env['PATH'] = os.path.dirname(CHILD_PYTHON)\n"
            "def helper():\n"
            "    env.update({'X': '1'})\n"
            "    subprocess.run(['bash', '-c', 'x'], env=env)\n"
        ),
        "helper_via_name": (
            "import os, subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "def make_env():\n"
            "    return {'PATH': os.path.dirname(CHILD_PYTHON)}\n"
            "env = make_env()\n"
            "subprocess.run(['bash', '-c', 'x'], env=env)\n"
        ),
    })
    assert scan(corpus) == []


def test_the_helper_definition_and_a_named_launch_are_clean(tmp_path: Path) -> None:
    # The name allow-list must short-circuit before structural resolution:
    # the helper's own constant assignment is not a launch, and a launch by
    # the name is accepted.
    corpus = tmp_path / "helper"
    _write_corpus(corpus, {
        "helpers_def": (
            "import os, sys\n"
            "CHILD_PYTHON = '/usr/bin/python3'\n"
        ),
        "launch": (
            "import subprocess\n"
            "from helpers import CHILD_PYTHON\n"
            "subprocess.run([CHILD_PYTHON, 'x.py'])\n"
        ),
    })
    assert scan(corpus) == []


def test_a_seeded_bad_file_in_a_tree_names_its_path_and_line(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    _write_corpus(tree, {"clean": _LEGITIMATE["child_python"]})
    (tree / "seeded.py").write_text(_SEEDED["direct"][0], encoding="utf-8")
    reported = scan(tree)
    assert len(reported) == 1
    assert "seeded.py:2: direct: " in reported[0]


def test_an_unparsable_file_is_an_error_not_a_skip(tmp_path: Path) -> None:
    corpus = tmp_path / "broken"
    corpus.mkdir()
    (corpus / "broken.py").write_text("def broken(:\n", encoding="utf-8")
    reported = scan(corpus)
    assert len(reported) == 1
    assert ": error: " in reported[0]


def test_a_zero_file_root_is_a_refusal(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(ScanError):
        scan(empty)
