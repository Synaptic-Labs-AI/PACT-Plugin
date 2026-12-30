"""
Location: pact-plugin/hooks/shared/git_helpers.py
Summary: Narrow subprocess wrapper for git CLI calls from PACT hooks.
Used by: shared/project_scope.py, whose four readers name a
         `skip_after_timeout` family (`rev-parse` for three of them,
         `worktree-list` for the worktree listing) because their callers
         answer "unknown" on None (one of the four answers False, and its
         caller turns that into could-not-run); the questions git_commit_check
         asks through `_ask`: the staged-file list, each staged file, the
         `.env` check, and the files and the top of the work tree that a
         commit with `-a` or with paths reads; and shared/wrap_up_record.py.
         None of the others passes it.

Encapsulates try/except + subprocess boilerplate, and keeps the note of a
directory that timed out for the callers that ask for it. Callers own:
- success-path processing (list/string/tuple conversion)
- fail-open default (what to return when run_git returns None)
- return-type shape

Fail-open contract: run_git returns None on TimeoutExpired and on any OSError
of the launch (a missing binary, one that cannot be started), and on a
question its note covers for a caller that named a `skip_after_timeout`
family. All other exceptions propagate — this is NARROWER than
gh_helpers.run_gh's `except Exception` catch-all. See arch §8 "two-wrapper
rationale" for why the git and gh wrappers have deliberately different
exception postures.
"""

from __future__ import annotations

import contextvars
import errno
import json
import os
import re
import stat
import subprocess
import sys
from contextlib import contextmanager
from typing import Any, Callable, Iterator, Mapping, Optional, Sequence, TypeVar

_Answer = TypeVar("_Answer")

# ONE PASS'S GIT RESULTS: the CompletedProcess, or the exception, each git
# read gave, keyed by the exact question (`_question`): the resolved directory
# git runs in (the `-C` targets applied to the cwd), the rest of the argv, the
# output mode and the environment variables git reads (every GIT_* and LC_*
# one and `_GIT_READS_FROM_ENV`). Set only by `git_results_pass` (which
# `memory_api.detection_pass` enters), so readers that parse the same answer
# differently share one git command and outside a pass every call runs git,
# except a question `_UNANSWERED` skips in a hook process.
# A ContextVar, so concurrent passes never share one.
PASS_GIT_RESULTS: "contextvars.ContextVar[Optional[dict]]" = contextvars.ContextVar(
    "PASS_GIT_RESULTS", default=None
)


# The environment variables, beside every GIT_* and LC_* one, that can change
# what git answers: which git runs, where its global and system config live,
# and its message language. A change to any other variable (a library setting
# its own, mid-command) is not a different git question.
_GIT_READS_FROM_ENV = frozenset({"PATH", "HOME", "XDG_CONFIG_HOME", "PREFIX", "LANG", "LANGUAGE"})


@contextmanager
def git_results_pass() -> Iterator[None]:
    """One pass of `PASS_GIT_RESULTS`: starts empty and ends with the block.
    A pass opened inside another joins it: it sets and resets nothing."""
    if PASS_GIT_RESULTS.get() is not None:
        yield
        return
    token = PASS_GIT_RESULTS.set({})
    try:
        yield
    finally:
        PASS_GIT_RESULTS.reset(token)


def _directory_and_rest(
    argv: Sequence[str],
    cwd: "Optional[str | os.PathLike[str]]",
) -> "Optional[tuple[str, list[str]]]":
    """The resolved directory git command `argv` runs in (`cwd`, this
    process's directory when None, with each leading `-C` applied) and the
    arguments after those `-C`s, or None when the directory will not resolve."""
    rest = list(map(str, argv[1:]))
    try:
        where = os.getcwd() if cwd is None else os.fspath(cwd)
        while len(rest) >= 2 and rest[0] == "-C":
            where = os.path.join(where, rest[1])
            rest = rest[2:]
        where = os.path.realpath(where)
    except (OSError, ValueError):
        return None
    return where, rest


def _question(
    argv: Sequence[str],
    text: bool,
    env: Optional[Mapping[str, str]],
    cwd: "Optional[str | os.PathLike[str]]",
) -> Optional[tuple]:
    """The memo key of git command `argv` run in `cwd` (this process's
    directory when None), or None when its directory will not resolve (then
    it is asked, never shared)."""
    placed = _directory_and_rest(argv, cwd)
    if placed is None:
        return None
    where, rest = placed
    environment = os.environ if env is None else env
    relevant = tuple(sorted(
        (name, value) for name, value in environment.items()
        if name.startswith(("GIT_", "LC_")) or name in _GIT_READS_FROM_ENV
    ))
    return where, tuple(rest), bool(text), relevant


# `answered_once`'s mark for a question whose first run failed to start git.
_START_FAILED_ONCE = object()


def answered_once(
    argv: Sequence[str],
    run: Callable[[], _Answer],
    *,
    text: bool,
    env: Optional[Mapping[str, str]],
    cwd: "Optional[str | os.PathLike[str]]" = None,
) -> _Answer:
    """`run()`, the caller's own call of git command `argv`, made once per
    `git_results_pass` for each question (`_question`): a later caller asking
    the same question gets the same CompletedProcess, or the same exception
    raised again. A timeout is never kept here: it measures how long that
    caller waited, not what git answers, so the next asker that reaches this
    function, who may wait longer, runs git again. A failure to start git
    (`run()` raising) is kept only the second time: the next asker after the
    first retries once. git's own refusal (a completed run with a nonzero
    exit) is an answer and is kept.

    `text`, `env` and `cwd` must be the ones `run` passes; a `run` that
    sets no `cwd=` runs in this process's directory and passes none here.
    Outside a pass, `run()` is called every time this function is reached;
    `run_git` answers a question its note covers before coming here, for a
    caller that named a `skip_after_timeout` family. Only a READ may
    come through here: a command that changes the repository must run each
    time it is asked."""
    memo = PASS_GIT_RESULTS.get()
    if memo is None:
        return run()
    key = _question(argv, text, env, cwd)
    if key is None:
        return run()
    entry = memo.get(key)
    if entry is None or entry[0] is _START_FAILED_ONCE:
        try:
            memo[key] = (run(), None)
        except subprocess.TimeoutExpired:
            raise
        except Exception as exc:
            # A failure to start git (EAGAIN, a missing binary) is not git's
            # answer: the first is not kept, so the next asker runs git once
            # more, and a second is kept for every later reader.
            if entry is None:
                memo[key] = (_START_FAILED_ONCE, None)
                raise
            memo[key] = (None, (exc, exc.__traceback__))
    result, failure = memo[key]
    if failure is not None:
        # Each raise starts from the traceback git's failure had, so the
        # stored exception does not gather one more frame per asker.
        exc, traceback = failure
        raise exc.with_traceback(traceback)
    return result


def _hook_process() -> bool:
    """Whether this process is one of the plugin's hooks: its main script
    sits in the `hooks` directory that holds this file's folder and is a
    script that directory's `hooks.json` registers, which is where and how
    every hook runs (`python3 <plugin>/hooks/<name>.py`). A script the
    directory holds without registering is not a hook process. False when
    the main script has no file, when this module has none, when the two
    directories cannot be compared, and when `hooks.json` cannot be read or
    parsed: the record then stays off, as it did before it existed."""
    script = getattr(sys.modules.get("__main__"), "__file__", None)
    try:
        helper = __file__
    except NameError:
        # A module built by hand has no file of its own.
        return False
    if not script or not helper:
        return False
    hooks_dir = os.path.dirname(os.path.dirname(helper))
    try:
        if not os.path.samefile(os.path.dirname(script), hooks_dir):
            return False
    except OSError:
        return False
    registered = _registered_hooks(hooks_dir)
    return registered is not None and os.path.basename(script) in registered


def _asking_directory(args: Sequence[str]) -> "Optional[str]":
    """The directory a family call is asked in, when that is one directory:
    this process's when `args` holds no `-C`, or the one named by a single
    leading, separated `-C <dir>`. Any other `-C` answers None: one attached
    to its directory (`-C<dir>`), one placed after another argument, a second
    one, or one given no directory. So do git's own `--git-dir` and
    `--work-tree` options, separated or attached (`--git-dir=<path>`,
    `--work-tree=<path>`): such a command names its repository, or its work
    tree, itself and asks about no directory. The options are git's own only
    before the subcommand. Beside one, git refuses them and runs nothing
    (`git worktree list --git-dir=<path>` exits 129 with `error: unknown
    option`); this rule answers None for that placement as well, so such a
    command is never answered from the note, whichever way git treats it
    later. After `rev-parse`, `--git-dir` is that command's flag, which asks
    which repository the directory is in, so `rev-parse --git-dir` stays
    keyed. A call answered None here is keyed nowhere, so the note neither
    answers it nor records its timeout: it is launched every time."""
    for arg in args[2:] if list(args[:1]) == ["-C"] else args:
        text = str(arg)
        if text == "rev-parse":
            break
        if text in ("--git-dir", "--work-tree") or text.startswith(
                ("--git-dir=", "--work-tree=")):
            return None
    switches = [str(arg) for arg in args if str(arg).startswith("-C")]
    if len(switches) > 1 or (switches and (str(args[0]) != "-C" or len(args) < 2)):
        return None
    placed = _directory_and_rest(["git", *args], None)
    return None if placed is None else placed[0]


# How `hooks.json` starts every hook, by the launch shape the plugin pins.
_HOOK_SCRIPT = re.compile(r'python3 "\$\{CLAUDE_PLUGIN_ROOT\}/hooks/([\w.-]+)\.py"')
# What the `hooks.json` of each hooks directory registers, read once per
# directory for the life of the process: {hooks directory: the file names it
# starts a hook with}, None for a file that could not be read or parsed.
_REGISTERED_HOOKS: "dict[str, Optional[frozenset[str]]]" = {}


def _registered_hooks(hooks_dir: str) -> "Optional[frozenset[str]]":
    """The file names `hooks.json` in `hooks_dir` starts a hook with, from
    every command of every event and matcher, or None when the file cannot
    be read, parsed or walked. A frame nested too deeply is one that could
    not be, and is read the same way as a torn one: the walk of a file that
    parses can raise the RecursionError that reading it did not."""
    if hooks_dir not in _REGISTERED_HOOKS:
        try:
            with open(os.path.join(hooks_dir, "hooks.json"), encoding="utf-8") as source:
                registered = json.load(source)
            names = frozenset(
                f"{match[1]}.py"
                for match in (_HOOK_SCRIPT.fullmatch(command)
                              for command in _hook_commands(registered))
                if match
            )
        except (OSError, ValueError, RecursionError):
            names = None
        _REGISTERED_HOOKS[hooks_dir] = names
    return _REGISTERED_HOOKS[hooks_dir]


def _hook_commands(node: Any) -> Iterator[str]:
    """The `command` of every command-type hook in a parsed `hooks.json`,
    whatever events and matchers hold them."""
    if isinstance(node, dict):
        if node.get("type") == "command" and isinstance(node.get("command"), str):
            yield node["command"]
        for value in node.values():
            yield from _hook_commands(value)
    elif isinstance(node, list):
        for item in node:
            yield from _hook_commands(item)


# The questions this hook process waited on git in without an answer,
# outside a pass: {(resolved asking directory, question family): seconds
# waited}. Only the timeout of a call that names a family in
# `skip_after_timeout` writes an entry, and only a later call in that
# directory, in a hook process and while no pass is open, is answered from
# it: a call of the same family (see `run_git`).
_UNANSWERED: "dict[tuple[str, str], float]" = {}

# The question families `skip_after_timeout` takes. "" is not one of them: it
# leaves the note off.
_SKIP_FAMILIES = frozenset({"rev-parse", "worktree-list"})


def run_git(
    args: Sequence[str],
    timeout: int = 5,
    text: bool = True,
    env: Optional[Mapping[str, str]] = None,
    *,
    once_per_pass: bool = False,
    skip_after_timeout: str = "",
) -> Optional[subprocess.CompletedProcess]:
    """
    Invoke `git <args...>` with capture_output and a 5-second default timeout.

    Returns the CompletedProcess on any invocation that reaches git (including
    non-zero exits that the caller needs to triage on `returncode`). Returns
    None on TimeoutExpired and on any OSError of the launch, a missing binary
    or one that cannot be started (fail-open), and for a skipped question: a
    call with a `skip_after_timeout` family that an earlier wait of the same
    family in its directory already answers (see below).

    `text=True` by default so stdout/stderr are str, not bytes. Callers that
    need raw bytes (e.g., binary git output) pass `text=False`.

    Args:
        args: git subcommand + flags (without leading "git"). Example:
              ["diff", "--name-only", "--cached"] or ["check-ignore", "-q", ".env"].
        timeout: seconds before subprocess.TimeoutExpired is raised. Default 5s,
                 matching gh_helpers.run_gh / check_pr_state convention.
        text: decode stdout/stderr as UTF-8 if True (default); return bytes if False.
        env: the git process's ENTIRE environment. None (default) inherits this
             process's environment, which is subprocess's own default.
        once_per_pass: a READ that `answered_once` asks once per
             `git_results_pass`; leave False for anything that changes the
             repository.
        skip_after_timeout: the question family of a READ that answers
             "unknown" on None, or whose callers do, asked in a hook process
             ("rev-parse", "worktree-list"). "" leaves the note off. Any
             other value raises ValueError before git is asked, so a family
             misspelt at a call site is loud there and not a family no note
             answers. Lets a later call of the same family in the same
             directory be answered from the note, and lets this call's own
             timeout be written there. Leave "" for a reader that treats None
             as anything else.

    Outside a pass in a hook process, a call with a `skip_after_timeout`
    family asked in a directory where an earlier call of the same family
    already ran out of a wait at least as long as `timeout` is not launched:
    None is returned at once, the value a timeout gives. The note answers
    only its own family: a rev-parse wait answers no worktree listing, and a
    listing's wait answers no rev-parse question. A listing can stall alone,
    on a linked worktree that does not respond, while rev-parse in the same
    checkout answers, so its wait must not silence the rev-parse questions
    that recover the root. A call with no family is never answered from the
    note and never writes it. A command with git's own `--git-dir` or
    `--work-tree` option, before the subcommand or attached as
    `--git-dir=<path>`, names its repository, or its work tree, and is never
    skipped; `rev-parse --git-dir` is that command's flag and is asked about
    the directory like any other question.
    The directory is the working directory, or the one named by a single
    leading, separated `-C <dir>`: any other `-C` (attached to its directory,
    after another argument, or a second one) has no key, so the call is
    launched every time and writes nothing. The note does not key on the
    environment, as the pass memo does (`_question`): every reader that names a
    family passes `git_env_without_location()`, built from this process's
    environment, so two calls in one process always ask under one environment,
    and a wait noted under it answers the later call under it. A `timeout` that
    is zero or negative is asked unless a positive wait is noted: the
    comparison needs a positive noted wait. A `timeout` that is not a number
    disables both: the call reaches git as it is and nothing is written. A
    success does not clear the note. Every reader that names a family uses the
    default timeout, so no later call is shorter than a noted wait.

    Returns:
        CompletedProcess on success-path (regardless of returncode); None on
        TimeoutExpired, on any OSError of the launch, and for a skipped question.
        Callers MUST check for None before touching result.returncode or
        result.stdout.
    """
    def run() -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", *args],
            capture_output=True,
            text=text,
            timeout=timeout,
            env=env,
        )

    if skip_after_timeout != "" and skip_after_timeout not in _SKIP_FAMILIES:
        raise ValueError(
            f"skip_after_timeout takes a question family or an empty string, "
            f"not {skip_after_timeout!r}")

    # The asking directory while the note applies, else None: the caller
    # named no family, the timeout is not a number, a pass is open, the
    # process is not a hook, the command names its own repository with a
    # `--git-dir` or `--work-tree` option, the asking directory does not
    # resolve, or the command does not name one directory (the last three in
    # `_asking_directory`). Such a call is never answered from the note and
    # writes nothing. The pass comes before the guard, which costs two stats
    # and is not needed inside a pass.
    where = None
    if (
        skip_after_timeout
        and isinstance(timeout, (int, float))
        and PASS_GIT_RESULTS.get() is None
        and _hook_process()
    ):
        where = _asking_directory(args)
    key = None if where is None else (where, skip_after_timeout)
    # A skip needs a positive noted wait: a call with a zero or negative
    # `timeout` is asked even where nothing is noted (0 <= 0).
    noted = _UNANSWERED.get(key, 0) if key is not None else 0
    if 0 < noted and timeout <= noted:
        return None

    try:
        if once_per_pass:
            return answered_once(["git", *args], run, text=text, env=env)
        return run()
    except subprocess.TimeoutExpired:
        if key is not None:
            # A launch in a noted directory needs a longer timeout, so this
            # wait always replaces the entry.
            _UNANSWERED[key] = timeout
        return None
    except OSError:
        # git could not be launched: the binary is missing or not executable,
        # the launch was refused or out of memory. Not an answer, and None is
        # what every caller already declines on for a launch that failed.
        return None


# The most git reads of a `.git` file (`read_gitfile_gently` refuses a
# larger one); the same bound is taken for a worktree's admin `gitdir` file.
GIT_FILE_LIMIT = 1 << 20


def read_git_file(path) -> Optional[str]:
    """The text of a `.git` file or a worktree admin `gitdir` file, decoded
    with `os.fsdecode`, or None when it is not a regular file or is larger
    than GIT_FILE_LIMIT. At most GIT_FILE_LIMIT + 1 bytes are read, whatever
    the file's size. Raises what `os.stat` and `os.open` raise.

    Only a regular file is read, as git's `read_gitfile_gently` reads only an
    `S_ISREG` file. A symlink is followed, because git checks the file with
    `stat`; do not add O_NOFOLLOW, or a symlinked gitfile naming another
    checkout's git dir reads as naming nothing and binds that checkout. The
    type is checked before the open, so a FIFO is never opened, and again on
    the open descriptor; O_NONBLOCK keeps that open from waiting on a FIFO
    put in its place between the two checks. Each flag a platform may lack
    (Windows has no O_NONBLOCK) is taken through getattr with 0.
    """
    if not stat.S_ISREG(os.stat(path).st_mode):
        return None
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0))
    with open(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        data = handle.read(GIT_FILE_LIMIT + 1)
    return os.fsdecode(data) if len(data) <= GIT_FILE_LIMIT else None


def worktree_admin_gitdir(text: str) -> str:
    """The path a worktree admin dir's `gitdir` file names, read as git
    reads it (`get_linked_worktree`): the whole file, trailing whitespace
    trimmed as git's `strbuf_rtrim` does (git's `isspace`: space, tab, CR
    and LF; a vertical tab or form feed stays in the path)."""
    return text.rstrip(" \t\n\r")


def gitfile_target(text: str) -> Optional[str]:
    """The git dir a `.git` file names, read as git reads it
    (`read_gitfile_gently`): the whole file must start with `gitdir: `,
    exactly one space included; every trailing newline and carriage return
    is dropped; the rest is the path, verbatim up to a NUL, where git's C
    string ends it. None when the file does not start with `gitdir: `, names
    no path, or is larger than the 1 MiB git reads."""
    if len(os.fsencode(text)) > GIT_FILE_LIMIT or not text.startswith("gitdir: "):
        return None
    return text.rstrip("\r\n")[len("gitdir: "):].split("\0", 1)[0] or None


def valid_headref(path: str) -> bool:
    """Whether git takes `path` as a HEAD (`validate_headref`): a symlink
    whose text starts `refs/`, or a regular file whose first 255 bytes, up
    to a NUL, are `ref:` then git's blanks (space, tab, CR, LF) then
    `refs/`, or start with 40 hex digits. Anything else, a FIFO included,
    is refused without being opened."""
    try:
        info = os.lstat(path)
        if stat.S_ISLNK(info.st_mode):
            return os.readlink(path).startswith("refs/")
        if not stat.S_ISREG(info.st_mode):
            return False
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return False
            data = os.read(fd, 255).split(b"\0", 1)[0]
        finally:
            os.close(fd)
    except OSError:
        return False
    if data.startswith(b"ref:") and data[4:].lstrip(b" \t\r\n").startswith(b"refs/"):
        return True
    return re.match(rb"[0-9a-fA-F]{40}", data) is not None


def is_git_directory(git_dir: Any, common: Any = None) -> bool:
    """Whether git takes `git_dir` as a git directory (`is_git_directory`):
    a valid HEAD in it (`valid_headref`), and `objects` and `refs` that can
    be searched (`access` X_OK) in its common dir. THE ONE COPY of the rule.

    The common dir is `common` when the caller already resolved one, else
    the folder `git_dir`'s `commondir` file names, read as git reads it
    (`get_common_dir_noenv`: only trailing CRs and LFs dropped, a relative
    path taken from `git_dir`), else `git_dir` itself. A `commondir` that is
    not a regular file of at most GIT_FILE_LIMIT bytes refuses, and is never
    blocked on. An inherited GIT_OBJECT_DIRECTORY is ignored. Never raises."""
    try:
        git_dir = os.fspath(git_dir)
        if not valid_headref(os.path.join(git_dir, "HEAD")):
            return False
        if common is None:
            common = git_dir
            commondir = os.path.join(git_dir, "commondir")
            if os.path.lexists(commondir):
                text = read_git_file(commondir)
                if text is None:
                    return False
                common = os.path.join(git_dir, text.rstrip("\r\n"))
        common = os.fspath(common)
        return os.access(os.path.join(common, "objects"), os.X_OK) and os.access(
            os.path.join(common, "refs"), os.X_OK
        )
    except (OSError, ValueError):
        return False


_GIT_BOOL_TRUE = frozenset({"true", "yes", "on"})
_GIT_BOOL_FALSE = frozenset({"", "false", "no", "off"})
# git's integer form (`git_parse_signed`): C whitespace, an optional sign,
# then a number `strtoimax(..., 0)` reads in full (0x-hex, 0b-binary as a
# glibc from 2.38 reads it, 0-octal or decimal), then at most one k/m/g unit.
# Nothing may follow.
_GIT_BOOL_INT = re.compile(
    r"[ \t\n\v\f\r]*(?P<sign>[-+]?)"
    r"(?:0[xX](?P<hex>[0-9a-fA-F]+)|0[bB](?P<bin>[01]+)|(?P<oct>0[0-7]*)|(?P<dec>[1-9][0-9]*))"
    r"(?P<unit>[kKmMgG]?)"
)
_GIT_BOOL_UNITS = {"": 1, "k": 1 << 10, "m": 1 << 20, "g": 1 << 30}
_GIT_INT_MAX = (1 << 31) - 1


def git_config_bool(value: str, refuse_int_min: bool = False) -> Optional[bool]:
    """`value` read as git's `git_config_bool` reads it, or None where git
    refuses the value and stops (`fatal: bad boolean config value`).

    The words true/yes/on and false/no/off and the empty string, compared
    ASCII case-insensitively, with no whitespace around them. Otherwise an
    integer, true when nonzero: leading whitespace and a sign are allowed,
    `0x` reads hex, `0b` binary (as git built on glibc 2.38 or later reads
    it) and a leading `0` octal, one k/m/g unit multiplies,
    trailing text of any kind is refused, and a value whose signed value
    times its unit lies outside a C int (-2^31 through 2^31-1) is refused.
    Git versions differ at exactly -2^31 (git 2.43 refuses it, a newer git
    accepts it); this accepts every value any of them accepts, unless
    `refuse_int_min` asks for git 2.43's answer (None). The caller decides
    what an unknown value means for it.
    """
    if value.isascii() and value.lower() in _GIT_BOOL_TRUE:
        return True
    if value.isascii() and value.lower() in _GIT_BOOL_FALSE:
        return False
    match = _GIT_BOOL_INT.fullmatch(value)
    if match is None:
        return None
    if match["hex"] is not None:
        number = int(match["hex"], 16)
    elif match["bin"] is not None:
        number = int(match["bin"], 2)
    elif match["oct"] is not None:
        number = int(match["oct"], 8)
    elif len(match["dec"]) > len(str(_GIT_INT_MAX)):
        # More digits than any C int has, and no leading zero (that is the
        # octal form): out of range. Bounded BEFORE `int()`, which raises past
        # 4300 decimal digits; hex and octal have no such limit.
        return None
    else:
        number = int(match["dec"])
    factor = _GIT_BOOL_UNITS[match["unit"].lower()]
    limit = _GIT_INT_MAX + 1 if match["sign"] == "-" and not refuse_int_min else _GIT_INT_MAX
    if number > limit // factor:
        return None
    return number != 0


# The one question every reader asks for `core.bare`, after `--git-dir
# <common dir>`: the repository's own config only, read as git reads a
# boolean (a valueless key is true, an empty one false).
CORE_BARE_ARGS = ("config", "--local", "--bool", "--get", "core.bare")


def core_bare_answer_from(result: Any) -> Optional[bool]:
    """`core.bare` from git's answer to `CORE_BARE_ARGS`: True or False, False
    when the key is unset (exit 1 with no output), None for any other exit,
    which includes a config or a value git refuses. `stdout` may be bytes or
    str; only git's own record terminator is dropped."""
    if result is None:
        return None
    if result.returncode == 1 and not result.stdout:
        return False
    if result.returncode != 0:
        return None
    value = result.stdout if isinstance(result.stdout, str) else os.fsdecode(result.stdout)
    return git_config_bool(value[:-1] if value.endswith("\n") else value)


def git_ceiling_directories(value: Optional[str]) -> set:
    """The `GIT_CEILING_DIRECTORIES` entries git honours, as paths (str) a
    marker walk compares its real-path parents with. THE ONE PARSER for
    every walk, so the walks stop where git stops.

    Split on `os.pathsep`; a relative entry is dropped. Before the first
    EMPTY entry each entry is its real path, and an entry with any missing
    component is dropped. git drops one whose missing component is in the
    middle (measured below) and keeps one whose LAST component is missing,
    but such a directory does not exist, so it is never a parent of the
    directory a walk starts from: dropping it stops no walk git would not. After it each entry is kept AS WRITTEN,
    with one trailing `/` removed and nothing else normalised. Measured on
    git 2.43: after the empty entry `<r>/z/../x`, `<r>/x/.`, `<r>//x` and
    `<r>/x//` do not stop discovery at `<r>/x` while `<r>/x/` does; before
    it `<r>/z/../x` and `<r>//x` do, and `<r>/q/../x` with `q` missing
    does not."""
    ceilings = set()
    resolve = True
    for entry in (value or "").split(os.pathsep):
        if not entry:
            resolve = False
            continue
        if not os.path.isabs(entry):
            continue
        if resolve:
            try:
                ceilings.add(os.path.realpath(entry, strict=True))
            except (OSError, ValueError):
                continue
        else:
            ceilings.add(entry[:-1] if len(entry) > 1 and entry.endswith("/") else entry)
    return ceilings


def git_env_bool(value: Optional[str]) -> bool:
    """A git boolean environment value (`GIT_DISCOVERY_ACROSS_FILESYSTEM`),
    read as git reads it (`git_config_bool`). THE ONE READER for every
    marker walk, so the walks agree.

    Unset is false. A value git cannot parse makes git itself refuse to run,
    and it reads as TRUE here: a walk then crosses the boundary and counts
    more metadata, and every git question it leads to fails and declines,
    the fail-closed direction. Reading it as false would stop a walk short
    and could let a folder read as holding no repository.
    """
    if value is None:
        return False
    parsed = git_config_bool(value)
    return True if parsed is None else parsed


def loopfree_resolve(path: Any) -> Any:
    """`Path(path).resolve()`, raising RuntimeError on a symlink loop on every
    Python. Python 3.12 raises RuntimeError itself; 3.13 returns the looped
    path unresolved, so the loop is found by the ELOOP its stat raises. A
    path that merely does not exist resolves as before. Callers already
    catch RuntimeError as "a path that will not resolve". Returns a Path."""
    from pathlib import Path

    resolved = Path(path).resolve()
    try:
        os.stat(resolved)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise RuntimeError(f"Symlink loop from {str(path)!r}") from exc
    return resolved
