#!/usr/bin/env python3
"""
Location: pact-plugin/hooks/file_tracker.py
Summary: PostToolUse hook matching Edit|Write that tracks which agent edits
         which files and warns on inter-agent conflicts.
Used by: hooks.json PostToolUse hook (matcher: Edit|Write)

Non-blocking (PostToolUse cannot block). Warns via additionalContext when
a different agent has already edited the same file.

Input: JSON from stdin with tool_input.file_path
Output: JSON with additionalContext warning if conflict detected
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import shared.pact_context as pact_context
from shared.actor_identity import roster_backed_name
from shared.background_work import frame_team_and_name
from shared.pact_context import get_session_id, resolve_agent_name
from shared.paths import get_claude_config_dir
from shared.subagent_meta import SUBAGENT_ID, subagent_launcher_id
from shared import cloud_roster, state_file

# Suppress false "hook error" display in Claude Code UI on bare exit paths
_SUPPRESS_OUTPUT = json.dumps({"suppressOutput": True})


def _normalize_path(file_path: str) -> str:
    """Normalize a file path for consistent comparison.

    Resolves symlinks and relative components so that './src/auth.ts',
    'src/auth.ts', and '/abs/path/src/auth.ts' all produce the same key
    in the tracking file.
    """
    return os.path.realpath(file_path)


def _state_root(tracking_file: Path, root: Path | None) -> Path:
    """The directory the edit-tracking file must stay under.

    None is for callers that own their path (tests); production entry points
    pass the config root, so containment applies to the path main() builds.
    """
    return root if root is not None else tracking_file.parent


def _editor_key(agent_name: str, session_id: str) -> "str | tuple[str, str]":
    """What identifies one editor instance: a subagent's agent_id alone, because
    its label can change from its type to its name, else name and session."""
    if SUBAGENT_ID.fullmatch(str(session_id)):
        return session_id
    return agent_name, session_id


def track_edit(
    file_path: str,
    agent_name: str,
    tool_name: str,
    tracking_path: str,
    session_id: str = "",
    root: Path | None = None,
) -> None:
    """Append a file edit record to the tracking file.

    NEW-1 (#878): the editor is identified by the COMPOSITE key
    ``(agent_name, session_id)``, not by ``agent_name`` alone. Under tmux,
    same-``agent_type`` siblings (e.g. two ``backend-coder`` instances)
    collapse to the same ``resolve_agent_name`` value, so an agent-name-only
    key cannot tell them apart and conflict detection false-negatives. The
    ``session_id`` supplies the per-instance uniqueness in BOTH modes:
    ``main()`` reads it from the PACT context, or from the frame's own
    ``session_id`` in a separate-process teammate's process, which has no
    context. For a subagent in a cloud team, and so for every cloud teammate, it
    is the agent's own ``agent_id``, because they share the lead's session.
    ``agent_name`` is retained as the human-readable LABEL; for a
    separate-process teammate ``resolve_agent_name`` recovers the member name
    from its session-registry entry.
    """
    file_path = _normalize_path(file_path)
    tracking_file = Path(tracking_path)

    new_entry = {
        "file": file_path,
        "agent": agent_name,
        "session_id": session_id,
        "tool": tool_name,
        "ts": int(time.time()),
    }

    # One locked read-modify-write; the new list is swapped in whole, so a
    # failure part-way leaves the previous file intact.
    def _apply(content: str):
        try:
            entries = json.loads(content) if content.strip() else []
        except (json.JSONDecodeError, RecursionError):
            entries = []
        entries.append(new_entry)
        return json.dumps(entries), True, None

    state_file.locked_update(tracking_file, _apply, _state_root(tracking_file, root))


def check_conflict(
    file_path: str,
    agent_name: str,
    tracking_path: str,
    session_id: str = "",
    root: Path | None = None,
    own_type: str = "",
    shared_session: str = "",
) -> str | None:
    """Check if another EDITOR INSTANCE has edited this file.

    NEW-1 (#878): an editor is the COMPOSITE ``(agent_name, session_id)`` — so
    a different *instance* of the same ``agent_type`` (same ``agent_name``,
    different ``session_id``) is correctly counted as a separate editor and a
    real cross-instance conflict is DETECTED under tmux (the prior
    agent-name-only key false-negatived here). The SAME instance editing twice
    (same composite) is NOT a conflict. In that field a cloud subagent has its
    own ``agent_id``, which alone names the instance: a cloud teammate's label
    changes from its type to its name once the roster can name it.

    ``own_type`` and ``shared_session`` are set only for such an agent: its
    type's label and the lead's session. A row holding exactly that pair was
    written before rows held an agent_id, maybe by this agent, so it is skipped.

    The conflict message lists the human-readable ``agent`` LABEL of each other
    editor. When two other editors share an ``agent`` label but differ by
    ``session_id`` (same-type siblings), the label is disambiguated
    with a short suffix of that field so the message names two distinct editors
    rather than a confusing repeated name.
    """
    file_path = _normalize_path(file_path)
    if not agent_name:
        return None

    tracking_file = Path(tracking_path)
    try:
        entries = json.loads(
            state_file.read_text(tracking_file, _state_root(tracking_file, root))
        )
    except (json.JSONDecodeError, OSError, RecursionError):
        return None

    self_key = _editor_key(agent_name, session_id)
    # Collect the distinct OTHER editor instances, each with its latest label
    # and its session_id.
    others_by_key: dict = {}
    for entry in entries:
        if entry.get("file") != file_path:
            continue
        entry_agent = entry.get("agent", "")
        entry_session = entry.get("session_id", "")
        if own_type and (entry_agent, entry_session) == (own_type, shared_session):
            continue
        key = _editor_key(entry_agent, entry_session)
        if key != self_key:
            others_by_key[key] = (entry_agent, entry_session)

    if not others_by_key:
        return None

    # Per agent label, the session_ids seen — so the label is disambiguated only
    # when a name is genuinely shared across instances.
    sessions_by_agent: dict[str, set[str]] = {}
    for entry_agent, entry_session in others_by_key.values():
        sessions_by_agent.setdefault(entry_agent, set()).add(entry_session)

    labels = []
    for entry_agent, entry_session in others_by_key.values():
        # Disambiguate with a short session_id suffix only when this agent
        # name is shared by more than one instance (otherwise the bare name
        # is unambiguous and cleaner).
        is_agent_id = bool(SUBAGENT_ID.fullmatch(str(entry_session)))
        label = entry_agent
        if is_agent_id and entry_agent in (agent_name, own_type):
            label = f"another {entry_agent}"  # else it reads as the reader itself
        if entry_session and len(sessions_by_agent.get(entry_agent, set())) > 1:
            kind = "agent" if is_agent_id else "session"
            label = f"{label} ({kind} {entry_session[:8]})"
        labels.append(label)
    others = ", ".join(sorted(labels))
    return (
        f"File conflict: {file_path} was also edited by {others}. "
        f"Consider coordinating via SendMessage to avoid merge conflicts."
    )


def get_environment_delta(
    since_ts: int,
    requesting_agent: str,
    tracking_path: str,
    root: Path | None = None,
) -> dict[str, str]:
    """Return files modified by OTHER agents since the given timestamp.

    Returns a dict of {file_path: agent_name} for files modified by agents
    other than requesting_agent after since_ts. Used by orchestrator to
    detect environment drift when dispatching or briefing agents.

    Note: Uses inclusive boundary (>=) — entries AT exactly since_ts are included.
    """
    tracking_file = Path(tracking_path)
    try:
        entries = json.loads(
            state_file.read_text(tracking_file, _state_root(tracking_file, root))
        )
    except (json.JSONDecodeError, OSError, RecursionError):
        return {}

    delta: dict[str, str] = {}
    for entry in entries:
        file_path = entry.get("file")
        agent = entry.get("agent")
        if not file_path or not agent:
            continue
        if entry.get("ts", 0) >= since_ts and agent != requesting_agent:
            delta[file_path] = agent

    return delta


def main():
    try:
        input_data = json.load(sys.stdin)
    except (json.JSONDecodeError, RecursionError):
        print(_SUPPRESS_OUTPUT)
        sys.exit(0)

    pact_context.init(input_data)
    team_name, _member = frame_team_and_name(input_data)
    if not team_name:
        print(_SUPPRESS_OUTPUT)
        sys.exit(0)

    file_path = input_data.get("tool_input", {}).get("file_path", "")
    if not file_path:
        print(_SUPPRESS_OUTPUT)
        sys.exit(0)

    # In cloud only the roster holds the teammate's name; the frame has its type.
    frame_label = resolve_agent_name(input_data)
    agent_name = roster_backed_name(input_data, team_name) or frame_label
    tool_name = input_data.get("tool_name", "")
    # session_id is the per-instance uniqueness component of the composite
    # editor key. A separate-process teammate's own process has no PACT context,
    # so get_session_id() is empty there, and the frame's own session_id is that
    # teammate's session.
    frame_session = input_data.get("session_id")
    session_id = get_session_id() or (frame_session if isinstance(frame_session, str) else "")
    # A cloud teammate shares the lead's session, so its own agent_id is what
    # tells two of one type apart. Local teams keep the session.
    own_type = shared_session = ""
    agent_id = subagent_launcher_id(input_data)
    if agent_id and cloud_roster.applies(team_name):
        own_type, shared_session, session_id = frame_label, session_id, agent_id

    teams_root = get_claude_config_dir() / "teams"
    tracking_path = str(teams_root / team_name / "file-edits.json")

    # Check for conflict BEFORE recording this edit. Pass the same
    # (agent_name, session_id) composite so this instance's own prior edits are
    # excluded but a different instance's are detected.
    conflict = check_conflict(
        file_path, agent_name, tracking_path, session_id, root=teams_root,
        own_type=own_type, shared_session=shared_session,
    )

    # Record this edit. A refused or failed write skips tracking rather than
    # failing the hook: this PostToolUse hook must still exit 0.
    try:
        track_edit(
            file_path, agent_name or "orchestrator", tool_name, tracking_path,
            session_id, root=teams_root,
        )
    except OSError:
        pass

    # Warn if conflict
    if conflict:
        # hookEventName is required by the harness; missing it silently fails open
        output = {
            "hookSpecificOutput": {
                "hookEventName": "PostToolUse",
                "additionalContext": f"\u26a0\ufe0f {conflict}"
            }
        }
        print(json.dumps(output))
    else:
        # Unlike other hooks, this else-branch is new code (the original had
        # no explicit no-conflict path — it fell through to bare sys.exit(0))
        print(_SUPPRESS_OUTPUT)

    sys.exit(0)


if __name__ == "__main__":
    main()
