"""Pins the agent-teams instruction to run its two agent-memory shell checks exactly as given.

Two instructions in the "Index upkeep" rule read agent memory from the shell:
the limit count one-liner and the reachability command. The paragraph opening
with SENTENCE_HEAD tells the agent to run both exactly as this skill gives them,
with the path written in place of its placeholder and each single quote in it
written as '\''. One arm pins that paragraph's source line whole, raw and
verbatim with backticks kept, and checks that the line above it is blank, so a
sentence added, removed or reworded, an inserted "do not", a backtick change and
text joined from the line above each red it.

The rule names no outcome for a check that exits non-zero. One arm reads the
whole Index upkeep rule, from RULE_HEAD to the next paragraph's opening, and
reds if the removed routing ("exits non-zero", "do not append to or roll up",
"missing from the index", "pending") comes back anywhere in it. The other arms
check text outside the pinned line: both commands precede the paragraph, the
reachability command single-quotes its directory placeholder, the limit count
takes the absolute index path, and the limit count, filled by the paragraph's
own quoting rule, runs in bash on an index path holding a quote.
"""

import re
import shlex
import subprocess
from pathlib import Path

import pytest

from helpers import CHILD_PYTHON

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SKILL = PLUGIN_ROOT / "skills" / "pact-agent-teams" / "SKILL.md"

RULE_HEAD = "Index upkeep — pointers go in the head"
SENTENCE_HEAD = "Run the limit count and the reachability command exactly as"
COUNT_ONE_LINER = "print(len(t.encode('utf-16-le'))//2,'units',len(t.splitlines()),'lines')\""
REACHABILITY = "scripts/memory_reachability.py"
PARAGRAPH_END = "If you're working without an assigned task"
# The shell-check paragraph's source line, verbatim.
PARAGRAPH_LINE = (
    "Run the limit count and the reachability command exactly as this skill gives them"
    ", with the path written in place of its placeholder and each `'` in that path written as `'\\''`."
)


def _raw():
    return SKILL.read_text(encoding="utf-8")


def _text():
    lines = _raw().splitlines()
    body = "\n".join(l for l in lines if not l.lstrip().startswith("#"))
    return " ".join(body.replace("`", "").split())


def _raw_paragraph():
    """The shell-check paragraph with its backticks, as its source line."""
    hits = [l for l in _raw().splitlines() if l.startswith(SENTENCE_HEAD)]
    assert len(hits) == 1, f"expected one line opening {SENTENCE_HEAD!r}, found {len(hits)}"
    return hits[0]


def _index_upkeep_rule(text):
    """The whole Index upkeep rule: from RULE_HEAD to the next paragraph's opening."""
    start = text.find(RULE_HEAD)
    assert start != -1, f"no {RULE_HEAD!r} rule in {SKILL.name}"
    end = text.find(PARAGRAPH_END, start)
    assert end != -1, f"no {PARAGRAPH_END!r} after the Index upkeep rule"
    return text[start:end]


def test_paragraph_line_is_exactly_the_pinned_line():
    """The whole source line, backticks kept, and a blank line above it, so no text joins the paragraph."""
    paragraph = _raw_paragraph()
    assert paragraph == PARAGRAPH_LINE, (
        f"the shell-check paragraph changed:\n  found  {paragraph!r}\n  pinned {PARAGRAPH_LINE!r}")
    lines = _raw().splitlines()
    above = lines[lines.index(paragraph) - 1]
    assert above.strip() == "", f"the line above the shell-check paragraph joins it: {above!r}"


@pytest.mark.parametrize("token", ["exits non-zero", "do not append to or roll up", "missing from the index", "pending"])
def test_index_upkeep_rule_names_no_failed_check_routing(token):
    """The failed-check rule is cut: no paragraph of the Index upkeep rule routes a non-zero exit, stops appends
    or roll-ups, or names a leaf as missing from the index or pending."""
    assert token not in _index_upkeep_rule(_text()), f"{token!r}: failed-check routing is back in the Index upkeep rule"


def test_paragraph_follows_both_shell_checks():
    """'the limit count and the reachability command' only resolves when both commands precede the paragraph."""
    text = _text()
    count, reach = text.find(COUNT_ONE_LINER), text.find(REACHABILITY)
    paragraph = text.find(SENTENCE_HEAD)
    assert -1 not in (count, reach, paragraph), (count, reach, paragraph)
    assert count < reach < paragraph, (count, reach, paragraph)


def test_reachability_command_quotes_its_directory():
    """The quoting rule only holds if the placeholder sits inside single quotes."""
    assert "memory_reachability.py\" '<your agent-memory directory>' --emit-edit" in _text(), (
        "the reachability command no longer single-quotes its directory placeholder")


def test_count_one_liner_runs_on_a_path_holding_a_quote(tmp_path):
    """Fill the limit count's placeholder by the paragraph's own quoting rule and run it in a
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
