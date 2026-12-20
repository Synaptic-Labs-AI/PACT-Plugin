"""Pins the agent-teams fallback for a shell that cannot see agent memory.

Two instructions in the "Index upkeep" rule read agent memory from the shell:
the limit count one-liner and the reachability command. The paragraph opening
with SENTENCE_HEAD has the agent run each exactly as this skill gives it and never edit or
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
source line and checks that the line above it is blank, so text added before
the paragraph's opening, on its line or the line above, reds too.
The grid arm checks that each `Glob` outcome selects exactly one sentence.

Phrase arms read the paragraph after stripping headings and backticks and
collapsing whitespace, and each binds a word on the near side of its clause,
so an inserted "do not" or "never" breaks the match as a deletion does.

Executable arms translate the patterns extracted from the shipped paragraph
into Python bytes `re` (a `(?-u:...)` group matching bytes, a class outside
it matching the UTF-8 encoding of its code points), count them on the index
bytes under the rule's line model (a leading UTF-8 byte-order mark dropped,
lines split on \n and, after such a mark, at each NUL byte too, as Grep
splits them, a \r kept on its line, an unterminated last line counted,
an empty index of no lines), and check the rule against both limits, read from
the sentence that states them, so a prose edit changes what runs. Units are
measured with each byte that is not valid UTF-8 charged one unit, and on valid
UTF-8 the limit count one-liner the same skill ships must never charge more.
Fixtures are raw bytes: invalid UTF-8, NUL, CJK, emoji, CRLF, a mid-line CR
and a leading byte-order mark, with and without NUL bytes after it. They test PACT's rule and arithmetic, not the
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

SENTENCE_HEAD = "Run each shell check exactly as"
SCOPED_HEAD = "Run each shell check exactly as this skill gives it,"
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
ROOM_HEAD = ("If Glob returns the index, decide before each append whether it has room, using Grep with the "
             "absolute path of the index as path and output_mode count, where no match counts as 0:")
# The fallback paragraph, sentence by sentence, exactly as shipped once backticks are stripped and
# whitespace collapsed. A sentence added, removed, moved or reworded, of any case, and a clause spliced
# inside one, each change this tuple.
SENTENCES = (
    "Run each shell check exactly as this skill gives it, with the path written in place of its "
    "placeholder and "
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
    "If Glob returns the index, decide before each append whether it has room, using Grep with the "
    "absolute path of the index as path and output_mode count, where no match counts as 0: L counts "
    "lines matching ^; a, b, c and d count lines matching (?-u:.{100,}), (?-u:.{150,}), (?-u:.{200,}) "
    "and (?-u:.{300,}); z counts lines matching "
    "(?-u:.{600,}|\\r.)|[\\x0b\\x0c\\x1c-\\x1e\\x85\\x{2028}\\x{2029}].",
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
    "Run each shell check exactly as this skill gives it, with the path written in place of its placeholder",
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
    """The whole source line equals the pins, and the line above it is blank, so no text before the
    opening the paragraph arm starts at can join the paragraph, on its line or the one above."""
    paragraph = _raw_paragraph()
    assert " ".join(paragraph.replace("`", "").split()) == " ".join(SENTENCES), paragraph
    lines = _raw().splitlines()
    above = lines[lines.index(paragraph) - 1]
    assert above.strip() == "", f"the line above the fallback paragraph joins it: {above!r}"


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


# ---- executable arms: the shipped rule, run on a Python translation ----

# The only constructs the paragraph's patterns use. Anything else fails _translate.
_TOKEN = re.compile(r"\(\?-u:|\)|\\x\{([0-9A-Fa-f]{1,6})\}|\\x([0-9A-Fa-f]{2})|\\r|\{\d+,\}|[\^.|\[\]-]|[^\\(){}*+?$]")
_UTF8_BOM = b"\xef\xbb\xbf"


def _utf8_alternation(points):
    """Code points as an alternation of their UTF-8 byte sequences, as a Unicode-mode class matches bytes."""
    return "(?:" + "|".join("".join(f"\\x{b:02x}" for b in chr(p).encode("utf-8")) for p in points) + ")"


def _class_points(members, pattern):
    """The code points of a class from its members, ranges marked by "-"."""
    points, at = [], 0
    while at < len(members):
        if at + 2 < len(members) and members[at + 1] == "-":
            low, high = members[at], members[at + 2]
            assert high - low < 256, (
                f"the fallback rule's pattern {pattern!r} has a class range {low:#x}-{high:#x} "
                f"too wide for this translation to enumerate")
            points.extend(range(low, high + 1))
            at += 3
        else:
            assert members[at] != "-", f"the fallback rule's pattern {pattern!r} has a dangling - in a class"
            points.append(members[at])
            at += 1
    return points


def _translate(pattern):
    """A Python bytes regex for a Grep pattern, refusing any construct outside _TOKEN and its place.

    Inside (?-u:...) a . is any byte but a newline, as ripgrep's byte mode reads it, and only there
    are . {n,} and \r accepted. Outside, only ^, | and a class of code points are accepted; the class
    matches each code point's UTF-8 encoding, so a lone 0x85 byte is not U+0085."""
    out, at, byte_mode, members = [], 0, False, None

    def refuse(rest):
        return (f"the fallback rule's pattern {pattern!r} uses {rest!r}, a construct "
                f"this translation does not handle; extend _translate before relying on it")

    while at < len(pattern):
        token = _TOKEN.match(pattern, at)
        # Inside a class, ripgrep reads these as a nested class or a set operation; Python as literals.
        nested = members is not None and pattern.startswith(("[", "&&", "~~", "--"), at)
        assert token and not nested, refuse(pattern[at:])
        text, hexed = token.group(0), token.group(1) or token.group(2)
        if members is not None:
            if text == "]":
                out.append(_utf8_alternation(_class_points(members, pattern)))
                members = None
            elif text == "-" or hexed:
                members.append(text if text == "-" else int(hexed, 16))
            else:
                assert text.isascii() and text.isalnum(), refuse(pattern[at:])
                members.append(ord(text))
        elif text == "(?-u:":
            assert not byte_mode, refuse(pattern[at:])
            byte_mode = True
            out.append("(?:")
        elif text == ")":
            assert byte_mode, refuse(pattern[at:])
            byte_mode = False
            out.append(")")
        elif text == "[":
            assert not byte_mode, refuse(pattern[at:])
            members = []
        elif text in (".", "\\r") or text.startswith("{"):
            assert byte_mode, refuse(pattern[at:])
            out.append(text)
        elif text in ("^", "|"):
            out.append(text)
        else:
            assert text.isascii() and text.isalnum() and not hexed, refuse(pattern[at:])
            out.append(text)
        at = token.end()
    assert members is None, f"the fallback rule's pattern {pattern!r} leaves a class open"
    assert not byte_mode, f"the fallback rule's pattern {pattern!r} leaves a (?-u: group open"
    return re.compile("".join(out).encode("ascii"))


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


def _lines(data):
    """The rule's line model on the index bytes: a leading UTF-8 byte-order mark dropped, as Grep
    drops it; split on \\n and, after such a mark, also at each NUL byte, as Grep then splits;
    \\r stays on its line; no line after a final \\n."""
    if data.startswith(_UTF8_BOM):
        data = data[len(_UTF8_BOM):].replace(b"\x00", b"\n")
    lines = data.split(b"\n")
    if lines[-1] == b"":
        lines.pop()
    return lines


def _counts(data, rule):
    """What each of the six counts reports on the index bytes (no match = 0)."""
    lines = _lines(data)
    return {name: sum(1 for line in lines if _translate(pattern).search(line))
            for name, pattern in rule["patterns"].items()}


def _has_room(c, rule):
    weighted = sum(w * c[k] for w, k in zip(rule["weights"], "Labcd")) + rule["constant"]
    return c["z"] == 0 and c["L"] < rule["line_limit"] and weighted <= rule["unit_limit"]


def _truth(data):
    """(units, lines) of the index bytes, charging each byte that is not valid UTF-8 one unit (the
    most any decoding charges it), keeping a byte-order mark and every carriage return."""
    text = data.decode("utf-8", "surrogateescape").strip()
    return len(text.encode("utf-16-le", "surrogatepass")) // 2, len(text.splitlines())


def _shell_count(data, tmp_path):
    """Run the limit count one-liner the skill ships on the index bytes; (units, lines)."""
    found = re.search(r"python3 -c \"([^\"]+)\" '<absolute path of your MEMORY.md index>'", _raw())
    assert found, "the limit count one-liner is gone"
    target = tmp_path / "after-append.md"
    target.write_bytes(data)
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


def _is_utf8(data):
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def test_translator_handles_every_construct_in_the_shipped_patterns():
    """E0: a construct the translation does not know reds here, not as a wrong count."""
    for name, pattern in _rule()["patterns"].items():
        assert _translate(pattern).pattern, name


@pytest.mark.parametrize("pattern", [
    ".{100,}", "\\r.", "(?-u:[\\x85])", "(?-u:(?-u:.))", "(?:.)", "(?-u:.{1,2})", "(?-u:\\d)",
    "\\x85", "[\\x{10000}-\\x{10FFFF}]", "[[a]]", "[^a]", "(?-u:.", "[\\x0b",
], ids=["unicode dot", "unicode CR", "byte-mode class", "nested group", "plain group", "bounded repeat",
        "digit class", "hex outside a class", "astral range", "nested class", "negated class",
        "open group", "open class"])
def test_translator_refuses_constructs_outside_the_shipped_syntax(pattern):
    """E0 refusal: only the byte-mode syntax the paragraph uses is translated."""
    with pytest.raises(AssertionError):
        _translate(pattern)


@pytest.mark.parametrize("data, lines", [
    (b"", 0), (b"a", 1), (b"a\n", 1), (b"a\n\n", 2), (b"a\nb", 2), (b"a\r\nb\r\n", 2),
    (_UTF8_BOM, 0), (_UTF8_BOM + b"a\n", 1), (b"\xff\x00\n\xe9", 2),
    (_UTF8_BOM + b"a\x00b", 2), (_UTF8_BOM + b"\x00a\x00\x00\n", 4),
], ids=["empty", "unterminated", "terminated", "blank last line", "two, unterminated", "CRLF",
        "byte-order mark alone", "byte-order mark then a line", "invalid bytes and NUL",
        "byte-order mark, then a NUL mid-line", "byte-order mark, then NULs at both ends"])
def test_line_count_follows_the_rule_line_model(data, lines):
    """E1 line model: L counts every line of bytes, an unterminated last one included."""
    assert _counts(data, _rule())["L"] == lines


# One-line indexes, and the counts besides L each must match, in bytes.
_BAND_ROWS = [
    ("ascii 99", b"x" * 99, ""), ("ascii 100", b"x" * 100, "a"), ("ascii 149", b"x" * 149, "a"),
    ("ascii 150", b"x" * 150, "ab"), ("ascii 199", b"x" * 199, "ab"), ("ascii 200", b"x" * 200, "abc"),
    ("ascii 299", b"x" * 299, "abc"), ("ascii 300", b"x" * 300, "abcd"), ("ascii 599", b"x" * 599, "abcd"),
    ("ascii 600", b"x" * 600, "abcdz"),
    ("0xFF x150", b"\xff" * 150, "ab"), ("0xE9 x599", b"\xe9" * 599, "abcd"),
    ("0xE9 x600", b"\xe9" * 600, "abcdz"), ("NUL x100", b"\x00" * 100, "a"),
    ("CJK 33 = 99 bytes", "中".encode() * 33, ""), ("CJK 34 = 102 bytes", "中".encode() * 34, "a"),
    ("CJK 200 = 600 bytes", "中".encode() * 200, "abcdz"),
    ("emoji 24 + 3 = 99 bytes", ASTRAL.encode() * 24 + b"abc", ""),
    ("emoji 25 = 100 bytes", ASTRAL.encode() * 25, "a"), ("one emoji", ASTRAL.encode(), ""),
    ("CR before newline", b"x" * 99 + b"\r", "a"), ("mid-line CR", b"a\rb", "z"),
    ("CR then 0xFF", b"\r\xff", "z"),
    ("vertical tab", b"a\x0bb", "z"), ("form feed", b"a\x0cb", "z"), ("file separator", b"a\x1cb", "z"),
    ("group separator", b"a\x1db", "z"), ("record separator", b"a\x1eb", "z"),
    ("next line", "a\x85b".encode(), "z"), ("line separator", "a\u2028b".encode(), "z"),
    ("paragraph separator", "a\u2029b".encode(), "z"),
    ("0xFF then line separator", b"\xff" + "\u2028".encode(), "z"),
    ("raw 0x85 byte", b"a\x85b", ""), ("Cyrillic with an 0x85 byte", "х".encode() * 3, ""),
    ("ellipsis", "a\u2026b".encode(), ""),
    ("byte-order mark + 97", _UTF8_BOM + b"x" * 97, ""), ("byte-order mark + 100", _UTF8_BOM + b"x" * 100, "a"),
]


@pytest.mark.parametrize("line, matched", [(line, m) for _, line, m in _BAND_ROWS],
                         ids=[name for name, _, _ in _BAND_ROWS])
def test_translation_counts_the_shipped_patterns_in_bytes(line, matched):
    """E1: each extracted pattern counts what the rule says it counts, by byte length."""
    counts = _counts(line + b"\n", _rule())
    assert counts == {"L": 1, **{k: int(k in matched) for k in "abcdz"}}, counts


# Index files measured with the host Grep tool (output_mode count, the file as path, the shipped
# patterns): after a leading UTF-8 byte-order mark a NUL ends a line; without the mark it does not.
_NUL_ROWS = [
    ("byte-order mark, 120 + NUL + 200, short", _UTF8_BOM + b"a" * 120 + b"\x00" + b"b" * 200 + b"\nshort\n",
     {"L": 3, "a": 2, "b": 1, "c": 1, "d": 0, "z": 0}),
    ("no mark, 120 + NUL + 200, short", b"a" * 120 + b"\x00" + b"b" * 200 + b"\nshort\n",
     {"L": 2, "a": 1, "b": 1, "c": 1, "d": 1, "z": 0}),
    ("byte-order mark, CR then NUL", _UTF8_BOM + b"x\r\x00y", {"L": 2, "a": 0, "b": 0, "c": 0, "d": 0, "z": 0}),
    ("byte-order mark, NULs at both ends", _UTF8_BOM + b"\x00" + b"x" * 150 + b"\x00\x00\n",
     {"L": 4, "a": 1, "b": 1, "c": 0, "d": 0, "z": 0}),
    ("no mark, NUL mid-line", b"a\x00b", {"L": 1, "a": 0, "b": 0, "c": 0, "d": 0, "z": 0}),
]


@pytest.mark.parametrize("data, host", [(d, h) for _, d, h in _NUL_ROWS], ids=[n for n, _, _ in _NUL_ROWS])
def test_translation_splits_at_nul_after_a_byte_order_mark_as_grep_does(data, host):
    """E1 NUL: the six counts equal the host Grep counts for these files."""
    assert _counts(data, _rule()) == host


def _band_weight(length, rule):
    """What one line of the given byte length adds to the rule's sum."""
    return sum(w for w, edge in zip(rule["weights"], (0, 100, 150, 200, 300)) if length >= edge)


def _sound_cases(rule):
    """Fixed-seed indexes as bytes: band-edge lines of ASCII, invalid bytes and NUL at each line
    count near both bounds, tight mixes on the room cut, plus random shapes."""
    line_limit, unit_limit = rule["line_limit"], rule["unit_limit"]
    rnd = random.Random(1745)
    cases = []
    for fill in (b"x", b"\xff", b"\xe9", b"\x00"):
        for length in (98, 99, 148, 149, 198, 199, 298, 299, 598, 599):
            for centre in {min(line_limit, unit_limit // (length + 1)),
                           (unit_limit - rule["constant"]) // _band_weight(length, rule)}:
                for lines in range(centre - 4, min(line_limit + 1, centre + 3)):
                    for end in (b"", b"\n", b"\n\n"):
                        cases.append(b"\n".join([fill * length] * lines) + end)
    for lines in range(line_limit - 2, line_limit + 2):
        cases.append(b"\n".join([b"x" * 10] * lines) + b"\n")
    edges = (99, 149, 199, 299, 599)
    for _ in range(200):
        # Lines exactly one under a band's bound, mixed until the bound sum passes a target
        # just over the room cut, where any loosened weight would let the append overrun.
        weights = [rnd.random() for _ in edges]
        rows, left = [], rnd.choice(range(unit_limit - 550, unit_limit - 350, 50))
        while left:
            fits = [(e, w) for e, w in zip(edges, weights) if e + 1 <= left and left - e - 1 != 50]
            length = rnd.choices([e for e, _ in fits], [w for _, w in fits])[0]
            rows.append(rnd.choice([b"x", b"\xff", b"\xe9"]) * length)
            left -= length + 1
        rnd.shuffle(rows)
        cases.append(rnd.choice([b"", _UTF8_BOM]) + b"\n".join(rows) + b"\n")
    for piece in (99, 149, 199, 299, 599):
        # After a byte-order mark, Grep splits a line at each NUL: two pieces per line, near the bound.
        centre = (unit_limit - rule["constant"]) // (2 * _band_weight(piece, rule))
        for lines in range(centre - 3, min(line_limit + 1, centre + 3)):
            cases.append(_UTF8_BOM + b"\n".join([b"x" * piece + b"\x00" + b"\xff" * piece] * lines) + b"\n")
    plain = [b"x", "é".encode(), "中".encode(), b" ", b"\xff", b"\xe9", b"\x00"]
    odd = [ASTRAL.encode(), "\ufeff".encode(), "\u2028".encode(), "\u2029".encode(), b"\x0b", b"\x0c",
           b"\x1c", b"\x1d", b"\x1e", "\x85".encode(), b"\r"]
    for i in range(300):
        pool = plain + odd if i % 3 == 0 else plain
        cap = rnd.choice([99, 149, 199, 299, 599, 700])
        rows = [b"".join(rnd.choices(pool, k=rnd.randint(0, cap)))
                for _ in range(rnd.randint(0, min(line_limit + 15, 3 * unit_limit // (cap + 1))))]
        newline = rnd.choice([b"\n", b"\r\n"])
        cases.append(rnd.choice([b"", _UTF8_BOM]) + newline.join(rows)
                     + rnd.choice([b"", newline, newline * 3]))
    return cases


def _append(data, pointer):
    return data + pointer + b"\n" if data == b"" or data.endswith(b"\n") else data + b"\n" + pointer + b"\n"


def test_rule_never_clears_an_index_the_shell_count_puts_over_a_limit(tmp_path):
    """E2: whenever the rule says room, appending the longest pointer it allows stays within both
    limits, charged one unit for each byte that is not valid UTF-8; on valid UTF-8 the skill's own
    limit count agrees, never charging more."""
    rule = _rule()
    line_limit, unit_limit = rule["line_limit"], rule["unit_limit"]
    pointer = (ASTRAL * (rule["pointer_under"] - 1)).encode()
    cleared, invalid, tightest, over = 0, 0, unit_limit, []
    for i, data in enumerate(_sound_cases(rule)):
        counts = _counts(data, rule)
        if not _has_room(counts, rule):
            continue
        cleared += 1
        after = _append(data, pointer)
        units, lines = _truth(after)
        if _is_utf8(after):
            shell_units, shell_lines = _shell_count(after, tmp_path)
            assert shell_units <= units and shell_lines <= lines, (i, shell_units, units, shell_lines, lines)
        else:
            invalid += 1
        tightest = min(tightest, unit_limit - units)
        if units > unit_limit or lines > line_limit:
            over.append((i, counts, units, lines))
    assert not over, f"room declared but the append breaks a limit: {over[:5]}"
    assert cleared >= 100 and invalid >= 50, (
        f"only {cleared} indexes cleared, {invalid} holding invalid bytes; the check has too little to say")
    assert tightest < 600, f"no cleared index came within 600 units of the limit ({tightest})"


@pytest.mark.parametrize("lines, room", [(30, True), (199, False)], ids=["30 lines", "199 lines"])
def test_invalid_utf8_lines_count_by_their_bytes(lines, room):
    """E6: lines of 599 0xE9 bytes. A Unicode . matches no invalid byte, so a character-counted
    rule put none of them in a band and cleared both indexes on L alone; counted in bytes, 199 such
    lines have no room, and the append would overrun the code-unit limit."""
    rule = _rule()
    data = (b"\xe9" * 599 + b"\n") * lines
    assert _has_room({"L": lines, "a": 0, "b": 0, "c": 0, "d": 0, "z": 0}, rule)
    counts = _counts(data, rule)
    assert counts == {"L": lines, "a": lines, "b": lines, "c": lines, "d": lines, "z": 0}, counts
    assert _has_room(counts, rule) is room, counts
    units, _ = _truth(_append(data, (ASTRAL * (rule["pointer_under"] - 1)).encode()))
    assert (units <= rule["unit_limit"]) is room, units


def test_byte_order_mark_leaves_one_unit_of_margin(tmp_path):
    """E2 margin: once the largest pointer (fewer than 300 characters, all astral: 598 units) is
    appended, the 600 allowance leaves the real size at least 2 units under the bound. A leading
    UTF-8 byte-order mark is one unit the limit count includes and Grep drops, so it spends one of
    those 2: an index that the counts put exactly on the bound must still take the pointer, with
    allowance - 2 * (pointer length) - 1 units to spare, 1 at the shipped numbers."""
    rule = _rule()
    rows, left = [_UTF8_BOM + b"x" * 99], rule["unit_limit"] - rule["constant"] - 100
    for weight, length in ((600, 599), (300, 299), (200, 199), (150, 149), (100, 99)):
        while left >= weight and left - weight != 50:
            rows.append(b"x" * length)
            left -= weight
    assert left == 0, f"no band-edge fill reaches the bound exactly ({left} left)"
    data = b"\n".join(rows) + b"\n"
    counts = _counts(data, rule)
    bound = sum(w * counts[k] for w, k in zip(rule["weights"], "Labcd")) + rule["constant"]
    assert bound == rule["unit_limit"] and _has_room(counts, rule), (bound, counts)
    pointer = rule["pointer_under"] - 1
    units, _ = _shell_count(_append(data, (ASTRAL * pointer).encode()), tmp_path)
    assert units <= rule["unit_limit"], f"the mark and the largest pointer overrun the limit: {units}"
    assert rule["unit_limit"] - units == rule["constant"] - 2 * pointer - 1, units


def test_lead_example_has_room():
    """E3: 149 lines under 100 characters plus one of 200 leaves room."""
    rule = _rule()
    assert _has_room(_counts(b"\n".join([b"x" * 60] * 149 + [b"y" * 200]) + b"\n", rule), rule)


@pytest.mark.parametrize("line", [
    "a\u2028b".encode(), "a\u2029b".encode(), b"a\x0bb", b"a\x0cb", b"a\x1cb", b"a\x1db", b"a\x1eb",
    "a\x85b".encode(), b"a\rb", b"a\r\xff", b"x" * 600, b"\xe9" * 600,
], ids=["line separator", "paragraph separator", "vertical tab", "form feed", "file separator",
        "group separator", "record separator", "next line", "mid-line CR", "CR then an invalid byte",
        "600 bytes", "600 invalid bytes"])
def test_z_case_is_unproven(line):
    """E4: anything that breaks the line or unit model leaves the limits unproven."""
    rule = _rule()
    assert not _has_room(_counts(b"short\n" + line + b"\nshort\n", rule), rule)


def test_plain_crlf_index_has_room():
    """E4 control: CRLF line ends alone do not trip z."""
    rule = _rule()
    assert _has_room(_counts(b"short\r\nlines\r\nonly\r\n", rule), rule)


def test_empty_index_has_room():
    """E5: an empty index counts L of 0 and has room."""
    rule = _rule()
    counts = _counts(b"", rule)
    assert counts["L"] == 0 and _has_room(counts, rule), counts
