#!/usr/bin/env python3
"""
Location: pact-plugin/hooks/git_commit_check.py
Summary: PreToolUse hook that validates git commits for PACT protocol compliance.
Used by: Claude Code settings.json PreToolUse hook (matcher: Bash for git commit)

Enforces:
- SACROSANCT Rule 1: No credentials/secrets in committed files
- SACROSANCT Rule 2: No frontend credential exposure, backend proxy pattern
- .env file protection in .gitignore

Input: JSON from stdin with tool_input containing the command
Output: Exit code 2 to block, 0 to allow; errors to stderr

The commands taken for a commit: a `git` whose subcommand is `commit`, with
any options before it, after `cd` words, wrappers and variable assignments,
its name whole or the value of a variable the line shows; the `git commit`
among the words of any other command, in a string it hands to a shell too;
and any other command the rule `git`, whitespace, `commit` inside it takes
for one, `echo` and `printf` aside. A wrapper's directory option (`env -C`,
`env --chdir`, `sudo -D`, `sudo --chdir`) is read wherever it stands among
the wrapper's words, and through nested wrappers. Each commit is scanned in
the repository it runs in (`_commits_in`) and in what it writes from the
work tree: every tracked file it finds changed with `-a`, `-p` or
`--interactive`, the paths it names otherwise, a brace in a path expanded as
the shell expands it.

What the command shows and the reader cannot read blocks as an incomplete
check that names it:
- a directory or an option value the command does not show (a variable that
  is set nowhere, a command substitution, `cd -`, `popd`, a `pushd` without
  a directory); an environment name that places the commit
  (`_PLACING_VARIABLES`) set to such a value; a wrapper's directory option
  set to one;
- the program that would run `commit` as its subcommand when the command
  does not show that word (a variable that is set nowhere, a command
  substitution); the subcommand of a `git` that a command substitution
  stands for, unless it is `echo` of literal words. A backquote after an
  option's value stands for the subcommand when none follows it, and is
  part of that value when one does;
- a string nested more than eight deep (`_DEPTH`) that spells a commit.

What is read, and how:
- a string handed to a shell is read however it is written: quoted, with
  its spaces escaped, or held in a variable that an assignment earlier on
  the line or the hook's environment shows; `eval` reads its arguments as
  one line. A variable in double quotes is read as commands for a command
  that reads the strings it is given (`_READERS`) only: any other command
  was handed its text. A string in single quotes keeps its variables for
  the shell that reads it, which has the assignments before its command
  and the exported ones, and not one assigned and not exported;
- a here-document is read as commands when a shell reads it: the shell that
  opens it, past its options and wrappers; a later command of its pipeline;
  or the command a redirection hands it to. A body another command reads is
  skipped to its end line; one whose line writes it into a file is read as
  that file's text, when a shell runs the file. `<<` is a here-document only
  outside quotes, outside `$(( ... ))` arithmetic and outside `${ }`;
- what an echo or a printf prints is read as commands when a pipe or a
  process substitution takes its output, or when a later command hands the
  file it wrote to a shell (`_handed_to_shell`); an echo's words run where
  the command that takes its output runs, not in the directory a wrapper's
  option names for the echo;
- every `cd` is read as taken: `cd <dir> || cd <other>; git commit` is asked
  of both directories.

What is not seen, and is not blocked:
- a commit a script or a program makes; a file an echo wrote that a later
  tool call runs, or that a command which is not a shell runs (`./s.sh`,
  `python3 s.sh`);
- a variable's value shown nowhere when no commit word is on the line; a
  program word the command does not show when what follows it does not read
  as `commit`; the text glued to the end of what a command substitution
  prints (`git $(echo com)mit`), which is read as whole words;
- the body of a here-document that `eval` opens: `eval` takes its arguments
  and reads none of its input;
- a commit that runs in a directory other than the line's own (`ssh` to
  another machine, a container, `find -execdir`), and words that only spell
  `git commit` (`cat "git commit.txt"`), are taken in the line's directory:
  the first can be missed, the second can block a command that commits
  nothing.

Other rules of the reader:
- a here-document that never ends has no body to skip: its lines are read as
  commands;
- a name the line unsets is empty from there on: `cd "$V"` keeps the
  directory, as in the shell;
- a long option of a wrapper that `_WRAPPER_VALUE` and `_WRAPPER_FLAG` do
  not name is read as taking the word after it, unless that is `git`;
- a path word, or an option's value, with a brace outside quotes in a word
  that has a quoted part, or one whose brace makes more words than
  `_BRACE_LIMIT`, is read as naming every changed file, as the reader
  cannot expand it;
- a line the reader cannot read as written (a quote left open, a backslash
  ending it, an apostrophe in the body of a here-document a shell reads) is
  read from its text: its last `cd` places the commit;
- an error outside the reader, caught by `main()`, exits 0 and the commit
  is allowed, the plugin's fail-open posture; a failure to load this module
  denies the commit.
"""

from __future__ import annotations

# ─── stdlib first (used by _emit_load_failure_deny BEFORE wrapped imports) ─
import os
import sys
import json
import re
from typing import NoReturn

_SUPPRESS_OUTPUT = json.dumps({"suppressOutput": True})


def _emit_load_failure_deny(stage: str, error: BaseException) -> NoReturn:
    """Stdlib-only fail-closed deny for module-load failure. Mirrors the
    ``dispatch_gate`` / ``bootstrap_gate`` analogue.

    Without this, a raise from the cross-package imports below would crash the
    hook (exit 1), which the platform treats as a NON-blocking PreToolUse hook
    — the Bash tool would PROCEED and the commit-compliance gate (credential
    scanning included) would silently FAIL-OPEN. Emitting a deny + exit 2
    keeps the gate fail-CLOSED. hookEventName MUST be present.
    """
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": (
                f"PACT git_commit_check {stage} failure — blocking for safety. "
                f"{type(error).__name__}: {error}. Check hook installation "
                "and shared module availability."
            ),
        }
    }))
    print(
        f"Hook load error (git_commit_check / {stage}): {error}",
        file=sys.stderr,
    )
    sys.exit(2)


# ─── fail-closed wrapper on cross-package imports ──────────────────────────
try:
    from shared.error_output import hook_error_json
    from shared.git_helpers import run_git
except BaseException as _module_load_error:  # noqa: BLE001 — fail-closed catch-all
    _emit_load_failure_deny("module imports", _module_load_error)


class _GitError(int):
    """git's non-zero exit status from the staged-file list, carrying git's
    first stderr line in `detail` ("" when git wrote none), so the block can
    say why git refused. It compares as its status."""
    def __new__(cls, status, detail=""):
        self = super().__new__(cls, status)
        self.detail = detail
        return self


def _first_stderr_line(stderr) -> str:
    """git's first line on stderr, stripped, or "" when it wrote none. The
    list is read as bytes, and the line is decoded as the staged names are,
    with surrogateescape: no byte git prints can raise here."""
    for line in (stderr or b"").decode("utf-8", "surrogateescape").splitlines():
        if line.strip():
            return line.strip()
    return ""


def _ask(question, where=None, **options):
    """`run_git` for one question of the check, asked of the repository the
    commit runs in. `where` is what the commit command says about it: the
    words put before the question (`-C <directory>` for each `cd`, then the
    invocation's own option words) and the variables set before `git`, as
    (lead, variables). None asks as the hook always did, in its own directory
    and with its own environment. A variable the command does not show is
    left out of the environment."""
    lead, variables = where or ((), {})
    shown = {name: value for name, value in variables.items() if not _placed(value, False)}
    if shown:
        options["env"] = {**os.environ, **shown}
    return run_git([*lead, *question], **options)


# Words that run the command written after them, with options and variable
# assignments of their own in between. `builtin` and `command` run the shell
# builtin written after them in this shell, a `cd` among them.
_WRAPPERS = frozenset({"sudo", "doas", "env", "nohup", "time", "exec", "command",
                       "builtin", "nice", "ionice"})
# The words that run the command written after them and are walked for the
# wrappers among them, `timeout 5 sudo --chdir=/x git commit`.
_RUNNERS = _WRAPPERS | frozenset({"timeout", "flock", "stdbuf", "setsid", "xargs"})
# The options of a wrapper that change the directory before its command runs,
# with the directory as their value: the next word, or attached to them.
_WRAPPER_DIRECTORY = {"env": frozenset({"-C", "--chdir"}), "sudo": frozenset({"-D", "--chdir"})}
# Each wrapper's options, as its man page spells them: those whose value is
# the word after them or attached with `=`, those that take no value, and how
# many words stand between its options and its command. A long option in
# neither table takes the word after it unless that is `git`.
_WRAPPER_VALUE = {
    "sudo": frozenset({"-a", "-c", "-C", "-D", "-g", "-h", "-p", "-r", "-R", "-t", "-T", "-u", "-U",
                       "--auth-type", "--login-class", "--close-from", "--chdir", "--command-timeout",
                       "--group", "--host", "--other-user", "--prompt", "--role", "--chroot",
                       "--type", "--user"}),
    "doas": frozenset({"-u", "-C"}),
    "env": frozenset({"-u", "-C", "-S", "-P", "--unset", "--chdir", "--split-string", "--argv0"}),
    "nice": frozenset({"-n", "--adjustment"}),
    "ionice": frozenset({"-c", "-n", "-p", "-P", "--class", "--classdata", "--pid", "--pgid"}),
    "exec": frozenset({"-a"}),
    "timeout": frozenset({"-s", "-k", "--signal", "--kill-after"}),
    "flock": frozenset({"-w", "-E", "-c", "--wait", "--timeout", "--conflict-exit-code", "--command"}),
    "stdbuf": frozenset({"-i", "-o", "-e", "--input", "--output", "--error"}),
    "xargs": frozenset({"-n", "-L", "-P", "-E", "-s", "-d", "-I", "-a", "--max-args", "--max-lines",
                        "--max-procs", "--eof", "--max-chars", "--delimiter", "--replace", "--arg-file"}),
}
_WRAPPER_FLAG = {
    "sudo": frozenset({"--askpass", "--background", "--bell", "--edit", "--help", "--login",
                       "--non-interactive", "--preserve-env", "--preserve-groups",
                       "--remove-timestamp", "--reset-timestamp", "--set-home", "--shell", "--stdin",
                       "--validate", "--version"}),
    "env": frozenset({"--ignore-environment", "--null", "--debug", "--list-signal-handling",
                      "--block-signal", "--default-signal", "--ignore-signal"}),
    "timeout": frozenset({"--foreground", "--preserve-status", "--verbose", "--help", "--version"}),
    "flock": frozenset({"--shared", "--exclusive", "--unlock", "--nonblock", "--close", "--no-fork",
                        "--verbose", "--help", "--version"}),
    "nice": frozenset({"--help", "--version"}),
    "ionice": frozenset({"--ignore", "--verbose", "--help", "--version"}),
    "stdbuf": frozenset({"--help", "--version"}),
    "setsid": frozenset({"--ctty", "--wait", "--help", "--version"}),
    "xargs": frozenset({"--null", "--no-run-if-empty", "--exit", "--open-tty", "--show-limits",
                        "--verbose", "--help", "--version"}),
}
_WRAPPER_OPERANDS = {"timeout": 1, "flock": 1}
# Shell words that open or continue a compound command; the command follows.
_KEYWORDS = frozenset({"if", "then", "elif", "else", "while", "until", "do", "!"})
# Git's global options whose value is the next word (its own usage line).
_OPTION_WITH_VALUE = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace",
                                "--config-env"})
# What `cd` accepts before its directory.
_CD_OPTIONS = frozenset({"-L", "-P", "-e", "--", "-@"})
# A variable assignment: NAME=value, as a word before the command.
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
# A variable as the shell writes it in a word it expands.
_VARIABLE = re.compile(r"\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))")
# The rule that found commits before options and directories were read.
_LEGACY_COMMIT = re.compile(r"\bgit\s+commit\b")
# The last `cd <dir>`, and every NAME=value word, in the text of a line the
# reader could not read.
_RAW_CD = re.compile(
    r"(?:^|[\s;&|(])(?:builtin\s+|command\s+)?cd\s+(?:-{1,2}[A-Za-z]+\s+)*"
    r"('[^']*'|\"[^\"]*\"|[^\s;&|()<>]+)")
_RAW_ASSIGNMENT = re.compile(
    r"(?:^|[\s;&|(])(?:export\s+)?([A-Za-z_]\w*)=('[^']*'|\"[^\"]*\"|[^\s;&|()<>]+)")
# The characters that end a word beside a brace: alone between them, a brace
# opens or closes a group; touching any other, it is part of the word.
_BRACE_EDGE = " \t\r\n;&|()<>"
# What a `git commit` reads besides the index, from its own usage line: the
# words that make it stage every tracked file it finds changed, the short
# options whose value is the rest of their word or the next word, the short
# options whose value is only ever the rest of their word, and the long
# options whose value is the next word or follows `=`.
_COMMIT_ALL = frozenset({"a", "all", "p", "patch", "interactive"})
_COMMIT_VALUE = frozenset({"F", "m", "c", "C", "t", "U"})
_COMMIT_OPTIONAL = frozenset({"u", "S"})
_COMMIT_LONG_VALUE = frozenset({"file", "author", "date", "message", "reedit-message",
                                "reuse-message", "fixup", "squash", "trailer", "template",
                                "cleanup", "unified", "inter-hunk-context"})
# Words of `find`, which stand around a command it runs: not that command's.
_WRAPPER_WORDS = frozenset({";", "{}"})
# The most words a brace expansion is read into; a longer one is not read.
_BRACE_LIMIT = 512
# What `_sequence` answers for a brace sequence longer than `_BRACE_LIMIT`.
_TOO_MANY = object()
# The options of `git commit` that make it commit the index beside the paths.
_COMMIT_INCLUDE = frozenset({"i", "include"})
# The environment names that place a commit: where the repository, its work
# tree, its index or its object store is, how a repository is found, and how
# a pathspec is matched. Any other `GIT_` name is left to git.
_PLACING_VARIABLES = frozenset({
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY", "GIT_NAMESPACE", "GIT_DISCOVERY_ACROSS_FILESYSTEM",
    "GIT_CEILING_DIRECTORIES", "GIT_LITERAL_PATHSPECS", "GIT_GLOB_PATHSPECS",
    "GIT_NOGLOB_PATHSPECS", "GIT_ICASE_PATHSPECS"})
# What `_commit` answers when the words read so far end before the subcommand:
# a command substitution may hold what follows.
_PENDING = object()
# The word that stands for the output of a command substitution inside a
# command: its value is computed when the command runs.
_UNRESOLVED = ("word", "$(...)", False, False, False, False)
# What the shell keeps and a command line does not show.
_MEMORY = "the directory is the shell's own memory (`cd -`, `popd`, a `pushd` without one)"
_SUBSTITUTION = ("the directory is computed when the command runs, by the command "
                 "substitution the `cd` names")
# The most strings read one inside another. Past it a string that spells a
# commit is not read: the commit it spells is left unplaced.
_DEPTH = 8
# The shells that read what they are given on their standard input as command
# lines when no script and no string is named, and the words that read a file
# or a string they name as commands.
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
_READERS = _SHELLS | frozenset({".", "source", "eval", "exec"})
# The operators that end a pipeline segment.
_SEGMENTS = frozenset({";", "\n", "&", "&&", "||", "|", "(", ")", "{", "}"})
# The redirections that write a command's output into a file.
_OUTPUTS = frozenset({">", ">>", "&>", "&>>"})
# A word written with a space escaped in it, which the shell reads as one word.
_SPACE = re.compile(r"\s")
# A commit spelled with its options, for a string the reader does not read.
_SPELLS_COMMIT = re.compile(r"\bgit\b(?=[^;&|]*\bcommit\b)")
# What a command does not show: the program that would run a commit, and a
# git subcommand a command substitution stands for.
_PROGRAM = ("`{}` names the program that would run `commit`, and the command does not "
            "show it: a variable that is set nowhere, or a value computed when the "
            "command runs")
_SUBCOMMAND = ("the subcommand of this `git` is computed when the command runs, by the "
               "command substitution that stands where it would")
_TOO_DEEP = "a string nested deeper than the reader reads spells a commit"


class _Unknown(str):
    """A directory a `cd` names that the command does not show. Its text says
    what the command left out, for the block."""


class _Unread(str):
    """Why a commit the line shows could not be read, for a reason other than
    its repository: its text is the whole reason, for the block."""


def _not_shown(word):
    return f"`{word}` stands for a directory the command does not show: a variable " \
           "that is set nowhere, or a value computed when the command runs"


def _is_redirection(operator):
    return "<" in operator or ">" in operator


def _brace_alone(command, position):
    """Whether the brace at `position` stands as a word of its own, the one
    way the shell takes it for a bracket. `${X}` and `-I{}` are parts of
    words: taking `{` for a bracket there cut the option's value to `$`."""
    before = command[position - 1:position]
    after = command[position + 1:position + 2]
    return (not before or before in _BRACE_EDGE) and (not after or after in _BRACE_EDGE)


def _shell_tokens(command):
    """A shell command as tokens. A word is ("word", text, single, bare,
    quoted, loose): its quotes are removed; `single` says a part of it stood
    in single quotes, where the shell expands nothing; `bare` says it began
    unquoted, where the shell expands a leading `~`; `quoted` says it was
    written as a quoted string, text a shell may read as commands; `loose`
    says it holds a brace outside quotes that no backslash quotes, one the
    shell may expand. An
    operator is ("op", text): a separator, a bracket, a backtick or a
    redirection. The file a redirection names is a word like any other; the
    reader skips it. `<<` is a here-document only outside quotes, outside
    `$(( ... ))` arithmetic and outside `${ }`. The body of a here-document
    that a shell reads as commands is read as tokens too, between a
    `body-in` and a `body-out` operator; one whose line writes it into a file
    is that file's text, between a `body-file` and a `body-file-end`
    operator; any other body is not read when its end line is there; one
    that never ends has no body to skip, so its lines are read as commands.
    Raises ValueError when a quote is left open or a backslash ends the
    command: the shell does not run it as written."""
    tokens = []
    word = []
    single = bare = started = quoted = loose = False
    quote = ""
    # The line that ends each here-document's body, whether tabs may precede
    # it, and where its `<<` stood among the tokens, in the order the bodies
    # come.
    here_documents = []
    word_end = " \t\r\n<>&|;(){}"

    def flush():
        nonlocal word, single, bare, started, quoted, loose
        if started:
            tokens.append(("word", "".join(word), single, bare, quoted, loose))
        word, single, bare, started, quoted, loose = [], False, False, False, False, False

    def add(char, escaped=False):
        nonlocal started, bare, loose
        bare = bare or not started
        started = True
        loose = loose or char in "{}" and not escaped
        word.append(char)

    def emit(operator):
        flush()
        tokens.append(("op", operator))

    def read_bodies(position):
        """`position` is after the newline that ends the line which opened the
        here-documents. Returns the position after their bodies. A body a
        shell reads as commands is read as tokens, in a scope of its own; one
        whose line writes it into a file is kept as that file's text; any
        other is skipped to its end line. A body is skipped only when its end
        line is there: without one, nothing says where the text stops being
        commands, so its lines are read as commands."""
        while here_documents and position < len(command):
            end_line, tabs, at = here_documents.pop(0)
            found = begins = position
            ended = False
            while found < len(command):
                begins = found
                end = command.find("\n", found)
                end = len(command) if end < 0 else end
                line = command[found:end]
                found = min(end + 1, len(command))
                if (line.lstrip("\t") if tabs else line) == end_line:
                    ended = True
                    break
            fed = _fed_to_a_shell(tokens, at)
            target = None
            if not ended:
                here_documents.clear()
                if not fed:
                    break  # its lines are read as commands
            elif not fed:
                target = _written_to_file(tokens, at)
            body = command[position:begins if ended else len(command)]
            position = found
            if fed:
                tokens.append(("op", "body-in"))
                tokens.extend(_shell_tokens(body if body.endswith("\n") else body + "\n"))
                tokens.append(("op", "body-out"))
            elif target is not None:
                tokens.append(("op", "body-file"))
                tokens.append(target)
                tokens.append(("word", body, False, False, True, False))
                tokens.append(("op", "body-file-end"))
        return position

    # The brackets still open inside each `$(( ... ))` or `(( ... ))`, so that
    # a `<<` in the arithmetic is not read as a here-document.
    arithmetic = []
    # The parameter expansions `${ ... }` still open, so that a `<` or a `>`
    # in one is not read as a redirection.
    parameters = 0
    closing = False
    position = 0
    while position < len(command):
        char = command[position]
        if closing:
            # The bracket before was the first of the pair that closes one.
            closing, arithmetic = False, arithmetic[:-1]
        if quote == "'":
            if char == "'":
                quote = ""
            else:
                word.append(char)
        elif quote == '"':
            if char == '"':
                quote = ""
            elif char == "\\" and command.startswith(("$", "`", '"', "\\"), position + 1):
                position += 1
                word.append(command[position])
            elif char == "\\" and command.startswith("\n", position + 1):
                position += 1
            else:
                word.append(char)
        elif char == "'":
            quote = char
            single = started = quoted = True
        elif char == '"':
            quote = char
            started = quoted = True
        elif char == "\\":
            if position + 1 == len(command):
                raise ValueError("a backslash ends the command")
            position += 1
            if command[position] != "\n":
                add(command[position], True)
        elif char in " \t\r":
            flush()
        elif command.startswith(("&&", "||"), position):
            emit(command[position:position + 2])
            position += 1
        elif char == "\n":
            emit("\n")
            position = read_bodies(position + 1) - 1
        elif char == "(" and arithmetic:
            arithmetic[-1] += 1
            emit(char)
        elif char == "(" and command[position - 1:position] == "(" \
                and command[position - 2:position - 1] != "(":
            # The second bracket of a pair: an arithmetic expansion, or the
            # arithmetic command, opens here.
            emit(char)
            arithmetic.append(0)
        elif char == ")" and arithmetic and arithmetic[-1]:
            arithmetic[-1] -= 1
            emit(char)
        elif char == ")" and arithmetic:
            emit(char)
            closing = True
        # Every look past the command is a `startswith`: a slice past its end
        # is empty, and an empty text is "in" every string.
        elif parameters and char in "<>":
            pass  # the text of a parameter expansion, not a redirection
        elif not arithmetic and (
                char in "<>" or (char == "&" and command.startswith(("<", ">"), position + 1))):
            # A redirection: a file descriptor written before it is dropped,
            # and the operator ends no command.
            attached = char == "&"
            if attached:
                position += 1
            if started and "".join(word).isdigit():
                word, started, bare, single, quoted = [], False, False, False, False
            else:
                flush()
            begins = position
            while command.startswith(("<", ">"), position):
                position += 1
            operator = command[begins:position]
            if operator == "<<" and command.startswith("-", position):
                position += 1
                operator = "<<-"
            if operator in ("<<", "<<-"):
                # A here-document: the delimiter is not a word, and the body
                # is read, kept or skipped once the line has ended.
                while command.startswith((" ", "\t"), position):
                    position += 1
                mark = command[position:position + 1]
                quoted_mark = mark if mark in ("'", '"') else ""
                if quoted_mark:
                    position += 1
                begins = position
                while position < len(command) and (
                        command[position] != quoted_mark if quoted_mark
                        else command[position] not in word_end):
                    position += 1
                here_documents.append((command[begins:position], operator == "<<-", len(tokens)))
                if quoted_mark and position < len(command):
                    position += 1
                # The line's end, or the space, is read next like any other:
                # it is what makes the body start.
                position -= 1
            else:
                if command.startswith("&", position):
                    position += 1
                emit(("&" if attached else "") + command[begins:position])
                # The word after the operator is read next like any one: a
                # process substitution opens with a bracket of its own.
                position -= 1
        elif arithmetic and char in "<>":
            pass  # a shift or a comparison, not a redirection
        elif char == "}" and parameters:
            parameters -= 1
            add(char)
        elif char in "{}" and not _brace_alone(command, position):
            parameters += char == "{" and command[position - 1:position] == "$"
            add(char)
        elif char in ";|&(){} `":
            emit(char)
        else:
            add(char)
        position += 1
    if quote:
        raise ValueError("a quote is left open")
    flush()
    return tokens


def _segment(tokens, at):
    """The ends of the pipeline segment that holds the token at `at`: back to
    the operator before it, and on to the operator after it."""
    start = at
    while start and not (tokens[start - 1][0] == "op" and tokens[start - 1][1] in _SEGMENTS):
        start -= 1
    end = at
    while end < len(tokens) and not (tokens[end][0] == "op" and tokens[end][1] in _SEGMENTS):
        end += 1
    return start, end


def _command_word(words):
    """The name of the command a pipeline segment's words run, past
    assignments, the words that open a compound command and wrappers, and
    the words after it. (None, []) when the words end before the command."""
    words = [token for token in words if token[0] == "word"]
    index = 0
    while index < len(words) and (_is_assignment(words[index]) or words[index][1] in _KEYWORDS):
        index += 1
    while index < len(words) and os.path.basename(words[index][1]) in _RUNNERS:
        index, _, _ = _wrapper_words(os.path.basename(words[index][1]), index + 1, words, {}, {})
    if index == len(words):
        return None, []
    return os.path.basename(words[index][1]), [token[1] for token in words[index + 1:]]


def _reads_commands(name, arguments):
    """Whether the command `name` reads what stands on its standard input as
    command lines: a shell given options only, never `-c` or a script, or
    `source` of the standard input. `eval` takes its arguments and reads
    none."""
    if name in _SHELLS:
        return all(argument.startswith("-") for argument in arguments) and "-c" not in arguments
    return name in (".", "source") and "/dev/stdin" in arguments


def _fed_to_a_shell(tokens, at):
    """Whether the here-document whose `<<` stood at the token `at` is read as
    commands: the command of its pipeline segment reads its input as
    commands; a later segment of the pipeline does; or the segment stands in
    a bracket that a redirection names, and the command taking that
    redirection does."""
    begin, end = _segment(tokens, at)
    name, arguments = _command_word(tokens[begin:end])
    if name is not None and _reads_commands(name, arguments):
        return True
    while end < len(tokens) and tokens[end][0] == "op" and tokens[end][1] == "|":
        begin, end = _segment(tokens, end + 1)
        name, arguments = _command_word(tokens[begin:end])
        if name is not None and _reads_commands(name, arguments):
            return True
    begin, end = _segment(tokens, at)
    if begin >= 2 and tokens[begin - 1] == ("op", "(") and tokens[begin - 2] == ("op", "<"):
        owner = begin - 2
        while owner and not (tokens[owner - 1][0] == "op" and tokens[owner - 1][1] in _SEGMENTS):
            owner -= 1
        name, arguments = _command_word(tokens[owner:begin - 2])
        return name is not None and _reads_commands(name, arguments)
    return False


def _written_to_file(tokens, at):
    """The word naming the file that the command of the here-document's
    pipeline segment writes its output into: the body is then read as that
    file's text, when a shell runs the file. None when it writes to none."""
    begin, end = _segment(tokens, at)
    for index in range(begin, end - 1):
        if tokens[index][0] == "op" and tokens[index][1] in _OUTPUTS \
                and tokens[index + 1][0] == "word" and not tokens[index + 1][1].startswith("&"):
            return tokens[index + 1]
    return None


def _expand(word, names):
    """The variables of a word, each as what the command line assigns it
    (`names`, None for one it unsets) and then as the hook's own environment
    holds it. One that is set nowhere is left as written."""
    def value(match):
        name = match[1] or match[2]
        found = names[name] if name in names else os.environ.get(name)
        return match[0] if found is None else found
    return _VARIABLE.sub(value, word)


def _expanded(word, single, bare, names=None):
    """A word as the shell hands it to git: the variables expanded, and a
    leading `~` when the word began unquoted. A part in single quotes gets
    neither, as the shell leaves it: the word stays literal, and git answers
    for it. What stays unexpanded is returned as it stands; `_placed` then
    reads it for the caller."""
    if single:
        return word
    word = _expand(word, {} if names is None else names)
    if bare and word.startswith("~"):
        word = os.path.expanduser(word)
    return word


def _may_brace(word):
    """Whether `word` holds a brace the shell may expand: one that does not
    open a `${NAME}`."""
    return any(char == "{" and (not position or word[position - 1] != "$")
               for position, char in enumerate(word))


def _sequence(inner):
    """The words a brace sequence stands for (`1..3`, `a..c`, `01..03`, each
    with a step after a second `..`), as bash writes them; None when the
    brace holds no sequence."""
    match = re.fullmatch(r"(.+?)\.\.(.+?)(?:\.\.([+-]?\d+))?", inner)
    if not match:
        return None
    first, last, step = match.groups()
    stride = abs(int(step)) if step and int(step) else 1
    if first.lstrip("+-").isdigit() and last.lstrip("+-").isdigit():
        start, stop = int(first), int(last)
        width = max(len(first), len(last)) if any(
            text.lstrip("+-").startswith("0") for text in (first, last)) else 0
        spell = str
    elif len(first) == len(last) == 1 and first.isalpha() and last.isalpha():
        start, stop, width, spell = ord(first), ord(last), 0, chr
    else:
        return None
    if start > stop:
        stride = -stride
    count = abs(stop - start) // abs(stride) + 1
    if count > _BRACE_LIMIT:
        return _TOO_MANY
    return [spell(start + index * stride).zfill(width) for index in range(count)]


def _braced(word, depth=0):
    """The words a brace expansion makes of an unquoted `word`, as bash does
    before it expands anything else in it; `[word]` when the shell leaves the
    word as it stands. None when the reader cannot say: more words than
    `_BRACE_LIMIT`, or braces nested deeper than it reads."""
    if depth > 16:
        return None
    for begin, char in enumerate(word):
        if char != "{" or (begin and word[begin - 1] == "$"):
            continue
        nested, commas, end = 0, [], None
        position = begin + 1
        while position < len(word) and end is None:
            letter = word[position]
            if letter == "$" and word[position + 1:position + 2] == "{":
                position = word.find("}", position + 2)  # `${NAME}` is the shell's own
                if position < 0:
                    break
            elif letter == "{":
                nested += 1
            elif letter == "}" and nested:
                nested -= 1
            elif letter == "}":
                end = position
            elif letter == "," and not nested:
                commas.append(position)
            position += 1
        if end is None:
            continue
        inner = word[begin + 1:end]
        if commas:
            edges = [-1, *(comma - begin - 1 for comma in commas), len(inner)]
            parts = [inner[a + 1:b] for a, b in zip(edges, edges[1:])]
        else:
            parts = _sequence(inner)
            if parts is None:
                continue
            if parts is _TOO_MANY:
                return None
        pieces = []
        for part in parts:
            inside = _braced(word[:begin] + part + word[end + 1:], depth + 1)
            if inside is None or len(pieces) + len(inside) > _BRACE_LIMIT:
                return None
            pieces.extend(inside)
        return pieces
    return [word]


def _pathspecs(token, names):
    """The pathspecs a commit's path word stands for, as the shell hands them
    to git: the word, or the words a brace expansion makes of an unquoted
    one, each with its variables expanded. A brace inside quotes, or one a
    backslash quotes, is the shell's own doing too: the word stands. None
    where the reader cannot say which they are: a brace outside quotes in
    a word with a quoted part, or more words than `_BRACE_LIMIT`."""
    word, single, bare, quoted, loose = token[1:6]
    pieces = [word]
    if loose and _may_brace(word):
        if single or quoted:
            return None
        pieces = _braced(word)
        if pieces is None:
            return None
    return [_expanded(piece, single, bare or piece.startswith("~"), names)
            for piece in pieces]


def _splits(words, index):
    """Whether the word at `index`, the value an option takes, is one the
    shell would cut into several words, a brace expansion whose later words
    the commit reads as paths or options, or one the reader cannot say of.
    False when no word is there."""
    if index >= len(words) or not (words[index][5] and _may_brace(words[index][1])):
        return False
    word, single, _, quoted = words[index][1:5]
    pieces = None if single or quoted else _braced(word)
    return pieces is None or len(pieces) > 1


def _placed(word, single):
    """Whether an expanded word still cannot be read: a variable that is set
    nowhere, or a command substitution. A word in single quotes is literal,
    so it can: git is asked there, and answers."""
    return not single and ("$" in word or "`" in word)


def _is_assignment(token):
    return bool(token[3] and _ASSIGNMENT.match(token[1]))


def _assigned(variables, token, names):
    """One NAME=value word, its value expanded against what the line assigned
    before it and the hook's own environment."""
    name, _, value = token[1].partition("=")
    variables[name] = _expanded(value, token[2], True, names)


def _options(words, names):
    """The option words after a `git` command word, each value included for
    the six global options that take one, how many words they are, and
    whether every one of them could be read."""
    lead = []
    shown = True
    index = 0
    while index < len(words) and words[index][1].startswith("-"):
        lead.append(_expanded(*words[index][1:4], names))
        shown = shown and not _placed(lead[-1], words[index][2])
        if words[index][1] in _OPTION_WITH_VALUE and index + 1 < len(words):
            index += 1
            lead.append(_expanded(*words[index][1:4], names))
            shown = shown and not _placed(lead[-1], words[index][2])
        index += 1
    return lead, index, shown


def _reads(words, names):
    """What a commit's own words say it reads from the work tree: whether
    every tracked file it finds changed, the paths it names, and whether
    `--include` makes it commit the index beside them. The value of an
    option is never taken for a path. An option the word table does not
    know takes none, and a `--no-` form is not in the table: git reads the
    word after either as a path. A path word stands for the words a brace
    expansion makes of it when it is unquoted. A path, or an option's value,
    the command does not show, or whose brace the reader cannot expand,
    makes the answer every changed file. A commit
    found among the words of another command is read with the words after
    it; `find`'s own `;` and `{}` are left out, and any other word of that
    command may be taken for a path, which then matches nothing."""
    everything, paths, include, only_paths = False, [], False, False
    index = 0
    while index < len(words):
        text = words[index][1]
        index += 1
        if text in _WRAPPER_WORDS:
            continue  # a word of the command the commit was found among
        if only_paths or not text.startswith("-"):
            named = _pathspecs(words[index - 1], names)
            if named is None or any(_placed(path, words[index - 1][2]) for path in named):
                everything = True  # not shown: every changed file is read
            else:
                paths.extend(named)
        elif text == "--":
            only_paths = True
        elif text.startswith("--"):
            name, equals, _ = text[2:].partition("=")
            if name == "pathspec-from-file":
                everything = True  # its paths are read from a file when the commit runs
            elif name in _COMMIT_ALL:
                everything = True
            include = include or name in _COMMIT_INCLUDE
            if not equals and (name in _COMMIT_LONG_VALUE or name == "pathspec-from-file"):
                everything = everything or _splits(words, index)  # its value is the next word
                index += 1
        else:
            position = 1
            while position < len(text):
                letter = text[position]
                position += 1
                if letter in _COMMIT_ALL:
                    everything = True
                elif letter in _COMMIT_INCLUDE:
                    include = True
                elif letter in _COMMIT_VALUE or letter in _COMMIT_OPTIONAL:
                    if position == len(text) and letter in _COMMIT_VALUE:
                        everything = everything or _splits(words, index)
                        index += 1  # the rest of the word, or else the next word
                    break
    return everything, paths, include


def _lead(chain, lead):
    return [part for directory in chain for part in ("-C", directory)] + lead


def _unplaced(chain, environment):
    """What keeps a commit from being placed: the first directory of its
    chain the command does not show, or an environment name that places the
    commit (`_PLACING_VARIABLES`) set to such a value. None when the command
    shows all of them."""
    unknown = next((directory for directory in chain if isinstance(directory, _Unknown)),
                   None)
    for name, value in environment.items():
        if name in _PLACING_VARIABLES and _placed(value, False):
            unknown = _Unknown(f"`{name}` is set to `{value}`, which the command does not show")
    return unknown


def _is_substitution(token):
    """Whether a word is one command substitution and nothing else, in
    parentheses or in backquotes, that the command does not show the output
    of (so not one in single quotes, which is text)."""
    text = token[1]
    return not token[2] and (text.startswith("$(") and text.endswith(")")
                             or len(text) > 2 and text.startswith("`") and text.endswith("`"))


def _commit_subcommand(rest, names):
    """Where `commit` reads as the subcommand of the words after a program
    word: the index of that word, or None when the words end first, or name
    another."""
    _, index, _ = _options(rest, names)
    return index if index < len(rest) and rest[index][1] == "commit" else None


def _commit(rest, chain, environment, names):
    """What the check must know about a `git` command word whose other words
    are `rest`, when its subcommand is `commit`: where it runs and with what
    variables, and what it reads. The lead is None for a commit whose
    repository the command does not show, or whose subcommand a command
    substitution stands for; the second word then says what. `[_PENDING]`
    when these words end before the subcommand."""
    lead, index, shown = _options(rest, names)
    if index >= len(rest):
        return [_PENDING]
    if _is_substitution(rest[index]):
        # The output of the substitution stands where the subcommand stands,
        # and it is computed when the command runs.
        return [(None, _Unread(_SUBCOMMAND), _reads(rest[index + 1:], names))]
    if rest[index][1] != "commit":
        return []
    reads = _reads(rest[index + 1:], names)
    unknown = _unplaced(chain, environment)
    if unknown is not None:
        return [(None, str(unknown), reads)]
    if not shown:
        word = next(word for word in lead if "$" in word or "`" in word)
        return [(None, _not_shown(word), reads)]
    return [(_lead(chain, lead), environment, reads)]


def _textual(words, names):
    """What a command the reader could not read names as its repository and
    its variables, as written: its last `cd <dir>` word, and every NAME=value
    word among its words. The third answer says whether that word could be
    read."""
    lead, variables = [], {}
    for index, token in enumerate(words):
        if os.path.basename(token[1]) == "cd" and index + 1 < len(words) \
                and words[index + 1][1] not in _CD_OPTIONS:
            directory = _expanded(*words[index + 1][1:4], names)
            lead = ["-C", directory]
        elif _is_assignment(token):
            _assigned(variables, token, {**names, **variables})
    return lead, variables, not any(_placed(word, False) for word in lead)


def _fallback(chain, lead, shown, environment):
    """The invocation that stands for a commit the reader could not read: a
    scan where its own `cd` word and the chain place it, with its variables.
    Where even that is a directory the command does not show, the answer is
    that the commit could not be placed (a None lead)."""
    unknown = _unplaced(chain, environment)
    if unknown is not None:
        return None, str(unknown), (False, [], False)
    if not shown:
        return None, _not_shown(lead[-1]), (False, [], False)
    return _lead(chain, lead), environment, (False, [], False)


def _unshown_program(word, rest, names, found):
    """Whether the program word `word`, which the command does not show (a
    variable that is set nowhere, or a command substitution), would run
    `commit` as its subcommand. It may be git: the commit is then left
    unplaced, named for the block, and added to `found`. A program word the
    line shows, whatever it names, and any other subcommand are left alone:
    `"$EDITOR" file` and `$PY -m pytest` commit nothing."""
    if not _placed(_expanded(word[1], word[2], word[3], names), word[2]):
        return False
    where = _commit_subcommand(rest, names)
    if where is None:
        return False
    found.append((None, _Unread(_PROGRAM.format(word[1])), _reads(rest[where + 1:], names)))
    return True


def _resolve(words, chain, environment, names, handed, found, depth):
    """The commit a command the reader does not know may run: each `git`
    command word among its words, with the options before `commit`; the
    commit its program word would run when the command does not show that
    word; and the commit in each string it hands to a shell, read as commands
    (`_read_string`). A wrapped git's own words are expanded with `names`, the
    variables of the shell that reads them; the strings with `handed`, the
    variables the shell that reads them starts with. Answers whether it
    found a commit or left one unplaced, and whether a `git` command word
    ends the words before its subcommand."""
    resolved = pending = reader = False
    command = True  # the first word that is no wrapper is the command word
    names_here, directories, index = dict(names), [], 0
    while index < len(words):
        token = words[index]
        name = os.path.basename(token[1])
        if name in _RUNNERS:
            # A wrapper among the words: its own directory option is kept for
            # the commit it runs.
            assigned = {}
            index, directory, _ = _wrapper_words(name, index + 1, words, assigned, names_here)
            names_here.update(assigned)
            environment = {**environment, **assigned}
            if directory is not None:
                directories.append(directory)
            continue
        if command:
            # The command word: whether it reads the strings it is given as
            # commands decides what a variable in double quotes is.
            command, reader = False, name in _READERS and not _placed(token[1], token[2])
            resolved = _unshown_program(token, words[index + 1:], names_here, found) or resolved
        if name == "git":
            here = [*chain, *(_directory_of(word, names_here) for word in directories)]
            invocations = _commit(_git_words(words[index + 1:]), here, environment, names_here)
            if invocations == [_PENDING]:
                pending = True
            else:
                found.extend(invocations)
                resolved = resolved or bool(invocations)
        index += 1
    for token in words:
        text = _string_of(token, names_here, reader)
        if text is not None:
            resolved = _read_string(text, chain, environment, handed, environment, found,
                                    depth) or resolved
    return resolved, pending


def _read_string(text, chain, environment, names, exported, found, depth):
    """The commits of a string a shell reads as commands (`text`), read as a
    line nested one deeper than `depth`, where the command that hands it on
    stands. `names` and `exported` are what the shell that reads it starts
    with. Answers whether a commit was found or left unplaced. False when the
    string could not be read, and when it lies past the depth the reader
    reads (`_DEPTH`) and spells no commit: one that lies past it and spells
    a commit is left unplaced, never scanned where the line runs."""
    if depth >= _DEPTH:
        if _SPELLS_COMMIT.search(text):
            found.append((None, _Unread(_TOO_DEEP), (False, [], False)))
            return True
        return False
    try:
        inner = _commits_in(text, depth + 1, names, exported, True)
    except ValueError:
        return False
    for lead, variables, reads in inner:
        # The string runs where its command stands: the chain around it leads.
        found.append((_lead(chain, lead), {**environment, **variables}, reads)
                     if lead is not None else (None, variables, reads))
    return bool(inner)


def _wrapper_words(wrapper, position, words, variables, names):
    """The words of one wrapper (`_RUNNERS`), from the word after its name at
    `position`. Its assignments are kept in `variables`. An option whose
    value is the word after it takes that word, long or short, bundled or
    attached; a long option the tables do not know takes the word after it
    unless that is `git`; `--` ends its options; then so many words as it
    takes before its command are passed over. The string `env -S` takes is
    split as `env` splits it, and an assignment in it is kept. The wrapper's
    directory option, wherever it stands, is answered as the word that names
    the directory; the words that were the values of its options, which may
    be strings it hands on, as a list; and the position of the command it
    runs."""
    directories = _WRAPPER_DIRECTORY.get(wrapper, ())
    values = _WRAPPER_VALUE.get(wrapper, ())
    flags = _WRAPPER_FLAG.get(wrapper, ())
    before = _WRAPPER_OPERANDS.get(wrapper, 0)
    directory, taken, ended = None, [], False
    while position < len(words):
        word = words[position]
        text = word[1]
        following = words[position + 1] if position + 1 < len(words) else None
        if _is_assignment(word) and not ended:
            _assigned(variables, word, {**names, **variables})
            position += 1
            continue
        if ended or not text.startswith("-") or text == "-":
            if not before:
                break
            before, position = before - 1, position + 1
            continue
        if text == "--":
            ended, position = True, position + 1
            continue
        if text.startswith("--"):
            option, equals, value = text.partition("=")
            if option in directories:
                if equals:
                    directory, position = ("word", value, word[2], False, False, word[5]), position + 1
                elif following is not None:
                    directory, position = following, position + 2
                else:
                    position += 1  # its value is missing: the wrapper refuses
                continue
            if equals:
                _wrapper_value(wrapper, option, ("word", value, word[2], False, False, word[5]),
                               variables, names)
            takes = not equals and following is not None and (
                option in values or (option not in flags and not following[1].startswith("-")
                                     and os.path.basename(following[1]) != "git"))
            if takes:
                _wrapper_value(wrapper, option, following, variables, names)
                taken.append(following)
                position += 2
            else:
                position += 1
            continue
        letters, index = text[1:], 0
        while index < len(letters):
            letter = "-" + letters[index]
            if letter not in directories and letter not in values:
                index += 1
                continue
            rest = (("word", letters[index + 1:], word[2], word[3], False, word[5])
                    if index + 1 < len(letters) else following)
            if letter in directories:
                directory = rest
            elif rest is not None:
                _wrapper_value(wrapper, letter, rest, variables, names)
                taken.append(rest)
            position += 1 if rest is None or index + 1 < len(letters) else 2
            break
        else:
            position += 1
    return position, directory, taken


def _wrapper_value(wrapper, option, word, variables, names):
    """A value a wrapper's option takes, where the wrapper makes it something
    of the command's: `env -S` splits its string, and an assignment in it is
    set for the command."""
    if wrapper == "env" and option in ("-S", "--split-string"):
        for piece in word[1].split():
            if _ASSIGNMENT.match(piece):
                name, _, value = piece.partition("=")
                variables[name] = _expanded(value, False, True, names)


def _directory_of(word, names):
    """The directory a wrapper's option names, as its command will see it;
    `_Unknown` when the command does not show it."""
    directory = _expanded(*word[1:4], names)
    return _Unknown(_not_shown(directory)) if _placed(directory, word[2]) else directory


def _handed_to_shell(name, rest, redirected, piped, scope):
    """The files an echo or a printf wrote, or a here-document wrote, that the
    command `name rest` hands to a shell, out of what the scope stores. A
    shell, `source`, `.` or `eval` takes every stored file its words name or
    its redirections read (`sh < s.sh`), and every stored file the command
    piped into it named (`cat s.sh | sh`). Any other command leaves those
    where they are when a pipe takes its output, and takes none when none
    does: a command that only names the file leaves it alone. Each is taken
    out as it is answered, as the words an echo printed, or as the text of a
    here-document."""
    named = [os.path.basename(token[1]) for token in (*rest, *redirected)]
    stored = scope["written"]
    if name in _READERS:
        taken = [stored.pop(name) for name in dict.fromkeys([*scope["piped"], *named])
                 if name in stored]
        scope["piped"] = []
        return taken
    # A pipe carries the output on: what the segment before left waiting goes
    # with it, with the stored files this segment names.
    scope["piped"] = ([*scope["piped"], *(name for name in named if name in stored
                                         and name not in scope["piped"])] if piped else [])
    return []


def _read(words, scope, found, executed, depth, written=(), redirected=(), piped=False):
    """One command between two separators: what it sets in its scope, and the
    commit it may run, added to `found`. `executed` says whether what an
    echo or a printf prints is taken as commands; `written` and `redirected`
    are the files the redirections before it write to and read from; `piped`
    says whether a pipe takes its output. Returns whether it was a `cd`, which changes the
    directory of the commands after it, and whether a `git` command word ends
    these words before its subcommand."""
    position, variables = 0, {}
    names = scope["names"]
    while position < len(words) and _is_assignment(words[position]):
        _assigned(variables, words[position], {**names, **variables})
        position += 1
    if position == len(words):
        names.update(variables)  # assignments alone: the shell keeps them for what follows
        return False, False
    directories, values = [], []  # what the wrappers' own options name and take
    while position < len(words):
        name = os.path.basename(words[position][1])
        if name in _KEYWORDS:
            position += 1
        elif name in _WRAPPERS:
            # A wrapper's options are read wherever they stand, one wrapper
            # after another; its directory option names where its command runs.
            position, directory, taken = _wrapper_words(name, position + 1, words, variables, names)
            if directory is not None:
                directories.append(directory)
            values.extend(taken)
        else:
            break
    if position == len(words):
        return False, False
    program = _expanded(*words[position][1:4], names)
    # The program word as the shell hands it on: a variable in it is
    # expanded; one that stays unread is kept as written, to be named.
    name = os.path.basename(program if not _placed(program, words[position][2])
                            else words[position][1])
    rest = words[position + 1:]
    chain = [*scope["directories"], *(_directory_of(word, names) for word in directories)]
    environment = {**scope["exported"], **variables}
    # What a here-document that this command reads keeps for its body.
    scope["body"] = (chain, environment, name in (".", "source"))
    if name in ("echo", "printf"):
        # What an echo prints runs where the command that takes its output
        # runs, not in the directory a wrapper's option names for the echo.
        chain = list(scope["directories"])
    text = " ".join(_argument(token, names) for token in words[position:])
    if name in ("echo", "printf") and not executed:
        # Printed to the caller, or written to a file no later command gives
        # to a shell: its words run nowhere. What it prints is what the
        # older rule reads, a variable in double quotes expanded.
        for target in written:
            scope["written"][os.path.basename(target[1])] = list(words)
        scope["printed"] = scope["printed"] or bool(_LEGACY_COMMIT.search(text))
        return False, False
    # What a wrapper's options took as their values may be a string it hands on.
    _resolve(values, chain, environment, names, environment, found, depth)
    pending = False
    if name == "git":
        # A git command was read: `commit` among its words is its argument
        # then, not a commit the older rule found.
        scope["read"] = True
        invocations = _commit(_git_words(rest), chain, environment, names)
        if invocations == [_PENDING]:
            pending = True
        else:
            found.extend(invocations)
    elif _unshown_program(words[position], rest, names, found):
        pass  # the program that would run `commit` is not shown: the block names it
    elif name in ("cd", "pushd", "popd") and not directories:
        arguments = [token for token in rest if token[1] not in _CD_OPTIONS]
        if name == "popd" or (name == "pushd" and not arguments) or any(
                token[1] in ("-", "+", "+-") for token in arguments):
            scope["directories"].append(_Unknown(_MEMORY))
        elif len(arguments) == 1:
            directory = _expanded(*arguments[0][1:4], names)
            if _placed(directory, arguments[0][2]):
                scope["directories"].append(_Unknown(_not_shown(directory)))
            elif directory:
                scope["directories"].append(directory)
        elif not arguments:
            scope["directories"].append(_expanded("~", False, True, names))
        return True, False
    elif name == "export":
        for token in rest:
            if _is_assignment(token):
                _assigned(variables, token, {**names, **variables})
        names.update(variables)
        scope["exported"].update(variables)
    elif name == "unset":
        for token in rest:
            # Empty from here on, whatever the hook's environment holds: a
            # name the shell did not set expands to nothing, and `cd ""`
            # keeps the directory.
            names[token[1]] = ""
            scope["exported"].pop(token[1], None)
    else:
        # A wrapper's own words are expanded by this shell, as a direct
        # git's are, with every variable the line assigned; a string it hands
        # to a shell is expanded by that shell, which sees the exported
        # variables and the command's own assignments only.
        for script in _handed_to_shell(name, rest, redirected, piped, scope):
            if isinstance(script, str):
                _read_string(script, chain, environment, environment, found, depth)
            else:
                _resolve(script[1:], chain, environment, names, environment, found, depth)
        if name == "eval":
            # `eval` joins its arguments and reads them as one command line in
            # this shell: its words together are the string, whatever each
            # was quoted as.
            resolved = _read_string(" ".join(_argument(token, names) for token in rest), chain,
                                    environment, names, scope["exported"], found, depth)
        else:
            resolved, pending = _resolve(words[position:], chain, environment, names,
                                         environment, found, depth)
        if not resolved and _LEGACY_COMMIT.search(text):
            lead, extra, shown = _textual(words[position:], names)
            found.append(_fallback(chain, lead, shown, {**environment, **extra}))
    return False, pending


def _scope(scope, kind):
    """The state of a shell as the reader keeps it: the directories its `cd`
    words named, the variables its line assigned and exported, and what they
    were where the current list began (`start`: an asynchronous list runs in
    a subshell, and nothing of it is left after it). A scope opened by a
    bracket or a backtick pair starts as the one around it; what changes in
    it stays there."""
    opened = dict(directories=list(scope["directories"]), names=dict(scope["names"]),
                  exported=dict(scope["exported"]), written=scope["written"], kind=kind,
                  read=False, printed=False, piped=[])
    opened["start"] = _snapshot(opened)
    return opened


def _snapshot(scope):
    return list(scope["directories"]), dict(scope["names"]), dict(scope["exported"])


def _restore(scope, state):
    scope["directories"], scope["names"], scope["exported"] = (
        list(state[0]), dict(state[1]), dict(state[2]))


def _words_of(token, names):
    """The words a bare `$NAME` stands for: the value of the variable, as the
    line assigns it or as the hook's environment holds it, split into words
    as the shell splits it. Any other word is itself, and so is a variable
    that is set nowhere: the commands after show it and say what they could
    not read. A command substitution in double quotes that is the whole word
    is the words a literal `echo` prints, or the word as written."""
    found = None if token[2] or token[4] else _VARIABLE.fullmatch(token[1])
    if found is not None:
        name = found[1] or found[2]
        value = names[name] if name in names else os.environ.get(name)
        if value is None or _placed(value, False):
            return [token]  # set nowhere, or computed when the command runs: named as written
        return [("word", piece, False, False, False, False) for piece in value.split()]
    if token[4] and _is_substitution(token) and (words := _echo_prints(token[1])) is not None:
        return words
    return [token]


def _variable_value(token, names):
    """The value of a word that is a variable in double quotes and nothing
    else, as the line assigns it or as the hook's environment holds it: the
    shell that read the line expanded it before the command saw it. None for
    any other word, for one that is set nowhere, and for one whose value the
    command does not show."""
    if not token[4] or token[2]:
        return None
    found = _VARIABLE.fullmatch(token[1])
    if found is None:
        return None
    name = found[1] or found[2]
    value = names[name] if name in names else os.environ.get(name)
    return value if value is not None and not _placed(value, False) else None


def _string_of(token, names, reader):
    """The text of a word a shell may read as commands, or None: a quoted
    string, or one written with its spaces escaped, which are undone by now.
    A variable in double quotes is its value, and only for a command that
    reads the strings it is given as commands: any other command was handed
    the expanded text, not commands."""
    value = _variable_value(token, names)
    if value is not None:
        return value if reader else None
    return token[1] if token[4] or _SPACE.search(token[1]) else None


def _argument(token, names):
    """A word as `eval` reads it: a variable in double quotes is the value the
    line assigns it or the hook's environment holds it, and nothing when
    neither shows it; any other word is its text."""
    if token[4] and not token[2] and _VARIABLE.fullmatch(token[1]):
        return _variable_value(token, names) or ""
    return token[1]


def _echo_prints(text):
    """The words a literal `echo` prints inside a command substitution that
    is the whole of `text`; None when the substitution holds anything else,
    or cannot be read."""
    inner = text[2:-1] if text.startswith("$(") else text[1:-1]
    try:
        words = [token for token in _shell_tokens(inner) if token[0] == "word"]
    except ValueError:
        return None
    if not _is_literal_echo(words):
        return None
    return [("word", piece, False, False, False, False)
            for piece in " ".join(token[1] for token in words[1:]).split()]


def _is_literal_echo(words):
    """Whether these words are an `echo` of literal words, whose output the
    reader can write out: no option, no variable, no substitution."""
    return bool(words) and os.path.basename(words[0][1]) == "echo" and all(
        not _placed(token[1], token[2]) and not token[1].startswith("-")
        for token in words[1:])


def _own_word(last):
    """Whether the word before a command substitution is a whole word of the
    git command, an option: the output of the substitution is then a word of
    its own after it. A lone `$` is that output's own beginning, a `git`
    before a backquote is left to `_subcommand_after`, and any other word is
    one it was glued to."""
    return last is None or last[1].startswith("-")


def _subcommand_after(tokens, at):
    """The plain word that stands for the subcommand after the backquote that
    closes the one opened at `at`, past the global options of a git command
    and its redirections; None when none does. An option that is not a global
    one belongs to a subcommand, so that stood before it."""
    close = next((position for position in range(at + 1, len(tokens))
                  if tokens[position] == ("op", "`")), None)
    skip = False
    for token in tokens[close + 1:] if close is not None else ():
        if skip:
            skip = False
        elif token[0] == "op":
            if token[1] in _SEGMENTS:
                break
            skip = _is_redirection(token[1])
        elif token[1].startswith("-"):
            name, attached, _ = token[1].partition("=")
            if name not in _OPTION_WITH_VALUE:
                return None
            skip = not attached
        else:
            return token[1]
    return None


def _awaiting(word):
    """Whether a git option word waits for its value in the word after it."""
    return word is not None and word[1] in _OPTION_WITH_VALUE


def _git_words(words):
    """The words after a `git` command word, without a lone `$` that ends
    them: that is the beginning of a command substitution, whose output may
    be the subcommand, not an argument."""
    if words and words[-1][1] == "$" and not (words[-1][2] or words[-1][4]):
        return words[:-1]
    return words


def _echo_words(words):
    """The words a literal `echo` prints, or None when these words are none."""
    if not _is_literal_echo(words):
        return None
    return [("word", piece, False, False, False, False)
            for piece in " ".join(token[1] for token in words[1:]).split()]


def _keep_marks(onto, scope):
    """A scope that closes was read of the line: what it read stays read, so
    the older rule does not take the line over."""
    onto["read"] = onto["read"] or scope["read"]
    onto["printed"] = onto["printed"] or scope["printed"]


def _commits_in(command, depth=0, names=None, exported=None, selection=False):
    """What each commit invocation of `command` says about the repository it
    runs in: a list of (lead, variables), in order, one per invocation; the
    lead is the list of words put before each question the check asks, and
    None for a commit the command does not place (the check then blocks, and
    the second word says why). With `selection` each entry carries a third
    word, what the commit reads from the work tree (`_reads`). `names` and
    `exported` are what a command enclosing this one hands down.

    A `git` command word is found after variable assignments, after a word
    that runs the command written after it (in a directory its own option
    names, when it names one), and after the words that open a compound
    command. Any other command is read for each `git` command word among its
    words, so `timeout 5 git commit` is read; for the commit its program word
    would run when the command does not show that word; and for the commit in
    each string it hands to a shell, so `sh -c 'cd X && git commit'`, `sh -c
    git\\ commit` and `eval "git commit"` are. A here-document a shell reads
    is read as commands, in a scope of its own. A command whose commit the
    reader still cannot read is scanned where its own `cd` word and the chain
    place it. What an echo or a printf prints is read as commands when a pipe
    or a process substitution takes its output, or when a later command hands
    the file it wrote to a shell.

    The lead of a commit is the chain of directories the `cd`, `pushd` and
    `popd` words before it name, each as `-C`, then its own option words. A
    `cd` inside a bracket or a backtick pair ends with it; one in a pipeline
    or an asynchronous list changes nothing after it. Every `cd` is read as
    taken. A directory the command does not show is kept as `_Unknown`, and
    the commits after it are not placed. A variable is read as the line
    assigns it before the command, in the scope it was assigned in; then as
    the hook's own environment holds it. An assignment that stands alone, and
    one an `export` writes, is for the commands after it too; one written
    before a command is for that command's environment and for a shell it
    hands a string to, not for the words of the command itself. The words of
    a `git` among another command's words are expanded by this shell, as a
    direct git's are, with every variable the line assigned; a string handed
    to a shell is expanded by that shell, which sees the exported variables
    and the command's own assignments only. The variables set before `git`
    are set for its questions; a value the command does not show is not.
    A bare `$NAME` whose value the line or the hook's environment holds is
    the words of its value. A variable in double quotes is its value too,
    read as commands for a command that reads the strings it is given as
    commands (`_READERS`). A command name, or a git subcommand, that a
    literal `echo` prints in a command substitution is the words it prints;
    any other substitution standing for the subcommand leaves the commit
    unplaced. A `git` whose subcommand lies past a command substitution is
    read on past it, the output standing for one word the command does not
    show: a commit that names it in an option is not placed.

    When no command of a line was read and the words it read spell a commit
    as the older rule took one (the body of a here-document is not among
    them, nor the text of one written to a file), the line is scanned where
    its last `cd` names. What a scope that closes read of the line stays
    read. Raises ValueError when the command cannot be read as written."""
    tokens = _shell_tokens(command)
    found = []
    scopes = [_scope(dict(directories=[], names={} if names is None else names,
                          exported={} if exported is None else exported, written={}), "shell")]
    words = []
    redirected = skip = absorb = False
    written, reads, kind = [], [], ""
    stored = None  # a here-document written to a file: the file's word, the body's text
    unread = set()  # the tokens of those, which are no command of the line
    for index in range(len(tokens) + 1):
        token = tokens[index] if index < len(tokens) else ("op", "\n")
        if token[0] == "word":
            if stored is not None:
                stored.append(token)
            elif skip:
                skip = False
                (written if kind in (">", ">>", "&>", "&>>") else reads).append(token)
            elif absorb and not (token[1].startswith("-") or token[1] == "commit"):
                pass  # glued to, or standing before the subcommand after, an unread word
            else:
                absorb = False
                words.extend(_words_of(token, scopes[-1]["names"]))
            continue
        operator = token[1]
        skip = absorb = False
        scope = scopes[-1]
        if operator == "body-file":
            stored = []
            continue
        if operator == "body-file-end":
            if len(stored) == 2:
                scope["written"][os.path.basename(stored[0][1])] = stored[1][1]
            unread.update(range(index - len(stored), index))
            stored = None
            continue
        if operator == "body-in":
            # A here-document a shell reads as commands, in a scope of its
            # own: where the command that reads it runs, with the variables
            # that command's shell starts with. A child shell sees the
            # exported variables and the ones set before its command; a name
            # the line assigned without exporting is empty for it.
            chain, environment, same = scope.pop(
                "body", (scope["directories"], scope["exported"], False))
            opened = _scope(scope, "body")
            opened["directories"] = list(chain)
            opened["exported"] = dict(environment)
            opened["names"] = dict(scope["names"]) if same else {
                **{name: "" for name in scope["names"]}, **environment}
            opened["start"] = _snapshot(opened)
            scopes.append(opened)
            words, redirected, written, reads = [], False, [], []
            continue
        if operator == "body-out" and scope["kind"] == "body":
            scopes.pop()
            _keep_marks(scopes[-1], scope)
            words, redirected, written, reads = [], False, [], []
            continue
        if _is_redirection(operator):
            redirected = True
            # The file a redirection names is not an argument; a here-string
            # is, a shell may read it.
            skip, kind = operator != "<<<", operator
            continue
        before = _snapshot(scope)
        # What an echo prints is taken as commands when a pipe takes it, when
        # it is written into a process substitution (the bracket ends its
        # command), or when it ends inside a bracket or a backtick pair; at
        # the end of its list it goes to the caller or to a file.
        executed = bool(operator not in ("\n", "&", ";", "&&", "||") or (
            scope["kind"] != "shell" and operator not in ("\n", "&")))
        was_cd, pending = _read(words, scope, found, executed, depth, written, reads,
                                piped=operator == "|")
        if operator in (";", "\n", "&"):
            if operator == "&":
                _restore(scope, scope["start"])
            scope["start"] = _snapshot(scope)
        elif operator == "|":
            # A segment of a pipeline runs in a subshell: nothing of it reaches
            # the commands after.
            _restore(scope, before)
        following = []
        if operator == "(" or (operator == "`" and scope["kind"] != "backtick"):
            # A `cd` whose directory a command substitution computes: the
            # word before the bracket, or the `cd` alone before a backtick,
            # is not that directory.
            if was_cd and scope["directories"]:
                scope["directories"][-1] = _Unknown(_SUBSTITUTION)
            opened = _scope(scope, "bracket" if operator == "(" else "backtick")
            if pending:
                # The command goes on past the substitution; its output is one
                # word the command does not show, or the words a literal `echo`
                # prints, in place of the word it began: a lone `$`, or an
                # option's value it was glued to.
                last = words[-1] if words else None
                opened["glued"] = last is not None and last[1] != "$" and last[1].endswith("$")
                # The value of a placing option that waits for the word after
                # it is never taken from a literal echo: it stays a word the
                # command does not show.
                opened["value"] = _awaiting(words[-2] if last is not None and last[1] == "$"
                                            and len(words) > 1 else last)
                own = _own_word(last)
                if operator == "`" and not (opened["glued"] or opened["value"] or own):
                    # A backquote leaves no mark on the word it is glued to. After
                    # an option's value its output stands where the subcommand
                    # stands when none follows it: it is read then as the `$` of
                    # a substitution leaves it, after the value. When a
                    # subcommand follows, the output is part of that value.
                    if _subcommand_after(tokens, index) is None:
                        own = True
                    else:
                        opened["value"] = True
                opened["carry"] = (
                    [*words[:-1], ("word", last[1][:-1], *last[2:])] if opened["glued"] else
                    list(words) if own else list(words[:-1]))
            elif not words or [token[1] for token in words] == ["$"]:
                opened["names_a_command"] = True
            scopes.append(opened)
        elif (operator == ")" and scope["kind"] == "bracket") or (
                operator == "`" and scope["kind"] == "backtick"):
            scopes.pop()
            _keep_marks(scopes[-1], scope)
            if "carry" in scope:
                printed = None if scope.get("value") else _echo_words(words)
                output = [_UNRESOLVED] if printed is None else printed
                carry = scope["carry"]
                if scope.get("glued") and output:
                    last = carry[-1]
                    glued = ("word", last[1] + output[0][1], *last[2:])
                    carry, output = [*carry[:-1], glued], output[1:]
                following, absorb = [*carry, *output], printed is None
            elif scope.get("names_a_command"):
                # The output stands for the command word: the words a literal
                # `echo` prints, or one word the command does not show.
                printed = _echo_words(words)
                following = [_UNRESOLVED] if printed is None else printed
        words, redirected, written, reads = following, False, [], []
    # A line nothing was read of: the older rule still decides. The chain
    # holds the `cd` words that were read, so the last `cd` of the text
    # stands for the line only when there is none.
    line = scopes[0]
    read = [token for index, token in enumerate(tokens)
            if token[0] == "word" and index not in unread]
    if not found and not any(scope["read"] or scope["printed"] for scope in scopes) \
            and _LEGACY_COMMIT.search(" ".join(token[1] for token in read)):
        lead, variables, shown = _textual(read, line["names"]) \
            if not line["directories"] else ([], {}, True)
        found.append(_fallback(line["directories"], lead, shown,
                               {**line["exported"], **variables}))
    if selection:
        return found
    return [entry[:2] for entry in found]


def _raw_fallback(command):
    """A line the reader cannot read as written (a quote left open, a
    backslash ending it), which the older rule takes for a commit: it is
    scanned where the last `cd` of its text names, with the NAME=value words
    of its text as the environment; where that cannot be expanded, the commit
    could not be placed."""
    if not _LEGACY_COMMIT.search(command):
        return []
    lead, shown = [], True
    matches = list(_RAW_CD.finditer(command))
    if matches:
        word = matches[-1][1]
        directory = _expanded(word.strip("\"'"), word[:1] == "'", True)
        lead, shown = ["-C", directory], not _placed(directory, word[:1] == "'")
    variables = {}
    for match in _RAW_ASSIGNMENT.finditer(command):
        word = match[2]
        variables[match[1]] = _expanded(word.strip("\"'"), word[:1] == "'", True)
    return [_fallback([], lead, shown, variables)]


def get_staged_files(where=None):
    """Returns the list of staged files, EXCLUDING deletions; [] when git's
    answer is empty (nothing is staged); None when git did not answer (a
    timeout or a launch failure); and git's exit status when git exited
    non-zero. For this command a non-zero exit is always an error (not a
    repository, a bad revision, a corrupt index, a directory `-C` cannot
    change into), so no list arrived then either. None and the exit status
    are not an empty list: nothing can be scanned, and an empty list in their
    place would read as "nothing is staged". The status is a `_GitError`,
    which also carries git's first stderr line, the reason git refused.
    `where` names the repository the commit runs in (`_ask`).

    `--diff-filter=d` excludes deletion-only stagings so security scans (which
    inspect staged content for secrets / .env paths) do not flag a user's
    `git rm --cached <file>` remediation. The deleted path has no staged
    content to scan and no new secret to leak — excluding at the source of
    truth keeps downstream checks (check_security, check_hardcoded_secrets,
    check_frontend_credentials, check_direct_api_calls) correct by default.

    PATH BYTES, NOT TEXT, AND NUL-SEPARATED SO GIT CANNOT QUOTE THEM. Two
    layers, and the second is the one a decode-only fix misses:
      - `run_git` decodes with the locale encoding unless told otherwise, so a
        name that is not valid UTF-8 raised UnicodeDecodeError inside a
        registered hook, and the caller's catch-all allowed the commit with
        every scan skipped.
      - `-z` stops git C-QUOTING such a name first. Measured: with the default
        `core.quotePath=true`, `diff --name-only` prints a 0xff byte as the
        ASCII text `\\377` and wraps the whole path in quotes, so the name
        arrived mangled (and the `.env` suffix test missed it) whether or not
        the decode was fixed. A record is NUL-terminated, so the only thing
        dropped is the final terminator.
    """
    result = _ask(
        ["diff", "--name-only", "--cached", "--diff-filter=d", "-z"], where,
        text=False, timeout=_READ_SECONDS
    )
    if result is None:
        return None
    if result.returncode != 0:
        return _GitError(result.returncode, _first_stderr_line(result.stderr))
    return _paths(result)


def _paths(result):
    """The paths of an answer git wrote as NUL-separated names, decoded as the
    file system decodes them: the final terminator is the only byte
    dropped."""
    records = os.fsdecode(result.stdout or b"").split("\0")
    if records and records[-1] == "":
        records.pop()
    return records


# How long the commit check waits for git to answer: once for the list of
# staged files, then for `git show` on each staged file.
_READ_SECONDS = 5
# How each message of an incomplete check begins. A block made of such lines
# and no other is an incomplete check, not a violation.
_INCOMPLETE_HEAD = "COMMIT CHECK INCOMPLETE: "
# How the message for one staged file that no scan could read begins.
_INCOMPLETE = _INCOMPLETE_HEAD + "staged file "
_UNREADABLE_CLOSER = ("No violation was found: each file named above could not be "
                      "read, so its scans did not run.")
_LIST_CLOSER = ("No violation was found: the staged file list could not be read, so "
                "no file was scanned.")
# What a commit reads from the work tree, and how its blocks begin and end.
_WORK_TREE_LIST = "list of files the commit reads from the work tree"
_WORK_TREE_CLOSER = ("No violation was found: the files the commit reads from the work tree "
                     "could not be listed, so no file was scanned.")
_COMMAND_CLOSER = ("No violation was found: the commit command could not be read, so no "
                   "file was scanned.")


def _why(error):
    """An error that kept a file of the work tree from being read, in the
    fewest words: what the system said, or else its type."""
    return getattr(error, "strerror", None) or str(error)


def _git_gave_nothing(reason):
    """Why git gave nothing to scan for a staged file, for a message: `reason`
    is None when git did not answer, or the exit status of a `show` that
    exited non-zero."""
    return "git did not answer" if reason is None else f"git exited {reason}"


def _could_not_read(filename, reason=None):
    """The blocking message for a staged file no scan could read: `git show`
    gave nothing to scan for it, by not answering (`reason` None) or by
    exiting non-zero (`reason` is its code), so going on would pass it
    unscanned. It names the cause and the action that unblocks the other
    changes: unstage the file. The file itself cannot be scanned here. For a
    file the commit takes from the work tree (`reason` is the error), the
    message says so."""
    if isinstance(reason, OSError):
        return (f"{_INCOMPLETE_HEAD}work-tree file {filename} could not be read "
                f"({_why(reason)}); its scans did not run.")
    if reason is None:
        cause = f"{_git_gave_nothing(reason)} within {_READ_SECONDS} s"
        cannot = "a file git cannot read in time"
    else:
        cause = _git_gave_nothing(reason)
        cannot = "a file git cannot read"
    return (
        f"{_INCOMPLETE}{filename} could not be read ({cause}); "
        f"its scans did not run. To commit the other changes, unstage this "
        f"file: {cannot} cannot be scanned here"
    )


def _list_unreadable(exit_status=None, which="staged file list"):
    """The blocking message for a staged-file list that did not arrive, so
    no file was scanned: git did not answer or could not be started, or
    exited non-zero and `exit_status` is its code, a `_GitError` that
    carries git's first stderr line, named after the code when git wrote
    one. `which` names the list for one the commit reads from the work
    tree."""
    if exit_status is None:
        reason = f"git did not answer within {_READ_SECONDS} s or could not be started"
    else:
        detail = getattr(exit_status, "detail", "")
        reason = f"git exited {exit_status}" + (f": {detail}" if detail else "")
    return (
        f"{_INCOMPLETE_HEAD}the {which} could not be read "
        f"({reason}); no file was scanned"
    )


def _unreadable_command(detail):
    """The blocking message for a commit the command does not place, or whose
    program or subcommand it does not show: no repository was known to ask
    of, so no file was scanned. `detail` names what the command did not
    show: a directory, or the whole reason for anything else."""
    reason = detail if isinstance(detail, _Unread) else f"its repository is unknown: {detail}"
    return (f"{_INCOMPLETE_HEAD}a commit command in this line could not be read "
            f"({reason}); no file was scanned")


def get_staged_file_content(filename, where=None):
    """Returns the content of a staged file, read from the repository the
    commit runs in (`where`, see `_ask`); None when git did not answer,
    by a timeout or a launch failure; and git's exit status when git exited
    non-zero. The staged list named the path, so that exit is an error (an
    object git cannot read, a corrupt index), not "the path is not in the
    index": git gave nothing to scan. None and the status are not an empty
    file: no scan read it, so each scan that reads the file names it in a
    blocking message instead of passing it unscanned.

    CONTENT BYTES ARE DECODED WITH surrogateescape. `run_git`'s text=True
    raised UnicodeDecodeError on a staged BINARY file, and the caller's
    catch-all then allowed the commit with all four scans skipped. Every scan
    here is a regex over ASCII patterns, so a surrogateescape decode preserves
    each ASCII run and cannot hide a match. Skipping undecodable files instead
    would be the weaker trade: it leaves a real file unscanned in a security
    gate. Reading a timeout as an empty file was that same trade.
    """
    result = _ask(["show", f":{filename}"], where, text=False, timeout=_READ_SECONDS)
    if result is None:
        return None
    if result.returncode != 0:
        return result.returncode
    # Explicit codec, not os.fsdecode: on Windows fsdecode uses surrogatepass,
    # which raises on an invalid byte and would bring the abort back.
    return (result.stdout or b"").decode("utf-8", "surrogateescape")


def get_unstaged_files(where=None):
    """The tracked files whose work-tree copy differs from the index,
    excluding deletions: what `git commit -a` adds to the index before it
    commits, and what `-p` and `--interactive` may pick from. [] when git's
    answer is empty; None and git's exit status as `get_staged_files` answers
    them. `where` names the repository the commit runs in."""
    result = _ask(["diff", "--name-only", "--diff-filter=d", "-z"], where,
                  text=False, timeout=_READ_SECONDS)
    if result is None:
        return None
    if result.returncode != 0:
        return _GitError(result.returncode, _first_stderr_line(result.stderr))
    return _paths(result)


def get_changed_files(paths, where=None):
    """The paths a commit naming `paths` writes, as `git diff --name-only HEAD
    -- <paths>` names them: each tracked path under the pathspecs whose
    work-tree copy differs from HEAD, a deletion apart, relative to the top
    of the work tree. On a branch that has no commit yet the paths are
    measured from the empty tree. A pathspec under which nothing changed
    gives []. None when git did not answer, and git's exit status when git
    exited non-zero. `where` names the repository the commit runs in."""
    question = ["diff", "--name-only", "--diff-filter=d", "-z", "HEAD", "--", *paths]
    result = _ask(question, where, text=False, timeout=_READ_SECONDS)
    if result is not None and result.returncode != 0:
        # No HEAD: a branch with no commit yet. Any other refusal stands.
        head = _ask(["rev-parse", "--verify", "--quiet", "HEAD"], where, text=True,
                    timeout=_READ_SECONDS)
        if head is None:
            return None
        if head.returncode == 0:
            return _GitError(result.returncode, _first_stderr_line(result.stderr))
        empty = _ask(["hash-object", "-t", "tree", os.devnull], where, text=True,
                     timeout=_READ_SECONDS)
        if empty is None:
            return None
        if empty.returncode != 0 or not empty.stdout.strip():
            return _GitError(empty.returncode or 1, _first_stderr_line(empty.stderr))
        question[4] = empty.stdout.strip()
        result = _ask(question, where, text=False, timeout=_READ_SECONDS)
        if result is None:
            return None
    if result is None:
        return None
    if result.returncode != 0:
        return _GitError(result.returncode, _first_stderr_line(result.stderr))
    return _paths(result)


def get_work_tree_root(where=None):
    """The directory at the top of the work tree the commit runs in, as `git
    rev-parse --show-toplevel` gives it: an absolute path. None when git did
    not answer, and git's exit status when git exited non-zero (the directory
    the commit runs in is not inside a work tree)."""
    result = _ask(["rev-parse", "--show-toplevel"], where, text=False,
                  timeout=_READ_SECONDS)
    if result is None:
        return None
    if result.returncode != 0:
        return _GitError(result.returncode, _first_stderr_line(result.stderr))
    return os.fsdecode(result.stdout or b"").strip()


def get_work_tree_file_content(path):
    """The content of a file read from the work tree, decoded as the content
    of a staged file is. A symbolic link is read as its text, which is what
    git commits. Returns the error when the file cannot be read: no scan read
    it, and each scan that needed it names it in a blocking message."""
    try:
        if os.path.islink(path):
            content = os.readlink(path).encode("utf-8", "surrogateescape")
        else:
            with open(path, "rb") as handle:
                content = handle.read()
    except (OSError, MemoryError) as error:
        return error
    return content.decode("utf-8", "surrogateescape")


def _work_tree_files(where, reads):
    """The files a commit reads from the work tree (`reads`, what `_reads`
    answered for it), as {path: its file}, each path relative to the top of
    the work tree. {} when the commit reads the index only, or names paths
    that write nothing; a path whose file is gone is a deletion, and is left
    out. None and git's exit status as `get_staged_files` answers them, for
    the question that failed."""
    everything, paths, _ = reads
    if everything:
        listed = get_unstaged_files(where)
    elif paths:
        listed = get_changed_files(paths, where)
    else:
        return {}
    if not isinstance(listed, list):
        return listed
    if not listed:
        return {}
    root = get_work_tree_root(where)
    if not isinstance(root, str):
        return root
    return {path: os.path.join(root, path) for path in listed
            if os.path.lexists(os.path.join(root, path))}


def _staged_content(filename, unreadable, where=None, work_tree=None):
    """The content of file `filename` as the commit reads it: from the index,
    as `git show` gives it; or, for a file the commit takes from the work
    tree (`work_tree` names its file), from that file. A readable file is
    read again by each scan that needs it. Only a file a read answered None,
    an exit status or an error for is asked once: it is kept in `unreadable`
    with that reason, and every scan after the first gets the reason without
    asking again: a read that gave nothing to scan blocks the commit either
    way, and asking again would cost the wait once more per scan."""
    if filename in unreadable:
        return unreadable[filename]
    if work_tree and filename in work_tree:
        content = get_work_tree_file_content(work_tree[filename])
    else:
        content = get_staged_file_content(filename, where)
    if not isinstance(content, str):
        unreadable[filename] = content
    return content


def check_security(staged_files, unreadable=None, where=None, work_tree=None):
    """
    Check for basic security violations in staged files.

    Args:
        staged_files: List of staged file paths

    Returns:
        List of error messages for any violations found
    """
    errors = []
    unreadable = {} if unreadable is None else unreadable
    work_tree = {} if work_tree is None else work_tree

    # 1. Check for .env files being committed
    for f in staged_files:
        if f.endswith('.env') or '/.env' in f or f.startswith('.env'):
            errors.append(
                f"SACROSANCT VIOLATION: Attempting to commit environment file: {f}. "
                "If this is a template, rename to env.example (no leading dot) "
                "to commit as a template file."
            )

    # 2. Check for sensitive data in logs
    risky_patterns = [
        r'console\.log\s*\(.*process\.env',
        r'print\s*\(.*os\.environ',
        r'console\.log\s*\(.*password',
        r'print\s*\(.*password',
        r'console\.log\s*\(.*secret',
        r'print\s*\(.*secret',
        r'console\.log\s*\(.*api[_-]?key',
        r'print\s*\(.*api[_-]?key',
        r'console\.log\s*\(.*token',
        r'print\s*\(.*token',
    ]

    code_extensions = ('.js', '.ts', '.jsx', '.tsx', '.py', '.mjs', '.cjs')

    for f in staged_files:
        if f.endswith(code_extensions):
            content = _staged_content(f, unreadable, where, work_tree)
            if not isinstance(content, str):
                errors.append(_could_not_read(f, content))
                continue
            for pattern in risky_patterns:
                if re.search(pattern, content, re.IGNORECASE):
                    errors.append(
                        f"SECURITY: Potential secret exposure in log in {f}: "
                        f"matches pattern '{pattern}'"
                    )

    return errors


def check_frontend_credentials(staged_files, unreadable=None, where=None,
                               work_tree=None):
    """
    SACROSANCT Rule 2: Check for credential exposure in frontend code.

    Frontend environment variables with credential suffixes should not be used
    as they expose credentials in client-side bundles.

    Args:
        staged_files: List of staged file paths

    Returns:
        List of error messages for any violations found
    """
    errors = []
    unreadable = {} if unreadable is None else unreadable
    work_tree = {} if work_tree is None else work_tree

    # Patterns indicating credential usage in frontend env vars
    credential_patterns = [
        r'VITE_[A-Z_]*(?:KEY|SECRET|TOKEN|PASSWORD|CREDENTIAL|AUTH)',
        r'REACT_APP_[A-Z_]*(?:KEY|SECRET|TOKEN|PASSWORD|CREDENTIAL|AUTH)',
        r'NEXT_PUBLIC_[A-Z_]*(?:KEY|SECRET|TOKEN|PASSWORD|CREDENTIAL|AUTH)',
        r'NUXT_PUBLIC_[A-Z_]*(?:KEY|SECRET|TOKEN|PASSWORD|CREDENTIAL|AUTH)',
        r'process\.env\.(VITE_|REACT_APP_|NEXT_PUBLIC_|NUXT_PUBLIC_)[A-Z_]*(?:KEY|SECRET|TOKEN)',
        r'import\.meta\.env\.(VITE_)[A-Z_]*(?:KEY|SECRET|TOKEN)',
    ]

    # Frontend file extensions
    frontend_extensions = {'.jsx', '.tsx', '.vue', '.svelte'}
    # Also check .js and .ts if they're in frontend directories
    frontend_dirs = {'src', 'components', 'pages', 'app', 'frontend', 'client', 'ui'}

    for f in staged_files:
        is_frontend_ext = any(f.endswith(ext) for ext in frontend_extensions)
        is_frontend_dir = any(
            f'/{d}/' in f or f.startswith(f'{d}/') for d in frontend_dirs
        )

        # Check frontend-specific files or JS/TS in frontend directories
        should_check = is_frontend_ext or (
            f.endswith(('.js', '.ts')) and is_frontend_dir
        )

        if should_check:
            content = _staged_content(f, unreadable, where, work_tree)
            if not isinstance(content, str):
                errors.append(_could_not_read(f, content))
                continue
            for pattern in credential_patterns:
                matches = re.findall(pattern, content, re.IGNORECASE)
                if matches:
                    errors.append(
                        f"SACROSANCT VIOLATION: Frontend credential exposure in {f}. "
                        f"Found: {matches[0]}. Credentials must NEVER be in frontend code. "
                        "Use backend proxy pattern instead."
                    )

    return errors


def check_direct_api_calls(staged_files, unreadable=None, where=None,
                           work_tree=None):
    """
    SACROSANCT Rule 2: Warn about potential direct API calls from frontend.

    Frontend code should call backend endpoints, not external APIs directly
    (which would require credentials in frontend).

    Args:
        staged_files: List of staged file paths

    Returns:
        List of warning messages (non-blocking)
    """
    warnings = []
    unreadable = {} if unreadable is None else unreadable
    work_tree = {} if work_tree is None else work_tree

    # Patterns suggesting direct external API calls
    direct_api_patterns = [
        (r'fetch\s*\(\s*[\'"`]https?://api\.', 'fetch to external API'),
        (r'axios\.[a-z]+\s*\(\s*[\'"`]https?://api\.', 'axios to external API'),
        (r'fetch\s*\(\s*[\'"`]https?://[^/]*\.stripe\.com', 'direct Stripe API call'),
        (r'fetch\s*\(\s*[\'"`]https?://[^/]*\.openai\.com', 'direct OpenAI API call'),
        (r'fetch\s*\(\s*[\'"`]https?://[^/]*\.anthropic\.com', 'direct Anthropic API call'),
        (r'fetch\s*\(\s*[\'"`]https?://[^/]*\.github\.com/(?!repos/[^/]+/[^/]+$)', 'direct GitHub API call'),
        (r'fetch\s*\(\s*[\'"`]https?://[^/]*\.googleapis\.com', 'direct Google API call'),
    ]

    # Frontend file extensions and directories
    frontend_extensions = {'.jsx', '.tsx', '.vue', '.svelte', '.js', '.ts'}
    frontend_dirs = {'src', 'components', 'pages', 'app', 'frontend', 'client', 'ui'}
    # Backend directories to exclude
    backend_dirs = {'server', 'api', 'backend', 'lib', 'services', 'handlers'}

    for f in staged_files:
        is_frontend_ext = any(f.endswith(ext) for ext in frontend_extensions)
        is_frontend_dir = any(
            f'/{d}/' in f or f.startswith(f'{d}/') for d in frontend_dirs
        )
        is_backend = any(
            f'/{d}/' in f or f.startswith(f'{d}/') for d in backend_dirs
        )

        # Only warn for frontend files, not backend
        if is_frontend_ext and is_frontend_dir and not is_backend:
            # Taken before the read: the read itself adds the file to the set.
            already_unreadable = f in unreadable
            content = _staged_content(f, unreadable, where, work_tree)
            if not isinstance(content, str):
                if already_unreadable:
                    # A warning-only scan, and no read at all if an earlier
                    # scan found git would give nothing for this file: the
                    # credential scan reads every file this one reads, and
                    # names it.
                    continue
                # This scan's own read gave nothing, by a timeout or an error
                # exit, after the scans before it read the file: nothing else
                # names it.
                warnings.append(
                    f"SACROSANCT WARNING: staged file {f} could not be read by the "
                    f"direct-API scan ({_git_gave_nothing(content)}); "
                    "that scan did not run")
                continue
            for pattern, description in direct_api_patterns:
                if re.search(pattern, content, re.IGNORECASE):
                    warnings.append(
                        f"SACROSANCT Warning: Potential {description} in {f}. "
                        "Verify backend proxy pattern is used."
                    )
                    break  # One warning per file

    return warnings


def check_env_file_in_gitignore(where=None):
    """
    Verify .env is ignored by git's full ignore chain (global excludes,
    per-repo excludes, parent-dir .gitignores, repo-root .gitignore).

    Delegates to `git check-ignore -q .env` rather than reading .gitignore
    directly, which closes ignore-chain false negatives (global excludes,
    .git/info/exclude, parent .gitignores) and `!.env` false positives.

    Fail-open posture on detection-mechanism errors: returns
    (False, "SACROSANCT WARNING: ..."). The WARNING substring routes to
    main()'s warnings list (non-blocking). The complementary staged-file
    check (check_security) independently blocks .env committed files, so
    a warning here is safe.

    Returns:
        Tuple of (is_protected, error_message or None)
    """
    result = _ask(["check-ignore", "-q", ".env"], where)
    if result is None:
        # run_git collapses TimeoutExpired and any OSError of the launch into None.
        # Both resolve to the same user-actionable remediation
        # ("make sure git is installed and functional"), so a single merged
        # WARNING covers both cases. See arch §8 (wording-merge decision).
        return False, (
            "SACROSANCT WARNING: 'git check-ignore' could not be invoked "
            "(timeout or git binary missing); cannot verify .env protection."
        )

    if result.returncode == 0:
        return True, None
    if result.returncode == 1:
        return False, (
            "SACROSANCT VIOLATION: .env is not ignored by git. "
            "Add '.env' to .gitignore (repo), ~/.config/git/ignore (global), "
            "or .git/info/exclude (per-repo private). "
            "If .env already appears in .gitignore, you may have tracked it "
            "previously; run 'git rm --cached .env' to untrack."
        )
    if result.returncode == 128:
        return False, (
            "SACROSANCT WARNING: 'git check-ignore' reports not in a git repo "
            "(exit 128); cannot verify .env protection."
        )
    return False, (
        f"SACROSANCT WARNING: 'git check-ignore' exited {result.returncode}; "
        "cannot verify .env protection."
    )


def check_hardcoded_secrets(staged_files, unreadable=None, where=None,
                           work_tree=None):
    """
    Check for hardcoded secrets and API keys in code.

    Args:
        staged_files: List of staged file paths

    Returns:
        List of error messages for any violations found
    """
    errors = []
    unreadable = {} if unreadable is None else unreadable
    work_tree = {} if work_tree is None else work_tree

    # Patterns that suggest hardcoded secrets
    secret_patterns = [
        # API keys with common prefixes
        (r'["\']sk-[a-zA-Z0-9]{20,}["\']', 'OpenAI API key'),
        (r'["\']sk_live_[a-zA-Z0-9]{20,}["\']', 'Stripe live key'),
        (r'["\']sk_test_[a-zA-Z0-9]{20,}["\']', 'Stripe test key'),
        (r'["\']ghp_[a-zA-Z0-9]{36,}["\']', 'GitHub personal access token'),
        (r'["\']gho_[a-zA-Z0-9]{36,}["\']', 'GitHub OAuth token'),
        (r'["\']xox[baprs]-[a-zA-Z0-9-]{10,}["\']', 'Slack token'),
        # Anthropic API keys (start with sk-ant-api)
        (r'["\']sk-ant-api[a-zA-Z0-9_-]{20,}["\']', 'Anthropic API key'),
        # Google API keys (start with AIza)
        (r'["\']AIza[a-zA-Z0-9_-]{30,}["\']', 'Google API key'),
        # Twilio Account SID (starts with AC followed by 32 hex chars)
        (r'["\']AC[a-f0-9]{32}["\']', 'Twilio Account SID'),
        # AWS access key IDs (always start with AKIA for long-term keys)
        (r'["\']AKIA[0-9A-Z]{16}["\']', 'AWS access key ID'),
        # Private key headers (PEM format)
        (r'-----BEGIN\s+(?:RSA\s+|EC\s+|DSA\s+|OPENSSH\s+)?PRIVATE\s+KEY-----', 'Private key'),
        # JWT tokens (three base64url segments separated by dots)
        (r'["\']eyJ[a-zA-Z0-9_-]{10,}\.eyJ[a-zA-Z0-9_-]{10,}\.[a-zA-Z0-9_-]{10,}["\']', 'JWT token'),
        # Google Cloud service account key (JSON key file marker)
        (r'"type"\s*:\s*"service_account"', 'Google Cloud service account key'),
        # Azure connection strings.
        # THE SQL PATTERN IS SPLIT ACROSS LINES ON PURPOSE: this hook scans the
        # source of every staged Python file, including its own, and a single
        # literal here matches the pattern it defines -- which made the hook
        # deny every commit that touched it. Adjacent literals join at compile
        # time, so the compiled pattern is byte-identical; the LINE BREAKS are
        # what stop `.*` from spanning the fragments in the source text. Do not
        # rejoin them onto one line.
        (r'DefaultEndpointsProtocol=https?;AccountName=[^;]+;AccountKey=[^;]+', 'Azure Storage connection string'),
        (r'Server=tcp:'
         r'[^;]+;'
         r'.*Pas'
         r'sword='
         r'[^;]+', 'Azure SQL connection string'),
        # Generic patterns
        (r'api[_-]?key\s*[=:]\s*["\'][a-zA-Z0-9]{20,}["\']', 'API key assignment'),
        (r'secret[_-]?key\s*[=:]\s*["\'][a-zA-Z0-9]{20,}["\']', 'Secret key assignment'),
        (r'password\s*[=:]\s*["\'][^"\']{8,}["\']', 'Hardcoded password'),
    ]

    code_extensions = ('.js', '.ts', '.jsx', '.tsx', '.py', '.java', '.go', '.rs', '.rb')

    for f in staged_files:
        if f.endswith(code_extensions):
            content = _staged_content(f, unreadable, where, work_tree)
            if not isinstance(content, str):
                errors.append(_could_not_read(f, content))
                continue
            for pattern, description in secret_patterns:
                matches = re.findall(pattern, content, re.IGNORECASE)
                if matches:
                    # Truncate the match for display
                    match_preview = matches[0][:30] + '...' if len(matches[0]) > 30 else matches[0]
                    errors.append(
                        f"SACROSANCT VIOLATION: Potential {description} in {f}: {match_preview}"
                    )

    return errors


def _block(security_errors, incomplete_closer):
    """Print a block of lines and stop the command. A line that does not
    begin like an incomplete check is a violation. A block with none is an
    incomplete check and is not headed as a violation: nothing was read, so
    nothing was found, and it closes with the closer of its case."""
    violation = any(not err.startswith(_INCOMPLETE_HEAD) for err in security_errors)
    print("Error: PACT Security Violation" if violation
          else "Error: PACT commit check failed", file=sys.stderr)
    print("=" * 40, file=sys.stderr)
    for err in security_errors:
        print(f"* {err}", file=sys.stderr)
    print("=" * 40, file=sys.stderr)
    print("Please fix the issues above before committing.", file=sys.stderr)
    print("See SACROSANCT rules in CLAUDE.md for guidance." if violation
          else incomplete_closer, file=sys.stderr)
    sys.exit(2)  # Block the tool execution


def main():
    try:
        # Read input from stdin
        input_data = json.load(sys.stdin)
        tool_input = input_data.get("tool_input", {})
        command = tool_input.get("command", "")

        # Where each commit of the command runs, and what it reads. A command
        # the reader cannot read as written, or that makes it fail, is taken
        # as its text reads: it is never left to git unscanned.
        try:
            invocations = _commits_in(command, selection=True)
        except Exception:  # noqa: BLE001 — whatever kept the reader from answering
            invocations = _raw_fallback(command)

        if not invocations:
            print(_SUPPRESS_OUTPUT)
            sys.exit(0)  # Not a commit command, allow it

        # A commit the command does not place: no repository is known to ask
        # of, so nothing is scanned, and the commit is not left to git either.
        for lead, detail, _ in invocations:
            if lead is None:
                _block([_unreadable_command(detail)], _COMMAND_CLOSER)

        # Collect the errors and warnings of every commit invocation
        security_errors = []
        warnings = []
        staged_anywhere = False
        for lead, variables, reads in invocations:
            where = (lead, variables)
            everything, paths, include = reads
            # A commit naming paths, without `--include`, writes those paths
            # and nothing staged beside them: the staged list is neither asked
            # for nor scanned.
            only_paths = bool(paths) and not include and not everything
            staged_files = [] if only_paths else get_staged_files(where)
            work_tree = _work_tree_files(where, reads)

            # None is not a list: git did not answer, so no file can be
            # scanned. Nothing else is asked of git here.
            if staged_files is None:
                _block([_list_unreadable()], _LIST_CLOSER)
            if work_tree is None:
                _block([_list_unreadable(which=_WORK_TREE_LIST)], _WORK_TREE_CLOSER)
            # An int is git's non-zero exit: no list arrived then either.
            if isinstance(staged_files, int):
                _block([_list_unreadable(staged_files)], _LIST_CLOSER)
            if isinstance(work_tree, int):
                _block([_list_unreadable(work_tree, _WORK_TREE_LIST)], _WORK_TREE_CLOSER)

            # A file the commit takes from the work tree is read there, where
            # it is what gets committed; the staged copy is not read too.
            files = staged_files if not work_tree else [
                *staged_files, *(path for path in work_tree if path not in staged_files)]

            # If git's answer was an empty list for both, the commit reads no
            # file there.
            if not files:
                continue

            staged_anywhere = True
            unreadable = {}  # files git, or the work tree, gave nothing to scan for, and why

            # --- SACROSANCT Security Checks ---

            # Basic security check (env files, logging secrets)
            security_errors.extend(check_security(files, unreadable, where, work_tree))

            # SACROSANCT Rule 1: Check for hardcoded secrets
            security_errors.extend(
                check_hardcoded_secrets(files, unreadable, where, work_tree))

            # SACROSANCT Rule 2: Frontend credential exposure
            security_errors.extend(
                check_frontend_credentials(files, unreadable, where, work_tree))

            # SACROSANCT Rule 2: Direct API call warnings (non-blocking)
            warnings.extend(check_direct_api_calls(files, unreadable, where, work_tree))

            # Check .gitignore protection for .env files
            env_protected, env_error = check_env_file_in_gitignore(where)
            if env_error:
                if "VIOLATION" in env_error:
                    security_errors.append(env_error)
                else:
                    warnings.append(env_error)

        # If git's answer was an empty list for every commit, no file is
        # staged: let git handle the error
        if not staged_anywhere:
            print(_SUPPRESS_OUTPUT)
            sys.exit(0)

        # Two commits on one line can ask the same question twice: a warning
        # is reported once, as an error is.
        warnings = list(dict.fromkeys(warnings))

        # --- Output Warnings (non-blocking) ---
        if warnings:
            print("PACT Security Warnings:", file=sys.stderr)
            print("-" * 30, file=sys.stderr)
            for w in warnings:
                print(f"  * {w}", file=sys.stderr)
            print("-" * 30, file=sys.stderr)
            print("Review these warnings before deployment.", file=sys.stderr)
            print("", file=sys.stderr)

        # Several scans read one file, and each names it when git did not
        # answer: it is reported once.
        security_errors = list(dict.fromkeys(security_errors))

        # --- Block on Security Errors ---
        if security_errors:
            _block(security_errors, _UNREADABLE_CLOSER)

        print(_SUPPRESS_OUTPUT)
        sys.exit(0)  # Allow the commit

    except Exception as e:
        # If something goes wrong in the hook, log it but don't block
        print(f"Hook Error (git_commit_check): {e}", file=sys.stderr)
        print(hook_error_json("git_commit_check", e))
        sys.exit(0)


if __name__ == "__main__":
    main()
