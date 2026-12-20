"""Pins what an agent does when a shell check on agent memory exits non-zero.

Two instructions in the "Index upkeep" rule read agent memory from the shell:
the limit count one-liner and the reachability command. The paragraph opening
with SENTENCE_HEAD has the agent run each exactly as this skill gives it, with
the path written in place of its placeholder and a single quote in it escaped,
and never edit or re-run one that exits non-zero. If either does, the agent reports
the command and its output and, for the rest of its task, does not append to or
roll up the index, keeping each new memory in its leaf file and naming each
such leaf in its HANDOFF as missing from the index. There is
no file-tools route to the index: one arm reds if Glob, Grep, Write, Edit,
"room", "unproven" or "file tools" comes back into the paragraph, and another
if "pending" does.

One arm pins the paragraph's full text sentence by sentence, split at every
". ", so a sentence added, removed, moved or reworded, whatever its case, and a
clause spliced inside a pinned sentence each red it; a second pins the whole
source line and checks that the line above it is blank, so text added before
the paragraph's opening, on its line or the line above, reds too.

Phrase arms read the paragraph after stripping headings and backticks and
collapsing whitespace, and each binds a word on the near side of its clause,
so an inserted "do not" or "never" breaks the match as a deletion does. One
arm runs the limit count in bash on a path holding a quote, filled by the
paragraph's own quoting rule; another checks that the reachability command
single-quotes its directory placeholder.
"""

import re
import shlex
import subprocess
from pathlib import Path

import pytest

from helpers import CHILD_PYTHON

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SKILL = PLUGIN_ROOT / "skills" / "pact-agent-teams" / "SKILL.md"

SENTENCE_HEAD = "Run each shell check exactly as"
SCOPED_HEAD = "Run each shell check exactly as this skill gives it,"
COUNT_ONE_LINER = "print(len(t.encode('utf-16-le'))//2,'units',len(t.splitlines()),'lines')\""
REACHABILITY = "scripts/memory_reachability.py"
PARAGRAPH_END = "If you're working without an assigned task"


def _raw():
    return SKILL.read_text(encoding="utf-8")


def _text():
    lines = _raw().splitlines()
    body = "\n".join(l for l in lines if not l.lstrip().startswith("#"))
    return " ".join(body.replace("`", "").split())


def _paragraph(text):
    """The shell-check paragraph: from SENTENCE_HEAD to the next paragraph's opening."""
    start = text.find(SENTENCE_HEAD)
    assert start != -1, f"no fallback paragraph opening {SENTENCE_HEAD!r} in {SKILL.name}"
    end = text.find(PARAGRAPH_END, start)
    assert end != -1, f"no {PARAGRAPH_END!r} after the fallback paragraph"
    return text[start:end]


def _raw_paragraph():
    """The shell-check paragraph with its backticks, as its source line."""
    hits = [l for l in _raw().splitlines() if l.startswith(SENTENCE_HEAD)]
    assert len(hits) == 1, f"expected one line opening {SENTENCE_HEAD!r}, found {len(hits)}"
    return hits[0]


# The paragraph, sentence by sentence, exactly as shipped once backticks are stripped and whitespace
# collapsed. A sentence added, removed, moved or reworded, of any case, and a clause spliced inside
# one, each change this tuple.
SENTENCES = (
    "Run each shell check exactly as this skill gives it, with the path written in place of its "
    "placeholder and each ' in that path written as '\\'', and never edit or re-run one that exits "
    "non-zero.",
    "If either check exits non-zero, report the command and its output in your HANDOFF and, for the rest of your "
    "task, do not append to or roll up the index: keep each new memory in its leaf file and name each "
    "such leaf in your HANDOFF as missing from the index.",
)


@pytest.mark.parametrize("phrase", [
    "Run each shell check exactly as this skill gives it, with the path written in place of its placeholder",
    "and each ' in that path written as '\\'',",
    "and never edit or re-run one that exits non-zero.",
    "If either check exits non-zero, report the command and its output in your HANDOFF",
    "and, for the rest of your task, do not append to or roll up the index:",
    "the index: keep each new memory in its leaf file",
    "leaf file and name each such leaf in your HANDOFF as missing from the index.",
], ids=["C39 placeholder filled in", "C41 quote in the path escaped", "Q1 never edit or re-run a check that exits non-zero",
        "F1 a non-zero exit of either check is reported", "F2 no append and no roll-up for the rest of the task",
        "F3 each new memory stays in its leaf file", "F4 each such leaf named as missing from the index"])
def test_fallback_paragraph_carries(phrase):
    paragraph = _paragraph(_text())
    assert phrase in paragraph, f"{phrase!r} missing from the shell-check paragraph: {paragraph}"


@pytest.mark.parametrize("token", [
    "does not exist, is not a directory", "permission is denied", "operation is not permitted",
    "test -d", "&&", "||", "In every other case",
    "find '", "find output", "correct it", "run it again", "skip both shell checks", "fails", "failed", "pending",
])
def test_fallback_paragraph_avoids(token):
    """No error-text trigger, no shell probe, no diagnosing or re-running a check that exited non-zero, and
    no undefined "fails" in place of the exit status, and no "pending" pointer that nothing ever adds."""
    assert token not in _paragraph(_text()), f"{token!r} is back in the shell-check paragraph"


@pytest.mark.parametrize("token", ["Glob", "Grep", "Write", "Edit", "room", "unproven", "file tools"])
def test_fallback_paragraph_names_no_file_tools_route(token):
    """A failed check ends in a report and a leaf named as missing; no file tool decides or writes the index."""
    assert token not in _paragraph(_text()), f"{token!r}: a file-tools route is back in the shell-check paragraph"


def _sentences(paragraph):
    """Split at every ". ", whatever the next character, so a lowercase-led sentence is its own."""
    return re.split(r"(?<=\.) ", paragraph.strip())


def test_paragraph_is_exactly_the_pinned_sentences():
    found, pinned = _sentences(_paragraph(_text())), list(SENTENCES)
    for at, (got, want) in enumerate(zip(found, pinned)):
        assert got == want, f"shell-check sentence {at + 1} changed:\n  found  {got!r}\n  pinned {want!r}"
    assert len(found) == len(pinned), (
        f"the shell-check paragraph has {len(found)} sentences, pinned {len(pinned)}; "
        f"the extra or missing ones: {found[len(pinned):] or pinned[len(found):]}")


def test_paragraph_line_is_exactly_the_pinned_sentences():
    """The whole source line equals the pins, and the line above it is blank, so no text before the
    opening the paragraph arm starts at can join the paragraph, on its line or the one above."""
    paragraph = _raw_paragraph()
    assert " ".join(paragraph.replace("`", "").split()) == " ".join(SENTENCES), paragraph
    lines = _raw().splitlines()
    above = lines[lines.index(paragraph) - 1]
    assert above.strip() == "", f"the line above the shell-check paragraph joins it: {above!r}"

def test_deviation_follows_both_shell_checks():
    """'either check' only resolves when both checks precede the paragraph."""
    text = _text()
    count, reach = text.find(COUNT_ONE_LINER), text.find(REACHABILITY)
    deviation = text.find(SENTENCE_HEAD)
    assert -1 not in (count, reach, deviation), (count, reach, deviation)
    assert count < reach < deviation, (count, reach, deviation)


def test_run_as_given_is_scoped_to_the_forms_this_skill_gives():
    """Sentence 1 holds the agent to the forms this skill writes, the reachability command without
    --emit-edit among them, so the paragraph must open with those scope words."""
    first = _sentences(_paragraph(_text()))[0]
    assert first.startswith(SCOPED_HEAD), f"sentence 1 lost its scope: {first!r}"


def test_reachability_command_quotes_its_directory():
    """The quoting rule only holds if the placeholder sits inside single quotes."""
    assert "memory_reachability.py\" '<your agent-memory directory>' --emit-edit" in _text(), (
        "the reachability command no longer single-quotes its directory placeholder")


def test_count_one_liner_runs_on_a_path_holding_a_quote(tmp_path):
    """C41: fill the limit count's placeholder by the paragraph's own quoting rule and run it in a
    shell on an index whose path holds a single quote; it must count that index."""
    escape = re.search(r"each `'` in that path written as `([^`]+)`", _raw_paragraph())
    assert escape, "the paragraph no longer says how to write a single quote in the path"
    found = re.search(r"`(python3 -c \"[^\"]+\" )'<absolute path of your MEMORY.md index>'`", _raw())
    assert found, "the limit count one-liner is gone"
    index = tmp_path / "it's memory" / "MEMORY.md"
    index.parent.mkdir()
    body = "# Index\n- one\n"
    index.write_text(body, encoding="utf-8")
    command = found.group(1).replace("python3", shlex.quote(CHILD_PYTHON), 1)
    command += "'" + str(index).replace("'", escape.group(1)) + "'"
    result = subprocess.run(["bash", "-c", command], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0 and result.stdout.split() == [str(len(body.strip())), "units", "2", "lines"], (
        command, result.returncode, result.stdout, result.stderr)


def test_count_one_liner_takes_the_absolute_index_path():
    """A bare relative `MEMORY.md` resolves against the shell's cwd, not the memory dir."""
    text = _text()
    at = text.find(COUNT_ONE_LINER)
    assert at != -1, "the limit count one-liner is gone"
    assert text[at + len(COUNT_ONE_LINER):].startswith(" '<absolute path of your MEMORY.md index>'"), (
        text[at:at + len(COUNT_ONE_LINER) + 60])
    lead_in = "its argument the absolute path of the MEMORY.md index in the agent-memory directory the platform gave you"
    assert lead_in in text[max(0, at - 400):at], "the count's lead-in no longer names the absolute index path"
