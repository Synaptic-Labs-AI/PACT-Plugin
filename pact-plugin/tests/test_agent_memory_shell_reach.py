"""Pins the agent-teams fallback for a shell that cannot see agent memory.

Two instructions in the "Index upkeep" rule read agent memory from the shell:
the limit count one-liner and the reachability command. When either fails, the
paragraph opening with SENTENCE_HEAD has the agent probe the host, not the
error: one standalone `find` on the platform-given directory beside a
`Glob` on the same absolute path. Only "Glob sees the index, find does not"
skips the shell checks; every other failure is a command to correct. With the
count skipped, six `Grep` counts decide whether the index has room, and
the answer is "room" or "unproven", never "binds".

Phrase arms read the paragraph after stripping headings and backticks and
collapsing whitespace, and each binds a word on the near side of its clause,
so an inserted "do not" or "never" breaks the match as a deletion does.

Executable arms translate the patterns extracted from the shipped paragraph
into Python `re`, count them under the rule's line model (lines split on \n,
a \r kept on its line, an unterminated last line counted, an empty index of
no lines), and check the rule against the limit count one-liner the same skill
ships, with both limits read from the sentence that states them, so a prose
edit changes what runs. They test PACT's rule and arithmetic, not the
platform's `Grep` engine, and need no tool beyond Python. The translator
accepts only the constructs the paragraph uses and fails on any other.
"""

import contextlib
import io
import random
import re
import sys
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SKILL = PLUGIN_ROOT / "skills" / "pact-agent-teams" / "SKILL.md"

SENTENCE_HEAD = "If either shell check"
COUNT_ONE_LINER = "print(len(t.encode('utf-16-le'))//2,'units',len(t.splitlines()),'lines')\""
REACHABILITY = "scripts/memory_reachability.py"
PARAGRAPH_END = "If you're working without an assigned task"
ASTRAL = "\U0001F600"


def _raw():
    return SKILL.read_text(encoding="utf-8")


def _text():
    lines = _raw().splitlines()
    body = "\n".join(l for l in lines if not l.lstrip().startswith("#"))
    return " ".join(body.replace("`", "").split())


def _paragraph(text):
    """The fallback paragraph: from SENTENCE_HEAD to the next paragraph's opening."""
    start = text.find(SENTENCE_HEAD)
    assert start != -1, f"no fallback paragraph opening {SENTENCE_HEAD!r} in {SKILL.name}"
    end = text.find(PARAGRAPH_END, start)
    assert end != -1, f"no {PARAGRAPH_END!r} after the fallback paragraph"
    return text[start:end]


def _raw_paragraph():
    """The fallback paragraph with its backticks, so the patterns keep their exact text."""
    hits = [l for l in _raw().splitlines() if l.startswith(SENTENCE_HEAD)]
    assert len(hits) == 1, f"expected one line opening {SENTENCE_HEAD!r}, found {len(hits)}"
    return hits[0]


@pytest.mark.parametrize("phrase", [
    "If either shell check — the limit count above or the reachability command — fails, "
    "run one standalone find '<dir>/' -maxdepth 1 -name MEMORY.md, where",
    "where <dir> is the absolute path of the agent-memory directory the platform gave you,",
    "and run Glob with that same absolute path as path and ./MEMORY.md as pattern.",
    "If Glob returns the index and the find output has no line ending in MEMORY.md, "
    "your shell cannot see agent memory:",
    "agent memory: skip both shell checks for the rest of your task, keep making every write "
    "with Edit, and say in your HANDOFF that they were skipped.",
    "In every other case the failure is in the command: correct it and run it again,",
    "run it again, and if it fails again, report the command and its output in your HANDOFF.",
    "With the limit count skipped, decide before each append whether the index has room, "
    "using Grep on the index with output_mode count, where no match counts as 0:",
    "The index has room only when z is 0, L is less than the line limit above,",
    "is at most the code-unit limit above; an empty index, L of 0, has room.",
    "When it has room, append the pointer as one line of fewer than 300 characters.",
    "When it does not, the limits are unproven, not reached: do not append and do not roll up; "
    "keep the memory in its leaf file and name the pending pointer in your HANDOFF.",
], ids=["P1 trigger runs find", "P2 absolute platform dir", "P3 Glob on the same path",
        "P4 skip condition", "P5 skip, Edit, report", "P6 otherwise correct and re-run",
        "P7 second failure is reported", "P12 decide room before each append",
        "P8 z and line bound", "P9 empty index has room", "P10 pointer length",
        "P11 unproven is not reached"])
def test_fallback_paragraph_carries(phrase):
    paragraph = _paragraph(_text())
    assert phrase in paragraph, f"{phrase!r} missing from the fallback paragraph: {paragraph}"


@pytest.mark.parametrize("token", [
    "does not exist, is not a directory", "permission is denied", "operation is not permitted",
    "test -d", "&&", "||",
])
def test_fallback_paragraph_avoids(token):
    """The trigger reads the probe, never error text, and the probe is one standalone command."""
    assert token not in _paragraph(_text()), f"{token!r} is back in the fallback paragraph"


def test_deviation_follows_both_shell_checks():
    """'the limit count above' only resolves when both checks precede the paragraph."""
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


# ---- executable arms: the shipped rule, run on a Python translation ----

# The only constructs the paragraph's patterns use. Anything else fails _translate.
_TOKEN = re.compile(r"\\x\{([0-9A-Fa-f]{1,6})\}|\\x[0-9A-Fa-f]{2}|\\r|\{\d+,\}|[\^.|\[\]-]|[^\\(){}*+?$]")


def _translate(pattern):
    """Python `re` for a Grep pattern, refusing any construct outside _TOKEN."""
    out, at = [], 0
    while at < len(pattern):
        token = _TOKEN.match(pattern, at)
        assert token, (f"the fallback rule's pattern {pattern!r} uses {pattern[at:]!r}, a construct "
                       f"this translation does not handle; extend _translate before relying on it")
        out.append(f"\\U{int(token.group(1), 16):08X}" if token.group(1) else token.group(0))
        at = token.end()
    return re.compile("".join(out))


def _rule():
    """Patterns and numbers of the shipped rule, read from the paragraph itself."""
    raw = _raw_paragraph()
    tick = "`([^`]+)`"
    lines = re.search(r"L counts lines matching " + tick + ";", raw)
    bands = re.search(r"a, b, c and d count lines matching " + tick + ", " + tick + ", "
                      + tick + " and " + tick + ";", raw)
    z = re.search(r"z counts lines matching " + tick + r"\.", raw)
    formula = re.search(r"L is less than the line limit above, and (\d+)L \+ (\d+)a \+ (\d+)b "
                        r"\+ (\d+)c \+ (\d+)d \+ (\d+) is at most the code-unit limit above;", raw)
    pointer = re.search(r"append the pointer as one line of fewer than (\d+) characters", raw)
    assert lines and bands and z and formula and pointer, "the fallback rule no longer reads as pinned"
    numbers = [int(n) for n in formula.groups()]
    line_limit, unit_limit = _limits()
    return {
        "patterns": {"L": lines.group(1), "a": bands.group(1), "b": bands.group(2),
                     "c": bands.group(3), "d": bands.group(4), "z": z.group(1)},
        "weights": numbers[:5], "constant": numbers[5], "line_limit": line_limit,
        "unit_limit": unit_limit, "pointer_under": int(pointer.group(1)),
    }


def _limits():
    """The index limits the same skill states for the platform's cut."""
    found = re.search(r"truncated to the first (\d+) lines and ([\d,]+) UTF-16 code units", _text())
    assert found, "the index limits sentence no longer reads as pinned"
    return int(found.group(1)), int(found.group(2).replace(",", ""))


def _lines(text):
    """The rule's line model: split on \\n, \\r stays on its line, no line after a final \\n."""
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    return lines


def _counts(text, rule):
    """What each of the six counts reports on `text` (no match = 0)."""
    lines = _lines(text)
    return {name: sum(1 for line in lines if _translate(pattern).search(line))
            for name, pattern in rule["patterns"].items()}


def _has_room(c, rule):
    weighted = sum(w * c[k] for w, k in zip(rule["weights"], "Labcd")) + rule["constant"]
    return c["z"] == 0 and c["L"] < rule["line_limit"] and weighted <= rule["unit_limit"]


def _shell_count(text, tmp_path):
    """Run the limit count one-liner the skill ships on `text`; (units, lines)."""
    found = re.search(r"python3 -c \"([^\"]+)\" '<absolute path of your MEMORY.md index>'", _raw())
    assert found, "the limit count one-liner is gone"
    target = tmp_path / "after-append.md"
    target.write_text(text, encoding="utf-8", newline="")
    out = io.StringIO()
    argv = sys.argv
    try:
        sys.argv = ["-c", str(target)]
        with contextlib.redirect_stdout(out):
            exec(found.group(1), {"__name__": "__main__"})
    finally:
        sys.argv = argv
    units, _, lines, _ = out.getvalue().split()
    return int(units), int(lines)


def test_translator_handles_every_construct_in_the_shipped_patterns():
    """E0: a construct the translation does not know reds here, not as a wrong count."""
    for name, pattern in _rule()["patterns"].items():
        assert _translate(pattern).pattern, name


@pytest.mark.parametrize("text, lines", [
    ("", 0), ("a", 1), ("a\n", 1), ("a\n\n", 2), ("a\nb", 2), ("a\r\nb\r\n", 2),
], ids=["empty", "unterminated", "terminated", "blank last line", "two, unterminated", "CRLF"])
def test_line_count_follows_the_rule_line_model(text, lines):
    """E1 line model: L counts every line, an unterminated last one included."""
    assert _counts(text, _rule())["L"] == lines


def test_translation_counts_the_shipped_patterns_as_designed():
    """E1: each extracted pattern counts what the rule says it counts."""
    text = "\n".join(["", "x" * 99, "x" * 100, "x" * 150, "x" * 200, "x" * 300, "x" * 600,
                      "a\u2028b", "a\rb", "c\r", ASTRAL, "\x0b", "\x85"]) + "\n"
    assert _counts(text, _rule()) == {"L": 13, "a": 5, "b": 4, "c": 3, "d": 2, "z": 6}


def _sound_cases(line_limit, unit_limit):
    """Fixed-seed indexes: band-edge lines at each line count near the bound, plus random shapes."""
    rnd = random.Random(1745)
    cases = []
    for length in (98, 99, 148, 149, 198, 199, 298, 299, 598, 599):
        centre = min(line_limit, unit_limit // (length + 1))
        for lines in range(centre - 4, min(line_limit + 1, centre + 3)):
            for end in ("", "\n", "\n\n"):
                cases.append("\n".join(["x" * length] * lines) + end)
    for lines in range(line_limit - 2, line_limit + 2):
        cases.append("\n".join(["x" * 10] * lines) + "\n")
    edges = (99, 149, 199, 299, 599)
    for _ in range(200):
        # Lines exactly one under a band's bound, mixed until the bound sum passes a target
        # just over the room cut, where any loosened weight would let the append overrun.
        weights = [rnd.random() for _ in edges]
        rows, left = [], rnd.choice(range(unit_limit - 550, unit_limit - 350, 50))
        while left:
            fits = [(e, w) for e, w in zip(edges, weights) if e + 1 <= left and left - e - 1 != 50]
            length = rnd.choices([e for e, _ in fits], [w for _, w in fits])[0]
            rows.append("x" * length)
            left -= length + 1
        rnd.shuffle(rows)
        cases.append("\n".join(rows) + "\n")
    plain, odd = ["x", "é", "中", " "], [ASTRAL, "\u2028", "\x0b", "\x85", "\r"]
    for i in range(300):
        pool = plain + odd if i % 3 == 0 else plain
        cap = rnd.choice([99, 149, 199, 299, 599, 700])
        rows = ["".join(rnd.choices(pool, k=rnd.randint(0, cap)))
                for _ in range(rnd.randint(0, min(line_limit + 15, 3 * unit_limit // (cap + 1))))]
        newline = rnd.choice(["\n", "\r\n"])
        cases.append(newline.join(rows) + rnd.choice(["", newline, newline * 3]))
    return cases


def _append(text, pointer):
    return text + pointer + "\n" if text == "" or text.endswith("\n") else text + "\n" + pointer + "\n"


def test_rule_never_clears_an_index_the_shell_count_puts_over_a_limit(tmp_path):
    """E2: whenever the rule says room, appending the longest pointer it allows stays within both
    limits as the skill's own limit count measures them."""
    rule = _rule()
    line_limit, unit_limit = rule["line_limit"], rule["unit_limit"]
    pointer = ASTRAL * (rule["pointer_under"] - 1)
    cleared, tightest, over = 0, unit_limit, []
    for i, text in enumerate(_sound_cases(line_limit, unit_limit)):
        counts = _counts(text, rule)
        if not _has_room(counts, rule):
            continue
        cleared += 1
        units, lines = _shell_count(_append(text, pointer), tmp_path)
        tightest = min(tightest, unit_limit - units)
        if units > unit_limit or lines > line_limit:
            over.append((i, counts, units, lines))
    assert not over, f"room declared but the append breaks a limit: {over[:5]}"
    assert cleared >= 100, f"only {cleared} indexes cleared; the check has too little to say"
    assert tightest < 600, f"no cleared index came within 600 units of the limit ({tightest})"


def test_lead_example_has_room():
    """E3: 149 lines under 100 characters plus one of 200 leaves room."""
    rule = _rule()
    assert _has_room(_counts("\n".join(["x" * 60] * 149 + ["y" * 200]) + "\n", rule), rule)


@pytest.mark.parametrize("line", ["a\u2028b", "a\x0bb", "a\rb", "a" + ASTRAL, "x" * 600],
                         ids=["line separator", "vertical tab", "mid-line CR", "astral", "600 chars"])
def test_z_case_is_unproven(line):
    """E4: anything that breaks the line or unit model leaves the limits unproven."""
    rule = _rule()
    assert not _has_room(_counts("short\n" + line + "\nshort\n", rule), rule)


def test_plain_crlf_index_has_room():
    """E4 control: CRLF line ends alone do not trip z."""
    rule = _rule()
    assert _has_room(_counts("short\r\nlines\r\nonly\r\n", rule), rule)


def test_empty_index_has_room():
    """E5: an empty index counts L of 0 and has room."""
    rule = _rule()
    counts = _counts("", rule)
    assert counts["L"] == 0 and _has_room(counts, rule), counts
