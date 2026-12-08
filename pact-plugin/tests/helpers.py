"""
Test helper functions for pact-plugin tests.

Location: pact-plugin/tests/helpers.py
Purpose: Provides shared utilities and factory functions used across test modules.
         These are importable utilities, separate from pytest fixtures in conftest.py.

Usage:
    from helpers import parse_frontmatter, create_test_schema
    from helpers import create_peer_review_transcript, create_terminated_workflow_transcript
"""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timezone
from typing import Any


# CANONICAL interpreter-resolution block; the shipped mirrors are
# pact-plugin/scripts/archive_pin.py, scripts/run_fast_suite.py,
# scripts/verify_full_collection.py,
# pact-plugin/skills/pact-memory/scripts/memory_init.py and
# pact-plugin/telegram/deps.py -- correct here first. The two test-census
# captures (pact-plugin/tests/child_pytest_census.py and
# pact-plugin/tests/clock_shift/clock_shift_census.py) carry the same
# derivation in _PROCESS_INTERPRETER and are parity-pinned with the rest.
# The running interpreter as an absolute path, captured at import.
# A process found through a relative PATH entry spells sys.executable relative
# to its start directory; a child launched by that spelling from another cwd
# is not found. Captured once, because a later chdir would make a call-time
# abspath resolve against the wrong directory. That protects only the time
# AFTER this module is imported: a module imported after a chdir in a
# relative-spelled process captures the wrong directory, which no
# import-time capture can prevent.
#
# An already-absolute spelling is kept BYTE-IDENTICAL. A relative spelling
# resolves its DIRECTORY physically with os.path.realpath and keeps the
# basename, so intermediate symlinks and `..` in a symlink-shaped PATH entry
# (`link/../bin/python3`, `link` a symlink) match kernel resolution while
# keeping the interpreter NAME. Physical resolution is required, not
# cosmetic: the kernel follows a symlink before `..`, so a lexical abspath
# would name a file that does not exist when `..` crosses one. The environment
# is not always preserved: a directory-symlink PATH entry resolves physically
# into the venv, so the child may enter the venv environment even though the
# parent did not.
#
# This refusal fires while conftest imports this module, so a broken
# sys.executable makes the whole suite uncollectable rather than only the
# child-launch tests. That is deliberate HERE, but it is not shared by every
# mirror: memory_init.py and telegram/deps.py stay importable in an embedded
# host and refuse lazily at their install sites, so do not propagate this
# eager raise into those two.
# A bare name (`os.path.dirname` empty) is refused too: it would name
# `<cwd>/<name>`. A value containing NUL is refused whatever its spelling:
# an ABSOLUTE NUL passes os.path.isabs and would be stored, then raise at
# launch.
if (not isinstance(sys.executable, str) or not sys.executable
        or not os.path.dirname(sys.executable)
        or "\x00" in sys.executable):
    raise RuntimeError(
        "helpers.CHILD_PYTHON needs a non-empty absolute sys.executable; "
        f"got {sys.executable!r}. A bare name has no directory component "
        "and would name the working directory. A value containing NUL "
        "cannot be used as a path. Launch this process by an absolute "
        "interpreter path instead."
    )
try:
    _resolved_python = (  # guard-allow-raw-binding
        sys.executable
        if os.path.isabs(sys.executable)
        else os.path.join(
            os.path.realpath(os.path.dirname(sys.executable)),
            os.path.basename(sys.executable),
        )
    )
    if (not os.path.isabs(sys.executable)
            and not os.path.exists(_resolved_python)):
        raise OSError(
            f"the resolved path does not exist: {_resolved_python!r}")
    CHILD_PYTHON = _resolved_python  # guard-allow-raw-binding
except (OSError, ValueError, TypeError) as exc:
    # A relative spelling that passes the component check but resolves to a
    # path that does not exist (for example whose directory was removed) is
    # refused by the explicit existence check above, and a genuine OSError
    # from the resolution itself is refused here; neither is a bare
    # exception from the resolution call. A NUL never reaches either: the
    # component check refuses it first. The cause is embedded in the message
    # and the chain is suppressed, so the documented refusal is the only
    # exception rendered.
    raise RuntimeError(
        "helpers.CHILD_PYTHON needs a sys.executable that resolves to a "
        f"filesystem path; got {sys.executable!r} ({exc}). Launch this "
        "process by an absolute interpreter path instead."
    ) from None


# =============================================================================
# Shared Utilities: Git Environment Isolation
# =============================================================================

# The git variables that choose which repository, index, object store, refs or
# config sources a git command uses. A shell that exports one (a git hook,
# which exports GIT_DIR and GIT_INDEX_FILE; `git rebase --exec`; a developer's
# own setup) would otherwise make a test rig's git act on that repository or
# read and write those config files. The set is git's own list of
# repository-local variables, the ones git clears when it enters another
# repository (`git rev-parse --local-env-vars`), plus GIT_NAMESPACE,
# GIT_QUARANTINE_PATH, the discovery limits GIT_CEILING_DIRECTORIES and
# GIT_DISCOVERY_ACROSS_FILESYSTEM, the config files GIT_CONFIG_GLOBAL and
# GIT_CONFIG_SYSTEM, and GIT_TEMPLATE_DIR, whose folder `git init` copies
# into every repository a fixture builds (a `config` there gives each one
# that file's remotes). GIT_CONFIG_NOSYSTEM is not in it: tests/conftest.py
# sets it.
GIT_REDIRECTING_VARIABLES = (
    # git rev-parse --local-env-vars (git 2.43)
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS",
    "GIT_CONFIG_COUNT", "GIT_OBJECT_DIRECTORY", "GIT_DIR", "GIT_WORK_TREE",
    "GIT_IMPLICIT_WORK_TREE", "GIT_GRAFT_FILE", "GIT_INDEX_FILE", "GIT_NO_REPLACE_OBJECTS",
    "GIT_REPLACE_REF_BASE", "GIT_PREFIX", "GIT_SHALLOW_FILE", "GIT_COMMON_DIR",
    # additions
    "GIT_NAMESPACE", "GIT_QUARANTINE_PATH", "GIT_CEILING_DIRECTORIES",
    "GIT_DISCOVERY_ACROSS_FILESYSTEM", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM",
    "GIT_TEMPLATE_DIR",
)

def env_without_pytest_vars(source=None):
    """A copy of ``source`` (``os.environ`` when omitted) without its PYTEST_*
    names, so a shell or parent session that exports one cannot change what a
    child pytest loads or runs."""
    source = os.environ if source is None else source
    return {key: value for key, value in source.items() if not key.startswith("PYTEST_")}


# The numbered pairs GIT_CONFIG_COUNT counts: GIT_CONFIG_KEY_0, GIT_CONFIG_VALUE_0, ...
_GIT_CONFIG_PAIR = re.compile(r"GIT_CONFIG_(?:KEY|VALUE)_[0-9]+\Z")


def is_git_redirecting_variable(name):
    """Whether `name` is one of GIT_REDIRECTING_VARIABLES or a numbered
    GIT_CONFIG_KEY_<n> / GIT_CONFIG_VALUE_<n> pair."""
    return name in GIT_REDIRECTING_VARIABLES or _GIT_CONFIG_PAIR.match(name) is not None


# =============================================================================
# Shared Utilities: Frontmatter Parser
# =============================================================================

def frontmatter_block(text):
    """Return the unstripped frontmatter text between the opening and
    closing --- delimiters, or None if text does not start with ---.

    Single source of the delimiter logic, shared by parse_frontmatter and
    structure tests that need the raw block (e.g. line-level key counting).
    Raises ValueError (via str.index) when an opening delimiter has no
    closing delimiter, preserving parse_frontmatter's historical behavior.
    """
    if not text.startswith("---"):
        return None
    end = text.index("---", 3)
    return text[3:end]


def parse_frontmatter(text):
    """Parse YAML frontmatter from markdown text.

    Handles simple key: value pairs and multiline values using the | block
    scalar indicator. Used by agent, command, and skill structure tests.
    """
    block = frontmatter_block(text)
    if block is None:
        return None
    fm_text = block.strip()
    result = {}
    current_key = None
    for line in fm_text.split("\n"):
        if line.startswith("  ") and current_key:
            # Continuation of multiline value
            if current_key not in result:
                result[current_key] = ""
            result[current_key] += line.strip() + " "
        elif ":" in line:
            key, _, value = line.partition(":")
            key = key.strip()
            value = value.strip()
            if value == "|":
                current_key = key
                result[key] = ""
            else:
                result[key] = value
                current_key = key
    return result


# =============================================================================
# Shared Utilities: Memory Database Schema
# =============================================================================

def create_test_schema(conn):
    """Create the pact-memory database schema for testing.

    Creates memories, files, memory_files, and file_relations tables with
    all indexes. Bypasses pysqlite3 compatibility issues by using raw SQL.

    The four tables are the store's own, defaults and NOT NULL included, so
    an insert must give `created_at` and `updated_at` as a real store
    requires; tests/test_store_rekey_contract.py compares them with
    `database.init_schema`. The store's `init_schema` is not called here
    because it also builds the vector table and switches the store to WAL,
    and the arms that build on this helper make or withhold those themselves.
    """
    conn.execute("""
        CREATE TABLE IF NOT EXISTS memories (
            id TEXT PRIMARY KEY DEFAULT (lower(hex(randomblob(16)))),
            context TEXT, goal TEXT,
            active_tasks TEXT, lessons_learned TEXT,
            decisions TEXT, entities TEXT,
            reasoning_chains TEXT, agreements_reached TEXT,
            disagreements_resolved TEXT,
            project_id TEXT, session_id TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS files (
            id TEXT PRIMARY KEY DEFAULT (lower(hex(randomblob(16)))),
            path TEXT NOT NULL, project_id TEXT,
            last_modified TEXT,
            UNIQUE(path, project_id)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS memory_files (
            memory_id TEXT REFERENCES memories(id) ON DELETE CASCADE,
            file_id TEXT REFERENCES files(id),
            relationship TEXT DEFAULT 'modified',
            PRIMARY KEY (memory_id, file_id)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS file_relations (
            source_file TEXT REFERENCES files(id),
            target_file TEXT REFERENCES files(id),
            relationship TEXT,
            PRIMARY KEY (source_file, target_file, relationship)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_memories_project ON memories(project_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_memories_session ON memories(session_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_memories_created ON memories(created_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_files_project ON files(project_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_memory_files_file ON memory_files(file_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_file_relations_target ON file_relations(target_file)")
    conn.commit()


# =============================================================================
# Transcript Line Factories
# =============================================================================

def make_user_message(
    content: str,
    timestamp: str | None = None,
    session_id: str = "test-session-123",
) -> dict[str, Any]:
    """
    Create a user message line for JSONL transcript.

    Args:
        content: The user's message text
        timestamp: ISO timestamp (generated if not provided)
        session_id: Session ID for the message

    Returns:
        Dict suitable for JSON serialization as JSONL line
    """
    if timestamp is None:
        timestamp = datetime.now(timezone.utc).isoformat()

    return {
        "type": "user",
        "sessionId": session_id,
        "message": {
            "role": "user",
            "content": content,
        },
        "timestamp": timestamp,
    }


def make_assistant_message(
    content: str | list[dict[str, Any]],
    timestamp: str | None = None,
) -> dict[str, Any]:
    """
    Create an assistant message line for JSONL transcript.

    Args:
        content: Text content or list of content blocks
        timestamp: ISO timestamp (generated if not provided)

    Returns:
        Dict suitable for JSON serialization as JSONL line
    """
    if timestamp is None:
        timestamp = datetime.now(timezone.utc).isoformat()

    # Handle string content
    if isinstance(content, str):
        content_blocks = [{"type": "text", "text": content}]
    else:
        content_blocks = content

    return {
        "type": "assistant",
        "message": {
            "role": "assistant",
            "content": content_blocks,
        },
        "timestamp": timestamp,
    }


def make_tool_use_block(
    name: str,
    input_data: dict[str, Any],
    tool_use_id: str = "tool-123",
) -> dict[str, Any]:
    """
    Create a tool_use content block for assistant messages.

    Args:
        name: Tool name (e.g., "Agent", "Read", "Write")
        input_data: Tool input parameters
        tool_use_id: Unique ID for the tool call

    Returns:
        Dict representing a tool_use content block
    """
    return {
        "type": "tool_use",
        "id": tool_use_id,
        "name": name,
        "input": input_data,
    }


def make_task_call(
    subagent_type: str,
    prompt: str,
    tool_use_id: str = "task-123",
) -> dict[str, Any]:
    """
    Create a Task tool call block for invoking PACT agents (legacy dispatch).

    Args:
        subagent_type: Agent type (e.g., "pact-backend-coder")
        prompt: The prompt sent to the agent
        tool_use_id: Unique ID for the tool call

    Returns:
        Dict representing a Task tool_use content block
    """
    return make_tool_use_block(
        name="Task",
        input_data={
            "subagent_type": subagent_type,
            "prompt": prompt,
            "run_in_background": True,
        },
        tool_use_id=tool_use_id,
    )


# =============================================================================
# Agent Teams Factories
# =============================================================================

def make_send_message_call(
    recipient: str,
    content: str,
    summary: str = "Status update",
    msg_type: str = "message",
    tool_use_id: str = "sendmsg-123",
) -> dict[str, Any]:
    """
    Create a SendMessage tool call block for Agent Teams communication.

    Args:
        recipient: Target teammate name (e.g., "team-lead", "backend-coder")
        content: Message content
        summary: Short summary for UI preview
        msg_type: Message type ("message", "shutdown_request")
        tool_use_id: Unique ID for the tool call

    Returns:
        Dict representing a SendMessage tool_use content block
    """
    return make_tool_use_block(
        name="SendMessage",
        input_data={
            "type": msg_type,
            "recipient": recipient,
            "content": content,
            "summary": summary,
        },
        tool_use_id=tool_use_id,
    )


def make_team_create_call(
    team_name: str = "pact-test1234",
    description: str = "PACT session team",
    tool_use_id: str = "teamcreate-123",
) -> dict[str, Any]:
    """
    Create a TeamCreate tool call block for Agent Teams team creation.

    Args:
        team_name: Name of the team (e.g., "pact-a1b2c3d4")
        description: Description of the team
        tool_use_id: Unique ID for the tool call

    Returns:
        Dict representing a TeamCreate tool_use content block
    """
    return make_tool_use_block(
        name="TeamCreate",
        input_data={
            "team_name": team_name,
            "description": description,
        },
        tool_use_id=tool_use_id,
    )


def make_team_task_call(
    name: str,
    team_name: str,
    subagent_type: str,
    prompt: str = "You are joining the team. Check TaskList for tasks assigned to you.",
    tool_use_id: str = "teamtask-123",
) -> dict[str, Any]:
    """
    Create a Task tool call block with team_name for Agent Teams dispatch.

    This is the Agent Teams dispatch pattern where specialists are spawned
    as teammates rather than background tasks.

    Args:
        name: Teammate name (e.g., "preparer", "backend-coder")
        team_name: Team to join (e.g., "pact-a1b2c3d4")
        subagent_type: Agent type (e.g., "pact-backend-coder")
        prompt: Thin prompt directing agent to check TaskList
        tool_use_id: Unique ID for the tool call

    Returns:
        Dict representing a Task tool_use content block with team_name
    """
    return make_tool_use_block(
        name="Task",
        input_data={
            "name": name,
            "team_name": team_name,
            "subagent_type": subagent_type,
            "prompt": prompt,
        },
        tool_use_id=tool_use_id,
    )


def make_team_agent_call(
    name: str,
    team_name: str,
    subagent_type: str,
    prompt: str = "You are joining the team. Check TaskList for tasks assigned to you.",
    tool_use_id: str = "teamagent-123",
) -> dict[str, Any]:
    """
    Create an Agent tool call block with team_name for Agent Teams dispatch (#662).

    The current Claude Code platform spawn-tool name is ``Agent``. This factory
    produces test fixtures matching the canonical post-#662 dispatch shape.
    The historical sibling ``make_team_task_call`` is preserved so the
    dual-token transcript parser can be exercised against pre-#662 transcripts.

    Args:
        name: Teammate name (e.g., "preparer", "backend-coder")
        team_name: Team to join (e.g., "pact-a1b2c3d4")
        subagent_type: Agent type (e.g., "pact-backend-coder")
        prompt: Thin prompt directing agent to check TaskList
        tool_use_id: Unique ID for the tool call

    Returns:
        Dict representing an Agent tool_use content block with team_name
    """
    return make_tool_use_block(
        name="Agent",
        input_data={
            "name": name,
            "team_name": team_name,
            "subagent_type": subagent_type,
            "prompt": prompt,
        },
        tool_use_id=tool_use_id,
    )


# =============================================================================
# Transcript Factories
# =============================================================================

def create_transcript_lines(lines: list[dict[str, Any]]) -> str:
    """
    Convert a list of message dicts to JSONL string.

    Args:
        lines: List of message dictionaries

    Returns:
        JSONL-formatted string (one JSON object per line)
    """
    return "\n".join(json.dumps(line) for line in lines)


def create_peer_review_transcript(
    step: str = "recommendations",
    include_pr_number: int | None = 64,
    include_termination: bool = False,
    include_pending_question: bool = True,
) -> str:
    """
    Generate a realistic peer-review workflow transcript.

    Args:
        step: Current workflow step (e.g., "recommendations", "merge-ready")
        include_pr_number: PR number to include in context (None to omit)
        include_termination: Whether to add termination signal
        include_pending_question: Whether to add pending AskUserQuestion

    Returns:
        JSONL string representing the transcript
    """
    lines = []
    base_time = "2025-01-22T12:00:00Z"

    # User triggers peer-review
    lines.append(make_user_message(
        "/PACT:peer-review",
        timestamp=base_time,
    ))

    # Assistant acknowledges and starts workflow
    lines.append(make_assistant_message(
        f"Starting peer-review workflow. Creating PR #{include_pr_number or 'XX'}...",
        timestamp="2025-01-22T12:00:05Z",
    ))

    # Commit phase
    lines.append(make_assistant_message(
        "Commit phase: committing changes...",
        timestamp="2025-01-22T12:00:10Z",
    ))

    # Create-PR phase
    if include_pr_number:
        lines.append(make_assistant_message(
            f"create-pr phase: PR #{include_pr_number} created successfully.",
            timestamp="2025-01-22T12:00:20Z",
        ))

    # Invoke reviewers
    lines.append(make_assistant_message(
        content=[
            {"type": "text", "text": "invoke-reviewers: Invoking review agents..."},
            make_task_call("pact-architect", "Review PR design coherence", "task-arch"),
            make_task_call("pact-test-engineer", "Review test coverage", "task-test"),
            make_task_call("pact-backend-coder", "Review implementation quality", "task-backend"),
        ],
        timestamp="2025-01-22T12:00:30Z",
    ))

    # Synthesize findings
    lines.append(make_assistant_message(
        "synthesize: All reviewers completed. No blocking issues. 0 minor, 1 future recommendation.",
        timestamp="2025-01-22T12:01:00Z",
    ))

    # Recommendations step with pending question
    if step in ["recommendations", "pre-recommendation-prompt", "merge-ready"]:
        if include_pending_question:
            lines.append(make_assistant_message(
                "recommendations phase: AskUserQuestion: Would you like to review the minor and future recommendations before merging?",
                timestamp="2025-01-22T12:01:10Z",
            ))
        else:
            lines.append(make_assistant_message(
                "recommendations phase: Presenting recommendations to user.",
                timestamp="2025-01-22T12:01:10Z",
            ))

    # Merge-ready step
    if step == "merge-ready":
        lines.append(make_assistant_message(
            "merge-ready: All checks passed. Awaiting user approval to merge.",
            timestamp="2025-01-22T12:01:30Z",
        ))

    # Termination
    if include_termination:
        lines.append(make_assistant_message(
            f"PR #{include_pr_number or 'XX'} has been merged successfully.",
            timestamp="2025-01-22T12:02:00Z",
        ))

    return create_transcript_lines(lines)


def create_orchestrate_transcript(
    phase: str = "code",
    include_task: str = "implement auth",
    include_agent_calls: bool = True,
    include_termination: bool = False,
) -> str:
    """
    Generate a realistic orchestrate workflow transcript.

    Args:
        phase: Current phase (variety-assess, prepare, architect, code, test)
        include_task: Task description
        include_agent_calls: Whether to include Task calls to PACT agents
        include_termination: Whether to add termination signal

    Returns:
        JSONL string representing the transcript
    """
    lines = []

    # User triggers orchestrate
    lines.append(make_user_message(
        f"/PACT:orchestrate {include_task}",
        timestamp="2025-01-22T10:00:00Z",
    ))

    # Variety assessment
    lines.append(make_assistant_message(
        f"variety-assess: Analyzing task: {include_task}. Estimated complexity: medium.",
        timestamp="2025-01-22T10:00:05Z",
    ))

    # Prepare phase
    if phase in ["prepare", "architect", "code", "test"]:
        content_blocks = [
            {"type": "text", "text": "prepare phase: Invoking preparer for requirements gathering."},
        ]
        if include_agent_calls:
            content_blocks.append(make_task_call("pact-preparer", "Research auth patterns", "task-prep"))
        lines.append(make_assistant_message(content_blocks, "2025-01-22T10:00:15Z"))

    # Architect phase
    if phase in ["architect", "code", "test"]:
        content_blocks = [
            {"type": "text", "text": "architect phase: Designing component structure."},
        ]
        if include_agent_calls:
            content_blocks.append(make_task_call("pact-architect", "Design auth module", "task-arch"))
        lines.append(make_assistant_message(content_blocks, "2025-01-22T10:01:00Z"))

    # Code phase
    if phase in ["code", "test"]:
        content_blocks = [
            {"type": "text", "text": "code phase: Starting implementation."},
        ]
        if include_agent_calls:
            content_blocks.append(make_task_call("pact-backend-coder", "Implement auth endpoint", "task-code"))
        lines.append(make_assistant_message(content_blocks, "2025-01-22T10:02:00Z"))

    # Test phase
    if phase == "test":
        content_blocks = [
            {"type": "text", "text": "test phase: Running comprehensive tests."},
        ]
        if include_agent_calls:
            content_blocks.append(make_task_call("pact-test-engineer", "Test auth module", "task-test"))
        lines.append(make_assistant_message(content_blocks, "2025-01-22T10:03:00Z"))

    # Termination
    if include_termination:
        lines.append(make_assistant_message(
            "all phases complete. IMPLEMENTED: Auth endpoint is ready.",
            timestamp="2025-01-22T10:05:00Z",
        ))

    return create_transcript_lines(lines)


def create_no_workflow_transcript() -> str:
    """
    Generate a transcript with no active PACT workflow.

    Returns:
        JSONL string with normal conversation (no /PACT:* triggers)
    """
    lines = [
        make_user_message("Hello, can you help me understand this codebase?"),
        make_assistant_message("Of course! Let me explore the project structure..."),
        make_user_message("What's in the hooks directory?"),
        make_assistant_message([
            {"type": "text", "text": "Looking at the hooks directory..."},
            make_tool_use_block("Read", {"file_path": "/project/hooks/hooks.json"}),
        ]),
        make_assistant_message("The hooks directory contains several Python hooks for Claude Code integration."),
    ]
    return create_transcript_lines(lines)


def create_terminated_workflow_transcript() -> str:
    """
    Generate a transcript with a completed (terminated) workflow.

    Returns:
        JSONL string with peer-review that has been merged
    """
    return create_peer_review_transcript(
        step="merge-ready",
        include_pr_number=99,
        include_termination=True,
        include_pending_question=False,
    )


def create_malformed_transcript() -> str:
    """
    Generate a transcript with malformed JSONL lines.

    Returns:
        JSONL string with some invalid lines
    """
    valid_line = make_user_message("/PACT:peer-review")
    lines = [
        json.dumps(valid_line),
        "{ invalid json",
        "",  # Empty line
        "not json at all",
        json.dumps(make_assistant_message("Starting workflow...")),
        '{"type": "unknown_type", "data": {}}',  # Unknown type
    ]
    return "\n".join(lines)


# =============================================================================
# CLI Test Factories
# =============================================================================

def make_cli_memory_dict(
    context: str = "Working on CLI tests",
    goal: str = "Verify pact-memory CLI entry point",
    lessons_learned: list[str] | None = None,
    decisions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    Create a minimal memory dict suitable for CLI save command tests.

    Returns a dict that json.dumps() can serialize and PACTMemory.save()
    can accept. Keeps only the fields commonly used in CLI testing.

    Args:
        context: Context description for the memory.
        goal: Goal description for the memory.
        lessons_learned: Optional list of lesson strings.
        decisions: Optional list of decision dicts.

    Returns:
        Dict suitable for CLI save command JSON input.
    """
    result: dict[str, Any] = {
        "context": context,
        "goal": goal,
    }
    if lessons_learned is not None:
        result["lessons_learned"] = lessons_learned
    if decisions is not None:
        result["decisions"] = decisions
    return result


# =============================================================================
# Pin Caps Fixture Factories (#492)
# =============================================================================

def make_pin_entry(
    title: str = "Entry",
    body_chars: int = 100,
    date: str = "2026-04-20",
    override_rationale: str | None = None,
    stale_date: str | None = None,
) -> str:
    """Build a single pinned entry with optional override and stale marker.

    Produces the two-line comment + heading + body shape expected by
    pin_helpers.parse_pins. Body is padded with 'x' characters to reach the
    requested body_chars count (post-marker-stripping). The override
    rationale, when provided, is inserted into the `<!-- pinned: ... -->`
    annotation line per the plan's combined-comment grammar.
    """
    if override_rationale is not None:
        comment = f"<!-- pinned: {date}, pin-size-override: {override_rationale} -->"
    else:
        comment = f"<!-- pinned: {date} -->"

    lines = [comment, f"### {title}"]
    if stale_date is not None:
        lines.append(f"<!-- STALE: Last relevant {stale_date} -->")

    # Body is plain text of exactly body_chars chars (post-strip). Use 'x'
    # fill since markers are stripped before counting.
    if body_chars > 0:
        lines.append("x" * body_chars)

    return "\n".join(lines)


def make_pinned_section(entries: list[str]) -> str:
    """Join pinned entries into a Pinned Context section body.

    Returned text is suitable for pin_helpers.parse_pins (i.e., AFTER the
    "## Pinned Context" heading — the third element of
    staleness._parse_pinned_section).
    """
    return "\n\n".join(entries) + "\n"


def make_claude_md_with_pins(entries: list[str]) -> str:
    """Build a full-file CLAUDE.md with managed-region wrapping + pins.

    Matches the layered boundary contract (#404): outer PACT_MANAGED_START/END
    wraps all plugin-managed content. Pinned Context lives inside the
    managed region so pin_helpers.parse_pins + staleness._parse_pinned_section
    both read it via _extract_managed_region.

    Emits the canonical marker strings imported from
    shared.claude_md_manager so future marker revisions propagate
    automatically. A literal like `<!-- PACT_MANAGED_START -->` does NOT
    match the canonical form (which carries the
    `: Managed by pact-plugin - do not edit this block` suffix) and would
    cause extract_managed_region() to return None — silently bypassing
    the managed-region-bounding defense on every consumer.
    """
    from shared.claude_md_manager import (
        MANAGED_END_MARKER,
        MANAGED_START_MARKER,
        MEMORY_END_MARKER,
        MEMORY_START_MARKER,
    )
    pinned_body = make_pinned_section(entries)
    return (
        "# PACT Framework and Managed Project Memory\n"
        "\n"
        f"{MANAGED_START_MARKER}\n"
        f"{MEMORY_START_MARKER}\n"
        "## Pinned Context\n"
        "\n"
        f"{pinned_body}"
        "## Working Memory\n"
        f"{MEMORY_END_MARKER}\n"
        f"{MANAGED_END_MARKER}\n"
    )


def point_resolver_at(monkeypatch, project_dir) -> None:
    """Make the project CLAUDE.md resolver look under `project_dir`, as it
    does in a session: CLAUDE_PROJECT_DIR names it, and it is the working
    directory, so the resolver's git step never reaches the repository the
    suite runs in."""
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(project_dir))
    monkeypatch.chdir(project_dir)


def doc_at(project_dir=None):
    """The ManagedDocument a helper used to resolve itself from a base dir.

    The project-memory helpers take the session's document as a required
    argument. A test that names a base directory (or relies on
    CLAUDE_PROJECT_DIR) builds it here exactly as the helpers' former
    `project_dir` route did: the base's own two canonical paths, the create
    target `.claude/CLAUDE.md` when neither exists, and the base as the
    containment anchor. Evaluated at call time, as that route was.
    """
    import os
    from pathlib import Path

    from shared.claude_md_manager import (
        ManagedDocument,
        resolve_project_claude_md_path,
    )

    base = project_dir if project_dir else os.environ.get("CLAUDE_PROJECT_DIR", "")
    assert base, "doc_at needs a base directory or CLAUDE_PROJECT_DIR"
    path, source = resolve_project_claude_md_path(base)
    return ManagedDocument(path, Path(base), source != "new_default")


def doc_for(claude_md_path):
    """The ManagedDocument for an explicit CLAUDE.md path (or None).

    For a reader test that names the file it means: the document is that
    path, its base the directory the canonical layout puts it under, and it
    exists when the file does. None (no file) gives a document that does not
    exist, so a reader answers "nothing to read".
    """
    from pathlib import Path

    from shared.claude_md_manager import ManagedDocument

    if claude_md_path is None:
        missing = Path("/nonexistent-project/.claude/CLAUDE.md")
        return ManagedDocument(missing, missing.parent.parent, False)
    path = Path(claude_md_path)
    base = path.parent.parent if path.parent.name == ".claude" else path.parent
    return ManagedDocument(path, base, path.exists())


def session_doc():
    """This session's ManagedDocument from `session_document()`, or a
    document that does not exist when the root is unknown: what a reader's
    former no-argument call resolved."""
    from shared.claude_md_manager import session_document

    _session, document = session_document()
    return document if document is not None else doc_for(None)


def known_root(directory):
    """The KNOWN project-memory root of `directory`, or None when unknown:
    `project_scope.memory_root_of(directory)[0]`."""
    from shared.project_scope import memory_root_of

    return memory_root_of(directory)[0]


def root_or_input(directory):
    """The KNOWN root, else `directory` itself as a Path: the classifier's
    answer with an unknown root folded back to its input, for arms that state
    the answer as one path."""
    from pathlib import Path

    root = known_root(directory)
    return root if root is not None else Path(directory)


def symlink_loop(folder):
    """Make `folder` hold two symlinks that name each other, `loop-a` and
    `loop-b`; return `folder/loop-a`, a path no resolve can finish."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "loop-a").symlink_to(folder / "loop-b")
    (folder / "loop-b").symlink_to(folder / "loop-a")
    return folder / "loop-a"


def logging_git_wrapper(log, real_git: str, before_exec: str = "") -> str:
    """The text of a `git` that appends each command it runs to `log` as its
    question, one line each: the resolved directory git runs in (the working
    directory with each leading `-C` applied, each resolved physically as git
    does, so a `..` after a symlink leaves the link's target), a tab, and the rest of its
    arguments joined by spaces. It then runs `before_exec`, where `$question`
    holds that line, and then `real_git`. Two commands are one question
    exactly when both parts are equal."""
    return (
        "#!/bin/sh\n"
        "question=$(where=$(pwd -P)\n"
        "  while [ $# -ge 2 ] && [ \"$1\" = -C ]; do\n"
        "    case \"$2\" in /*) next=$2 ;; *) next=$where/$2 ;; esac\n"
        "    where=$(cd -P \"$next\" 2>/dev/null && pwd -P || printf '%s' \"$next\")\n"
        "    shift 2\n"
        "  done\n"
        "  printf '%s\\t%s' \"$where\" \"$*\")\n"
        f'printf \'%s\\n\' "$question" >> "{log}"\n'
        f"{before_exec}"
        f'exec "{real_git}" "$@"\n'
    )


def repeated_questions(questions: list) -> list:
    """The questions asked more than once."""
    return sorted({q for q in questions if questions.count(q) > 1})
