"""Pins the config-dir note and host requirement beside the README permission snippet.

Both READMEs ship a copy-paste `settings.json` snippet whose rules spell
`~/.claude/...` literally. That literal is kept so a default install can paste
it unchanged, and the note directly after the snippet tells a relocated install
which of those entries move with `$CLAUDE_CONFIG_DIR`. The split is not a
matter of style: `agent-memory`, `teams` and `pact-sessions` live under the
config dir, while `pact-memory` and `pact-telegram` are home-pinned in code
(`skills/pact-memory/scripts/config.py`, `telegram/config.py`). A note that
moved all five would send users to rewrite rules for paths that never moved.

The snippet is read as parsed JSON, never as line text, and the note's two
lists are read from its backticked names, so the arms hold the CLASSIFICATION,
not a phrasing. The partition arm ties the two together: every `~/.claude/<dir>`
the snippet names must be classified by the note exactly once.
"""

import json
import re
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
READMES = (PLUGIN_ROOT / "README.md", PLUGIN_ROOT.parent / "README.md")

RELOCATED = {"agent-memory", "teams", "pact-sessions"}
HOME_PINNED = {"pact-memory", "pact-telegram"}
AGENT_MEMORY_RULES = {
    "Write(~/.claude/agent-memory/**)",
    "Read(~/.claude/agent-memory/**)",
    "Edit(~/.claude/agent-memory/**)",
}
NOTE_HEAD = "> **Note:** If you set `CLAUDE_CONFIG_DIR`"
HOST_HEAD = "> **Host requirement:**"
FENCE = re.compile(r"^```(\w*)\s*$")
BACKTICKED = re.compile(r"`([^`]+)`")
CONFIG_DIR_SEGMENT = re.compile(r"~/\.claude/([A-Za-z0-9_-]+)")


def _lines(path):
    if not path.exists():
        if PLUGIN_ROOT.name == "pact-plugin":
            pytest.fail(f"{path} is missing from the checkout")
        pytest.skip(f"{path.name} is not shipped in this layout")
    return path.read_text(encoding="utf-8").splitlines()


def _phrase(text):
    """Strip backticks and collapse whitespace, on both sides of a phrase match."""
    return " ".join(text.replace("`", "").split())


def _permission_block(lines):
    """(parsed object, closing-fence index) of the one json fence holding `permissions`."""
    found, start = [], None
    for i, line in enumerate(lines):
        m = FENCE.match(line)
        if not m:
            continue
        if start is None:
            start = (i, m.group(1))
            continue
        open_at, lang = start
        start = None
        if lang == "json":
            data = json.loads("\n".join(lines[open_at + 1:i]))
            if "permissions" in data:
                found.append((data, i))
    assert len(found) == 1, f"expected one json fence with permissions, found {len(found)}"
    return found[0]


def _snippet_dirs(data):
    perms = data["permissions"]
    entries = list(perms.get("allow", [])) + list(perms.get("additionalDirectories", []))
    return {m for e in entries for m in CONFIG_DIR_SEGMENT.findall(e)}


def _blockquote(lines, head):
    """(index, text) of the one line starting with `head`, headings never counted."""
    hits = [(i, l) for i, l in enumerate(lines) if l.startswith(head) and not l.startswith("#")]
    assert len(hits) == 1, f"expected one line starting {head!r}, found {len(hits)}"
    return hits[0]


def _names(sentence):
    """Backticked names in a sentence, minus the root spellings themselves."""
    return {n for n in BACKTICKED.findall(sentence)
            if "CLAUDE_CONFIG_DIR" not in n and "~/.claude" not in n}


def _note_sentences(lines):
    _, note = _blockquote(lines, NOTE_HEAD)
    sentences = note.split(". ")
    assert len(sentences) >= 2, f"the config-dir note has one sentence, expected at least two: {note!r}"
    return sentences[0], sentences[1]


ids = [p.relative_to(PLUGIN_ROOT.parent).as_posix() for p in READMES]


@pytest.mark.parametrize("readme", READMES, ids=ids)
def test_snippet_still_grants_the_agent_memory_rules(readme):
    """Liveness: the snippet the note talks about is still there and still names agent-memory."""
    data, _ = _permission_block(_lines(readme))
    allow = set(data["permissions"].get("allow", []))
    assert AGENT_MEMORY_RULES <= allow, sorted(AGENT_MEMORY_RULES - allow)


@pytest.mark.parametrize("readme", READMES, ids=ids)
def test_note_follows_the_snippet(readme):
    lines = _lines(readme)
    _, closing = _permission_block(lines)
    at, _ = _blockquote(lines, NOTE_HEAD)
    between = lines[closing + 1:at]
    assert at > closing and not any(FENCE.match(l) or l.startswith("#") for l in between), (
        f"the config-dir note (line {at + 1}) must sit after the permission snippet "
        f"(closing fence line {closing + 1}) with no fence or heading between them"
    )


@pytest.mark.parametrize("readme", READMES, ids=ids)
def test_note_relocates_exactly_the_config_dir_entries(readme):
    first, _ = _note_sentences(_lines(readme))
    assert "mean those directories inside $CLAUDE_CONFIG_DIR" in _phrase(first), first
    assert _names(first) == RELOCATED, (
        f"the note relocates {sorted(_names(first))}; only {sorted(RELOCATED)} follow "
        f"$CLAUDE_CONFIG_DIR. {sorted(HOME_PINNED)} are home-pinned in code."
    )


@pytest.mark.parametrize("readme", READMES, ids=ids)
def test_note_keeps_the_home_pinned_entries_under_home(readme):
    _, second = _note_sentences(_lines(readme))
    assert "keep ~/.claude either way" in _phrase(second), second
    assert _names(second) == HOME_PINNED, sorted(_names(second))


@pytest.mark.parametrize("readme", READMES, ids=ids)
def test_note_classifies_every_snippet_directory_once(readme):
    lines = _lines(readme)
    data, _ = _permission_block(lines)
    first, second = _note_sentences(lines)
    relocated, pinned = _names(first), _names(second)
    assert not relocated & pinned, sorted(relocated & pinned)
    assert relocated | pinned == _snippet_dirs(data), (
        f"the snippet names {sorted(_snippet_dirs(data))}; the note classifies "
        f"{sorted(relocated | pinned)}. A directory the note does not classify leaves "
        f"a relocated install guessing which rule to rewrite."
    )


@pytest.mark.parametrize("readme", READMES, ids=ids)
def test_host_requirement_names_the_shell_and_the_file_tools(readme):
    _, host = _blockquote(_lines(readme), HOST_HEAD)
    text = _phrase(host)
    for phrase in ("the host's shell must be able to reach the Claude config directory",
                   "(~/.claude, or $CLAUDE_CONFIG_DIR when set)",
                   "Agent-memory writes use the file tools, not the shell."):
        assert phrase in text, f"{phrase!r} missing from: {text}"


def test_both_readmes_carry_the_same_note_and_requirement():
    texts = [[_blockquote(_lines(r), h)[1] for h in (NOTE_HEAD, HOST_HEAD)] for r in READMES]
    assert texts[0] == texts[1], "the two READMEs' config-dir note or host requirement differ"


@pytest.mark.parametrize("bad", [
    "> **Note:** If you set `CLAUDE_CONFIG_DIR`, the `agent-memory`, `teams`, `pact-sessions`, "
    "`pact-memory` and `pact-telegram` entries above mean those directories inside "
    "`$CLAUDE_CONFIG_DIR`. Nothing keeps `~/.claude`.",
    "> **Note:** If you set `CLAUDE_CONFIG_DIR`, the `agent-memory` and `teams` entries above "
    "mean those directories inside `$CLAUDE_CONFIG_DIR`. The `pact-memory` and "
    "`pact-telegram` rules keep `~/.claude` either way.",
], ids=["all five relocated", "pact-sessions unclassified"])
def test_control_classifier_rejects_a_wrong_split(bad):
    """The relocation arm fires on the two realistic wrong notes."""
    first, _ = _note_sentences([bad])
    assert _names(first) != RELOCATED
