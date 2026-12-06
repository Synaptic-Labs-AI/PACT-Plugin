"""The legacy-bucket ownership rule, row by row, through every consumer.

Location: pact-plugin/tests/test_legacy_ownership_matrix.py
Summary: each row of the ownership decision matrix builds real git checkouts
in tmp, seeds one legacy bucket named like the project folder, and runs every
consumer of the bucket's verdict: the read scope (`list`), `project-id show`,
the defaulted `project-id rekey` and the save. A canonical scope (the
repository has an origin, so the bucket is its legacy candidate) is judged
by the rule. A folder-name scope (no portable origin, so the bucket is the
session's own id) is never judged: every row also checks that it reads and
saves its own bucket, as before this change. Then the structural arms.
Used by: the test suite; no production code imports it.
"""

from __future__ import annotations

import ast
import json
import logging
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from fixtures.identity_git import (
    assert_outside_repository,
    make_repo,
    make_worktree,
    run_git,
    seed_session_evidence,
)
from scripts.database import db_connection, ensure_initialized, sqlite3

from scripts import memory_api

B = "widget"
REMOTE = f"https://github.com/o/{B}.git"
CANONICAL = f"github.com/o/{B}"
MEMORY_ID = "a" * 32


# ---------------------------------------------------------------------------
# Fixture plumbing
# ---------------------------------------------------------------------------


@dataclass
class Layout:
    """One row's world: the checkout the session runs in, the store, and what
    the bucket holds."""

    root: Path
    store: Path
    files: list = field(default_factory=list)
    sessions: dict = field(default_factory=dict)  # session id -> recorded dir, or None
    memories: list | None = None  # (memory id, session id); None = one memory by the first session
    bucket: str = B
    canonical_id: str = CANONICAL  # the id the checkout's origin names


def _fresh() -> None:
    for name in ("_LEGACY_SCOPE_CACHE", "_EXCLUSION_WARNED", "_UNPROVEN_WARNED", "_CASE_VARIANT_WARNED"):
        getattr(memory_api, name).clear()
    memory_api._PRUNED_SESSION_INDEX.clear()


def _config(tmp_path: Path) -> Path:
    return tmp_path / "home" / ".claude"


def _seed(layout: Layout) -> None:
    memories = layout.memories
    if memories is None:
        memories = [(MEMORY_ID, next(iter(layout.sessions), "unrecorded"))]
    with db_connection(layout.store) as conn:
        ensure_initialized(conn)
        for memory_id, session_id in memories:
            conn.execute(
                "INSERT INTO memories (id, context, project_id, session_id, created_at, updated_at) "
                "VALUES (?, 'legacy row', ?, ?, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')",
                (memory_id, layout.bucket, session_id),
            )
        for index, path in enumerate(layout.files):
            conn.execute(
                "INSERT INTO files (id, path, project_id) VALUES (?, ?, ?)",
                (f"file-{index}", str(path), layout.bucket),
            )
        conn.commit()


def _repo(path: Path, canonical: bool) -> Path:
    return make_repo(path, remote=REMOTE if canonical else None)


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x\n", encoding="utf-8")
    return path


def _other_checkout(tmp_path: Path) -> Path:
    other = make_repo(tmp_path / "other" / B)
    _touch(other / "src.py")
    return other


def _session_at(tmp_path: Path, directory: Path, session_id: str) -> None:
    seed_session_evidence(_config(tmp_path), directory, session_id)


def _cli(argv, capfd):
    """Run the CLI in process; return (exit code, envelope)."""
    from scripts.cli import main

    _fresh()
    with pytest.raises(SystemExit) as exit_info:
        main(argv)
    captured = capfd.readouterr()
    stream = captured.out if exit_info.value.code == 0 else captured.err
    return exit_info.value.code, json.loads(stream)


@dataclass
class Observed:
    read: bool
    legacy_scope: dict | None
    rekey_code: int | None
    rekey_envelope: dict | None
    candidates: list | None
    save_code: int
    save_envelope: dict
    warnings: str


def _run_consumers(layout: Layout, monkeypatch, capfd, caplog, *, rekey: bool) -> Observed:
    monkeypatch.chdir(layout.root)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    store = ["--db-path", str(layout.store)]
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        code, listed = _cli(["list", *store], capfd)
        assert code == 0, listed
        read = any(row.get("id") == MEMORY_ID for row in listed["result"])
        code, shown = _cli(["project-id", "show", *store], capfd)
        assert code == 0, shown
        legacy_scope = shown["result"].get("legacy_scope")
        rekey_code = rekey_envelope = candidates = None
        if rekey:
            rekey_code, rekey_envelope = _cli(["project-id", "rekey", f"--from={layout.bucket}", *store], capfd)
            code, listed_candidates = _cli(["project-id", "rekey", "--candidates", *store], capfd)
            assert code == 0, listed_candidates
            candidates = listed_candidates["result"]["candidates"]
        save_code, saved = _cli(["save", json.dumps({"context": "new"}), *store], capfd)
    return Observed(read, legacy_scope, rekey_code, rekey_envelope, candidates, save_code, saved, caplog.text)


def _saved_bucket(layout: Layout) -> list:
    """The bucket of the row the save wrote, read back from the store."""
    with sqlite3.connect(str(layout.store)) as conn:
        return conn.execute("SELECT project_id FROM memories WHERE context = 'new'").fetchall()


def _state(legacy_scope: dict | None) -> str | None:
    """The record's one state: verified, included_unverified, unproven or excluded."""
    if not legacy_scope or not legacy_scope.get("candidate"):
        return None
    if legacy_scope["included"]:
        return "verified" if legacy_scope["verified"] else "included_unverified"
    return "excluded" if legacy_scope["excluded"] else "unproven"


# ---------------------------------------------------------------------------
# The rows. Each builder makes its world for one scope kind.
# ---------------------------------------------------------------------------


def row_1(tmp_path, canonical):
    root = _repo(tmp_path / "work" / B, canonical)
    return Layout(root, tmp_path / "store.db", files=[_touch(root / "src.py")])


def row_2(tmp_path, canonical):
    root = _repo(tmp_path / "work" / B, canonical)
    worktree = make_worktree(root, tmp_path / "wt" / B)
    return Layout(root, tmp_path / "store.db", files=[_touch(worktree / "src.py")])


def row_3(tmp_path, canonical):
    root = _repo(tmp_path / "work" / B, canonical)
    return Layout(root, tmp_path / "store.db", files=[_other_checkout(tmp_path) / "src.py"])


def row_4(tmp_path, canonical):
    root = _repo(tmp_path / "work" / B, canonical)
    return Layout(
        root, tmp_path / "store.db",
        files=[_touch(root / "src.py"), _other_checkout(tmp_path) / "src.py"],
    )


def row_5(tmp_path, canonical):
    root = _repo(tmp_path / "work" / B, canonical)
    return Layout(root, tmp_path / "store.db", files=[_touch(tmp_path / "etc_like" / "x.conf")])


def row_6(tmp_path, canonical):
    layout = row_5(tmp_path, canonical)
    _session_at(tmp_path, layout.root, "here")
    layout.sessions["here"] = layout.root
    return layout


def _home_repo(tmp_path, canonical):
    """A $HOME-style dotfiles repository that encloses the project root."""
    user = make_repo(tmp_path / "user")
    root = _repo(user / "projects" / B, canonical)
    return user, root


def row_7(tmp_path, canonical):
    user, root = _home_repo(tmp_path, canonical)
    return Layout(
        root, tmp_path / "store.db",
        files=[_touch(user / "notes" / "n.txt"), _touch(root / "src.py")],
    )


def row_8(tmp_path, canonical):
    root = _repo(tmp_path / "work" / B, canonical)
    nested = make_repo(root / "vendor" / "lib")
    return Layout(root, tmp_path / "store.db", files=[_touch(nested / "a.py")])


def row_9(tmp_path, canonical):
    root = _repo(tmp_path / "work" / B, canonical)
    source = make_repo(tmp_path / "libsrc")
    run_git("-c", "protocol.file.allow=always", "submodule", "add", "-q", str(source), "sub", cwd=root)
    run_git("commit", "-qm", "add submodule", cwd=root)
    return Layout(root, tmp_path / "store.db", files=[_touch(root / "sub" / "a.py")])


def row_10(tmp_path, canonical):
    root = _repo(tmp_path / "work" / B, canonical)
    return Layout(root, tmp_path / "store.db", files=[_other_checkout(tmp_path) / "gone.py"])


def row_11(tmp_path, canonical):
    root = _repo(tmp_path / "work" / B, canonical)
    return Layout(root, tmp_path / "store.db", files=[str(tmp_path / "nul\x00row.py")])


def row_12(tmp_path, canonical):
    root = _repo(tmp_path / "work" / B, canonical)
    return Layout(root, tmp_path / "store.db", files=["src/rel.py"])


def row_13(tmp_path, canonical):
    layout = row_12(tmp_path, canonical)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    _session_at(tmp_path, elsewhere, "far")
    layout.sessions["far"] = elsewhere
    return layout


def row_14(tmp_path, canonical):
    layout = row_12(tmp_path, canonical)
    worktree = make_worktree(layout.root, tmp_path / "wt" / "gone")
    _session_at(tmp_path, worktree, "wts")
    run_git("worktree", "remove", "--force", str(worktree), cwd=layout.root)
    layout.sessions["wts"] = None
    return layout


def row_15(tmp_path, canonical):
    layout = row_1(tmp_path, canonical)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    _session_at(tmp_path, elsewhere, "far")
    layout.sessions["far"] = elsewhere
    return layout


def row_16(tmp_path, canonical):
    root = _repo(tmp_path / "work" / B, canonical)
    return Layout(root, tmp_path / "store.db", memories=[])


def row_17(tmp_path, canonical):
    """A non-git folder named like the bucket that is marked as a project
    (it holds `.claude`): a marked folder is a rival."""
    root = _repo(tmp_path / "work" / B, canonical)
    (tmp_path / "data" / B / ".claude").mkdir(parents=True)
    return Layout(root, tmp_path / "store.db", files=[_touch(tmp_path / "data" / B / "x.py")])


def row_18(tmp_path, canonical):
    victim = make_repo(tmp_path / "v" / B)
    root = _repo(victim / "vendor" / B, canonical)
    return Layout(root, tmp_path / "store.db", files=[_touch(victim / "src.py")])


def row_19(tmp_path, canonical):
    user, root = _home_repo(tmp_path, canonical)
    return Layout(
        root, tmp_path / "store.db",
        files=[
            _touch(root / "src.py"),
            _touch(tmp_path / "etc_like" / "x.conf"),
            _touch(user / ".config" / "app.conf"),
        ],
    )


def row_21(tmp_path, canonical):
    """A row whose path IS another checkout's root (a tracked "." or project
    directory stores exactly that) beside a row under this root: that
    checkout's own `.git` sits in the row's directory, not above it. The
    checkout carries the bucket's name, so it is a rival."""
    root = _repo(tmp_path / "work" / B, canonical)
    rival = make_repo(tmp_path / "rival" / B)
    return Layout(root, tmp_path / "store.db", files=[_touch(root / "src.py"), rival])


def row_22(tmp_path, canonical):
    """Row 21's checkout-root row alone: positive foreign evidence, no own."""
    root = _repo(tmp_path / "work" / B, canonical)
    return Layout(root, tmp_path / "store.db", files=[make_repo(tmp_path / "rival" / B)])


def row_21n(tmp_path, canonical):
    """Row 21 with the other checkout NOT named like the bucket: a cross-
    reference to another project, neutral (another checkout is a rival only
    when its pre-change name is the bucket's), so the row under the root
    still verifies."""
    root = _repo(tmp_path / "work" / B, canonical)
    other = make_repo(tmp_path / "rival" / "proj")
    return Layout(root, tmp_path / "store.db", files=[_touch(root / "src.py"), other])


def row_22n(tmp_path, canonical):
    """Row 21n's cross-reference row alone: neutral, so no evidence either way."""
    root = _repo(tmp_path / "work" / B, canonical)
    return Layout(root, tmp_path / "store.db", files=[make_repo(tmp_path / "rival" / "proj")])


def _separate_git_dir_rival(tmp_path):
    """A rival checkout named like the bucket whose git dir lives elsewhere
    (`--separate-git-dir`): its pre-change name is the git dir's parent
    ('store'), not B, but its folder-name id is B."""
    rival = tmp_path / "rival" / B
    (tmp_path / "store").mkdir()
    run_git("init", "-q", f"--separate-git-dir={tmp_path / 'store' / 'dotgit'}", str(rival), cwd=tmp_path)
    return _touch(rival / "src.py")


def row_separategitdir(tmp_path, canonical):
    """The separate-git-dir rival beside a row under this root."""
    root = _repo(tmp_path / "work" / B, canonical)
    return Layout(root, tmp_path / "store.db", files=[_touch(root / "src.py"), _separate_git_dir_rival(tmp_path)])


def row_separategitdir_alone(tmp_path, canonical):
    """The separate-git-dir rival's row alone."""
    root = _repo(tmp_path / "work" / B, canonical)
    return Layout(root, tmp_path / "store.db", files=[_separate_git_dir_rival(tmp_path)])


def row_dangling(tmp_path, canonical):
    """A rival named like the bucket whose `.git` FILE names a git dir that no
    longer exists: its pre-change name is not B, but its folder-name id is,
    so it stays a rival."""
    root = _repo(tmp_path / "work" / B, canonical)
    rival = tmp_path / "rival" / B
    rival.mkdir(parents=True)
    (rival / ".git").write_text(f"gitdir: {tmp_path / 'gone' / 'dotgit'}\n", encoding="utf-8")
    return Layout(root, tmp_path / "store.db", files=[_touch(rival / "src.py")])


def _clone(tmp_path, remote):
    """Another clone named like the bucket, at another path, with `remote`."""
    clone = make_repo(tmp_path / "clone" / B, remote=remote)
    return _touch(clone / "src.py")


def row_sib(tmp_path, canonical):
    """A same-origin sibling clone's row beside a row under this root: the
    sibling resolves to this session's canonical id, so it is the same owner
    and no rival; the root's row verifies."""
    root = _repo(tmp_path / "work" / B, canonical)
    return Layout(root, tmp_path / "store.db", files=[_touch(root / "src.py"), _clone(tmp_path, REMOTE)])


def row_sibclaude(tmp_path, canonical):
    """The same-origin sibling carries a `.claude` folder, as a PACT project
    does: it is still the same owner, not a rival project folder."""
    root = _repo(tmp_path / "work" / B, canonical)
    row = _clone(tmp_path, REMOTE)
    (row.parent / ".claude").mkdir()
    return Layout(root, tmp_path / "store.db", files=[_touch(root / "src.py"), row])


def row_sibalone(tmp_path, canonical):
    """The same-origin sibling's row alone: not foreign, so no evidence either way."""
    root = _repo(tmp_path / "work" / B, canonical)
    return Layout(root, tmp_path / "store.db", files=[_clone(tmp_path, REMOTE)])


def row_sibsession(tmp_path, canonical):
    """A memory whose session is recorded at the same-origin sibling: that
    session is not elsewhere, so the bucket is not excluded."""
    root = _repo(tmp_path / "work" / B, canonical)
    sibling = make_repo(tmp_path / "clone" / B, remote=REMOTE)
    _session_at(tmp_path, sibling, "s-sibling")
    return Layout(root, tmp_path / "store.db", sessions={"s-sibling": sibling})


def row_sibother(tmp_path, canonical):
    """A clone named like the bucket with a DIFFERENT origin stays a rival."""
    root = _repo(tmp_path / "work" / B, canonical)
    return Layout(
        root, tmp_path / "store.db",
        files=[_touch(root / "src.py"), _clone(tmp_path, f"https://github.com/x/{B}.git")],
    )


def row_sibunread(tmp_path, canonical):
    """A clone named like the bucket whose identity cannot be resolved (an
    origin no id can represent) stays a rival: fail closed."""
    root = _repo(tmp_path / "work" / B, canonical)
    return Layout(
        root, tmp_path / "store.db",
        files=[_touch(root / "src.py"), _clone(tmp_path, "https://host.example/own%ZZr/repo")],
    )


# (row, canonical expectation, folder-name expectation). No folder-name id is
# judged: its column always reads and saves its own bucket. An expectation is
# (read, state, reason, rekey_or_save) where rekey_or_save is "ok" or
# "refused"; None means the row has no expectation for that scope.
VERIFIED = (True, "verified", None, "ok")
NO_SESSION = (False, "unproven", "no_session", "refused")
FOLDER_OK = (True, None, None, "ok")
ROWS = [
    (row_1, VERIFIED, FOLDER_OK),
    (row_2, VERIFIED, FOLDER_OK),
    (row_3, (False, "excluded", "foreign_rows", "refused"), FOLDER_OK),
    (row_4, (False, "unproven", "foreign_rows", "refused"), FOLDER_OK),
    (row_5, NO_SESSION, FOLDER_OK),
    # Read on session evidence alone: a defaulted --to cannot claim the whole
    # bucket, so the defaulted rekey is refused (an explicit --to still moves it).
    (row_6, (True, "included_unverified", None, "refused"), FOLDER_OK),
    (row_7, VERIFIED, FOLDER_OK),
    (row_8, NO_SESSION, FOLDER_OK),
    (row_9, VERIFIED, FOLDER_OK),
    (row_10, NO_SESSION, FOLDER_OK),
    (row_11, NO_SESSION, FOLDER_OK),
    (row_12, NO_SESSION, FOLDER_OK),
    (row_13, (False, "excluded", "recorded_elsewhere", "refused"), FOLDER_OK),
    (row_14, NO_SESSION, FOLDER_OK),
    (row_15, (False, "unproven", "recorded_elsewhere", "refused"), FOLDER_OK),
    (row_16, None, (False, None, None, "ok")),  # empty: nothing to read
    (row_17, (False, "excluded", "foreign_rows", "refused"), FOLDER_OK),
    (row_18, (False, "excluded", "foreign_rows", "refused"), FOLDER_OK),
    (row_19, VERIFIED, FOLDER_OK),
    (row_21, (False, "unproven", "foreign_rows", "refused"), FOLDER_OK),
    (row_22, (False, "excluded", "foreign_rows", "refused"), FOLDER_OK),
    (row_21n, VERIFIED, FOLDER_OK),
    (row_22n, NO_SESSION, FOLDER_OK),
    (row_separategitdir, (False, "unproven", "foreign_rows", "refused"), FOLDER_OK),
    (row_separategitdir_alone, (False, "excluded", "foreign_rows", "refused"), FOLDER_OK),
    (row_dangling, (False, "excluded", "foreign_rows", "refused"), FOLDER_OK),
    (row_sib, VERIFIED, FOLDER_OK),
    (row_sibclaude, VERIFIED, FOLDER_OK),
    (row_sibalone, NO_SESSION, FOLDER_OK),
    (row_sibsession, NO_SESSION, FOLDER_OK),
    (row_sibother, (False, "unproven", "foreign_rows", "refused"), FOLDER_OK),
    (row_sibunread, (False, "unproven", "foreign_rows", "refused"), FOLDER_OK),
]


def _cases():
    for builder, canonical, folder in ROWS:
        number = builder.__name__.removeprefix("row_")
        if canonical is not None:
            yield pytest.param(builder, True, canonical, id=f"{number}-canonical")
        if folder is not None:
            yield pytest.param(builder, False, folder, id=f"{number}-folder-name")


@pytest.mark.parametrize("builder, canonical, expect", list(_cases()))
def test_every_consumer_follows_the_row(builder, canonical, expect, tmp_path, monkeypatch, capfd, caplog):
    assert_outside_repository(tmp_path)
    layout = builder(tmp_path, canonical)
    _seed(layout)
    read, state, reason, action = expect
    seen = _run_consumers(layout, monkeypatch, capfd, caplog, rekey=canonical)
    assert seen.read is read, (seen.legacy_scope, seen.warnings)
    if canonical:
        assert _state(seen.legacy_scope) == state, seen.legacy_scope
        if reason is not None:
            assert seen.legacy_scope["unproven_reason"] == reason, seen.legacy_scope
        if action == "ok":
            assert seen.rekey_code == 0, seen.rekey_envelope
        else:
            assert seen.rekey_code == 1 and seen.rekey_envelope["error"] == "REKEY_REFUSED", seen.rekey_envelope
        if state == "excluded":
            # Excluded never carries a command: not in the record, not on the
            # candidate row, not in a warning.
            assert seen.legacy_scope["rekey"] is None, seen.legacy_scope
            row = next(c for c in seen.candidates if c["id"] == layout.bucket)
            assert row.get("rekey") is None, row
            assert "project-id rekey" not in seen.warnings, seen.warnings
        assert seen.save_code == 0, seen.save_envelope  # a save binds the canonical id
        assert _saved_bucket(layout) == [(layout.canonical_id,)], seen.save_envelope
    else:
        # No folder-name id is judged: it reads and saves its own bucket, with
        # no legacy_scope record, whatever the bucket's evidence says.
        assert seen.save_code == 0, seen.save_envelope
        assert _saved_bucket(layout) == [(layout.bucket,)], seen.save_envelope
        assert seen.legacy_scope is None, seen.legacy_scope
    _assert_texts(seen, reason, FOLDER_KIND.get(builder, "checkout"), layout.bucket)


# The rival kind a foreign_rows row names: a marked folder without `.git`
# is a "project folder"; every other rival is a "checkout".
FOLDER_KIND: dict = {}


def _assert_texts(seen: Observed, reason, kind: str = "checkout", bucket: str = B) -> None:
    """A text states only what the evidence shows, with its count, and names
    the rival's kind exactly."""
    texts = " ".join((seen.warnings + json.dumps(seen.save_envelope) + json.dumps(seen.rekey_envelope)).split())
    checkout = "1 of its file rows lies in another checkout"
    folder = f"1 of its file rows lies in another project folder named '{bucket}'"
    if reason == "foreign_rows" and kind == "checkout":
        assert checkout in texts and "another project folder" not in texts, texts
    elif reason == "foreign_rows" and kind == "folder":
        assert folder in texts and "another checkout" not in texts, texts
    elif reason == "foreign_rows":
        assert f"1 of its file rows lies in another checkout and 1 lies in another project folder named '{bucket}'" in texts, texts
    else:
        assert "in another checkout" not in texts and "another project folder" not in texts, texts
    if reason == "recorded_elsewhere":
        assert "1 of its memories was written by sessions recorded at another existing folder" in texts, texts


def test_row_16_an_empty_bucket_reads_empty_and_saves(tmp_path, monkeypatch, capfd, caplog):
    """Row 16, folder-name: no rows and no sessions; the read is empty and the
    save lands in the folder-name bucket."""
    assert_outside_repository(tmp_path)
    layout = row_16(tmp_path, False)
    _seed(layout)
    seen = _run_consumers(layout, monkeypatch, capfd, caplog, rekey=False)
    assert seen.read is False and seen.save_code == 0, seen.save_envelope
    with sqlite3.connect(str(layout.store)) as conn:
        assert conn.execute("SELECT project_id FROM memories").fetchall() == [(B,)]


# ---------------------------------------------------------------------------
# Structure
# ---------------------------------------------------------------------------


def _function(tree, qualified: str):
    parts = qualified.split(".")
    scope = tree.body
    found = None
    for part in parts:
        found = next(
            node for node in scope
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == part
        )
        scope = found.body
    return found


def _defs(trees: dict) -> dict:
    """{(module, qualified name): def} for every top-level function and every
    method of a top-level class of the given modules, so two functions of
    one name in different modules or classes are two entries."""
    found = {}
    for module, tree in trees.items():
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                found[(module, node.name)] = node
            elif isinstance(node, ast.ClassDef):
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        found[(module, f"{node.name}.{item.name}")] = item
    return found


def _callees(key, defs: dict) -> set:
    """The entries of `defs` the function `key` calls, each call resolved by
    its receiver: a bare name is a function of the same module, or of
    another given module when this one defines none of that name; `self.m()`
    is a method of the function's own class; `module.f()` is that module's
    function; `Class.m()` and `x.m()` where this function bound `x = Class(...)`
    are that class's method.

    NOT FOLLOWED: a call on any other receiver (a parameter, an attribute, a
    call's result), a nested function, and a function handed on as a value.
    A route that exists only through one of those is reported as no route,
    so a consumer that stops reaching the target that way fails here."""
    module, qualified = key
    owner = qualified.rpartition(".")[0]
    modules = {name for name, _qualified in defs}
    classes = {name.split(".")[0]: mod for mod, name in defs if "." in name}
    built = {}
    for node in ast.walk(defs[key]):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            made = node.value.func
            name = made.attr if isinstance(made, ast.Attribute) else getattr(made, "id", None)
            if name in classes:
                built.update({target.id: name for target in node.targets if isinstance(target, ast.Name)})
    found = set()
    for node in ast.walk(defs[key]):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name):
            found.update([(mod, func.id) for mod in (module, *sorted(modules - {module})) if (mod, func.id) in defs][:1])
        elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            receiver = func.value.id
            if receiver in ("self", "cls") and owner:
                found.add((module, f"{owner}.{func.attr}"))
            elif receiver in modules:
                found.add((receiver, func.attr))
            elif built.get(receiver, receiver) in classes:
                name = built.get(receiver, receiver)
                found.add((classes[name], f"{name}.{func.attr}"))
    return {callee for callee in found if callee in defs}


def _reaches(key, target, defs: dict, depth: int = 4) -> bool:
    """Whether the function `key` calls the function `target` (both
    `(module, qualified name)`), directly or through the given modules'
    own functions as `_callees` resolves them, within `depth` calls."""
    seen, frontier = {key}, [key]
    for _ in range(depth):
        called = set()
        for node in frontier:
            called |= _callees(node, defs)
        if target in called:
            return True
        frontier = sorted(called - seen)
        seen |= called
    return False


def _keeps_the_verdict(function) -> bool:
    """Whether `function` binds what `self._bucket_verdict(...)` returns and
    stores that name as `self._legacy_verdict`: the verdict is kept, not
    computed and dropped."""
    bound, kept = set(), False
    for node in ast.walk(function):
        if not isinstance(node, ast.Assign):
            continue
        value = node.value
        if isinstance(value, ast.Call) and getattr(value.func, "attr", None) == "_bucket_verdict":
            bound.update(target.id for target in node.targets if isinstance(target, ast.Name))
    for node in ast.walk(function):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Name) and node.value.id in bound:
            kept = kept or any(getattr(target, "attr", None) == "_legacy_verdict" for target in node.targets)
    return kept


def _reads_the_kept_verdict(function) -> bool:
    """Whether `function` reads `_legacy_verdict`, as an attribute or through
    `getattr` with that constant."""
    for node in ast.walk(function):
        if isinstance(node, ast.Attribute) and node.attr == "_legacy_verdict" and isinstance(node.ctx, ast.Load):
            return True
        if (
            isinstance(node, ast.Call) and getattr(node.func, "id", None) == "getattr"
            and len(node.args) > 1 and getattr(node.args[1], "value", None) == "_legacy_verdict"
        ):
            return True
    return False


def _script_trees() -> dict:
    from scripts import cli

    return {name: ast.parse(Path(mod.__file__).read_text(encoding="utf-8"))
            for name, mod in (("memory_api", memory_api), ("cli", cli))}


@pytest.mark.parametrize("module, qualified", [
    ("memory_api", "PACTMemory._read_project_scopes"),
    ("cli", "_project_id_rekey"),
])
def test_every_consumer_takes_the_one_verdict(module, qualified):
    """Each consumer reaches decide_bucket through the modules' own functions
    and uses what it answers: the scope read stores the verdict, the rekey
    reads the stored one. None compares the retired gate's outcome string.
    RED WHEN a consumer no longer reaches the decision, or reaches it and
    drops the answer."""
    trees = _script_trees()
    defs = _defs(trees)
    assert _reaches((module, qualified), ("memory_api", "decide_bucket"), defs), qualified
    assert _keeps_the_verdict(defs[("memory_api", "PACTMemory._read_project_scopes")])
    if module == "cli":
        assert _reads_the_kept_verdict(defs[(module, qualified)]), qualified
    function = _function(trees[module], qualified)
    assert _outcome_comparisons(function) == [], qualified


def test_a_route_is_followed_by_receiver_not_by_bare_name():
    """Control for the reachability reader. RED WHEN a call on an unknown
    receiver (`rows.list()`) counts as a call of a method of that name, a
    same-named function of another module stands in for this module's, or a
    verdict that is computed and dropped counts as kept."""
    trees = {
        "one": ast.parse(
            "def decide():\n    pass\n"
            "def helper():\n    decide()\n"
            "class Store:\n"
            "    def list(self):\n        helper()\n"
            "    def through_self(self):\n        self.list()\n"
            "    def unknown_receiver(self, rows):\n        rows.list()\n"
        ),
        "two": ast.parse(
            "def helper():\n    pass\n"
            "def own_helper():\n    helper()\n"
            "def builds():\n    store = Store()\n    store.list()\n"
            "def by_module():\n    one.helper()\n"
        ),
    }
    defs, target = _defs(trees), ("one", "decide")
    reached = {key for key in defs if _reaches(key, target, defs)}
    assert reached == {
        ("one", "helper"), ("one", "Store.list"), ("one", "Store.through_self"),
        ("two", "builds"), ("two", "by_module"),
    }
    kept = ast.parse("def f(self):\n    verdict = self._bucket_verdict(c)\n    self._legacy_verdict = verdict\n")
    dropped = ast.parse("def f(self):\n    self._bucket_verdict(c)\n    self._legacy_verdict = None\n")
    assert _keeps_the_verdict(kept) is True and _keeps_the_verdict(dropped) is False
    assert _reads_the_kept_verdict(ast.parse('getattr(memory, "_legacy_verdict", None)')) is True
    assert _reads_the_kept_verdict(ast.parse("memory._legacy_verdict = None")) is False


def test_the_retired_gate_is_defined_and_named_nowhere():
    """RED WHEN the retired gate comes back: its name as a definition, a
    call or an attribute anywhere in the memory scripts' code."""
    scripts = Path(memory_api.__file__).resolve().parent
    named = [
        f"{path.name}:{node.lineno}"
        for path in sorted(scripts.glob("*.py"))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if "legacy_candidate_plausibility" in (
            getattr(node, "name", None), getattr(node, "id", None), getattr(node, "attr", None)
        )
    ]
    assert named == []


_RETIRED_OUTCOMES = frozenset({"verified", "unverified", "excluded"})


def _outcome_comparisons(function) -> list:
    """Each comparison in `function` of an `outcome` (a name or attribute)
    with one of the retired gate's outcome strings, read from the tree, so
    no quoting or spacing of the source hides one. The verdict's own state
    names are the same words and are compared freely."""
    return [
        ast.unparse(node) for node in ast.walk(function)
        if isinstance(node, ast.Compare)
        and any(
            isinstance(operand, ast.Constant) and operand.value in _RETIRED_OUTCOMES
            for operand in (node.left, *node.comparators)
        )
        and any(
            ast.unparse(operand).rsplit(".", 1)[-1] == "outcome"
            for operand in (node.left, *node.comparators)
        )
    ]


def test_the_outcome_check_finds_a_comparison_however_it_is_quoted():
    """Control rows for `_outcome_comparisons`: a comparison of an outcome
    string is found in either quoting and either side; another string is not.
    RED WHEN the check reads text, which `ast.unparse` respells."""
    for source, found in (
        ("def f(outcome):\n    return outcome == 'verified'\n", 1),
        ('def f(gate):\n    return "excluded" != gate.outcome\n', 1),
        ("def f(o):\n    return o.outcome == 'other'\n", 0),
        ("def f(state_name):\n    return state_name == 'excluded'\n", 0),
    ):
        assert len(_outcome_comparisons(ast.parse(source).body[0])) == found, source


def test_the_census_runs_at_most_once_per_command(tmp_path, monkeypatch, capfd):
    """Row 6 needs the session census; list and save each run it at most
    once, and the first command does run it. (Row 3, where a foreign file
    row decides first and the census never runs, is the next test.)"""
    assert_outside_repository(tmp_path)
    layout = row_6(tmp_path, True)
    _seed(layout)
    # The census itself is counted, not the folder listing under it: the
    # listing is cached for the process (`_DIR_LISTINGS`), so a census run
    # three times would still list once.
    runs = []
    real = memory_api._legacy_session_census

    def counting(*args, **kwargs):
        runs.append(args[1] if len(args) > 1 else kwargs.get("bucket"))
        return real(*args, **kwargs)

    monkeypatch.setattr(memory_api, "_legacy_session_census", counting)
    monkeypatch.chdir(layout.root)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    for argv in (["list"], ["save", json.dumps({"context": "new"})]):
        runs.clear()
        _fresh()
        code, envelope = _cli([*argv, "--db-path", str(layout.store)], capfd)
        assert code == 0, envelope
        assert len(runs) <= 1, (argv, runs)
        if argv == ["list"]:
            # Control: the first command does run the census row 6 needs, so
            # an empty count is not read as "at most once".
            assert len(runs) == 1, runs


@pytest.mark.parametrize("row, listed", [(row_3, False), (row_6, True)], ids=["row-3", "control-row-6"])
def test_the_census_is_skipped_when_file_rows_decide_foreign(tmp_path, monkeypatch, capfd, row, listed):
    """Row 3's foreign file row decides, so the session folders are never
    listed. Row 6 is the control: no file row decides there, so the same
    counter sees the census list them, and the zero on row 3 is not a blind
    counter."""
    from shared.pact_context import reconstruct_session_dir

    assert_outside_repository(tmp_path)
    layout = row(tmp_path, True)
    if row is row_3:
        _session_at(tmp_path, layout.root, "here")
        layout.sessions["here"] = layout.root
    _seed(layout)
    sessions_root = Path(reconstruct_session_dir(str(layout.root), "x")).parent.parent
    listings = []
    real = os.listdir

    def counting(path="."):
        if Path(path) == sessions_root or sessions_root in Path(path).parents:
            listings.append(path)
        return real(path)

    monkeypatch.setattr(memory_api.os, "listdir", counting)
    monkeypatch.chdir(layout.root)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    code, envelope = _cli(["list", "--db-path", str(layout.store)], capfd)
    assert code == 0, envelope
    assert bool(listings) is listed, listings


_EVIDENCE_KEYS = {"contained": "contained_rows", "foreign": "foreign_rows"}


def _evidence(**counts):
    """bucket_evidence's counts dict; every file row is absolute unless relative."""
    base = dict.fromkeys(
        ("file_rows", "absolute_rows", "contained_rows", "foreign_rows", "neutral_outside",
         "vanished", "unresolvable", "relative"), 0,
    )
    for name, value in counts.items():
        base[_EVIDENCE_KEYS.get(name, name)] = value
    base["file_rows"] = sum(value for name, value in base.items() if name not in ("file_rows", "absolute_rows"))
    base["absolute_rows"] = base["file_rows"] - base["relative"]
    base["roots"] = 1
    return base


def _sessions(**counts):
    base = dict.fromkeys(
        ("here", "elsewhere", "subfolder", "description_newer", "undated", "unattributed"), 0
    )
    base.update(counts)
    return base


# The canonical decision table: (evidence, sessions or None when the census
# is skipped) -> (read, rekey_default, state, reason). A folder-name id is
# never judged, so decide_bucket takes no scope kind.
DECISIONS = [
    (_evidence(contained=1), _sessions(), (True, True, "verified", None)),
    (_evidence(neutral_outside=1), _sessions(here=1), (True, False, "included_unverified", None)),
    (_evidence(contained=1, foreign=1), None, (False, False, "unproven", "foreign_rows")),
    (_evidence(contained=1), _sessions(elsewhere=1), (False, False, "unproven", "recorded_elsewhere")),
    # A session recorded here does not outvote one recorded elsewhere.
    (_evidence(neutral_outside=1), _sessions(here=1, elsewhere=1), (False, False, "unproven", "recorded_elsewhere")),
    (_evidence(neutral_outside=1), _sessions(undated=1), (False, False, "unproven", "undated")),
    (_evidence(foreign=1), None, (False, False, "excluded", "foreign_rows")),
    # Elsewhere-only evidence is excluded.
    (_evidence(relative=1), _sessions(elsewhere=1), (False, False, "excluded", "recorded_elsewhere")),
    (_evidence(neutral_outside=1), _sessions(), (False, False, "unproven", "no_session")),
    (_evidence(vanished=1), _sessions(subfolder=1), (False, False, "unproven", "subfolder_launch")),
    (_evidence(unresolvable=1), _sessions(description_newer=1), (False, False, "unproven", "description_newer")),
]


@pytest.mark.parametrize("evidence, sessions, expected", DECISIONS)
def test_decide_bucket_follows_the_table(evidence, sessions, expected):
    verdict = memory_api.decide_bucket(evidence, sessions)
    got = (verdict.read, verdict.rekey_default, verdict.state, verdict.reason)
    assert got == expected, (evidence, sessions, verdict)


def test_decide_bucket_is_pure():
    """The same inputs give the same verdict and the inputs are not changed."""
    evidence, sessions = _evidence(contained=1, foreign=1), None
    before = json.dumps(evidence, sort_keys=True)
    first = memory_api.decide_bucket(evidence, sessions)
    assert memory_api.decide_bucket(evidence, sessions) == first
    assert json.dumps(evidence, sort_keys=True) == before


# ===========================================================================
# Rows named for their layout, and the arms that go with them.
# ===========================================================================


def _marked(path: Path) -> Path:
    """A non-git folder marked as a project (it holds `.claude`)."""
    (path / ".claude").mkdir(parents=True, exist_ok=True)
    return path


FOLDER_KIND[row_17] = "folder"


def row_subfolder_session_in_a_marked_folder(tmp_path, canonical):
    """A gated non-git cwd-marker folder B; the bucket's session was
    recorded at its own subfolder B/sub, a subfolder launch, never
    elsewhere. No canonical id exists here, so only the folder-name read and
    save are checked."""
    root = _marked(tmp_path / "x" / B)
    (root / "sub").mkdir()
    _session_at(tmp_path, root / "sub", "subs")
    return Layout(root, tmp_path / "store.db", sessions={"subs": root / "sub"})


def row_same_named_marked_folders(tmp_path, canonical):
    """A marked non-git plain/victim holds the rows; the
    session runs in a cwd-marker non-git other/victim. No canonical id
    exists here, so only the folder-name read and save are checked."""
    victim = _marked(tmp_path / "plain" / "victim")
    root = _marked(tmp_path / "other" / "victim")
    return Layout(root, tmp_path / "store.db", files=[_touch(victim / "x.py")], bucket="victim")


def row_folder_marked_only_by_a_session_record(tmp_path, canonical):
    """c3/data/nv has no marker, but a session record names it; the bucket's
    own memory was written by an unrecorded session, so only the record
    marks the folder. A gated no-origin repository nv runs, which has no
    canonical id, so only the folder-name read and save are checked."""
    holder = tmp_path / "c3" / "data" / "nv"
    files = [_touch(holder / "x.py")]
    _session_at(tmp_path, holder, "other")
    root = make_repo(tmp_path / "r" / "nv")
    return Layout(root, tmp_path / "store.db", files=files, bucket="nv",
                  memories=[(MEMORY_ID, "unrecorded")])


def row_unreadable_enclosing_worktree(tmp_path, canonical):
    """An enclosing linked worktree whose `.git` file cannot be read (a FIFO)
    encloses a repository named like the bucket, and holds the bucket's file
    row: its pre-change name is unknown. Canonical: the nested repository has
    an origin, so the bucket is judged and the FIFO is reached; the row is
    excluded, where a readable `.git` file there leaves it unproven.
    Folder-name: the nested repository has no origin and nothing is judged."""
    main = make_repo(tmp_path / "m" / "main")
    worktree = make_worktree(main, tmp_path / "wt" / "feat")
    files = [_touch(worktree / "src.py")]
    root = _repo(worktree / "vendor" / B, canonical)
    (worktree / ".git").unlink()
    os.mkfifo(worktree / ".git")
    return Layout(root, tmp_path / "store.db", files=files)


def row_readable_enclosing_worktree(tmp_path, canonical):
    """The control for the row above: the same layout with the enclosing
    worktree's `.git` file left readable. Its pre-change name is then known
    (`main`, not the bucket's), so the row is no other checkout's of this
    name and the bucket stays unproven, not excluded."""
    main = make_repo(tmp_path / "m" / "main")
    worktree = make_worktree(main, tmp_path / "wt" / "feat")
    files = [_touch(worktree / "src.py")]
    root = _repo(worktree / "vendor" / B, canonical)
    return Layout(root, tmp_path / "store.db", files=files)


def row_home_config_folder(tmp_path, canonical):
    """A row under the root and a row under <home>/.config/B (no marker)."""
    root = _repo(tmp_path / "work" / B, canonical)
    return Layout(root, tmp_path / "store.db",
                  files=[_touch(root / "src.py"), _touch(Path.home() / ".config" / B / "x")])


def row_file_named_like_the_bucket(tmp_path, canonical):
    """A row under the root and a tracked FILE named like the bucket."""
    root = _repo(tmp_path / "work" / B, canonical)
    return Layout(root, tmp_path / "store.db", files=[_touch(root / "src.py"), _touch(tmp_path / "notes" / B)])


def row_file_named_like_the_bucket_in_a_marked_parent(tmp_path, canonical):
    """A tracked FILE named like the bucket whose parent holds `.claude`: the
    marker is on a folder not named B."""
    root = _repo(tmp_path / "work" / B, canonical)
    _marked(tmp_path / "notes")
    return Layout(root, tmp_path / "store.db", files=[_touch(tmp_path / "notes" / B)])


def row_unmarked_folder_named_like_the_bucket(tmp_path, canonical):
    """Rows under a non-git /data/B WITHOUT a marker: neutral."""
    root = _repo(tmp_path / "work" / B, canonical)
    return Layout(root, tmp_path / "store.db", files=[_touch(tmp_path / "data" / B / "x.py")])


PROJ_REMOTE = "https://github.com/o/proj.git"


def _main_and_linked_worktree(tmp_path):
    main = make_repo(tmp_path / "proj", remote=PROJ_REMOTE)
    feature = make_worktree(main, tmp_path / "proj-feat")
    return main, feature


def row_linked_worktree_rows(tmp_path, canonical):
    """The bucket `proj` holds rows in the linked worktree proj-feat,
    whose pre-change name is proj. Canonical: run from the main checkout.
    Folder-name: run from a no-origin repo at proj-feat/vendor/proj."""
    main, feature = _main_and_linked_worktree(tmp_path)
    files = [_touch(feature / "src.py")]
    root = main if canonical else make_repo(feature / "vendor" / "proj")
    return Layout(root, tmp_path / "store.db", files=files, bucket="proj", canonical_id="github.com/o/proj")


def row_session_at_the_enclosing_worktree(tmp_path, canonical):
    """By session: no file rows; the bucket's session was recorded at
    proj-feat, a folder enclosing the nested repo whose pre-change name is
    proj. The nested repo has no origin and so no canonical id: only the
    folder-name read and save are checked."""
    _main, feature = _main_and_linked_worktree(tmp_path)
    _session_at(tmp_path, feature, "feat")
    root = make_repo(feature / "vendor" / "proj")
    return Layout(root, tmp_path / "store.db", bucket="proj", sessions={"feat": feature})


def row_enclosing_dotfiles_repository(tmp_path, canonical):
    """A $HOME-style dotfiles `.git` DIRECTORY (its name is not B) encloses the
    root; a row under its notes and a row under the root. The positive
    control for the pre-change-name carve-out: the notes row is neutral."""
    user = make_repo(tmp_path / "dotfiles")
    root = _repo(user / "code" / B, canonical)
    return Layout(root, tmp_path / "store.db",
                  files=[_touch(user / "notes" / "n.md"), _touch(root / "src.py")])


def row_checkout_and_folder_rivals(tmp_path, canonical):
    """The joined form: one row in another checkout and one in a marked
    project folder of that name."""
    root = _repo(tmp_path / "work" / B, canonical)
    folder = _marked(tmp_path / "data" / B)
    return Layout(root, tmp_path / "store.db",
                  files=[_other_checkout(tmp_path) / "src.py", _touch(folder / "x.py")])


FOLDER_KIND.update({row_checkout_and_folder_rivals: "joined"})

EXCLUDED_FOREIGN = (False, "excluded", "foreign_rows", "refused")
NAMED_ROWS = [
    (row_subfolder_session_in_a_marked_folder, None, FOLDER_OK),
    (row_same_named_marked_folders, None, FOLDER_OK),
    (row_folder_marked_only_by_a_session_record, None, FOLDER_OK),
    (row_unreadable_enclosing_worktree, EXCLUDED_FOREIGN, FOLDER_OK),
    (row_readable_enclosing_worktree, NO_SESSION, FOLDER_OK),
    (row_home_config_folder, VERIFIED, FOLDER_OK),
    (row_file_named_like_the_bucket, VERIFIED, FOLDER_OK),
    (row_file_named_like_the_bucket_in_a_marked_parent, NO_SESSION, FOLDER_OK),
    (row_unmarked_folder_named_like_the_bucket, NO_SESSION, FOLDER_OK),
    (row_linked_worktree_rows, VERIFIED, FOLDER_OK),
    (row_session_at_the_enclosing_worktree, None, FOLDER_OK),
    # A dotfiles repository not named B that encloses the root is row 7.
    (row_enclosing_dotfiles_repository, VERIFIED, FOLDER_OK),
    (row_checkout_and_folder_rivals, EXCLUDED_FOREIGN, FOLDER_OK),
]


def _named_cases():
    for builder, canonical, folder in NAMED_ROWS:
        name = builder.__name__.removeprefix("row_")
        if canonical is not None:
            yield pytest.param(builder, True, canonical, id=f"{name}-canonical")
        if folder is not None:
            yield pytest.param(builder, False, folder, id=f"{name}-folder-name")


def _within(seconds, fifo, run):
    """Run `run` in a thread and fail if it has not returned in `seconds`.
    A hung reader or writer of `fifo` is released by opening its other end,
    so the thread ends instead of outliving the test."""
    errors = []

    def body():
        try:
            run()
        except BaseException as exc:  # re-raised below
            errors.append(exc)

    worker = threading.Thread(target=body, daemon=True)
    worker.start()
    worker.join(timeout=seconds)
    hung = worker.is_alive()
    if hung:
        release = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)
        try:
            worker.join(timeout=1)
        finally:
            os.close(release)  # a reader past its open now sees end of file
        worker.join(timeout=seconds)
    assert not hung, f"a consumer blocked on the FIFO at {fifo} for {seconds} s"
    if errors:
        raise errors[0]


@pytest.mark.parametrize("builder, canonical, expect", list(_named_cases()))
def test_every_consumer_follows_the_named_row(builder, canonical, expect, tmp_path, monkeypatch, capfd, caplog):
    def run():
        test_every_consumer_follows_the_row(builder, canonical, expect, tmp_path, monkeypatch, capfd, caplog)

    if builder is row_unreadable_enclosing_worktree:
        # Its worktree's `.git` is a FIFO: an open that waits on it must fail
        # the row, not hang the run.
        _within(30, tmp_path / "wt" / "feat" / ".git", run)
    else:
        run()
    if builder is row_enclosing_dotfiles_repository and canonical:
        # The carve-out's positive control: the dotfiles row is neutral. (The
        # folder-name case has no old bucket to judge, so it has no control.)
        _fresh()
        memory = memory_api.PACTMemory(session_id="s", db_path=tmp_path / "store.db")
        memory._read_project_scopes()
        assert memory._legacy_scope_state["detail"]["neutral_outside"] == 1, memory._legacy_scope_state


def test_a_home_landing_id_is_ungated(tmp_path, monkeypatch, capfd):
    """A cwd of ~/scratch lands on $HOME (it holds .claude). The bucket is the
    home folder's name and a session recorded at ~/scratch wrote it. Read and
    two saves in a row go through: the user chose that id."""
    assert_outside_repository(tmp_path)
    home = Path.home()
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    scratch = home / "scratch"
    scratch.mkdir()
    _session_at(tmp_path, scratch, "s1")
    layout = Layout(scratch, tmp_path / "store.db", bucket=home.name, sessions={"s1": scratch})
    _seed(layout)
    monkeypatch.chdir(scratch)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    store = ["--db-path", str(layout.store)]
    code, listed = _cli(["list", *store], capfd)
    assert code == 0 and any(row["id"] == MEMORY_ID for row in listed["result"]), listed
    for _ in range(2):
        code, saved = _cli(["save", json.dumps({"context": "new"}), *store], capfd)
        assert code == 0, saved


def _user_setting(value: str) -> None:
    path = memory_api.get_user_memory_dir() / "config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"project_id": value}), encoding="utf-8")


def test_a_user_setting_id_is_ungated(tmp_path, tmp_path_factory, monkeypatch, capfd):
    """The user setting names 'notes'; a row in that bucket was written by
    a session recorded at work/d1, and the read runs from work/d2. d1 lies
    outside the folder the cwd walk lands on (the test root carries a
    `.claude`), so the session is elsewhere evidence a gate would act on."""
    assert_outside_repository(tmp_path)
    d1 = tmp_path_factory.mktemp("elsewhere") / "work" / "d1"
    d2 = tmp_path / "work" / "d2"
    d1.mkdir(parents=True)
    d2.mkdir(parents=True)
    _session_at(tmp_path, d1, "s1")
    _user_setting("notes")
    layout = Layout(d2, tmp_path / "store.db", bucket="notes", sessions={"s1": d1})
    _seed(layout)
    monkeypatch.chdir(d2)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    store = ["--db-path", str(layout.store)]
    code, listed = _cli(["list", *store], capfd)
    assert code == 0 and any(row["id"] == MEMORY_ID for row in listed["result"]), listed
    code, saved = _cli(["save", json.dumps({"context": "new"}), *store], capfd)
    assert code == 0, saved


def _ungated_home(tmp_path, outside):
    home = Path.home()
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    cwd = home / "scratch"
    cwd.mkdir()
    rival = make_repo(outside / "rival" / home.name)
    return cwd, home.name, [_touch(rival / "src.py")], {}


def _ungated_setting(tmp_path, outside):
    cwd = tmp_path / "work" / "d2"
    cwd.mkdir(parents=True)
    _user_setting("notes")
    rival = make_repo(outside / "rival" / "notes")
    return cwd, "notes", [_touch(rival / "src.py")], {}


def _ungated_supplied(tmp_path, outside):
    # The supplied id is not the folder's name, so "a supplied id is not
    # refused" is told apart from "a folder-name id is not refused". The
    # foreign rows sit in the supplied bucket itself, where a gate on
    # supplied ids would find them. The repository has no origin: a
    # repository-identity session never writes a folder-name bucket at all
    # (LEGACY_BUCKET_WRITE_REFUSED), so only a folder-name session supplies one.
    root = make_repo(tmp_path / "work" / B)
    rival = make_repo(outside / "rival" / "supplied-elsewhere")
    return root, "supplied-elsewhere", [_touch(rival / "src.py")], {"project_id": "supplied-elsewhere"}


@pytest.mark.parametrize("source", [_ungated_home, _ungated_setting, _ungated_supplied], ids=["home-landing", "user-setting", "supplied"])
def test_an_ungated_source_is_never_refused(source, tmp_path, tmp_path_factory, monkeypatch, capfd):
    """Each folder-name source keeps the pre-change behaviour even with
    foreign evidence present: no legacy_scope record, and the save succeeds.
    (A cwd-marker folder behaves the same: the test after this one.)"""
    assert_outside_repository(tmp_path)
    # The rival lies outside the test root, which the cwd walk can land on.
    cwd, bucket, files, payload = source(tmp_path, tmp_path_factory.mktemp("outside"))
    layout = Layout(cwd, tmp_path / "store.db", files=files, bucket=bucket)
    _seed(layout)
    monkeypatch.chdir(cwd)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    store = ["--db-path", str(layout.store)]
    code, shown = _cli(["project-id", "show", *store], capfd)
    assert code == 0, shown
    if not payload:
        assert shown["result"].get("legacy_scope") is None, shown["result"].get("legacy_scope")
    code, saved = _cli(["save", json.dumps({"context": "new", **payload}), *store], capfd)
    assert code == 0, saved


def test_a_cwd_marker_folder_with_foreign_evidence_still_saves(tmp_path, tmp_path_factory, monkeypatch, capfd):
    """No folder-name id is judged: a non-git cwd-marker folder
    with a rival of the same name elsewhere still reads and saves its bucket,
    as before this change, and shows no legacy_scope record."""
    assert_outside_repository(tmp_path)
    outside = tmp_path_factory.mktemp("outside")
    cwd = _marked(tmp_path / "work" / "notes")
    rival = make_repo(outside / "rival" / "notes")
    layout = Layout(cwd, tmp_path / "store.db", files=[_touch(rival / "src.py")], bucket="notes")
    _seed(layout)
    monkeypatch.chdir(cwd)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    store = ["--db-path", str(layout.store)]
    code, listed = _cli(["list", *store], capfd)
    assert code == 0 and any(row["id"] == MEMORY_ID for row in listed["result"]), listed
    code, shown = _cli(["project-id", "show", *store], capfd)
    assert code == 0 and shown["result"].get("legacy_scope") is None, shown
    code, saved = _cli(["save", json.dumps({"context": "new"}), *store], capfd)
    assert code == 0, saved


def test_an_unmoved_store_runs_one_census_per_save(tmp_path, monkeypatch, capfd):
    """A save with an unmoved store decides the canonical legacy candidate
    once (the moved-store re-decision is pinned in test_legacy_gate_read_scope)."""
    assert_outside_repository(tmp_path)
    layout = row_6(tmp_path, True)
    _seed(layout)
    monkeypatch.chdir(layout.root)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    calls = []
    real = memory_api._legacy_session_census
    monkeypatch.setattr(memory_api, "_legacy_session_census", lambda *a, **k: calls.append(1) or real(*a, **k))
    code, saved = _cli(["save", json.dumps({"context": "new"}), "--db-path", str(layout.store)], capfd)
    assert code == 0, saved
    assert len(calls) == 1, len(calls)


INVALID_HOST_URLS = [
    "https://local.invalid/abc/x",
    "https://LOCAL.INVALID/abc/x",
    "https://local.invalid:2222/abc/x",
    "git@local.invalid:x/y",
    "ssh://u@local.invalid/x",
    "ssh://invalid/o/r",
]


@pytest.mark.parametrize("url", INVALID_HOST_URLS)
def test_an_invalid_host_derives_no_id(url):
    """No remote can derive a local.invalid/... id (RFC 2606 reserves the name)."""
    from scripts import project_identity as pi

    assert pi.normalize_remote_url(url) is None
    # Such a host never resolves, so it is an origin git cannot use.
    assert pi.classify_remote_origin(url) == (pi.OUTCOME_NO_PORTABLE_ORIGIN, None)


@pytest.mark.parametrize("url, expected", [
    ("https://example.com/o/r", "example.com/o/r"),
    ("https://invalid-host.example/o/r", "invalid-host.example/o/r"),
])
def test_other_hosts_still_canonicalise(url, expected):
    from scripts import project_identity as pi

    assert pi.normalize_remote_url(url) == expected


def test_a_local_invalid_pin_is_still_accepted(tmp_path):
    from scripts import project_identity as pi

    common = tmp_path / "common"
    common.mkdir()
    (common / "pact-project-id").write_text("local.invalid/0123456789ab/x\n", encoding="utf-8")
    assert pi.read_override(common).value == "local.invalid/0123456789ab/x"
