"""Pins the agent-teams fallback for a shell that cannot see agent memory.

Two instructions in the "Index upkeep" rule read agent memory from the shell:
the limit count one-liner and the reachability command. When either fails, the
paragraph opening with SENTENCE_HEAD has the agent probe the host, not the
error: one standalone `find` on the platform-given directory beside a
`Glob` on the same absolute path, a `find` error counting as no line. Four
branches follow, each conditioned on the `find` output: Glob sees the index
and find does not (skip the shell checks), Glob sees nothing or no directory
(write a new index), find lists the index (correct the command; a second
failure leaves the limits unproven), or any other Glob error (report it). The
grid arm checks that every Glob outcome and find outcome selects exactly one of
them. With the count skipped, six `Grep` counts decide whether the index has room, and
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


FIND_ERROR = "A find error here counts as output with no line ending in MEMORY.md."
SKIP_BRANCH = "If Glob returns the index and the find output has no line ending in MEMORY.md, "
NEW_INDEX = ("If Glob returns nothing, or an error that the directory does not exist, and the find output has "
             "no line ending in MEMORY.md, you have no index yet: create it with one Write holding the title, "
             "the preamble above and your pointer, which has room.")
CORRECT = "If the find output has a line ending in MEMORY.md, the failure is in the command: correct it and run it again,"
OTHER_ERROR = ("If Glob gives any other error and the find output has no line ending in MEMORY.md, report the "
               "error in your HANDOFF and do not write the index.")
ROOM_HEAD = "With the limit count skipped,"


@pytest.mark.parametrize("phrase", [
    "If either shell check — the limit count above or the reachability command — fails, "
    "or the reachability command reports no MEMORY.md, "
    "run one standalone find '<dir>/' -maxdepth 1 -name MEMORY.md, where",
    "where <dir> is the absolute path of the agent-memory directory the platform gave you,",
    "and run Glob with that same absolute path as path and ./MEMORY.md as pattern.",
    SKIP_BRANCH + "your shell cannot see agent memory:",
    "agent memory: skip both shell checks for the rest of your task, keep making every write "
    "with Edit, and say in your HANDOFF that they were skipped.",
    CORRECT,
    "and if it fails again, report the command and its output in your HANDOFF and treat the limits as "
    "unproven for the rest of your task: do not append and do not roll up; keep the memory in its leaf "
    "file and name the pending pointer in your HANDOFF.",
    FIND_ERROR,
    NEW_INDEX,
    OTHER_ERROR,
    "With the limit count skipped, decide before each append whether the index has room, "
    "using Grep on the index with output_mode count, where no match counts as 0:",
    "The index has room only when z is 0, L is less than the line limit above,",
    "is at most the code-unit limit above; an empty index, L of 0, has room.",
    "When it has room, append the pointer as one line of fewer than 300 characters.",
    "When it does not, the limits are unproven, not reached: do not append and do not roll up; "
    "keep the memory in its leaf file and name the pending pointer in your HANDOFF.",
], ids=["P1' trigger runs find, also on no MEMORY.md", "P2 absolute platform dir", "P3 Glob on the same path",
        "P4 skip condition", "P5 skip, Edit, report", "P6' a find line means correct and re-run",
        "P7' second failure is unproven", "N1 find error is no line", "N2 no index yet, one Write",
        "N4 other Glob error is reported", "P12 decide room before each append",
        "P8 z and line bound", "P9 empty index has room", "P10 pointer length",
        "P11 unproven is not reached"])
def test_fallback_paragraph_carries(phrase):
    paragraph = _paragraph(_text())
    assert phrase in paragraph, f"{phrase!r} missing from the fallback paragraph: {paragraph}"


@pytest.mark.parametrize("token", [
    "does not exist, is not a directory", "permission is denied", "operation is not permitted",
    "test -d", "&&", "||", "In every other case",
])
def test_fallback_paragraph_avoids(token):
    """The trigger reads the probe, never error text, and the probe is one standalone command."""
    assert token not in _paragraph(_text()), f"{token!r} is back in the fallback paragraph"


def test_find_error_rule_precedes_the_branches_it_governs():
    paragraph = _paragraph(_text())
    at = [paragraph.find(p) for p in (FIND_ERROR, SKIP_BRANCH, NEW_INDEX, CORRECT, OTHER_ERROR, ROOM_HEAD)]
    assert -1 not in at and at == sorted(at), (
        f"expected the find-error rule, then the skip, new-index, correct and other-error branches, then "
        f"the room rule; found offsets {at}")


# Each branch's condition phrases, mapped to the outcomes they select. A branch that names no Glob
# phrase applies to every Glob outcome; every branch must name a find phrase.
GLOB_OUTCOMES = {"Glob returns the index": {"index"},
                 "Glob returns nothing, or an error that the directory does not exist": {"nothing", "no dir"},
                 "Glob gives any other error": {"other error"}}
FIND_OUTCOMES = {"the find output has no line ending in MEMORY.md": {False},
                 "the find output has a line ending in MEMORY.md": {True}}


def _branch_conditions():
    paragraph = _paragraph(_text())
    body = paragraph[paragraph.index(FIND_ERROR) + len(FIND_ERROR):paragraph.index(ROOM_HEAD)]
    branches = []
    for sentence in re.split(r"(?<=\.) (?=If )", body.strip()):
        assert sentence.startswith("If "), f"a sentence between the find-error rule and the room rule is not a branch: {sentence!r}"
        head = sentence.split(":", 1)[0]
        finds = [v for k, v in FIND_OUTCOMES.items() if k in head]
        assert len(finds) == 1, f"branch names {len(finds)} find conditions: {sentence!r}"
        globs = [v for k, v in GLOB_OUTCOMES.items() if k in head]
        assert len(globs) <= 1, f"branch names {len(globs)} Glob conditions: {sentence!r}"
        branches.append((sentence, globs[0] if globs else set().union(*GLOB_OUTCOMES.values()), finds[0]))
    return branches


def test_every_probe_outcome_selects_exactly_one_branch():
    branches = _branch_conditions()
    for glob in set().union(*GLOB_OUTCOMES.values()):
        for has_line in (True, False):
            hits = [s for s, globs, finds in branches if glob in globs and has_line in finds]
            assert len(hits) == 1, f"Glob {glob}, find line {has_line}: {len(hits)} branches {hits}"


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
    out, at, in_class = [], 0, False
    while at < len(pattern):
        token = _TOKEN.match(pattern, at)
        # Inside a class, ripgrep reads these as a nested class or a set operation; Python as literals.
        nested = in_class and pattern.startswith(("[", "&&", "~~", "--"), at)
        assert token and not nested, (
            f"the fallback rule's pattern {pattern!r} uses {pattern[at:]!r}, a construct "
            f"this translation does not handle; extend _translate before relying on it")
        if token.group(0) in "[]":
            in_class = token.group(0) == "["
        out.append(f"\\U{int(token.group(1), 16):08X}" if token.group(1) else token.group(0))
        at = token.end()
    assert not in_class, f"the fallback rule's pattern {pattern!r} leaves a class open"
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
                      "a\u2028b", "a\rb", "c\r", ASTRAL, "\x0b", "\x85",
                      "\x0c", "\x1c", "\x1d", "\x1e", "\u2029"]) + "\n"
    assert _counts(text, _rule()) == {"L": 18, "a": 5, "b": 4, "c": 3, "d": 2, "z": 11}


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
    plain, odd = ["x", "é", "中", " "], [ASTRAL, "\u2028", "\u2029", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\r"]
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


def test_byte_order_mark_leaves_one_unit_of_margin(tmp_path):
    """E2 margin: once the largest pointer (fewer than 300 characters, all astral: 598 units) is
    appended, the 600 allowance leaves the real size at least 2 units under the bound. A leading
    byte-order mark is one unit the limit count includes and a count that skips it misses, so it
    spends one of those 2: an index that such a count puts exactly on the bound must still take the
    pointer, with allowance - 2 * (pointer length) - 1 units to spare, 1 at the shipped numbers."""
    rule = _rule()
    rows, left = ["\ufeff" + "x" * 99], rule["unit_limit"] - rule["constant"] - 100
    for weight, length in ((600, 599), (300, 299), (200, 199), (150, 149), (100, 99)):
        while left >= weight and left - weight != 50:
            rows.append("x" * length)
            left -= weight
    assert left == 0, f"no band-edge fill reaches the bound exactly ({left} left)"
    text = "\n".join(rows) + "\n"
    counts = _counts(text.removeprefix("\ufeff"), rule)
    bound = sum(w * counts[k] for w, k in zip(rule["weights"], "Labcd")) + rule["constant"]
    assert bound == rule["unit_limit"] and _has_room(counts, rule), (bound, counts)
    pointer = rule["pointer_under"] - 1
    units, _ = _shell_count(_append(text, ASTRAL * pointer), tmp_path)
    assert units <= rule["unit_limit"], f"the mark and the largest pointer overrun the limit: {units}"
    assert rule["unit_limit"] - units == rule["constant"] - 2 * pointer - 1, units


def test_lead_example_has_room():
    """E3: 149 lines under 100 characters plus one of 200 leaves room."""
    rule = _rule()
    assert _has_room(_counts("\n".join(["x" * 60] * 149 + ["y" * 200]) + "\n", rule), rule)


@pytest.mark.parametrize("line", ["a\u2028b", "a\u2029b", "a\x0bb", "a\x0cb", "a\x1cb", "a\x1db",
                                  "a\x1eb", "a\x85b", "a\rb", "a" + ASTRAL, "x" * 600],
                         ids=["line separator", "paragraph separator", "vertical tab", "form feed",
                              "file separator", "group separator", "record separator", "next line",
                              "mid-line CR", "astral", "600 chars"])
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
