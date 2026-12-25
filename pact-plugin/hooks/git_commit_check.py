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
any options before it, after `cd` words, wrappers and variable assignments;
and any other command the rule `git`, whitespace, `commit` inside it takes
for one, `echo` and `printf` aside. Each commit is scanned in the repository
it runs in (`_commits_in`).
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
    and with its own environment."""
    lead, variables = where or ((), {})
    if variables:
        options["env"] = {**os.environ, **variables}
    return run_git([*lead, *question], **options)


# Words that run the command written after them, with options and variable
# assignments of their own in between.
_WRAPPERS = frozenset({"sudo", "doas", "env", "nohup", "time", "exec", "command",
                       "nice", "ionice"})
# Shell words that open or continue a compound command; the command follows.
_KEYWORDS = frozenset({"if", "then", "elif", "else", "while", "until", "do", "!"})
# Git's global options whose value is the next word (its own usage line).
_OPTION_WITH_VALUE = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace",
                                "--config-env"})
# What `cd` accepts before its directory.
_CD_OPTIONS = frozenset({"-L", "-P", "-e", "--", "-@"})
# The commands whose words are read here.
_COMMANDS_READ = frozenset({"git", "cd", "pushd", "popd", "echo", "printf"})
# A variable assignment: NAME=value, as a word before the command.
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
# The rule that found commits before options and directories were read.
_LEGACY_COMMIT = re.compile(r"\bgit\s+commit\b")


def _shell_tokens(command):
    """A shell command as tokens. A word is ("word", text, single, bare): its
    quotes are removed; `single` says a part of it stood in single quotes,
    where the shell expands nothing; `bare` says it began unquoted, where the
    shell expands a leading `~`. A separator, a bracket, a backtick or a
    redirection is ("op", text): the file a redirection names stands alone
    between two operators, so it is never an argument. Raises ValueError
    when a quote is left open or a backslash ends the command: the shell
    does not run it as written."""
    tokens = []
    word = []
    single = bare = started = False
    quote = ""

    def flush():
        nonlocal word, single, bare, started
        if started:
            tokens.append(("word", "".join(word), single, bare))
        word, single, bare, started = [], False, False, False

    def add(char):
        nonlocal started, bare
        bare = bare or not started
        started = True
        word.append(char)

    def emit(operator):
        flush()
        tokens.append(("op", operator))

    position = 0
    while position < len(command):
        char = command[position]
        if quote == "'":
            if char == "'":
                quote = ""
            else:
                word.append(char)
        elif quote == '"':
            if char == '"':
                quote = ""
            elif char == "\\" and command[position + 1:position + 2] in '$`"\\':
                position += 1
                word.append(command[position])
            elif char == "\\" and command[position + 1:position + 2] == "\n":
                position += 1
            else:
                word.append(char)
        elif char in "'\"":
            quote = char
            single = single or char == "'"
            started = True
        elif char == "\\":
            if position + 1 == len(command):
                raise ValueError("a backslash ends the command")
            position += 1
            if command[position] != "\n":
                add(command[position])
        elif char in " \t\r":
            flush()
        elif command.startswith(("&&", "||"), position):
            emit(command[position:position + 2])
            position += 1
        elif char in "<>":
            # A redirection: a file descriptor written before it is dropped,
            # and the operator ends the command's words.
            if started and "".join(word).isdigit():
                word, started, bare, single = [], False, False, False
            else:
                flush()
            end = position
            while command[end:end + 1] in ("<", ">"):
                end += 1
            if command[end:end + 1] == "&":
                end += 1
            tokens.append(("op", command[position:end]))
            position = end - 1
        elif char in ";|&(){}\n`":
            emit(char)
        else:
            add(char)
        position += 1
    if quote:
        raise ValueError("a quote is left open")
    flush()
    return tokens


def _expanded(word, single, bare):
    """A word as the shell hands it to git: the variables expanded, and a
    leading `~` when the word began unquoted. A part in single quotes gets
    neither, as the shell leaves it. What stays unexpanded, a variable that
    is not set or a `~` with no home directory behind it, is returned as it
    stands: git refuses it, and the refusal blocks the commit."""
    if single:
        return word
    word = os.path.expandvars(word)
    if bare and word.startswith("~"):
        word = os.path.expanduser(word)
    return word


def _read_simple(tokens, directories, found):
    """One command between two separators. A `cd`, a `pushd` or a `popd` adds
    where it goes to `directories`. A `git` whose subcommand is `commit` adds
    to `found` the lead of its questions and the variables set before it. Any
    other command that `_LEGACY_COMMIT` takes for a commit, `echo` and
    `printf` aside, adds one entry that asks in the hook's own directory."""
    words = [token for token in tokens if token[0] == "word"]
    position = 0
    variables = {}

    def is_assignment(index):
        word = words[index]
        return word[3] and _ASSIGNMENT.match(word[1]) is not None

    def assigned():
        name, _, value = words[position][1].partition("=")
        variables[name] = _expanded(value, words[position][2], True)

    while position < len(words) and is_assignment(position):
        assigned()
        position += 1
    wrapped = False
    while position < len(words):
        name = os.path.basename(words[position][1])
        if name in _KEYWORDS:
            position += 1
        elif name in _WRAPPERS:
            # The wrapper's options; an assignment among them is a variable
            # the command runs with.
            wrapped = True
            position += 1
            while position < len(words) and (
                    words[position][1].startswith("-") or is_assignment(position)):
                if is_assignment(position):
                    assigned()
                position += 1
        else:
            break
    if position == len(words):
        return
    if wrapped and os.path.basename(words[position][1]) not in _COMMANDS_READ:
        # An option of the wrapper took a value (`sudo -u user`): the command
        # is the first `git` written after it.
        position = next((index for index in range(position, len(words))
                         if os.path.basename(words[index][1]) == "git"), position)
    word = words[position][1]
    name = os.path.basename(word)
    rest = words[position + 1:]
    if name == "git":
        lead = []
        index = 0
        while index < len(rest) and rest[index][1].startswith("-"):
            lead.append(_expanded(*rest[index][1:4]))
            if rest[index][1] in _OPTION_WITH_VALUE and index + 1 < len(rest):
                index += 1
                lead.append(_expanded(*rest[index][1:4]))
            index += 1
        if index < len(rest) and rest[index][1] == "commit":
            found.append(([part for directory in directories for part in ("-C", directory)]
                          + lead, variables))
            return
    elif name in ("cd", "pushd", "popd"):
        # The directory written after them, `~` for a `cd` alone. A `popd`,
        # a `pushd` without one, and a `cd -` go to the shell's own directory
        # stack or memory, which the command does not show: "-" stands for
        # that, and git refuses it.
        arguments = [token for token in rest if token[1] not in _CD_OPTIONS]
        if name == "popd" or (name == "pushd" and not arguments):
            directories.append("-")
        elif len(arguments) == 1:
            directories.append(_expanded(*arguments[0][1:4]))
        elif not arguments:
            directories.append(_expanded("~", False, True))
    if name not in ("echo", "printf") and _LEGACY_COMMIT.search(
            " ".join(token[1] for token in words[position:])):
        found.append(([], variables))


def _commits_in(command):
    """What each commit invocation of `command` says about the repository it
    runs in: a list of (lead, variables), in order, one per invocation; the
    lead is the list of words put before each question the check asks.

    A `git` command word is found after variable assignments, after a wrapper
    that runs the command written after it (whose assignments are the
    command's variables too), and after the words that open a compound
    command. The options that follow it, a value skipped for the six global
    options that take one, end at the subcommand; `commit` there is a
    commit. Its lead is the chain of directories the `cd`, `pushd` and `popd`
    words before it name, each as `-C`, then its own option words, so every
    question is asked of the repository, the index and the work tree the
    commit will use. A `cd` inside a bracket or a backtick pair ends with
    it, and the variables set before `git` are set for its questions. A
    plain `git commit` has an empty lead: its questions are asked in the
    hook's own directory, as before.

    Any other command that `_LEGACY_COMMIT` takes for a commit still does,
    `echo` and `printf` aside: they only print their words. Raises ValueError
    when the command cannot be read as written."""
    tokens = _shell_tokens(command)
    scopes = [([], "shell")]  # (the `cd` directories, what opened it), innermost last
    found = []
    start = 0
    for index in range(len(tokens) + 1):
        token = tokens[index] if index < len(tokens) else ("op", ";")
        if token[0] != "op":
            continue
        _read_simple(tokens[start:index], scopes[-1][0], found)
        start = index + 1
        opened = scopes[-1][1]
        if token[1] == "(" or (token[1] == "`" and opened != "backtick"):
            scopes.append((list(scopes[-1][0]),
                           "bracket" if token[1] == "(" else "backtick"))
        elif (token[1] == ")" and opened == "bracket"
              or token[1] == "`" and opened == "backtick"):
            scopes.pop()
    return found


def get_staged_files(where=None):
    """Returns the list of staged files, EXCLUDING deletions; [] when git's
    answer is empty (nothing is staged); None when git did not answer (a
    timeout or a launch failure); and git's exit status when git exited
    non-zero. For this command a non-zero exit is always an error (not a
    repository, a bad revision, a corrupt index, a directory `-C` cannot
    change into), so no list arrived then either. None and the exit status
    are not an empty list: nothing can be
    scanned, and an empty list in their place would read as "nothing is
    staged". The status is a `_GitError`, which also carries git's first
    stderr line, the reason git refused. `where` names the repository the
    commit runs in (`_ask`).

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
    changes: unstage the file. The file itself cannot be scanned here."""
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


def _list_unreadable(exit_status=None):
    """The blocking message for a staged-file list that did not arrive, so
    no file was scanned: git did not answer or could not be started, or
    exited non-zero and `exit_status` is its code, a `_GitError` that
    carries git's first stderr line, named after the code when git wrote
    one."""
    if exit_status is None:
        reason = f"git did not answer within {_READ_SECONDS} s or could not be started"
    else:
        detail = getattr(exit_status, "detail", "")
        reason = f"git exited {exit_status}" + (f": {detail}" if detail else "")
    return (
        f"{_INCOMPLETE_HEAD}the staged file list could not be read "
        f"({reason}); no file was scanned"
    )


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


def _staged_content(filename, unreadable, where=None):
    """The content of staged file `filename` as `git show` gives it. A readable
    file is read again by each scan that needs it. Only a file
    `get_staged_file_content` answered None or an exit status for is asked
    once: it is kept in `unreadable` with that reason, and every scan after
    the first gets the reason without asking git again: a read that gave
    nothing to scan blocks the commit either way, and asking again would
    cost the wait once more per scan."""
    if filename in unreadable:
        return unreadable[filename]
    content = get_staged_file_content(filename, where)
    if not isinstance(content, str):
        unreadable[filename] = content
    return content


def check_security(staged_files, unreadable=None, where=None):
    """
    Check for basic security violations in staged files.

    Args:
        staged_files: List of staged file paths

    Returns:
        List of error messages for any violations found
    """
    errors = []
    unreadable = {} if unreadable is None else unreadable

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
            content = _staged_content(f, unreadable, where)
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


def check_frontend_credentials(staged_files, unreadable=None, where=None):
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
            content = _staged_content(f, unreadable, where)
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


def check_direct_api_calls(staged_files, unreadable=None, where=None):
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
            content = _staged_content(f, unreadable, where)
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


def check_hardcoded_secrets(staged_files, unreadable=None, where=None):
    """
    Check for hardcoded secrets and API keys in code.

    Args:
        staged_files: List of staged file paths

    Returns:
        List of error messages for any violations found
    """
    errors = []
    unreadable = {} if unreadable is None else unreadable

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
            content = _staged_content(f, unreadable, where)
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

        # Where each commit of the command runs. A command that cannot be
        # read as written gets the older rule, and the hook's own directory.
        try:
            invocations = _commits_in(command)
        except ValueError:
            invocations = [([], {})] if _LEGACY_COMMIT.search(command) else []

        if not invocations:
            print(_SUPPRESS_OUTPUT)
            sys.exit(0)  # Not a commit command, allow it

        # Collect the errors and warnings of every commit invocation
        security_errors = []
        warnings = []
        staged_anywhere = False
        for where in invocations:
            staged_files = get_staged_files(where)

            # None is not a list: git did not answer, so no file can be
            # scanned. Nothing else is asked of git here.
            if staged_files is None:
                _block([_list_unreadable()], _LIST_CLOSER)
            # An int is git's non-zero exit: no list arrived then either.
            if isinstance(staged_files, int):
                _block([_list_unreadable(staged_files)], _LIST_CLOSER)

            # If git's answer is an empty list, no file is staged there.
            if not staged_files:
                continue

            staged_anywhere = True
            unreadable = {}  # staged files git gave nothing to scan for, and why

            # --- SACROSANCT Security Checks ---

            # Basic security check (env files, logging secrets)
            security_errors.extend(check_security(staged_files, unreadable, where))

            # SACROSANCT Rule 1: Check for hardcoded secrets
            security_errors.extend(
                check_hardcoded_secrets(staged_files, unreadable, where))

            # SACROSANCT Rule 2: Frontend credential exposure
            security_errors.extend(
                check_frontend_credentials(staged_files, unreadable, where))

            # SACROSANCT Rule 2: Direct API call warnings (non-blocking)
            warnings.extend(check_direct_api_calls(staged_files, unreadable, where))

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
