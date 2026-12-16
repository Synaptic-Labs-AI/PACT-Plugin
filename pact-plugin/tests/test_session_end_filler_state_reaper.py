"""
Tests for cleanup_old_filler_state (session_end.py) — the TTL reaper for
the filler-gradient counter state (issue #1657).

Smoke-level CODE-phase arms: TTL expiry, fresh-file retention, symlink
skip, non-file skip (never rmtree), missing root, and default-root
resolution via CLAUDE_CONFIG_DIR. The reaper owns FILES in a PACT-owned
root, so the guards under test are the ones the plan pins: no
name-pattern gate, skip symlinks, never rmtree non-files.
"""

import os
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

import session_end
from session_end import cleanup_old_filler_state
from shared import state_file


def _touch(root: Path, name: str, age_days: float) -> Path:
    """Create `root/name` as a regular file backdated to `age_days` ago."""
    root.mkdir(parents=True, exist_ok=True)
    path = root / name
    path.write_text('{"total": 1}', encoding="utf-8")
    stamp = time.time() - age_days * 86400
    os.utime(path, (stamp, stamp))
    return path


def test_reaps_expired_file_keeps_fresh_file(tmp_path):
    root = tmp_path / "pact-filler-state"
    old = _touch(root, "old-session.json", age_days=40)
    fresh = _touch(root, "live-session.json", age_days=1)
    reaped, skipped = cleanup_old_filler_state(state_base_dir=str(root))
    assert (reaped, skipped) == (1, 0)
    assert not old.exists()
    assert fresh.exists()


def test_skips_symlinks_even_when_stale(tmp_path):
    """A planted or convenience symlink is never followed and never
    unlinked, whatever its age."""
    root = tmp_path / "pact-filler-state"
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    root.mkdir(parents=True, exist_ok=True)
    link = root / "planted.json"
    link.symlink_to(outside)
    stale = time.time() - 40 * 86400
    os.utime(link, (stale, stale), follow_symlinks=False)
    reaped, _skipped = cleanup_old_filler_state(state_base_dir=str(root))
    assert reaped == 0
    assert link.is_symlink()
    assert outside.exists()


def test_never_rmtrees_directories_in_the_root(tmp_path):
    """A directory inside the state root is not the reaper's to remove:
    it stays untouched, and its stale contents stay with it."""
    root = tmp_path / "pact-filler-state"
    nested = root / "unexpected-dir"
    _touch(nested, "inner.json", age_days=90)
    reaped, _skipped = cleanup_old_filler_state(state_base_dir=str(root))
    assert reaped == 0
    assert (nested / "inner.json").exists()


def test_unexpected_entries_are_skipped_silently(tmp_path):
    """TEST-phase O3 pin: a directory and a symlink inside the root are
    neither reaped nor COUNTED as skipped — `skipped` is reserved for
    stat failures on regular files (an OSError branch no portable fixture
    can reach: entries that fail is_file()/is_symlink() read as False).
    The observable contract: unexpected entry types vanish from BOTH
    counters and stay on disk."""
    root = tmp_path / "pact-filler-state"
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    root.mkdir(parents=True, exist_ok=True)
    (root / "unexpected-dir").mkdir()
    (root / "planted.json").symlink_to(outside)
    reaped, skipped = cleanup_old_filler_state(state_base_dir=str(root))
    assert (reaped, skipped) == (0, 0)
    assert (root / "unexpected-dir").is_dir()
    assert (root / "planted.json").is_symlink()
    assert outside.exists()


def test_a_watcher_lock_name_that_is_no_regular_file_counts_as_skipped(tmp_path):
    """A directory or a symlink at a watcher-lock name is left alone and
    counted as skipped, stale or not."""
    root = tmp_path / "pact-filler-state"
    outside = _touch(tmp_path / "outside", "target", age_days=40)
    root.mkdir(parents=True, exist_ok=True)
    (root / "wait-dir.lock").mkdir()
    (root / "wait-link.lock").symlink_to(outside)
    (root / "wait-dangling.lock").symlink_to(tmp_path / "missing")
    reaped, skipped = cleanup_old_filler_state(state_base_dir=str(root))
    assert (reaped, skipped) == (0, 3)
    assert (root / "wait-dir.lock").is_dir()
    assert (root / "wait-link.lock").is_symlink() and outside.exists()
    assert (root / "wait-dangling.lock").is_symlink()


def test_missing_root_is_a_noop(tmp_path):
    assert cleanup_old_filler_state(
        state_base_dir=str(tmp_path / "nothing-here")
    ) == (0, 0)


def test_default_root_resolves_under_claude_config_dir(
    tmp_path, monkeypatch
):
    """With no override, the reaper reads <CLAUDE_CONFIG_DIR>/
    pact-filler-state — the same call-time env read the hook uses, so a
    redirected config root redirects BOTH the writer and the reaper."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    _touch(tmp_path / "pact-filler-state", "stale.json", age_days=31)
    reaped, _skipped = cleanup_old_filler_state()
    assert reaped == 1
    assert not (tmp_path / "pact-filler-state" / "stale.json").exists()


def test_unheld_watcher_lock_is_reaped_after_one_day_and_other_state_after_thirty(
    tmp_path,
):
    """An unheld watcher lock belongs to a watch that has ended, so it goes
    after a day; counter state of the same age stays for its 30 days."""
    root = tmp_path / "pact-filler-state"
    stale = _touch(root, "wait-stale.lock", age_days=2)
    fresh = _touch(root, "wait-fresh.lock", age_days=0.5)
    counters = _touch(root, "session.json", age_days=2)
    old_counters = _touch(root, "old-session.json", age_days=40)
    reaped, skipped = cleanup_old_filler_state(state_base_dir=str(root))
    assert (reaped, skipped) == (2, 0)
    assert not stale.exists() and not old_counters.exists()
    assert fresh.exists() and counters.exists()
    assert session_end._WATCHER_LOCK_MAX_AGE_DAYS == 1
    assert session_end._FILLER_STATE_MAX_AGE_DAYS == 30


def test_a_caller_ttl_shorter_than_a_day_applies_to_watcher_locks_too(tmp_path):
    root = tmp_path / "pact-filler-state"
    lock = _touch(root, "wait-x.lock", age_days=0.5)
    assert cleanup_old_filler_state(
        state_base_dir=str(root), max_age_days=0.25
    ) == (1, 0)
    assert not lock.exists()


def test_backdated_live_lock_survives_cleanup_and_rejects_a_contender(tmp_path):
    root = tmp_path / "pact-filler-state"
    stale = _touch(root, "wait-live.lock", age_days=40)

    with state_file.hold_lock_nonblocking(stale, root) as incumbent_fd:
        incumbent = os.fstat(incumbent_fd)
        reaped, skipped = cleanup_old_filler_state(state_base_dir=str(root))
        assert (reaped, skipped) == (0, 1)
        assert stale.exists()
        with pytest.raises(state_file.AlreadyLocked):
            with state_file.hold_lock_nonblocking(stale, root):
                raise AssertionError("a second watcher acquired the same identity")
        current = stale.stat()
        assert (current.st_dev, current.st_ino) == (
            incumbent.st_dev,
            incumbent.st_ino,
        )

    assert cleanup_old_filler_state(state_base_dir=str(root)) == (1, 0)
    assert not stale.exists()


def test_replaced_watcher_lock_identity_is_not_unlinked(tmp_path, monkeypatch):
    root = tmp_path / "pact-filler-state"
    stale = _touch(root, "wait-replaced.lock", age_days=40)
    original = state_file.hold_lock_nonblocking

    @contextmanager
    def replace_after_lock(path, base, **kwargs):
        with original(path, base, **kwargs) as lock_fd:
            path.unlink()
            _touch(root, path.name, age_days=1)
            yield lock_fd

    monkeypatch.setattr(
        session_end.state_file, "hold_lock_nonblocking", replace_after_lock
    )
    assert cleanup_old_filler_state(state_base_dir=str(root)) == (0, 1)
    assert stale.exists()
    assert stale.stat().st_mtime > time.time() - 2 * 86400


def test_lock_file_no_longer_regular_under_the_lock_counts_as_skipped(
    tmp_path, monkeypatch
):
    """The lock file's name turns into a symlink between the reaper's age
    probe and its lock: the entry is left alone and counted as skipped."""
    root = tmp_path / "pact-filler-state"
    stale = _touch(root, "wait-swapped.lock", age_days=40)
    target = _touch(tmp_path / "elsewhere", "target", age_days=40)
    original = state_file.hold_lock_nonblocking

    @contextmanager
    def symlink_after_lock(path, base, **kwargs):
        with original(path, base, **kwargs) as lock_fd:
            path.unlink()
            path.symlink_to(target)
            yield lock_fd

    monkeypatch.setattr(
        session_end.state_file, "hold_lock_nonblocking", symlink_after_lock
    )
    assert cleanup_old_filler_state(state_base_dir=str(root)) == (0, 1)
    assert stale.is_symlink() and target.exists()


def _spy_on_lock(monkeypatch):
    """Record every lock the reaper takes, still taking it for real."""
    original = state_file.hold_lock_nonblocking
    taken = []

    @contextmanager
    def recording(path, base, **kwargs):
        taken.append(Path(path).name)
        with original(path, base, **kwargs) as lock_fd:
            yield lock_fd

    monkeypatch.setattr(session_end.state_file, "hold_lock_nonblocking", recording)
    return taken


def test_fresh_watcher_lock_is_never_locked_by_the_reaper(tmp_path, monkeypatch):
    """Only a lock file already past the TTL is locked: locking a fresh one
    would make a watcher arming at that moment see its lock as held."""
    root = tmp_path / "pact-filler-state"
    fresh = _touch(root, "wait-fresh.lock", age_days=0.5)
    stale = _touch(root, "wait-stale.lock", age_days=2)
    taken = _spy_on_lock(monkeypatch)
    assert cleanup_old_filler_state(state_base_dir=str(root)) == (1, 0)
    assert taken == ["wait-stale.lock"]
    assert fresh.exists() and not stale.exists()


def test_watcher_arming_during_cleanup_of_a_fresh_lock_is_not_rejected(
    tmp_path, monkeypatch
):
    """While the reaper is inside its pass over a fresh lock file, a watcher
    taking that lock succeeds."""
    root = tmp_path / "pact-filler-state"
    fresh = _touch(root, "wait-fresh.lock", age_days=0.5)
    real_stat = Path.stat
    outcomes = []

    def arm_during_stat(self, *args, **kwargs):
        if self.name == fresh.name and not outcomes:
            outcomes.append("arming")
            with state_file.hold_lock_nonblocking(fresh, root):
                outcomes.append("armed")
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", arm_during_stat)
    assert cleanup_old_filler_state(state_base_dir=str(root)) == (0, 0)
    assert outcomes == ["arming", "armed"]


def test_lock_renewed_before_the_reaper_locks_it_is_kept(tmp_path, monkeypatch):
    """A watcher that took and released a stale lock between the reaper's
    age probe and its lock has renewed the file; the age is read again
    under the lock, so the file stays."""
    root = tmp_path / "pact-filler-state"
    stale = _touch(root, "wait-renewed.lock", age_days=40)
    original = state_file.hold_lock_nonblocking

    @contextmanager
    def renew_then_lock(path, base, **kwargs):
        os.utime(path)
        with original(path, base, **kwargs) as lock_fd:
            yield lock_fd

    monkeypatch.setattr(session_end.state_file, "hold_lock_nonblocking", renew_then_lock)
    assert cleanup_old_filler_state(state_base_dir=str(root)) == (0, 0)
    assert stale.exists()


def test_lock_file_gone_before_the_reaper_locks_it_is_not_recreated(
    tmp_path, monkeypatch
):
    """The lock file is removed between the reaper's age probe and its lock.
    The reaper counts it as skipped and leaves no file behind."""
    root = tmp_path / "pact-filler-state"
    stale = _touch(root, "wait-gone.lock", age_days=40)
    original = state_file.hold_lock_nonblocking

    @contextmanager
    def unlink_then_lock(path, base, **kwargs):
        path.unlink()
        with original(path, base, **kwargs) as lock_fd:
            yield lock_fd

    monkeypatch.setattr(session_end.state_file, "hold_lock_nonblocking", unlink_then_lock)
    assert cleanup_old_filler_state(state_base_dir=str(root)) == (0, 1)
    assert not stale.exists()


def test_only_lock_files_get_the_held_lock_exemption(tmp_path):
    """A stale state file is reaped whether or not something holds a lock on
    it; the live-holder skip belongs to watcher lock files alone."""
    root = tmp_path / "pact-filler-state"
    stale = _touch(root, "wait-notes.json", age_days=40)
    with state_file.hold_lock_nonblocking(stale, root):
        assert cleanup_old_filler_state(state_base_dir=str(root)) == (1, 0)
    assert not stale.exists()


def _lock_with_record(root: Path, name: str, record: str, age_days: float = 0.1) -> Path:
    path = _touch(root, name, age_days)
    path.write_text(record, encoding="utf-8")
    stamp = time.time() - age_days * 86400
    os.utime(path, (stamp, stamp))
    return path


def test_watcher_lock_whose_watch_has_ended_is_reaped_at_any_age(tmp_path):
    """An unheld lock whose recorded until has passed goes on the next run,
    however young; one whose until is ahead, or whose record names none or
    cannot be read, keeps the day rule."""
    root = tmp_path / "pact-filler-state"
    ended = _lock_with_record(root, "wait-s-ended.lock", '{"pid": 1, "until": 1}')
    ahead = _lock_with_record(
        root, "wait-s-ahead.lock", '{"pid": 1, "until": %d}' % (time.time() + 600)
    )
    no_until = _lock_with_record(root, "wait-s-none.lock", '{"pid": 1}')
    torn = _lock_with_record(root, "wait-s-torn.lock", '{"pid": 1, "unt')
    flag = _lock_with_record(root, "wait-s-bool.lock", '{"pid": 1, "until": true}')
    assert cleanup_old_filler_state(state_base_dir=str(root)) == (1, 0)
    assert not ended.exists()
    assert ahead.exists() and no_until.exists() and torn.exists() and flag.exists()


def test_held_watcher_lock_whose_watch_has_ended_is_kept(tmp_path):
    root = tmp_path / "pact-filler-state"
    ended = _lock_with_record(root, "wait-s-held.lock", '{"pid": 1, "until": 1}')
    with state_file.hold_lock_nonblocking(ended, root):
        assert cleanup_old_filler_state(state_base_dir=str(root)) == (0, 1)
        assert ended.exists()
    assert cleanup_old_filler_state(state_base_dir=str(root)) == (1, 0)
    assert not ended.exists()
