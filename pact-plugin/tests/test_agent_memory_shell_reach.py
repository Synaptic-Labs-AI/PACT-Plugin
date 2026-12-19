"""Pins the agent-teams deviation for a shell that cannot reach agent memory.

Two instructions in the "Index upkeep" rule read agent memory from the shell:
the limit count one-liner and the reachability command. On a host whose shell
is sandboxed away from the config directory, either can fail on a path the
shell cannot reach (does not exist, not a directory, permission denied) while
the file tools reach the agent-memory directory. The deviation sentence tells
the agent to skip that check, keep writing with `Edit`, and report the skip.
Without it an agent reads the shell's error as the truth and stops, or worse,
rewrites.

Each arm reads ONE sentence (the one opening with SENTENCE_HEAD) out of the
heading-stripped, backtick- and whitespace-normalized skill text, so a
neighbouring sentence cannot satisfy a phrase that the deviation lost. Each
phrase also carries a word on the near side of its clause, so a "do not" or
"never" inserted in front of the clause breaks the match.
"""

from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SKILL = PLUGIN_ROOT / "skills" / "pact-agent-teams" / "SKILL.md"

SENTENCE_HEAD = "If either shell check"
COUNT_ONE_LINER = "print(len(t.encode('utf-16-le'))//2,'units',len(t.splitlines()),'lines')\""
REACHABILITY = "scripts/memory_reachability.py"


def _text():
    lines = SKILL.read_text(encoding="utf-8").splitlines()
    body = "\n".join(l for l in lines if not l.lstrip().startswith("#"))
    return " ".join(body.replace("`", "").split())


def _sentence(text):
    start = text.find(SENTENCE_HEAD)
    assert start != -1, f"no deviation sentence opening {SENTENCE_HEAD!r} in {SKILL.name}"
    end = text.find(". ", start)
    return text[start:end + 1 if end != -1 else len(text)]


@pytest.mark.parametrize("phrase", [
    "If either shell check — the limit count above or the reachability command — fails because",
    "the reachability command — fails because the shell cannot reach a path it needs (it reports that",
    "(it reports that the path does not exist,",
    "does not exist, is not a directory,",
    "is not a directory, or that permission is denied)",
    "permission is denied) while your file tools reach the agent-memory directory the platform gave you, "
    "skip that check,",
    "skip that check, keep making every write with Edit,",
    "Edit, and say in your HANDOFF that the check was skipped.",
], ids=["covers both checks", "skip on an unreachable path", "cause: does not exist",
        "cause: not a directory", "cause: permission denied", "file tools still reach it",
        "writes stay on Edit", "reports the skip"])
def test_deviation_sentence_carries(phrase):
    sentence = _sentence(_text())
    assert phrase in sentence, f"{phrase!r} missing from the deviation sentence: {sentence}"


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
