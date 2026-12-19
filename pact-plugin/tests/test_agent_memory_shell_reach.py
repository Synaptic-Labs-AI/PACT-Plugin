"""Pins the agent-teams fallback for a shell that cannot see agent memory.

Two instructions in the "Index upkeep" rule read agent memory from the shell:
the limit count one-liner and the reachability command. The paragraph opening
with SENTENCE_HEAD has the agent run each exactly as given and never edit or
re-run one that failed. A failed reachability command is reported and blocks
the roll-up. A failed count is reported and moves the index to the file tools:
`Glob` on the platform-given directory, then one `Write` when there is no
index yet, a report when that `Write` or `Glob` errors, or, when `Glob`
returns the index, six `Grep` counts that decide whether it has room, the
answer being "room" or "unproven", never "reached". A `Grep` count that
errors, or an append `Edit` that errors for any reason but a stale anchor, is
reported, with no append and no roll-up. Each shell check is run with the path
written in place of its placeholder and a single quote in it escaped; one arm
runs the limit count that way in a shell on a path holding a quote, and another
checks that the reachability command single-quotes its directory placeholder.

One arm pins the paragraph's full text sentence by sentence, split at every
". ", so a sentence added, removed, moved or reworded, whatever its case, and a
clause spliced inside a pinned sentence each red it; a second pins the whole
source line, so text added before the paragraph's opening on its line reds too.
The grid arm checks that each `Glob` outcome selects exactly one sentence.

Phrase arms read the paragraph after stripping headings and backticks and
collapsing whitespace, and each binds a word on the near side of its clause,
so an inserted "do not" or "never" breaks the match as a deletion does.

Executable arms translate the patterns extracted from the shipped paragraph
into Python `re`, count them under the rule's line model (lines split on \n,
a \r kept on its line, an unterminated last line counted, an empty index of
no lines), and check the rule against the limit count one-liner the same skill
ships, with both limits read from the sentence that states them, so a prose
edit changes what runs. They test PACT's rule and arithmetic, not the
platform's `Grep` engine, and need no tool beyond Python; only the quoting arm
also runs bash. The translator
accepts only the constructs the paragraph uses and fails on any other.
"""

import contextlib
import io
import random
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from helpers import CHILD_PYTHON

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SKILL = PLUGIN_ROOT / "skills" / "pact-agent-teams" / "SKILL.md"

SENTENCE_HEAD = "Run each shell check exactly as given"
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


REACH_FAILS = ("If the reachability command fails, report the command and its output in your HANDOFF and do "
               "not roll up: keep the memory in its leaf file and name the pending pointer in your HANDOFF.")
COUNT_FAILS = ("If the limit count fails, report the command and its output in your HANDOFF and use the file "
               "tools alone for the index for the rest of your task:")
NEW_INDEX = ("If Glob returns nothing, or an error that the directory does not exist, you have no index yet: "
             "create it with one Write holding the title, the preamble above and your pointer, which has room;")
WRITE_ERRORS = ("If that Write errors, or Glob gives any other error, report the error in your HANDOFF, do not "
                "write the index, and name the pending pointer in your HANDOFF; never answer the error with a rewrite.")
ROOM_HEAD = ("If Glob returns the index, decide before each append whether it has room, using Grep on the index "
             "with output_mode count, where no match counts as 0:")
# The fallback paragraph, sentence by sentence, exactly as shipped once backticks are stripped and
# whitespace collapsed. A sentence added, removed, moved or reworded, of any case, and a clause spliced
# inside one, each change this tuple.
SENTENCES = (
    "Run each shell check exactly as given, with the path written in place of its placeholder and "
    "each ' in that path written as '\\'', and never edit or re-run one that has failed.",
    "If the reachability command fails, report the command and its output in your HANDOFF and do not "
    "roll up: keep the memory in its leaf file and name the pending pointer in your HANDOFF.",
    "If the limit count fails, report the command and its output in your HANDOFF and use the file "
    "tools alone for the index for the rest of your task: run Glob with the absolute path of the "
    "agent-memory directory the platform gave you as path and ./MEMORY.md as pattern.",
    "If Glob returns nothing, or an error that the directory does not exist, you have no index yet: "
    "create it with one Write holding the title, the preamble above and your pointer, which has room; "
    "Write refuses a symbolic link, so it needs no shell confirm first.",
    "If that Write errors, or Glob gives any other error, report the error in your HANDOFF, do not "
    "write the index, and name the pending pointer in your HANDOFF; never answer the error with a "
    "rewrite.",
    "If Glob returns the index, decide before each append whether it has room, using Grep on the "
    "index with output_mode count, where no match counts as 0: L counts lines matching ^; a, b, c and "
    "d count lines matching .{100,}, .{150,}, .{200,} and .{300,}; z counts lines matching "
    ".{600,}|[\\x{10000}-\\x{10FFFF}\\x0b\\x0c\\x1c-\\x1e\\x85\\x{2028}\\x{2029}]|\\r..",
    "The index has room only when z is 0, L is less than the line limit above, and 100L + 50a + 50b + "
    "100c + 300d + 600 is at most the code-unit limit above; an empty index, L of 0, has room.",
    "When it has room, append the pointer as one line of fewer than 300 characters.",
    "When it does not, the limits are unproven, not reached: do not append and do not roll up; keep "
    "the memory in its leaf file and name the pending pointer in your HANDOFF.",
    "If a Grep count errors, or the append Edit errors for any reason other than a stale anchor, "
    "report the error in your HANDOFF, do not append and do not roll up; keep the memory in its leaf "
    "file and name the pending pointer in your HANDOFF.",
)


@pytest.mark.parametrize("phrase", [
    "Run each shell check exactly as given, with the path written in place of its placeholder",
    "and each ' in that path written as '\\'',",
    "and never edit or re-run one that has failed.",
    REACH_FAILS,
    COUNT_FAILS,
    "run Glob with the absolute path of the agent-memory directory the platform gave you as path and "
    "./MEMORY.md as pattern.",
    NEW_INDEX,
    "Write refuses a symbolic link, so it needs no shell confirm first.",
    WRITE_ERRORS,
    ROOM_HEAD,
    "The index has room only when z is 0, L is less than the line limit above,",
    "is at most the code-unit limit above; an empty index, L of 0, has room.",
    "When it has room, append the pointer as one line of fewer than 300 characters.",
    "When it does not, the limits are unproven, not reached: do not append and do not roll up; "
    "keep the memory in its leaf file and name the pending pointer in your HANDOFF.",
    "If a Grep count errors, or the append Edit errors for any reason other than a stale anchor, "
    "report the error in your HANDOFF,",
    "other than a stale anchor, report the error in your HANDOFF, do not append and do not roll up; "
    "keep the memory in its leaf file and name the pending pointer in your HANDOFF.",
], ids=["C39 placeholder filled in", "C41 quote in the path escaped", "Q1 never edit or re-run a failed check", "Q2 reachability failure is reported, no roll-up",
        "Q3 count failure: file tools alone", "Q4 Glob on the absolute platform dir",
        "Q5 no index yet, one Write", "Q6 Write needs no shell confirm", "Q7 Write or other Glob error is reported",
        "Q8 Glob index: decide room before each append", "P8 z and line bound", "P9 empty index has room",
        "P10 pointer length", "P11 unproven is not reached",
        "C37 Grep or Edit error is reported", "C37 Grep or Edit error: no append, no roll-up"])
def test_fallback_paragraph_carries(phrase):
    paragraph = _paragraph(_text())
    assert phrase in paragraph, f"{phrase!r} missing from the fallback paragraph: {paragraph}"


@pytest.mark.parametrize("token", [
    "does not exist, is not a directory", "permission is denied", "operation is not permitted",
    "test -d", "&&", "||", "In every other case",
    "find '", "find output", "correct it", "run it again", "skip both shell checks",
    "the limits are unproven for the rest of your task",
])
def test_fallback_paragraph_avoids(token):
    """No error-text trigger, no shell probe, and no diagnosing or re-running a failed check."""
    assert token not in _paragraph(_text()), f"{token!r} is back in the fallback paragraph"


def _sentences(paragraph):
    """Split at every ". ", whatever the next character, so a lowercase-led sentence is its own."""
    return re.split(r"(?<=\.) ", paragraph.strip())


def test_paragraph_is_exactly_the_pinned_sentences():
    found, pinned = _sentences(_paragraph(_text())), list(SENTENCES)
    for at, (got, want) in enumerate(zip(found, pinned)):
        assert got == want, f"fallback sentence {at + 1} changed:\n  found  {got!r}\n  pinned {want!r}"
    assert len(found) == len(pinned), (
        f"the fallback paragraph has {len(found)} sentences, pinned {len(pinned)}; "
        f"the extra or missing ones: {found[len(pinned):] or pinned[len(found):]}")


def test_paragraph_line_is_exactly_the_pinned_sentences():
    """The whole source line, so nothing can sit before the opening the paragraph arm starts at."""
    assert " ".join(_raw_paragraph().replace("`", "").split()) == " ".join(SENTENCES), _raw_paragraph()


# The Glob outcomes, keyed by the phrase that selects each.
GLOB_OUTCOMES = {"Glob returns the index": {"index"},
                 "Glob returns nothing, or an error that the directory does not exist": {"nothing", "no dir"},
                 "Glob gives any other error": {"other error"}}


def test_every_glob_outcome_selects_exactly_one_sentence():
    sentences = _sentences(_paragraph(_text()))
    for outcome in set().union(*GLOB_OUTCOMES.values()):
        hits = [s for s in sentences if any(outcome in v and k in s for k, v in GLOB_OUTCOMES.items())]
        assert len(hits) == 1, f"Glob {outcome}: {len(hits)} sentences select it: {hits}"


def test_deviation_follows_both_shell_checks():
    """'the limit count above' only resolves when both checks precede the paragraph."""
    text = _text()
    count, reach = text.find(COUNT_ONE_LINER), text.find(REACHABILITY)
    deviation = text.find(SENTENCE_HEAD)
    assert -1 not in (count, reach, deviation), (count, reach, deviation)
    assert count < reach < deviation, (count, reach, deviation)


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
