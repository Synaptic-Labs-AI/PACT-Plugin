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

The snippet is read as parsed JSON, never as line text. The classification arms
read the note's directory lists from its backticked names: the relocation clause
of the first sentence, ahead of its allow-rule form, and the second sentence.
The partition arm ties the two together: every `~/.claude/<dir>`
the snippet names must be classified by the note exactly once. The code arm
ties the classification to the resolvers, so a code change that moves one of
these paths reds here. The relocation wording, the allow-rule form, the
session-tracking and settings-file sentences and the host requirement's last
sentence are phrase pins; the note is split into exactly four sentences, and
its whole line is pinned verbatim beside them.
"""

import importlib.util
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
# A sentence ends at a period followed by whitespace and an uppercase letter or a backtick, so
# an abbreviation such as "e.g. the" stays inside its sentence and a backtick-led sentence is its own.
SENTENCE_BREAK = re.compile(r"(?<=\.)\s+(?=[A-Z`])")
# The note's first sentence ends on an allow-rule form whose backticked spans are not directory names.
ALLOW_RULE_CLAUSE = ", and in an `allow` rule"
HOST_LAST = "not the shell. On a host whose shell cannot reach it, the handoff harvest refuses and says why."
# Each README's config-dir note line, verbatim: a sentence added, removed or reworded, whatever it starts
# with, reds the whole-line arm.
NOTE_LINE = (
    "> **Note:** If you set `CLAUDE_CONFIG_DIR`, the `agent-memory`, `teams` and `pact-sessions`"
    " entries above mean those directories inside `$CLAUDE_CONFIG_DIR`, so write those entries with that directory in place of `~/.claude`"
    ", and in an `allow` rule start an absolute path with `//`, as in `Write(//opt/claude/agent-memory/**)`. "
    "The `pact-memory` and `pact-telegram` rules keep `~/.claude` either way, because PACT's memory database and Telegram config live under your home directory by default, and `CLAUDE_CONFIG_DIR` does not move them. "
    "PACT's hooks also keep session tracking in `pact-memory/session-tracking` inside the config directory, which needs no permission rule. "
    "With `CLAUDE_CONFIG_DIR` set, the global settings file is `$CLAUDE_CONFIG_DIR/settings.json`."
)


def _lines(path):
    if not path.exists():
        if PLUGIN_ROOT.name == "pact-plugin":
            pytest.fail(f"{path} is missing from the checkout")
        pytest.skip(f"{path.name} is not shipped in this layout")
    return path.read_text(encoding="utf-8").splitlines()


def _phrase(text):
    """Strip backticks and collapse whitespace, on both sides of a phrase match."""
    return " ".join(text.replace("`", "").split())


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


def _check_relocated(first):
    assert "entries above mean those directories inside $CLAUDE_CONFIG_DIR" in _phrase(first), first
    assert "so write those entries with that directory in place of ~/.claude" in _phrase(first), first
    assert ("in place of ~/.claude, and in an allow rule start an absolute path with //, "
            "as in Write(//opt/claude/agent-memory/**).") in _phrase(first), first
    assert _relocated_names(first) == RELOCATED, (
        f"the note relocates {sorted(_relocated_names(first))}; only {sorted(RELOCATED)} follow "
        f"$CLAUDE_CONFIG_DIR. {sorted(HOME_PINNED)} are home-pinned in code."
    )


def _check_settings_file(settings):
    assert "With CLAUDE_CONFIG_DIR set, the global settings file is $CLAUDE_CONFIG_DIR/settings.json." in _phrase(
        settings), settings


def _check_home_pinned(second):
    assert "rules keep ~/.claude either way" in _phrase(second), second
    assert _names(second) == HOME_PINNED, sorted(_names(second))


def _check_partition(first, second, snippet_dirs):
    relocated, pinned = _relocated_names(first), _names(second)
    assert not relocated & pinned, sorted(relocated & pinned)
    assert relocated | pinned == snippet_dirs, (
        f"the snippet names {sorted(snippet_dirs)}; the note classifies "
        f"{sorted(relocated | pinned)}. A directory the note does not classify leaves "
        f"a relocated install guessing which rule to rewrite."
    )


def _check_session_tracking(third):
    phrase = ("PACT's hooks also keep session tracking in pact-memory/session-tracking "
              "inside the config directory, which needs no permission rule.")
    assert phrase in _phrase(third), third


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
def test_note_relocates_exactly_the_config_dir_entries(readme):
    first, _, _, _ = _note_sentences(_lines(readme))
    _check_relocated(first)


@pytest.mark.parametrize("readme", READMES, ids=ids)
def test_note_names_the_relocated_settings_file(readme):
    _, _, _, settings = _note_sentences(_lines(readme))
    _check_settings_file(settings)


@pytest.mark.parametrize("readme", READMES, ids=ids)
def test_note_keeps_the_home_pinned_entries_under_home(readme):
    _, second, _, _ = _note_sentences(_lines(readme))
    _check_home_pinned(second)


@pytest.mark.parametrize("readme", READMES, ids=ids)
def test_note_classifies_every_snippet_directory_once(readme):
    lines = _lines(readme)
    data, _ = _permission_block(lines, readme.name)
    first, second, _, _ = _note_sentences(lines)
    _check_partition(first, second, _snippet_dirs(data))


@pytest.mark.parametrize("readme", READMES, ids=ids)
def test_note_says_session_tracking_follows_the_config_dir(readme):
    _, _, third, _ = _note_sentences(_lines(readme))
    _check_session_tracking(third)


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
    import shared.cloud_roster as cloud_roster
    import shared.pact_context as pact_context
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


@pytest.mark.parametrize("readme", READMES, ids=ids)
def test_host_requirement_names_the_shell_and_the_file_tools(readme):
    _, host = _blockquote(_lines(readme), HOST_HEAD)
    text = _phrase(host)
    for phrase in ("Host requirement:** the host's shell must be able to reach the Claude config directory",
                   "(~/.claude, or $CLAUDE_CONFIG_DIR when set), including its agent-memory, teams, tasks "
                   "and pact-sessions directories, because PACT's instructions read those "
                   "from the shell.",
                   "Agent-memory writes use the file tools, not the shell."):
        assert phrase in text, f"{phrase!r} missing from: {text}"


@pytest.mark.parametrize("readme", READMES, ids=ids)
def test_host_requirement_ends_on_the_harvest_refusal(readme):
    """The requirement's last sentence, verbatim, bound to the end of the sentence before it and to the end of
    the line, so a deletion, an inserted "do not" or an appended sentence each red it."""
    _, host = _blockquote(_lines(readme), HOST_HEAD)
    text = _phrase(host)
    assert text.endswith(HOST_LAST), f"the host requirement no longer ends {HOST_LAST!r}: {text}"


@pytest.mark.parametrize("readme", READMES, ids=ids)
@pytest.mark.parametrize("token", [
    "exits non-zero", "shell check on agent memory", "names each new memory", "named in", "instead of adding it",
    "out of the index", "until someone adds its pointer", "pending",
])
def test_host_requirement_carries_no_failed_check_rule(readme, token):
    """The failed-check rule is cut: the host requirement no longer says what an agent does after a shell check
    exits non-zero, and no memory is named in the handoff, kept out of the index or pending."""
    _, host = _blockquote(_lines(readme), HOST_HEAD)
    assert token not in _phrase(host), f"{token!r}: the removed failed-check rule is back in: {host}"


@pytest.mark.parametrize("readme", READMES, ids=ids)
def test_note_line_is_exactly_the_pinned_line(readme):
    """C78: the whole note line, backticks kept, so a fifth sentence of any lead character reds here."""
    _, note = _blockquote(_lines(readme), NOTE_HEAD)
    assert note == NOTE_LINE, f"{readme.name}: the config-dir note line changed:\n  found  {note!r}\n  pinned {NOTE_LINE!r}"


def test_both_readmes_carry_the_same_note_and_requirement():
    texts = [[_blockquote(_lines(r), h)[1] for h in (NOTE_HEAD, HOST_HEAD)] for r in READMES]
    assert texts[0] == texts[1], "the two READMEs' config-dir note or host requirement differ"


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
_SNIPPET_DIRS = RELOCATED | HOME_PINNED


def test_control_good_note_passes_every_check():
    first, second, third, settings = _split_note(" ".join((_GOOD_FIRST, _GOOD_SECOND, _GOOD_THIRD, _GOOD_SETTINGS)))
    _check_relocated(first)
    _check_settings_file(settings)
    _check_home_pinned(second)
    _check_partition(first, second, _SNIPPET_DIRS)
    _check_session_tracking(third)


@pytest.mark.parametrize("first, second, failing", [
    (_GOOD_FIRST.replace("`teams` and `pact-sessions`", "`teams`, `pact-sessions`, `pact-memory` and `pact-telegram`"),
     "Nothing keeps `~/.claude`.", ("relocated", "home-pinned")),
    (_GOOD_FIRST.replace("`, `teams` and `pact-sessions`", "` and `teams`"), _GOOD_SECOND, ("relocated", "partition")),
    (_GOOD_FIRST, _GOOD_SECOND.replace("`pact-telegram`", "`pact-telegram` and `teams`"), ("home-pinned", "partition")),
    (_GOOD_FIRST.replace("entries above mean", "entries above do not mean"), _GOOD_SECOND, ("relocated",)),
    (_GOOD_FIRST, _GOOD_SECOND.replace("rules keep", "rules do not keep"), ("home-pinned",)),
    (_GOOD_FIRST.replace("so write those entries", "so write their rules"), _GOOD_SECOND, ("relocated",)),
    (_GOOD_FIRST.replace("`//`, as in `Write(//", "`/`, as in `Write(/"), _GOOD_SECOND, ("relocated",)),
    (_GOOD_FIRST.replace("rule start", "rule do not start"), _GOOD_SECOND, ("relocated",)),
], ids=["all five relocated", "pact-sessions unclassified", "teams in both", "relocation negated",
        "home pin negated", "rules instead of entries", "allow-rule form single slash", "allow-rule form negated"])
def test_control_checks_reject_a_wrong_note(first, second, failing):
    """Each shipped check fires on the wrong notes it exists for, and only the ones named."""
    checks = {"relocated": lambda: _check_relocated(first),
              "home-pinned": lambda: _check_home_pinned(second),
              "partition": lambda: _check_partition(first, second, _SNIPPET_DIRS)}
    for name, check in checks.items():
        if name in failing:
            with pytest.raises(AssertionError):
                check()
        else:
            check()


@pytest.mark.parametrize("third", [
    _GOOD_THIRD.replace("hooks also keep", "hooks do not keep"),
    _GOOD_THIRD.replace("which needs no permission rule", "which needs a permission rule"),
    _GOOD_THIRD.replace(", which needs no permission rule", ""),
], ids=["tracking negated", "rule needed", "rule clause deleted"])
def test_control_session_tracking_check_rejects_a_wrong_sentence(third):
    with pytest.raises(AssertionError):
        _check_session_tracking(third)


@pytest.mark.parametrize("settings", [
    _GOOD_SETTINGS.replace("`$CLAUDE_CONFIG_DIR/settings.json`", "`~/.claude/settings.json`"),
    _GOOD_SETTINGS.replace("settings file is", "settings file is not"),
], ids=["home settings file", "settings file negated"])
def test_control_settings_file_check_rejects_a_wrong_sentence(settings):
    with pytest.raises(AssertionError):
        _check_settings_file(settings)


def test_control_split_keeps_an_abbreviation_inside_its_sentence():
    first, second, third, settings = _split_note(" ".join(
        (_GOOD_FIRST.replace("so write", "e.g. write"), _GOOD_SECOND, _GOOD_THIRD, _GOOD_SETTINGS)))
    assert first.endswith("as in `Write(//opt/claude/agent-memory/**)`."), first
    assert (second, third, settings) == (_GOOD_SECOND, _GOOD_THIRD, _GOOD_SETTINGS)


def test_control_split_counts_a_backtick_led_fifth_sentence():
    """C78: a fifth sentence led by a backtick is its own sentence, so the four-sentence split rejects it."""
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
