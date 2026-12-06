"""
Tests for shared/pact_context.py — session context module.

Tests cover:

get_pact_context():
1. Returns all fields from a valid context file
2. Returns empty strings when file is missing
3. Returns empty strings when file contains invalid JSON
4. Caches result on second call (module-level _cache)
5. Returns empty strings when file has missing keys

get_team_name():
6. Returns lowercased team_name
7. Returns empty string when context file is missing

get_session_id():
8. Returns session_id from context file
9. Returns empty string when context file is missing

get_project_dir():
10. Returns project_dir from context file

resolve_agent_name():
11. Returns agent_name from input_data when present
12. Splits agent_id on @ and returns name part (step 2)
13. Handles @ split edge cases: @ at start, multiple @, no @ (step 2 edges)
14. Resolves agent_id via team config lookup
15. Falls back to agent_type with pact- prefix stripped
16. Returns empty string when no identity info available
17. Falls back to agent_type when team config missing
18. Falls back to agent_type when agent_id not in members
19. Returns agent_type as-is when it doesn't start with pact- or PACT:pact-
19b. Resolves "PACT:pact-<name>" like "pact-<name>"; any other "PACT:" value as-is
20. Handles non-list members gracefully

write_context():
21. Creates context file with correct content
22. Uses atomic write (temp file + rename)
23. Sets file permissions to 0o600
24. Creates parent directory if missing
25. Handles write errors gracefully (fail-open)
25b. Skips write when session_id and project_dir are empty

--- Extended Coverage (Test Engineer) ---

get_pact_context() edge cases:
26. Returns empty strings when file is read-protected (+ logs to stderr)
27. Returns empty strings when JSON is a non-dict type (e.g., list)
28. Coerces non-string values to strings
29. Caches error result (no repeated file reads on error)
30. Returns empty strings for empty JSON object

get_team_name() edge cases:
31. Does not transform other accessors (only team_name lowercased)

resolve_agent_name() edge cases:
32. Skips empty string agent_name (falsy)
33. Falls back when agent_id present but no team_name available
34. Handles corrupt team config JSON gracefully
35. Uses default team_name from context file when not provided
36. Handles agent_id without agent_type (no fallback after failed lookup)
37. Prefers agent_name over agent_id even when both present

write_context() edge cases:
38. Writes valid ISO 8601 timestamp in started_at
39. Cleans up temp file on write failure

Integration:
40. write_context → get_pact_context round-trip
41. write_context → get_team_name/get_session_id/get_project_dir round-trip

Category C fallback (memory scripts — shared pact_session module):
42. get_session_id_from_context_file returns session_id from session-scoped context file
43. get_session_id_from_context_file returns empty string when file missing
43b. get_session_id_from_context_file returns empty string with no args
44. get_session_id_from_context_file returns empty string on invalid JSON
45. _detect_session_id returns None without context (no env fallback)
46. _get_embedding_attempted_path falls back to 'unknown' without context

init():
47. Second init() call is a no-op (idempotency guard)
48. Missing session_id leaves _context_path as None (readers return empty context)
48b. session_id present but CLAUDE_PROJECT_DIR absent leaves _context_path as None

Additional write_context():
49. Overwrites existing file
50. No temp files left on success

Additional resolve_agent_name():
51. agent_id found in config skips agent_type check
52. member with missing name field returns empty string

Additional Category C:
53. memory_api imports get_session_id_from_context_file from pact_session
54. memory_init imports get_session_id_from_context_file from pact_session
55. _get_embedding_attempted_path falls back to "unknown" when no context file

Additional write_context():
56. Creates deeply nested parent directories

Concurrent:
57. Concurrent writes produce valid JSON

Uninitialized accessors:
57b. get_pact_context() returns _EMPTY_CONTEXT when _context_path is None
57c. write_context() computes session-scoped path when _context_path is None

Migration completeness (AST-based scanner — os.environ.get, os.getenv, os.environ[]):
58-60. No hook runtime code reads phantom env vars (parametrized x3)
61-63. No skill script runtime code reads phantom env vars (parametrized x3)

--- Fresh Review Tests ---

init() ordering:
64. get_team_name() before init() returns empty; after init() reads session-scoped

Session-scoped path E2E:
65. write_context → init → get_team_name full session-scoped cycle
66. Session-scoped path uses the resolved project dir's basename as slug

pact_session.py path:
67. _context_file_path returns session-scoped path when both args provided
68. _context_file_path returns None when args missing

init()-before-reader ordering guard:
69. (parametrized) Every hook that calls a pact_context reader calls init() first
70. session_end.py: init() before get_project_slug() (indirect get_project_dir() call)

Library module init() contract:
71. task_utils.get_task_list() works when init() was called by a prior hook
72. get_session_id() serves import-only library modules when init() was called by a prior hook
"""

import json
import os
import subprocess
from pathlib import Path

import pytest

from fixtures.tracked_files import tracked_files as _tracked_files
from helpers import CHILD_PYTHON


def _tracked_python_files(directory: Path) -> list[Path]:
    repo_root = directory.parent.parent
    relative = directory.relative_to(repo_root).as_posix()
    return sorted(path for path in _tracked_files(repo_root, relative)
                  if path.suffix == ".py")


def _hooks_dir() -> Path:
    return Path(__file__).parent.parent / "hooks"


def _skills_dir() -> Path:
    return Path(__file__).parent.parent / "skills"


class TestGetPactContext:
    """Tests for get_pact_context() — read and cache context file."""

    def test_returns_all_fields(self, pact_context):
        """Should return all fields from a valid context file."""
        from shared.pact_context import get_pact_context

        pact_context(
            team_name="pact-abc12345",
            session_id="abc12345-0000-1111-2222-333344445555",
            project_dir="/Users/example/project",
        )

        result = get_pact_context()

        assert result["team_name"] == "pact-abc12345"
        assert result["session_id"] == "abc12345-0000-1111-2222-333344445555"
        assert result["project_dir"] == "/Users/example/project"
        assert result["started_at"] == "2026-01-01T00:00:00Z"

    def test_returns_empty_strings_when_file_missing(self, monkeypatch, tmp_path, capsys):
        """Should return empty strings for all keys when context file is
        missing, and print nothing: a session with no PACT context has none."""
        import shared.pact_context as ctx_module

        monkeypatch.setattr(ctx_module, "_context_path", tmp_path / "nonexistent.json")
        monkeypatch.setattr(ctx_module, "_cache", None)

        result = ctx_module.get_pact_context()

        assert result["team_name"] == ""
        assert result["session_id"] == ""
        assert result["project_dir"] == ""
        assert result["started_at"] == ""
        assert capsys.readouterr().err == ""

    def test_returns_empty_strings_on_invalid_json(self, monkeypatch, tmp_path):
        """Should return empty strings when context file contains invalid JSON."""
        import shared.pact_context as ctx_module

        bad_file = tmp_path / "bad-context.json"
        bad_file.write_text("{not valid json!!!", encoding="utf-8")
        monkeypatch.setattr(ctx_module, "_context_path", bad_file)
        monkeypatch.setattr(ctx_module, "_cache", None)

        result = ctx_module.get_pact_context()

        assert result["team_name"] == ""
        assert result["session_id"] == ""

    def test_caches_result(self, pact_context, monkeypatch):
        """Should cache the result after first read (module-level _cache)."""
        import shared.pact_context as ctx_module

        ctx_file = pact_context(team_name="cached-team")

        # First call populates cache
        result1 = ctx_module.get_pact_context()
        assert result1["team_name"] == "cached-team"

        # Modify the file — should NOT affect cached result
        ctx_file.write_text(json.dumps({
            "team_name": "modified-team",
            "session_id": "",
            "project_dir": "",
            "started_at": "",
        }), encoding="utf-8")

        result2 = ctx_module.get_pact_context()
        assert result2["team_name"] == "cached-team"  # Still cached

    def test_handles_missing_keys(self, monkeypatch, tmp_path):
        """Should return empty strings for missing keys in the context file."""
        import shared.pact_context as ctx_module

        partial_file = tmp_path / "partial-context.json"
        partial_file.write_text(json.dumps({"team_name": "only-this"}), encoding="utf-8")
        monkeypatch.setattr(ctx_module, "_context_path", partial_file)
        monkeypatch.setattr(ctx_module, "_cache", None)

        result = ctx_module.get_pact_context()

        assert result["team_name"] == "only-this"
        assert result["session_id"] == ""
        assert result["project_dir"] == ""
        assert result["started_at"] == ""


class TestGetTeamName:
    """Tests for get_team_name() — convenience accessor."""

    def test_returns_lowercased_team_name(self, pact_context):
        """Should return team_name from context, lowercased."""
        from shared.pact_context import get_team_name

        pact_context(team_name="PACT-ABC12345")

        result = get_team_name()

        assert result == "pact-abc12345"

    def test_returns_empty_on_missing_file(self, monkeypatch, tmp_path):
        """Should return empty string when context file is missing."""
        import shared.pact_context as ctx_module

        monkeypatch.setattr(ctx_module, "_context_path", tmp_path / "missing.json")
        monkeypatch.setattr(ctx_module, "_cache", None)

        result = ctx_module.get_team_name()

        assert result == ""


class TestGetSessionId:
    """Tests for get_session_id() — convenience accessor."""

    def test_returns_session_id(self, pact_context):
        """Should return session_id from context file."""
        from shared.pact_context import get_session_id

        pact_context(session_id="test-session-xyz")

        assert get_session_id() == "test-session-xyz"

    def test_returns_empty_on_missing_file(self, monkeypatch, tmp_path):
        """Should return empty string when context file is missing."""
        import shared.pact_context as ctx_module

        monkeypatch.setattr(ctx_module, "_context_path", tmp_path / "missing.json")
        monkeypatch.setattr(ctx_module, "_cache", None)

        assert ctx_module.get_session_id() == ""


class TestGetProjectDir:
    """Tests for get_project_dir() — convenience accessor."""

    def test_returns_project_dir(self, pact_context):
        """Should return project_dir from context file."""
        from shared.pact_context import get_project_dir

        pact_context(project_dir="/Users/example/my-project")

        assert get_project_dir() == "/Users/example/my-project"


class TestGetPluginRoot:
    """Tests for get_plugin_root() — convenience accessor for installed plugin path."""

    def test_returns_plugin_root_from_context(self, pact_context):
        """Should return plugin_root when set in context file."""
        from shared.pact_context import get_plugin_root

        pact_context(plugin_root="/Users/me/.claude/plugins/cache/PACT/3.17.0")

        assert get_plugin_root() == "/Users/me/.claude/plugins/cache/PACT/3.17.0"

    def test_returns_empty_when_plugin_root_missing(self, pact_context):
        """Should return empty string when plugin_root is not in context."""
        from shared.pact_context import get_plugin_root

        pact_context()  # plugin_root defaults to ""

        assert get_plugin_root() == ""


class TestGetPluginRootEnvFallback:
    """Fallback matrix for get_plugin_root()'s CLAUDE_PLUGIN_ROOT env
    fallback. File value wins when non-empty; env covers file-missing AND
    field-empty; both absent → "". The autouse conftest scrub pops
    CLAUDE_PLUGIN_ROOT before every test, so the env var is only present
    when a test sets it explicitly.
    """

    def test_file_value_wins_over_env(self, pact_context, monkeypatch):
        """A non-empty context-file plugin_root beats a differing env value."""
        from shared.pact_context import get_plugin_root

        pact_context(plugin_root="/from/context/file")
        monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", "/from/env/var")

        assert get_plugin_root() == "/from/context/file"

    def test_env_fallback_when_file_missing(self, monkeypatch, tmp_path):
        """File missing entirely → env value is returned."""
        import shared.pact_context as ctx_module

        monkeypatch.setattr(ctx_module, "_context_path", tmp_path / "missing.json")
        monkeypatch.setattr(ctx_module, "_cache", None)
        monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", "/from/env/var")

        assert ctx_module.get_plugin_root() == "/from/env/var"

    def test_env_fallback_when_field_empty(self, pact_context, monkeypatch):
        """File present but plugin_root empty → env value is returned."""
        from shared.pact_context import get_plugin_root

        pact_context()  # plugin_root defaults to ""
        monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", "/from/env/var")

        assert get_plugin_root() == "/from/env/var"

    def test_empty_when_both_absent(self, monkeypatch, tmp_path):
        """File missing and env unset (conftest scrub guarantees) → ''."""
        import shared.pact_context as ctx_module

        monkeypatch.setattr(ctx_module, "_context_path", tmp_path / "missing.json")
        monkeypatch.setattr(ctx_module, "_cache", None)

        assert ctx_module.get_plugin_root() == ""

    def test_conftest_scrub_pops_ambient_env(self):
        """The autouse scrub guarantees CLAUDE_PLUGIN_ROOT is absent at test
        start — this is the isolation contract the empty-plugin_root pins
        (here and in test_bootstrap_gate.py) rely on under the fallback."""
        assert "CLAUDE_PLUGIN_ROOT" not in os.environ


class TestGetSessionDir:
    """Tests for get_session_dir() — session-scoped directory path."""

    def test_returns_session_dir_path(self, pact_context):
        """Should construct ~/.claude/pact-sessions/{slug}/{session_id}/ path."""
        from shared.pact_context import get_session_dir

        pact_context(
            session_id="abc-123-def",
            project_dir="/Users/example/my-project",
        )

        result = get_session_dir()
        assert result.endswith("pact-sessions/my-project/abc-123-def")
        assert ".claude" in result

    def test_returns_empty_when_no_session_id(self, pact_context):
        """Should return '' when session_id is unavailable."""
        from shared.pact_context import get_session_dir

        pact_context(session_id="", project_dir="/Users/example/my-project")

        assert get_session_dir() == ""

    def test_returns_empty_when_no_project_dir(self, pact_context):
        """Should return '' when project_dir is unavailable."""
        from shared.pact_context import get_session_dir

        pact_context(session_id="abc-123", project_dir="")

        assert get_session_dir() == ""

    def test_returns_empty_when_both_missing(self, pact_context):
        """Should return '' when both session_id and project_dir are missing."""
        from shared.pact_context import get_session_dir

        pact_context(session_id="", project_dir="")

        assert get_session_dir() == ""


class TestProjectSlug:
    """The session slug is the RESOLVED project directory's basename.

    One helper, project_slug(), feeds every session-path derivation, so a
    project launched through a symlinked directory names the same slug the
    pact-memory project id and the backlog key already use: the target's
    basename, never the link's.
    """

    @staticmethod
    def _linked_project(tmp_path):
        real = tmp_path / "real-project"
        real.mkdir()
        link = tmp_path / "link-name"
        link.symlink_to(real, target_is_directory=True)
        return real, link

    def test_symlinked_dir_yields_target_basename(self, tmp_path):
        from shared.pact_context import project_slug

        _real, link = self._linked_project(tmp_path)
        assert project_slug(str(link)) == "real-project"

    def test_plain_dir_keeps_own_basename(self, tmp_path):
        from shared.pact_context import project_slug

        plain = tmp_path / "plain-project"
        plain.mkdir()
        assert project_slug(str(plain)) == "plain-project"

    def test_empty_input_is_empty_not_cwd(self):
        """Path('').resolve() is the CWD; the slug of nothing is nothing."""
        from shared.pact_context import project_slug

        assert project_slug("") == ""

    def test_unresolvable_path_keeps_unresolved_basename(self, monkeypatch):
        from shared.pact_context import project_slug

        def _raise(self, *args, **kwargs):
            raise OSError("resolve refused")

        monkeypatch.setattr(Path, "resolve", _raise)
        assert project_slug("/nowhere/link-name") == "link-name"

    def test_get_session_dir_uses_target_basename(self, pact_context, tmp_path):
        from shared.pact_context import get_session_dir

        _real, link = self._linked_project(tmp_path)
        pact_context(session_id="sid-1", project_dir=str(link))

        result = get_session_dir()
        assert result.endswith("pact-sessions/real-project/sid-1")
        assert "/link-name/" not in result

    def test_reconstruct_session_dir_uses_target_basename(self, tmp_path):
        from shared.pact_context import reconstruct_session_dir

        _real, link = self._linked_project(tmp_path)
        result = reconstruct_session_dir(str(link), "sid-2")
        assert result.endswith("pact-sessions/real-project/sid-2")
        assert "/link-name/" not in result

    def test_resolve_compact_summary_path_uses_target_basename(
        self, tmp_path, monkeypatch
    ):
        from shared.pact_context import resolve_compact_summary_path

        _real, link = self._linked_project(tmp_path)
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(link))
        result = str(resolve_compact_summary_path({"session_id": "sid-3"}))
        assert "pact-sessions/real-project/sid-3/" in result
        assert "/link-name/" not in result

    def test_init_uses_target_basename(self, tmp_path, monkeypatch):
        import shared.pact_context as ctx_module

        _real, link = self._linked_project(tmp_path)
        monkeypatch.setattr(ctx_module, "_context_path", None)
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(link))
        ctx_module.init({"session_id": "sid-4"})
        result = str(ctx_module._context_path)
        assert "pact-sessions/real-project/sid-4/" in result
        assert "/link-name/" not in result

    def test_build_context_cache_uses_target_basename(self, tmp_path, monkeypatch):
        import shared.pact_context as ctx_module

        _real, link = self._linked_project(tmp_path)
        monkeypatch.setattr(ctx_module, "_context_path", None)
        target, _context = ctx_module.build_context_cache(
            "session-abcd1234", "sid-5", str(link)
        )
        assert "pact-sessions/real-project/sid-5/" in str(target)
        assert "/link-name/" not in str(target)


class TestInit:
    """Tests for init() — session-scoped path initialization."""

    def test_init_idempotency(self, monkeypatch, tmp_path):
        """Second init() call should be a no-op — _context_path keeps first value."""
        import shared.pact_context as ctx_module

        # Reset _context_path so init() actually runs
        monkeypatch.setattr(ctx_module, "_context_path", None)
        monkeypatch.setattr(ctx_module, "_cache", None)
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", "/project/a")

        ctx_module.init({"session_id": "aaa"})
        first_path = ctx_module._context_path

        # Second call with different data — should be ignored
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", "/project/b")
        ctx_module.init({"session_id": "bbb"})
        second_path = ctx_module._context_path

        assert first_path == second_path
        assert "aaa" in str(first_path)
        assert "bbb" not in str(second_path)

    def test_init_missing_session_id_leaves_path_none(self, monkeypatch):
        """init() with no session_id should leave _context_path as None.

        When session_id or project_dir is unavailable, init() does NOT set
        _context_path. Readers return _EMPTY_CONTEXT without file I/O when
        _context_path is None.
        """
        import shared.pact_context as ctx_module

        monkeypatch.setattr(ctx_module, "_context_path", None)
        monkeypatch.setattr(ctx_module, "_cache", None)
        monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)

        ctx_module.init({})  # No session_id key

        assert ctx_module._context_path is None

    def test_init_session_id_without_project_dir_leaves_path_none(self, monkeypatch):
        """init() with session_id but no CLAUDE_PROJECT_DIR should leave _context_path as None."""
        import shared.pact_context as ctx_module

        monkeypatch.setattr(ctx_module, "_context_path", None)
        monkeypatch.setattr(ctx_module, "_cache", None)
        monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)

        ctx_module.init({"session_id": "has-session-but-no-project"})

        assert ctx_module._context_path is None


class TestResolveAgentName:
    """Tests for resolve_agent_name() — agent identity resolution chain."""

    def test_returns_agent_name_when_present(self):
        """Step 1: Should return agent_name directly from input_data."""
        from shared.pact_context import resolve_agent_name

        result = resolve_agent_name({"agent_name": "backend-coder"})

        assert result == "backend-coder"

    def test_resolve_agent_name_at_split(self):
        """Step 2: Should split agent_id on @ and return the name part."""
        from shared.pact_context import resolve_agent_name

        result = resolve_agent_name({"agent_id": "backend-coder@pact-team"})

        assert result == "backend-coder"

    @pytest.mark.parametrize("agent_id, expected", [
        ("@team", ""),                   # @ at start → empty name part
        ("name@team@extra", "name"),     # multiple @ → takes before first @
        ("plain-id", None),              # no @ → falls through to step 3/4/5
    ])
    def test_resolve_agent_name_at_split_edge_cases(self, agent_id, expected):
        """Step 2 edge cases: @ at start, multiple @, no @ (falls through)."""
        from shared.pact_context import resolve_agent_name

        if expected is not None:
            # Cases where @ split produces a result (even empty string)
            result = resolve_agent_name({"agent_id": agent_id})
            assert result == expected
        else:
            # "plain-id" has no @ → skips step 2, no team config → no agent_type
            # → returns "" from step 5
            result = resolve_agent_name({"agent_id": agent_id})
            assert result == ""

    def test_resolves_agent_id_via_team_config(self, tmp_path):
        """Step 3: Should look up agent_id in team config members."""
        from shared.pact_context import resolve_agent_name

        # Create team config with members
        team_dir = tmp_path / "pact-test1234"
        team_dir.mkdir(parents=True, exist_ok=True)
        config = {
            "members": [
                {"id": "agent-uuid-123", "name": "backend-coder"},
                {"id": "agent-uuid-456", "name": "test-engineer"},
            ]
        }
        (team_dir / "config.json").write_text(json.dumps(config), encoding="utf-8")

        result = resolve_agent_name(
            {"agent_id": "agent-uuid-123"},
            team_name="pact-test1234",
            teams_dir=str(tmp_path),
        )

        assert result == "backend-coder"

    def test_falls_back_to_agent_type(self):
        """Step 4: Should strip pact- prefix from agent_type."""
        from shared.pact_context import resolve_agent_name

        result = resolve_agent_name({"agent_type": "pact-backend-coder"})

        assert result == "backend-coder"

    def test_returns_empty_for_no_identity(self):
        """Step 5: Should return empty string when no identity info available."""
        from shared.pact_context import resolve_agent_name

        result = resolve_agent_name({})

        assert result == ""

    def test_falls_back_to_type_when_config_missing(self, tmp_path):
        """Should fall back to agent_type when team config file is missing."""
        from shared.pact_context import resolve_agent_name

        result = resolve_agent_name(
            {"agent_id": "agent-uuid-123", "agent_type": "pact-test-engineer"},
            team_name="nonexistent-team",
            teams_dir=str(tmp_path),
        )

        assert result == "test-engineer"

    def test_falls_back_to_type_when_id_not_in_members(self, tmp_path):
        """Should fall back to agent_type when agent_id is not found in members."""
        from shared.pact_context import resolve_agent_name

        team_dir = tmp_path / "pact-test1234"
        team_dir.mkdir(parents=True, exist_ok=True)
        config = {"members": [{"id": "other-uuid", "name": "other-agent"}]}
        (team_dir / "config.json").write_text(json.dumps(config), encoding="utf-8")

        result = resolve_agent_name(
            {"agent_id": "not-found-uuid", "agent_type": "pact-frontend-coder"},
            team_name="pact-test1234",
            teams_dir=str(tmp_path),
        )

        assert result == "frontend-coder"

    def test_agent_type_without_pact_prefix(self):
        """Should return agent_type as-is when it doesn't start with pact- or
        PACT:pact-."""
        from shared.pact_context import resolve_agent_name

        result = resolve_agent_name({"agent_type": "custom-agent"})

        assert result == "custom-agent"

    @pytest.mark.parametrize("agent_type, expected", [
        ("PACT:pact-backend-coder", "backend-coder"),
        ("PACT:pact-secretary", "secretary"),
        ("PACT:pact-", ""),
        ("pact-backend-coder", "backend-coder"),
        ("pact-PACT:pact-x", "PACT:pact-x"),
        ("PACT:secretary", "PACT:secretary"),
        ("PACT:", "PACT:"),
        ("PACT:PACT:pact-x", "PACT:PACT:pact-x"),
        ("pact:pact-x", "pact:pact-x"),
        ("OTHER:pact-x", "OTHER:pact-x"),
        (" PACT:pact-x", " PACT:pact-x"),
    ], ids=[
        "namespaced",
        "namespaced_secretary",
        "namespaced_empty_name",
        "plain_unchanged",
        "plain_strips_once",
        "namespace_without_pact_prefix_kept",
        "bare_namespace_kept",
        "double_namespace_kept",
        "lowercase_namespace_kept",
        "other_namespace_kept",
        "leading_space_kept",
    ])
    def test_agent_type_plugin_namespace(self, agent_type, expected):
        """Step 4 removes one leading "PACT:" only when "pact-" follows it.

        The first three ids are the only inputs the namespace handling
        changes; every other value resolves exactly as the plain
        "pact-" strip resolved it.
        """
        from shared.pact_context import resolve_agent_name

        result = resolve_agent_name({"agent_type": agent_type})

        assert result == expected

    def test_handles_non_list_members(self, tmp_path):
        """Should handle non-list members array gracefully."""
        from shared.pact_context import resolve_agent_name

        team_dir = tmp_path / "pact-test1234"
        team_dir.mkdir(parents=True, exist_ok=True)
        config = {"members": "not-a-list"}
        (team_dir / "config.json").write_text(json.dumps(config), encoding="utf-8")

        result = resolve_agent_name(
            {"agent_id": "some-uuid", "agent_type": "pact-backend-coder"},
            team_name="pact-test1234",
            teams_dir=str(tmp_path),
        )

        assert result == "backend-coder"


class TestWriteContext:
    """Tests for write_context() — atomic context file writer."""

    def test_creates_context_file_with_correct_content(self, monkeypatch, tmp_path):
        """Should create context file with all required fields."""
        import shared.pact_context as ctx_module

        ctx_file = tmp_path / "pact-session-context.json"
        monkeypatch.setattr(ctx_module, "_context_path", ctx_file)

        ctx_module.write_context(
            team_name="pact-abc12345",
            session_id="abc12345-0000-1111-2222-333344445555",
            project_dir="/Users/example/project",
        )

        assert ctx_file.exists()
        data = json.loads(ctx_file.read_text(encoding="utf-8"))
        assert data["team_name"] == "pact-abc12345"
        assert data["session_id"] == "abc12345-0000-1111-2222-333344445555"
        assert data["project_dir"] == "/Users/example/project"
        assert "started_at" in data  # ISO timestamp, not empty

    def test_writes_plugin_root_when_provided(self, monkeypatch, tmp_path):
        """Should include plugin_root in context file when passed."""
        import shared.pact_context as ctx_module

        ctx_file = tmp_path / "pact-session-context.json"
        monkeypatch.setattr(ctx_module, "_context_path", ctx_file)
        monkeypatch.setattr(ctx_module, "_cache", None)

        ctx_module.write_context(
            team_name="pact-pr1",
            session_id="pr1-session",
            project_dir="/test/proj",
            plugin_root="/Users/me/.claude/plugins/cache/PACT/3.17.0",
        )

        data = json.loads(ctx_file.read_text(encoding="utf-8"))
        assert data["plugin_root"] == "/Users/me/.claude/plugins/cache/PACT/3.17.0"

    def test_plugin_root_defaults_to_empty(self, monkeypatch, tmp_path):
        """Should write empty plugin_root when not provided."""
        import shared.pact_context as ctx_module

        ctx_file = tmp_path / "pact-session-context.json"
        monkeypatch.setattr(ctx_module, "_context_path", ctx_file)
        monkeypatch.setattr(ctx_module, "_cache", None)

        ctx_module.write_context(
            team_name="pact-pr2",
            session_id="pr2-session",
            project_dir="/test/proj",
        )

        data = json.loads(ctx_file.read_text(encoding="utf-8"))
        assert data["plugin_root"] == ""

    def test_sets_file_permissions_0600(self, monkeypatch, tmp_path):
        """Should set file permissions to 0o600 (user-only read/write)."""
        import shared.pact_context as ctx_module

        ctx_file = tmp_path / "pact-session-context.json"
        monkeypatch.setattr(ctx_module, "_context_path", ctx_file)

        ctx_module.write_context(
            team_name="test-team",
            session_id="test-session",
            project_dir="/test",
        )

        file_mode = oct(ctx_file.stat().st_mode & 0o777)
        assert file_mode == "0o600"

    def test_creates_parent_directory(self, monkeypatch, tmp_path):
        """Should create parent directory if it doesn't exist."""
        import shared.pact_context as ctx_module

        ctx_file = tmp_path / "new-dir" / "pact-session-context.json"
        monkeypatch.setattr(ctx_module, "_context_path", ctx_file)

        ctx_module.write_context(
            team_name="test-team",
            session_id="test-session",
            project_dir="/test",
        )

        assert ctx_file.exists()

    def test_overwrites_existing_file(self, monkeypatch, tmp_path):
        """Should overwrite an existing context file."""
        import shared.pact_context as ctx_module

        ctx_file = tmp_path / "pact-session-context.json"
        ctx_file.write_text(json.dumps({"team_name": "old-team"}), encoding="utf-8")
        monkeypatch.setattr(ctx_module, "_context_path", ctx_file)

        ctx_module.write_context(
            team_name="new-team",
            session_id="new-session",
            project_dir="/new",
        )

        data = json.loads(ctx_file.read_text(encoding="utf-8"))
        assert data["team_name"] == "new-team"

    def test_skip_write_when_all_args_empty(self, monkeypatch, capsys):
        """Should skip writing and log warning when session_id and project_dir are empty."""
        import shared.pact_context as ctx_module

        # Reset _context_path so the empty-args branch is reached
        monkeypatch.setattr(ctx_module, "_context_path", None)
        monkeypatch.setattr(ctx_module, "_cache", None)

        ctx_module.write_context(
            team_name="",
            session_id="",
            project_dir="",
        )

        # No file should be written — _context_path should stay None
        assert ctx_module._context_path is None

        # Warning logged to stderr
        captured = capsys.readouterr()
        assert "skipping write" in captured.err

    def test_handles_write_error_gracefully(self, monkeypatch, tmp_path, capsys):
        """Should log to stderr and not raise on write errors."""
        import shared.pact_context as ctx_module

        # Point to a path whose parent is a regular FILE, so the directory
        # create raises a real OSError. A chmod-000 parent would not fail when
        # the suite runs as root; a file in the directory's place does.
        ctx_file = tmp_path / "readonly" / "pact-session-context.json"
        (tmp_path / "readonly").write_text("not a directory", encoding="utf-8")
        monkeypatch.setattr(ctx_module, "_context_path", ctx_file)

        # Should not raise
        ctx_module.write_context(
            team_name="test-team",
            session_id="test-session",
            project_dir="/test",
        )

        # Should have logged to stderr
        captured = capsys.readouterr()
        assert "could not write context file" in captured.err

    def test_no_temp_files_left_on_success(self, monkeypatch, tmp_path):
        """Should not leave temp files after successful write."""
        import shared.pact_context as ctx_module

        # REBIND (§11.3.1 class (c)): the census below counts this test's own
        # world; the suite-wide redirect seeds tmp_path/CLAUDE.md (legacy
        # slot) at the parent, so the world moves one level down.
        world = tmp_path / "ctx-write-world"
        world.mkdir()
        ctx_file = world / "pact-session-context.json"
        monkeypatch.setattr(ctx_module, "_context_path", ctx_file)

        ctx_module.write_context(
            team_name="test-team",
            session_id="test-session",
            project_dir="/test",
        )

        # Only the context file should exist, no .tmp files
        files = list(world.iterdir())
        assert len(files) == 1
        assert files[0].name == "pact-session-context.json"


# =============================================================================
# Extended Coverage — Edge Cases and Integration (Test Engineer)
# =============================================================================


class TestGetPactContextEdgeCases:
    """Additional edge case tests for get_pact_context()."""

    def test_returns_empty_on_read_protected_file(self, monkeypatch, tmp_path, capsys):
        """Should return empty strings when the context file cannot be read.

        The file is a DIRECTORY, not a chmod-000 file: the read raises a real
        OSError that is not FileNotFoundError, which is the branch that logs,
        and unlike mode bits it also fails when the suite runs as root.
        """
        import shared.pact_context as ctx_module

        ctx_file = tmp_path / "pact-session-context.json"
        ctx_file.mkdir()
        monkeypatch.setattr(ctx_module, "_context_path", ctx_file)
        monkeypatch.setattr(ctx_module, "_cache", None)

        result = ctx_module.get_pact_context()

        assert result["team_name"] == ""
        assert result["session_id"] == ""
        captured = capsys.readouterr()
        assert "could not read context file" in captured.err

    def test_returns_empty_on_non_dict_json(self, monkeypatch, tmp_path):
        """Should return empty strings when JSON is a list or other non-dict type."""
        import shared.pact_context as ctx_module

        ctx_file = tmp_path / "pact-session-context.json"
        ctx_file.write_text("[1, 2, 3]", encoding="utf-8")
        monkeypatch.setattr(ctx_module, "_context_path", ctx_file)
        monkeypatch.setattr(ctx_module, "_cache", None)

        result = ctx_module.get_pact_context()

        assert result["team_name"] == ""
        assert result["session_id"] == ""

    def test_coerces_non_string_values(self, monkeypatch, tmp_path):
        """Should coerce non-string values (int, bool, None) to strings."""
        import shared.pact_context as ctx_module

        ctx_file = tmp_path / "pact-session-context.json"
        ctx_file.write_text(json.dumps({
            "team_name": 12345,
            "session_id": True,
            "project_dir": None,
            "started_at": 99.9,
        }), encoding="utf-8")
        monkeypatch.setattr(ctx_module, "_context_path", ctx_file)
        monkeypatch.setattr(ctx_module, "_cache", None)

        result = ctx_module.get_pact_context()

        assert result["team_name"] == "12345"
        assert result["session_id"] == "True"
        assert result["project_dir"] == "None"
        assert result["started_at"] == "99.9"

    def test_caches_error_result(self, monkeypatch, tmp_path):
        """Should cache the error result so repeated calls don't re-read the file."""
        import shared.pact_context as ctx_module

        monkeypatch.setattr(ctx_module, "_context_path", tmp_path / "missing.json")
        monkeypatch.setattr(ctx_module, "_cache", None)

        result1 = ctx_module.get_pact_context()
        assert result1["team_name"] == ""

        # Now create the file — cache should prevent re-read
        (tmp_path / "missing.json").write_text(
            json.dumps({"team_name": "late-arrival"}), encoding="utf-8"
        )

        result2 = ctx_module.get_pact_context()
        assert result2["team_name"] == ""  # Still cached empty

    def test_returns_empty_for_empty_json_object(self, monkeypatch, tmp_path):
        """Should return empty strings for all keys when JSON is {}."""
        import shared.pact_context as ctx_module

        ctx_file = tmp_path / "pact-session-context.json"
        ctx_file.write_text("{}", encoding="utf-8")
        monkeypatch.setattr(ctx_module, "_context_path", ctx_file)
        monkeypatch.setattr(ctx_module, "_cache", None)

        result = ctx_module.get_pact_context()

        assert result["team_name"] == ""
        assert result["session_id"] == ""
        assert result["project_dir"] == ""
        assert result["started_at"] == ""


class TestGetTeamNameEdgeCases:
    """Additional edge case tests for get_team_name()."""

    def test_only_team_name_is_lowercased(self, pact_context):
        """get_team_name() lowercases, but get_session_id() preserves case."""
        import shared.pact_context as ctx_module

        pact_context(
            team_name="PACT-UPPER",
            session_id="SESSION-UPPER",
            project_dir="/UPPER/PATH",
        )

        assert ctx_module.get_team_name() == "pact-upper"
        assert ctx_module.get_session_id() == "SESSION-UPPER"
        assert ctx_module.get_project_dir() == "/UPPER/PATH"


class TestResolveAgentNameEdgeCases:
    """Additional edge case tests for resolve_agent_name()."""

    def test_skips_empty_string_agent_name(self):
        """Should skip agent_name if it's an empty string (falsy)."""
        from shared.pact_context import resolve_agent_name

        result = resolve_agent_name({
            "agent_name": "",
            "agent_type": "pact-backend-coder",
        })

        # Empty string is falsy → falls through to agent_type
        assert result == "backend-coder"

    def test_agent_id_without_team_name_or_type(self, monkeypatch, tmp_path):
        """Should return empty string when agent_id present but no team and no agent_type."""
        import shared.pact_context as ctx_module

        # Ensure get_team_name() returns empty (no context file)
        monkeypatch.setattr(ctx_module, "_context_path", tmp_path / "missing.json")
        monkeypatch.setattr(ctx_module, "_cache", None)

        result = ctx_module.resolve_agent_name(
            {"agent_id": "some-uuid"},
            # No team_name override, no agent_type fallback
        )

        assert result == ""

    def test_handles_corrupt_team_config_json(self, tmp_path):
        """Should fall through gracefully when team config is corrupt JSON."""
        from shared.pact_context import resolve_agent_name

        team_dir = tmp_path / "pact-test1234"
        team_dir.mkdir(parents=True, exist_ok=True)
        (team_dir / "config.json").write_text("not json!", encoding="utf-8")

        result = resolve_agent_name(
            {"agent_id": "some-uuid", "agent_type": "pact-architect"},
            team_name="pact-test1234",
            teams_dir=str(tmp_path),
        )

        assert result == "architect"

    def test_uses_context_file_team_name_by_default(self, pact_context, tmp_path):
        """Should read team_name from context file when not explicitly provided."""
        from shared.pact_context import resolve_agent_name

        pact_context(team_name="pact-from-context")

        # Create team config at the real home path (using teams_dir override for testing)
        team_dir = tmp_path / "teams" / "pact-from-context"
        team_dir.mkdir(parents=True, exist_ok=True)
        config = {"members": [{"id": "uuid-abc", "name": "my-agent"}]}
        (team_dir / "config.json").write_text(json.dumps(config), encoding="utf-8")

        result = resolve_agent_name(
            {"agent_id": "uuid-abc"},
            # team_name not provided → reads from context file
            teams_dir=str(tmp_path / "teams"),
        )

        assert result == "my-agent"

    def test_prefers_agent_name_over_agent_id(self, tmp_path):
        """Should use agent_name directly, not look up agent_id."""
        from shared.pact_context import resolve_agent_name

        # Create team config — should NOT be consulted
        team_dir = tmp_path / "pact-test"
        team_dir.mkdir(parents=True, exist_ok=True)
        config = {"members": [{"id": "uuid-123", "name": "looked-up-name"}]}
        (team_dir / "config.json").write_text(json.dumps(config), encoding="utf-8")

        result = resolve_agent_name(
            {"agent_name": "direct-name", "agent_id": "uuid-123"},
            team_name="pact-test",
            teams_dir=str(tmp_path),
        )

        assert result == "direct-name"

    def test_agent_id_found_returns_without_checking_type(self, tmp_path):
        """When agent_id resolves successfully, agent_type is not used."""
        from shared.pact_context import resolve_agent_name

        team_dir = tmp_path / "pact-team"
        team_dir.mkdir(parents=True, exist_ok=True)
        config = {"members": [{"id": "uuid-found", "name": "resolved-name"}]}
        (team_dir / "config.json").write_text(json.dumps(config), encoding="utf-8")

        result = resolve_agent_name(
            {
                "agent_id": "uuid-found",
                "agent_type": "pact-should-not-use",
            },
            team_name="pact-team",
            teams_dir=str(tmp_path),
        )

        assert result == "resolved-name"

    def test_member_with_missing_name_returns_empty(self, tmp_path):
        """Should return empty string from lookup when member has no name field."""
        from shared.pact_context import resolve_agent_name

        team_dir = tmp_path / "pact-team"
        team_dir.mkdir(parents=True, exist_ok=True)
        config = {"members": [{"id": "uuid-no-name"}]}  # No "name" key
        (team_dir / "config.json").write_text(json.dumps(config), encoding="utf-8")

        result = resolve_agent_name(
            {"agent_id": "uuid-no-name"},
            team_name="pact-team",
            teams_dir=str(tmp_path),
        )

        # member.get("name", "") → "" → falsy → fall through
        assert result == ""


class TestResolveAgentNameStep35RegistryPrecedence:
    """Step 3.5 regression coverage: resolve_agent_name recovers a tmux
    teammate's friendly name from the self-registration registry by self-looking
    up its OWN session_id, slotted AFTER Steps 1-3 (real agent_name/agent_id) and
    BEFORE Step 4 (the agent_type "pact-" strip fallback).

    resolve_agent_name is high-fanout (file_tracker / merge_guard / etc. all
    label via it), so a regression here = SILENT tmux-labeling degradation across
    every consuming hook — the exact failure class #885 exists to fix. Before
    these tests the wiring had ZERO direct coverage: the only registry consumer
    exercised was session_init's OWN _registry_resolve call (a different code
    path), so neutering Step 3.5 in pact_context left the whole suite green.

    Each test monkeypatches pact_context._registry_resolve (the module-level
    alias the function calls) — no on-disk registry needed.

    Non-vacuity (counter-test-by-revert, documented): neutering Step 3.5
    (e.g. `if False and session_id:`) turns test_resolves_tmux_frame_* and
    test_precedence_over_step4_* RED (they depend on the registry name being
    returned); the Steps-1-3-win and fall-through rows stay green by design.
    """

    def test_step35_not_reached_when_real_agent_id_present(self, monkeypatch):
        """Steps 1-3 win: a real agent_id ("@" form) returns before Step 3.5, so
        the registry is NEVER consulted (a self-asserted registry value must not
        override a harness-supplied agent_id)."""
        import shared.pact_context as pact_context
        from shared.pact_context import resolve_agent_name

        calls = []
        monkeypatch.setattr(
            pact_context, "_registry_resolve",
            lambda sid: calls.append(sid) or "wrongname@pact-forged",
        )
        result = resolve_agent_name(
            {"agent_id": "alice@pact-team", "session_id": "sess-x"}
        )
        assert result == "alice"  # Step 2 wins
        assert calls == [], "registry was consulted despite a real agent_id (Steps 1-3 must short-circuit)"

    def test_step35_resolves_tmux_frame_session_id_only(self, monkeypatch):
        """The tmux-degraded frame (only session_id — no agent_name/agent_id/
        agent_type) resolves via the registry: returns the NAME half of
        name@team."""
        import shared.pact_context as pact_context
        from shared.pact_context import resolve_agent_name

        monkeypatch.setattr(
            pact_context, "_registry_resolve",
            lambda sid: "regname@pact-leadteam" if sid == "sess-x" else None,
        )
        result = resolve_agent_name({"session_id": "sess-x"})
        assert result == "regname"

    def test_step35_precedence_over_step4_agent_type(self, monkeypatch):
        """Step 3.5 takes precedence over Step 4: with BOTH a resolvable
        session_id AND an agent_type present, the registry name wins over the
        agent_type "pact-" strip fallback."""
        import shared.pact_context as pact_context
        from shared.pact_context import resolve_agent_name

        monkeypatch.setattr(
            pact_context, "_registry_resolve", lambda sid: "regname@pact-leadteam"
        )
        result = resolve_agent_name(
            {"session_id": "sess-x", "agent_type": "pact-backend-coder"}
        )
        assert result == "regname"  # NOT "backend-coder"

    def test_step35_miss_falls_through_to_step4_agent_type(self, monkeypatch):
        """On a registry MISS (resolve → None), Step 3.5 falls through to Step 4,
        which strips the "pact-" prefix from agent_type (current behavior)."""
        import shared.pact_context as pact_context
        from shared.pact_context import resolve_agent_name

        monkeypatch.setattr(pact_context, "_registry_resolve", lambda sid: None)
        result = resolve_agent_name(
            {"session_id": "sess-x", "agent_type": "pact-backend-coder"}
        )
        assert result == "backend-coder"

    def test_step35_corrupt_value_without_at_falls_through(self, monkeypatch):
        """Fail-safe: a registry value missing the "@" separator is treated as a
        miss (the `and "@" in resolved` guard), falling through to Step 4 rather
        than returning a bare malformed name."""
        import shared.pact_context as pact_context
        from shared.pact_context import resolve_agent_name

        monkeypatch.setattr(
            pact_context, "_registry_resolve", lambda sid: "no-at-value"
        )
        result = resolve_agent_name(
            {"session_id": "sess-x", "agent_type": "pact-architect"}
        )
        assert result == "architect"


class TestResolveAgentNameStep35NonMockedSeam:
    """NON-MOCKED seam regression for Step 3.5 (mock-hid-the-seam guard).

    The TestResolveAgentNameStep35RegistryPrecedence class above monkeypatches
    pact_context._registry_resolve, so it proves the PRECEDENCE wiring but stubs
    the very seam (real register() write -> real on-disk .teammate-registry.jsonl
    -> real resolve() -> members[]-validation) whose correct resolution IS the
    point. This class drives that seam UNSTUBBED: a real teammate registers via
    register() to a real registry file under a temp home, and resolve_agent_name
    recovers the friendly name with NO mock of the registry read.

    This is the #962-relevant regression: register()'s new in-process self-guard
    sits on the WRITE side of this seam. A tmux-frame teammate (sid !=
    leadSessionId) must still register AND be recoverable here; an in-process
    frame (sid == leadSessionId) must NOT pollute the registry, so Step 3.5 falls
    through cleanly. If the guard ever over-suppressed (false-in-process on a real
    tmux sid), THIS test goes red where the mocked tests stay green.
    """

    @staticmethod
    def _home(monkeypatch, tmp_path):
        """Point Path.home() at tmp_path so both register()'s write and
        resolve()'s read (via _config_root) land in the same isolated tree."""
        from pathlib import Path
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
        monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)

    @staticmethod
    def _write_team_config(tmp_path, team, members, lead_session_id):
        team_dir = tmp_path / ".claude" / "teams" / team
        team_dir.mkdir(parents=True, exist_ok=True)
        (team_dir / "config.json").write_text(
            json.dumps({
                "members": [{"name": m} for m in members],
                "leadSessionId": lead_session_id,
            }),
            encoding="utf-8",
        )

    def test_tmux_frame_recovered_through_real_registry(self, monkeypatch, tmp_path):
        """End-to-end, UNSTUBBED: a tmux teammate (sid != leadSessionId) registers
        via the real register() -> resolve_agent_name recovers its name from the
        real on-disk registry. Proves the write/read seam resolves for real."""
        from shared.session_registry import register
        from shared.pact_context import resolve_agent_name

        self._home(monkeypatch, tmp_path)
        self._write_team_config(tmp_path, "pact-leadteam", ["regname"],
                                lead_session_id="lead-sid-AAAA")

        # tmux teammate: its own sid differs from the lead's -> guard WRITES.
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "tmux-sid-BBBB")
        register("regname@pact-leadteam")

        # resolve_agent_name Step 3.5 reads the REAL registry (team_name passed
        # explicitly so resolution does not depend on persisted context).
        result = resolve_agent_name(
            {"session_id": "tmux-sid-BBBB"}, team_name="pact-leadteam"
        )
        assert result == "regname", (
            "Step 3.5 must recover the tmux teammate's name from the real registry"
        )

    def test_in_process_frame_not_polluted_so_step35_falls_through(self, monkeypatch, tmp_path):
        """End-to-end, UNSTUBBED: an in-process teammate (sid == leadSessionId)
        is SKIPPED by the guard, so the registry never gets its line; Step 3.5
        finds no entry for that sid and falls through to Step 4 (agent_type
        strip). Confirms the guard's WRITE-side suppression keeps the READ-side
        seam clean rather than returning a colliding/wrong name."""
        from shared.session_registry import register
        from shared.pact_context import resolve_agent_name

        self._home(monkeypatch, tmp_path)
        self._write_team_config(tmp_path, "pact-leadteam", ["regname"],
                                lead_session_id="lead-sid-AAAA")

        # in-process teammate shares the lead's sid -> guard SKIPS the write.
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "lead-sid-AAAA")
        register("regname@pact-leadteam")

        # No registry line for lead-sid-AAAA -> Step 3.5 misses -> Step 4 strips
        # the agent_type. (If the guard had wrongly written, Step 3.5 would have
        # returned "regname" and this would fail.)
        result = resolve_agent_name(
            {"session_id": "lead-sid-AAAA", "agent_type": "pact-architect"},
            team_name="pact-leadteam",
        )
        assert result == "architect", (
            "in-process sid must NOT be in the registry; Step 3.5 falls through to Step 4"
        )


class TestWriteContextEdgeCases:
    """Additional edge case tests for write_context()."""

    def test_started_at_is_valid_iso_timestamp(self, monkeypatch, tmp_path):
        """Should write a valid ISO 8601 timestamp in started_at."""
        import shared.pact_context as ctx_module
        from datetime import datetime

        ctx_file = tmp_path / "pact-session-context.json"
        monkeypatch.setattr(ctx_module, "_context_path", ctx_file)

        ctx_module.write_context(
            team_name="test-team",
            session_id="test-session",
            project_dir="/test",
        )

        data = json.loads(ctx_file.read_text(encoding="utf-8"))
        # Should parse without error as ISO 8601
        parsed = datetime.fromisoformat(data["started_at"])
        assert parsed.year >= 2026

    def test_temp_file_cleaned_up_on_write_failure(self, monkeypatch, tmp_path, capsys):
        """Should not leave temp files after a write failure."""
        import shared.pact_context as ctx_module

        ctx_file = tmp_path / "pact-session-context.json"
        monkeypatch.setattr(ctx_module, "_context_path", ctx_file)

        # Mock os.rename to fail after temp file is created
        original_rename = os.rename

        def failing_rename(src, dst):
            raise OSError("simulated rename failure")

        monkeypatch.setattr(os, "rename", failing_rename)

        ctx_module.write_context(
            team_name="test",
            session_id="test",
            project_dir="/test",
        )

        # No temp files should remain
        tmp_files = [f for f in tmp_path.iterdir() if ".tmp" in f.name or f.name.startswith(".pact-session-context-")]
        assert len(tmp_files) == 0

        captured = capsys.readouterr()
        assert "could not write context file" in captured.err


class TestWriteReadRoundTrip:
    """Integration tests: write_context → get_* accessors."""

    def test_write_then_read_round_trip(self, monkeypatch, tmp_path):
        """write_context() output should be readable by get_pact_context()."""
        import shared.pact_context as ctx_module

        ctx_file = tmp_path / "pact-session-context.json"
        monkeypatch.setattr(ctx_module, "_context_path", ctx_file)
        monkeypatch.setattr(ctx_module, "_cache", None)

        ctx_module.write_context(
            team_name="pact-roundtrip",
            session_id="roundtrip-session-123",
            project_dir="/Users/example/roundtrip",
        )

        result = ctx_module.get_pact_context()

        assert result["team_name"] == "pact-roundtrip"
        assert result["session_id"] == "roundtrip-session-123"
        assert result["project_dir"] == "/Users/example/roundtrip"
        assert result["started_at"] != ""

    def test_write_then_convenience_accessors(self, monkeypatch, tmp_path):
        """write_context() should be accessible via all convenience functions."""
        import shared.pact_context as ctx_module

        ctx_file = tmp_path / "pact-session-context.json"
        monkeypatch.setattr(ctx_module, "_context_path", ctx_file)
        monkeypatch.setattr(ctx_module, "_cache", None)

        ctx_module.write_context(
            team_name="PACT-UpperCase",
            session_id="session-abc",
            project_dir="/my/project",
            plugin_root="/plugins/PACT/3.17.0",
        )

        assert ctx_module.get_team_name() == "pact-uppercase"  # lowercased
        # Must clear cache for each independent accessor test
        monkeypatch.setattr(ctx_module, "_cache", None)
        assert ctx_module.get_session_id() == "session-abc"
        monkeypatch.setattr(ctx_module, "_cache", None)
        assert ctx_module.get_project_dir() == "/my/project"
        monkeypatch.setattr(ctx_module, "_cache", None)
        assert ctx_module.get_plugin_root() == "/plugins/PACT/3.17.0"


class TestCategoryC_MemoryScriptFallback:
    """Tests for shared pact_session module used by Category C skill scripts."""

    def test_pact_session_reads_from_context_file(self, monkeypatch, tmp_path):
        """get_session_id_from_context_file should read session-scoped context file."""
        from scripts.pact_session import get_session_id_from_context_file

        session_id = "init-session-xyz"
        project_dir = "/Users/example/my-project"
        slug = Path(project_dir).name
        ctx_dir = tmp_path / ".claude" / "pact-sessions" / slug / session_id
        ctx_dir.mkdir(parents=True, exist_ok=True)
        ctx_file = ctx_dir / "pact-session-context.json"
        ctx_file.write_text(json.dumps({
            "session_id": session_id,
            "team_name": "test",
        }), encoding="utf-8")
        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        result = get_session_id_from_context_file(
            session_id=session_id,
            project_dir=project_dir,
        )

        assert result == session_id

    def test_pact_session_returns_empty_when_file_missing(self, monkeypatch, tmp_path):
        """get_session_id_from_context_file should return empty string when file missing."""
        from scripts.pact_session import get_session_id_from_context_file

        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        result = get_session_id_from_context_file(
            session_id="nonexistent-session",
            project_dir="/Users/example/project",
        )

        assert result == ""

    def test_pact_session_returns_empty_when_no_args(self):
        """get_session_id_from_context_file should return empty string with no args."""
        from scripts.pact_session import get_session_id_from_context_file

        result = get_session_id_from_context_file()

        assert result == ""

    def test_pact_session_returns_empty_on_invalid_json(self, monkeypatch, tmp_path):
        """get_session_id_from_context_file should return empty string on corrupt JSON."""
        from scripts.pact_session import get_session_id_from_context_file

        session_id = "corrupt-session"
        project_dir = "/Users/example/project"
        slug = Path(project_dir).name
        ctx_dir = tmp_path / ".claude" / "pact-sessions" / slug / session_id
        ctx_dir.mkdir(parents=True, exist_ok=True)
        ctx_file = ctx_dir / "pact-session-context.json"
        ctx_file.write_text("not json", encoding="utf-8")
        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        result = get_session_id_from_context_file(
            session_id=session_id,
            project_dir=project_dir,
        )

        assert result == ""

    def test_memory_api_imports_from_pact_session(self):
        """memory_api should import get_session_id_from_context_file from pact_session."""
        from scripts import memory_api
        from scripts.pact_session import get_session_id_from_context_file

        assert memory_api.get_session_id_from_context_file is get_session_id_from_context_file

    def test_memory_init_imports_from_pact_session(self):
        """memory_init should import get_session_id_from_context_file from pact_session."""
        from scripts import memory_init
        from scripts.pact_session import get_session_id_from_context_file

        assert memory_init.get_session_id_from_context_file is get_session_id_from_context_file

    def test_memory_init_embedding_path_falls_back_to_process_token_without_args(self, monkeypatch, tmp_path):
        """_get_embedding_attempted_path falls back to a PROCESS-UNIQUE token.

        _get_embedding_attempted_path() calls get_session_id_from_context_file()
        with no args. When discovery cannot name the session unambiguously the
        function returns empty string, and the path falls back.

        The fallback is deliberately process-unique rather than a shared
        constant: a shared name is fail-open, because the first process to
        finish a sweep would suppress recovery for every later session on the
        machine. A per-process name is fail-safe - the worst case is a repeated
        sweep.
        """
        from scripts import memory_init

        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        result = memory_init._get_embedding_attempted_path()

        assert memory_init._PROCESS_MARKER_TOKEN in str(result)
        assert str(os.getpid()) in str(result)
        assert "_unknown" not in str(result)

    def test_memory_init_embedding_path_falls_back_when_no_context_file(self, monkeypatch, tmp_path):
        """_get_embedding_attempted_path falls back when no context file resolves."""
        from scripts import memory_init

        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        monkeypatch.delenv("CLAUDE_SESSION_ID", raising=False)

        result = memory_init._get_embedding_attempted_path()

        assert memory_init._PROCESS_MARKER_TOKEN in str(result)
        assert "_unknown" not in str(result)


class TestPathSync:
    """Verify pact_context and pact_session produce identical session-scoped paths."""

    def test_session_scoped_paths_match(self, monkeypatch, tmp_path):
        """pact_context and pact_session should compute the same path for same inputs."""
        from scripts.pact_session import _context_file_path as session_path

        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        session_id = "abc-12345"
        project_dir = "/Users/example/PACT-Plugin"
        slug = Path(project_dir).name

        expected = (
            tmp_path / ".claude" / "pact-sessions"
            / slug / session_id / "pact-session-context.json"
        )

        assert session_path(session_id, project_dir) == expected


class TestWriteContextDirCreation:
    """Verify write_context creates nested parent directories and writes valid content."""

    def test_creates_deeply_nested_parent_and_writes_valid_content(self, monkeypatch, tmp_path):
        """write_context should create multi-level parent dirs and write valid JSON."""
        import shared.pact_context as ctx_module

        ctx_file = tmp_path / "a" / "b" / "c" / "pact-session-context.json"
        monkeypatch.setattr(ctx_module, "_context_path", ctx_file)

        ctx_module.write_context(
            team_name="pact-nested",
            session_id="nested-session",
            project_dir="/nested/project",
        )

        assert ctx_file.exists()
        assert (tmp_path / "a" / "b" / "c").is_dir()
        data = json.loads(ctx_file.read_text(encoding="utf-8"))
        assert data["team_name"] == "pact-nested"
        assert data["session_id"] == "nested-session"
        assert data["project_dir"] == "/nested/project"
        assert data["started_at"] != ""


    def test_creates_parent_dir_with_0o700_mode(self, monkeypatch, tmp_path):
        """write_context must create parent directories with 0o700 permissions."""
        import shared.pact_context as ctx_module

        ctx_file = tmp_path / "new-dir" / "pact-session-context.json"
        monkeypatch.setattr(ctx_module, "_context_path", ctx_file)

        ctx_module.write_context(
            team_name="pact-mode",
            session_id="mode-test",
            project_dir="/mode/project",
        )

        parent = ctx_file.parent
        assert parent.is_dir()
        actual_mode = parent.stat().st_mode & 0o777
        assert actual_mode == 0o700, (
            f"Expected 0o700, got {oct(actual_mode)} for {parent}"
        )


class TestDetectSessionIdPriority:
    """Verify _detect_session_id uses context file only (no env var fallback)."""

    def test_detect_session_id_returns_none_without_context(self, monkeypatch, tmp_path):
        """_detect_session_id should return None when no context available.

        _detect_session_id() calls get_session_id_from_context_file() with
        no args — without both session_id and project_dir, there's no
        session-scoped path to read, so it returns None.
        """
        from scripts.memory_api import PACTMemory

        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        # Even with CLAUDE_SESSION_ID set, _detect_session_id should NOT use it
        monkeypatch.setenv("CLAUDE_SESSION_ID", "env-should-be-ignored")

        result = PACTMemory._detect_session_id()

        assert result is None


class TestConcurrentWriteContext:
    """Verify write_context handles concurrent writes safely."""

    def test_concurrent_writes_produce_valid_json(self, monkeypatch, tmp_path):
        """Multiple threads calling write_context simultaneously should not corrupt the file."""
        import threading
        import shared.pact_context as ctx_module

        ctx_file = tmp_path / "pact-session-context.json"
        monkeypatch.setattr(ctx_module, "_context_path", ctx_file)

        errors = []

        def writer(index):
            try:
                ctx_module.write_context(
                    team_name=f"pact-thread-{index}",
                    session_id=f"session-{index}",
                    project_dir=f"/project-{index}",
                )
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=writer, args=(i,)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errors == [], f"Concurrent writes raised errors: {errors}"

        # File should exist and contain valid JSON
        assert ctx_file.exists()
        data = json.loads(ctx_file.read_text(encoding="utf-8"))
        # Last writer wins — value should be from one of the threads
        assert data["team_name"].startswith("pact-thread-")
        assert data["session_id"].startswith("session-")
        assert data["project_dir"].startswith("/project-")

        # No temp files should remain after all threads complete
        tmp_files = list(tmp_path.glob(".pact-session-context-*.tmp"))
        assert tmp_files == [], f"Leftover temp files: {tmp_files}"


class TestUninitializedAccessors:
    """Verify accessor behavior when init() has not been called."""

    def test_get_pact_context_returns_empty_when_context_path_none(self, monkeypatch):
        """get_pact_context() should return _EMPTY_CONTEXT when _context_path is None."""
        import shared.pact_context as ctx_module

        monkeypatch.setattr(ctx_module, "_context_path", None)
        monkeypatch.setattr(ctx_module, "_cache", None)

        result = ctx_module.get_pact_context()

        assert result == ctx_module._EMPTY_CONTEXT
        assert result["team_name"] == ""
        assert result["session_id"] == ""
        assert result["project_dir"] == ""
        assert result["started_at"] == ""

    def test_write_context_computes_path_when_context_path_none(self, monkeypatch, tmp_path):
        """write_context() should compute session-scoped path from args when _context_path is None."""
        import shared.pact_context as ctx_module

        monkeypatch.setattr(ctx_module, "_context_path", None)
        monkeypatch.setattr(ctx_module, "_cache", None)
        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        ctx_module.write_context(
            team_name="pact-test",
            session_id="sess-123",
            project_dir="/my/project",
        )

        # Path should be: {home}/.claude/pact-sessions/{slug}/{session_id}/pact-session-context.json
        expected_path = (
            tmp_path / ".claude" / "pact-sessions"
            / "project" / "sess-123" / "pact-session-context.json"
        )
        assert expected_path.exists()

        data = json.loads(expected_path.read_text(encoding="utf-8"))
        assert data["team_name"] == "pact-test"
        assert data["session_id"] == "sess-123"
        assert data["project_dir"] == "/my/project"

        # Module state should now point to the computed path
        assert ctx_module._context_path == expected_path


class TestInitOrdering:
    """Verify get_team_name() behavior before and after init()."""

    def test_get_team_name_before_vs_after_init(self, monkeypatch, tmp_path):
        """get_team_name() should return empty before init(); correct value after."""
        import shared.pact_context as ctx_module

        # Reset module state to simulate a fresh hook process
        monkeypatch.setattr(ctx_module, "_context_path", None)
        monkeypatch.setattr(ctx_module, "_cache", None)
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", "/Users/example/my-project")

        # Write context file at the session-scoped path
        session_id = "sess-abc12345"
        slug = "my-project"
        scoped_dir = tmp_path / ".claude" / "pact-sessions" / slug / session_id
        scoped_dir.mkdir(parents=True, exist_ok=True)
        ctx_file = scoped_dir / "pact-session-context.json"
        ctx_file.write_text(json.dumps({
            "team_name": "pact-abc12345",
            "session_id": session_id,
            "project_dir": "/Users/example/my-project",
            "started_at": "2026-01-01T00:00:00Z",
        }), encoding="utf-8")

        # BEFORE init(): _context_path is None → returns _EMPTY_CONTEXT
        result_before = ctx_module.get_team_name()
        assert result_before == ""

        # Clear cache so the next read is fresh
        monkeypatch.setattr(ctx_module, "_cache", None)

        # Call init() with matching session_id → sets _context_path to session-scoped path
        ctx_module.init({"session_id": session_id})

        # AFTER init(): reads from session-scoped path → returns the team_name
        result_after = ctx_module.get_team_name()
        assert result_after == "pact-abc12345"


class TestSessionScopedPathE2E:
    """End-to-end tests for the session-scoped write→init→read cycle."""

    def test_write_init_read_session_scoped_cycle(self, monkeypatch, tmp_path):
        """Full cycle: write_context → init → get_team_name with session-scoped path."""
        import shared.pact_context as ctx_module

        monkeypatch.setattr(ctx_module, "_context_path", None)
        monkeypatch.setattr(ctx_module, "_cache", None)
        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        session_id = "e2e-session-42"
        project_dir = "/Users/example/PACT-Plugin"

        # write_context with _context_path=None computes session-scoped path
        ctx_module.write_context(
            team_name="pact-e2etest",
            session_id=session_id,
            project_dir=project_dir,
        )

        # Verify file exists at expected session-scoped path
        slug = "PACT-Plugin"  # Path(project_dir).name
        expected_path = (
            tmp_path / ".claude" / "pact-sessions"
            / slug / session_id / "pact-session-context.json"
        )
        assert expected_path.exists()

        # Verify _context_path was set by write_context
        assert ctx_module._context_path == expected_path

        # Read back via convenience accessor
        result = ctx_module.get_team_name()
        assert result == "pact-e2etest"

        # Also verify other accessors
        monkeypatch.setattr(ctx_module, "_cache", None)
        assert ctx_module.get_session_id() == session_id
        monkeypatch.setattr(ctx_module, "_cache", None)
        assert ctx_module.get_project_dir() == project_dir

    def test_session_scoped_path_uses_project_dir_name_as_slug(self, monkeypatch, tmp_path):
        """Slug should be the project dir's basename, not the full path."""
        import shared.pact_context as ctx_module

        monkeypatch.setattr(ctx_module, "_context_path", None)
        monkeypatch.setattr(ctx_module, "_cache", None)
        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        # project_dir with nested path — slug should be just the final component
        ctx_module.write_context(
            team_name="pact-slugtest",
            session_id="slug-session",
            project_dir="/deeply/nested/path/MyProject",
        )

        expected_path = (
            tmp_path / ".claude" / "pact-sessions"
            / "MyProject" / "slug-session" / "pact-session-context.json"
        )
        assert expected_path.exists()
        assert ctx_module._context_path == expected_path


class TestPactSessionPath:
    """Tests for pact_session.py _context_file_path() path construction."""

    def test_session_scoped_path_when_both_args_provided(self, monkeypatch, tmp_path):
        """_context_file_path(session_id, project_dir) should return session-scoped path."""
        from scripts.pact_session import _context_file_path

        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        result = _context_file_path(
            session_id="abc-session-123",
            project_dir="/Users/example/PACT-Plugin",
        )

        expected = (
            tmp_path / ".claude" / "pact-sessions"
            / "PACT-Plugin" / "abc-session-123" / "pact-session-context.json"
        )
        assert result == expected

    def test_symlinked_project_dir_uses_target_basename(self, monkeypatch, tmp_path):
        """The skill-script path agrees with the hook slug for a symlinked dir."""
        from scripts.pact_session import _context_file_path

        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        real = tmp_path / "real-project"
        real.mkdir()
        link = tmp_path / "link-name"
        link.symlink_to(real, target_is_directory=True)

        result = str(_context_file_path("sid-6", str(link)))
        assert "pact-sessions/real-project/sid-6/" in result
        assert "/link-name/" not in result

    def test_dotted_project_name_lands_on_the_writers_sanitised_dir(
        self, monkeypatch, tmp_path
    ):
        """The reader must look where build_session_path put the file."""
        from scripts.pact_session import _context_file_path
        from shared.pact_context import _build_session_path, project_slug

        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        result = _context_file_path("sid-7", "/somewhere/my.project")

        assert "/my_project/sid-7/" in str(result)
        assert result == (
            _build_session_path(project_slug("/somewhere/my.project"), "sid-7")
            / "pact-session-context.json"
        )

    def test_disk_discovery_globs_the_sanitised_session_id(self, monkeypatch, tmp_path):
        """An env session id with an unsafe character matches the directory
        the writer named, not a raw pattern that matches nothing."""
        from scripts.pact_session import _resolve_context_on_disk

        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "relocated"))
        context_file = (
            tmp_path / "relocated" / "pact-sessions" / "proj" / "sid_8"
            / "pact-session-context.json"
        )
        context_file.parent.mkdir(parents=True, exist_ok=True)
        context_file.write_text(json.dumps({"session_id": "sid 8"}), encoding="utf-8")

        assert _resolve_context_on_disk("sid 8") == "sid 8"

    def test_returns_none_when_args_missing(self, monkeypatch, tmp_path):
        """_context_file_path with missing args should return None."""
        from scripts.pact_session import _context_file_path

        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        assert _context_file_path("", "") is None
        assert _context_file_path("session-id", "") is None
        assert _context_file_path("", "/project/dir") is None


class TestMigrationCompleteness:
    """Verify no hook or skill runtime code references the replaced env vars.

    Uses AST-based scanning to find os.environ.get() / os.getenv() /
    os.environ[] calls with phantom env var names as the first argument.
    This is more reliable than string matching because it ignores comments,
    docstrings, and string literals that aren't used as env var lookups.
    """

    # Phantom env var names that should not appear in any runtime env lookup
    PHANTOM_ENV_VARS = [
        "CLAUDE_CODE_TEAM_NAME",
        "CLAUDE_CODE_AGENT_NAME",
        "CLAUDE_SESSION_ID",
    ]

    @staticmethod
    def _find_env_var_references(source: str, env_var: str) -> list[int]:
        """Find line numbers where os.environ.get/os.getenv/os.environ[] appears.

        Scans AST for:
        - os.environ.get("ENV_VAR", ...) — Call node with Attribute func
        - os.getenv("ENV_VAR", ...) — Call node with Attribute func
        - os.environ["ENV_VAR"] — Subscript node with string slice

        Returns list of line numbers with violations.
        """
        import ast

        try:
            tree = ast.parse(source)
        except SyntaxError:
            return []

        violations = []

        for node in ast.walk(tree):
            # Match os.environ.get("ENV_VAR", ...)
            if isinstance(node, ast.Call):
                func = node.func
                if (isinstance(func, ast.Attribute)
                        and func.attr == "get"
                        and isinstance(func.value, ast.Attribute)
                        and func.value.attr == "environ"
                        and isinstance(func.value.value, ast.Name)
                        and func.value.value.id == "os"
                        and node.args
                        and isinstance(node.args[0], ast.Constant)
                        and node.args[0].value == env_var):
                    violations.append(node.lineno)

            # Match os.getenv("ENV_VAR", ...)
            if isinstance(node, ast.Call):
                func = node.func
                if (isinstance(func, ast.Attribute)
                        and func.attr == "getenv"
                        and isinstance(func.value, ast.Name)
                        and func.value.id == "os"
                        and node.args
                        and isinstance(node.args[0], ast.Constant)
                        and node.args[0].value == env_var):
                    violations.append(node.lineno)

            # Match os.environ["ENV_VAR"]
            if isinstance(node, ast.Subscript):
                value = node.value
                if (isinstance(value, ast.Attribute)
                        and value.attr == "environ"
                        and isinstance(value.value, ast.Name)
                        and value.value.id == "os"
                        and isinstance(node.slice, ast.Constant)
                        and node.slice.value == env_var):
                    violations.append(node.lineno)

        return violations

    @pytest.mark.parametrize("env_var", PHANTOM_ENV_VARS, ids=PHANTOM_ENV_VARS)
    def test_no_phantom_env_var_in_hooks(self, env_var):
        """No hook should read phantom env vars at runtime (AST-verified)."""
        hooks_dir = _hooks_dir()
        violations = []

        for py_file in _tracked_python_files(hooks_dir):
            source = py_file.read_text(encoding="utf-8")
            lines = self._find_env_var_references(source, env_var)
            for line in lines:
                violations.append(f"{py_file.relative_to(hooks_dir)}:{line}")

        assert violations == [], f"Hooks reading {env_var}: {violations}"

    @pytest.mark.parametrize("env_var", PHANTOM_ENV_VARS, ids=PHANTOM_ENV_VARS)
    def test_no_phantom_env_var_in_skills(self, env_var):
        """No skill script should read phantom env vars at runtime (AST-verified)."""
        skills_dir = _skills_dir()
        violations = []

        for py_file in _tracked_python_files(skills_dir):
            source = py_file.read_text(encoding="utf-8")
            lines = self._find_env_var_references(source, env_var)
            for line in lines:
                violations.append(f"{py_file.relative_to(skills_dir)}:{line}")

        assert violations == [], f"Skill scripts reading {env_var}: {violations}"

    def test_tracked_skill_population_ignores_an_untracked_env_reader(
            self, tmp_path, monkeypatch):
        """The needle reads a phantom env var; the old rglob would report it."""
        repo = tmp_path / "repo"
        plugin = repo / "pact-plugin"
        skills = plugin / "skills"
        known = skills / "known" / "scripts" / "clean.py"
        known.parent.mkdir(parents=True)
        known.write_text("VALUE = 1\n", encoding="utf-8")
        subprocess.run(
            ["git", "init", "--quiet", str(repo)], check=True, capture_output=True)
        subprocess.run(
            ["git", "-C", str(repo), "add", "--", "pact-plugin"],
            check=True, capture_output=True)
        monkeypatch.setitem(globals(), "_skills_dir", lambda: skills)

        assert known in _tracked_python_files(skills)
        self.test_no_phantom_env_var_in_skills("CLAUDE_CODE_TEAM_NAME")

        stray = skills / "zzprobe" / "scripts" / "zzprobe.py"
        stray.parent.mkdir(parents=True)
        stray.write_text(
            "import os\nVALUE = os.environ.get('CLAUDE_CODE_TEAM_NAME')\n",
            encoding="utf-8")
        try:
            self.test_no_phantom_env_var_in_skills("CLAUDE_CODE_TEAM_NAME")
            assert stray not in _tracked_python_files(skills)
        finally:
            stray.unlink()

    def test_tracked_hook_population_ignores_an_untracked_env_reader(
            self, tmp_path, monkeypatch):
        """The needle reads a phantom env var; under the old rglob it is a violation."""
        repo = tmp_path / "repo"
        plugin = repo / "pact-plugin"
        tracked = plugin / "hooks" / "clean.py"
        tracked.parent.mkdir(parents=True)
        tracked.write_text("VALUE = 1\n", encoding="utf-8")
        subprocess.run(
            ["git", "init", "--quiet", str(repo)], check=True, capture_output=True)
        subprocess.run(
            ["git", "-C", str(repo), "add", "--", "pact-plugin"],
            check=True, capture_output=True)
        monkeypatch.setitem(globals(), "_hooks_dir", lambda: plugin / "hooks")

        assert tracked in _tracked_python_files(plugin / "hooks")
        self.test_no_phantom_env_var_in_hooks("CLAUDE_CODE_TEAM_NAME")

        stray = plugin / "hooks" / "zzprobe.py"
        stray.write_text(
            "import os\nVALUE = os.environ.get('CLAUDE_CODE_TEAM_NAME')\n",
            encoding="utf-8")
        try:
            self.test_no_phantom_env_var_in_hooks("CLAUDE_CODE_TEAM_NAME")
            assert stray not in _tracked_python_files(plugin / "hooks")
        finally:
            stray.unlink()


class TestInitBeforeReaderOrdering:
    """Verify every hook that uses a pact_context reader calls init() first.

    Uses the ast module to find call sites in each hook's main() function
    and checks that pact_context.init() appears at an earlier line than
    any reader call (get_team_name, get_session_id, resolve_agent_name).
    """

    # Hooks that import pact_context AND call a reader in their main().
    # Each tuple: (module filename, reader function names used)
    HOOKS_WITH_READERS = [
        ("agent_handoff_emitter.py", {"get_team_name"}),
        ("file_tracker.py", {"get_team_name", "resolve_agent_name"}),
        ("track_files.py", {"get_session_id"}),
        ("merge_guard_pre.py", {"get_session_id"}),
        ("merge_guard_post.py", {"get_session_id"}),
        ("teammate_idle.py", {"get_team_name"}),
    ]

    @pytest.mark.parametrize(
        "hook_file, reader_names",
        HOOKS_WITH_READERS,
        ids=[h[0].replace(".py", "") for h in HOOKS_WITH_READERS],
    )
    def test_init_appears_before_readers(self, hook_file, reader_names):
        """pact_context.init() must appear before any reader call in main()."""
        import ast

        hooks_dir = Path(__file__).parent.parent / "hooks"
        source = (hooks_dir / hook_file).read_text(encoding="utf-8")
        tree = ast.parse(source)

        # Find the main() function
        main_func = None
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "main":
                main_func = node
                break

        assert main_func is not None, f"{hook_file} has no main() function"

        # Find line numbers of pact_context.init() and reader calls
        init_line = None
        reader_lines = []

        for node in ast.walk(main_func):
            if not isinstance(node, ast.Call):
                continue

            # Match pact_context.init(...)
            func = node.func
            if (isinstance(func, ast.Attribute)
                    and func.attr == "init"
                    and isinstance(func.value, ast.Name)
                    and func.value.id == "pact_context"):
                if init_line is None:
                    init_line = node.lineno

            # Match reader calls: get_team_name(), get_session_id(), resolve_agent_name()
            if isinstance(func, ast.Name) and func.id in reader_names:
                reader_lines.append((func.id, node.lineno))

        assert init_line is not None, (
            f"{hook_file}: main() calls readers {reader_names} but never calls pact_context.init()"
        )

        for reader_name, reader_line in reader_lines:
            assert init_line < reader_line, (
                f"{hook_file}: {reader_name}() at line {reader_line} "
                f"appears before pact_context.init() at line {init_line}"
            )

    def test_session_end_init_before_indirect_reader(self):
        """session_end.py: init() must appear before get_project_slug() (which calls get_project_dir()).

        session_end.py calls get_project_dir() indirectly through its
        get_project_slug() wrapper. The parametrized test above only catches
        direct reader calls, so this test verifies the indirect case.
        """
        import ast

        hooks_dir = Path(__file__).parent.parent / "hooks"
        source = (hooks_dir / "session_end.py").read_text(encoding="utf-8")
        tree = ast.parse(source)

        # Verify get_project_slug() calls get_project_dir()
        slug_func = None
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "get_project_slug":
                slug_func = node
                break
        assert slug_func is not None, "session_end.py has no get_project_slug() function"

        calls_get_project_dir = any(
            isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
            and n.func.id == "get_project_dir"
            for n in ast.walk(slug_func)
        )
        assert calls_get_project_dir, (
            "session_end.py: get_project_slug() does not call get_project_dir()"
        )

        # Verify init() appears before get_project_slug() in main()
        main_func = None
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "main":
                main_func = node
                break
        assert main_func is not None, "session_end.py has no main() function"

        init_line = None
        slug_line = None
        for node in ast.walk(main_func):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if (isinstance(func, ast.Attribute) and func.attr == "init"
                    and isinstance(func.value, ast.Name)
                    and func.value.id == "pact_context"):
                if init_line is None:
                    init_line = node.lineno
            if isinstance(func, ast.Name) and func.id == "get_project_slug":
                if slug_line is None:
                    slug_line = node.lineno

        assert init_line is not None, (
            "session_end.py: main() never calls pact_context.init()"
        )
        assert slug_line is not None, (
            "session_end.py: main() never calls get_project_slug()"
        )
        assert init_line < slug_line, (
            f"session_end.py: get_project_slug() at line {slug_line} "
            f"appears before pact_context.init() at line {init_line}"
        )


class TestLibraryModuleInitContract:
    """Verify library modules that call pact_context readers work when init() was called first.

    Library modules (e.g. shared/task_utils.py) call pact_context readers
    (get_session_id, get_team_name) without calling init() themselves — they rely
    on the calling hook to have initialized the module. These tests verify the
    transitive contract works correctly.
    """

    def test_task_utils_get_task_list_after_init(self, pact_context, monkeypatch, tmp_path):
        """task_utils.get_task_list() should resolve team_name via get_team_name()
        after init() (a team session reads ~/.claude/tasks/{team_name}/)."""
        from shared.task_utils import get_task_list

        session_id = "contract-test-session"
        team_name = "test-team"
        pact_context(session_id=session_id, team_name=team_name)

        # Create a task file under the TEAM dir so get_task_list's team branch
        # finds it (the fixture defaults team_name="test-team").
        tasks_dir = tmp_path / ".claude" / "tasks" / team_name
        tasks_dir.mkdir(parents=True, exist_ok=True)
        task_file = tasks_dir / "1.json"
        task_file.write_text(json.dumps({
            "id": "1",
            "subject": "test task",
            "status": "pending",
        }), encoding="utf-8")
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        # Ensure CLAUDE_CODE_TASK_LIST_ID doesn't override
        monkeypatch.delenv("CLAUDE_CODE_TASK_LIST_ID", raising=False)

        result = get_task_list()

        assert result is not None
        assert len(result) == 1
        assert result[0]["subject"] == "test task"

    def test_get_session_id_serves_library_modules_after_init(self, pact_context):
        """get_session_id() returns the initializing hook's value to a later caller.

        Library modules import get_session_id without calling init() themselves
        and rely on the calling hook having initialized the module. This test
        verifies the underlying dependency returns the correct value when init()
        was called by a prior hook. (Originally motivated by a since-removed
        import-only consumer; the contract is consumer-agnostic.)
        """
        from shared.pact_context import get_session_id

        pact_context(session_id="builder-session-xyz")

        result = get_session_id()

        assert result == "builder-session-xyz"


# =============================================================================
# get_session_dir() — Adversarial Edge Cases (Test Engineer)
# =============================================================================

class TestGetSessionDirAdversarial:
    """Adversarial tests for get_session_dir() — edge case inputs.

    get_session_dir() constructs paths from user-controlled values (project_dir
    name, session_id). These tests verify the function handles unusual but valid
    inputs without crashing or producing incorrect paths.
    """

    def test_slug_with_dots_sanitized(self, pact_context):
        """S3 defense: dots in project-dir basename are NOT in the
        safe-path-component allowlist (`[A-Za-z0-9_-]`) and are
        sanitize-substituted to '_'. Sessions still proceed (sanitize,
        don't reject)."""
        from shared.pact_context import get_session_dir

        pact_context(session_id="abc-123", project_dir="/Users/dev/my.app.v2")

        result = get_session_dir()
        assert result.endswith("pact-sessions/my_app_v2/abc-123")

    def test_slug_with_spaces_sanitized(self, pact_context):
        """S3 defense: spaces in project-dir basename are sanitize-
        substituted to '_'. Without this, the slug interpolated into
        bootstrap.md's shell command body could shell-inject when the
        basename contained shell metacharacters; collapsing whitespace
        is the same allowlist-driven defense applied uniformly."""
        from shared.pact_context import get_session_dir

        pact_context(session_id="abc-123", project_dir="/Users/dev/My Project")

        result = get_session_dir()
        assert result.endswith("pact-sessions/My_Project/abc-123")

    def test_slug_with_unicode_sanitized(self, pact_context):
        """S3 defense: unicode characters outside the ASCII safe-path-
        component allowlist are sanitize-substituted to '_'. Sessions
        proceed; the slug just collapses to a single '_' token."""
        from shared.pact_context import get_session_dir

        pact_context(session_id="abc-123", project_dir="/Users/dev/プロジェクト")

        result = get_session_dir()
        assert result.endswith("pact-sessions/_/abc-123")

    def test_slug_with_shell_metacharacters_sanitized(self, pact_context):
        """S3 attack chain: project-dir basename containing shell
        metacharacters (`"`, `$`, backtick, `;`) flows into bootstrap.md's
        `mkdir -p \"<path>\" && touch \"<path>/bootstrap-complete\"` command
        body. Without producer-side sanitization, a slug like
        `proj\"$(rm -rf ~)bar` would shell-inject. After S3 fix, the slug
        is sanitize-substituted to `proj______bar` (each metachar → '_')."""
        from shared.pact_context import get_session_dir

        pact_context(
            session_id="abc-123",
            project_dir='/Users/dev/proj"$(rm -rf ~)bar',
        )

        result = get_session_dir()
        # Every shell metachar collapsed to a single underscore run.
        assert '"' not in result
        assert "$" not in result
        assert "(" not in result
        assert ")" not in result
        assert " " not in result
        # Slug ended up safe — `proj` + run-of-underscores + `bar`.
        assert "proj" in result and "bar" in result

    def test_session_id_with_control_chars_substituted_at_init(
        self, tmp_path, monkeypatch
    ):
        """R2-S-r2-1: session_id containing control chars (NL, NUL, NEL,
        U+2028, U+2029) flows through the same allowlist-substitute
        regex as the slug producer. Cycle-2 used a narrower strip-only
        regex; Cycle-3 widened to the symmetric `_UNSAFE_SLUG_CHARS_RE`
        (`[^A-Za-z0-9_-]`) so every interpolation sink shares the same
        allowlist contract. Control chars now become `_`, not removed.

        Tests init() directly — the pact_context fixture short-circuits
        init by pre-setting _context_path, so this test exercises the
        actual producer-side substitute path."""
        import shared.pact_context as ctx_module

        # Reset module state.
        monkeypatch.setattr(ctx_module, "_context_path", None)
        monkeypatch.setattr(ctx_module, "_cache", None)
        # Point Path.home at tmp_path + set CLAUDE_PROJECT_DIR.
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", "/Users/dev/proj")

        # Embedded NL + null byte + NEL (U+0085).
        attack_id = "valid\nFAKE\x00SEG\x85more"
        ctx_module.init({"session_id": attack_id})

        # Resulting context_path should have control chars substituted.
        path_str = str(ctx_module._context_path)
        assert "\n" not in path_str
        assert "\x00" not in path_str
        assert "\x85" not in path_str
        # Cleaned id is a single path segment with each control char
        # replaced by `_`. Allowlist-substitute = `[^A-Za-z0-9_-]+ → _`.
        assert "valid_FAKE_SEG_more" in path_str

    @pytest.mark.parametrize(
        "attack_id",
        [
            'val"id',           # double-quote (shell-quoted command body)
            'val$(whoami)id',   # command substitution
            'val`whoami`id',    # backtick command substitution
            'val;ls /id',       # command separator
            'val|catid',        # pipe
            'val&&rmid',        # logical AND chain
            'val\nFAKE',        # newline injection
            'val\x00null',      # null byte
        ],
    )
    def test_session_id_shell_metacharacters_substituted(
        self, attack_id, tmp_path, monkeypatch
    ):
        """R2-S-r2-1 attack chain: session_id containing shell
        metacharacters (`"`, `$`, backtick, `;`, `|`, `&&`, NL, NUL)
        flows into the disclosed PACT_SESSION_DIR= path which is
        interpolated into bootstrap.md's shell command body. Without
        the symmetric allowlist-substitute regex, these would survive
        the narrower control-chars-only strip used pre-Cycle-3 and
        could shell-inject. After R2-S-r2-1, every non-`[A-Za-z0-9_-]`
        char is collapsed to `_` — same defense applied uniformly to
        slug AND session_id (memory patterns_symmetric_sanitization)."""
        import shared.pact_context as ctx_module

        monkeypatch.setattr(ctx_module, "_context_path", None)
        monkeypatch.setattr(ctx_module, "_cache", None)
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", "/Users/dev/proj")

        ctx_module.init({"session_id": attack_id})

        path_str = str(ctx_module._context_path)
        # No shell-active or control char survived in the path.
        for ch in '"$`;|&\n\x00':
            assert ch not in path_str, (
                f"shell-active char {ch!r} survived in path: {path_str!r}"
            )


    def test_deeply_nested_project_dir(self, pact_context):
        """Deeply nested project paths should use only the basename as slug."""
        from shared.pact_context import get_session_dir

        pact_context(
            session_id="abc-123",
            project_dir="/a/very/deeply/nested/project/my-app",
        )

        result = get_session_dir()
        # Only the basename "my-app" should appear as slug, not the full path
        assert "my-app/abc-123" in result
        assert "/a/very/deeply" not in result

    def test_session_id_with_special_characters(self, pact_context):
        """Session IDs with unusual characters should be preserved as-is."""
        from shared.pact_context import get_session_dir

        # Real session IDs are UUIDs, but get_session_dir() doesn't validate
        pact_context(session_id="not-a-uuid-but-valid", project_dir="/test/proj")

        result = get_session_dir()
        assert "not-a-uuid-but-valid" in result

    def test_project_dir_trailing_slash(self, pact_context):
        """Trailing slash in project_dir should not affect slug extraction."""
        from shared.pact_context import get_session_dir

        # Path("foo/bar/").name returns "bar" in Python — trailing slash is stripped
        pact_context(session_id="abc", project_dir="/Users/dev/my-app/")

        result = get_session_dir()
        assert result.endswith("pact-sessions/my-app/abc")

    def test_returns_string_not_path(self, pact_context):
        """get_session_dir() should return a str, not a Path object."""
        from shared.pact_context import get_session_dir

        pact_context(session_id="abc-123", project_dir="/test/proj")

        result = get_session_dir()
        assert isinstance(result, str)

    def test_path_contains_home_dir(self, pact_context):
        """Returned path should include .claude/pact-sessions/ under home."""
        from shared.pact_context import get_session_dir

        pact_context(session_id="abc-123", project_dir="/test/proj")

        result = get_session_dir()
        assert ".claude/pact-sessions/" in result

    def test_path_traversal_session_id_neutralized(self, monkeypatch, tmp_path):
        """A session_id containing '../' path traversal components must NOT
        resolve outside ~/.claude/pact-sessions/.

        The _build_session_path guard resolves the candidate path and checks
        it stays under the sessions root. If traversal is detected, it falls
        back to using just the basename of the session_id, neutralizing the
        traversal.
        """
        from shared.pact_context import _build_session_path

        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        sessions_root = tmp_path / ".claude" / "pact-sessions"
        sessions_root.mkdir(parents=True, exist_ok=True)

        result = _build_session_path("my-project", "../../etc/passwd")
        resolved = result.resolve()

        sessions_root_resolved = sessions_root.resolve()
        assert str(resolved).startswith(str(sessions_root_resolved)), (
            f"Path traversal not neutralized: _build_session_path returned "
            f"{result} which resolves to {resolved}, outside "
            f"{sessions_root_resolved}"
        )


    def test_sibling_directory_prefix_collision(self, monkeypatch, tmp_path):
        """A session_id that traverses into a sibling directory whose name
        shares the 'pact-sessions' prefix must be caught by the guard.

        Without the trailing os.sep in the prefix check, a resolved path like
        /home/user/.claude/pact-sessions-evil/foo would pass the
        startswith('/home/user/.claude/pact-sessions') guard because the
        string prefix matches without requiring a path separator boundary.
        """
        from shared.pact_context import _build_session_path

        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        sessions_root = tmp_path / ".claude" / "pact-sessions"
        sessions_root.mkdir(parents=True, exist_ok=True)
        evil_sibling = tmp_path / ".claude" / "pact-sessions-evil"
        evil_sibling.mkdir(parents=True, exist_ok=True)

        # session_id traverses up out of {slug}/ into the sibling dir
        result = _build_session_path("my-project", "../../pact-sessions-evil/payload")
        resolved = str(result.resolve())

        sessions_prefix = str(sessions_root.resolve()) + "/"
        assert resolved.startswith(sessions_prefix), (
            f"Sibling directory prefix collision not caught: "
            f"_build_session_path resolved to {resolved}, which is outside "
            f"{sessions_prefix}"
        )

    def test_in_root_traversal_cannot_target_sibling_session(self, monkeypatch, tmp_path):
        """F-SEC-1 red arm: a session_id that traverses INSIDE the sessions
        root ("../other-project/other-session") must land as a single
        segment under the caller's OWN slug, never at the sibling.

        Pre-fix the containment check passed such an id (it resolves inside
        the root) and returned the raw candidate — literal '..' segments
        intact — so a hostile frame could aim the compact-summary O_TRUNC
        write at another session's directory within the root. The
        pre-composition sanitization collapses '/' to '_', so the candidate
        that reaches containment carries no traversal segments.
        """
        from shared.pact_context import _build_session_path

        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        sessions_root = tmp_path / ".claude" / "pact-sessions"
        sessions_root.mkdir(parents=True, exist_ok=True)
        sibling = sessions_root / "other-project" / "other-session"
        sibling.mkdir(parents=True, exist_ok=True)

        result = _build_session_path(
            "my-project", "../other-project/other-session"
        )

        assert ".." not in result.parts
        assert result.parent == sessions_root / "my-project"
        assert result != sibling

    def test_dotdot_only_session_id_returns_safe_path(self, monkeypatch, tmp_path):
        """session_id='../..' produces a path whose basename() is '..',
        which the guard must reject. The result must not contain '..'
        path components.
        """
        from shared.pact_context import _build_session_path

        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        sessions_root = tmp_path / ".claude" / "pact-sessions"
        sessions_root.mkdir(parents=True, exist_ok=True)

        result = _build_session_path("my-project", "../..")
        resolved = result.resolve()

        sessions_root_resolved = sessions_root.resolve()
        assert (
            resolved == sessions_root_resolved
            or sessions_root_resolved in resolved.parents
        ), (
            f"'../..' session_id escaped containment: resolved to "
            f"{resolved}, outside {sessions_root_resolved}"
        )
        assert ".." not in result.parts, (
            f"Result path contains '..' component: {result}"
        )

    def test_exception_in_validation_returns_fail_closed(self, monkeypatch, tmp_path):
        """When resolve() raises, the guard returns a slug-only path
        (fail-closed) rather than the unvalidated candidate.
        """
        from shared.pact_context import _build_session_path

        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        sessions_root = tmp_path / ".claude" / "pact-sessions"
        sessions_root.mkdir(parents=True, exist_ok=True)

        original_resolve = Path.resolve

        def exploding_resolve(self, strict=False):
            if "malicious" in str(self):
                raise OSError("simulated resolve failure")
            return original_resolve(self, strict=strict)

        monkeypatch.setattr(Path, "resolve", exploding_resolve)

        result = _build_session_path("my-project", "malicious-id")
        expected_slug_only = sessions_root / "my-project"
        assert result == expected_slug_only, (
            f"Expected fail-closed slug-only path {expected_slug_only}, "
            f"got {result}"
        )


# =============================================================================
# Parallel Session Isolation — Core Fix Verification (Test Engineer)
# =============================================================================

class TestParallelSessionIsolation:
    """Verify that two concurrent sessions on the same project get isolated paths.

    This is the CORE behavioral change of issue #345 — the entire point of
    session-scoping. Two sessions with different session_ids must produce
    different get_session_dir() values, ensuring session journals, context
    files, and other artifacts don't interfere.
    """

    def test_different_sessions_produce_different_dirs(self, monkeypatch, tmp_path):
        """Two sessions with different IDs must get different directories."""
        import shared.pact_context as ctx

        session_a = "aaaaaaaa-0000-0000-0000-aaaaaaaaaaaa"
        session_b = "bbbbbbbb-0000-0000-0000-bbbbbbbbbbbb"

        # Session A
        monkeypatch.setattr(ctx, "_context_path", None)
        monkeypatch.setattr(ctx, "_cache", None)
        ctx._cache = {
            "team_name": "pact-test",
            "session_id": session_a,
            "project_dir": "/test/my-project",
            "started_at": "2026-01-01T00:00:00Z",
        }
        dir_a = ctx.get_session_dir()

        # Session B
        ctx._cache = {
            "team_name": "pact-test",
            "session_id": session_b,
            "project_dir": "/test/my-project",
            "started_at": "2026-01-01T00:00:00Z",
        }
        dir_b = ctx.get_session_dir()

        assert dir_a != dir_b
        assert session_a in dir_a
        assert session_b in dir_b
        # Both should share the same slug prefix
        assert "my-project" in dir_a
        assert "my-project" in dir_b

    def test_same_session_same_project_same_dir(self, pact_context):
        """Same session_id + project_dir must produce identical paths."""
        from shared.pact_context import get_session_dir

        pact_context(session_id="abc-123", project_dir="/test/proj")

        result1 = get_session_dir()
        result2 = get_session_dir()

        assert result1 == result2

    def test_same_session_different_project_different_dir(self, monkeypatch, tmp_path):
        """Same session_id on different projects must produce different dirs."""
        import shared.pact_context as ctx

        monkeypatch.setattr(ctx, "_context_path", None)
        monkeypatch.setattr(ctx, "_cache", None)

        ctx._cache = {
            "team_name": "t", "session_id": "same-id",
            "project_dir": "/test/project-a", "started_at": "",
        }
        dir_a = ctx.get_session_dir()

        ctx._cache = {
            "team_name": "t", "session_id": "same-id",
            "project_dir": "/test/project-b", "started_at": "",
        }
        dir_b = ctx.get_session_dir()

        assert dir_a != dir_b
        assert "project-a" in dir_a
        assert "project-b" in dir_b


class TestHealContextIfMissing:
    """Tests for heal_context_if_missing() — UserPromptSubmit self-heal that
    re-creates a MISSING pact-session-context.json for a lead frame with a
    valid session_id. Four guards: path derivable, file absent, is_lead,
    session-id validity (the same canonical predicate session_init's
    persistence gates use). Total: never raises.
    """

    _VALID_SID = "deadbeef-1111-2222-3333-444455556666"

    def _absent_context(self, monkeypatch, tmp_path):
        """Point _context_path at an ABSENT file under tmp_path."""
        import shared.pact_context as ctx_module

        target = tmp_path / "session" / "pact-session-context.json"
        monkeypatch.setattr(ctx_module, "_context_path", target)
        monkeypatch.setattr(ctx_module, "_cache", None)
        return target

    @pytest.mark.parametrize("lead_frame_builder", ["qualified", "unqualified"])
    def test_lead_frame_absent_file_heals(self, monkeypatch, tmp_path,
                                          lead_frame_builder):
        """Lead frame + derivable path + absent file → healed with expected
        content, and same-process accessors immediately resolve (cache reset
        proof)."""
        import shared.pact_context as ctx_module
        from fixtures.role_frames import lead_frame_qualified, lead_frame_unqualified

        builder = (lead_frame_qualified if lead_frame_builder == "qualified"
                   else lead_frame_unqualified)
        frame = builder(session_id=self._VALID_SID)
        target = self._absent_context(monkeypatch, tmp_path)
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", "/test/heal-project")
        monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", "/test/plugin-root")

        assert ctx_module.heal_context_if_missing(frame) is True

        assert target.exists()
        content = json.loads(target.read_text(encoding="utf-8"))
        assert content["team_name"] == ctx_module.generate_team_name(frame)
        assert content["session_id"] == self._VALID_SID
        assert content["project_dir"] == "/test/heal-project"
        assert content["plugin_root"] == "/test/plugin-root"
        assert content["started_at"]  # ISO timestamp, non-empty

        # In-process chain effect: accessors resolve WITHOUT re-reading disk
        # (build_context_cache reset _cache as part of the heal).
        assert ctx_module.get_team_name() == content["team_name"]
        assert ctx_module.get_session_id() == self._VALID_SID

    def test_team_name_matches_generate_team_name_deterministically(
            self, monkeypatch, tmp_path):
        """Hex session_id prefix → deterministic generated team name."""
        import shared.pact_context as ctx_module
        from fixtures.role_frames import lead_frame_qualified

        frame = lead_frame_qualified(session_id=self._VALID_SID)
        target = self._absent_context(monkeypatch, tmp_path)
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", "/test/heal-project")

        assert ctx_module.heal_context_if_missing(frame) is True
        content = json.loads(target.read_text(encoding="utf-8"))
        assert content["team_name"] == "session-deadbeef"

    def test_teammate_frames_never_heal(self, monkeypatch, tmp_path):
        """Teammate frames (synthesized AND captured-tmux) must not heal —
        the gate keys ONLY on agent_type via is_lead, never a mode flag
        (both-modes rule)."""
        import shared.pact_context as ctx_module
        from fixtures.role_frames import (
            captured_teammate_sessionstart,
            teammate_frame,
        )

        frames = [
            teammate_frame(session_id=self._VALID_SID),  # in-process shape
            captured_teammate_sessionstart(),            # real tmux capture
        ]
        for frame in frames:
            target = self._absent_context(monkeypatch, tmp_path)
            monkeypatch.setenv("CLAUDE_PROJECT_DIR", "/test/heal-project")

            assert ctx_module.heal_context_if_missing(frame) is False
            assert not target.exists()

    def test_plain_frame_never_heals(self, monkeypatch, tmp_path):
        """Plain frame (agent_type absent → is_lead False) must not heal."""
        import shared.pact_context as ctx_module
        from fixtures.role_frames import plain_frame

        frame = plain_frame(session_id=self._VALID_SID)
        target = self._absent_context(monkeypatch, tmp_path)
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", "/test/heal-project")

        assert ctx_module.heal_context_if_missing(frame) is False
        assert not target.exists()

    @pytest.mark.parametrize("bad_sid", [
        None,            # missing
        "",              # empty
        "   ",           # whitespace-only
        "\t\n",          # whitespace-only (tabs/newlines)
        "unknown-abc123",  # sentinel
        "unknown-",        # sentinel edge
        "abc\ndef",        # C0 control char (newline injection)
        True,              # non-string truthy
        0,                 # non-string falsy
    ])
    def test_invalid_session_id_never_heals(self, monkeypatch, tmp_path, bad_sid):
        """Predicate parity with session_init's persistence gate: the same
        value classes TestIsUnknownOrMissingSession pins as rejected must
        also block the heal (a sentinel id would fabricate a RANDOM team
        name and an unreapable session dir)."""
        import shared.pact_context as ctx_module
        from fixtures.role_frames import lead_frame_qualified

        frame = lead_frame_qualified()
        if bad_sid is not None:
            frame["session_id"] = bad_sid
        target = self._absent_context(monkeypatch, tmp_path)
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", "/test/heal-project")

        assert ctx_module.heal_context_if_missing(frame) is False
        assert not target.exists()

    def test_underived_path_never_heals(self, monkeypatch):
        """Guard 1: _context_path is None (init() could not derive) → no heal."""
        import shared.pact_context as ctx_module
        from fixtures.role_frames import lead_frame_qualified

        monkeypatch.setattr(ctx_module, "_context_path", None)
        monkeypatch.setattr(ctx_module, "_cache", None)

        assert ctx_module.heal_context_if_missing(
            lead_frame_qualified(session_id=self._VALID_SID)
        ) is False

    def test_present_valid_file_untouched(self, monkeypatch, tmp_path, pact_context):
        """File PRESENT and valid → no heal, byte-unchanged."""
        import shared.pact_context as ctx_module
        from fixtures.role_frames import lead_frame_qualified

        ctx_file = pact_context(team_name="pact-original")
        original_bytes = ctx_file.read_bytes()
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", "/test/heal-project")

        frame = lead_frame_qualified(session_id=self._VALID_SID)
        assert ctx_module.heal_context_if_missing(frame) is False
        assert ctx_file.read_bytes() == original_bytes

    def test_present_malformed_file_not_clobbered(self, monkeypatch, tmp_path):
        """File PRESENT but malformed → NOT clobbered (different failure
        class; preserve the evidence)."""
        import shared.pact_context as ctx_module
        from fixtures.role_frames import lead_frame_qualified

        target = tmp_path / "pact-session-context.json"
        target.write_text("{not valid json — evidence!!", encoding="utf-8")
        original_bytes = target.read_bytes()
        monkeypatch.setattr(ctx_module, "_context_path", target)
        monkeypatch.setattr(ctx_module, "_cache", None)
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", "/test/heal-project")

        frame = lead_frame_qualified(session_id=self._VALID_SID)
        assert ctx_module.heal_context_if_missing(frame) is False
        assert target.read_bytes() == original_bytes

    def test_second_heal_is_noop(self, monkeypatch, tmp_path):
        """Idempotency: a second call observes the healed file and no-ops
        (returns False, content unchanged)."""
        import shared.pact_context as ctx_module
        from fixtures.role_frames import lead_frame_qualified

        frame = lead_frame_qualified(session_id=self._VALID_SID)
        target = self._absent_context(monkeypatch, tmp_path)
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", "/test/heal-project")

        assert ctx_module.heal_context_if_missing(frame) is True
        first_bytes = target.read_bytes()

        assert ctx_module.heal_context_if_missing(frame) is False
        assert target.read_bytes() == first_bytes

    def test_sequential_heals_equivalent_content(self, monkeypatch, tmp_path):
        """Two-healer race model: sequential heals from identical input
        produce equivalent content (started_at aside) — last-writer-wins
        is benign."""
        import shared.pact_context as ctx_module
        from fixtures.role_frames import lead_frame_qualified

        frame = lead_frame_qualified(session_id=self._VALID_SID)
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", "/test/heal-project")
        monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", "/test/plugin-root")

        target = self._absent_context(monkeypatch, tmp_path)
        assert ctx_module.heal_context_if_missing(frame) is True
        content_a = json.loads(target.read_text(encoding="utf-8"))

        # Simulate the second healer: fresh process state, file gone again.
        target.unlink()
        ctx_module.reset_for_tests()
        import shared.pact_context as ctx2
        monkeypatch.setattr(ctx2, "_context_path", target)
        monkeypatch.setattr(ctx2, "_cache", None)
        assert ctx2.heal_context_if_missing(frame) is True
        content_b = json.loads(target.read_text(encoding="utf-8"))

        content_a.pop("started_at")
        content_b.pop("started_at")
        assert content_a == content_b

    def test_total_never_raises(self, monkeypatch, tmp_path, capsys):
        """Internal exception (write seam raising) → swallowed to stderr +
        False; the heal must not convert a degraded session into a crashed
        hook."""
        import shared.pact_context as ctx_module
        from fixtures.role_frames import lead_frame_qualified

        target = self._absent_context(monkeypatch, tmp_path)
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", "/test/heal-project")

        def _boom(*args, **kwargs):
            raise RuntimeError("simulated write failure")

        monkeypatch.setattr(ctx_module, "write_context", _boom)

        frame = lead_frame_qualified(session_id=self._VALID_SID)
        assert ctx_module.heal_context_if_missing(frame) is False
        assert not target.exists()
        assert "self-heal failed" in capsys.readouterr().err

    @pytest.mark.requires_non_root  # the subject IS the mode-bit failure at mkstemp
    def test_unwritable_session_dir_real_oserror_returns_false(
            self, monkeypatch, tmp_path, capsys):
        """TOTAL under a REAL permission failure (no mocked seam): the
        session dir exists but is unwritable (mode 0o500), so the atomic
        write's mkstemp raises a genuine PermissionError inside
        persist_context. The heal must return False (its disk-verified
        'True iff healed' contract — persist_context swallows the error,
        so only the exists() re-check keeps the return honest), must not
        raise, must leave no file and no stray temp, and the swallowed
        error must be named on stderr. Complements the mocked-seam
        sibling above: that row pins the never-raises property at the
        write_context boundary; this row drives the REAL OSError path
        through persist_context's mkdir/mkstemp sequence."""
        import shared.pact_context as ctx_module
        from fixtures.role_frames import lead_frame_qualified

        target = self._absent_context(monkeypatch, tmp_path)
        session_dir = target.parent
        session_dir.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", "/test/heal-project")

        frame = lead_frame_qualified(session_id=self._VALID_SID)
        session_dir.chmod(0o500)  # r-x: traversable+listable, NOT writable
        try:
            assert ctx_module.heal_context_if_missing(frame) is False
            err = capsys.readouterr().err
            assert "could not write context file" in err, (
                "persist_context must name the swallowed write failure "
                "on stderr"
            )
            assert not target.exists()
            assert list(session_dir.iterdir()) == [], (
                "no stray mkstemp temp file may survive the failure"
            )
        finally:
            session_dir.chmod(0o700)  # restore so tmp_path cleanup works


class TestDescribeContextFailure:
    """Three-arm unit tests for describe_context_failure() — the shared
    diagnosis helper consumer deny messages embed. '' means healthy
    (present file), regardless of readability (read errors are logged
    elsewhere)."""

    def test_underivable_path_arm(self, monkeypatch):
        """_context_path is None → 'session context underivable' naming the
        two possible causes."""
        import shared.pact_context as ctx_module

        monkeypatch.setattr(ctx_module, "_context_path", None)

        result = ctx_module.describe_context_failure()
        assert "session context underivable" in result
        assert "session_id" in result
        assert "CLAUDE_PROJECT_DIR" in result

    def test_file_absent_arm(self, monkeypatch, tmp_path):
        """Path derived but file absent → diagnosis names the DERIVED path,
        the session_init root cause, and both recovery actions."""
        import shared.pact_context as ctx_module

        target = tmp_path / "pact-session-context.json"
        monkeypatch.setattr(ctx_module, "_context_path", target)

        result = ctx_module.describe_context_failure()
        assert str(target) in result
        assert "session_init may have failed" in result
        assert "self-heal" in result
        assert "/PACT:bootstrap" in result

    def test_file_present_arm_returns_empty(self, monkeypatch, tmp_path):
        """File present (even malformed) → '' — not a missing-context
        failure; read errors are already stderr-logged by get_pact_context."""
        import shared.pact_context as ctx_module

        for content in ('{"team_name": "t"}', "{malformed!!"):
            target = tmp_path / "ctx.json"
            target.write_text(content, encoding="utf-8")
            monkeypatch.setattr(ctx_module, "_context_path", target)

            assert ctx_module.describe_context_failure() == ""

    def test_oserror_maps_to_file_absent_arm(self, monkeypatch, tmp_path):
        """An OSError from exists() maps to the file-absent arm (total
        function — an unstattable path is not a healthy context)."""
        import shared.pact_context as ctx_module

        target = tmp_path / "ctx.json"
        monkeypatch.setattr(ctx_module, "_context_path", target)

        original_exists = Path.exists

        def _raising_exists(self, *args, **kwargs):
            if self == target:
                raise OSError("simulated stat failure")
            return original_exists(self, *args, **kwargs)

        monkeypatch.setattr(Path, "exists", _raising_exists)

        result = ctx_module.describe_context_failure()
        assert "context file not found" in result


class TestMissingContextFileIsSilent:
    """A hook run in a session with no PACT context file writes nothing to
    stderr about it. track_files runs after every Bash call, so a line there
    would print on each one."""

    def test_track_files_on_a_plain_bash_frame_writes_no_stderr(self, tmp_path):
        import subprocess

        hook = Path(__file__).resolve().parent.parent / "hooks" / "track_files.py"
        project = tmp_path / "project"
        project.mkdir()
        (tmp_path / "home" / ".claude").mkdir(parents=True, exist_ok=True)
        env = {**os.environ, "HOME": str(tmp_path / "home"),
               "CLAUDE_CONFIG_DIR": str(tmp_path / "home" / ".claude"),
               "CLAUDE_PROJECT_DIR": str(project)}
        frame = {"hook_event_name": "PostToolUse", "session_id": "plain-session",
                 "cwd": str(project), "tool_name": "Bash",
                 "tool_input": {"command": "true"}, "tool_response": {}}

        result = subprocess.run([CHILD_PYTHON, str(hook)], input=json.dumps(frame),
                                capture_output=True, text=True, env=env, cwd=project, timeout=600)

        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout) == {"suppressOutput": True}
        assert result.stderr == ""


class TestProcessKey:
    """current_process_key(): the hook's real parent plus its start time,
    only when CLAUDE_PID agrees with that parent."""

    @pytest.fixture
    def parent_is_this_process(self, monkeypatch):
        # pytest's own parent may have exited (ppid 1, which the key
        # refuses); stand this live process in as the hook's parent.
        parent = os.getpid()
        monkeypatch.setattr(os, "getppid", lambda: parent)

    def test_a_matching_claude_pid_gives_the_parent_and_its_start_time(
            self, monkeypatch, parent_is_this_process):
        import subprocess
        import shared.pact_context as ctx
        monkeypatch.setenv("CLAUDE_PID", str(os.getppid()))
        ctx.reset_for_tests()
        started = " ".join(subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(os.getppid())],
            capture_output=True, text=True,
            env={**os.environ, "LC_ALL": "C", "TZ": "UTC"},
        ).stdout.split())
        assert started
        assert ctx.current_process_key() == f"{os.getppid()}:{started}"

    def test_the_key_does_not_depend_on_the_callers_time_zone(
            self, monkeypatch, parent_is_this_process):
        import shared.pact_context as ctx
        monkeypatch.setenv("CLAUDE_PID", str(os.getppid()))
        keys = []
        for zone in ("America/New_York", "Asia/Tokyo"):
            monkeypatch.setenv("TZ", zone)
            ctx.reset_for_tests()
            keys.append(ctx.current_process_key())
        assert keys[0] and keys[0] == keys[1]

    def test_a_claude_pid_naming_another_process_gives_no_key(
            self, monkeypatch):
        import shared.pact_context as ctx
        monkeypatch.setenv("CLAUDE_PID", str(os.getpid()))
        ctx.reset_for_tests()
        assert ctx.current_process_key() == ""

    def test_a_failed_ps_gives_no_key(self, monkeypatch,
                                      parent_is_this_process):
        import subprocess
        import shared.pact_context as ctx
        monkeypatch.setenv("CLAUDE_PID", str(os.getppid()))
        monkeypatch.setattr(subprocess, "run", lambda *a, **k:
                            subprocess.CompletedProcess(
                                a[0], 1, stdout="Mon Jan  5 09:00:00 2026\n",
                                stderr=""))
        ctx.reset_for_tests()
        assert ctx.current_process_key() == ""

    def test_an_orphaned_hook_whose_parent_is_init_gives_no_key(
            self, monkeypatch):
        import shared.pact_context as ctx
        monkeypatch.setattr(os, "getppid", lambda: 1)
        monkeypatch.setenv("CLAUDE_PID", "1")
        ctx.reset_for_tests()
        assert ctx.current_process_key() == ""

    def test_no_claude_pid_gives_no_key(self, monkeypatch):
        import shared.pact_context as ctx
        monkeypatch.delenv("CLAUDE_PID", raising=False)
        ctx.reset_for_tests()
        assert ctx.current_process_key() == ""


class TestLeadSessionFrameGivenLeadId:
    """is_lead_session_frame(..., lead_session_id=): a caller that already
    read the team config passes its lead id; None reads the config."""

    def _team(self, tmp_path, monkeypatch, lead):
        import shared.pact_context as ctx
        teams = tmp_path / ".claude" / "teams" / "team-x"
        teams.mkdir(parents=True, exist_ok=True)
        (teams / "config.json").write_text(json.dumps({"leadSessionId": lead}))
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
        ctx.reset_for_tests()
        return ctx

    def test_a_given_lead_id_wins_over_the_config(self, tmp_path, monkeypatch):
        ctx = self._team(tmp_path, monkeypatch, "config-lead")
        frame = {"session_id": "given-lead"}
        assert ctx.is_lead_session_frame(frame, "team-x",
                                         lead_session_id="given-lead")
        assert not ctx.is_lead_session_frame({"session_id": "config-lead"},
                                             "team-x",
                                             lead_session_id="given-lead")

    def test_none_reads_the_config(self, tmp_path, monkeypatch):
        ctx = self._team(tmp_path, monkeypatch, "config-lead")
        assert ctx.is_lead_session_frame({"session_id": "config-lead"},
                                         "team-x", lead_session_id=None)
        assert not ctx.is_lead_session_frame({"session_id": "other"},
                                             "team-x")


class TestSessionMarksReadTheEnds:
    """A session's birth (its first session_start) and its last start or
    end, read from the two ends of its journal rather than by parsing it
    whole."""

    def _journal(self, tmp_path, *types):
        session_dir = tmp_path / "s"
        session_dir.mkdir()
        lines = [json.dumps({"type": t, "ts": "2026-01-01T00:00:00Z",
                             "source": "startup", "pad": "x" * 40})
                 for t in types]
        (session_dir / "session-journal.jsonl").write_text(
            "\n".join(lines) + "\n")
        return str(session_dir)

    def test_the_last_start_or_end_decides_across_short_blocks(
            self, tmp_path, monkeypatch):
        import shared.pact_context as ctx
        monkeypatch.setattr(ctx, "_TAIL_BLOCK_BYTES", 16)
        ended = self._journal(tmp_path, "session_start", "session_end",
                              *["task_created"] * 5)
        last = ctx._session_last(ended)
        assert last is not None and last["type"] == "session_end"
        assert not ctx._is_live(last)

    def test_an_unzoned_ts_reads_as_utc_in_any_local_zone(self, monkeypatch):
        import time
        import shared.pact_context as ctx
        monkeypatch.setenv("TZ", "Asia/Tokyo")
        time.tzset()
        try:
            assert ctx._event_time({"ts": "2026-01-01T00:00:00"}) == \
                ctx._event_time({"ts": "2026-01-01T00:00:00Z"})
        finally:
            monkeypatch.undo()
            time.tzset()

    def test_a_journal_appended_after_a_read_is_read_again(self, tmp_path):
        import shared.pact_context as ctx
        ctx.reset_for_tests()
        live = self._journal(tmp_path, "session_start")
        assert ctx._is_live(ctx._session_last(live))
        with open(Path(live) / "session-journal.jsonl", "a") as handle:
            handle.write(json.dumps({"type": "session_end",
                                     "ts": "2026-01-01T00:00:01Z"}) + "\n")
        assert not ctx._is_live(ctx._session_last(live))

    def test_a_start_after_an_end_is_live(self, tmp_path):
        import shared.pact_context as ctx
        resumed = self._journal(tmp_path, "session_start", "session_end",
                                "session_start", "task_created")
        assert ctx._is_live(ctx._session_last(resumed))

    def test_no_lifecycle_event_or_no_journal_reads_as_live(self, tmp_path):
        import shared.pact_context as ctx
        assert ctx._is_live(ctx._session_last(
            self._journal(tmp_path, "task_created")))
        assert ctx._is_live(ctx._session_last(str(tmp_path / "absent")))

    def test_an_end_holding_invalid_bytes_still_reads_as_ended(self,
                                                               tmp_path):
        import shared.pact_context as ctx
        session_dir = tmp_path / "s"
        session_dir.mkdir()
        (session_dir / "session-journal.jsonl").write_bytes(
            b'{"type": "session_start", "source": "startup"}\n'
            b'{"type": "session_end", "note": "\xff\xfe"}\n')
        assert not ctx._is_live(ctx._session_last(str(session_dir)))

    def test_a_valid_end_reads_as_ended(self, tmp_path):
        """Control for the cell above: the same journal with clean bytes."""
        import shared.pact_context as ctx
        session_dir = tmp_path / "s"
        session_dir.mkdir()
        (session_dir / "session-journal.jsonl").write_bytes(
            b'{"type": "session_start", "source": "startup"}\n'
            b'{"type": "session_end", "note": "ok"}\n')
        assert not ctx._is_live(ctx._session_last(str(session_dir)))

    def test_the_birth_is_the_first_start(self, tmp_path):
        import shared.pact_context as ctx
        session_dir = tmp_path / "s"
        session_dir.mkdir()
        (session_dir / "session-journal.jsonl").write_text("\n".join(
            json.dumps({"type": "session_start", "source": source})
            for source in ("clear", "compact")) + "\n")
        assert ctx._session_birth(str(session_dir))["source"] == "clear"
        assert ctx._session_last(str(session_dir))["source"] == "compact"

    def test_the_whole_journal_is_never_parsed(self, tmp_path, monkeypatch):
        import shared.pact_context as ctx
        import shared.session_journal as journal
        reads = []
        monkeypatch.setattr(journal, "read_events_from",
                            lambda *a, **k: reads.append(a) or [])
        session_dir = self._journal(tmp_path, "session_start", "session_end")
        ctx._session_last(session_dir)
        ctx._session_birth(session_dir)
        assert reads == []


class TestProjectSessionRecordsMemo:
    def _project(self, tmp_path, monkeypatch):
        import shared.pact_context as ctx
        project = tmp_path / "proj"
        project.mkdir()
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(project))
        slug_dir = tmp_path / "pact-sessions" / ctx.project_slug(str(project))
        ctx.reset_for_tests()
        return ctx, slug_dir

    def _session(self, slug_dir, sid):
        (slug_dir / sid).mkdir(parents=True, exist_ok=True)
        (slug_dir / sid / "pact-session-context.json").write_text(
            json.dumps({"session_id": sid, "team_name": "t"}))

    def test_an_unchanged_project_is_scanned_once_per_process(
            self, tmp_path, monkeypatch):
        ctx, slug_dir = self._project(tmp_path, monkeypatch)
        self._session(slug_dir, "a")
        reads = []
        real = Path.read_text
        monkeypatch.setattr(Path, "read_text",
                            lambda self, *a, **k: reads.append(self.name)
                            or real(self, *a, **k))
        root = tmp_path / "pact-sessions"
        first = ctx._project_session_records(root)
        second = ctx._project_session_records(root)
        assert reads == ["pact-session-context.json"]
        assert first == second and len(first) == 1

    def test_a_new_session_dir_is_seen_by_the_next_scan(self, tmp_path,
                                                         monkeypatch):
        ctx, slug_dir = self._project(tmp_path, monkeypatch)
        self._session(slug_dir, "a")
        root = tmp_path / "pact-sessions"
        assert len(ctx._project_session_records(root)) == 1
        self._session(slug_dir, "b")
        os.utime(slug_dir, ns=(1, slug_dir.stat().st_mtime_ns + 10**9))
        assert len(ctx._project_session_records(root)) == 2

    def test_reset_for_tests_drops_the_records_memo(self, tmp_path,
                                                    monkeypatch):
        ctx, slug_dir = self._project(tmp_path, monkeypatch)
        self._session(slug_dir, "a")
        root = tmp_path / "pact-sessions"
        assert len(ctx._project_session_records(root)) == 1
        stamp = slug_dir.stat().st_mtime_ns
        (slug_dir / "a" / "pact-session-context.json").write_text(
            json.dumps({"session_id": "a", "team_name": "u"}))
        os.utime(slug_dir, ns=(1, stamp))
        ctx.reset_for_tests()
        assert ctx._project_session_records(root)[0][1]["team_name"] == "u"


class TestContextProcessKeyCarry:
    """A writer that computes no process key keeps the one the file records
    for the same session, so a write from outside a hook never drops it."""

    def test_a_write_without_a_key_keeps_the_recorded_one(self, tmp_path,
                                                          monkeypatch):
        import shared.pact_context as ctx
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        project = str(tmp_path / "proj")
        ctx.reset_for_tests()
        ctx.write_context("session-aaaa0000", "aaaa0000-sid", project, "",
                          process_key="123:Mon Jan  5 09:00:00 2026")
        ctx.reset_for_tests()
        ctx.write_context("session-bbbb0000", "aaaa0000-sid", project, "")
        target = ctx._build_session_path(ctx.project_slug(project),
                                         "aaaa0000-sid")
        data = json.loads((target / "pact-session-context.json").read_text())
        assert data["team_name"] == "session-bbbb0000"
        assert data["process_key"] == "123:Mon Jan  5 09:00:00 2026"

    def test_a_key_recorded_for_another_session_is_never_carried(
            self, tmp_path, monkeypatch):
        import shared.pact_context as ctx
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        project = str(tmp_path / "proj")
        ctx.reset_for_tests()
        target = ctx._build_session_path(ctx.project_slug(project),
                                         "aaaa0000-sid")
        target.mkdir(parents=True, exist_ok=True)
        (target / "pact-session-context.json").write_text(json.dumps({
            "session_id": "other-sid",
            "process_key": "123:Mon Jan  5 09:00:00 2026"}))
        ctx.write_context("session-bbbb0000", "aaaa0000-sid", project, "")
        data = json.loads((target / "pact-session-context.json").read_text())
        assert data["session_id"] == "aaaa0000-sid"
        assert data["process_key"] == ""

    def test_the_started_at_pass_through_is_recorded(self, tmp_path,
                                                     monkeypatch):
        import shared.pact_context as ctx
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        project = str(tmp_path / "proj")
        ctx.reset_for_tests()
        ctx.write_context("session-aaaa0000", "aaaa0000-sid", project, "",
                          started_at="2026-01-01T00:00:00+00:00")
        target = ctx._build_session_path(ctx.project_slug(project),
                                         "aaaa0000-sid")
        data = json.loads((target / "pact-session-context.json").read_text())
        assert data["started_at"] == "2026-01-01T00:00:00+00:00"


class TestIdenticalWriteTightensMode:
    def test_an_identical_write_keeps_the_inode_and_tightens_the_mode(
            self, tmp_path):
        import shared.pact_context as ctx
        target = tmp_path / "ctx.json"
        context = {"team_name": "t", "session_id": "s"}
        ctx.persist_context(target, context)
        os.chmod(target, 0o644)
        inode = target.stat().st_ino
        ctx.persist_context(target, context)
        assert target.stat().st_ino == inode
        assert target.stat().st_mode & 0o777 == 0o600


class TestJournalReadOnce:
    def test_an_unchanged_journal_is_read_once_per_process(self, tmp_path,
                                                          monkeypatch):
        import shared.pact_context as ctx
        import shared.session_journal as journal
        session_dir = tmp_path / "s"
        session_dir.mkdir()
        path = session_dir / "session-journal.jsonl"
        path.write_text(json.dumps(
            {"v": 1, "type": "session_end", "ts": "2026-01-01T00:00:00Z"}
        ) + "\n")
        reads = []
        real = journal.read_events_from
        monkeypatch.setattr(journal, "read_events_from",
                            lambda d, *a, **k: reads.append(d) or real(d, *a, **k))
        ctx.reset_for_tests()
        first = ctx._journal_events(str(session_dir))
        second = ctx._journal_events(str(session_dir))
        assert first == second and len(first) == 1
        assert len(reads) == 1
        with path.open("a") as f:
            f.write(json.dumps(
                {"v": 1, "type": "session_end", "ts": "2026-01-02T00:00:00Z"}
            ) + "\n")
        assert len(ctx._journal_events(str(session_dir))) == 2
        assert len(reads) == 2
