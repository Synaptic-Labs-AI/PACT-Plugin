"""Strict tracked-file enumeration for test oracles.

The caller chooses whether deleted index entries stay visible. The git index is
the oracle whenever git can answer for this tree. The filesystem fallback is
for gitless exports only — a checkout-free copy nested inside an unrelated
repository counts as one when that repository tracks nothing under it — and it
refuses a ``.git`` entry at or above the root when git is unavailable. A
repository query failure never widens the population to untracked files, and
the fallback never enumerates a path that resolves outside the root.

ACCEPTED BOUNDARY: git cannot tell a checkout-free copy from a directory inside
a tracked repository when that repository has no entry anywhere under the
directory, so such a directory also takes the filesystem fallback. Do not
narrow the test to the work-tree top: a tracked subdirectory must keep its
index answer.

The boundary's cost is a PARTIAL overlap: an enclosing repository that tracks a
strict subset under the copy (a dotfiles repo pinning one plugin file) makes
ls-files non-empty, so the population IS that subset — a wrong answer rather
than a refusal. The known-member control and the consumers' expected-count
oracles are what catch it downstream.
"""

import os
import subprocess
from pathlib import Path, PurePosixPath

# The six plugin directories whose tracked Markdown an LLM loads as shipped
# instruction. Four load with the session (agents, commands, protocols,
# skills); reference and templates are opened on demand, one hop from an
# instruction. Five censuses derive from this tuple: the retirement pin's,
# the scrub pin's, the leaf pin's, the prose-root gate's and the test-run
# scope census's glob list. Other tests keep lists of their own.
LLM_LOADED_DIRECTORY_NAMES = (
    "agents", "commands", "protocols", "reference", "skills", "templates",
)

# Where each surface's Markdown sits. Every surface but skills/ is a flat
# directory.
_SURFACE_GLOB_TAILS = {
    "skills": (
        "*/SKILL.md",
        # A skill's references/ files are opened on demand rather than
        # auto-loaded, but they still instruct the agent that opens them, so
        # an unscoped demand there is the same defect one hop later.
        "*/references/*.md",
        # Every other markdown a skill dir carries (pattern catalogs,
        # function tables, per-skill READMEs) is one opened-file hop from its
        # SKILL.md, and the plugin-root reference/ and templates/ files are
        # opened the same way — an unscoped demand there instructs the same
        # reader.
        "*/*.md",
    )
}
SURFACE_GLOBS = tuple(
    f"{directory}/{tail}"
    for directory in LLM_LOADED_DIRECTORY_NAMES
    for tail in _SURFACE_GLOB_TAILS.get(directory, ("*.md",))
)


def _git(repo_root, *args):
    try:
        return subprocess.run(
            ["git", *args],
            cwd=repo_root,
            capture_output=True,
            text=True,
            # Filenames are bytes on POSIX; a strict UTF-8 decode would crash on
            # a non-UTF-8 name instead of enumerating it. surrogateescape keeps
            # the round trip to Path exact.
            encoding="utf-8",
            errors="surrogateescape",
            check=False,
        )
    except FileNotFoundError as exc:
        if exc.filename == "git":
            return None
        raise


def _outside_repository(repo_root):
    """True only when git positively reports no enclosing repository."""
    probe = _git(repo_root, "rev-parse", "--is-inside-work-tree")
    return (
        probe is None
        or probe.returncode != 0
        and probe.stderr.startswith("fatal: not a git repository ")
    )


def _inside_git_worktree(repo_root):
    """True when a .git entry exists at or above the root.

    An absent git binary and a gitless export are indistinguishable from the
    probe alone; this is the evidence that separates them, so a checkout with
    git stripped from PATH cannot silently fall back to a filesystem walk.
    ``lexists`` rather than ``exists``: a dangling ``.git`` symlink is still a
    checkout marker, and following it would misreport a broken checkout as a
    gitless export.
    """
    return any(os.path.lexists(candidate / ".git")
               for candidate in (repo_root, *repo_root.parents))


def _glob_literal(text):
    """Escape pathspec-glob metacharacters so a literal directory stays literal."""
    for token in ("\\", "*", "?", "["):
        text = text.replace(token, "\\" + token)
    return text


def _nonblank(value, kind):
    """Refuse a directory or pattern that is blank or not a string.

    The refusal comes before git is asked: a default for such a value would
    answer for the whole repository.
    """
    if not isinstance(value, str) or not value.strip():
        raise AssertionError(
            f"empty tracked population: {value!r} names no {kind}")


def _pathspec(relative, pattern):
    """The git pathspec for one literal directory, optionally globbed inside it."""
    if pattern is None:
        return f":(literal){relative}"
    return f":(glob){_glob_literal(str(relative))}/{pattern}"


def _toplevel(repo_root):
    """The work-tree root git reports, or None when git cannot name one."""
    probe = _git(repo_root, "rev-parse", "--show-toplevel")
    if probe is None or probe.returncode != 0:
        return None
    reported = probe.stdout.strip()
    return Path(reported) if reported else None


def _copy_inside_unrelated_repository(repo_root):
    """True when git's enclosing repository tracks nothing under this root.

    A checkout-free copy nested inside an unrelated repository (a dotfiles repo
    containing ``~/.claude``) makes ``git ls-files`` succeed against the OUTER
    index instead of reporting no repository. When that index holds no entry
    under the caller's root, the enclosing repository says nothing about this
    tree, so the copy is the documented gitless export. A root that is itself
    the work-tree top, or a tracked subdirectory, keeps its index answer.
    """
    toplevel = _toplevel(repo_root)
    if toplevel is None or toplevel.resolve() == repo_root.resolve():
        return False
    under_root = _git(repo_root, "ls-files", "-z", "--", ":(literal).")
    return (under_root is not None and under_root.returncode == 0
            and not under_root.stdout.strip())


def _filesystem_population(repo_root, root, pattern):
    """Enumerate a gitless export, refusing any path that escapes the root."""
    resolved_root = repo_root.resolve()
    resolved_start = root.resolve()
    if (resolved_start != resolved_root
            and not resolved_start.is_relative_to(resolved_root)):
        raise AssertionError(
            f"the gitless fallback start point escapes the repository: "
            f"{root} resolves to {resolved_start}, outside {resolved_root}")
    # ``Path.glob("**")`` yields only directories, so a bare ``**`` pattern
    # would enumerate nothing and raise as an empty population.
    candidates = (root.rglob("*")
                  if pattern is None or PurePosixPath(pattern) == PurePosixPath("**")
                  else root.glob(pattern))
    files = []
    for path in candidates:
        if not path.is_file():
            continue
        resolved = path.resolve()
        if (resolved != resolved_root
                and not resolved.is_relative_to(resolved_root)):
            raise AssertionError(
                f"the gitless fallback enumerated {path}, which resolves to "
                f"{resolved}, outside the repository root {resolved_root}")
        files.append(path)
    return files


def _tracked_population(repo_root, root, relative, pattern,
                        keep_deleted):
    """The git-index population, or the gitless export fallback."""
    pathspec = _pathspec(relative, pattern)
    result = _git(repo_root, "ls-files", "-z", "--", pathspec)
    if result is not None and result.returncode == 0:
        files = [
            root / PurePosixPath(entry).relative_to(relative)
            for entry in result.stdout.split("\0")
            if entry
        ]
        if files or not _copy_inside_unrelated_repository(repo_root):
            if not keep_deleted:
                files = [path for path in files if path.is_file()]
            return files, "git index"
        # The enclosing repository tracks nothing under this root, so its
        # index cannot answer for this tree: the copy is the gitless export.
        return _filesystem_population(repo_root, root, pattern), (
            "gitless filesystem fallback")
    if result is None or _outside_repository(repo_root):
        if _inside_git_worktree(repo_root):
            raise AssertionError(
                f"git is unavailable for {repo_root} but a .git entry exists at or "
                "above it; refusing the filesystem fallback because it cannot tell "
                "tracked from untracked files.")
        return _filesystem_population(repo_root, root, pattern), (
            "gitless filesystem fallback")
    raise AssertionError(
        f"git ls-files failed for {pathspec!r} under {repo_root}: "
        f"status {result.returncode}, stderr {result.stderr.strip()!r}. "
        "Refusing to widen the population with a filesystem fallback."
    )


def tracked_files(repo_root, relative_dir, pattern=None, *, known_member=None,
                  keep_deleted=False, allow_empty=False):
    """Return one nonempty, sorted tracked population or raise AssertionError.

    ``relative_dir`` and ``pattern`` are repository-relative and may not escape
    the root. ``relative_dir`` must be a non-blank string and ``pattern`` a
    non-blank string or None; anything else is refused before git is asked,
    because a default for it would answer for the whole repository. With no
    pattern, the whole directory is recursive. Git-index entries are retained
    after deletion only when ``keep_deleted`` is true; fallback always
    enumerates files that currently exist.
    """
    _nonblank(relative_dir, "directory")
    relative = PurePosixPath(relative_dir)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError(f"relative_dir escapes the repository: {relative_dir!r}")
    if pattern is not None:
        _nonblank(pattern, "pattern")
        glob = PurePosixPath(pattern)
        if glob.is_absolute() or ".." in glob.parts:
            raise ValueError(f"pattern escapes the repository: {pattern!r}")
    pathspec = str(relative) if pattern is None else f"{relative}/{pattern}"
    # Absolute so the .git marker walk and the work-tree comparison see every
    # ancestor: the parents of a relative path stop at the process cwd.
    repo_root = Path(os.path.abspath(repo_root))
    if not repo_root.is_dir():
        raise AssertionError(f"repository root is not a directory: {repo_root}")
    files, source = _tracked_population(
        repo_root, repo_root / Path(relative), relative, pattern,
        keep_deleted)
    if not files and not allow_empty:
        raise AssertionError(f"empty tracked population for {pathspec!r} from {source}")
    if known_member is not None:
        member = Path(known_member)
        if not member.is_absolute():
            member = repo_root / member
        # Normalize to an absolute path WITHOUT resolving symlinks: resolve()
        # would let an untracked symlink pointing at a tracked file satisfy the
        # control, and abspath also makes a relative root comparable to an
        # absolute member without touching the filesystem.
        if Path(os.path.abspath(member)) not in {
                Path(os.path.abspath(path)) for path in files}:
            raise AssertionError(f"known member missing: {known_member}")
    return sorted(files)


def tracked_glob(repo, pattern, known_member=None, *, keep_deleted=False,
                 allow_empty=False):
    """Split a repository-relative glob at its first wildcard segment.

    A pattern that is blank or not a string names no path: it is refused
    before git is asked, as a blank directory is in ``tracked_files``.
    """
    _nonblank(pattern, "pattern")
    parts = PurePosixPath(pattern).parts
    split = next(
        (index for index, part in enumerate(parts)
         if any(token in part for token in "*?[")),
        len(parts),
    )
    relative_dir = "/".join(parts[:split]) or "."
    glob = "/".join(parts[split:]) or None
    return tracked_files(
        repo, relative_dir, glob,
        known_member=known_member, keep_deleted=keep_deleted,
        allow_empty=allow_empty,
    )


def tracked_union(repo_root, relative_dirs, pattern=None, *, keep_deleted=False):
    """``tracked_files`` for each of several directories, from ONE index query.

    The per-directory contract holds: a directory with no tracked file raises
    the same ``empty tracked population`` refusal, and so does one whose
    tracked files are all deleted in the work tree, unless ``keep_deleted`` is
    true. A tree git cannot answer for (a gitless export, an unreadable index)
    falls back to one ``tracked_files`` call per directory. Asking for no
    directory at all is refused up front: with no pathspec, git would answer
    for the whole repository. So is an entry or pattern that is blank or not a
    string: left alone, a falsy one became a pathspec for the whole repository,
    a whitespace-only one reached git, and any other raised from the path
    parser. The directories come as a collection: a bare string would be read
    character by character, so it is refused the same way, and so is any
    empty one, an iterator included. An entry may name a file as well as a
    directory: the union answers it where ``tracked_files`` does.
    """
    repo_root = Path(os.path.abspath(repo_root))
    if not repo_root.is_dir():
        raise AssertionError(f"repository root is not a directory: {repo_root}")
    if isinstance(relative_dirs, str):
        raise AssertionError(
            f"empty tracked population: {relative_dirs!r} is one directory, "
            "not a list of them")
    # An empty iterator is truthy; taken as it came, it reached git with no
    # pathspec and came back as no file. None is not iterable, so it is
    # materialized to nothing.
    relative_dirs = tuple(relative_dirs) if relative_dirs else ()
    if not relative_dirs:
        raise AssertionError(
            "empty tracked population: no directory was asked for")
    relatives = []
    for relative_dir in relative_dirs:
        _nonblank(relative_dir, "directory")
        relative = PurePosixPath(relative_dir)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError(f"relative_dir escapes the repository: {relative_dir!r}")
        relatives.append(relative)
    if pattern is not None:
        _nonblank(pattern, "pattern")
        glob = PurePosixPath(pattern)
        if glob.is_absolute() or ".." in glob.parts:
            raise ValueError(f"pattern escapes the repository: {pattern!r}")

    def per_directory():
        return sorted({
            path
            for relative in relatives
            for path in tracked_files(
                repo_root, str(relative), pattern, keep_deleted=keep_deleted)
        })

    pathspecs = [_pathspec(relative, pattern) for relative in relatives]
    result = _git(repo_root, "ls-files", "-z", "--", *pathspecs)
    if result is None or result.returncode != 0:
        return per_directory()
    entries = [entry for entry in result.stdout.split("\0") if entry]
    if not entries:
        # an empty answer is a layout gap only for a checkout-free copy
        # nested in an unrelated repository; anywhere else it is a refusal
        if _copy_inside_unrelated_repository(repo_root):
            return per_directory()
        raise AssertionError(
            f"empty tracked population for {pathspecs!r} from git index")
    files = set()
    for relative, pathspec in zip(relatives, pathspecs, strict=True):
        prefix = "" if str(relative) == "." else f"{relative}/"
        present = []
        listed = False
        # The slash marks a directory's entries; an entry equal to the request
        # is a file, which the single query answers too.
        for entry in entries:
            if not entry.startswith(prefix) and entry != str(relative):
                continue
            listed = True
            path = repo_root / PurePosixPath(entry)
            if keep_deleted or path.is_file():
                present.append(path)
        if not present:
            why = ("" if not listed
                   else ": every tracked file is deleted in the work tree")
            raise AssertionError(
                f"empty tracked population for {pathspec!r}{why}")
        files.update(present)
    return sorted(files)
