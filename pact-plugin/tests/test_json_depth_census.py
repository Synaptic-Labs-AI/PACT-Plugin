"""
Location: pact-plugin/tests/test_json_depth_census.py
Summary: JSON nested past the parser's depth is handled as malformed JSON by
         every hook. `json.loads` raises RecursionError for such input, which
         is not a ValueError, so a handler that names only ValueError or
         JSONDecodeError lets it escape as an internal error.
Used by: pytest. The census reads every file under hooks/ and fails on any
         JSON parse whose function has no handler for RecursionError; the
         behaviour tests run the entry points a deep team config or a deep
         stdin frame reaches.
"""
import ast
import io
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

import stop_background_gate
from shared import pact_context
from helpers import CHILD_PYTHON

HOOKS_DIR = Path(__file__).parent.parent / "hooks"

_TOO_DEEP_JSON = '{"a":' * 100_000 + "1" + "}" * 100_000
_TORN_FRAME = "{torn"

# Exception names that catch a torn frame's JSONDecodeError, and those that
# catch the RecursionError a frame nested too deep raises.
_CATCHES_TORN = {"JSONDecodeError", "ValueError", "Exception", "BaseException", "<bare>"}
_CATCHES_DEEP = {"RecursionError", "RuntimeError", "Exception", "BaseException", "<bare>"}
_PARSE_FUNCTIONS = ("load", "loads")
_DECODER_METHODS = ("decode", "raw_decode")
_IMPORTERS = ("import_module", "__import__")

# LIMITS. The census resolves names within one module, statically. It does
# not see a parser reached through any of these forms; the last test in this
# module fails if one of them appears under hooks/:
#   - getattr(json, "loads"), vars(json)["loads"], sys.modules["json"];
#   - import_module or __import__ given a name that is not a string literal,
#     or __import__ given a fromlist;
#   - a parser held in a container (list, tuple, set, dict) and called
#     through a subscript;
#   - eval or exec;
#   - a parser bound to a module-level name and imported by another module.
# A parser handed to another call as a value (map(json.loads, xs),
# functools.partial(json.loads), a keyword argument) is always reported as
# uncovered, inside a try or not: the parse runs where the callee calls it.


def _imported(node):
    """The module name a literal import_module("...") or __import__("...")
    call returns, else None. __import__("json.decoder") returns json."""
    if not (isinstance(node, ast.Call) and len(node.args) == 1 and not node.keywords):
        return None
    func = node.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
    arg = node.args[0]
    if name not in _IMPORTERS or not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)):
        return None
    return arg.value.split(".")[0] if name == "__import__" else arg.value


def _handler_names(node) -> set:
    if node is None:
        return {"<bare>"}
    if isinstance(node, ast.Tuple):
        return set().union(*(_handler_names(e) for e in node.elts))
    if isinstance(node, ast.Attribute):
        return {node.attr}
    if isinstance(node, ast.Name):
        return {node.id}
    return {"?"}


def _only_reraises(handler: ast.ExceptHandler) -> bool:
    """True for a handler whose whole body hands the exception back."""
    return all(
        isinstance(stmt, ast.Raise)
        and (stmt.exc is None or (isinstance(stmt.exc, ast.Name) and stmt.exc.id == handler.name))
        for stmt in handler.body
    )


def _held_name(node):
    """The name a value is held under: `x`, or the last part of `self.x`."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


class _JsonNames:
    """What each name in one module resolves to: the json module, one of its
    parse functions, its decoder class, or a decoder instance."""

    def __init__(self, tree: ast.AST):
        self.modules: set = set()
        self.submodules: set = set()  # names bound to json.decoder
        self.parsers: set = set()
        self.decoder_classes: set = set()
        # An unannotated parameter is resolved by its conventional spelling.
        self.decoders: set = {"decoder", "_decoder"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "json":
                        self.modules.add(alias.asname or "json")
                    elif alias.name == "json.decoder":
                        # Without an alias the name bound is json itself.
                        (self.submodules if alias.asname else self.modules).add(alias.asname or "json")
            elif isinstance(node, ast.ImportFrom) and node.module in ("json", "json.decoder") and not node.level:
                for alias in node.names:
                    held = alias.asname or alias.name
                    if alias.name == "*":
                        if node.module == "json":
                            self.parsers.update(_PARSE_FUNCTIONS)
                        self.decoder_classes.add("JSONDecoder")
                    elif alias.name == "decoder" and node.module == "json":
                        self.submodules.add(held)
                    elif alias.name in _PARSE_FUNCTIONS:
                        self.parsers.add(held)
                    elif alias.name == "JSONDecoder":
                        self.decoder_classes.add(held)
        # Assignments can chain (a = json.loads; b = a), so read them until
        # nothing new is learned.
        while self._learn(tree):
            pass

    def _is_module(self, node) -> bool:
        return (isinstance(node, ast.Name) and node.id in self.modules) or _imported(node) == "json"

    def _is_submodule(self, node) -> bool:
        if isinstance(node, ast.Attribute):
            return node.attr == "decoder" and self._is_module(node.value)
        return (isinstance(node, ast.Name) and node.id in self.submodules) or _imported(node) == "json.decoder"

    def is_parser(self, node) -> bool:
        if isinstance(node, ast.NamedExpr):
            return self.is_parser(node.value)
        if isinstance(node, ast.Attribute) and self._is_module(node.value):
            return node.attr in _PARSE_FUNCTIONS
        return _held_name(node) in self.parsers and not self._is_module(
            getattr(node, "value", None)
        )

    def is_decoder_class(self, node) -> bool:
        if isinstance(node, ast.Attribute) and node.attr == "JSONDecoder":
            return self._is_module(node.value) or self._is_submodule(node.value)
        return isinstance(node, ast.Name) and node.id in self.decoder_classes

    def is_decoder(self, node) -> bool:
        if isinstance(node, ast.Call):
            return self.is_decoder_class(node.func)
        return _held_name(node) in self.decoders

    def is_decoder_method(self, node) -> bool:
        if isinstance(node, ast.NamedExpr):
            return self.is_decoder_method(node.value)
        return (
            isinstance(node, ast.Attribute)
            and node.attr in _DECODER_METHODS
            and self.is_decoder(node.value)
        )

    def _pairs(self, tree):
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    yield from self._unpack(target, node.value)
            elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
                yield node.target, node.value
            elif isinstance(node, ast.arguments):
                # A default value is what the parameter holds when not passed.
                positional = node.posonlyargs + node.args
                for arg, default in zip(positional[len(positional) - len(node.defaults):], node.defaults):
                    yield ast.Name(id=arg.arg), default
                for arg, default in zip(node.kwonlyargs, node.kw_defaults):
                    if default is not None:
                        yield ast.Name(id=arg.arg), default
            elif isinstance(node, ast.arg) and node.annotation is not None:
                if self.is_decoder_class(node.annotation):
                    yield ast.Name(id=node.arg), ast.Call(func=node.annotation, args=[], keywords=[])

    def _unpack(self, target, value):
        if isinstance(target, (ast.Tuple, ast.List)) and isinstance(value, (ast.Tuple, ast.List)):
            for sub_target, sub_value in zip(target.elts, value.elts):
                yield from self._unpack(sub_target, sub_value)
        else:
            yield target, value

    def _learn(self, tree) -> bool:
        before = self._sizes()
        for target, value in self._pairs(tree):
            held = _held_name(target)
            if held is None:
                continue
            if self._is_module(value):
                self.modules.add(held)
            elif self._is_submodule(value):
                self.submodules.add(held)
            elif self.is_parser(value) or self.is_decoder_method(value):
                self.parsers.add(held)
            elif self.is_decoder_class(value):
                self.decoder_classes.add(held)
            elif self.is_decoder(value) and not isinstance(value, ast.Attribute):
                self.decoders.add(held)
            elif isinstance(value, ast.Attribute) and value.attr in self.decoders and not self._is_module(value.value):
                self.decoders.add(held)
        return before != self._sizes()

    def _sizes(self) -> tuple:
        return tuple(map(len, (self.modules, self.submodules, self.parsers, self.decoders, self.decoder_classes)))


class _Census(ast.NodeVisitor):
    """Every JSON parse call in one module, each with whether a frame nested
    too deep reaches the handler a torn frame reaches."""

    def __init__(self, tree: ast.AST):
        self.names = _JsonNames(tree)
        self.tries: list = []
        self.calls: list = []  # (lineno, covered)
        self.visit(tree)

    def visit_FunctionDef(self, node):
        # A handler in the caller does not count for the callee.
        saved, self.tries = self.tries, []
        self.generic_visit(node)
        self.tries = saved

    visit_AsyncFunctionDef = visit_FunctionDef
    visit_Lambda = visit_FunctionDef

    def visit_Try(self, node):
        self.tries.append(node)
        for child in node.body:
            self.visit(child)
        self.tries.pop()
        for child in node.handlers + node.orelse + node.finalbody:
            self.visit(child)

    visit_TryStar = visit_Try

    def _covered(self) -> bool:
        """The innermost try that catches either exception decides: the first
        of its handlers to catch one of them must catch both, and do more than
        hand it back."""
        for node in reversed(self.tries):
            for handler in node.handlers:
                names = _handler_names(handler.type)
                torn, deep = names & _CATCHES_TORN, names & _CATCHES_DEEP
                if torn or deep:
                    return bool(torn and deep) and not _only_reraises(handler)
        return False

    def visit_Call(self, node):
        if self.names.is_parser(node.func) or self.names.is_decoder_method(node.func):
            self.calls.append((node.lineno, self._covered()))
        for value in node.args + [keyword.value for keyword in node.keywords]:
            if isinstance(value, ast.Starred):
                value = value.value
            if self.names.is_parser(value) or self.names.is_decoder_method(value):
                # Handed to the callee, the parser runs where it is called.
                self.calls.append((value.lineno, False))
        self.generic_visit(node)


def _all_calls(source: str) -> list:
    return _Census(ast.parse(source)).calls


def _uncovered(source: str) -> list:
    return [line for line, covered in _all_calls(source) if not covered]


def _census_of(directory: Path) -> tuple:
    """(files read, parses seen, gaps as "relative/path.py:line") under a directory."""
    files = sorted(p for p in directory.rglob("*.py") if "__pycache__" not in p.parts)
    counted, gaps = 0, []
    for path in files:
        source = path.read_text(encoding="utf-8")
        counted += len(_all_calls(source))
        gaps += [f"{path.relative_to(directory)}:{line}" for line in _uncovered(source)]
    return len(files), counted, gaps


def test_too_deep_json_raises_recursion_error_not_value_error():
    """Control: the input below exercises the RecursionError branch."""
    with pytest.raises(RecursionError):
        json.loads(_TOO_DEEP_JSON)


_TORN_ONLY = "    except ValueError:\n        return None\n"
_BOTH = "    except (ValueError, RecursionError):\n        return None\n"


@pytest.mark.parametrize(
    "source,expected",
    [
        ("import json\ndef f(t):\n    try:\n        return json.loads(t)\n" + _TORN_ONLY, [4]),
        ("import json\ndef f(t):\n    try:\n        return json.loads(t)\n" + _BOTH, []),
        ("import json\ndef f(t):\n    return json.loads(t)\n", [3]),
        # One catch-all handler takes the torn frame and the deep one alike.
        ("import json\ndef f(s):\n    try:\n        return json.load(s)\n"
         "    except Exception:\n        return None\n", []),
        # A handler in the caller does not count for the callee.
        ("import json\ndef outer(t):\n    try:\n        def inner():\n"
         "            return json.loads(t)\n        return inner()\n"
         "    except RecursionError:\n        return None\n", [5]),
        # A parse inside a handler body is not covered by that try.
        ("import json\ndef f(t):\n    try:\n        pass\n"
         "    except RecursionError:\n        return json.loads(t)\n", [6]),
        ("import json\ndef f(t, decoder):\n    try:\n"
         "        return decoder.raw_decode(t, 0)\n"
         "    except json.JSONDecodeError:\n        return None\n", [4]),
        # A catch-all further out is a different answer from the torn frame's.
        ("import json\ndef f(t):\n    try:\n        try:\n"
         "            return json.loads(t)\n"
         "        except json.JSONDecodeError:\n            return None\n"
         "    except Exception:\n        return 'warning'\n", [5]),
        # So is a later handler of the same try.
        ("import json\ndef f(t):\n    try:\n        return json.loads(t)\n"
         "    except ValueError:\n        return None\n"
         "    except Exception:\n        return 'warning'\n", [4]),
        # A handler for the deep frame alone leaves the torn one a different answer.
        ("import json\ndef f(t):\n    try:\n        return json.loads(t)\n"
         "    except RecursionError:\n        return 'deep'\n"
         "    except ValueError:\n        return None\n", [4]),
        # A handler that only hands the exception back is not cover.
        ("import json\ndef f(t):\n    try:\n        return json.loads(t)\n"
         "    except (ValueError, RecursionError):\n        raise\n", [4]),
        ("import json\ndef f(t):\n    try:\n        return json.loads(t)\n"
         "    except (ValueError, RecursionError) as error:\n        raise error\n", [4]),
        # A try that catches neither exception is passed through.
        ("import json\ndef f(t):\n    try:\n        try:\n"
         "            return json.loads(t)\n        finally:\n            pass\n" + _BOTH, []),
        ("import json\ndef f(t):\n    try:\n        try:\n"
         "            return json.loads(t)\n"
         "        except OSError:\n            return 0\n" + _BOTH, []),
    ],
)
def test_the_census_reports_a_parse_a_deep_frame_escapes(source, expected):
    assert _uncovered(source) == expected


# One uncovered parse per way of reaching the parser; each is on line 4.
_PARSE_FORMS = {
    "module": "import json\ndef f(t):\n    try:\n        return json.loads(t)\n",
    "module-alias": "import json as j\ndef f(t):\n    try:\n        return j.loads(t)\n",
    "from-import": "from json import loads\ndef f(t):\n    try:\n        return loads(t)\n",
    "from-import-alias": "from json import load as rd\ndef f(t):\n    try:\n        return rd(t)\n",
    "function-held": "import json\nparse = json.loads\ntry:\n    parse('1')\n",
    "function-held-twice": "import json\nfirst = json.loads; again = first\ntry:\n    again('1')\n",
    "decoder-inline-decode": "import json\ndef f(t):\n    try:\n        return json.JSONDecoder().decode(t)\n",
    "decoder-inline-raw": "import json\ndef f(t):\n    try:\n        return json.JSONDecoder().raw_decode(t)\n",
    "decoder-any-name": "import json\nreader = json.JSONDecoder()\ntry:\n    reader.decode('1')\n",
    "decoder-unpacked": "import json\nreader, n = json.JSONDecoder(), 0\ntry:\n    reader.raw_decode('1')\n",
    "decoder-on-self": "import json\nclass C:\n    def f(self, t):\n        return self._r.decode(t)\n"
                       "    def __init__(self):\n        self._r = json.JSONDecoder()\n",
    "decoder-class-alias": "from json import JSONDecoder as D\nreader = D()\ntry:\n    reader.decode('1')\n",
    "decoder-class-held": "import json\nD = json.JSONDecoder\ntry:\n    D().decode('1')\n",
    "decoder-submodule": "import json\ndef f(t):\n    try:\n        return json.decoder.JSONDecoder().decode(t)\n",
    "decoder-annotated": "import json\ndef f(t, r: json.JSONDecoder):\n    try:\n        return r.decode(t)\n",
    "decoder-method-held": "import json\nparse = json.JSONDecoder().decode\ntry:\n    parse('1')\n",
    "star-import": "from json import *\ndef f(t):\n    try:\n        return loads(t)\n",
    "import-module": "import importlib\ndef f(t):\n    try:\n        return importlib.import_module('json').loads(t)\n",
    "import-module-held": "from importlib import import_module\nj = import_module('json')\ntry:\n    j.loads('1')\n",
    "dunder-import": "def f(t):\n    pass\n    try:\n        return __import__('json').loads(t)\n",
    "submodule-alias": "import json.decoder as jd\ndef f(t):\n    try:\n        return jd.JSONDecoder().decode(t)\n",
    "submodule-from": "from json import decoder\ndef f(t):\n    try:\n        return decoder.JSONDecoder().raw_decode(t)\n",
    "submodule-imported": "import importlib\ndef f(t):\n    try:\n        return importlib.import_module('json.decoder').JSONDecoder().decode(t)\n",
    "default-argument": "import json\ndef f(t, parse=json.loads):\n    try:\n        return parse(t)\n",
    "keyword-only-default": "import json\ndef f(t, *, parse=json.loads):\n    try:\n        return parse(t)\n",
    "walrus-call": "import json\ndef f(t):\n    try:\n        return (p := json.loads)(t)\n",
}


def _closed(form: str, handler: str) -> str:
    if form == "decoder-on-self":
        return _PARSE_FORMS[form]
    indent = "    " if "def f" in _PARSE_FORMS[form] else ""
    return _PARSE_FORMS[form] + handler.replace("    ", indent, 1).replace(
        "        return None", indent + "    pass"
    )


@pytest.mark.parametrize("form", sorted(_PARSE_FORMS))
def test_the_census_sees_a_parse_however_the_parser_is_named(form):
    assert _uncovered(_closed(form, _TORN_ONLY)) == [4]
    if form != "decoder-on-self":
        # Matched control: the same parse with both exceptions handled passes.
        assert _all_calls(_closed(form, _BOTH)) == [(4, True)]


# A parser handed to a callee as a value; the reference is on line 4.
_HANDED_FORMS = {
    "map-callback": "import json\ndef f(xs):\n    try:\n        return list(map(json.loads, xs))\n",
    "partial": "import functools, json\ndef f(t):\n    try:\n        return functools.partial(json.loads, t)()\n",
    "keyword": "import json\ndef f(t, run):\n    try:\n        return run(t, parse=json.loads)\n",
    "after-starred": "from json import loads\ndef f(t, run):\n    try:\n        return run(*[t], loads)\n",
    "decoder-method": "import json\ndef f(xs):\n    try:\n        return map(json.JSONDecoder().decode, xs)\n",
}


@pytest.mark.parametrize("form", sorted(_HANDED_FORMS))
def test_a_parser_handed_to_a_callee_is_reported_even_inside_a_try(form):
    source = _HANDED_FORMS[form] + _BOTH
    assert (4, False) in _all_calls(source), _all_calls(source)


def test_a_callee_handed_something_else_is_not_a_parse():
    """Matched control for the handed forms."""
    source = "import json\ndef f(xs, run):\n    return list(map(str, xs)), run(parse=json.dumps)\n"
    assert _all_calls(source) == []


def test_the_census_does_not_take_another_decode_for_a_json_parse():
    source = (
        "import json\ndef f(raw, codec):\n    text = raw.decode('utf-8')\n"
        "    return codec.loads(text), json.dumps(text)\n"
    )
    assert _all_calls(source) == []


@pytest.mark.parametrize("form", sorted(_PARSE_FORMS))
def test_a_probe_file_with_an_uncovered_parse_fails_the_hooks_census(form, tmp_path):
    """The check the hooks census makes, run on a directory holding one probe."""
    (tmp_path / "shared").mkdir()
    (tmp_path / "shared" / "probe.py").write_text(_closed(form, _TORN_ONLY), encoding="utf-8")
    assert _census_of(tmp_path) == (1, 1, ["shared/probe.py:4"])


def test_every_json_parse_under_hooks_handles_json_nested_too_deep():
    files, counted, gaps = _census_of(HOOKS_DIR)
    # Control on the instrument: it sees the hooks and their parses.
    assert files > 50 and counted > 100, (files, counted)
    assert not gaps, (
        "at these JSON parses a frame nested too deep does not reach the "
        "handler a torn frame reaches (the innermost try that catches either "
        "must catch both in one handler that does more than re-raise), so it "
        f"gets a different answer: {gaps}"
    )


def _deep_team(tmp_path) -> str:
    team_dir = tmp_path / "team-deep"
    team_dir.mkdir()
    (team_dir / "config.json").write_text(_TOO_DEEP_JSON, encoding="utf-8")
    return "team-deep"


def test_a_team_config_nested_too_deep_has_no_lead_session_id(tmp_path):
    team = _deep_team(tmp_path)
    assert pact_context._read_lead_session_id(team, teams_dir=str(tmp_path)) == ""
    # Matched control: the same call reads a well-formed config.
    (tmp_path / team / "config.json").write_text(json.dumps({"leadSessionId": "s1"}))
    assert pact_context._read_lead_session_id(team, teams_dir=str(tmp_path)) == "s1"


def test_a_team_config_nested_too_deep_has_no_members(tmp_path):
    team = _deep_team(tmp_path)
    assert pact_context.iter_team_members(team, teams_dir=str(tmp_path)) == []
    (tmp_path / team / "config.json").write_text(
        json.dumps({"members": [{"name": "a"}, 3]})
    )
    assert pact_context.iter_team_members(team, teams_dir=str(tmp_path)) == [{"name": "a"}]


def _session_dirs(tmp_path, monkeypatch, contexts: dict) -> Path:
    """A pact-sessions root holding one session dir per entry of `contexts`
    (name -> context file text) for a project the environment names."""
    project = tmp_path / "project"
    project.mkdir()
    config = tmp_path / "config"
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(project))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    root = config / "pact-sessions"
    slug = pact_context._UNSAFE_SLUG_CHARS_RE.sub("_", pact_context.project_slug(str(project)))
    for name, text in contexts.items():
        session = root / slug / name
        session.mkdir(parents=True)
        (session / "pact-session-context.json").write_text(text, encoding="utf-8")
    pact_context._records_cache.clear()
    return root


@pytest.mark.parametrize("unreadable", [_TOO_DEEP_JSON, _TORN_FRAME])
def test_a_session_context_nested_too_deep_is_skipped_by_the_session_scan(
    tmp_path, monkeypatch, unreadable
):
    """One session file the parser refuses is left out; the others are still
    returned, for a deep file exactly as for a torn one."""
    root = _session_dirs(tmp_path, monkeypatch, {
        "a": json.dumps({"team_name": "team-a"}),
        "b": unreadable,
        "c": json.dumps({"team_name": "team-c"}),
    })
    records = pact_context._project_session_records(root)
    assert sorted(path.name for path, _ in records) == ["a", "c"]
    assert sorted(data["team_name"] for _, data in records) == ["team-a", "team-c"]


@pytest.mark.parametrize("unreadable", [_TOO_DEEP_JSON, _TORN_FRAME])
def test_a_session_context_nested_too_deep_does_not_hide_the_cleared_sessions_team(
    tmp_path, monkeypatch, unreadable
):
    root = _session_dirs(tmp_path, monkeypatch, {
        "bad": unreadable,
        "old": json.dumps({"process_key": "key-1", "team_name": "team-x", "started_at": "1"}),
    })
    teams = root.parent / "teams"
    (teams / "team-x").mkdir(parents=True)
    (teams / "team-x" / "config.json").write_text("{}", encoding="utf-8")
    assert pact_context._clear_carryover_team(teams, "new-session", True, "key-1") == "team-x"
    # Matched control: another process key finds no predecessor.
    assert pact_context._clear_carryover_team(teams, "new-session", True, "key-2") is None


@pytest.mark.parametrize("stdin_text", [_TOO_DEEP_JSON, "{torn", ""])
def test_stop_gate_stdin_it_cannot_parse_ends_quietly(stdin_text, monkeypatch, capsys):
    """A Stop frame nested too deep ends like any unparseable one: no
    traceback, nothing printed."""
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin_text))
    assert stop_background_gate.main() is None
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""


def _registered_commands() -> list:
    """Every command hooks.json registers, once each, in file order."""
    registry = json.loads((HOOKS_DIR / "hooks.json").read_text(encoding="utf-8"))
    commands = []
    for groups in registry["hooks"].values():
        for group in groups:
            for hook in group["hooks"]:
                if hook["command"] not in commands:
                    commands.append(hook["command"])
    return commands


# A frame with no session id gets a random one, and a team named after it.
_SENTINEL_SESSION = re.compile(r"\b(unknown|session)-[0-9a-f]{8}\b")
def _parser_reason(frame: str) -> str:
    """The parser's own message for a frame it refuses."""
    try:
        json.loads(frame)
    except (ValueError, RecursionError) as error:
        return str(error)
    raise AssertionError("the frame parsed")


def _answer(command: str, frame: str, root: Path) -> tuple:
    """Run one registered command as the harness does, in its own empty home,
    and return (exit code, stdout, stderr) with that home's path masked."""
    for name in ("home", "config", "project"):
        (root / name).mkdir(parents=True)
    env = {
        key: value for key, value in os.environ.items()
        if not key.startswith(("CLAUDE_", "PACT_"))
    }
    env.update(
        PATH=str(Path(CHILD_PYTHON).parent) + os.pathsep + env.get("PATH", ""),
        HOME=str(root / "home"),
        CLAUDE_CONFIG_DIR=str(root / "config"),
        CLAUDE_PROJECT_DIR=str(root / "project"),
        CLAUDE_PLUGIN_ROOT=str(HOOKS_DIR.parent),
    )
    done = subprocess.run(
        command, shell=True, input=frame, capture_output=True, text=True,
        timeout=120, env=env, cwd=str(root / "project"),
    )

    def masked(text: str) -> str:
        # A hook that quotes the parser's message quotes a different one for
        # each frame; everything around the quote must still match.
        text = text.replace(str(root), "<root>").replace(_parser_reason(frame), "<reason>")
        return _SENTINEL_SESSION.sub(r"\1-<id>", text)

    return done.returncode, masked(done.stdout), masked(done.stderr)


def test_the_registry_names_the_hooks_this_module_runs():
    """Control on the instrument: the registry is read and is not empty."""
    commands = _registered_commands()
    assert len(commands) >= 25, commands
    assert all("${CLAUDE_PLUGIN_ROOT}/hooks/" in command for command in commands)


@pytest.mark.parametrize("command", _registered_commands())
def test_a_registered_hook_answers_a_too_deep_frame_as_it_answers_a_torn_one(
    command, tmp_path
):
    """A frame nested past the parser's depth is one more frame the hook
    cannot read: same exit code, same stdout, same stderr as a torn frame."""
    torn = _answer(command, _TORN_FRAME, tmp_path / "torn")
    deep = _answer(command, _TOO_DEEP_JSON, tmp_path / "deep")
    assert "Traceback" not in torn[2], torn
    assert deep == torn


def _limit_forms(source: str) -> list:
    """Lines where a form from the LIMITS comment appears in code."""
    tree = ast.parse(source)
    names = _JsonNames(tree)
    module_level = {
        _held_name(target)
        for node in tree.body if isinstance(node, (ast.Assign, ast.AnnAssign))
        for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
    }
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            first = node.args[0] if node.args else None
            if name in ("eval", "exec"):
                found.append(node.lineno)
            elif name in ("getattr", "vars") and first is not None and names._is_module(first):
                found.append(node.lineno)
            elif name in _IMPORTERS and _imported(node) is None:
                found.append(node.lineno)
        elif isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute):
            if node.value.attr == "modules" and getattr(node.value.value, "id", None) == "sys":
                key = node.slice
                if not (isinstance(key, ast.Constant) and isinstance(key.value, str)
                        and not key.value.startswith("json")):
                    found.append(node.lineno)
        elif isinstance(node, (ast.List, ast.Tuple, ast.Set, ast.Dict)):
            items = node.values if isinstance(node, ast.Dict) else node.elts
            if any(names.is_parser(item) or names.is_decoder_method(item) for item in items):
                found.append(node.lineno)
    found += [1 for held in module_level & names.parsers]
    return sorted(found)


@pytest.mark.parametrize("source", [
    "import json\nf = getattr(json, 'loads')\n",
    "import json\nf = vars(json)['loads']\n",
    "import sys\nm = sys.modules['json']\n",
    "import sys\nm = sys.modules[name]\n",
    "import importlib\nm = importlib.import_module(name)\n",
    "m = __import__('json', fromlist=['decoder'])\n",
    "import json\nparsers = {'j': json.loads}\n",
    "import json\nparsers = [json.JSONDecoder().decode]\n",
    "eval('1')\n",
    "import json\nparse = json.loads\n",
])
def test_the_limits_check_sees_each_declared_form(source):
    """Positive control for the check below."""
    assert _limit_forms(source)


def test_the_limits_check_passes_ordinary_code():
    source = (
        "import json, sys\ndef f(t):\n    parse = json.loads\n    return parse(t)\n"
        "sys.modules['shared'] = None\nx = getattr(sys, 'argv')\n"
    )
    assert _limit_forms(source) == []


def test_no_hook_reaches_a_parser_through_a_form_the_census_cannot_see():
    files = sorted(p for p in HOOKS_DIR.rglob("*.py") if "__pycache__" not in p.parts)
    assert len(files) > 50, len(files)
    found = [
        f"{path.relative_to(HOOKS_DIR)}:{line}"
        for path in files
        for line in _limit_forms(path.read_text(encoding="utf-8"))
    ]
    assert not found, f"a parse here is outside what the census can check: {found}"
