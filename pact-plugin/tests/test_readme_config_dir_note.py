"""Pins the config-dir note and host requirement beside the README permission snippet.

Both READMEs ship a copy-paste `settings.json` snippet whose rules spell
`~/.claude/...` literally. That literal is kept so a default install can paste
it unchanged, and the note directly after the snippet tells a relocated install
which of those entries move with `$CLAUDE_CONFIG_DIR`. The split is not a
matter of style: `agent-memory`, `teams` and `pact-sessions` live under the
config dir, while PACT's memory database and Telegram config are home-pinned in
code (`skills/pact-memory/scripts/config.py`, `telegram/config.py`). The hooks'
session tracking sits under `pact-memory/` too but follows the config dir
(`hooks/track_files.py`), as do the session directories
(`hooks/shared/pact_context.py`) and the team directories (`hooks/shared/cloud_roster.py`). A note that moved all five would send users to rewrite
rules for paths that never moved.

In each README the block from the blank line above the note through the line
after the host requirement is pinned as one list: blank, the note line, blank,
the host-requirement line and blank, each whole and verbatim with backticks
kept, then the line opening BASH_NOTE_HEAD, with no blockquote line directly
above the block. So a sentence added, removed or reworded in either line, an
inserted "do not", a backtick change, and a line or blockquote paragraph added
before, between or after the two lines each red it; and since both READMEs are
pinned to the same lines, they carry the same block. The other arms check the note against things outside it: the snippet, read
as parsed JSON, still grants the agent-memory rules, and the note sits after
it; the classification read from the note's backticked names (the relocation
clause of the first sentence, ahead of its allow-rule form, and the second
sentence) covers every `~/.claude/<dir>` the snippet names exactly once; and
the code arm resolves each path with CLAUDE_CONFIG_DIR set elsewhere and
compares it with that classification, so a code change that moves one of
these paths reds here.
"""

import importlib.util
import json
import re
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
READMES = (PLUGIN_ROOT / "README.md", PLUGIN_ROOT.parent / "README.md")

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
# A directory the host line names inside the config directory: a backticked bare name.
HOST_DIRECTORY = re.compile(r"`([a-z][a-z-]*)`")
# A sentence ends at a period followed by whitespace and an uppercase letter or a backtick, so
# an abbreviation such as "e.g. the" stays inside its sentence and a backtick-led sentence is its own.
SENTENCE_BREAK = re.compile(r"(?<=\.)\s+(?=[A-Z`])")
# The note's first sentence ends on an allow-rule form whose backticked spans are not directory names.
ALLOW_RULE_CLAUSE = ", and in an `allow` rule"
# The line that follows the note block, matched by its opening only.
BASH_NOTE_HEAD = "> **Note:** Bash allow rules"
# Each README's config-dir note line, verbatim.
NOTE_LINE = (
    "> **Note:** If you set `CLAUDE_CONFIG_DIR`, the `agent-memory`, `teams` and `pact-sessions`"
    " entries above mean those directories inside `$CLAUDE_CONFIG_DIR`, so write those entries with that directory in place of `~/.claude`"
    ", and in an `allow` rule start an absolute path with `//`, as in `Write(//opt/claude/agent-memory/**)`. "
    "The `pact-memory` and `pact-telegram` rules keep `~/.claude` either way, because PACT's memory database and Telegram config live under your home directory by default, and `CLAUDE_CONFIG_DIR` does not move them. "
    "PACT's hooks also keep session tracking in `pact-memory/session-tracking` inside the config directory, which needs no permission rule. "
    "With `CLAUDE_CONFIG_DIR` set, the global settings file is `$CLAUDE_CONFIG_DIR/settings.json`."
)
# Each README's host-requirement line, verbatim.
HOST_LINE = (
    "> **Host requirement:** the host's shell must be able to reach the Claude config directory (`~/.claude`, or `$CLAUDE_CONFIG_DIR` when set), including its `agent-memory`, `teams`, `tasks`, `pact-sessions` and `protocols` directories and, on a default install, its `plugins` directory, because PACT's instructions read those from the shell. "
    "With `CLAUDE_CONFIG_DIR` set, the shell must also reach `~/.claude/pact-memory`, where the memory database stays, and `~/.claude/pact-backlog`, where the cross-session backlog stays, and `~/.claude/pact-auto-mode`, where auto-mode state stays. "
    "Agent-memory writes use the file tools, not the shell. "
    "PACT does not support a host whose shell cannot reach these directories. "
    "`CLAUDE_CONFIG_DIR` must be an absolute path, because PACT's shell commands do not expand a leading `~` in it."
)


def _lines(path):
    if not path.exists():
        if PLUGIN_ROOT.name == "pact-plugin":
            pytest.fail(f"{path} is missing from the checkout")
        pytest.skip(f"{path.name} is not shipped in this layout")
    return path.read_text(encoding="utf-8").splitlines()


def _permission_block(lines, where="the README"):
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
            try:
                data = json.loads("\n".join(lines[open_at + 1:i]))
            except json.JSONDecodeError as e:
                raise AssertionError(
                    f"{where}: the json fence opening at line {open_at + 1} does not parse "
                    f"({e}); every json fence is parsed to find the permission snippet"
                ) from e
            if isinstance(data, dict) and "permissions" in data:
                found.append((data, i))
    if len(found) != 1:
        raise AssertionError(
            f"{where}: expected one json fence holding permissions, found {len(found)}"
            + (f", closing at lines {[i + 1 for _, i in found]}" if found else "")
        )
    return found[0]


def _snippet_dirs(data):
    perms = data["permissions"]
    entries = list(perms.get("allow", [])) + list(perms.get("additionalDirectories", []))
    return {m for e in entries for m in CONFIG_DIR_SEGMENT.findall(e)}


def _blockquote(lines, head):
    """(index, text) of the one line starting with `head`."""
    hits = [(i, l) for i, l in enumerate(lines) if l.startswith(head)]
    assert len(hits) == 1, f"expected one line starting {head!r}, found {len(hits)}"
    return hits[0]


def _names(sentence):
    """Backticked names in a sentence, minus the root spellings themselves."""
    return {n for n in BACKTICKED.findall(sentence)
            if "CLAUDE_CONFIG_DIR" not in n and "~/.claude" not in n}


def _relocated_names(first):
    """Backticked names in the first sentence's relocation clause, ahead of its allow-rule form."""
    return _names(first.partition(ALLOW_RULE_CLAUSE)[0])


def _split_note(note):
    """(relocated, home-pinned, session tracking, settings file): the note's four sentences, in order."""
    sentences = SENTENCE_BREAK.split(note)
    assert len(sentences) == 4, f"the config-dir note has {len(sentences)} sentence(s), expected exactly four: {note!r}"
    return sentences[0], sentences[1], sentences[2], sentences[3]


def _note_sentences(lines):
    _, note = _blockquote(lines, NOTE_HEAD)
    return _split_note(note)


def _check_partition(first, second, snippet_dirs):
    relocated, pinned = _relocated_names(first), _names(second)
    assert not relocated & pinned, sorted(relocated & pinned)
    assert relocated | pinned == snippet_dirs, (
        f"the snippet names {sorted(snippet_dirs)}; the note classifies "
        f"{sorted(relocated | pinned)}. A directory the note does not classify leaves "
        f"a relocated install guessing which rule to rewrite."
    )


ids = [p.relative_to(PLUGIN_ROOT.parent).as_posix() for p in READMES]


@pytest.mark.parametrize("readme", READMES, ids=ids)
def test_snippet_still_grants_the_agent_memory_rules(readme):
    """Liveness: the snippet the note talks about is still there and still names agent-memory."""
    data, _ = _permission_block(_lines(readme), readme.name)
    allow = set(data["permissions"].get("allow", []))
    assert AGENT_MEMORY_RULES <= allow, sorted(AGENT_MEMORY_RULES - allow)


@pytest.mark.parametrize("readme", READMES, ids=ids)
def test_note_follows_the_snippet(readme):
    lines = _lines(readme)
    _, closing = _permission_block(lines, readme.name)
    at, _ = _blockquote(lines, NOTE_HEAD)
    between = lines[closing + 1:at]
    assert at > closing and not any(FENCE.match(l) or l.startswith("#") for l in between), (
        f"the config-dir note (line {at + 1}) must sit after the permission snippet "
        f"(closing fence line {closing + 1}) with no fence or heading between them"
    )


@pytest.mark.parametrize("readme", READMES, ids=ids)
def test_note_classifies_every_snippet_directory_once(readme):
    lines = _lines(readme)
    data, _ = _permission_block(lines, readme.name)
    first, second, _, _ = _note_sentences(lines)
    _check_partition(first, second, _snippet_dirs(data))


def _fresh_module(relative):
    """A private, unregistered instance of a plugin module, so its import-time paths
    are computed under this test's home and CLAUDE_CONFIG_DIR without touching sys.modules."""
    spec = importlib.util.spec_from_file_location(
        "_readme_note_probe_" + relative.replace("/", "_").removesuffix(".py"), PLUGIN_ROOT / relative)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _shipped_readmes():
    """The READMEs this layout ships; a missing one fails in the dev checkout only."""
    present = []
    for readme in READMES:
        if readme.exists():
            present.append(readme)
        elif PLUGIN_ROOT.name == "pact-plugin":
            pytest.fail(f"{readme} is missing from the checkout")
    return present


def test_note_matches_where_the_code_puts_each_path(tmp_path, monkeypatch):
    """The note's classification is a claim about the resolvers. Resolve each with
    CLAUDE_CONFIG_DIR set elsewhere, then compare with each shipped README's note."""
    from scripts.config import get_memory_dir
    from shared.paths import get_auto_mode_dir, get_backlog_dir
    import shared.actor_identity as actor_identity
    import shared.cloud_roster as cloud_roster
    import shared.pact_context as pact_context
    import shared.symlinks as symlinks
    import shared.task_utils as task_utils
    import track_files

    config_dir = tmp_path / "relocated-config"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config_dir))
    monkeypatch.delenv("PACT_TEST_MEMORY_DIR", raising=False)
    home_root = Path.home() / ".claude"
    assert not config_dir.is_relative_to(home_root), (
        f"the relocated CLAUDE_CONFIG_DIR {config_dir} lies inside {home_root}, so a path that followed it "
        f"would still read as home-pinned below")

    pinned = {
        "memory database (skills/pact-memory/scripts/config.py)": get_memory_dir(),
        "Telegram config (telegram/config.py CONFIG_DIR)": _fresh_module("telegram/config.py").CONFIG_DIR,
        "Telegram .env (telegram/notify.py ENV_FILE)": _fresh_module("telegram/notify.py").ENV_FILE,
        "Telegram coordinator (telegram/routing.py COORDINATOR_DIR)":
            _fresh_module("telegram/routing.py").COORDINATOR_DIR,
    }
    moved = [f"{what} at {path}" for what, path in pinned.items() if not path.is_relative_to(home_root)]
    assert not moved, f"no longer home-pinned in code: {moved}; the README note says they keep ~/.claude"
    pinned_names = {path.relative_to(home_root).parts[0] for path in pinned.values()}
    backlog = get_backlog_dir()
    assert backlog.is_relative_to(home_root), (
        f"the backlog resolves to {backlog}, outside {home_root}; the host requirement says it stays under ~/.claude")
    auto_mode = get_auto_mode_dir()
    assert auto_mode.is_relative_to(home_root), (
        f"auto-mode state resolves to {auto_mode}, outside {home_root}; the host requirement says it stays under ~/.claude")
    host_names = {
        get_memory_dir().relative_to(home_root).parts[0],
        backlog.relative_to(home_root).parts[0],
        auto_mode.relative_to(home_root).parts[0],
    }

    tracking = track_files.get_tracking_dir()
    assert tracking.is_relative_to(config_dir), (
        f"session tracking resolves to {tracking}, outside CLAUDE_CONFIG_DIR={config_dir}; "
        f"the README note says it sits inside the config directory")
    sessions = pact_context._build_session_path("probe-project", "probe-session")
    assert sessions.is_relative_to(config_dir), (
        f"session directories resolve to {sessions}, outside CLAUDE_CONFIG_DIR={config_dir}; "
        f"the README note says pact-sessions follows the config directory")
    teams = cloud_roster.teams_root()
    assert teams.is_relative_to(config_dir), (
        f"team directories resolve to {teams}, outside CLAUDE_CONFIG_DIR={config_dir}; "
        f"the README note says teams follows the config directory")
    followed = {sessions.relative_to(config_dir).parts[0], teams.relative_to(config_dir).parts[0]}
    tasks = task_utils.task_dir_for("probe-team")
    assert tasks is not None and tasks.is_relative_to(config_dir), (
        f"task directories resolve to {tasks}, outside CLAUDE_CONFIG_DIR={config_dir}; "
        f"the host requirement says tasks follows the config directory")

    # The protocols link and the plugin cache, under a scratch home so nothing is written to the real one.
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    plugin = tmp_path / "plugin"
    (plugin / "protocols").mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(plugin))
    symlinks.setup_plugin_symlinks()
    protocols = config_dir / "protocols" / "pact-plugin"
    assert protocols.is_symlink() and protocols.resolve() == (plugin / "protocols").resolve(), (
        f"setup_plugin_symlinks made no protocols link at {protocols}; "
        f"the host requirement says protocols sits in the config directory")
    cached = config_dir / "plugins" / "cache" / "probe" / "agents" / "pact-probe.md"
    cached.parent.mkdir(parents=True)
    cached.write_text("---\nname: pact-probe\n---\n", encoding="utf-8")
    (cached.parent.parent / ".claude-plugin").mkdir()
    (cached.parent.parent / ".claude-plugin" / "plugin.json").write_text('{"name": "PACT"}', encoding="utf-8")
    link = tmp_path / "definitions" / "pact-probe.md"
    link.parent.mkdir()
    link.symlink_to(cached)
    assert actor_identity._is_plugin_definition(link), (
        f"a PACT definition in {config_dir / 'plugins'} is not read as plugin-owned; "
        f"the host requirement says the plugin cache sits in the config directory")
    # The platform, not PACT code, places agent-memory, so it has no resolver to compare.
    host_followed = followed | {tasks.relative_to(config_dir).parts[0], "protocols", "plugins", "agent-memory"}

    for readme in _shipped_readmes():
        first, second, third, _ = _note_sentences(readme.read_text(encoding="utf-8").splitlines())
        assert followed <= _relocated_names(first), (
            f"{readme.name}: the code keeps {sorted(followed)} in CLAUDE_CONFIG_DIR; the note relocates "
            f"only {sorted(_relocated_names(first))}")
        assert _names(second) == pinned_names, (
            f"{readme.name}: the note keeps {sorted(_names(second))} under ~/.claude; the code pins "
            f"{sorted(pinned_names)} there")
        assert _names(third) == {tracking.relative_to(config_dir).as_posix()}, (
            f"{readme.name}: {sorted(_names(third))}")
        host = [line for line in readme.read_text(encoding="utf-8").splitlines() if line.startswith(HOST_HEAD)]
        named = set(CONFIG_DIR_SEGMENT.findall(host[0])) if len(host) == 1 else None
        assert named == host_names, (
            f"{readme.name}: the host requirement names {named} under ~/.claude; the code keeps "
            f"{sorted(host_names)} there")
        reached = set(HOST_DIRECTORY.findall(SENTENCE_BREAK.split(host[0])[0]))
        assert reached == host_followed, (
            f"{readme.name}: the host requirement's first sentence names {sorted(reached)} in the config directory; "
            f"the code puts {sorted(host_followed)} there")


@pytest.mark.parametrize("readme", READMES, ids=ids)
def test_note_block_is_exactly_the_pinned_lines(readme):
    """From the blank line above the note: blank, note, blank, host requirement, blank, each whole and verbatim
    with backticks kept, then the line opening BASH_NOTE_HEAD; and no blockquote line directly above that first
    blank. A line or paragraph added before, inside, between or after the two blockquotes reds."""
    lines = _lines(readme)
    at = [i for i, line in enumerate(lines) if line.startswith(NOTE_HEAD)]
    assert len(at) == 1, f"{readme.name}: expected one line opening {NOTE_HEAD!r}, found {len(at)}"
    first = at[0] - 1
    pinned = ["", NOTE_LINE, "", HOST_LINE, ""]
    found = lines[first:first + len(pinned) + 1]
    assert len(found) == len(pinned) + 1, f"{readme.name}: the file ends inside the note block"
    for k, want in enumerate(pinned):
        assert found[k] == want, (
            f"{readme.name} line {first + k + 1} differs from the pinned note block:\n"
            f"  found  {found[k]!r}\n  pinned {want!r}")
    assert found[-1].startswith(BASH_NOTE_HEAD), (
        f"{readme.name} line {first + len(pinned) + 1}: expected the line opening {BASH_NOTE_HEAD!r} "
        f"after the host requirement and one blank line, found {found[-1]!r}")
    above = lines[first - 1]
    assert not above.startswith(">"), (
        f"{readme.name} line {first}: a blockquote line sits directly above the note block: {above!r}")


_GOOD_FIRST = ("> **Note:** If you set `CLAUDE_CONFIG_DIR`, the `agent-memory`, `teams` and `pact-sessions` "
               "entries above mean those directories inside `$CLAUDE_CONFIG_DIR`, so write those "
               "entries with that directory in place of `~/.claude`, and in an `allow` rule start an absolute "
               "path with `//`, as in `Write(//opt/claude/agent-memory/**)`.")
_GOOD_SETTINGS = "With `CLAUDE_CONFIG_DIR` set, the global settings file is `$CLAUDE_CONFIG_DIR/settings.json`."
_GOOD_SECOND = ("The `pact-memory` and `pact-telegram` rules keep `~/.claude` either way, because "
                "PACT's memory database and Telegram config live under your home directory by default, and "
                "`CLAUDE_CONFIG_DIR` does not move them.")
_GOOD_THIRD = ("PACT's hooks also keep session tracking in `pact-memory/session-tracking` inside the "
               "config directory, which needs no permission rule.")
_SNIPPET_DIRS = {"agent-memory", "teams", "pact-sessions", "pact-memory", "pact-telegram"}


def test_control_good_note_passes_the_partition():
    first, second, _, _ = _split_note(" ".join((_GOOD_FIRST, _GOOD_SECOND, _GOOD_THIRD, _GOOD_SETTINGS)))
    _check_partition(first, second, _SNIPPET_DIRS)


@pytest.mark.parametrize("first, second", [
    (_GOOD_FIRST.replace("`, `teams` and `pact-sessions`", "` and `teams`"), _GOOD_SECOND),
    (_GOOD_FIRST, _GOOD_SECOND.replace("`pact-telegram`", "`pact-telegram` and `teams`")),
], ids=["pact-sessions unclassified", "teams in both"])
def test_control_partition_rejects_a_wrong_note(first, second):
    """The partition fires on a directory the note leaves out and on one it classifies twice."""
    with pytest.raises(AssertionError):
        _check_partition(first, second, _SNIPPET_DIRS)


def test_control_split_keeps_an_abbreviation_inside_its_sentence():
    first, second, third, settings = _split_note(" ".join(
        (_GOOD_FIRST.replace("so write", "e.g. write"), _GOOD_SECOND, _GOOD_THIRD, _GOOD_SETTINGS)))
    assert first.endswith("as in `Write(//opt/claude/agent-memory/**)`."), first
    assert (second, third, settings) == (_GOOD_SECOND, _GOOD_THIRD, _GOOD_SETTINGS)


def test_control_split_counts_a_backtick_led_fifth_sentence():
    """A fifth sentence led by a backtick is its own sentence, so the four-sentence split rejects it."""
    note = " ".join((_GOOD_FIRST, _GOOD_SECOND, _GOOD_THIRD, _GOOD_SETTINGS, "`CLAUDE_CONFIG_DIR` moves nothing else."))
    with pytest.raises(AssertionError, match="expected exactly four"):
        _split_note(note)


@pytest.mark.parametrize("lines, cause", [
    (["```json", '{"permissions": {}, // comment', "```"], "does not parse"),
    (["```json", '{"permissions": {}}', "```", "```json", '{"permissions": {}}', "```"],
     r"found 2, closing at lines \[3, 6\]"),
    (["```json", '{"env": {}}', "```"], "found 0$"),
], ids=["fence does not parse", "two permission fences", "no permission fence"])
def test_control_permission_block_names_the_cause(lines, cause):
    with pytest.raises(AssertionError, match=cause):
        _permission_block(lines, "synthetic")
