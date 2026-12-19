"""Pins the agent-teams deviation for a shell that cannot reach agent memory.

Two instructions in the "Index upkeep" rule read agent memory from the shell:
the limit count one-liner and the reachability command. On a host whose shell
is sandboxed away from the config directory, either can fail on an absolute
path the file tools reach (does not exist, not a directory, permission denied,
operation not permitted). The deviation sentence tells the agent to skip that
check, keep writing with `Edit`, and report the skip; the next sentence keeps a
wrong or relative path from qualifying; and the limit rule after it decides the
two limits with the file tools once the count is skipped. Without them an agent
reads the shell's error as the truth and stops, or worse, rewrites.

Each arm reads ONE sentence (the one opening with SENTENCE_HEAD) out of the
heading-stripped, backtick- and whitespace-normalized skill text, so a
neighbouring sentence cannot satisfy a phrase that the deviation lost. Each
phrase also carries a word on the near side of its clause, so a "do not" or
"never" inserted in front of the clause breaks the match.
"""

from pathlib import Path

import re

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SKILL = PLUGIN_ROOT / "skills" / "pact-agent-teams" / "SKILL.md"

SENTENCE_HEAD = "If either shell check"
COUNT_ONE_LINER = "print(len(t.encode('utf-16-le'))//2,'units',len(t.splitlines()),'lines')\""
REACHABILITY = "scripts/memory_reachability.py"
PARAGRAPH_END = "If you're working without an assigned task"
UNIT_LIMIT = 25_000
LINE_LIMIT = 200


def _text():
    lines = SKILL.read_text(encoding="utf-8").splitlines()
    body = "\n".join(l for l in lines if not l.lstrip().startswith("#"))
    return " ".join(body.replace("`", "").split())


def _sentence(text):
    start = text.find(SENTENCE_HEAD)
    assert start != -1, f"no deviation sentence opening {SENTENCE_HEAD!r} in {SKILL.name}"
    end = text.find(". ", start)
    return text[start:end + 1 if end != -1 else len(text)]


def _paragraph(text):
    """The deviation paragraph: from SENTENCE_HEAD to the next paragraph's opening."""
    start = text.find(SENTENCE_HEAD)
    assert start != -1, f"no deviation sentence opening {SENTENCE_HEAD!r} in {SKILL.name}"
    end = text.find(PARAGRAPH_END, start)
    assert end != -1, f"no {PARAGRAPH_END!r} after the deviation paragraph"
    return text[start:end]


@pytest.mark.parametrize("phrase", [
    "If either shell check — the limit count above or the reachability command — fails on",
    "fails on an absolute path that the Read or Glob tool reaches, because the shell reports that",
    "reports that the path does not exist,",
    "does not exist, is not a directory,",
    "is not a directory, or that permission is denied or",
    "permission is denied or the operation is not permitted, skip that check,",
    "skip that check, keep making every write with Edit,",
    "Edit, and say in your HANDOFF that the check was skipped.",
], ids=["covers both checks", "only on a path the file tools reach", "cause: does not exist",
        "cause: not a directory", "cause: permission denied", "cause: operation not permitted",
        "writes stay on Edit", "reports the skip"])
def test_deviation_sentence_carries(phrase):
    sentence = _sentence(_text())
    assert phrase in sentence, f"{phrase!r} missing from the deviation sentence: {sentence}"


@pytest.mark.parametrize("phrase", [
    "A failure on a relative path, or on a path the file tools cannot reach either, is not a reason to skip:",
    "is not a reason to skip: correct the path and run the check again.",
], ids=["a wrong path does not qualify", "correct and re-run"])
def test_wrong_path_is_corrected_not_skipped(phrase):
    assert phrase in _paragraph(_text()), f"{phrase!r} missing from the deviation paragraph"


@pytest.mark.parametrize("phrase", [
    "When you skip the limit count, decide the two limits with the file tools instead: "
    "Read the whole index and take N, its last line number.",
    "The line limit binds when N is above 200.",
    "The unit limit cannot bind when Grep on the index, with output_mode count, finds no line "
    "matching .{M,}|[\\x{10000}-\\x{10FFFF}], where M is 25,000 divided by N, rounded down; "
    "otherwise treat it as binding.",
], ids=["decide with the file tools", "line limit", "unit limit"])
def test_skipped_count_has_a_file_tool_limit_rule(phrase):
    assert phrase in _paragraph(_text()), f"{phrase!r} missing from the deviation paragraph"


def _shipped_unit_pattern():
    """The Grep pattern the skill ships, in Python `re` syntax: ripgrep's \\x{HEX} becomes \\U."""
    found = re.search(r"finds no line matching (\S+?), where M is", _paragraph(_text()))
    assert found, "the unit-limit rule no longer names its Grep pattern"
    return re.sub(r"\\x\{([0-9A-Fa-f]+)\}", lambda h: "\\U%08X" % int(h.group(1), 16), found.group(1))


def _rule_says_unit_limit_cannot_bind(index):
    """The shipped rule, executed: N from the line numbers, then its Grep pattern per line."""
    lines = index.split("\n")
    m = UNIT_LIMIT // len(lines)
    pattern = re.compile(_shipped_unit_pattern().replace("{M,}", "{%d,}" % m))
    return not any(pattern.search(line) for line in lines)


def _units(index):
    return len(index.strip().encode("utf-16-le")) // 2


@pytest.mark.parametrize("index", [
    "\n".join(["x" * (UNIT_LIMIT // LINE_LIMIT - 1)] * LINE_LIMIT),
    "\n".join(["—" * (UNIT_LIMIT // 7 - 1)] * 7),
    "\n".join(["a" * 40] * 120 + ["b" * (UNIT_LIMIT // 121 - 1)]),
], ids=["200 full ascii lines", "7 long bmp lines", "one long last line"])
def test_control_rule_is_sound_when_it_says_the_unit_limit_cannot_bind(index):
    """Whenever the rule clears the unit limit, the index really is within it."""
    assert _rule_says_unit_limit_cannot_bind(index), "control index should clear the rule"
    assert _units(index) <= UNIT_LIMIT, _units(index)


def test_control_rule_refuses_an_over_limit_index_of_lines_exactly_m_long():
    """At M code points per line the index is over the limit, so the rule must not clear it."""
    index = "\n".join(["x" * (UNIT_LIMIT // LINE_LIMIT)] * LINE_LIMIT)
    assert _units(index) > UNIT_LIMIT
    assert not _rule_says_unit_limit_cannot_bind(index)


def test_control_astral_clause_is_what_keeps_the_rule_sound():
    """Without the astral clause, M - 1 astral characters per line would double the units."""
    index = "\n".join(["\U0001F600" * (UNIT_LIMIT // 10 - 1)] * 10)
    assert _units(index) > UNIT_LIMIT
    assert not _rule_says_unit_limit_cannot_bind(index)


def test_deviation_follows_both_shell_checks():
    """'the limit count above' only resolves when both checks precede the sentence."""
    text = _text()
    count, reach = text.find(COUNT_ONE_LINER), text.find(REACHABILITY)
    deviation = text.find(SENTENCE_HEAD)
    assert -1 not in (count, reach, deviation), (count, reach, deviation)
    assert count < reach < deviation, (count, reach, deviation)


def test_count_one_liner_takes_the_absolute_index_path():
    """A bare relative `MEMORY.md` resolves against the shell's cwd, not the memory dir."""
    text = _text()
    at = text.find(COUNT_ONE_LINER)
    assert at != -1, "the limit count one-liner is gone"
    assert text[at + len(COUNT_ONE_LINER):].startswith(" '<absolute path of your MEMORY.md index>'"), (
        text[at:at + len(COUNT_ONE_LINER) + 60])
    lead_in = "its argument the absolute path of the MEMORY.md index in the agent-memory directory the platform gave you"
    assert lead_in in text[max(0, at - 400):at], "the count's lead-in no longer names the absolute index path"
