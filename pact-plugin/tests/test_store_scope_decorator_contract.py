"""
Location: pact-plugin/tests/test_store_scope_decorator_contract.py

Summary: Arms for the two load-bearing properties of `_with_store_scope`. The
architect chose ONE decorator over eight separate `with` blocks so that an
OMISSION WOULD BE VISIBLE. That visibility was bought and never installed:
no arm anywhere enumerated the decorated set, and none forbade a generator.

THE ALPHABET COMES FROM THE PUBLIC SURFACE, NOT FROM THE CALL GRAPH, AND THE
MEASUREMENT BEHIND THAT CHOICE IS WORTH THE PARAGRAPH.

The obvious alphabet is "each method that opens a store", derived from calls
to `db_connection`. MEASURED, that returns SIX: save, get, update, delete,
list and get_status. `search` and `search_by_file` carry the decorator and
call `db_connection` in NO place, because they delegate to the search layer,
which opens a connection with no argument. Carrying the scope to that layer
is the WHOLE REASON the decorator sits on them. So an arm built on the
call-graph alphabet would DEMAND THE DECORATOR BE REMOVED FROM THE TWO
METHODS THAT NEED IT MOST.

A richer reachability walk is the same error with more steps. It reads its
input set off the implementation, so it cannot falsify that implementation's
choice of set, and it fails in the WRONG DIRECTION: a walk that silently
resolves nothing returns a SMALLER set, and a smaller set reads as agreement.

So the alphabet here is the PUBLIC SURFACE of the class, which the decorator
does not define. Each public name carries the decorator or sits in the
exemption map below WITH A WRITTEN REASON. A new public method sits in
neither and reddens. That is fail-closed, and it is the property the design
bought.

WHAT THIS CANNOT DO: it does not prove an exempt method reaches no store. It
proves a new public method cannot arrive in silence. A narrow second arm
covers part of the gap by refusing a direct `db_connection` call in an
exempt method.
"""
from __future__ import annotations

import ast
import pathlib

import pytest

from scripts.memory_api import PACTMemory  # noqa: E402


_MEMORY_API_PY = (
    pathlib.Path(__file__).parent.parent
    / "skills" / "pact-memory" / "scripts" / "memory_api.py"
)

DECORATOR = "_with_store_scope"

# EACH ENTRY CARRIES ITS REASON. A reason turns "why is this exempt" into a
# reviewable artifact rather than an absence, and it is the difference between
# a fail-closed check and a rubber stamp. Add a name here only with a ruling.
#
# THE FOUR PROPERTIES STAY INSIDE THIS POPULATION ON PURPOSE, and a later
# reviewer will find it tidier to move them outside. TIDIER IS INCORRECT HERE,
# for one reason: EXCLUSION IS SILENT AND EXEMPTION IS AN EXPLICIT CLAIM.
# A property that later starts to open a store must be RECLASSIFIED, which is
# a visible act that somebody performs and somebody can question. Move it
# outside the population and the same change happens with nothing to notice.
#
# That is the same argument that chose the public surface over a call-graph
# walk as the alphabet, applied to MEMBERSHIP rather than to method: prefer
# the shape whose failure is loud over the shape whose failure is quiet.
EXEMPT = {
    "project_id": "a read of instance state bound at construction",
    "session_id": "a read of instance state bound at construction",
    "last_embedding_status": "a read of the status left by the last save",
    "last_sync_status": "a read of the status left by the last save",
    "last_cascade_skipped": (
        "reads the per-call cascade-skip counter left by the last update; it "
        "opens no store"
    ),
    "last_project_scope": "a read of the scope disclosure left by the last save",
    "db_path": (
        "binds the instance's own store scope with store_scope(self._db_path) "
        "and resolves the path there; it opens no store"
    ),
    "track_file": "records a path on the instance, and opens no store",
    "get_tracked_files": "reads the paths recorded on the instance",
    "clear_tracked_files": "clears the paths recorded on the instance",
    "detect_project_basename": (
        "a static read of the folder-name project id from the session's "
        "location and git; it opens no store"
    ),
}


def _class_node():
    tree = ast.parse(_MEMORY_API_PY.read_text())
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "PACTMemory":
            return node
    raise AssertionError("no PACTMemory class in memory_api.py")


def _public_methods():
    """Each public name the class exposes, with its decorator names.

    Anchored to `FunctionDef` nodes, which are executable definitions. A text
    sweep would count the prose in a docstring that names a method.
    """
    out = {}
    for node in _class_node().body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if node.name.startswith("_"):
            continue
        out[node.name] = {
            "node": node,
            "decorators": {
                d.id if isinstance(d, ast.Name) else getattr(d, "attr", "")
                for d in node.decorator_list
            },
        }
    return out


class TestTheInstrumentIsLive:
    """NON-VACUITY GATES. Read these first.

    Each arm below reasons over a population. An empty or stale population
    makes each of them pass over nothing.
    """

    def test_the_public_surface_is_not_empty(self):
        assert _public_methods(), (
            "no public method found on PACTMemory. The class was renamed, or "
            "this arm parses the wrong file"
        )

    def test_the_decorated_set_is_not_empty(self):
        decorated = [
            name for name, info in _public_methods().items()
            if DECORATOR in info["decorators"]
        ]
        assert decorated, (
            "no method carries {0}. Either the decorator was renamed and this "
            "arm now measures nothing, or the mechanism was removed".format(
                DECORATOR)
        )

    def test_each_exemption_names_a_method_that_is_present(self):
        """A STALE EXEMPTION IS A SILENT WIDENING. If a method is deleted or
        renamed and its exemption stays, the map grows a name that excuses
        nothing, and the next reader treats the list as reviewed."""
        public = set(_public_methods())
        attrs = {n for n in dir(PACTMemory) if not n.startswith("_")}
        for name, reason in EXEMPT.items():
            assert name in public or name in attrs, (
                "the exemption for {0} names no member of PACTMemory".format(
                    name)
            )
            assert reason.strip(), (
                "the exemption for {0} carries no reason".format(name)
            )

    def test_every_public_callable_is_a_definition_the_scan_reads(self):
        """The population is the class body's `def` statements, so a public
        method bound any other way (an alias of a private function, a
        `partialmethod`, an attribute set after the class) would be outside
        it and carry no decorator unseen. Every public callable or
        descriptor the class defines must be one of those definitions."""
        bound = {
            name for name, value in vars(PACTMemory).items()
            if not name.startswith("_") and (callable(value) or hasattr(value, "__get__"))
        }
        assert bound - set(_public_methods()) == set(), sorted(bound - set(_public_methods()))
        assert "save" in bound, "the runtime read found no public method"


class TestEachPublicEntryPointCarriesTheScope:
    """FAIL-CLOSED over the public surface.

    MUTANT: add a public method to PACTMemory with no decorator. It sits in
    neither the decorated set nor the exemption map, and this arm reddens.
    That is the forward property, and it fires on a CODE EDIT rather than on
    a test input, so a new entry point with no test of its own is visible.

    WHAT IT DOES NOT SEPARATE: it stays green when a decorated method stops
    reaching a store, and it stays green when an exempt method starts
    reaching one. The second arm below covers part of that.
    """

    def test_each_public_method_is_decorated_or_declared_exempt(self):
        unclassified = sorted(
            name for name, info in _public_methods().items()
            if DECORATOR not in info["decorators"] and name not in EXEMPT
        )
        assert not unclassified, (
            "these public methods carry neither {0} nor a declared "
            "exemption: {1}. A public entry point without the scope reads the "
            "DEFAULT store while the caller named another one. Add the "
            "decorator, or add an exemption WITH ITS REASON".format(
                DECORATOR, unclassified)
        )

    def test_no_exempt_method_opens_a_connection_directly(self):
        """A NARROW COVER FOR THE GAP ABOVE, and it claims nothing wider.

        It sees a direct `db_connection` call in an exempt body. It does NOT
        see a store reached through a helper, which is the same limit that
        disqualified the call-graph alphabet.
        """
        offenders = []
        for name, info in _public_methods().items():
            if name not in EXEMPT:
                continue
            for node in ast.walk(info["node"]):
                if (isinstance(node, ast.Call)
                        and getattr(node.func, "id", None) == "db_connection"):
                    offenders.append((name, node.lineno))
        assert not offenders, (
            "these exempt methods open a connection: {0}. An exemption says "
            "the method reaches no store, and this one does".format(offenders)
        )


# One call per exemption, keyed by name: the map's keys are the exemption
# set, so no wording in a reason selects what is run.
_OPENS_NO_STORE = {
    "project_id": lambda memory: memory.project_id,
    "session_id": lambda memory: memory.session_id,
    "last_embedding_status": lambda memory: memory.last_embedding_status,
    "last_sync_status": lambda memory: memory.last_sync_status,
    "last_cascade_skipped": lambda memory: memory.last_cascade_skipped,
    "last_project_scope": lambda memory: memory.last_project_scope,
    "db_path": lambda memory: memory.db_path,
    "track_file": lambda memory: memory.track_file("src/x.py"),
    "get_tracked_files": lambda memory: memory.get_tracked_files(),
    "clear_tracked_files": lambda memory: memory.clear_tracked_files(),
    "detect_project_basename": lambda memory: PACTMemory.detect_project_basename(),
}


def test_each_exemption_opens_no_store(tmp_path, monkeypatch):
    """Every exemption is run, in a repository with a store beside it, with
    `sqlite3.connect` and `sqlite3.Connection` refused. Each refusal is
    recorded as well as raised, so an open inside a handler that swallows
    the raise is still seen. RED WHEN an exempt member opens a store through
    either name, or an exemption is added without a call here.

    NOT COVERED: a store read as a plain file (`open`, `read_bytes`), and a
    connection class reached under another name than the two refused."""
    from fixtures.identity_git import assert_outside_repository, make_repo
    from scripts.database import db_connection, ensure_initialized
    from scripts.database import sqlite3 as db_sqlite3

    assert set(EXEMPT) == set(_OPENS_NO_STORE)
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "widget", remote="https://github.com/acme/widget.git")
    store = tmp_path / "store.db"
    with db_connection(store) as conn:
        ensure_initialized(conn)
    monkeypatch.chdir(repo)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    memory = PACTMemory(session_id="s", db_path=store)

    opened = []

    def refused(*args, **kwargs):
        opened.append(args)
        raise AssertionError(f"a store was opened: {args!r}")

    monkeypatch.setattr(db_sqlite3, "Connection", refused)
    with pytest.raises(AssertionError, match="a store was opened"):
        db_sqlite3.Connection(str(store))  # control: the class is refused by this name
    monkeypatch.setattr(db_sqlite3, "connect", refused)
    with pytest.raises(AssertionError, match="a store was opened"):
        memory.get_status()  # control: the refusal reaches a method that opens one
    assert len(opened) >= 2, opened  # control: both refusals above were recorded
    del opened[:]
    for name, call in _OPENS_NO_STORE.items():
        call(memory)
        assert opened == [], (name, opened)


class TestNoDecoratedMethodIsAGenerator:
    """The decorator returns `method(...)` from INSIDE the `with` block.

    A GENERATOR FUNCTION RETURNS ITS GENERATOR IMMEDIATELY AND RUNS ITS BODY
    LATER. The `with` block therefore closes before the first row is read, so
    the body resolves the DEFAULT store while an eager method on the same
    instance, with the same binding, resolves the scoped file. Same binding,
    opposite store.

    UNREACHABLE TODAY, and that is measured rather than assumed: no decorated
    method holds a `yield`. This arm exists because the hazard arrives with an
    ORDINARY EDIT, and nothing else in the tree reports it.

    MUTANT: add a `yield` to any decorated method. This arm reddens.

    ANCHORED TO SYNTAX, NOT TO TEXT. A docstring that names `yield`, and a
    comment that warns about generators, are prose. Only a `Yield` node in the
    body makes a function a generator, and `functools.wraps` puts a wrapper
    between a caller and the function, so a runtime probe on the wrapper can
    report on the wrapper rather than on the method.
    """

    def test_no_decorated_method_yields(self):
        generators = []
        for name, info in _public_methods().items():
            if DECORATOR not in info["decorators"]:
                continue
            for node in ast.walk(info["node"]):
                if isinstance(node, (ast.Yield, ast.YieldFrom)):
                    generators.append((name, node.lineno))
                    break
        assert not generators, (
            "these decorated methods are generators: {0}. The scope closes "
            "before the body runs, so the body resolves the DEFAULT store "
            "while the caller named another one".format(generators)
        )

    def test_the_syntax_instrument_disagrees_with_a_text_instrument(self):
        """CONTROL FOR THE ARM ABOVE, and it is the reason that arm is
        trustworthy.

        THE FIXTURE IS THIS FILE, and the choice is deliberate. My first
        version pointed the control at `memory_api.py` and it FAILED: that
        module names `yield` in no comment and in no docstring, so the text
        count and the syntax count were each ZERO and AGREED. A control on a
        population that cannot discriminate proves nothing, which is the same
        vacuity this whole task is about.

        THIS module names `yield` several times in prose and holds no `Yield`
        node. So the two instruments MUST disagree here. If they ever agree,
        the syntax arm above is reading text after all.
        """
        this_file = pathlib.Path(__file__)
        source = this_file.read_text()
        text_hits = source.count("yield")
        syntax_hits = sum(
            1 for node in ast.walk(ast.parse(source))
            if isinstance(node, (ast.Yield, ast.YieldFrom))
        )
        assert text_hits > 0, (
            "the fixture holds no prose mention of the keyword, so it cannot "
            "separate the two instruments"
        )
        assert syntax_hits == 0, (
            "this module gained a real generator, so it is no longer a valid "
            "fixture for this control"
        )
        assert text_hits > syntax_hits, (
            "the text sweep found {0} and the syntax walk found {1}. The two "
            "agree, so this control proves nothing about which instrument "
            "the arm above uses".format(text_hits, syntax_hits)
        )
