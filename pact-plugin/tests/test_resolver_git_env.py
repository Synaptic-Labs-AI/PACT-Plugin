"""
Location: pact-plugin/tests/test_resolver_git_env.py
Summary: The resolvers that pick a CLAUDE.md or a project root run git without
         an inherited GIT_DIR, GIT_WORK_TREE, GIT_COMMON_DIR or
         GIT_OBJECT_DIRECTORY -- the same environment the memory write guard
         uses. An inherited GIT_DIR (a git
         hook exports one for its own repository) otherwise makes git answer
         from that repository whatever the working directory is.
Used by: pytest.
"""
import ast
import asyncio
import collections
import inspect
import os
import subprocess
import textwrap
from pathlib import Path

import pytest

from fixtures.identity_git import bindings as shared_bindings
from fixtures.identity_git import (
    call_argument,
    import_aliases,
    is_partial,
    positional_constructions,
    qualified_name,
    reason_dict_sites,
    scopes,
    SCOPE_KINDS,
)

import scripts.memory_api as memory_api  # noqa: E402
import scripts.working_memory as wm  # noqa: E402
import staleness  # noqa: E402

# claude_md_ambient (module-wide): git-anchor env handling is this module's
# subject; the suite-wide tmp redirect would pre-empt the branches under
# test. See tests/conftest.py.
pytestmark = pytest.mark.claude_md_ambient

_PLUGIN = Path(__file__).resolve().parent.parent
_SEED = "# Project Memory\n\n## Working Memory\n"
_IDENTITY = ("-c", "user.email=t@example.invalid", "-c", "user.name=t")


def _git(*args, cwd):
    r = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True,
                       text=True, timeout=60)
    assert r.returncode == 0, f"git {' '.join(args)} failed: {r.stderr}"


def _repo(path: Path, document: bool = True) -> Path:
    path.mkdir(parents=True)
    _git("init", "-q", ".", cwd=path)
    (path / "README").write_text("seed\n", encoding="utf-8")
    _git("add", "README", cwd=path)
    _git(*_IDENTITY, "commit", "-qm", "seed", cwd=path)
    if document:
        _document(path)
    return path


def _document(directory: Path) -> Path:
    target = directory / ".claude" / "CLAUDE.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(_SEED, encoding="utf-8")
    return target


@pytest.fixture
def unrelated(tmp_path, monkeypatch):
    """An unrelated repository U with its own CLAUDE.md, and nothing declared.

    With CLAUDE_PROJECT_DIR unset and the session record unreachable in a test
    process, every resolver below reaches its git branch.
    """
    probe = subprocess.run(["git", "-C", str(tmp_path), "rev-parse", "--git-dir"],
                           capture_output=True, text=True, timeout=30)
    assert probe.returncode != 0, f"tmp_path sits inside a repository: {probe.stdout}"
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    return _repo(tmp_path / "U")


def _inherit_git_dir(monkeypatch, unrelated: Path) -> None:
    # Set only after every repository is built: the fixture's own git calls
    # must not run under it.
    monkeypatch.setenv("GIT_DIR", str(unrelated / ".git"))


def _same(a, b) -> bool:
    return a is not None and Path(a).resolve() == Path(b).resolve()


def test_resolve_display_claude_md_with_base_ignores_an_inherited_GIT_DIR(
    tmp_path, monkeypatch, unrelated
):
    """The enclosing-checkout rung. Under an inherited GIT_DIR git reports
    the working directory as the top of the tree, so a subdirectory WITHOUT a
    document of its own would not reach the repository root's."""
    repo = _repo(tmp_path / "R")
    (repo / "sub").mkdir()
    monkeypatch.chdir(repo / "sub")
    _inherit_git_dir(monkeypatch, unrelated)

    found, base = wm._resolve_display_claude_md_with_base()

    assert _same(found, repo / ".claude" / "CLAUDE.md") and _same(base, repo), (
        f"the display resolver answered {found} (base {base}); its enclosing-"
        "checkout rung is reading the inherited GIT_DIR"
    )


def test_resolve_display_claude_md_with_base_common_dir_call_ignores_an_inherited_GIT_DIR(
    tmp_path, monkeypatch, unrelated
):
    """The `--git-common-dir` call, reached from a linked worktree with no
    CLAUDE.md of its own, which must land on the main checkout's file."""
    main = _repo(tmp_path / "M")
    worktree = tmp_path / "W"
    _git("worktree", "add", "-q", str(worktree), "-b", "w", cwd=main)
    monkeypatch.chdir(worktree)
    _inherit_git_dir(monkeypatch, unrelated)

    found, base = wm._resolve_display_claude_md_with_base()

    assert _same(found, main / ".claude" / "CLAUDE.md") and _same(base, main), (
        f"the display resolver answered {found} (base {base}); its --git-common-dir "
        "call is reading the inherited GIT_DIR"
    )


def test_the_session_reader_ignores_an_inherited_GIT_DIR(
    tmp_path, monkeypatch, unrelated
):
    repo = _repo(tmp_path / "R")
    # From a subdirectory: at the root git answers right even with GIT_DIR kept.
    (repo / "sub").mkdir(exist_ok=True)
    monkeypatch.chdir(repo / "sub")
    _inherit_git_dir(monkeypatch, unrelated)

    found = staleness.resolve_session_claude_md_path()

    assert _same(found, repo / ".claude" / "CLAUDE.md"), (
        f"staleness resolved {found} from the inherited GIT_DIR"
    )


def test_main_repo_root_ignores_an_inherited_GIT_DIR(tmp_path, monkeypatch, unrelated):
    repo = _repo(tmp_path / "R")
    (repo / "sub").mkdir(exist_ok=True)
    monkeypatch.chdir(repo / "sub")
    _inherit_git_dir(monkeypatch, unrelated)

    root = memory_api.main_repo_root()

    assert _same(root, repo), (
        f"main_repo_root answered {root} from the inherited GIT_DIR"
    )


def _credentials_file(directory: Path) -> Path:
    path = directory / ".env"
    path.write_text("KEY=value\n", encoding="utf-8")
    return path


def test_the_telegram_credentials_check_ignores_an_inherited_GIT_DIR(
    tmp_path, monkeypatch, unrelated
):
    """`telegram.config.check_not_in_git` asks whether a credentials file
    sits in a work tree. Under an inherited GIT_DIR every folder answers
    yes. RED WHEN a file outside every repository is refused as inside one."""
    from telegram.config import check_not_in_git

    outside = tmp_path / "outside"
    outside.mkdir()
    path = _credentials_file(outside)
    assert check_not_in_git(path) is True  # control: nothing inherited
    _inherit_git_dir(monkeypatch, unrelated)
    assert check_not_in_git(path) is True


def test_the_telegram_credentials_check_ignores_an_inherited_work_tree(
    tmp_path, monkeypatch, unrelated
):
    """With GIT_DIR and GIT_WORK_TREE both inherited, git answers for that
    work tree only. RED WHEN a credentials file inside another repository
    passes as outside every one."""
    from telegram.config import check_not_in_git

    path = _credentials_file(_repo(tmp_path / "R", document=False))
    assert check_not_in_git(path) is False  # control: nothing inherited
    _inherit_git_dir(monkeypatch, unrelated)
    monkeypatch.setenv("GIT_WORK_TREE", str(unrelated))
    assert check_not_in_git(path) is False


def test_the_telegram_check_drops_the_same_variables_as_the_resolvers():
    """The telegram package does not import the hooks package, so it names
    the location variables itself. RED WHEN the two lists differ."""
    import telegram.config as telegram_config
    from shared.project_scope import _GIT_LOCATION_VARIABLES

    assert tuple(telegram_config._GIT_LOCATION_VARIABLES) == tuple(_GIT_LOCATION_VARIABLES)


def test_the_location_variables_are_these_four():
    """The names themselves, so the two lists cannot lose one together."""
    import telegram.config as telegram_config
    from shared.project_scope import _GIT_LOCATION_VARIABLES

    names = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY")
    assert tuple(_GIT_LOCATION_VARIABLES) == names
    assert tuple(telegram_config._GIT_LOCATION_VARIABLES) == names


def test_the_path_reader_ignores_an_inherited_GIT_COMMON_DIR(tmp_path, monkeypatch, unrelated):
    """With GIT_COMMON_DIR inherited, git names that folder as the common
    dir of every checkout. RED WHEN a linked worktree's common dir is read
    as the unrelated repository's."""
    from shared import project_scope

    main = _repo(tmp_path / "M", document=False)
    worktree = tmp_path / "W"
    _git("worktree", "add", "-q", str(worktree), "-b", "w", cwd=main)
    monkeypatch.setenv("GIT_COMMON_DIR", str(unrelated / ".git"))
    assert _same(project_scope._rev_parse_path(worktree, "--git-common-dir"), main / ".git")


def test_the_path_reader_ignores_an_inherited_GIT_OBJECT_DIRECTORY(tmp_path, monkeypatch, unrelated):
    """Git takes `objects/` from GIT_OBJECT_DIRECTORY, so with it inherited a
    `.git` folder holding no `objects/` answers as a repository. RED WHEN
    such a folder is read as one."""
    import shutil

    from shared import project_scope

    # Initialised only, with no commit: a commit can start git's background
    # maintenance, which writes into `objects/` while it is being removed.
    hollow = tmp_path / "H"
    hollow.mkdir()
    _git("init", "-q", ".", cwd=hollow)
    shutil.rmtree(hollow / ".git" / "objects")
    assert project_scope._rev_parse_path(hollow, "--git-dir") is None  # control: nothing inherited
    monkeypatch.setenv("GIT_OBJECT_DIRECTORY", str(unrelated / ".git" / "objects"))
    assert project_scope._rev_parse_path(hollow, "--git-dir") is None


def test_the_telegram_credentials_check_ignores_an_inherited_ceiling(tmp_path, monkeypatch):
    """GIT_CEILING_DIRECTORIES stops git's upward search, so a ceiling at the
    repository's root hides it from a folder below. RED WHEN a credentials
    file inside a repository passes as outside every one."""
    from telegram.config import check_not_in_git

    repo = _repo(tmp_path / "R", document=False)
    (repo / "sub").mkdir()
    path = _credentials_file(repo / "sub")
    assert check_not_in_git(path) is False  # control: nothing inherited
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(repo))
    assert check_not_in_git(path) is False


# EVERY git call in the memory scripts and in the shared project-root module
# is a resolver call: each one answers a question about "the repository this
# session is in", and an inherited GIT_DIR would answer it for another
# repository. The arm below therefore walks EVERY function of EVERY module in
# that directory, and of the root module, so a git call added anywhere there
# without the location-free environment fails it.
_SCRIPTS_DIR = "skills/pact-memory/scripts"
_ROOT_MODULE = "hooks/shared/project_scope.py"
# Per-module floors: the git calls each module holds today. A scan that finds
# fewer is not reading the module it names (a parse or detection regression),
# so the floor fails it rather than letting an empty scan pass.
_GIT_CALL_FLOORS = {
    "memory_api.py": 3,
    "project_identity.py": 6,
    "project_scope.py": 5,
}
# Every other plugin module that runs git, or a command the scan cannot
# resolve, with why its calls are not resolver calls. The census arm fails on
# a module that runs git and is neither scanned nor listed here, and on a
# listed module that no longer runs git.
_NOT_RESOLVER_GIT_MODULES = {
    "hooks/git_commit_check.py": (
        "reads the index of the commit being made; inside a git hook the "
        "inherited GIT_DIR names that commit's repository"
    ),
    "hooks/shared/backlog.py": (
        "one runner for git and gh whose environment is the location-free one "
        "with GH_HOST removed, held in a name the scan does not follow; the "
        "inherited-GIT_DIR arms in test_backlog.py check it by behaviour"
    ),
    "hooks/shared/git_helpers.py": (
        "defines run_git, whose environment is its caller's; each caller is "
        "checked where it calls run_git"
    ),
    "hooks/shared/merge_guard_common.py": (
        "reads git's aliases and command list for the command being guarded, "
        "in that command's own git environment"
    ),
    "hooks/shared/wrap_up_record.py": (
        "reads the branch and remotes of the checkout the wrap-up runs in, as "
        "the user's own git commands there would"
    ),
    "scripts/auto_mode.py": (
        "the four direct git calls in _remote_url, _git and "
        "_main_checkout_root pass env=git_env_without_location() for the "
        "repository passed to -C; _gh_json runs the gh subprocess with "
        "env=git_env_without_location() (scanner resolves gh non-git); the "
        "policy-check Popen runs /bin/bash -c <per-check text> with env from "
        "git_env_without_location() plus PACT_AUTO_MODE_BASE_SHA and "
        "PACT_AUTO_MODE_HEAD_SHA (scanner resolves /bin/bash non-git; measured "
        "census count remains 4)"
    ),
    "scripts/archive_pin.py": (
        "runs no git: it launches the memory CLI by the interpreter's "
        "import-time absolute capture, a name the scan cannot resolve"
    ),
    "telegram/config.py": (
        "asks whether the credentials file's folder is in a work tree; the "
        "telegram package does not import the hooks package, so it drops the "
        "location variables with its own filter, which the telegram arms "
        "above check by behaviour"
    ),
    "telegram/deps.py": (
        "runs no git: it launches pip by the interpreter's import-time "
        "absolute capture, a name the scan cannot resolve"
    ),
}
# Calls in a scanned module whose argv the scan cannot resolve but that run no
# git, keyed by "<module>::<function>", with the one name the argv's first
# element must be and why. The arm below exempts such a call only when its
# argv is a list whose first element is that name, and fails on an entry that
# exempts no call.
_NOT_GIT_CALLS = {
    "skills/pact-memory/scripts/memory_init.py::check_and_install_dependencies": (
        "_ABSOLUTE_PYTHON",
        "launches pip by the interpreter's import-time absolute capture, which "
        "only the interpreter-resolution block binds (test_interpreter_block_parity "
        "pins that block); it runs no git",
    ),
}
# The public subprocess callables that do NOT run a command. Every other
# public callable of the module, exception classes aside, is treated as one
# that does, so a runner a newer Python adds is scanned without an edit here.
_NOT_A_COMMAND = {
    "CompletedProcess": "builds the result record of a finished run; runs nothing",
}


def _argv_keyword(function) -> str:
    """The name a runner's command takes as a keyword: its first parameter,
    or Popen's when the runner forwards `*popenargs` to Popen."""
    first = next(iter(inspect.signature(function).parameters.values()))
    if first.kind is inspect.Parameter.VAR_POSITIONAL:
        return _argv_keyword(subprocess.Popen)
    return first.name


def _command_runners() -> dict:
    """{name: argv keyword} for every public subprocess callable that runs a
    command, read from `subprocess.__all__`."""
    runners = {}
    for name in subprocess.__all__:
        value = getattr(subprocess, name)
        if not callable(value) or name in _NOT_A_COMMAND:
            continue
        if isinstance(value, type) and issubclass(value, BaseException):
            continue
        runners[name] = _argv_keyword(value)
    return runners


_SUBPROCESS_CALLS = _command_runners()


def _other_runners() -> dict:
    """{qualified name: position of the program argument} for every os and
    asyncio callable that runs a command (`os.system`, `os.popen`, the
    `os.exec*`, `os.spawn*` and `os.posix_spawn*` families,
    `asyncio.create_subprocess_*`), read from the modules. None of them is
    checked for the location-free environment, so a git call through one
    never passes: run git through subprocess with the environment."""
    runners = {}
    for name in dir(os):
        if name.startswith(("system", "popen", "exec", "spawn", "posix_spawn")) and callable(
            getattr(os, name)
        ):
            runners[f"os.{name}"] = 1 if name.startswith("spawn") else 0
    for name in dir(asyncio):
        if name.startswith("create_subprocess"):
            runners[f"asyncio.{name}"] = 0
    return runners


_OTHER_RUNNERS = _other_runners()


def _is_git(program: str) -> bool:
    """`git`, named bare or by a path (`/usr/bin/git`, `git.exe`)."""
    return os.path.basename(program) in ("git", "git.exe")


def _program(node, bindings: dict, seen: frozenset = frozenset()):
    """The program an argv expression runs, or None when it cannot be
    resolved statically.

    A string (the `shell=True` form) names git when any of its words is
    git, quoted or not, cannot be resolved when it holds a shell operator,
    expansion, quote or escape (so `cd D && git status` is checked, not read
    as `cd`), and otherwise names its first word. A list or tuple names git
    when any element does (so `["env", "GIT_DIR=x", "git", ...]`, `["sudo",
    "git", ...]` and `["sh", "-c", "git status"]` are git), cannot be
    resolved when its first element is a program that runs another
    (`_WRAPPERS`) and a later element cannot be resolved, and otherwise names
    its first element; a starred element names whatever its operand names. A
    `+` concatenation is read the same way over its two operands, and names
    its right operand when the left is an empty literal. A name names what
    its bindings name, followed through aliases to a fixed point: any
    binding that names git makes the name git, and any binding that cannot
    be resolved makes the name unresolvable, as does a binding in a form the
    bindings do not record (`_opaque_names`). `sys.executable` names the
    Python interpreter. Anything else (a call, a subscript, an imported
    attribute) cannot be resolved.
    """
    if isinstance(node, ast.Constant):
        if not isinstance(node.value, str) or not node.value.split():
            return None
        words = node.value.split()
        if "git" in {word.strip("'\"\\").rsplit("/", 1)[-1] for word in words}:
            return "git"
        if any(char in node.value for char in "&;|`$<>()\n'\"\\"):
            return None
        return words[0]
    if isinstance(node, (ast.List, ast.Tuple)):
        if not node.elts:
            return None
        return _first_program([
            _program(item.value if isinstance(item, ast.Starred) else item, bindings, seen)
            for item in node.elts
        ])
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = node.left
        if isinstance(left, (ast.List, ast.Tuple)) and not left.elts:
            return _program(node.right, bindings, seen)
        return _first_program([
            _program(left, bindings, seen), _program(node.right, bindings, seen),
        ])
    if isinstance(node, ast.Name):
        if node.id in seen or node.id not in bindings:
            return None
        names = {_program(value, bindings, seen | {node.id}) for value in bindings[node.id]}
        if "git" in names:
            return "git"
        if None in names:
            return None
        return min(names)
    if (
        isinstance(node, ast.Attribute) and node.attr == "executable"
        and isinstance(node.value, ast.Name) and node.value.id == "sys"
    ):
        return "python"
    return None


# Programs that run the program their arguments name. After one of these an
# argument the scan cannot resolve may be git.
_WRAPPERS = frozenset({
    "env", "sudo", "doas", "timeout", "nice", "nohup", "stdbuf", "setsid",
    "time", "xargs", "command", "exec", "sh", "bash", "zsh", "dash",
})


def _first_program(programs: list):
    """The program of an argv whose parts name `programs`, in order: git
    when any part does, unresolvable (None) when the first part is a wrapper
    and a later part is unresolvable, and otherwise the first part's."""
    if "git" in programs:
        return "git"
    if programs[0] in _WRAPPERS and None in programs[1:]:
        return None
    return programs[0]


# What `_program` cannot resolve: the one value of a name bound opaquely.
_UNRESOLVABLE = ast.Constant(None)


def _opaque_names(nodes) -> set:
    """The names the nodes of one scope bind in a form the shared bindings do
    not record: a `for` or comprehension target, an unpacking, `with ... as`,
    `:=`, `except ... as`, a parameter, a bare annotation, and a name one of
    whose items is assigned (`argv[0] = "git"`). What such a name holds at a
    call is not read, so the scan treats it as unresolvable there and in
    every scope nested in that one. A plain `=` or `+=` binding is not
    opaque: the bindings record the first, and the second keeps the first
    element."""
    plain = set()
    for node in nodes:
        if isinstance(node, ast.Assign):
            plain.update(id(target) for target in node.targets)
        elif isinstance(node, ast.AugAssign) or (
            isinstance(node, ast.AnnAssign) and node.value is not None
        ):
            plain.add(id(node.target))
    names = set()
    for node in nodes:
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and id(node) not in plain:
            names.add(node.id)
        elif isinstance(node, ast.arg):
            names.add(node.arg)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            names.add(node.name)
        elif (
            isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store)
            and isinstance(node.value, ast.Name)
        ):
            names.add(node.value.id)
    return names


def _with_opaque(scope_bindings: dict, names) -> dict:
    return {**scope_bindings, **{name: [_UNRESOLVABLE] for name in names}}


def _runner(node, aliases: dict):
    """The argv keyword of the subprocess runner `node` names, or None."""
    module, _, function = (qualified_name(node, aliases) or "").rpartition(".")
    return _SUBPROCESS_CALLS.get(function) if module == "subprocess" else None


def _is_run_git(node, aliases: dict) -> bool:
    """`run_git` of the shared git helper module, by any import of it
    (`from .git_helpers import run_git`, `from shared.git_helpers import
    run_git as rg`, `git_helpers.run_git`). It runs git by definition, so its
    argv needs no resolving."""
    name = qualified_name(node, aliases) or ""
    return name.split(".")[-2:] == ["git_helpers", "run_git"]


# `run_git(args, timeout, text, env)`: the position `env` takes when passed
# positionally.
_RUN_GIT_ENV_POSITION = 3


def _git_calls(scope, scope_bindings: dict = None, aliases: dict = None):
    """Yield (call, passes_location_free_env) for each call of a subprocess
    runner (`_SUBPROCESS_CALLS`, read from the subprocess module: `run`,
    `Popen`, the `check_*` and `call` helpers, `getoutput`,
    `getstatusoutput`) whose argv runs git OR cannot be resolved statically.

    `scope` is a function node or a list of nodes (one scope from
    `fixtures.identity_git.scopes`, module-level code included). The runner
    is recognised through the module's imports (`import subprocess as sp`,
    `from subprocess import run`), called directly or wrapped by
    `functools.partial` (imported under any name), whose bound arguments are
    read as the call's. The argv is read by position or by the runner's own
    keyword (`args=`, `cmd=`). The program is resolved from the argv
    expression (`_program`); an argv that cannot be resolved, or is not
    passed (a partial that binds none), FAILS CLOSED: it is treated as git,
    so it must carry the location-free environment too. `getoutput` and
    `getstatusoutput` take no environment, so a git call through them never
    passes.
    """
    if isinstance(scope, ast.AST):
        nodes = list(ast.walk(scope))
        if scope_bindings is None:
            scope_bindings = _with_opaque(shared_bindings(scope), _opaque_names(nodes))
    else:
        nodes = scope
    scope_bindings = scope_bindings or {}
    aliases = aliases or {}
    for node in nodes:
        if not isinstance(node, ast.Call):
            continue
        partial_of_run_git = is_partial(node, aliases) and bool(node.args) and _is_run_git(
            node.args[0], aliases
        )
        if _is_run_git(node.func, aliases) or partial_of_run_git:
            env = call_argument(
                node, _RUN_GIT_ENV_POSITION + (1 if partial_of_run_git else 0), "env"
            )
            yield node, env is not None and (
                _is_location_free_env_call(env, aliases) or _is_key_filter_of_it(env, aliases)
            )
            continue
        keyword, first = _runner(node.func, aliases), 0
        wrapped = is_partial(node, aliases) and bool(node.args)
        if keyword is None and wrapped:
            keyword, first = _runner(node.args[0], aliases), 1
        if keyword is None:
            callee = node.args[0] if wrapped else node.func
            position = _OTHER_RUNNERS.get(qualified_name(callee, aliases) or "")
            if position is None:
                continue
            position += 1 if wrapped else 0
            argv = node.args[position] if len(node.args) > position else None
            program = _program(argv, scope_bindings) if argv is not None else None
            if program is None or _is_git(program):
                yield node, False
            continue
        argv = call_argument(node, first, keyword)
        program = _program(argv, scope_bindings) if argv is not None else None
        if program is not None and not _is_git(program):
            continue
        passes = any(
            kw.arg == "env" and (
                _is_location_free_env_call(kw.value, aliases)
                or _is_key_filter_of_it(kw.value, aliases)
            )
            for kw in node.keywords
        )
        yield node, passes


def _is_location_free_env_call(node, aliases: dict = None) -> bool:
    """A call of `git_env_without_location`, by its own name or through the
    module's imports (`from shared.project_scope import
    git_env_without_location as env`, or `ps.git_env_without_location()`
    after `import shared.project_scope as ps`). A name imported from any
    other module, a same-named one included, or another function imported
    under that name, is not it. A bare name no import binds is taken as the
    helper itself (project_scope's own calls); a local def of that name is
    not told apart."""
    if not isinstance(node, ast.Call):
        return False
    name = qualified_name(node.func, aliases or {})
    if name == "git_env_without_location":
        return True
    module, _, function = (name or "").rpartition(".")
    return function == "git_env_without_location" and module in _HELPER_MODULES


# The import paths the location-free helper is reached by.
_HELPER_MODULES = frozenset({"shared.project_scope", "hooks.shared.project_scope", "project_scope"})


def _is_key_filter_of_it(node, aliases: dict = None) -> bool:
    """`{k: v for k, v in git_env_without_location().items() if k != "X"}`.

    Checked INLINE and by shape only: a pure key filter can drop variables
    but cannot add one back. A NAME is never accepted, because the scan
    cannot follow what happens to a variable between its assignment and the
    call (an `.update(os.environ)` would restore GIT_DIR).
    """
    if not (isinstance(node, ast.DictComp) and len(node.generators) == 1):
        return False
    generator = node.generators[0]
    target, source = generator.target, generator.iter
    if not (
        isinstance(target, ast.Tuple) and len(target.elts) == 2
        and all(isinstance(element, ast.Name) for element in target.elts)
        and isinstance(source, ast.Call) and not source.args
        and isinstance(source.func, ast.Attribute) and source.func.attr == "items"
        and _is_location_free_env_call(source.func.value, aliases)
    ):
        return False
    key, value = (element.id for element in target.elts)
    if not (
        isinstance(node.key, ast.Name) and node.key.id == key
        and isinstance(node.value, ast.Name) and node.value.id == value
    ):
        return False
    return all(
        isinstance(test, ast.Compare) and isinstance(test.left, ast.Name)
        and test.left.id == key and len(test.ops) == 1
        and isinstance(test.ops[0], (ast.NotEq, ast.NotIn))
        and isinstance(test.comparators[0], (ast.Constant, ast.Tuple, ast.Set))
        for test in generator.ifs
    )


# The modules whose callables `_SUBPROCESS_CALLS` and `_OTHER_RUNNERS` name.
_RUNNER_MODULES = ("subprocess", "os", "asyncio")


def _unread_runner_references(source: str) -> list:
    """Line of each use of a command runner (`_SUBPROCESS_CALLS`,
    `_OTHER_RUNNERS`) other than as the callee of a call or the function a
    `functools.partial` wraps, outside annotations. A runner held in a name
    or a container, or passed as an argument, is called where the scan
    cannot read its argv or its environment, so the guard FAILS CLOSED on
    it. So does a runner MODULE (`_RUNNER_MODULES`) bound to another name
    by an assignment or a parameter default (`sp = subprocess`), since
    `sp.run` is then a runner the imports do not show, and a star import
    from a runner module (`from subprocess import *`), whose names the
    imports do not list."""
    tree = ast.parse(source)
    aliases = import_aliases(tree)
    parents = {id(child): parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    annotations = set()
    for node in ast.walk(tree):
        for field in ("annotation", "returns"):
            value = getattr(node, field, None)
            if isinstance(value, ast.AST):
                annotations.update(id(inner) for inner in ast.walk(value))
    lines = [
        node.lineno for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] in _RUNNER_MODULES
        and any(alias.name == "*" for alias in node.names)
    ]
    for node in ast.walk(tree):
        if not (isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load)):
            continue
        parent = parents.get(id(node))
        if id(node) not in annotations and qualified_name(node, aliases) in _RUNNER_MODULES:
            if isinstance(parent, ast.arguments) or (
                isinstance(parent, (ast.Assign, ast.AnnAssign, ast.NamedExpr))
                and parent.value is node
            ):
                lines.append(node.lineno)
            continue
        if id(node) in annotations or (
            _runner(node, aliases) is None
            and not _is_run_git(node, aliases)
            and (qualified_name(node, aliases) or "") not in _OTHER_RUNNERS
        ):
            continue
        if isinstance(parent, ast.Call) and (
            parent.func is node
            or (is_partial(parent, aliases) and parent.args and parent.args[0] is node)
        ):
            continue
        lines.append(node.lineno)
    return sorted(lines)


def _function(source: str, name: str) -> ast.FunctionDef:
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"function {name} not found")


def _module_git_calls(source: str):
    """Every git call in a module, module-level code and every function, each
    once (`fixtures.identity_git.scopes`). A call inside a nested function is
    reached from both functions' walks, so calls are keyed by position. A
    name bound opaquely (`_opaque_names`) in a scope is unresolvable in it
    and in every scope it encloses, and a name any function declares
    `global` or `nonlocal` is unresolvable in every scope: the function
    rebinds it where the scope that reads it does not show."""
    tree = ast.parse(source)
    aliases = import_aliases(tree)
    seen = {}
    every = list(scopes(tree))
    parents = {id(child): parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    opaque = {id(nodes[0]): _opaque_names(nodes) for nodes, _bindings in every}
    rebound = {
        name for node in ast.walk(tree) if isinstance(node, (ast.Global, ast.Nonlocal))
        for name in node.names
    }
    for nodes, scope_bindings in every:
        owner = nodes[0]
        name = owner.name if hasattr(owner, "name") else "<module>"
        hidden, enclosing = set(rebound), owner
        while enclosing is not None:
            hidden |= opaque.get(id(enclosing), set())
            enclosing = parents.get(id(enclosing))
        scope_bindings = _with_opaque(scope_bindings, hidden)
        for call, passes in _git_calls(nodes, scope_bindings, aliases):
            seen[(call.lineno, call.col_offset)] = (name, call, passes)
    return list(seen.values())


def _flat_python_files(directory) -> list:
    """The `*.py` files directly in `directory`, sorted. The scans below list
    only that level and key each file by its name, so a `.py` file in a
    subdirectory would go unscanned; it fails here instead."""
    nested = sorted(path.relative_to(directory).as_posix() for path in directory.rglob("*.py") if path.parent != directory)
    assert nested == [], f"Python files below {directory.name}/, which the flat scans do not read: {nested}"
    return sorted(directory.glob("*.py"))


def test_a_python_file_in_a_subdirectory_fails_the_flat_listing(tmp_path):
    """Row for `_flat_python_files`: a top-level module is listed, and a
    subdirectory holding a `.py` file fails the listing instead of being
    left out of it."""
    (tmp_path / "top.py").write_text("", encoding="utf-8")
    assert _flat_python_files(tmp_path) == [tmp_path / "top.py"]
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "inner.py").write_text("", encoding="utf-8")
    with pytest.raises(AssertionError, match=r"Python files below .*\['sub/inner.py'\]"):
        _flat_python_files(tmp_path)


def _resolver_modules() -> list:
    """The modules whose every git call is a resolver call: the memory
    scripts and the shared project-root module."""
    return [*_flat_python_files(_PLUGIN / _SCRIPTS_DIR), _PLUGIN / _ROOT_MODULE]


def _plugin_modules() -> list:
    """Every Python module the plugin ships: every `.py` file under the
    plugin's folder outside its tests."""
    return sorted(
        path for path in _PLUGIN.rglob("*.py")
        if not {"__pycache__", "tests"} & set(path.relative_to(_PLUGIN).parts)
    )


def test_the_census_reads_every_shipped_folder():
    """Control for `_plugin_modules`: it reaches each folder that ships
    Python today, and no test module. RED WHEN the listing narrows to named
    folders, so a git call added under another one is never seen."""
    listed = {path.relative_to(_PLUGIN).as_posix() for path in _plugin_modules()}
    tops = {name.split("/")[0] for name in listed}
    assert {"hooks", "skills", "scripts", "telegram"} <= tops, sorted(tops)
    assert "telegram/config.py" in listed and "hooks/shared/project_scope.py" in listed
    assert not any(name.startswith("tests/") for name in listed)


def test_every_module_that_runs_git_is_scanned_or_listed():
    """Census for the guard arm below: every plugin module that runs git (a
    `run_git` call, or a subprocess, os or asyncio runner whose argv runs git
    or cannot be resolved) is either one the arm scans or one listed in
    `_NOT_RESOLVER_GIT_MODULES` with its reason. A listed module that runs
    no git is stale and fails too. Control: the scanned modules hold git
    calls, so the census reads the same calls the arm does."""
    scanned = {path.relative_to(_PLUGIN).as_posix() for path in _resolver_modules()}
    running = {}
    for path in _plugin_modules():
        source = path.read_text(encoding="utf-8")
        found = len(_module_git_calls(source)) + len(_unread_runner_references(source))
        if found:
            running[path.relative_to(_PLUGIN).as_posix()] = found
    assert running.get(_ROOT_MODULE, 0) >= _GIT_CALL_FLOORS["project_scope.py"], running
    unlisted = sorted(set(running) - scanned - set(_NOT_RESOLVER_GIT_MODULES))
    stale = sorted(set(_NOT_RESOLVER_GIT_MODULES) - set(running))
    assert unlisted == [], f"modules that run git, neither scanned nor listed: {unlisted}"
    assert stale == [], f"listed modules that no longer run git: {stale}"


def _exempted_call(where: str, name: str, call: ast.Call):
    """The `_NOT_GIT_CALLS` key a call in function `name` of module `where`
    is exempted under, or None: only a call whose argv is a list led by the
    name its entry gives."""
    key = f"{where}::{name}"
    exempt = _NOT_GIT_CALLS.get(key)
    argv = call.args[0] if call.args else None
    if (
        exempt is not None and isinstance(argv, ast.List) and argv.elts
        and isinstance(argv.elts[0], ast.Name) and argv.elts[0].id == exempt[0]
    ):
        return key
    return None


def test_an_exemption_covers_only_a_call_led_by_its_name():
    """In the exempted function, a call whose argv is led by the entry's name
    is exempt, and one led by another name the scan cannot resolve is not;
    the same name in another function of the module is not. RED WHEN the
    exemption widens to every call of the function or of the module."""
    key, (led_by, _why) = next(iter(_NOT_GIT_CALLS.items()))
    where, function = key.split("::")
    source = (
        f"import subprocess\n\n\ndef {function}(other):\n"
        f"    subprocess.run([{led_by}, '-m', 'pip'])\n"
        "    subprocess.run([other, '-m', 'pip'])\n\n\n"
        f"def elsewhere():\n    subprocess.run([{led_by}, '-V'])\n"
    )
    verdicts = {
        (name, call.lineno): _exempted_call(where, name, call)
        for name, call, passes in _module_git_calls(source) if not passes
    }
    assert verdicts == {(function, 5): key, (function, 6): None, ("elsewhere", 10): None}, verdicts


def test_every_resolver_git_call_passes_the_location_free_env():
    """Guard arm: every `run_git` call, and every call of a subprocess
    runner (every public subprocess callable that runs a command,
    `_SUBPROCESS_CALLS`) whose argv runs git or cannot be resolved
    statically, in every memory script and in the shared project-root
    module, passes `env=git_env_without_location()` (or an inline key filter
    of it), by keyword or, for `run_git`, by position.
    The call is found in every scope (`fixtures.identity_git.scopes`: the
    module, class bodies, functions, lambdas and comprehensions), through
    the module's imports (`import subprocess`, `import subprocess as sp`,
    `from subprocess import run [as r]`), called directly or wrapped by
    `functools.partial`. Its argv is read by position or by the runner's
    keyword, and the program is resolved from it whatever its form (a
    string, a list or tuple, a starred splice, a `+` concatenation, a name
    bound in the scope, an enclosing function or the module); an argv that
    cannot be resolved (a call's return value, an imported constant) is
    treated as git, and git named by a path (`/usr/bin/git`) is git. A call
    of an os or asyncio command runner (`_OTHER_RUNNERS`) whose program is
    git or cannot be resolved never passes. A runner used as a value (held
    in a name or a container, passed as an argument) fails closed
    (`_unread_runner_references`). A git call added in those modules in
    any of those forms without the environment fails here, and the census
    above fails a module outside the scan that starts running git.

    A name bound in any other form than a plain assignment (a loop
    target, an unpacking, `with ... as`, a parameter shadowing a constant),
    or that a function rebinds through `global` or `nonlocal`, cannot be
    resolved, and a runner module bound to another name, or star-imported
    (`from subprocess import *`), fails closed with the runners used as
    values.

    NOT COVERED: a runner reached through `getattr`, `exec` or a re-export
    from another module, a runner module passed as an argument or held in a
    container, a runner outside the three modules' own names
    (`asyncio.subprocess.create_subprocess_exec`, an event loop's
    `loop.subprocess_exec`, `pty.spawn`), a list changed by a method call
    (`argv.insert(0, "git")`),
    git reached through a program outside `_WRAPPERS` that runs its
    arguments, with git held where the scan cannot resolve it
    (`["chronic", tool]`),
    and a call of a partial's RESULT that overrides the environment the
    partial bound (the partial itself is checked), which only adversarial
    code would write."""
    missing, counts, unread, exempted = [], {}, [], set()
    for path in _resolver_modules():
        source = path.read_text(encoding="utf-8")
        calls = _module_git_calls(source)
        counts[path.name] = len(calls)
        where = path.relative_to(_PLUGIN).as_posix()
        for name, call, passes in calls:
            if passes:
                continue
            key = _exempted_call(where, name, call)
            if key is not None:
                exempted.add(key)
                continue
            missing.append(f"{where}::{name}:{call.lineno}")
        unread += [f"{where}:{line}" for line in _unread_runner_references(source)]
    for name, floor in _GIT_CALL_FLOORS.items():
        assert counts.get(name, 0) >= floor, (
            f"{name}: found {counts.get(name, 0)} git calls, expected at least {floor}"
        )
    assert missing == [], f"git calls without env=git_env_without_location(): {missing}"
    stale = sorted(set(_NOT_GIT_CALLS) - exempted)
    assert stale == [], f"listed calls that no longer need the exemption: {stale}"
    assert unread == [], f"command runners used as values, where the scan cannot read them: {unread}"


def test_the_scan_resolves_every_argv_form_and_fails_closed():
    """Live control for the guard arm above. Each call in the fixture carries
    the verdict the scan must reach: `ok` (git, with the environment), `bad`
    (git or unresolvable, without it) or `skip` (resolves to another
    program). The expected verdicts are read from those markers, so a form
    the resolver misreads reds here by line. Every resolvable form has a
    non-git twin marked `skip`, because a form the resolver stopped reading
    would fail closed to `bad` and look like a correct git verdict."""
    source = textwrap.dedent("""
        import sys
        import subprocess as sp
        from subprocess import run
        from subprocess import run as launch
        from subprocess import getoutput
        import asyncio
        import os
        import functools
        from functools import partial
        from .git_helpers import run_git
        from shared.git_helpers import run_git as rg
        from shared import git_helpers
        BASE = ["git"]
        FROZEN = ("git",)
        LISTER = ["ls"]
        subprocess.run(["git", "status"])  # bad

        def resolver(args):
            subprocess.run(["git", "rev-parse"], env=git_env_without_location())  # ok
            command = ["git"]
            command += ["rev-parse"]
            subprocess.run(command)  # bad
            subprocess.run(("git", "status"))  # bad
            frozen = ("git", "log")
            subprocess.run(frozen)  # bad
            subprocess.run("git status", shell=True)  # bad
            local = ["git"]
            subprocess.run([*local, "status"])  # bad
            subprocess.run([*BASE, "status"])  # bad
            subprocess.run((*FROZEN, "status"))  # bad
            subprocess.run(["git"] + args)  # bad
            joined = BASE + ["status"]
            alias = joined
            subprocess.run(alias)  # bad
            subprocess.run([] + ["git", "log"])  # bad
            subprocess.run([] + ["ls", "-l"])  # skip
            subprocess.run(() + ("ls", "-l"))  # skip
            subprocess.run(build_argv())  # bad
            subprocess.run(args)  # bad
            subprocess.run(["ls"])  # skip
            subprocess.run("gitk", shell=True)  # skip
            subprocess.run("'git' status", shell=True)  # bad
            subprocess.run('"/usr/bin/git" status', shell=True)  # bad
            subprocess.run("ls 'a b'", shell=True)  # bad
            looped = [sys.executable, "-m", "pip"]
            for looped in (["git", "rev-parse"],):
                subprocess.run(looped)  # bad
            unpacked = ["ls"]
            unpacked, _rest = ["git", "log"], None
            subprocess.run(unpacked)  # bad
            managed = ["ls"]
            with source() as managed:
                subprocess.run(managed)  # bad
            named = ["ls"]
            if (named := ["git", "log"]):
                subprocess.run(named)  # bad
            slotted = ["ls"]
            slotted[0] = "git"
            subprocess.run(slotted)  # bad
            try:
                caught = ["ls"]
            except OSError as caught:
                subprocess.run(caught)  # bad
            [subprocess.run(each) for each in (["git", "log"],)]  # bad
            subprocess.run([sys.executable, "-m", "pip"])  # skip
            listing = ["ls", "-l"]
            subprocess.run(listing + args)  # skip
            subprocess.run(("ls", "-l"))  # skip
            near = ["ls"]
            subprocess.run([*near, "-l"])  # skip
            subprocess.run([*LISTER, "-l"])  # skip
            lister_alias = listing
            subprocess.run(lister_alias)  # skip
            subprocess.run(args=["git", "log"])  # bad
            subprocess.run(args=["ls"])  # skip
            sp.run(["git", "log"])  # bad
            sp.run(["ls"])  # skip
            run(["git", "log"])  # bad
            launch(("git", "log"))  # bad
            subprocess.getoutput("git status")  # bad
            subprocess.getstatusoutput(cmd="git status")  # bad
            subprocess.getoutput("ls -l")  # skip
            subprocess.getstatusoutput(cmd="ls -l")  # skip
            getoutput("git log")  # bad
            subprocess.run(["/usr/bin/git", "log"])  # bad
            subprocess.run(["/usr/bin/gitk"])  # skip
            subprocess.run(["env", "GIT_DIR=x", "git", "status"])  # bad
            subprocess.run(["sudo", "git", "log"])  # bad
            subprocess.run(["timeout", "5", "git", "log"])  # bad
            subprocess.run(["sh", "-c", "git status"])  # bad
            subprocess.run(["sh", "-c", args])  # bad
            subprocess.run(["env"] + args)  # bad
            subprocess.run(["env", "A=1"] + ["git", "log"])  # bad
            subprocess.run(["env", "git", "log"], env=git_env_without_location())  # ok
            subprocess.run(["env", "A=1", "ls"])  # skip
            subprocess.run(["sh", "-c", "ls -l"])  # skip
            os.system("git status")  # bad
            os.system("ls -l")  # skip
            os.popen(args)  # bad
            os.execvp("git", ["git", "log"])  # bad
            os.spawnlp(os.P_WAIT, "git", "git", "log")  # bad
            os.spawnlp(os.P_WAIT, "ls", "ls")  # skip
            asyncio.create_subprocess_exec("git", "log", env=git_env_without_location())  # bad
            functools.partial(os.system, "git status")  # bad
            functools.partial(subprocess.run, ["git", "log"])  # bad
            functools.partial(subprocess.run, ["git", "log"], env=git_env_without_location())  # ok
            functools.partial(subprocess.run, ["ls"])  # skip
            partial(sp.check_output)  # bad
            near = ["ls", "-l"]
            far = ["git", "log"]
            inner = lambda: subprocess.run(near)  # skip
            inner = lambda: subprocess.run(far)  # bad

            run_git(["rev-parse"], env=git_env_without_location())  # ok
            run_git(["rev-parse"], 5, False, git_env_without_location())  # ok
            git_helpers.run_git(["log"], env=git_env_without_location())  # ok
            functools.partial(run_git, ["log"], env=git_env_without_location())  # ok
            run_git(["rev-parse"])  # bad
            run_git(["rev-parse"], 5, False, os.environ)  # bad
            rg(["log"], env=dict(os.environ))  # bad
            functools.partial(run_git, ["log"])  # bad
            tools.run_git(["log"])  # skip

            def nested():
                subprocess.run(near)  # skip
                subprocess.run(far)  # bad

        def shadowing_parameter(LISTER):
            subprocess.run(LISTER)  # bad

            def inner():
                subprocess.run(LISTER)  # bad

        shadowing_lambda = lambda LISTER: subprocess.run(LISTER)  # bad

        def control_no_shadow():
            subprocess.run(LISTER)  # skip

        REBOUND = ["ls"]

        def rebinder():
            global REBOUND
            REBOUND = ["git"]

        def reads_the_rebound_name():
            subprocess.run(REBOUND)  # bad

        lone = lambda: subprocess.run(["git", "status"])  # bad
        listed = [subprocess.run(["git", "status"]) for _ in ()]  # bad

        class Holder:
            CMD = ["ls"]
            probe = lambda: subprocess.run(["git", "status"])  # bad
            listing = subprocess.run(CMD)  # skip

            async def method(self):
                subprocess.run(["git", "status"])  # bad
    """)
    expected = {
        number: line.rsplit("# ", 1)[1]
        for number, line in enumerate(source.splitlines(), start=1)
        if line.rstrip().endswith(("# ok", "# bad", "# skip"))
    }
    seen = {
        call.lineno: ("ok" if passes else "bad")
        for _name, call, passes in _module_git_calls(source)
    }
    assert len(expected) == 92, expected  # every marked fixture line was read
    got = {number: seen.get(number, "skip") for number in expected}
    assert got == expected
    assert sorted(seen) == sorted(n for n, v in expected.items() if v != "skip")


def test_a_runner_used_as_a_value_fails_closed():
    """Live control for `_unread_runner_references`: each fixture line
    carries `unread` (a runner held or passed where the scan cannot read the
    call) or `read` (a call, a partial, an annotation, a non-runner)."""
    source = textwrap.dedent("""
        import os
        import subprocess
        import functools
        from subprocess import run as launch
        from shared.git_helpers import run_git
        from subprocess import *  # unread
        from asyncio.subprocess import *  # unread
        from textwrap import *  # read

        def resolver(argv, proc: subprocess.Popen) -> subprocess.Popen:
            asker = run_git  # unread
            run_git(argv, env=env)  # read
            runner = subprocess.run  # unread
            table = {"run": subprocess.run}  # unread
            list(map(subprocess.check_output, argv))  # unread
            hooks = [launch]  # unread
            shell = os.system  # unread
            sp = subprocess  # unread
            tool: object = os  # unread
            if (loop := asyncio):  # unread
                pass
            def inner(runner=subprocess):  # unread
                pass
            getattr(os, "sep")  # read
            os.getcwd()  # read
            subprocess.run(argv)  # read
            launch(argv)  # read
            functools.partial(subprocess.run, argv)  # read
            os.system("ls")  # read
            subprocess.CompletedProcess  # read
            subprocess.CalledProcessError  # read
            os.path.join("a", "b")  # read
    """)
    expected = {
        number: line.rsplit("# ", 1)[1]
        for number, line in enumerate(source.splitlines(), start=1)
        if line.rstrip().endswith(("# unread", "# read"))
    }
    assert len(expected) == 23, expected
    found = set(_unread_runner_references(source))
    assert {number: ("unread" if number in found else "read") for number in expected} == expected
    assert found <= set(expected), sorted(found - set(expected))


# THE THREE SOURCE SCANNERS GUARD PROPERTIES OVER THE SAME SCRIPTS, so each
# must read the shapes they share the same way. Every target form goes
# through every scope kind; a shape one scanner reads and another misses
# fails here by name.
#
# The targets, one per scanner, in each form more than one scanner reads (an
# import alias and a `functools.partial` wrapper are read by the git and the
# constructor scans; a dict holds no call, so the decline scan has the plain
# form only).
_PARITY_TARGETS = {
    "git call": {
        "plain": ("import subprocess", 'subprocess.run(["git", "status"])'),
        "import alias": ("import subprocess as sp", 'sp.run(["git", "status"])'),
        "partial": (
            "import functools, subprocess",
            'functools.partial(subprocess.run, ["git", "status"])',
        ),
    },
    "reason dict": {
        "plain": (None, '{"reason": "x"}'),
    },
    "positional identity": {
        "plain": (None, '_DetectedIdentity("a", source="b")'),
        "import alias": (
            "from scripts.memory_api import _DetectedIdentity as DI",
            'DI("a", source="b")',
        ),
        "partial": ("import functools", 'functools.partial(_DetectedIdentity, "a")'),
    },
}
# One template per scope the shared helper models: the module, every scope
# kind it derives from the ast module (`SCOPE_KINDS`), and the nestings that
# decide which bindings a scope sees. The target is always the last line.
_PARITY_SCOPES = {
    "Module": "{target}",
    "FunctionDef": "def f():\n    {target}",
    "AsyncFunctionDef": "async def f():\n    {target}",
    "Lambda": "f = lambda: {target}",
    "ClassDef": "class C:\n    {target}",
    "ListComp": "[{target} for _ in ()]",
    "SetComp": "{{{target} for _ in ()}}",
    "DictComp": "{{0: {target} for _ in ()}}",
    "GeneratorExp": "list({target} for _ in ())",
    "nested function": "def f():\n    def g():\n        {target}",
    "lambda in a class body": "class C:\n    f = lambda: {target}",
    "lambda in a function": "def f():\n    g = lambda: {target}",
    "comprehension in a lambda": "f = lambda: [{target} for _ in ()]",
}


def _parity_lines(scanner: str, source: str) -> list:
    tree = ast.parse(source)
    if scanner == "git call":
        return sorted(call.lineno for _name, call, passes in _module_git_calls(source) if not passes)
    if scanner == "reason dict":
        return sorted(line for line, _has_path in reason_dict_sites(tree))
    return positional_constructions(tree, "_DetectedIdentity")


def _parity_cases():
    for scanner, forms in _PARITY_TARGETS.items():
        for form, (header, target) in forms.items():
            for scope, template in _PARITY_SCOPES.items():
                body = template.format(target=target)
                yield scanner, f"{form} / {scope}", f"{header}\n{body}" if header else body


def test_the_parity_scopes_cover_every_scope_kind():
    """Every scope kind the shared helper derives from the ast module has a
    parity template, so a kind a newer Python adds reds here until the
    scanners are shown to read it."""
    kinds = {kind.__name__ for kind in SCOPE_KINDS} | {"Module"}
    assert kinds <= set(_PARITY_SCOPES), sorted(kinds - set(_PARITY_SCOPES))
    assert {"FunctionDef", "Lambda", "ClassDef", "GeneratorExp"} <= kinds  # known-present control


def test_the_three_scanners_read_every_shared_shape_alike():
    """Parity arm: every target form, in every scope (each scope kind and
    the nestings above), is found by its scanner. RED WHEN one scanner stops
    reading a shape the others read."""
    misses = []
    cases = list(_parity_cases())
    for scanner, shape, source in cases:
        last = len(source.splitlines())
        found = _parity_lines(scanner, source)
        if found != [last]:
            misses.append(f"{scanner} / {shape}: found {found}, expected [{last}]")
    forms = sum(len(targets) for targets in _PARITY_TARGETS.values())
    assert len(cases) == forms * len(_PARITY_SCOPES) == 7 * 13
    assert misses == []


def test_the_scan_accepts_only_an_inline_key_filter_of_the_location_free_env():
    """Live control: what the scan accepts besides the bare helper call.

    Only an inline comprehension that FILTERS keys out of
    `git_env_without_location()` passes. Every name-based form is refused,
    including one assigned from the helper, because a later `.update` or a
    rebinding would put GIT_DIR back without the scan seeing it."""
    source = textwrap.dedent("""
        def resolver():
            subprocess.run(["git", "a"], env={
                key: value for key, value in git_env_without_location().items()
                if key != "GIT_CONFIG"})
            subprocess.run(["git", "b"], env={
                k: v for k, v in git_env_without_location().items()})
            env = git_env_without_location()
            subprocess.run(["git", "c"], env=env)
            env = git_env_without_location()
            env.update(os.environ)
            subprocess.run(["git", "d"], env=env)
            env = git_env_without_location()
            env = dict(os.environ)
            subprocess.run(["git", "e"], env=env)
            subprocess.run(["git", "f"], env={
                k: v for k, v in os.environ.items() if k != "GIT_CONFIG"})
            subprocess.run(["git", "g"], env={
                k: "x" for k, v in git_env_without_location().items()})
            subprocess.run(["git", "h"], env={
                k: v for k, v in git_env_without_location().items() if v})
            subprocess.run(["git", "i"], env={
                **git_env_without_location(), "GIT_DIR": "/x"})
            subprocess.run(["git", "j"], env={
                k: v for k, v in git_env_without_location().items()
                for _ in range(1)})
    """)
    calls = list(_git_calls(_function(source, "resolver")))
    verdicts = {call.args[0].elts[1].value: passes for call, passes in calls}
    assert verdicts == {
        "a": True,   # filter out one key
        "b": True,   # no filter at all: a copy of the location-free env
        "c": False,  # a name, even one assigned from the helper
        "d": False,  # a name widened by .update after the helper
        "e": False,  # a name rebound after the helper
        "f": False,  # a filter over os.environ, not the helper
        "g": False,  # values rewritten
        "h": False,  # a filter on the value, not the key
        "i": False,  # a dict display adding a variable
        "j": False,  # a second generator
    }


def test_the_helper_is_recognised_under_its_import_alias():
    """The location-free helper counts however the module imports it: under
    an alias, or as an attribute of an aliased module. A name bound by
    importing another function, the same name imported from another
    module's `project_scope`, and a call with no environment, still fail."""
    source = textwrap.dedent("""
        import subprocess
        import shared.project_scope as scope

        def aliased():
            from shared.project_scope import git_env_without_location as location_free
            subprocess.run(["git", "a"], env=location_free())

        def module_attribute():
            subprocess.run(["git", "b"], env=scope.git_env_without_location())

        def another_function():
            from shared.project_scope import unknown_root_reason as wrong
            subprocess.run(["git", "c"], env=wrong())

        def no_environment():
            subprocess.run(["git", "d"])

        def same_name_from_another_module():
            from vendor.project_scope import git_env_without_location as impostor
            subprocess.run(["git", "e"], env=impostor())
    """)
    verdicts = {
        call.args[0].elts[1].value: passes
        for _name, call, passes in _module_git_calls(source)
    }
    assert verdicts == {"a": True, "b": True, "c": False, "d": False, "e": False}, verdicts


# THE SHARED SCOPE HELPER DECIDES WHAT EVERY SCANNER SEES. Its scope kinds are
# checked against the compiler's own scope table (`symtable`), over every
# script the scanners read and every parity source.
# The symtable kinds that hold statements a scanner reads. The others a
# Python 3.12+ compiler emits ("type alias", "type parameters", "TypeVar
# bound", "annotation") hold only annotations and type parameters.
_STATEMENT_TABLES = {"function", "class"}


def _scope_sources():
    for path in _flat_python_files(_PLUGIN / _SCRIPTS_DIR):
        yield f"{_SCRIPTS_DIR}/{path.name}", path.read_text(encoding="utf-8")
    for scanner, shape, source in _parity_cases():
        yield f"parity {scanner} / {shape}", source


def _symtable_scopes(table):
    for child in table.get_children():
        if str(child.get_type()) in _STATEMENT_TABLES:
            yield str(child.get_type()), child.get_lineno()
        yield from _symtable_scopes(child)


def test_every_node_is_in_exactly_one_scope():
    """Every node of every scanned tree is in exactly one scope the shared
    helper yields, so no scanner can skip a region of the code."""
    problems = []
    for label, source in _scope_sources():
        tree = ast.parse(source)
        # Counted, not collected into a set: the parser shares one Load and
        # one Store instance across the tree, so ids repeat in ast.walk too.
        yielded = collections.Counter(
            id(node) for nodes, _bindings in scopes(tree) for node in nodes
        )
        if yielded != collections.Counter(id(node) for node in ast.walk(tree)):
            problems.append(label)
    assert problems == []


def _compiler_scopes_not_yielded(label: str, source: str, reader=scopes) -> list:
    """The compiler's scopes of `source` that `reader` does not yield, as
    `label: kind at line N`. Counted, not collected into a set: two scopes
    that open on one line are two scopes."""
    import symtable

    owners = collections.Counter(
        ("class" if isinstance(nodes[0], ast.ClassDef) else "function", nodes[0].lineno)
        for nodes, _bindings in reader(ast.parse(source))
        if not isinstance(nodes[0], ast.Module)
    )
    compiled = collections.Counter(_symtable_scopes(symtable.symtable(source, label, "exec")))
    return [
        f"{label}: {kind} at line {line}"
        for kind, line in sorted((compiled - owners).elements())
    ]


def test_every_compiler_scope_is_a_yielded_scope():
    """Every function, lambda, class and generator scope the compiler builds
    (`symtable`) is a scope the shared helper yields, at the same line. A
    scope kind the helper skips, or a newer Python adds, fails here."""
    missing = []
    for label, source in _scope_sources():
        missing += _compiler_scopes_not_yielded(label, source)
    assert missing == []


def test_a_scope_missed_beside_another_on_its_line_is_reported():
    """Two lambdas open on one line. RED WHEN a reader that yields only one
    of them passes because the two share a kind and a line."""
    source = "pair = lambda: (lambda: 1)\n"
    assert _compiler_scopes_not_yielded("two on a line", source) == []  # control
    one_short = lambda tree: list(scopes(tree))[:-1]  # noqa: E731
    assert _compiler_scopes_not_yielded("two on a line", source, one_short) == [
        "two on a line: function at line 1"
    ]


def test_the_subprocess_runners_are_read_from_the_module():
    """The git arm's runners are every public subprocess callable except
    exception classes and `_NOT_A_COMMAND`; an exclusion the module no
    longer has, or a runner whose command is not taken as `args` or `cmd`
    (a callable that is no runner, whose first parameter is something else),
    fails here."""
    assert set(_NOT_A_COMMAND) <= set(subprocess.__all__)
    assert {"run", "Popen", "getoutput"} <= set(_SUBPROCESS_CALLS)  # known-present control
    command_names = {"args", "cmd"}
    assert {name: keyword for name, keyword in _SUBPROCESS_CALLS.items() if keyword not in command_names} == {}
    # Control: a public callable that runs nothing takes no command, so it would fail.
    assert _argv_keyword(subprocess.list2cmdline) not in command_names


@pytest.mark.parametrize(("command", "program"), [
    ("ls -l", "ls"),
    ("git status", "git"),
    ("cd /d && git status", "git"),
    ("env GIT_DIR=x git status", "git"),
    ("cd /d && make", None),
    ("echo $(whoami)", None),
    ("", None),
    ("'git' status", "git"),
    ('"/usr/bin/git" log', "git"),
    ("ls 'a b'", None),
    ("l\\s -l", None),
])
def test_a_shell_string_is_read_fail_closed(command, program):
    """Control rows for `_program` on a `shell=True` string: one naming git
    anywhere is git, one holding a shell operator is unresolved, and only a
    plain command names its first word. A quoted or escaped word is one the
    shell rewrites: git under its quotes is git, and anything else quoted is
    unresolved. RED WHEN `cd D && git status` reads as `cd`, or `'git'
    status` reads as another program."""
    assert _program(ast.Constant(command), {}) == program
