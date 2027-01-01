"""
Location: pact-plugin/tests/fixtures/cloud_turn_end_frames.py
Summary: The SubagentStop frame and the subagent metadata file of an agent in
         a cloud session, whose team has no config.json.
Used by: tests/test_validate_handoff_cloud_turn_end.py.

SUBAGENT_STOP and METADATA have the key sets of a captured session (Claude Code
2.1.358, entrypoint `remote`): those of a pact-preparer's first stop, at its
teachback gate, as issue #1777 shows them. The issue leaves out the closing text,
and its background_tasks list is empty, so it does not show the shape of the
entries here. Every value that names a session, path, model or id is synthetic.
"""

import json
from pathlib import Path

PROVENANCE = "captured key sets, synthetic values"

SUBAGENT_STOP = {
    "session_id": "<session_id>",
    "transcript_path": "<transcript_path>",
    "cwd": "<cwd>",
    "scratchpad_dir": "<scratchpad_dir>",
    "prompt_id": "<prompt_id>",
    "permission_mode": "auto",
    "agent_id": "<agent_id>",
    "agent_type": "<agent_type>",
    "effort": {"level": "medium"},
    "model": "<model>",
    "context_window": {"context_window_size": 1000000},
    "hook_event_name": "SubagentStop",
    "stop_hook_active": False,
    "agent_transcript_path": "<agent_transcript_path>",
    "last_assistant_message": "",
    "background_tasks": [],
    "session_crons": [],
}

METADATA = {
    "agentType": "<agent_type>",
    "isBuiltIn": False,
    "launchedWithDefaults": True,
    "description": "Spawn a teammate",
    "name": "<name>",
    "toolUseId": "<tool_use_id>",
    "spawnDepth": 1,
    "requestShape": "foreground",
    "requestNonInteractive": True,
    "model": "<model>",
    "modelNotNamed": True,
    "pickedEffortModel": "<model>",
}

# The lead's watcher, listed at a teammate's stop beside that teammate's own work.
LEAD_WATCHER = {
    "id": "bwatcher1",
    "type": "shell",
    "status": "running",
    "description": "Watch for the teammate's HANDOFF",
    "command": (
        "python3 <plugin_root>/hooks/pact_wait.py --team <team> --task 3 "
        "--predicate handoff --deadline 1800"
    ),
}


def own_entry(agent_id: str, agent_type: str) -> dict:
    """The stopping agent itself: every stop after its first lists it as running."""
    return {
        "id": agent_id, "type": "subagent", "status": "running",
        "description": "Spawn a teammate", "agent_type": agent_type,
    }


def lead_transcript(config_root: Path, session_id: str) -> str:
    return str(config_root / "projects" / "-proj" / f"{session_id}.jsonl")


def _agent_file(config_root: Path, session_id: str, agent_id: str, suffix: str) -> Path:
    return config_root / "projects" / "-proj" / session_id / "subagents" / f"agent-{agent_id}{suffix}"


def subagent_stop(config_root: Path, session_id: str, agent_id: str, agent_type: str, **fields) -> dict:
    return {
        **SUBAGENT_STOP,
        "session_id": session_id,
        "transcript_path": lead_transcript(config_root, session_id),
        "agent_id": agent_id,
        "agent_type": agent_type,
        "agent_transcript_path": str(_agent_file(config_root, session_id, agent_id, ".jsonl")),
        "_meta": {"capture_method": PROVENANCE},
        **fields,
    }


def metadata(agent_type: str, name: "str | None", tool_use_id: str, **fields) -> dict:
    """name=None leaves the key out, as an unnamed spawn does."""
    meta = {**METADATA, "agentType": agent_type, "toolUseId": tool_use_id, **fields}
    if name is None:
        del meta["name"]
    else:
        meta["name"] = name
    return meta


def write_metadata(config_root: Path, session_id: str, agent_id: str, meta: dict) -> None:
    path = _agent_file(config_root, session_id, agent_id, ".meta.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(meta), encoding="utf-8")
