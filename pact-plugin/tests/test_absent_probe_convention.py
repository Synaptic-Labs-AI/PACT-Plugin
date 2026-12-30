"""Instruction files probe for possibly-absent files with Glob or Grep count.

Agents that check for a usually-missing file with ls, stat, test, cat, Read or
grep -c get a tool error on every absence. The convention in
skills/pact-agent-teams/SKILL.md and agents/pact-orchestrator.md replaces those
probes with the Glob tool (existence) and the Grep tool in count mode (a line in
a file Glob has shown exists). This module pins that convention in three arms
over every LLM-loaded instruction file (agents/, commands/, protocols/ including
the SSOT, skills/**); Arms A and C also read every string literal in hooks/**/*.py,
the text hooks send to the model, docstrings excluded:

* Arm A, shell-shape lint: no inline code span and no fenced line runs
  a probe command (ls, stat, cat, head, tail, wc, less, more, file, du, nl,
  test -e|f|... / [ -e|f|... / [[ -e|f|..., grep -c / grep -q) as any word of a
  pipeline stage, whatever words precede it, on a path-like argument after it
  (shell comments dropped) without a guard (||, or a leading
  if/elif/while/until; X && Y is not a guard, since it fails when X does).
  cat of a task-store file (<config dir>/tasks/<team>/<id>.json, or the
  <task file> placeholder) piped to jq is a read, not a probe; cat of any other
  file piped to jq is still a probe.
* Arm B, per-site pins: every edited site names Glob (or Grep count) with the
  path/pattern split it needs, and both convention copies are the same rule,
  the whole section compared. No other text says what a missing Glob or Grep
  means, in the wordings MISSING_TOOL knows. Any other wording passes this
  module: only review can catch it. The scan can also flag a harmless
  sentence, which is then reworded. The find and awk commands that stand in for a
  missing Glob or Grep, and the escapes, options and example the rule gives as
  code, are taken from the shipped text and run on real files. What the rule says
  only in prose is held by the word-for-word comparison alone.
* Arm C, paragraph arm: a paragraph naming a known optional path together with
  an existence phrase must also name Glob, or Grep with count. This catches a
  NEW probe site written in prose, which Arm B cannot know about. A probe phrased
  with a path or phrase outside these two lists is caught only by Arm A and by
  review.

Headings are stripped before any token search, and backticks are stripped on
both sides of every substring comparison.

PROOFS (each predicted, then observed on a scratch copy of pact-plugin/, never
the worktree; "observed" names every test of this module that went red, and the
counts are for this module only: other modules may fail too):
  Arm / proof                     planted change (scratch copy)                         failing test(s), observed
  A  delete guard                 telegram-setup: drop ' && echo "EXISTS" || echo "MISSING"'
                                                                                         test_no_instruction_file_carries_a_bare_probe (1 failed)
  A  plant probe                  secretary step 4: new paragraph running `ls -la {session_dir}/compact-summary.txt`
                                                                                         test_no_instruction_file_carries_a_bare_probe (1 failed)
  A  drop a PROBE_WORDS entry     e.g. tail (each entry, test and grep red their arms)  [tail] + [stdbuf] + [wrapper-two-option-args] (3 failed)
  A  scan only the first word     stage_is_probe stops after word 0                      every wrapper arm, doas and unlisted-wrapper included (24 failed)
  A  drop comment stripping       commands(unit) instead of commands(_strip_comments(unit))
                                                                                         [comment-with-paren] + the live sweep (2 failed)
  A  drop quote tracking          _strip_comments treats every # after a space as a comment
                                                                                         [quoted-space-hash-pattern] (1 failed)
  A  read operands to stage end   stage_is_probe reads tokens[i + 1:] per qualifying probe word
                                                                                         [grep-q] (1 failed)
  A  quadratic term in the scan   stage_is_probe rereads tokens[j:] for every j, or for the first half or tenth
                                                                                         [sudo-x] + [grep-q] + [cat] (3 failed each)
  A/C drop the hook strings       instruction_texts returns the Markdown files only       both hook-string controls (2 failed)
  A/C drop constant substitution  hook_texts renders every f-string placeholder as {x}    hook Arm C control + post-compaction step test (2 failed)
  C  hook prose probe             session_init: "(1) Read <dir>/<summary> if it exists"  Arm C live test + post-compaction step test (2 failed)
  A  hook shell probe             session_init: new string "Run `cat {session_dir}/compact-summary.txt` first."
                                                                                         test_no_instruction_file_carries_a_bare_probe (1 failed)
  A  cut at every probe word      HEAD's stage_is_probe: any probe word ends the previous operands
                                                                                         [grep-q-test-pattern] + [grep-qF-test-pattern] + [grep-c-bracket-pattern] + [wc-test-operand] (4 failed)
  A  basename of every token      _command_word returns os.path.basename(word)           [path-operand-ends-in-probe-name] (1 failed)
  A  both of the two rows above   the path-ends-in-a-probe-name rows also go red          the four above + [ls-path-ends-cat] + [cat-path-ends-head]
                                                                                         + [ls-path-ends-file] + [grep-path-ends-ls] + [test-path-ends-cat]
                                                                                         + [path-operand-ends-in-probe-name] (10 failed)
  A  drop the basename match      _command_word keeps the full path                      [full-path-ls] + [full-path-grep] (2 failed)
  A  drop the grep family         GREP_WORDS = {"grep"}                                   the egrep, fgrep, zgrep and rg arms (7 failed)
  B  delete secretary Glob clause secretary Session check: drop "Run Glob with path {session_dir} and pattern ./compact-summary.txt,"
                                                                                         test_site_names_its_glob_probe[agents/pact-secretary.md::**Session check.**] (1 failed)
  B  invert anchoring             secretary: ./compact-summary.txt -> compact-summary.txt (both)
                                                                                         same Session check row only (1 failed)
  B  delete harvest count mode    harvest Step 8: drop "output_mode count"               test_site_names_its_glob_probe[...Decide whether your section ex] (1 failed)
  B  invert refuse arm            harvest Step 8: "is NOT 0: refuse and report" -> "is 0: create it"
                                                                                         same harvest row only (1 failed)
  B  reintroduce grep -c          harvest Step 8: "count with grep -c or the Grep tool"  test_harvest_skill_carries_no_grep_count (1 failed)
  B  edit a bullet in one copy    delete, reverse or contradict a clause; put the in-process
                                  clause in another bullet                               test_the_copy_is_the_rule_whole[the copy] (1 failed)
  B  same edit in both copies     prose of a new or an older bullet; text under a new
                                  subheading or after a rule line; the last bullet dropped
                                                                                         test_the_copy_is_the_rule_whole (2 failed each)
  B  paragraph after the bullets  one copy: "When the session does not offer Glob, stop"
                                                                                         test_the_copy_is_the_rule_whole[the copy] + test_only_the_rule_and_the_two_harvest_steps_say_what_a_missing_tool_means (2 failed)
  B  contradict it elsewhere      a new bootstrap paragraph: the same sentence, or
                                  "If Glob isn't available, stop and report", or
                                  "In place of Glob, use ls"                             test_only_the_rule_and_the_two_harvest_steps_say_what_a_missing_tool_means (1 failed)
  B  find without the slash       both copies: '<folder>' -maxdepth 1                    test_the_copy_is_the_rule_whole + test_a_linked_folder_is_searched (4 failed)
  B  find without ! -type d       both copies                                            test_the_copy_is_the_rule_whole + test_a_folder_with_the_files_name_is_not_listed
                                                                                         + test_a_wildcard_folder_is_searched_at_its_own_depth (6 failed)
  B  find without -maxdepth 1     both copies                                            test_the_copy_is_the_rule_whole + test_a_file_in_a_subfolder_is_not_listed
                                                                                         + the three rows that take -maxdepth 1 out or replace it (10 failed)
  B  find with -iname             both copies                                            test_the_copy_is_the_rule_whole + test_a_name_that_differs_only_in_case_is_not_listed
                                                                                         (4 failed)
  B  second find, no slash        both copies: '<path>' -maxdepth 0                      test_the_copy_is_the_rule_whole + test_the_second_find_tells_a_missing_path_from_an_existing_one
                                                                                         (4 failed)
  B  test -e for find             both copies: test -e '<folder>/<file name>'            test_the_copy_is_the_rule_whole + test_no_instruction_file_carries_a_bare_probe + every
                                                                                         TestFindStandIn row except the folder with the file's name, the ./ name
                                                                                         and the second find (39 failed)
  B  grep -c for awk              both copies: grep -c '<pattern>' '<file>'              test_the_copy_is_the_rule_whole + test_no_instruction_file_carries_a_bare_probe
                                                                                         + the two zero-count rows, on exit 1, + the row with a + in its pattern
                                                                                         + test_a_zero_on_a_folder_is_told_from_a_zero_on_a_file (11 failed)
  B  awk without +0               both copies                                            test_the_copy_is_the_rule_whole + the two zero-count rows, on empty output (6 failed)
  B  no folder check after a 0    both copies: drop the find -H sentence, or its -H,     test_the_copy_is_the_rule_whole + test_a_zero_on_a_folder_is_told_from_a_zero_on_a_file
                                  -type d or -maxdepth 0, or write ! -type d             (4 failed each; "not a `Grep` error" for the outcome, 2)
  B  wrong or no quote escape     both copies: '\\'' becomes \\', or its sentence goes     test_the_copy_is_the_rule_whole + every row with a quote in a value (16 failed each)
  B  no name escape               both copies: drop the backslash sentence               test_the_copy_is_the_rule_whole + test_a_literal_name_is_matched_when_escaped_as_the_rule_says
                                                                                         (10 failed; with only the backslash left out of the list, 4)
  B  wrong slash escape           both copies: `/` as `/`                                test_the_copy_is_the_rule_whole + the docs/plans/ row (4 failed)
  B  wrong option for **          both copies: leave out `! -type d`                     test_the_copy_is_the_rule_whole + test_without_maxdepth_it_searches_subfolders
                                                                                         + the unreadable subfolder (6 failed)
  B  wrong folder-wildcard form  both copies: no -maxdepth <n>, or for ! -type d        test_the_copy_is_the_rule_whole + test_a_wildcard_folder_is_searched_at_its_own_depth
                                                                                         (4 failed each)
  B  wrong brace example          both copies: `*.md` or `*.[md,txt]`                    test_the_copy_is_the_rule_whole + test_braces_need_one_find_for_each_alternative
                                                                                         (4 failed each)
  B  edit a harvest stand-in      reverse a clause, or reword the sentence after it      test_harvest_names_its_own_stand_in[prune] (1 failed each)
  B  wrong harvest depth          -mindepth 1, -maxdepth 3 or -maxdepth 1                test_harvest_names_its_own_stand_in[orphan-recovery]
                                                                                         + test_only_journals_directly_in_a_session_folder_are_listed (2 failed each;
                                                                                         -maxdepth 1 also reds the unreadable session folder: 3 failed)
  B  harvest find, other parts    no ! -type d, or no trailing slash                     the same two (2 failed; without the slash, 3 as above)
  B  call, check, search nouns   MISSING_TOOL: always a result word, or never one       test_missing_tool_wordings_are_seen (3 failed), or
                                                                                         test_wordings_about_a_result_are_not_taken_for_a_missing_tool (4 failed)
  C  plant new prose probe        wrap-up: new paragraph "Read docs/plans/x.md if it exists."
                                                                                         test_no_paragraph_checks_an_optional_path_without_glob (1 failed)
  C  delete pin-memory Glob       pin-memory: drop both "Check the ... with Glob" sentences
                                                                                         pin-memory Arm B row + Arm C live test (2 failed)
  B  strip PREPARE Glob check     orchestrate: drop "Check it with Glob ..." and the emit's Glob clause
                                                                                         PREPARE row only (1 failed; the paragraph's
                                                                                         "If Glob finds nothing" keeps Arm C quiet)
  Population rename               skills/pact-handoff-harvest -> renamed dir              population test + 5 harvest rows + every other test that reads
                                                                                         the harvest skill (17 failed)
  Revert to the merge base        every instruction .md at the merge base with main        test_the_copy_is_the_rule_whole + both harvest sentences + test_only_the_rule_and_the_two_harvest_steps_say_what_a_missing_tool_means
                                                                                         + every test that runs a stand-in command (71 failed)
"""

from __future__ import annotations

import ast
import collections
import difflib
import gc
import os
import re
import shlex
import subprocess
import time
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent

# ---------------------------------------------------------------- population


def population(root: Path = PLUGIN_ROOT) -> list[Path]:
    files: list[Path] = []
    for sub in ("agents", "commands", "protocols"):
        files.extend(sorted((root / sub).glob("*.md")))
    files.extend(sorted((root / "skills").rglob("*.md")))
    return files


def _str_constants(trees) -> dict[str, str]:
    """Module-level NAME = "text" assignments whose name has one value across the hooks."""
    seen: dict[str, set] = {}
    for tree in trees:
        for node in tree.body:
            if (isinstance(node, ast.Assign) and len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name)
                    and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)):
                seen.setdefault(node.targets[0].id, set()).add(node.value.value)
    return {name: next(iter(vals)) for name, vals in seen.items() if len(vals) == 1}


def hook_texts(root: Path = PLUGIN_ROOT) -> list[tuple[str, str]]:
    """(file:line, text) for each string literal in hooks/**/*.py, docstrings excluded.

    An f-string's placeholder becomes the text of the str constant it names, so an
    emitted path held in a constant stays visible, and {x} otherwise.
    """
    files = sorted((root / "hooks").rglob("*.py"))
    trees = [ast.parse(p.read_text(encoding="utf-8")) for p in files]
    consts = _str_constants(trees)
    out = []
    for path, tree in zip(files, trees):
        rel = path.relative_to(root).as_posix()
        skip = set()
        for node in ast.walk(tree):
            body = getattr(node, "body", None)
            if isinstance(body, list) and body and isinstance(body[0], ast.Expr) \
                    and isinstance(body[0].value, ast.Constant):
                skip.add(id(body[0].value))
            if isinstance(node, ast.JoinedStr):
                skip.update(id(v) for v in node.values)
        for node in ast.walk(tree):
            if isinstance(node, ast.JoinedStr):
                text = "".join(
                    v.value if isinstance(v, ast.Constant)
                    else consts.get(v.value.id, "{x}") if isinstance(v.value, ast.Name) else "{x}"
                    for v in node.values)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
                text = node.value
            else:
                continue
            out.append((f"{rel}:{node.lineno}", text))
    return out


def instruction_texts(root: Path = PLUGIN_ROOT) -> list[tuple[str, str]]:
    texts = [(p.relative_to(root).as_posix(), p.read_text(encoding="utf-8")) for p in population(root)]
    return texts + hook_texts(root)


EDITED_SITES = (
    "agents/pact-secretary.md",
    "agents/pact-orchestrator.md",
    "agents/pact-auditor.md",
    "commands/comPACT.md",
    "commands/orchestrate.md",
    "commands/plan-mode.md",
    "commands/peer-review.md",
    "commands/pin-memory.md",
    "protocols/pact-audit.md",
    "protocols/pact-workflows.md",
    "protocols/pact-protocols.md",
    "skills/pact-agent-teams/SKILL.md",
    "skills/pact-handoff-harvest/SKILL.md",
)

FENCE = "```"
FENCE_MARKS = ("```", "~~~")


def _fence_mark(line: str) -> str | None:
    """The fence marker a line opens or closes with, or None."""
    stripped = line.lstrip()
    for mark in FENCE_MARKS:
        if stripped.startswith(mark):
            return mark
    return None


def _read(rel: str, root: Path = PLUGIN_ROOT) -> str:
    return (root / rel).read_text(encoding="utf-8")


def _unfenced_lines(text: str) -> list[str]:
    """Lines outside fences, headings dropped; fence and heading lines become blank."""
    out, fence = [], None
    for line in text.splitlines():
        mark = _fence_mark(line)
        if mark and fence in (None, mark):
            fence = None if fence else mark
            out.append("")
            continue
        if fence or re.match(r"\s*#{1,6}\s", line):
            out.append("")
            continue
        out.append(line)
    return out


def paragraphs(text: str) -> list[str]:
    """Blank-line-delimited paragraphs, fences and headings stripped."""
    paras, cur = [], []
    for line in _unfenced_lines(text):
        if line.strip():
            cur.append(line)
        elif cur:
            paras.append("\n".join(cur))
            cur = []
    if cur:
        paras.append("\n".join(cur))
    return paras


def _plain(s: str) -> str:
    return s.replace("`", "")


class TestPopulation:
    def test_population_is_non_empty_and_holds_every_edited_site(self):
        rels = {p.relative_to(PLUGIN_ROOT).as_posix() for p in population()}
        assert len(rels) > 50, f"instruction population collapsed to {len(rels)} files"
        missing = [s for s in EDITED_SITES if s not in rels]
        assert not missing, f"edited sites missing from the population: {missing}"


# ---------------------------------------------------------------- Arm A

# The commands the lint covers, matched on a word's basename: ls, stat, cat, head,
# tail, wc, less, more, file, du, nl; test, [ and [[ with a file operator; grep,
# egrep, fgrep, zgrep and rg with -q or -c (or their long forms).
PROBE_WORDS = frozenset({"ls", "stat", "cat", "head", "tail", "wc", "less", "more", "file", "du", "nl"})
GREP_WORDS = frozenset({"grep", "egrep", "fgrep", "zgrep", "rg"})
TEST_WORDS = frozenset({"test", "[", "[["})
TEST_FILE_OP = re.compile(r"-[abcdefghkprsuwxGLNOS]$")
GREP_QUIET_OR_COUNT = re.compile(r"(?:^|\s)(?:-(?:(?![efABCmdD])[A-Za-z])*[cq]\S*|--(?:quiet|silent|count))(?:\s|$)")
# A pipe (also a markdown-escaped one) or a closing paren ends a command's operands.
STAGE_END = re.compile(r"(\\?\||\))")
PATHLIKE = re.compile(r"[/{~$]|\.\w{1,5}\b|<[^<>]*\bfile>")
# Only a fallback makes a probe exit 0 on absence; X && Y still fails when X does.
# A guard covers only the commands of its own list: an || covers every command
# before it in that and-or list, and an if/elif/while/until condition covers its list.
CONDITION = re.compile(r"^\s*(?:if|elif|while|until|!)\s")
# The paths an if/elif condition tests; a command in its then-body that reads one
# of them is guarded by that test.
TESTED_PATH = re.compile(r"(?:test|\[\[?)\s+-[bcdefghkprsuwxGLNOS]\s+(\S+)")
# An -a, -o or ! inside one test joins it with another test.
COMPOUND_TEST = re.compile(r"\s(?:-a|-o|!)\s")
BODY_END = re.compile(r"^\s*(?:fi|else|elif)\b")
# cat of a task file piped to jq is a read of a file that exists, not a probe. A task
# file is the task store's <config dir>/tasks/<team>/<id>.json, or the <task file> placeholder.
TASK_FILE_READ = re.compile(
    r"<task file>|(?:\}|\.claude|\{config_dir\})/tasks/[^/\s\"']+/[^/\s\"']+\.json"
)
SPAN = re.compile(r"`([^`\n]+)`")


def units(text: str):
    """(line_no, unit) for every inline span outside fences and every fenced line."""
    fence = None
    for no, line in enumerate(text.splitlines(), 1):
        mark = _fence_mark(line)
        if mark and fence in (None, mark):
            fence = None if fence else mark
            continue
        if fence:
            yield no, line
        else:
            for m in SPAN.finditer(line):
                yield no, m.group(1)


# grep options that take an argument: the last one in a short cluster takes the
# next token unless the cluster carries it; a long one takes it unless joined by =.
GREP_ARG_SHORT = "efABCmdD"
GREP_ARG_LONG = re.compile(
    r"--(?:regexp|file|after-context|before-context|context|max-count|directories|devices"
    r"|include|exclude|exclude-dir|exclude-from|label|binary-files)$"
)


def grep_file_operands(rest: str) -> str:
    """The operands of a grep that name files: an option's argument is skipped,
    -e/-f (or --regexp/--file) supply the pattern, and otherwise the first
    operand is the pattern."""
    try:
        tokens = shlex.split(rest)
    except ValueError:
        return rest
    files, has_pattern, takes_arg, options_end = [], False, False, False
    for token in tokens:
        if takes_arg:
            takes_arg = False
        elif token == "--" and not options_end:
            options_end = True
        elif token.startswith("--") and not options_end:
            name = token.split("=", 1)[0]
            if name in ("--regexp", "--file"):
                has_pattern = True
            takes_arg = "=" not in token and bool(GREP_ARG_LONG.match(name))
        elif token.startswith("-") and len(token) > 1 and not options_end:
            for at, letter in enumerate(token[1:], 1):
                if letter in GREP_ARG_SHORT:
                    has_pattern = has_pattern or letter in "ef"
                    takes_arg = at == len(token) - 1
                    break
        elif not has_pattern:
            has_pattern = True
        else:
            files.append(token)
    return " ".join(files)


def _and_or_lists(unit: str):
    """The unit's and-or lists, split on ; and newlines outside quotes, each as
    (commands, operators) split on && and || outside quotes. Inside quotes, ; & | )
    become _ so no later pattern reads them as shell syntax."""
    lists, cmds, ops, cur, quote, i = [], [], [], "", None, 0
    while i < len(unit):
        c = unit[i]
        if quote:
            if c == quote:
                quote = None
            cur += "_" if c in ";&|)" else c
        elif c in "'\"":
            quote = c
            cur += c
        elif c == "\\" and i + 1 < len(unit):
            cur += unit[i:i + 2]
            i += 1
        elif c in ";\n":
            lists.append((cmds + [cur], ops))
            cmds, ops, cur = [], [], ""
        elif unit[i:i + 2] in ("&&", "||"):
            cmds.append(cur)
            ops.append(unit[i:i + 2])
            cur = ""
            i += 1
        else:
            cur += c
        i += 1
    lists.append((cmds + [cur], ops))
    return lists


def _operands(text: str) -> set:
    try:
        return set(shlex.split(text))
    except ValueError:
        return set(text.split())


def commands(unit: str):
    """(command, guarded) for each command of a unit. An || guards every command
    before it in its and-or list; an if/elif/while/until condition guards its own
    list; a then-body command guards nothing but is itself guarded when it reads a
    path its if-condition tested."""
    tested = set()
    for cmds, ops in _and_or_lists(unit):
        head = cmds[0]
        if BODY_END.match(head):
            tested = set()
        condition = bool(CONDITION.match(head))
        if re.match(r"^\s*(?:if|elif)\s", head):
            # A negated or compound condition does not prove one path exists, so it
            # guards no read.
            negated = re.match(r"^\s*(?:if|elif)\s+!", head)
            compound = len(cmds) > 1 or COMPOUND_TEST.search(head)
            tested = set() if negated or compound else {
                p.strip("\"'") for p in TESTED_PATH.findall(head)}
        for i, cmd in enumerate(cmds):
            reads_tested = bool(tested) and not condition and bool(
                {p.strip("\"'") for p in _operands(cmd)} & tested)
            yield cmd, condition or "||" in ops[i:] or reads_tested


def _words(text: str) -> list[str]:
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


def _command_word(token: str) -> str:
    """The command a token names: its basename when it has no folder or sits in a
    bin folder (/bin/ls), else the token itself, so a path operand that ends in a
    probe name (/a/b/cat) names no command."""
    word = re.split(r"[(`{]", token)[-1]
    folder = os.path.dirname(word)
    return os.path.basename(word) if not folder or os.path.basename(folder) == "bin" else word


def _qualifies(word: str, first: str, has_path: bool, has_quiet: bool) -> bool:
    """Whether a probe word starts a probe that can count: a test word with a file
    operator, a grep-family word with -q or -c, any other probe word with a path."""
    if word in TEST_WORDS:
        return bool(TEST_FILE_OP.match(first))
    if word in GREP_WORDS:
        return has_quiet
    return has_path


def stage_is_probe(stage: str, piped_to: str) -> bool:
    """True when any word of a pipeline stage is a probe command with a path-like
    operand after it, whatever words come before it: a wrapper needs no list. A
    probe's operands run to the next word that starts a qualifying probe, so a probe
    word used as an operand (grep -q test F) does not cut them, and the scan from
    the right reads each word a bounded number of times."""
    tokens = _words(stage)
    words = [_command_word(token) for token in tokens]
    starts, end, has_path, has_quiet = [], len(tokens), False, False
    for i in range(len(tokens) - 1, -1, -1):
        word = words[i]
        if word in PROBE_WORDS or word in GREP_WORDS or word in TEST_WORDS:
            first = tokens[i + 1] if i + 1 < end else ""
            if _qualifies(word, first, has_path, has_quiet):
                starts.append((i, end))
                end, has_path, has_quiet = i, False, False
                continue
        token = tokens[i]
        has_path = has_path or bool(PATHLIKE.search(token)) or token.endswith("file>")
        has_quiet = has_quiet or bool(GREP_QUIET_OR_COUNT.search(token))
    for i, stop in reversed(starts):
        word, rest = words[i], tokens[i + 1:stop]
        if word in TEST_WORDS:
            operands = " ".join(rest[1:])
        elif word in GREP_WORDS:
            operands = grep_file_operands(shlex.join(rest))
        else:
            operands = " ".join(rest)
        if not PATHLIKE.search(operands):
            continue
        if word == "cat" and TASK_FILE_READ.search(operands) and re.match(r"\s*jq\b", piped_to):
            continue
        return True
    return False


def _strip_comments(unit: str) -> str:
    """Each line of unit up to a # that starts a word outside quotes."""
    lines = []
    for line in unit.split("\n"):
        quote = None
        for i, c in enumerate(line):
            if quote:
                quote = None if c == quote else quote
            elif c in "'\"":
                quote = c
            elif c == "#" and (i == 0 or line[i - 1].isspace()):
                line = line[:i]
                break
        lines.append(line)
    return "\n".join(lines)


def unit_is_bare_probe(unit: str) -> bool:
    for cmd, guarded in commands(_strip_comments(unit)):
        if guarded:
            continue
        parts = STAGE_END.split(cmd)
        stages, ends = parts[0::2], parts[1::2]
        for k, stage in enumerate(stages):
            piped_to = stages[k + 1] if k < len(ends) and ends[k].endswith("|") else ""
            if stage_is_probe(stage, piped_to):
                return True
    return False


def arm_a_violations(root: Path = PLUGIN_ROOT) -> list[str]:
    hits = []
    for label, text in instruction_texts(root):
        for no, unit in units(text):
            if unit_is_bare_probe(unit):
                hits.append(f"{label}:{no}: {unit.strip()[:160]}")
    return hits


def scan_cpu_time(unit: str) -> float:
    """CPU seconds one scan of unit takes, with the garbage collector off; the
    collector is turned back on only if it was on before."""
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        start = time.process_time()
        assert not unit_is_bare_probe(unit)
        return time.process_time() - start
    finally:
        if was_enabled:
            gc.enable()


class TestArmAShellShapeLint:
    @pytest.mark.parametrize(
        "unit",
        [
            "ls -la {session_dir}/compact-summary.txt",
            "grep -c '^## x' \"{ledger path}\"",
            "cat {session_dir}/x.txt",
            '  test -f "$P"',
            "stat ~/.claude/x",
            '[[ -f "$P" ]]',
            "test -x /a/b",
            "ls x.txt && echo found",
            "grep -q '^x' {session_dir}/notes.md",
            'head -5 "$F"',
            "wc -l docs/plans/x.md",
            "grep -q -e '^x' {session_dir}/notes.md",
            "grep -q -e -x /a/b.txt",
            "grep -e '^x' -q /a/b.txt",
            "grep --quiet '^x' /a/b.txt",
            "grep --count '^x' {session_dir}/notes.md",
            "grep --silent '^x' /a/b.txt",
            "grep -qA3 '^x' /a/b.txt",
            "grep -A 3 -q '^x' /a/b.txt",
            "grep -q --max-count=1 '^x' /a/b.txt",
            "ls /a/b.txt; foo || true",
            "if true; then :; fi; ls /a/b.txt",
            "foo || ls /a/b.txt",
            "cat /a/b.txt | head",
            "cat {session_dir}/x.json | jq .",
            'cat "$HOME/.claude/tasks/t/1.json" | head -5',
            "grep -q ';' /a/b.txt",
            "cat {project}/tasks/notes.md | jq .",
            "cat docs/tasks/a/b.json | jq .",
            "if test -f /a/b; then cat /a/c; fi",
            "if test -f /a/b; then :; fi; cat /a/b",
            "echo 'x;' ; ls /a/b.txt",
            "grep -q 'a&b' /a/b.txt",
            "grep -q 'a|b' /a/b.txt",
            "grep -q 'a)b' /a/b.txt",
            "cat <task file> | head",
            "if ! test -f /a/b; then cat /a/b; fi",
            "if ! [ -f /a/b ]; then cat /a/b; fi",
            'if [ -n "$P" ]; then cat "$P"; fi',
            'if test -z "$P"; then cat "$P"; fi',
            "if test -f /a && ! test -f /b; then cat /b; fi",
            "if test -f /a || test -f /b; then cat /a; fi",
            "if [ -f /a -o -f /b ]; then cat /a; fi",
            "if test -a /a/b; then cat /a/b; fi",
            "tail -20 /a/b.log",
            "wc -c /a/b.txt",
            "less /a/b.txt",
            "more /a/b.txt",
            "file /a/b.bin",
            "du -sh /a/b",
            "nl /a/b.txt",
            "sudo ls /a/b.txt",
            "sudo -u root cat /a/b.txt",
            "env LC_ALL=C head -5 /a/b.txt",
            "timeout 5 stat /a/b",
            "nice -n 5 wc -l /a/b.txt",
            "nohup cat /a/b.log",
            "command ls /a/b",
            "exec cat /a/b.txt",
            "time ls /a/b",
            "stdbuf -oL tail /a/b.log",
            "xargs cat /a/b.txt",
            "sudo -E env X=1 ls /a/b",
            "doas ls /a/b.txt",
            "unbuffer -p cat /a/b.txt",
            "grep -q '#x' /a/b.txt",
            "ls /a/b.txt # list it",
            "sudo -u root -g wheel tail /a/b.log",
            "/bin/ls /a/b.txt",
            "/usr/bin/grep -q x /a/b.txt",
            "egrep -q x /a/b.txt",
            "fgrep -c x /a/b.txt",
            "zgrep -q x /a/b.gz",
            "rg -c x /a/b.txt",
            "rg -q x /a/b.txt",
            "rg --count x /a/b.txt",
            "rg --quiet x /a/b.txt",
            "grep -q ' #x' /a/b.txt",
            "grep -q test /a/b.txt",
            "grep -qF 'test' notes.md",
            "grep -c '[' /a/b.txt",
            "wc -l test /a/b.txt",
            "ls /a/b/cat",
            "cat {session_dir}/head",
            "ls ~/.claude/x/file",
            "grep -q x /a/ls",
            "test -f /a/b/cat",
            "test -e '<repository root>/docs/plans/{feature-slug}-plan.md' && echo PRESENT",
        ],
        ids=["ls", "grep-c", "cat", "fenced-test-f", "stat", "double-bracket", "test-x", "and-only",
             "grep-q", "head", "wc-l", "grep-q-e", "grep-e-dash-pattern", "grep-e-before-q",
             "grep-long-quiet", "grep-long-count", "grep-long-silent", "grep-attached-arg",
             "grep-arg-then-file", "grep-long-arg-joined", "guard-in-another-list", "if-block-then-probe",
             "fallback-runs-probe", "cat-piped-to-head", "cat-non-task-file-to-jq", "cat-task-file-to-head",
             "quoted-semicolon-in-pattern", "tasks-dir-not-task-store", "docs-tasks-json", "then-body-reads-other-path",
             "read-after-fi", "quoted-semicolon-before-probe", "quoted-ampersand-in-pattern", "quoted-pipe-in-pattern",
             "quoted-paren-in-pattern", "task-file-placeholder-to-head", "negated-test-then-read",
             "negated-bracket-then-read", "string-test-n-then-read", "string-test-z-then-read",
             "compound-and-negated-then-read", "compound-or-then-read",
             "one-test-or-then-read", "test-a-then-read",
             "tail", "wc-c", "less", "more", "file", "du", "nl", "sudo", "sudo-option-arg", "env-assignment", "timeout", "nice", "nohup", "command", "exec", "time", "stdbuf", "xargs", "chained-wrappers",
             "doas", "unlisted-wrapper", "quoted-hash-pattern", "probe-before-comment", "wrapper-two-option-args",
             "full-path-ls", "full-path-grep", "egrep-q", "fgrep-c", "zgrep-q", "rg-c", "rg-q", "rg-long-count",
             "rg-long-quiet", "quoted-space-hash-pattern",
             "grep-q-test-pattern", "grep-qF-test-pattern", "grep-c-bracket-pattern", "wc-test-operand",
             "ls-path-ends-cat", "cat-path-ends-head", "ls-path-ends-file", "grep-path-ends-ls",
             "test-path-ends-cat", "symlink-confirm-without-fallback"],
    )
    def test_positive_controls_are_flagged(self, unit):
        assert unit_is_bare_probe(unit), f"Arm A missed a bare probe: {unit!r}"

    @pytest.mark.parametrize(
        "unit",
        [
            "cat F | jq .x",
            "test -f P && echo A || echo B",
            '[ -n "$X" ] || exit 1',
            'if [ -f "$P" ]; then',
            "ls",
            "test",
            "ls x.txt || true",
            "until test -f /a/b; do sleep 1; done",
            "echo \"$TOKEN\" | grep -qE '^\\d+:[A-Za-z0-9_-]{35}$'",
            "git log --oneline | head -20",
            "cmd | grep -A 3 -q a/b",
            "cmd | grep -m 1 --count x.y",
            "cmd | grep --max-count 1 --quiet a/b",
            "cmd | grep --context 2 -c a/b",
            "cmd | grep --quiet a/b",
            "ls /a/b.txt || true; echo done",
            "test -f /a/b && echo A || echo B",
            "if test -f /a/b && grep -q x /a/b; then",
            'cat "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/tasks/{team_name}/{taskId}.json" | jq .metadata',
            "cat <task file> | jq ...",
            "if test -f /a/b; then cat /a/b; fi",
            'if [ -f "$P" ]; then cat "$P"; fi',
            "cat {config_dir}/tasks/{team_name}/{taskId}.json | jq .",
            "grep -q 'a;b' /a/b.txt || true",
            "git log | tail -5",
            "sudo echo /a/b.txt",
            "du -sh",
            "env X=1 make all",
            "# exit 2: context file missing/unreadable",
            "cmd  # then cat /a/b.txt",
            "grep -q '#x' -",
            "# exit (2): context file missing/unreadable",
            "rg x /a/b.txt",
            "egrep x /a/b.txt",
            "find /a -name b.txt",
            "cp /a/b/file /c/d.txt",
            "test -e '<repository root>/docs/plans/{feature-slug}-plan.md' && echo PRESENT || echo ABSENT",
            "test -e '/r/docs/plans/x-plan.md' -o -L '/r/docs/plans/x-plan.md' && echo PRESENT || echo ABSENT",
        ],
        ids=["cat-pipe", "guarded-test", "string-test", "if-guard", "bare-ls-word", "bare-test-word",
             "or-fallback", "until-guard", "grep-q-stdin", "head-stdin", "grep-short-arg-stdin",
             "grep-m-arg-stdin", "grep-long-arg-stdin", "grep-context-arg-stdin", "grep-long-quiet-stdin",
             "fallback-in-own-list", "and-or-fallback", "if-condition-and-list", "task-file-to-jq",
             "task-file-placeholder-to-jq", "then-body-reads-tested-path", "then-body-reads-tested-var",
             "config-dir-task-store-to-jq", "quoted-semicolon-with-fallback",
             "tail-stdin", "wrapper-non-probe", "du-no-path", "env-non-probe",
             "comment-line", "trailing-comment", "quoted-hash-pattern-stdin",
             "comment-with-paren", "rg-no-count", "egrep-no-quiet", "find-not-covered",
             "path-operand-ends-in-probe-name", "symlink-confirm",
             "symlink-confirm-dash-L"],
    )
    def test_negative_controls_pass(self, unit):
        assert not unit_is_bare_probe(unit), f"Arm A flagged a non-probe: {unit!r}"

    @pytest.mark.parametrize("word", ["sudo -x ", "grep -q ", "cat "], ids=["sudo-x", "grep-q", "cat"])
    def test_scan_cpu_time_grows_well_below_quadratically(self, word):
        # The CPU time of a text against that of eight texts an eighth of its length, the
        # same number of words: a linear scan gives about 1 and a quadratic one about 8.
        # A runner can slow down for part of a second. One short run fits between two such
        # phases and one long run does not, so the two sides are never compared run by run:
        # both take the same time, four short runs go before each long one and four after,
        # and the sums of five rounds are compared. A core that slows down a lot can still
        # tip one try over the limit, so only three tries in a row fail. The first size only
        # stops a scan that is quadratic in every word before the second size keeps it busy
        # for hours; the limit of the second is below the 2.3 of a scan that rereads for a
        # tenth of its words.
        for size, limit in ((3_000, 4), (30_000, 1.5)):
            short_unit = word * (size // len(word))
            long_unit = short_unit * 8
            ratios = []
            while len(ratios) < 3 and min(ratios, default=limit) >= limit:
                short = long = 0.0
                for _ in range(5):
                    short += sum(scan_cpu_time(short_unit) for _ in range(4))
                    long += scan_cpu_time(long_unit)
                    short += sum(scan_cpu_time(short_unit) for _ in range(4))
                ratios.append(long / short)
            assert min(ratios) < limit, (
                f"{', '.join(f'{ratio:.2f}' for ratio in ratios)}x the CPU time for the same words in one "
                f"text of {len(long_unit):,} characters as in eighths of it, limit {limit}"
            )

    @pytest.mark.parametrize("enabled", [True, False])
    def test_scan_cpu_time_leaves_the_gc_state_as_it_found_it(self, enabled):
        was_enabled = gc.isenabled()
        if enabled:
            gc.enable()
        else:
            gc.disable()
        try:
            scan_cpu_time("echo hi")
            assert gc.isenabled() is enabled
        finally:
            if was_enabled:
                gc.enable()
            else:
                gc.disable()

    def test_a_dash_a_is_and_not_a_file_test(self):
        # -a is the AND of COMPOUND_TEST, so it must not also name a tested path.
        assert TESTED_PATH.findall("if test -a /a/b") == []
        assert COMPOUND_TEST.search("if test -a /a/b")

    def test_a_fenced_probe_is_seen_line_by_line(self):
        text = "intro\n" + FENCE + "bash\nX=1\nls -la \"$X\"/f.txt\n" + FENCE + "\n"
        assert [u for _, u in units(text) if unit_is_bare_probe(u)] == ['ls -la "$X"/f.txt']

    def test_a_tilde_fenced_probe_is_seen_and_a_nested_marker_does_not_close_it(self):
        text = "intro\n~~~bash\n```\nls -la \"$X\"/f.txt\n~~~\nls -la after/f.txt\n"
        assert [u for _, u in units(text) if unit_is_bare_probe(u)] == ['ls -la "$X"/f.txt']

    def test_no_instruction_file_carries_a_bare_probe(self):
        hits = arm_a_violations()
        assert not hits, (
            "bare existence probes. Read a file that always exists with the Read tool; "
            "check one that may be missing with the Glob tool, and a line in it with the "
            "Grep tool in count mode once Glob shows it exists. Do not add a || true "
            "guard instead.\n" + "\n".join(hits)
        )


# ---------------------------------------------------------------- Arm B

# (file, anchor, required substrings, expected paragraph count)
REGISTRY = (
    ("protocols/pact-protocols.md", "When debugging session start failures that produce no per-session directory",
     ("check for this log with the Glob tool", "path {config_dir}/pact-sessions", "pattern ./_session_init_failures.log",
      "Read it only if Glob returns it"), 1),
    ("protocols/pact-state-recovery.md", "When debugging session start failures that produce no per-session directory",
     ("check for this log with the Glob tool", "path {config_dir}/pact-sessions", "pattern ./_session_init_failures.log",
      "Read it only if Glob returns it"), 1),
    # Secretary step 4: one clause per outcome, each with its next action.
    ("agents/pact-secretary.md", "Check for compact summary",
     ("Take your session directory {session_dir} from your Session context.",
      "If your Session context injected none, resolve the session directory with the resolution step your "
      "pact-handoff-harvest skill defines and use the directory it returns;",
      "if that step fails, you have no session directory, so skip the session check and go to the root check."), 1),
    ("agents/pact-secretary.md", "**Session check.**",
     ("Run Glob with path {session_dir} and pattern ./compact-summary.txt, and take the first of these that applies:",
      "If Glob returns it, Read it and skip the root check."
      " If the Read returns it, process it as below; if the Read errors, leave the file where it is, report the error and the file's path in the session briefing, and go on to step 5.",
      "If Glob returns nothing, go to the root check.",
      "If that first Glob errors with Directory does not exist for an injected {session_dir}, the injected "
      "directory is wrong: resolve the session directory with the resolution step your pact-handoff-harvest "
      "skill defines, use the directory it returns as your session directory from here on, and run the same "
      "Glob once against it.",
      "If that Glob returns it, Read it and skip the root check."
      " If the Read returns it, process it as below; if the Read errors, leave the file where it is, report the error and the file's path in the session briefing, and go on to step 5.",
      "If the resolution step fails, or that Glob returns nothing or errors, go on to the root check.",
      "On any other Glob error, including Directory does not exist for a directory the resolution step "
      "returned, go to the root check.",
      "**Root check**, run ONCE: Glob with path {config_dir}/pact-sessions and pattern ./compact-summary.txt.",
      "If Glob returns it, Read it."
      " If the Read returns it, process it as below; if the Read errors, leave the file where it is, report the error and the file's path in the session briefing, and go on to step 5.",
      "If Glob returns nothing, or errors with Directory does not exist for {config_dir}/pact-sessions, there is no"
      " summary to read: go on to step 5.",
      "On any other Glob error, report the error in the session briefing and go on to step 5."), 1),
    ("agents/pact-secretary.md", "To process a summary you read",
     ("compare it against pact-memory context", "include the findings in the session briefing",
      "and archive it as described below."), 1),
    ("agents/pact-secretary.md", "Never test for either file",
     ("Never test for either file with ls, stat, test, cat, head, wc -l, grep -q, grep -c or Read",
      "never shorten the pattern to a bare compact-summary.txt"), 1),
    ("agents/pact-secretary.md", "**Archive that file. Never delete it.**",
     ("Use the session directory you settled on above: the injected one, or the one the resolution step returned.",
      "To confirm the move, run Glob with path that session directory and pattern ./ followed by the archive "
      "name, then Read the file Glob returns.",
      "If Glob returns it and the Read returns its content, report that absolute path in the session briefing.",
      "Otherwise, when Glob returns nothing or errors, or the Read errors or shows the file empty, report the "
      "move as failed in the briefing."), 1),
    ("agents/pact-secretary.md", "The file is single-use",
     ("If that resolution step itself fails, or the move fails, leave the file where it is and report that in "
      "the briefing.",), 1),
    ("skills/pact-handoff-harvest/SKILL.md", "Decide whether your section exists",
     ("pattern ./session_processed_tasks.md", "Grep", "output_mode count",
      "pattern ^## team={your team_id}", "is NOT 0: refuse and report"), 1),
    ("skills/pact-handoff-harvest/SKILL.md", "Enumerate the sections with the Grep tool rather than by reading the file",
     ("First check that the ledger exists with Step 8's Glob check.",
      "there is nothing to prune: skip this item.",
      "On any other Glob error, prune nothing and report the error to the team-lead.",
      "path {ledger path}, pattern ^## team=, output_mode content, -n true, head_limit 0",
      "no lines means there is no section to prune",
      "A Grep error means the sections cannot be enumerated: prune nothing and report the error to the team-lead."), 1),
    ("skills/pact-handoff-harvest/SKILL.md", "**Address.**",
     ("find '{config_dir}/pact-sessions/' -mindepth 2 -maxdepth 2 -type d -name 'XXXXXXXX-*'",
      "exits 0 when none match", "or a non-zero exit mean the section cannot be verified: it stays"), 1),
    ("skills/pact-handoff-harvest/SKILL.md", "**Existence.**",
     ("pattern ./{project}/{session_id}/session-journal.jsonl", "path {config_dir}/pact-sessions",
      "are the last two folder names of the session directory",
      "whether it came from the header or from the find line",
      "A Glob error, such as {config_dir}/pact-sessions not existing, means the section cannot be verified: it stays."), 1),
    ("skills/pact-handoff-harvest/SKILL.md", "Look for session-journal.jsonl in",
     ("pattern ./{project}/*/session-journal.jsonl", "path {config_dir}/pact-sessions",
      "If Glob reports its results truncated, set them aside and split the search by the first character"
      " of the session folder name",
      "plus one with ./{project}/[!0-9a-f]*/session-journal.jsonl for a folder that starts with any other character",
      "add a Glob for a folder named exactly that prefix",
      "plus one with ./{project}/0[!0-9a-f]*/session-journal.jsonl for a next character outside 0-9 and a-f",
      "A search with [!0-9a-f] in its pattern is not split further: if it is truncated, process the matches it"
      " returned and report to the team-lead that it was truncated, naming its pattern.",
      "Keep splitting the other searches until none is truncated, then process every match of the untruncated"
      " searches.",
      "If any Glob in this step errors, skip this recovery and report the error to the team-lead.",
      "If that name is not a project by the rule in item 1 (**Address**) of the prune in Consolidation Step 3,"
      " skip this recovery and report the name to the team-lead"), 1),
    ("agents/pact-auditor.md", "decision-logs/{feature}-{domain}.md exists and is non-empty",
     ("check with Glob, path the repository root, pattern ./docs/decision-logs/{feature}-{domain}.md,"
      " then Read the file Glob returns to check it is non-empty.",
      "Emit YELLOW with the expected path if it is absent or empty.",
      "If Glob or the Read errors, emit YELLOW naming the expected path and the error."), 1),
    ("protocols/pact-audit.md", "decision-logs/{feature}-{domain}.md exists and is non-empty",
     ("check with Glob, path the repository root, pattern ./docs/decision-logs/{feature}-{domain}.md,"
      " then Read the file Glob returns to check it is non-empty.",
      "Emit YELLOW with the expected path if it is absent or empty.",
      "If Glob or the Read errors, emit YELLOW naming the expected path and the error."), 1),
    ("protocols/pact-protocols.md", "decision-logs/{feature}-{domain}.md exists and is non-empty",
     ("check with Glob, path the repository root, pattern ./docs/decision-logs/{feature}-{domain}.md,"
      " then Read the file Glob returns to check it is non-empty.",
      "Emit YELLOW with the expected path if it is absent or empty.",
      "If Glob or the Read errors, emit YELLOW naming the expected path and the error."), 1),
    ("commands/comPACT.md", "briefly if they exist",
     ("find them with the Glob tool, path the worktree, pattern ./docs/plans/**/*.md, then ./docs/preparation/**/*.md, then ./docs/architecture/**/*.md;"
      " zero matches means that folder holds none.",), 2),
    ("protocols/pact-workflows.md", "briefly if they exist",
     ("find them with Glob, path the repository root, pattern ./docs/plans/**/*.md, then ./docs/preparation/**/*.md, then ./docs/architecture/**/*.md;"
      " zero matches means that folder holds none",), 1),
    ("protocols/pact-protocols.md", "briefly if they exist",
     ("find them with Glob, path the repository root, pattern ./docs/plans/**/*.md, then ./docs/preparation/**/*.md, then ./docs/architecture/**/*.md;"
      " zero matches means that folder holds none",), 1),
    ("commands/orchestrate.md", "Check for plan** in",
     ("Glob, path the repository root, pattern ./docs/plans/*.md; zero matches means no plan exists",), 1),
    ("commands/plan-mode.md", "If a plan already exists for this feature slug",
     ("check with Glob, path the repository root, pattern ./docs/plans/{feature-slug}-plan.md;"
      " a match is the existing plan, zero matches means no plan exists,",
      "and on a Glob error stop and report the error to the user without writing the plan; before acting on zero matches,"
      " run test -e '<repository root>/docs/plans/{feature-slug}-plan.md' -o -L '<repository root>/docs/plans/{feature-slug}-plan.md'"
      " && echo PRESENT || echo ABSENT, and on PRESENT treat the plan as existing"), 1),
    ("commands/plan-mode.md", "Orchestrator should check for existing plan",
     ("with Glob, path the repository root, pattern ./docs/plans/*.md; zero matches means no plan exists",), 1),
    ("commands/peer-review.md", "Spawn result.",
     ("check whether the review doc exists with Glob, path the repository root,"
      " pattern ./docs/review/<review doc file name>, before you Read it; zero matches means it does not exist.",
      "If Glob or the Read errors, give the user the error, the subagent's agentId and every placeholder value it was"
      " dispatched with, and stop: do not create or overwrite the review doc.",
      "Otherwise, record the subagent's agentId at once",
      "create the review doc with that section if it does not exist yet; before creating it, run"
      " test -e '<repository root>/docs/review/<review doc file name>' -o -L '<repository root>/docs/review/<review doc file name>'"
      " && echo PRESENT || echo ABSENT, and on PRESENT Read it and record into it."), 1),
    ("commands/bootstrap.md", "Last-resort fallback for {plugin_root}",
     ("first read <config dir>: the absolute path in $CLAUDE_CONFIG_DIR when it is set and not empty, and otherwise"
      " the absolute path of the .claude folder in your home folder, never a path that starts with ~.",
      "Then check the plugin's protocols link with Glob, path <config dir>/protocols/pact-plugin and pattern ./pact-protocols.md.",
      "Give the link itself as path: Glob follows neither a link inside pattern nor a .. after a link in path.",
      "If Glob returns the file, use",
      "On zero matches or a Glob error, stop and report the issue to the user rather than continuing with a broken path.",), 1),
    ("commands/pin-memory.md", "Target file",
     ("Run the .claude/CLAUDE.md check with Glob: path the project directory, pattern ./.claude/CLAUDE.md.",
      "Run the CLAUDE.md check with Glob: path the project directory, pattern ./CLAUDE.md.",
      "Confirm a check that returns nothing with standalone find calls, each started at a folder that exists.",
      "For the CLAUDE.md check, run find '<project directory>/' -maxdepth 1 -name 'CLAUDE.md': a printed path means"
      " the file exists and no output means it does not.",
      "For the .claude/CLAUDE.md check, run the .claude find, find '<project directory>/' -maxdepth 1 -name '.claude':"
      " no output means the file does not exist, and a printed path only means run the find inside .claude/,"
      " find '<project directory>/.claude/' -maxdepth 1 -name 'CLAUDE.md', whose printed path means the file exists"
      " and whose no output means it does not.",
      "For either check, on a find error, stop and tell the user."), 1),
    ("commands/orchestrate.md", "Emit artifact_paths for auditor decision-logs",
     ("check with Glob, path the worktree, pattern ./docs/decision-logs/{feature}-*.md; when ≥1 is present",), 1),
    ("commands/plan-mode.md", "Try the names {feature-slug}-plan-{YYYY-MM-DD}.md",
     ("Check each with Glob, path the repository root, pattern ./docs/plans/<name>:"
      " a match means try the next name, and zero matches means use that name. Before using it, run"
      " test -e '<repository root>/docs/plans/<name>' -o -L '<repository root>/docs/plans/<name>' && echo PRESENT || echo ABSENT;"
      " PRESENT means try the next name.",
      "If Glob errors, stop and report the error to the user without writing the plan."), 1),
    ("commands/plan-mode.md", "Plan-doc self-check",
     ("run Glob with path the repository's docs/plans folder and pattern ./{feature-slug}-plan.md,"
      " then Read the file Glob returns.",
      "Zero matches or a Directory does not exist error means missing, and a Read that shows the file empty"
      " means empty."), 1),
    ("commands/peer-review.md", "confirm the review doc exists on disk and is non-empty",
     ("run Glob with path the repository's docs/review folder and pattern ./<review doc file name>,"
      " then Read the file Glob returns.",
      "Zero matches or a Directory does not exist error means missing, and a Read that shows the file empty"
      " means empty.",
      "An empty or missing review doc is a failure to investigate (the summary did not land), not a no-op"
      " — resolve it before continuing."), 1),
    ("commands/orchestrate.md", "for a PREPARE phase that",
     ("Check it with Glob, path the worktree's docs/preparation folder, pattern ./{feature}.md,"
      " then Read the file Glob returns:",
      "zero matches or a Directory does not exist error means missing, and a Read that shows the file empty means empty",
      "run Glob with path the worktree's docs/preparation folder and pattern ./**/*, and write",
      "If Glob finds nothing or errors because the directory does not exist, do NOT emit",
      "If Glob reports its result truncated, emit the paths it returned and tell the user the list is incomplete.",
      "On any other Glob error, report the error to the user and do NOT emit."), 1),
    ("commands/orchestrate.md", "for an ARCHITECT phase that",
     ("Check it with Glob, path the worktree's docs/architecture folder, pattern ./{feature}.md,"
      " then Read the file Glob returns:",
      "zero matches or a Directory does not exist error means missing, and a Read that shows the file empty means empty",
      "run Glob with path the worktree's docs/architecture folder and pattern ./**/*, and write",
      "If Glob finds nothing or errors because the directory does not exist, do NOT emit",
      "If Glob reports its result truncated, emit the paths it returned and tell the user the list is incomplete.",
      "On any other Glob error, report the error to the user and do NOT emit."), 1),
)


def _anchored(rel: str, anchor: str, root: Path = PLUGIN_ROOT) -> list[str]:
    return [p for p in paragraphs(_read(rel, root)) if _plain(anchor) in _plain(p)]


@pytest.mark.parametrize(
    "rel,anchor,required,count", REGISTRY,
    ids=[f"{r[0]}::{r[1][:30]}" for r in REGISTRY],
)
def test_site_names_its_glob_probe(rel, anchor, required, count):
    paras = _anchored(rel, anchor)
    assert len(paras) == count, f"{rel}: anchor {anchor!r} in {len(paras)} paragraphs, expected {count}"
    for para in paras:
        missing = [s for s in required if _plain(s) not in _plain(para)]
        assert not missing, f"{rel} ({anchor!r}) lacks {missing}"


def test_compact_names_the_docs_glob_as_code():
    # The tool name and its parameter are code, so both mission strings backtick them.
    text = _read("commands/comPACT.md")
    backticked = ("find them with the `Glob` tool, `path` the worktree, `pattern` `./docs/plans/**/*.md`, then"
                  " `./docs/preparation/**/*.md`, then `./docs/architecture/**/*.md`; zero matches means that folder"
                  " holds none.")
    assert text.count(backticked) == 2, text.count(backticked)


def test_secretary_sends_no_read_error_to_the_root_check():
    # A Read error on a summary Glob returned is reported and goes to step 5; read as
    # Glob returning nothing, it fell through to the root singleton.
    assert "treat it as Glob returning nothing" not in _plain(_read("agents/pact-secretary.md"))


def test_harvest_skill_carries_no_grep_count():
    assert "grep -c" not in _read("skills/pact-handoff-harvest/SKILL.md")


def test_every_glob_pattern_built_from_a_project_starts_with_dot_slash():
    # An unanchored pattern starting with the project name can read as a Glob
    # construct; ./ keeps it a path under the search root.
    spans = re.findall(r"`([^`]*\{project\}/[^`]*)`", _read("skills/pact-handoff-harvest/SKILL.md"))
    patterns = [s for s in spans if "pact-sessions/" not in s]
    assert patterns, "no Glob pattern built from {project} found in the harvest skill"
    assert not [p for p in patterns if not p.startswith("./{project}/")], patterns


def test_peer_review_checks_the_review_doc_before_creating_it():
    para = _anchored("commands/peer-review.md", "Spawn result.")[0]
    check = _plain(para).find("check whether the review doc exists with Glob")
    error = _plain(para).find("If Glob or the Read errors, give the user the error, the subagent's agentId and every"
                              " placeholder value it was dispatched with, and stop: do not create or overwrite")
    record = _plain(para).find("Otherwise, record the subagent's agentId at once")
    create = _plain(para).find("create the review doc with that section if it does not exist yet")
    assert -1 < check < error < record < create, (check, error, record, create)


def test_bootstrap_checks_the_plugin_link_before_using_it():
    para = _anchored("commands/bootstrap.md", "Last-resort fallback for {plugin_root}")[0]
    check = _plain(para).find("check the plugin's protocols link with Glob")
    get = _plain(para).find(
        "No injected path carries <config dir> in this case, so read it with one Bash call,"
        ' echo "${CLAUDE_CONFIG_DIR:-$HOME/.claude}", and use the path it prints.')
    use = _plain(para).find("If Glob returns the file, use")
    stop = _plain(para).find("On zero matches or a Glob error, stop and report")
    assert -1 < get < check < use < stop, (get, check, use, stop)
    # The plugin root it hands on is the printed absolute path, never a $ form.
    assert "$" not in _plain(para)[use:], _plain(para)[use:]
    # The Glob path is written out absolute: the only ~ in the paragraph is the one that forbids it.
    assert _plain(para).count("~") == 1, _plain(para)


CONVENTION_HEADING = "Probing for Files That May Not Exist"
CONVENTION_COPIES = ("skills/pact-agent-teams/SKILL.md", "agents/pact-orchestrator.md")
# The whole rule, in order. A phrase pin stays green when a contradicting sentence is
# added beside it, so a deliberate wording change is made here too.
CONVENTION_BULLETS = (
    "- To learn whether a file that may not exist exists, including a background command's completion"
    " marker, use the `Glob` tool. Set `path` to a directory certain to exist and put the uncertain part"
    " in `pattern`, with at least one `/` in it: `./<name>` for a file directly in `path`. Zero matches"
    " means absent. `Read` only a path `Glob` returned. A file that is itself a symbolic link never"
    " appears in `Glob` results, so before you create or name a file because `Glob` returned nothing,"
    " confirm with one guarded shell check, `test -e '<path>' -o -L '<path>' && echo PRESENT || echo"
    " ABSENT`; on `PRESENT` treat the file as found: `Read` it and continue as the found branch says. For"
    " a file under the config root, where compound commands are not allowed, the site gives its own"
    " confirm instead: one standalone `find '<folder>/' -maxdepth 1 -name '<file name>'`, started at a"
    " folder that exists; a printed path means found, no output means absent, and a `find` error is"
    " reported and not acted on. A link whose target is missing counts as found; if its `Read` errors,"
    " report the error and do not create the file.",
    "- Put every folder that may not exist in `pattern`, never in `path`. There are two exceptions. For a"
    " file this step, or the phase it closes, has just written, set `path` to that file's folder; an"
    " error that the directory does not exist means the file is missing. For the protocols link PACT"
    " creates, `protocols/pact-plugin` in the config folder, give the link itself as `path`, because"
    " `Glob` does not follow a link inside `pattern`; an error that the directory does not exist means"
    " the link is missing.",
    "- `Glob` matches files, never directories. To learn whether a directory exists, glob a file that"
    " lives in it.",
    "- To learn whether a file contains a line, use the `Grep` tool with `output_mode` `count` on a file"
    " `Glob` has shown exists. Zero matches means absent.",
    "- On a `Glob` error for which neither an exception above nor the step itself names a next step,"
    " report the error and do not act on the check's result; do not retry the check with `Read` or a"
    " shell command.",
    "- Some sessions do not offer `Glob` or `Grep`: the tool is not among your tools, or a call to it"
    " returns that no such tool is available. That is not a `Glob` or `Grep` error, here or in any step."
    " Run the missing tool's check with the command the step gives for that case, or else with its"
    " command below, and keep using the other tool if the session offers it. A denied call, or any other"
    " error from the tool, is an error, and the rule above applies. In each command, give paths in full"
    " and write each `'` in a value as `'\\''`. If the command cannot run, report that and do not act on"
    " the check's result.",
    "- In place of `Glob`, run one standalone `find '<folder>/' -maxdepth 1 ! -type d -name '<file"
    " name>'`, with `<folder>` the folder the file sits in, whether or not it is under the config root,"
    " and `<file name>` the last part of `pattern`, without `./`. In `<file name>`, put a backslash"
    " before each `[`, `*`, `?` or `\\` that is part of a literal name. For braces in `pattern`, such as"
    " `*.{md,txt}`, run one `find` for each alternative. For a pattern with `**`, start at the last"
    " folder before the first wildcard and leave out `-maxdepth 1`. For a wildcard in a folder name"
    " without `**`, start at the last folder before the first wildcard and use `-mindepth <n> -maxdepth"
    " <n>` in place of `-maxdepth 1`, with `<n>` the number of parts of `pattern` from that wildcard on."
    " When `pattern` also limits a folder name below that start, keep only the listed files whose path"
    " matches `pattern`. Act on the result as the step says for `Glob`: a listed file, or a listed link"
    " of any kind, is one `Glob` returned, no output without an error is zero matches, and a list that is"
    " cut short is a truncated result. Take a listed file's full path from `<folder>`, because the output"
    " can shorten it. If `find` reports that `<folder>` does not exist, run `find '<path>/' -maxdepth 0`"
    " on the `path` the step gives: if that also reports that the folder does not exist, it is the"
    " `Directory does not exist` error; otherwise it is zero matches. Any other `find` error is a `Glob`"
    " error, even when files were listed. Where a step or a rule above says what to do on a `find` error,"
    " it means its own `find`, not this one.",
    "- In place of `Grep` with `output_mode` `count`, run one standalone `awk '/<pattern>/{n++} END{print"
    " n+0}' '<file>'` on a file the check above has shown exists. Write `<pattern>` in `awk` syntax: `/`"
    " as `\\/`, and no `(?i)`, `{n}` or backslash before a letter, such as `\\b`, `\\d`, `\\s` or `\\w`."
    " The printed number is the count. On a count of 0, run `find -H '<file>' -maxdepth 0 -type d`: if it"
    " lists the path, the path leads to a folder, and that is a `Grep` error. An `awk` error or warning is"
    " a `Grep` error.",
    "- Do not probe with `ls`, `stat`, `test`, `cat`, `head`, `wc -l`, `grep -q`, `grep -c` or `Read`. A"
    " shell check guarded so it cannot fail, by an `||` fallback or inside an `if`, is not a probe; keep"
    " it. A read of the form `cat <task file> | jq ...` is not a probe; keep it.",
    "- Never treat a background command's output file existing as the command having finished: the file"
    " exists from launch. Wait for the harness's completion notice when it gives one. Otherwise have the"
    " command write its output and a marker, the marker only at its end, in a scratch directory and never"
    " under the config root, such as `<command> > out 2>&1; echo rc=$? > out.done`, `Glob` for"
    " `./out.done`, and `Read` the output only once `Glob` returns the marker.",
)
# The in-process clause applies to a teammate only, so the orchestrator copy omits it.
IN_PROCESS_CLAUSE = (
    " If you run in-process you get no notice and cannot `Glob` while idle: check within the same"
    " turn, or SET `intentional_wait` naming the job before you idle, per the agent-teams skill's"
    " Wait Discipline for Self-Started Work."
)


def convention_bullets(rel: str, root: Path = PLUGIN_ROOT) -> list[str]:
    """Every line of the section up to the next heading of its own level or higher, so
    text added after the bullets or under a subheading is seen."""
    lines = _read(rel, root).splitlines()
    heads = [i for i, line in enumerate(lines)
             if re.match(r"#{2,6}\s+" + re.escape(CONVENTION_HEADING) + r"\s*$", line)]
    assert len(heads) == 1, f"{rel}: {len(heads)} '{CONVENTION_HEADING}' headings"
    level = lines[heads[0]].index(" ")
    section = []
    for line in lines[heads[0] + 1:]:
        if re.match(rf"#{{1,{level}}}\s", line):
            break
        if line.strip():
            section.append(line)
    # The rule line that closes the orchestrator section is layout, not text.
    return section[:-1] if section[-1] == "---" else section


@pytest.mark.parametrize("rel,last_clause", list(zip(CONVENTION_COPIES, (IN_PROCESS_CLAUSE, ""))), ids=CONVENTION_COPIES)
def test_the_copy_is_the_rule_whole(rel, last_clause):
    want = [*CONVENTION_BULLETS[:-1], CONVENTION_BULLETS[-1] + last_clause]
    diff = list(difflib.unified_diff(want, convention_bullets(rel), "expected", "found", lineterm="", n=0))
    assert not diff, (
        f"{rel}, section '{CONVENTION_HEADING}', is not the pinned rule. If the change is meant, make it in"
        f" both of {CONVENTION_COPIES} and in CONVENTION_BULLETS (IN_PROCESS_CLAUSE for the agent-teams"
        " ending); if not, restore the - lines:\n" + "\n".join(diff))


# ---------------------------------------------------------------- stand-in commands

HARVEST = "skills/pact-handoff-harvest/SKILL.md"
# Each harvest sentence with the sentence before it and the start of the one after
# it, so a sentence added on either side is seen.
HARVEST_FALLBACKS = (
    (
        "A `Grep` error means the sections cannot be enumerated: prune nothing and report the error to the"
        " team-lead. When the session does not offer `Grep`, run `awk '/^## team=/{print FNR \": \" $0}'"
        " '{ledger path}'` instead: it prints each section header after its line number and `: `, no output"
        " means there is no section to prune, and an `awk` error is a `Grep` error. If its output is cut"
        " short, `Read` the file the tool says holds the whole output; if it names none, verify only the"
        " sections listed and report to the team-lead that the list was cut short. A section may hold"
        " `{from}/` tokens"
    ),
    (
        "If any `Glob` in this step errors, skip this recovery and report the error to the team-lead. When"
        " the session does not offer `Glob`, run one `find '{config_dir}/pact-sessions/{project}/' -mindepth"
        " 2 -maxdepth 2 ! -type d -name 'session-journal.jsonl'` in place of all these searches: each listed"
        " file is a match, and its full path is `{config_dir}/pact-sessions/{project}/<session"
        " folder>/session-journal.jsonl`, whatever form the output gives it. If `find` lists files and also"
        " reports an error, process the files listed and report the error to the team-lead; if it lists none,"
        " the error is a `Glob` error. If its output is cut short, `Read` the file the tool says holds the"
        " whole output; if it names none, process the files listed and report to the team-lead that the list"
        " was cut short. **Exclude the current session's directory**"
    ),
)


@pytest.mark.parametrize("passage", HARVEST_FALLBACKS, ids=["prune", "orphan-recovery"])
def test_harvest_names_its_own_stand_in(passage):
    text = _read(HARVEST)
    at = text.find(passage[:40])
    found = text[at:at + len(passage)] if at >= 0 else "(its first words are gone)"
    assert text.count(passage) == 1, (
        f"{HARVEST} does not hold this passage exactly once. If the change is meant, make it in"
        f" HARVEST_FALLBACKS too:\nexpected: {passage}\nfound:    {found}")


# Text that says what to do when a session lacks one of the two tools, read with backticks
# stripped. The words come before the tool's name, or after it.
_BE = r"(?:is|are|was|were|remains?)"
_BEFORE_TOOL = (
    r"(?:not|\w+n['’]t) (?:offer|have|include|list|provide|contain|load|see)"
    r"|(?:cannot|can['’]t|unable to) (?:use|call|find|run)"
    r"|lack(?:s|ing)?|without|no|neither|in place of")
_AFTER_TOOL = (
    rf"(?:{_BE} )?(?:absent|missing|unavailable|left out|disabled|gone)"
    rf"|(?:(?:{_BE} )?not|{_BE}n['’]t) (?:offered|available|among|listed(?! as)|loaded|registered|provided"
    r"|present|there|one of|in (?:your|the|its))"
    r"|(?:cannot|can['’]t) be (?:used|called|loaded|found|run)|does(?: not|n['’]t) (?:exist|load)")
# "no Glob match" and "no Glob call returned it" speak of a result. "no Glob call ls instead"
# does not: call, check and search are nouns only before a past tense, a form of "is" or "has", or a stop.
_RESULT = (
    r"(?:match|hit|result|error|output|pattern"
    r"|(?:call|check|search)(?:e?s)?(?:[.,;:)]|$| (?:\w+ed|found|is|was|were|has|have|had)\b))")
MISSING_TOOL = re.compile(
    rf"\b(?:{_BEFORE_TOOL})\s+(?:(?:the|a|an|any|both|either|access to) )*(?:Glob|Grep)\b"
    rf"(?!(?: (?:and|or|nor) (?:Glob|Grep))? (?:tool )?{_RESULT})"
    rf"|\b(?:Glob|Grep)(?: tool)? (?:{_AFTER_TOOL})\b",
    re.IGNORECASE)


def missing_tool_phrases(text: str) -> list[str]:
    return [m.group() for m in MISSING_TOOL.finditer(_plain(" ".join(text.replace("*", "").split())))]


@pytest.mark.parametrize("text", [
    "If `Glob` isn't available, stop", "when `Glob` is absent, stop", "`Glob` unavailable: stop",
    "If your tools do not contain `Glob`, stop", "If `Glob` is not in your tool list, stop",
    "If you cannot use `Glob`, stop", "no **`Glob`** tool: stop", "If you don't have `Glob`, stop",
    "the session doesn't offer the `Grep` tool", "sessions that lack both `Glob` and `Grep`",
    "If neither `Glob` nor `Grep` is available", "`Glob` is not one of your tools",
    "a session where `Glob` was left out", "the `Glob` tool cannot be called",
    "`Glob` does not exist in this session", "If `Glob` and `Grep` remain absent",
    "when `Grep` is not loaded", "without `Glob`, use `ls`",
    "Without `Glob` search with `ls`.", "When you lack `Glob` check with `ls`.",
    "sessions with no `Glob` call `ls` instead", "`Glob` is disabled, stop", "`Glob` not offered: stop",
    "If the `Glob` tool is gone, use `test -e`", "If you do not see `Glob`, stop",
    "In place of `Glob`, use `ls`"])
def test_missing_tool_wordings_are_seen(text):
    assert missing_tool_phrases(text)


@pytest.mark.parametrize("text", [
    "no `Glob` match means absent", "with no `Grep` hits, continue", "without a `Glob` error",
    "do not include `Grep` output", "there is no `Glob` result to act on", "no `Glob` or `Grep` errors",
    "If no `Glob` call returned the file", "without a `Glob` check.", "no `Grep` search has run",
    "no `Glob` calls were made",
    "`Glob` is not listed as an error above",
    "`Glob` matches files, never directories", "never use `Glob` for this"])
def test_wordings_about_a_result_are_not_taken_for_a_missing_tool(text):
    assert not missing_tool_phrases(text)


def test_only_the_rule_and_the_two_harvest_steps_say_what_a_missing_tool_means():
    # A second instruction for the same case, anywhere, could contradict these.
    found = collections.Counter((rel, phrase) for rel, text in instruction_texts()
                                for phrase in missing_tool_phrases(text))
    want = collections.Counter([*((rel, phrase) for rel in CONVENTION_COPIES
                                  for phrase in ("not offer Glob", "In place of Glob", "In place of Grep")),
                                (HARVEST, "not offer Glob"), (HARVEST, "not offer Grep")])
    assert found == want, (
        f"Only the '{CONVENTION_HEADING}' rule and the two harvest steps say what a missing Glob or Grep means."
        " Delete the added text and let the rule cover it, or reword it if it is about something else.\n"
        f"added (file, phrase): {sorted((found - want).elements())}\n"
        f"expected but gone:    {sorted((want - found).elements())}")


def shipped_command(text: str, operand: str) -> str:
    """The one code span of text that contains operand, so a changed command is still run."""
    found = [span for span in SPAN.findall(text) if operand in span]
    assert len(found) == 1, f"{len(found)} commands contain {operand!r}: {found}"
    return found[0]


def shipped_escape(bullet: str, before: str) -> str:
    """The code span that follows the words before in bullet: the escape the rule gives."""
    assert before in bullet, f"the rule no longer says {before!r}: {bullet}"
    return SPAN.match(bullet.split(before, 1)[1]).group(1)


def run_command(command: str, values: dict) -> subprocess.CompletedProcess:
    """Fill the placeholders, writing a quote as the rule says to, and run the command."""
    for placeholder, value in values.items():
        assert placeholder in command, f"{placeholder} is not in {command!r}"
        value = str(value)
        if "'" in value:
            value = value.replace("'", shipped_escape(
                convention_bullets(CONVENTION_COPIES[0])[5], "write each `'` in a value as "))
        command = command.replace(placeholder, value)
    return subprocess.run(
        ["sh", "-c", command], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30,
        env={**os.environ, "LC_ALL": "C"})


def assert_failed_with(result, message):
    assert result.returncode != 0 and message in result.stderr, result


@pytest.fixture
def unreadable(tmp_path):
    if os.geteuid() == 0:
        pytest.skip("root reads every folder")
    folder = tmp_path / "locked"
    folder.mkdir()
    (folder / "f.md").write_text("x\n", encoding="utf-8")
    folder.chmod(0)
    try:
        yield folder
    finally:
        folder.chmod(0o700)


@pytest.mark.parametrize("rel", CONVENTION_COPIES)
class TestFindStandIn:
    """The `find` commands of the shipped bullets, run on real files."""

    @staticmethod
    def find(rel, folder, name, option="", instead=""):
        command = shipped_command(convention_bullets(rel)[6], "'<folder>")
        assert option in command, f"{option!r} is not in {command!r}"
        return run_command(command.replace(option, instead), {"<folder>": folder, "<file name>": name})

    @staticmethod
    def left_out(rel):
        """The option the rule says to leave out for a pattern with `**`."""
        return shipped_escape(convention_bullets(rel)[6], "before the first wildcard and leave out ")

    @staticmethod
    def listed(result):
        assert result.returncode == 0 and not result.stderr, result
        return [Path(line) for line in result.stdout.splitlines()]

    def test_a_present_file_is_listed(self, rel, tmp_path):
        (tmp_path / "f.md").write_text("x\n", encoding="utf-8")
        assert self.listed(self.find(rel, tmp_path, "f.md")) == [tmp_path / "f.md"]

    def test_an_absent_file_is_no_output_and_no_error(self, rel, tmp_path):
        (tmp_path / "other.md").write_text("x\n", encoding="utf-8")
        assert self.listed(self.find(rel, tmp_path, "f.md")) == []

    def test_a_file_in_a_subfolder_is_not_listed(self, rel, tmp_path):
        (tmp_path / "sub").mkdir()
        (tmp_path / "sub" / "f.md").write_text("x\n", encoding="utf-8")
        assert self.listed(self.find(rel, tmp_path, "f.md")) == []

    def test_a_name_that_differs_only_in_case_is_not_listed(self, rel, tmp_path):
        (tmp_path / "F.md").write_text("x\n", encoding="utf-8")
        assert self.listed(self.find(rel, tmp_path, "f.md")) == []

    def test_a_broken_link_is_listed(self, rel, tmp_path):
        (tmp_path / "f.md").symlink_to(tmp_path / "gone")
        assert self.listed(self.find(rel, tmp_path, "f.md")) == [tmp_path / "f.md"]

    def test_a_link_to_a_folder_is_listed(self, rel, tmp_path):
        (tmp_path / "real").mkdir()
        (tmp_path / "f.md").symlink_to(tmp_path / "real")
        assert self.listed(self.find(rel, tmp_path, "f.md")) == [tmp_path / "f.md"]

    def test_a_missing_folder_is_an_error(self, rel, tmp_path):
        result = self.find(rel, tmp_path / "gone", "f.md")
        assert_failed_with(result, "No such file or directory")
        assert result.stdout == ""

    def test_an_unreadable_folder_is_an_error(self, rel, unreadable):
        result = self.find(rel, unreadable, "f.md")
        assert_failed_with(result, "Permission denied")
        assert result.stdout == ""

    def test_spaces_and_a_quote_in_the_path(self, rel, tmp_path):
        folder = tmp_path / "-it's a 'folder'"
        folder.mkdir()
        (folder / "b's file.md").write_text("x\n", encoding="utf-8")
        assert self.listed(self.find(rel, folder, "b's file.md")) == [folder / "b's file.md"]

    def test_a_linked_folder_is_searched(self, rel, tmp_path):
        (tmp_path / "real").mkdir()
        (tmp_path / "real" / "f.md").write_text("x\n", encoding="utf-8")
        (tmp_path / "link").symlink_to(tmp_path / "real")
        assert self.listed(self.find(rel, tmp_path / "link", "f.md")) == [tmp_path / "link" / "f.md"]

    def test_a_folder_with_the_files_name_is_not_listed(self, rel, tmp_path):
        (tmp_path / "f.md").mkdir()
        assert self.listed(self.find(rel, tmp_path, "f.md")) == []

    @pytest.mark.parametrize("name", ["f[1].md", "f*1.md", "f?1.md", "f\\1.md"])
    def test_a_literal_name_is_matched_when_escaped_as_the_rule_says(self, rel, tmp_path, name):
        for other in (name, "f1.md", "fx1.md"):
            (tmp_path / other).write_text("x\n", encoding="utf-8")
        clause = re.search(r"put a backslash before each (.+?) that is part of a literal name", convention_bullets(rel)[6])
        special = "".join(SPAN.findall(clause.group(1)))
        escaped = "".join("\\" + c if c in special else c for c in name)
        assert self.listed(self.find(rel, tmp_path, escaped)) == [tmp_path / name]

    def test_braces_need_one_find_for_each_alternative(self, rel, tmp_path):
        pattern = shipped_escape(convention_bullets(rel)[6], "For braces in `pattern`, such as ")
        start, alternatives, end = re.fullmatch(r"(.*)\{(.+,.+)\}(.*)", pattern).groups()
        names = [start + alternative + end for alternative in alternatives.split(",")]
        folder = tmp_path / "d"
        folder.mkdir()
        for name in (*names, "*.py"):
            (folder / name.replace("*", "f")).write_text("x\n", encoding="utf-8")
        assert self.listed(self.find(rel, folder, pattern)) == []
        for name in names:
            assert self.listed(self.find(rel, folder, name)) == [folder / name.replace("*", "f")]

    def test_a_wildcard_folder_is_searched_at_its_own_depth(self, rel, tmp_path):
        # The pattern ./*/f.md: two parts from the wildcard on.
        for folder in (tmp_path, tmp_path / "a", tmp_path / "b", tmp_path / "a" / "deeper"):
            folder.mkdir(exist_ok=True)
            (folder / "f.md").write_text("x\n", encoding="utf-8")
        (tmp_path / "c" / "f.md").mkdir(parents=True)
        bullet = convention_bullets(rel)[6]
        depth = shipped_command(bullet, "-mindepth")
        option = shipped_escape(bullet, f"`{depth}` in place of ")
        assert sorted(self.listed(self.find(rel, tmp_path, "f.md", option, depth.replace("<n>", "2")))) == [
            tmp_path / "a" / "f.md", tmp_path / "b" / "f.md"]

    def test_a_name_written_with_dot_slash_finds_nothing(self, rel, tmp_path):
        # Why the bullet says to leave out ./: kept, it reports a present file as absent.
        (tmp_path / "f.md").write_text("x\n", encoding="utf-8")
        assert self.listed(self.find(rel, tmp_path, "./f.md")) == []

    def test_without_maxdepth_it_searches_subfolders(self, rel, tmp_path):
        (tmp_path / "a" / "b").mkdir(parents=True)
        paths = [tmp_path / "x.txt", tmp_path / "a" / "y.txt", tmp_path / "a" / "b" / "z.txt"]
        for path in paths:
            path.write_text("x\n", encoding="utf-8")
        assert sorted(self.listed(self.find(rel, tmp_path, "*.txt", self.left_out(rel)))) == sorted(paths)

    def test_an_unreadable_subfolder_is_an_error_even_with_files_listed(self, rel, tmp_path, unreadable):
        (tmp_path / "x.txt").write_text("x\n", encoding="utf-8")
        result = self.find(rel, tmp_path, "*.txt", self.left_out(rel))
        assert_failed_with(result, "Permission denied")
        assert [Path(line) for line in result.stdout.splitlines()] == [tmp_path / "x.txt"]

    def test_the_second_find_tells_a_missing_path_from_an_existing_one(self, rel, tmp_path):
        command = shipped_command(convention_bullets(rel)[6], "'<path>")
        there = self.listed(run_command(command, {"<path>": tmp_path}))
        assert there == [tmp_path]
        (tmp_path / "link").symlink_to(tmp_path / "gone")  # as a broken protocols link is
        for path in (tmp_path / "gone", tmp_path / "link"):
            assert_failed_with(run_command(command, {"<path>": path}), "No such file or directory")


@pytest.mark.parametrize("rel", CONVENTION_COPIES)
class TestAwkStandIn:
    """The `awk` count of the shipped bullets and its folder check, run on real files."""

    @staticmethod
    def count(rel, path, pattern="^## a"):
        command = shipped_escape(convention_bullets(rel)[7], "run one standalone ")
        return run_command(command, {"<pattern>": pattern, "<file>": path})

    @staticmethod
    def folder_check(rel, path):
        command = shipped_escape(convention_bullets(rel)[7], "On a count of 0, run ")
        return TestFindStandIn.listed(run_command(command, {"<file>": path}))

    @pytest.mark.parametrize("text,expected", [
        ("", "0"), ("x\n## b\n", "0"), ("## a\nx\n", "1"), ("## a\nx ## a\n## a", "2")])
    def test_it_prints_the_count_and_exits_0(self, rel, tmp_path, text, expected):
        path = tmp_path / "-k=it's a file.md"
        path.write_text(text, encoding="utf-8")
        result = self.count(rel, path)
        assert (result.returncode, result.stdout, result.stderr) == (0, expected + "\n", ""), result

    @pytest.mark.parametrize("pattern", ["docs/plans/", r"^see .*-[0-9]+\.md$", "it's"])
    def test_a_pattern_in_awk_syntax_is_counted(self, rel, tmp_path, pattern):
        path = tmp_path / "f.md"
        path.write_text("see docs/plans/it's-12.md\nsee docs-plans\n", encoding="utf-8")
        slash = shipped_escape(convention_bullets(rel)[7], "in `awk` syntax: `/` as ")
        result = self.count(rel, path, pattern.replace("/", slash))
        assert (result.returncode, result.stdout, result.stderr) == (0, "1\n", ""), result

    def test_a_missing_file_is_an_error(self, rel, tmp_path):
        assert_failed_with(self.count(rel, tmp_path / "gone.md"), "gone.md")

    def test_a_zero_on_a_folder_is_told_from_a_zero_on_a_file(self, rel, tmp_path, monkeypatch):
        # An `awk` that says nothing about a folder, as on macOS, whichever one is installed.
        silent = tmp_path / "bin" / "awk"
        silent.parent.mkdir()
        silent.write_text("#!/bin/sh\necho 0\n", encoding="utf-8")
        silent.chmod(0o755)
        monkeypatch.setenv("PATH", str(silent.parent), prepend=os.pathsep)
        folder, file, empty = tmp_path / "it's a folder", tmp_path / "f.md", tmp_path / "empty.md"
        (folder / "sub").mkdir(parents=True)
        file.write_text("x\n", encoding="utf-8")
        empty.touch()
        to_folder, to_file = tmp_path / "to-folder.md", tmp_path / "to-file.md"
        to_folder.symlink_to(folder)
        to_file.symlink_to(file)
        for path, is_folder in ((to_folder, True), (folder, True), (file, False), (empty, False), (to_file, False)):
            result = self.count(rel, path)
            assert (result.returncode, result.stdout, result.stderr) == (0, "0\n", ""), result
            assert self.folder_check(rel, path) == ([path] if is_folder else [])


class TestHarvestStandIns:
    """The two harvest commands, run on real files."""

    @staticmethod
    def headers(path):
        command = shipped_command(_read(HARVEST), "'{ledger path}'")
        return run_command(command, {"{ledger path}": path})

    @staticmethod
    def journals(config_dir, project="proj"):
        command = shipped_command(_read(HARVEST), "'{config_dir}/pact-sessions/{project}")
        return run_command(command, {"{config_dir}": config_dir, "{project}": project})

    def test_the_ledger_headers_are_listed_with_their_line_numbers(self, tmp_path):
        ledger = tmp_path / "ledger.md"
        ledger.write_text("# top\n## team=a\n- 1\nx ## team=no\n## team=b\n", encoding="utf-8")
        result = self.headers(ledger)
        assert (result.returncode, result.stdout) == (0, "2: ## team=a\n5: ## team=b\n"), result

    def test_a_ledger_without_sections_prints_nothing(self, tmp_path):
        ledger = tmp_path / "ledger.md"
        ledger.write_text("# top\n", encoding="utf-8")
        result = self.headers(ledger)
        assert (result.returncode, result.stdout, result.stderr) == (0, "", ""), result

    def test_a_missing_ledger_is_an_error(self, tmp_path):
        assert_failed_with(self.headers(tmp_path / "gone.md"), "gone.md")

    def test_only_journals_directly_in_a_session_folder_are_listed(self, tmp_path):
        name = "session-journal.jsonl"
        project = tmp_path / "pact-sessions" / "proj"
        project.parent.mkdir()
        (tmp_path / "real").mkdir()
        project.symlink_to(tmp_path / "real")  # a linked project folder is searched too
        for folder in ("s1", "s2", "s3/deeper", "s4"):
            (project / folder).mkdir(parents=True)
        wanted = [project / "s1" / name, project / "s2" / name]
        for path in (*wanted, project / name, project / "s3" / "deeper" / name):
            path.write_text("{}\n", encoding="utf-8")
        (project / "s4" / name).mkdir()
        result = self.journals(tmp_path)
        assert (result.returncode, result.stderr) == (0, ""), result
        assert sorted(Path(line) for line in result.stdout.splitlines()) == wanted

    def test_an_unreadable_session_folder_is_an_error_beside_the_files_listed(self, tmp_path, unreadable):
        (tmp_path / "pact-sessions").mkdir()
        (tmp_path / "pact-sessions" / "proj").symlink_to(tmp_path)  # so the locked folder is a session folder
        journal = tmp_path / "s1" / "session-journal.jsonl"
        journal.parent.mkdir()
        journal.write_text("{}\n", encoding="utf-8")
        result = self.journals(tmp_path)
        assert_failed_with(result, "Permission denied")
        assert [Path(line).resolve() for line in result.stdout.splitlines()] == [journal.resolve()]

    def test_a_missing_project_folder_is_an_error(self, tmp_path):
        assert_failed_with(self.journals(tmp_path), "No such file or directory")


# ---------------------------------------------------------------- Arm C

PATH_LITERALS = (
    "compact-summary.txt", "session_processed_tasks", "session-journal.jsonl",
    "docs/decision-logs/", "docs/plans/", "docs/preparation/", "docs/architecture/",
    "docs/review/", ".claude/CLAUDE.md",
)
EXISTENCE_PHRASE = re.compile(
    r"if it exists|if they exist|if the file exists|if present|if absent|if it is absent"
    r"|does not exist|exists and is non-empty|check ONCE|if a plan already exists",
    re.IGNORECASE,
)
NEGATION = re.compile(r"\b(?:never|not|no|without|avoid|instead of)\b|n't\b", re.IGNORECASE)


def _named_unnegated(para: str, tool: str) -> bool:
    """True when some mention of tool has no negation earlier in its own clause."""
    plain = _plain(para)
    for m in re.finditer(rf"\b{tool}\b", plain):
        clause = re.split(r"[.;:]\s", plain[:m.start()])[-1]
        if not NEGATION.search(clause):
            return True
    return False


def _probe_named(para: str) -> bool:
    return _named_unnegated(para, "Glob") or (_named_unnegated(para, "Grep") and "count" in para)


def arm_c_violations(root: Path = PLUGIN_ROOT) -> list[str]:
    hits = []
    for label, text in instruction_texts(root):
        for para in paragraphs(text):
            if not any(lit in para for lit in PATH_LITERALS):
                continue
            if not EXISTENCE_PHRASE.search(para) or _probe_named(para):
                continue
            hits.append(f"{label}: {_plain(para).strip()[:200]}")
    return hits


def test_arm_c_flags_a_planted_prose_probe(tmp_path):
    for sub in ("agents", "commands", "protocols", "skills"):
        (tmp_path / sub).mkdir()
    (tmp_path / "agents" / "x.md").write_text(
        "Read `{session_dir}/compact-summary.txt` if it exists.\n", encoding="utf-8")
    assert len(arm_c_violations(tmp_path)) == 1


def test_arm_c_flags_a_probe_whose_only_glob_is_negated(tmp_path):
    for sub in ("agents", "commands", "protocols", "skills"):
        (tmp_path / sub).mkdir()
    (tmp_path / "agents" / "x.md").write_text(
        "Read `docs/plans/x.md` if it exists; never use `Glob` for this.\n", encoding="utf-8")
    assert len(arm_c_violations(tmp_path)) == 1


def test_no_paragraph_checks_an_optional_path_without_glob():
    hits = arm_c_violations()
    assert not hits, "existence checks of optional paths that name no Glob / Grep count:\n" + "\n".join(hits)


def _plant_hook(tmp_path, source):
    (tmp_path / "hooks").mkdir()
    (tmp_path / "hooks" / "x.py").write_text(source, encoding="utf-8")


def test_arm_a_flags_a_probe_in_a_hook_string(tmp_path):
    _plant_hook(tmp_path, 'MSG = f"Run `ls {session_dir}/compact-summary.txt` first."\n')
    assert len(arm_a_violations(tmp_path)) == 1


def test_arm_c_flags_a_prose_probe_in_a_hook_string(tmp_path):
    # Arm C needs a listed path, so the planted sentence names compact-summary.txt
    # through a constant, the way session_init.py builds its instruction.
    _plant_hook(tmp_path, 'NAME = "compact-summary.txt"\n'
                          'MSG = f"Read `{session_dir}/{NAME}` if it exists."\n')
    assert len(arm_c_violations(tmp_path)) == 1


def test_hook_texts_hold_the_post_compaction_step():
    texts = [t for label, t in hook_texts() if label.startswith("hooks/session_init.py:")]
    step = "(1) Run Glob with path `{x}` and pattern `./compact-summary.txt`, and Read {x} only if Glob returns it,"
    assert any(step in t for t in texts), (
        "the post-compaction step in hooks/session_init.py is not among the hook texts")
