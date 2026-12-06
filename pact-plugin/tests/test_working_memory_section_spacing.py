"""A rewritten Working Memory section keeps a blank line before what follows it."""

from __future__ import annotations

from scripts import working_memory

DOCUMENT = (
    "# Title\n\n## Working Memory\n<!-- Auto-managed by pact-memory skill. -->\n\n"
    "### 2026-01-01 00:00\n**Context**: old\n**Memory ID**: " + "a" * 32 + "\n\n"
    "## Next\n\ntext\n"
)
MEMORY = {
    "id": "f" * 32, "context": "new context", "goal": "a goal",
    "created_at": "2026-12-04T00:00:00+00:00", "project_id": "x", "session_id": "s",
    "decisions": [], "lessons_learned": [], "entities": [], "files": [],
}


def test_the_next_heading_keeps_its_blank_line_and_a_second_sync_changes_nothing(tmp_path):
    target = tmp_path / "CLAUDE.md"
    target.write_text(DOCUMENT, encoding="utf-8")
    assert working_memory.project_memories_to_claude_md([MEMORY], target=target, claude_md_root=tmp_path)
    first = target.read_text(encoding="utf-8")
    assert "new context" in first and "**Context**: old" not in first  # control: the section was rewritten
    lines = first.split("\n")
    assert lines[lines.index("## Next") - 1] == ""
    assert lines[lines.index("## Next") - 2] != ""
    assert working_memory.project_memories_to_claude_md([MEMORY], target=target, claude_md_root=tmp_path)
    assert target.read_text(encoding="utf-8") == first
