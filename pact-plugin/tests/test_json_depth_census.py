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
from pathlib import Path

import pytest

import stop_background_gate
from shared import pact_context

HOOKS_DIR = Path(__file__).parent.parent / "hooks"

_TOO_DEEP_JSON = '{"a":' * 100_000 + "1" + "}" * 100_000

# Handler types that catch RecursionError (a RuntimeError subclass).
_COVERS = {"RecursionError", "RuntimeError", "Exception", "BaseException", "<bare>"}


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


def _is_json_parse(call: ast.Call) -> bool:
    func = call.func
    if not isinstance(func, ast.Attribute):
        return False
    if func.attr in ("raw_decode", "decode") and isinstance(func.value, ast.Name):
        return func.value.id in ("decoder", "_decoder")
    return (
        func.attr in ("load", "loads")
        and isinstance(func.value, ast.Name)
        and func.value.id in ("json", "_json")
    )


class _Census(ast.NodeVisitor):
    """Every JSON parse call, with the exception names the try blocks around
    it, inside its own function, catch."""

    def __init__(self):
        self.tries: list = []
        self.calls: list = []  # (lineno, caught names)

    def visit_FunctionDef(self, node):
        saved, self.tries = self.tries, []
        self.generic_visit(node)
        self.tries = saved

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Try(self, node):
        caught = set().union(*(_handler_names(h.type) for h in node.handlers))
        self.tries.append(caught)
        for child in node.body:
            self.visit(child)
        self.tries.pop()
        for child in node.handlers + node.orelse + node.finalbody:
            self.visit(child)

    def visit_Call(self, node):
        if _is_json_parse(node):
            self.calls.append((node.lineno, set().union(*self.tries)))
        self.generic_visit(node)


def _uncovered(source: str) -> list:
    census = _Census()
    census.visit(ast.parse(source))
    return [line for line, caught in census.calls if not caught & _COVERS]


def _all_calls(source: str) -> list:
    census = _Census()
    census.visit(ast.parse(source))
    return census.calls


def test_too_deep_json_raises_recursion_error_not_value_error():
    """Control: the input below exercises the RecursionError branch."""
    with pytest.raises(RecursionError):
        json.loads(_TOO_DEEP_JSON)


@pytest.mark.parametrize(
    "source,expected",
    [
        ("import json\ndef f(t):\n    try:\n        return json.loads(t)\n"
         "    except ValueError:\n        return None\n", [4]),
        ("import json\ndef f(t):\n    try:\n        return json.loads(t)\n"
         "    except (ValueError, RecursionError):\n        return None\n", []),
        ("import json\ndef f(t):\n    return json.loads(t)\n", [3]),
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
    ],
)
def test_the_census_reports_a_parse_with_no_recursion_cover(source, expected):
    assert _uncovered(source) == expected


def test_every_json_parse_under_hooks_handles_json_nested_too_deep():
    files = sorted(
        p for p in HOOKS_DIR.rglob("*.py") if "__pycache__" not in p.parts
    )
    counted = 0
    gaps = []
    for path in files:
        source = path.read_text(encoding="utf-8")
        counted += len(_all_calls(source))
        gaps += [f"{path.relative_to(HOOKS_DIR)}:{line}" for line in _uncovered(source)]
    # Control on the instrument: it sees the hooks and their parses.
    assert len(files) > 50 and counted > 100, (len(files), counted)
    assert not gaps, (
        "these JSON parses have no handler for RecursionError in their own "
        "function, so JSON nested too deep escapes as an internal error "
        f"instead of taking the malformed-JSON branch: {gaps}"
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


@pytest.mark.parametrize("stdin_text", [_TOO_DEEP_JSON, "{torn", ""])
def test_stop_gate_stdin_it_cannot_parse_ends_quietly(stdin_text, monkeypatch, capsys):
    """A Stop frame nested too deep ends like any unparseable one: no
    traceback, nothing printed."""
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin_text))
    assert stop_background_gate.main() is None
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""
