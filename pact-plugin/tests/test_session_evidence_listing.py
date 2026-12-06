"""The session-evidence check's slug-folder listing is a speedup, not the answer.

Location: pact-plugin/tests/test_session_evidence_listing.py.
`memory_api._legacy_session_census` lists every slug folder under the
sessions root once per call, not only the gate roots', and treats a listed
entry as a live session folder. Only an ABSENT entry, or a present one with no
readable record, lets that slug folder's prune ledger stand in for a session. These arms pin that a
folder the listing cannot read changes nothing: the check then falls back to
the per-session existence test, exactly as before the listing existed.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fixtures.identity_git import make_repo, seed_session_evidence, start_after_description
from scripts.database import db_connection, ensure_initialized
from shared.pact_context import PRUNE_LEDGER_NAME, reconstruct_session_dir

from scripts import memory_api

REMOTE = "https://github.com/o/proj.git"
SESSION = "live-session"


def _iso(offset_seconds: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=offset_seconds)).isoformat()


def _rig(tmp_path: Path):
    """A repository, a store whose legacy bucket `proj` was written by
    SESSION, and that session's slug folder (not created yet)."""
    memory_api._PRUNED_SESSION_INDEX.clear()
    repo = make_repo(tmp_path / "proj", remote=REMOTE)
    store = tmp_path / "store.db"
    with db_connection(store) as conn:
        ensure_initialized(conn)
        conn.execute(
            "INSERT INTO memories "
            "(id, context, project_id, session_id, created_at, updated_at) "
            "VALUES (?, 'x', 'proj', ?, ?, ?)",
            ("a" * 32, SESSION, _iso(0), _iso(0)),
        )
        conn.commit()
    slug_dir = Path(reconstruct_session_dir(str(repo), SESSION)).parent
    return repo, store, slug_dir


def _ledger_line(slug_dir: Path, repo: Path) -> None:
    """A ledger line for SESSION that WOULD count as evidence."""
    slug_dir.mkdir(parents=True, exist_ok=True)
    line = {"session_id": SESSION, "project_dir": str(repo),
            "started_at": start_after_description(repo)}
    (slug_dir / PRUNE_LEDGER_NAME).write_text(json.dumps(line) + "\n", encoding="utf-8")


def _evidence(store: Path, repo: Path) -> bool:
    """Whether the census counts a row of `proj` as written here."""
    with db_connection(store) as conn:
        return memory_api._legacy_session_census(
            conn, "proj", [str(repo)], repo / ".git"
        )["here"] > 0


class TestAnUnlistableSlugFolderIsNotAnEmptyOne:
    """A slug folder that is searchable but not readable keeps its live
    session folders: the ledger does not stand in for them.

    Catches the one-listing presence test reading an unlistable folder as
    empty, so every writing session was treated as reaped and the ledger
    stood in while the live folders existed.
    """

    @staticmethod
    def _unlistable(slug_dir: Path) -> None:
        os.chmod(slug_dir, 0o300)
        with pytest.raises(PermissionError):
            os.listdir(slug_dir)

    @pytest.mark.requires_non_root
    def test_a_live_folder_whose_context_does_not_count_is_not_replaced_by_the_ledger(
        self, tmp_path
    ):
        """The live context started BEFORE the repository existed, so it is
        no evidence; the ledger line for the same session would be. With the
        live folder present, the answer is the live context's: False."""
        repo, store, slug_dir = _rig(tmp_path)
        seed_session_evidence(
            tmp_path / "home" / ".claude", repo, SESSION, started_at=_iso(-3600)
        )
        _ledger_line(slug_dir, repo)
        self._unlistable(slug_dir)
        try:
            assert _evidence(store, repo) is False, (
                "the ledger stood in for a session folder that exists"
            )
        finally:
            os.chmod(slug_dir, 0o700)

    @pytest.mark.requires_non_root
    def test_a_live_folder_whose_context_counts_is_read(self, tmp_path):
        """The live context counts and no ledger line exists: the folder is
        found by the per-session test, so the answer is True."""
        repo, store, slug_dir = _rig(tmp_path)
        seed_session_evidence(tmp_path / "home" / ".claude", repo, SESSION)
        self._unlistable(slug_dir)
        try:
            assert _evidence(store, repo) is True, (
                "a live session folder in an unlistable slug folder was not read"
            )
        finally:
            os.chmod(slug_dir, 0o700)


class TestAnAbsentFolderStillLetsTheLedgerStandIn:
    """Controls for the fast path and the missing cases."""

    def test_a_reaped_session_in_a_listable_folder_uses_its_ledger_line(self, tmp_path):
        repo, store, slug_dir = _rig(tmp_path)
        _ledger_line(slug_dir, repo)
        assert _evidence(store, repo) is True

    def test_a_present_folder_with_no_readable_record_uses_its_ledger_line(self, tmp_path):
        """A reap whose delete failed after removing the context file leaves
        the session folder with no record; its ledger line then stands in.
        RED WHEN a present folder hides its slug's ledger line whatever the
        folder holds."""
        repo, store, slug_dir = _rig(tmp_path)
        _ledger_line(slug_dir, repo)
        (slug_dir / SESSION).mkdir()
        assert _evidence(store, repo) is True

    def test_a_missing_slug_folder_is_no_evidence_and_no_error(self, tmp_path):
        repo, store, slug_dir = _rig(tmp_path)
        assert not slug_dir.exists()
        assert _evidence(store, repo) is False

    def test_a_slug_path_that_is_a_file_is_no_evidence_and_no_error(self, tmp_path):
        repo, store, slug_dir = _rig(tmp_path)
        slug_dir.parent.mkdir(parents=True, exist_ok=True)
        slug_dir.write_text("not a folder", encoding="utf-8")
        assert _evidence(store, repo) is False


def _runs_under(filename: str, folders: tuple, known: dict) -> bool:
    """Whether the file a frame runs is under one of `folders` (resolved,
    each ending in the separator), by its own resolved path: code imported
    through a symlinked folder is still under the folder the link names.
    `known` holds each file's answer. A file is entered as False before it
    is resolved, because resolving joins paths, and a counted join asks
    here again."""
    if filename not in known:
        known[filename] = False
        known[filename] = os.path.realpath(filename).startswith(folders)
    return known[filename]


def test_a_file_reached_through_a_symlinked_folder_runs_under_the_folder_it_names(tmp_path):
    """RED WHEN the caller's path is compared as spelled, so plugin code
    imported through a link is counted as no plugin code."""
    real = tmp_path / "real" / "hooks"
    real.mkdir(parents=True)
    (real / "hook.py").write_text("")
    (tmp_path / "link").symlink_to(tmp_path / "real")
    folders = (f"{real.resolve()}{os.sep}",)
    assert _runs_under(str(tmp_path / "link" / "hooks" / "hook.py"), folders, {}) is True
    assert _runs_under(str(real / "hook.py"), folders, {}) is True
    assert _runs_under(str(tmp_path / "real" / "hooks.py"), folders, {}) is False  # control: a neighbour


class TestTheCensusBuildsNoPathPerSlugPerSession:
    """A sessions root of many slug folders costs no path join per writing
    session per slug: a listed slug is decided by set membership, and a path
    is built only for a slug that holds the session or a prune ledger. Each
    slug folder still costs the one join that lists it.

    A join is counted in each spelling the plugin's code uses: the `/`
    operator, `joinpath` and `os.path.join`, when the caller is a file under
    the plugin's `hooks/` or `skills/` (the standard library builds one
    spelling out of another, which would count a join twice). NOT COUNTED: a
    path built as text (an f-string, `+`), or taken ready-made from
    `os.scandir`. The floor is what notices the listing moving to one of
    those: the count then falls below the number of slug folders.

    Catches the census joining `<root>/<slug>/<id>` and the ledger path for
    every slug for every session, which cost about 0.5 s per command at the
    3,665 slug folders one real config root holds."""

    def test_unrelated_slug_folders_build_no_paths(self, tmp_path):
        """RED WHEN the census builds a path per session per slug (the count
        passes 301), or lists the slug folders through a spelling the
        counter does not see (the count falls below 201)."""
        import pathlib
        import sys

        repo, store, slug_dir = _rig(tmp_path)
        seed_session_evidence(tmp_path / "home" / ".claude", repo, SESSION)
        for index in range(200):
            (slug_dir.parent / f"filler-{index:03d}" / "other-session").mkdir(parents=True)
        plugin = Path(memory_api.__file__).resolve().parents[3]
        plugin_code = (f"{plugin / 'hooks'}{os.sep}", f"{plugin / 'skills'}{os.sep}")
        joins, known = [], {}

        def counted(spelling, real):
            def counting(*args, **kwargs):
                if _runs_under(sys._getframe(1).f_code.co_filename, plugin_code, known):
                    joins.append(spelling)
                return real(*args, **kwargs)

            return counting

        # Its own patcher, so leaving the block undoes these three and nothing else.
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(pathlib.PurePath, "__truediv__", counted("/", pathlib.PurePath.__truediv__))
            patch.setattr(pathlib.PurePath, "joinpath", counted("joinpath", pathlib.PurePath.joinpath))
            patch.setattr(os.path, "join", counted("os.path.join", os.path.join))
            found = _evidence(store, repo)
        assert found is True  # control: the census ran and found the session
        # One join per slug folder lists it; anything per session per slug is extra.
        assert 201 <= len(joins) < 201 + 100, (
            f"{len(joins)} path joins by plugin code for 201 slug folders: "
            f"{ {spelling: joins.count(spelling) for spelling in sorted(set(joins))} }"
        )
