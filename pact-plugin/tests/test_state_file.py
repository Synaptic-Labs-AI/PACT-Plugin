"""Behaviour pins for shared/state_file.py and the writers routed through it.

Location: pact-plugin/tests/test_state_file.py
Summary: pins that a state-file write is all-or-nothing, that no state writer
         can write without a lock, that the sidecar lock is held across the
         whole update, that concurrent writers lose nothing, and that a no-op
         update creates nothing.
Used by: the suite. No module-level sys.path.insert — path setup is
         conftest-owned; see tests/test_path_setup_pin.py.
"""

from __future__ import annotations

import ast
import errno
import fcntl
import json
import os
import subprocess
import sys
import threading
import types
from pathlib import Path

import pytest

from fixtures.tracked_files import tracked_files as _shared_tracked_files
from shared import background_work as bw
from shared import state_file
from helpers import CHILD_PYTHON

HOOKS_DIR = Path(__file__).resolve().parents[1] / "hooks"
TEAM = "state-team"


@pytest.fixture
def config_root(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    return tmp_path


def _record(task_id: str, agent: str = "probe-coder") -> dict:
    return {
        "agent_name": agent,
        "session_id": "sid",
        "task_ids": [task_id],
        "registered_at": bw.iso_now(),
    }


def _leftover_temps(directory: Path) -> list:
    return [p.name for p in directory.iterdir() if p.name.endswith(".tmp")]


class _WritesFail:
    """A file object whose `write` raises, as a full disk would. Reads pass through."""

    def __init__(self, f):
        self._f = f

    def write(self, _data):
        raise OSError("simulated write failure")

    def __getattr__(self, name):
        return getattr(self._f, name)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._f.close()
        return False


def test_a_write_that_fails_midway_leaves_the_previous_registry_intact(
    config_root, monkeypatch
):
    """A write that fails part-way must leave the registry as it was.

    Truncating in place empties the file before the new bytes go in, so a
    failing write leaves nothing. Writing a temp file and swapping it in
    leaves the previous file untouched until the new one is complete.
    """
    assert bw.save_records([_record("1")], team_name=TEAM) is True
    registry = bw.registry_path(TEAM)

    real_fdopen = os.fdopen

    def fdopen(fd, mode="r", *args, **kwargs):
        f = real_fdopen(fd, mode, *args, **kwargs)
        return _WritesFail(f) if ("w" in mode or "+" in mode) else f

    monkeypatch.setattr(os, "fdopen", fdopen)
    assert bw.append_record(_record("2"), team_name=TEAM) is False
    monkeypatch.setattr(os, "fdopen", real_fdopen)

    records = json.loads(registry.read_text(encoding="utf-8"))["records"]
    assert [r["task_ids"] for r in records] == [["1"]], (
        "a failed write changed the registry; the previous content must "
        "survive until a complete replacement is swapped in"
    )
    assert _leftover_temps(registry.parent) == [], "a failed write left its temp file behind"


# The modules that write state files. Each must lock every write; the list
# grows as writers are routed through state_file.
STATE_WRITER_MODULES = (
    "shared/state_file.py",
    "shared/background_work.py",
    "teammate_idle.py",
    "track_files.py",
    "file_tracker.py",
    "shared/pin_credit.py",
)


def _unlocked_write_shapes(source: str) -> list:
    """Every shape in `source` that lets a state file be written without a lock."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Name) and node.id == "HAS_FLOCK":
            found.append("HAS_FLOCK")
        elif isinstance(node, ast.Try):
            catches_import_error = any(
                isinstance(h.type, ast.Name)
                and h.type.id in ("ImportError", "ModuleNotFoundError")
                for h in node.handlers
            )
            imports_fcntl = any(
                isinstance(inner, ast.Import)
                and any(alias.name == "fcntl" for alias in inner.names)
                for stmt in node.body
                for inner in ast.walk(stmt)
            )
            if catches_import_error and imports_fcntl:
                found.append("fcntl import with an ImportError fallback")
        elif (
            isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "fcntl" for t in node.targets)
            and isinstance(node.value, ast.Constant)
            and node.value.value is None
        ):
            found.append("fcntl = None")
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "truncate"
        ):
            found.append(".truncate(")
    return found


@pytest.mark.parametrize("module", STATE_WRITER_MODULES)
def test_no_state_writer_can_write_without_a_lock(module):
    """No lock fallback, no `fcntl = None`, and no truncate-in-place write."""
    source = (HOOKS_DIR / module).read_text(encoding="utf-8")
    assert _unlocked_write_shapes(source) == [], (
        f"{module} can write a state file without a lock or in place"
    )
    if module == "shared/state_file.py":
        top_level_imports = {
            alias.name
            for node in ast.parse(source).body
            if isinstance(node, ast.Import)
            for alias in node.names
        }
        assert "fcntl" in top_level_imports, "state_file.py must import fcntl at module level"


def test_the_unlocked_write_detector_sees_each_forbidden_shape():
    """Non-vacuity for the arm above: each forbidden shape is detected."""
    source = (
        "try:\n    import fcntl\n    HAS_FLOCK = True\n"
        "except ImportError:\n    fcntl = None\n"
        "def w(f):\n    f.truncate()\n"
    )
    assert sorted(set(_unlocked_write_shapes(source))) == sorted(
        {"HAS_FLOCK", "fcntl import with an ImportError fallback", "fcntl = None", ".truncate("}
    )


def test_the_sidecar_is_locked_for_the_whole_update(tmp_path, monkeypatch):
    """Guard arm: LOCK_EX on the sidecar before `apply`, LOCK_UN after the replace."""
    target = tmp_path / "teams" / "t" / "state.json"
    target.parent.mkdir(parents=True)
    target.write_text("{}", encoding="utf-8")
    events = []
    real_flock = fcntl.flock
    real_replace = os.replace

    def spy_flock(fd, op):
        events.append(("flock", op, os.fstat(fd).st_ino))
        return real_flock(fd, op)

    def spy_replace(src, dst):
        events.append(("replace",))
        return real_replace(src, dst)

    def apply(_text):
        events.append(("apply",))
        return '{"n": 1}', True, "done"

    monkeypatch.setattr(state_file.fcntl, "flock", spy_flock)
    monkeypatch.setattr(state_file.os, "replace", spy_replace)
    assert state_file.locked_update(target, apply, tmp_path / "teams") == "done"

    sidecar_inode = (target.parent / "state.json.lock").stat().st_ino
    assert [e[0] for e in events] == ["flock", "apply", "replace", "flock"], events
    assert events[0][1] == fcntl.LOCK_EX and events[3][1] == fcntl.LOCK_UN
    assert events[0][2] == sidecar_inode and events[3][2] == sidecar_inode, (
        "the lock must be taken on the sidecar, never on the replaced data file"
    )
    assert json.loads(target.read_text(encoding="utf-8")) == {"n": 1}


_APPENDER = '''
import os, sys, time
from pathlib import Path
os.environ["CLAUDE_CONFIG_DIR"] = sys.argv[1]
from shared import background_work as bw
tag, n, rendezvous = sys.argv[2], int(sys.argv[3]), Path(sys.argv[4])
(rendezvous / tag).write_text("ready")
deadline = time.time() + 30
while len(list(rendezvous.iterdir())) < 2 and time.time() < deadline:
    time.sleep(0.005)
for i in range(n):
    bw.append_record({"agent_name": tag, "session_id": "sid",
                      "task_ids": [f"{tag}-{i}"],
                      "registered_at": bw.iso_now()},
                     team_name="state-team")
'''


def test_concurrent_writers_lose_no_update(tmp_path):
    """Guard arm: two processes appending at once keep every record."""
    per_process = 40
    script = tmp_path / "appender.py"
    script.write_text(_APPENDER, encoding="utf-8")
    rendezvous = tmp_path / "rendezvous"
    rendezvous.mkdir()
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        p for p in (str(HOOKS_DIR), env.get("PYTHONPATH", "")) if p
    )
    procs = [
        subprocess.Popen(
            [CHILD_PYTHON, str(script), str(tmp_path), tag, str(per_process), str(rendezvous)],
            env=env,
        )
        for tag in ("alpha", "beta")
    ]
    for proc in procs:
        assert proc.wait(timeout=120) == 0
    registry = tmp_path / "teams" / TEAM / "background_work.json"
    records = json.loads(registry.read_text(encoding="utf-8"))["records"]
    assert len(records) == 2 * per_process


def test_a_no_op_update_on_an_absent_file_creates_nothing(tmp_path):
    """Guard arm: no file, no directory and no sidecar for an update that changes nothing."""
    target = tmp_path / "teams" / "t" / "state.json"
    result = state_file.locked_update(target, lambda text: (text, False, "untouched"), tmp_path / "teams")
    assert result == "untouched"
    assert not (tmp_path / "teams").exists()


def _hold_sidecar(target: Path) -> int:
    """An exclusive lock on `target`'s sidecar through a descriptor of its own,
    which flock treats apart from any other open of the same file."""
    fd = os.open(str(target.with_name(target.name + ".lock")), os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


def test_a_lock_held_past_the_timeout_raises_and_writes_nothing(tmp_path):
    """With a timeout, a sidecar another writer holds raises TimeoutError, an
    OSError, without running `apply`; the file keeps its content."""
    target = tmp_path / "teams" / "t" / "state.json"
    target.parent.mkdir(parents=True)
    target.write_text('{"n": 0}', encoding="utf-8")
    applied = []
    holder = _hold_sidecar(target)
    try:
        with pytest.raises(TimeoutError) as raised:
            state_file.locked_update(target, lambda text: applied.append(text) or ('{"n": 1}', True, None),
                                     tmp_path / "teams", timeout=0.1)
    finally:
        os.close(holder)
    assert isinstance(raised.value, OSError)
    assert applied == []
    assert json.loads(target.read_text(encoding="utf-8")) == {"n": 0}


def test_a_lock_freed_within_the_timeout_is_taken_and_the_update_written(tmp_path):
    """A writer polling with a timeout takes the lock once its holder lets go."""
    target = tmp_path / "teams" / "t" / "state.json"
    target.parent.mkdir(parents=True)
    target.write_text('{"n": 0}', encoding="utf-8")
    holder = _hold_sidecar(target)
    results = []
    writer = threading.Thread(target=lambda: results.append(state_file.locked_update(
        target, lambda text: ('{"n": 1}', True, "written"), tmp_path / "teams", timeout=600)))
    writer.start()
    os.close(holder)
    writer.join(timeout=600)
    assert results == ["written"]
    assert json.loads(target.read_text(encoding="utf-8")) == {"n": 1}


# ---------------------------------------------------------------------------
# Containment: a state file must stay inside its root.
# ---------------------------------------------------------------------------


def _link_team_outside(config: Path) -> Path:
    """Make teams/<TEAM> a symlink to a directory outside teams/; return that directory."""
    outside = config / "outside"
    outside.mkdir()
    (config / "teams").mkdir()
    (config / "teams" / TEAM).symlink_to(outside, target_is_directory=True)
    return outside


def test_a_symlinked_team_directory_refuses_the_write(config_root):
    """A team directory linked outside teams/ is refused, and nothing lands outside."""
    outside = _link_team_outside(config_root)
    assert bw.append_record(_record("1"), team_name=TEAM) is False
    assert sorted(p.name for p in outside.iterdir()) == [], (
        "a write through a symlinked team directory reached a directory outside teams/"
    )


def test_a_symlinked_team_directory_reads_nothing(config_root):
    """A registry reached through a team directory linked outside teams/ reads as absent."""
    outside = _link_team_outside(config_root)
    (outside / bw.REGISTRY_FILENAME).write_text(
        json.dumps({"records": [_record("1")]}), encoding="utf-8"
    )
    assert bw.load_records_for_discharge(TEAM) == [], (
        "a read followed a symlinked team directory to a registry outside teams/"
    )


def test_a_symlinked_config_root_still_writes(tmp_path, monkeypatch):
    """Guard arm: resolving both sides keeps a linked config directory working."""
    real_config = tmp_path / "real-config"
    real_config.mkdir()
    linked_config = tmp_path / "linked-config"
    linked_config.symlink_to(real_config, target_is_directory=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(linked_config))
    assert bw.append_record(_record("1"), team_name=TEAM) is True
    assert (real_config / "teams" / TEAM / bw.REGISTRY_FILENAME).is_file()


def test_a_team_link_to_a_folder_inside_teams_still_writes(config_root):
    """Guard arm: a team directory linked to another folder inside teams/ is allowed."""
    real_team = config_root / "teams" / "real-team"
    real_team.mkdir(parents=True)
    (config_root / "teams" / TEAM).symlink_to(real_team, target_is_directory=True)
    assert bw.append_record(_record("1"), team_name=TEAM) is True
    assert (real_team / bw.REGISTRY_FILENAME).is_file()


def test_a_file_directly_in_its_root_still_writes(tmp_path):
    """Guard arm: a file whose directory IS the root is inside it."""
    root = tmp_path / "session-tracking"
    state_file.write_text(root / "session.json", '{"files": []}', root)
    assert state_file.read_text(root / "session.json", root) == '{"files": []}'


# ---------------------------------------------------------------------------
# Strict decode: a caller can tell invalid bytes from an encoded U+FFFD.
# ---------------------------------------------------------------------------


def test_strict_read_raises_on_an_invalid_byte(tmp_path):
    """RED WHEN strict no longer selects errors="strict"."""
    (tmp_path / "s.json").write_bytes(b'["ok \xff"]')
    with pytest.raises(UnicodeDecodeError):
        state_file.read_text(tmp_path / "s.json", tmp_path, strict=True)


def test_default_read_still_replaces_an_invalid_byte(tmp_path):
    """Guard arm: every existing caller keeps the replacing decode."""
    (tmp_path / "s.json").write_bytes(b'["ok \xff"]')
    assert state_file.read_text(tmp_path / "s.json", tmp_path) == '["ok \ufffd"]'


def test_strict_read_accepts_an_encoded_replacement_character(tmp_path):
    """Guard arm: U+FFFD written as valid UTF-8 is content, not corruption."""
    (tmp_path / "s.json").write_bytes('["ok \ufffd"]'.encode("utf-8"))
    assert state_file.read_text(tmp_path / "s.json", tmp_path, strict=True) == '["ok \ufffd"]'


# ---------------------------------------------------------------------------
# The walk: a component swapped for a symlink after the check is refused.
# ---------------------------------------------------------------------------


def _open_descriptors() -> int:
    return len(os.listdir("/dev/fd"))


def _swap_after_resolve(monkeypatch, component: Path, target: Path) -> None:
    """Let _resolve pass, then replace `component` with a symlink to `target`."""
    real_resolve = state_file._resolve

    def resolve_then_swap(path, root):
        resolved = real_resolve(path, root)
        component.rename(component.with_name(component.name + ".moved"))
        component.symlink_to(target, target_is_directory=True)
        return resolved

    monkeypatch.setattr(state_file, "_resolve", resolve_then_swap)


def _team_and_outside(tmp_path: Path) -> tuple[Path, Path, Path]:
    root = tmp_path / "teams"
    team = root / TEAM / "inboxes"
    team.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    return root, root / TEAM, outside


def test_a_component_swapped_after_the_check_reads_nothing(tmp_path, monkeypatch):
    """RED WHEN the walk opens components without O_NOFOLLOW, or read_text opens
    the resolved path string again: the read then follows the swapped link."""
    root, team, outside = _team_and_outside(tmp_path)
    (outside / "inboxes").mkdir()
    (outside / "inboxes" / "w.json").write_text('["outside"]', encoding="utf-8")
    (team / "inboxes" / "w.json").write_text('["inside"]', encoding="utf-8")
    _swap_after_resolve(monkeypatch, team, outside)
    before = _open_descriptors()
    with pytest.raises(FileNotFoundError) as refused:
        state_file.read_text(team / "inboxes" / "w.json", root)
    assert isinstance(refused.value.__cause__, OSError), (
        "a refusal must chain its cause, so callers can tell it from absence"
    )
    assert _open_descriptors() == before, "the refused walk leaked a descriptor"


def test_a_component_swapped_after_the_check_appends_nothing(tmp_path, monkeypatch):
    """RED WHEN append_line opens the resolved path string instead of walking."""
    root, team, outside = _team_and_outside(tmp_path)
    (outside / "inboxes").mkdir()
    _swap_after_resolve(monkeypatch, team, outside)
    with pytest.raises(OSError):
        state_file.append_line(team / "inboxes" / "log.jsonl", b"x\n", root, max_file_bytes=100)
    assert list((outside / "inboxes").iterdir()) == [], "the append followed the swapped link"


def test_a_stop_after_a_close_in_the_walk_is_not_lost(tmp_path, monkeypatch):
    """RED WHEN the walk still holds the closed descriptor: its cleanup then closes
    it a second time, and that OSError replaces the exit."""
    root, team, _ = _team_and_outside(tmp_path)
    real_close, closed = os.close, []

    def close_then_stop(fd):
        real_close(fd)
        closed.append(fd)
        if len(closed) == 1:
            raise SystemExit(143)

    with monkeypatch.context() as patched:
        patched.setattr(state_file.os, "close", close_then_stop)
        with pytest.raises(SystemExit):
            state_file.open_contained_directory(team / "inboxes" / "w.json", root)
    assert len(set(closed)) == len(closed) == 2, "the walk leaked a descriptor or closed one twice"


def _swap_after_walk(monkeypatch, component: Path, target: Path) -> None:
    """Let the walk open its directory, then replace `component` with a symlink."""
    real_walk = state_file.open_contained_directory

    def walk_then_swap(path, root):
        fd = real_walk(path, root)
        component.rename(component.with_name(component.name + ".moved"))
        component.symlink_to(target, target_is_directory=True)
        return fd

    monkeypatch.setattr(state_file, "open_contained_directory", walk_then_swap)


def test_a_swap_after_the_walk_still_reads_the_walked_directory(tmp_path, monkeypatch):
    """RED WHEN read_text opens by path instead of relative to the walked descriptor."""
    root, team, outside = _team_and_outside(tmp_path)
    (outside / "inboxes").mkdir()
    (outside / "inboxes" / "w.json").write_text('["outside"]', encoding="utf-8")
    (team / "inboxes" / "w.json").write_text('["inside"]', encoding="utf-8")
    _swap_after_walk(monkeypatch, team, outside)
    assert state_file.read_text(team / "inboxes" / "w.json", root) == '["inside"]'


def test_a_swap_after_the_walk_still_appends_to_the_walked_directory(tmp_path, monkeypatch):
    """RED WHEN append_line opens by path instead of relative to the walked descriptor."""
    root, team, outside = _team_and_outside(tmp_path)
    (outside / "inboxes").mkdir()
    _swap_after_walk(monkeypatch, team, outside)
    assert state_file.append_line(team / "inboxes" / "log.jsonl", b"x\n", root, max_file_bytes=100)
    assert list((outside / "inboxes").iterdir()) == [], "the append followed the swapped link"


_NOT_ROOT = pytest.mark.skipif(
    os.geteuid() == 0, reason="root bypasses directory permission checks"
)


@_NOT_ROOT
def test_a_search_only_directory_on_the_walk_still_reads(tmp_path):
    """RED WHEN the walk opens components O_RDONLY where O_PATH exists: a
    plain path open needs only search permission, and so must the walk."""
    if not hasattr(os, "O_PATH"):
        pytest.skip("no O_PATH: the walk opens components O_RDONLY here")
    root = tmp_path / "teams"
    team = root / TEAM
    (team / "inboxes").mkdir(parents=True)
    (team / "inboxes" / "w.json").write_text("[]", encoding="utf-8")
    team.chmod(0o111)
    try:
        assert state_file.read_text(team / "inboxes" / "w.json", root) == "[]"
    finally:
        team.chmod(0o755)


@_NOT_ROOT
def test_permission_denied_on_the_walk_raises_permission_error_unwrapped(tmp_path):
    """RED WHEN the walk reports every OSError as a refusal: a directory the
    reader may not search raises PermissionError, as a plain path open does."""
    root = tmp_path / "teams"
    team = root / TEAM
    (team / "inboxes").mkdir(parents=True)
    team.chmod(0o000)
    try:
        with pytest.raises(PermissionError) as denied:
            state_file.read_text(team / "inboxes" / "w.json", root)
        assert not isinstance(denied.value, FileNotFoundError)
    finally:
        team.chmod(0o755)


@pytest.mark.parametrize("operation", ["read_text", "append_line"])
def test_another_os_error_on_the_walk_is_raised_unchanged(operation, tmp_path, monkeypatch):
    """RED WHEN the walk maps an error other than ELOOP/ENOTDIR to a refusal."""
    root = tmp_path / "teams"
    (root / TEAM / "inboxes").mkdir(parents=True)
    real_open = os.open

    def no_descriptors(path, flags, *args, **kwargs):
        if kwargs.get("dir_fd") is not None and flags & os.O_DIRECTORY:
            raise OSError(errno.EMFILE, "Too many open files")
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(state_file.os, "open", no_descriptors)
    before = _open_descriptors()
    target = root / TEAM / "inboxes" / "w.json"
    with pytest.raises(OSError) as raised:
        if operation == "read_text":
            state_file.read_text(target, root)
        else:
            state_file.append_line(target, b"x\n", root, max_file_bytes=100)
    assert raised.value.errno == errno.EMFILE and raised.value.__cause__ is None
    assert _open_descriptors() == before, "the failed walk leaked the root descriptor"


@pytest.mark.parametrize("code", [errno.ELOOP, errno.ENOTDIR], ids=["ELOOP", "ENOTDIR"])
def test_a_symlink_or_non_directory_errno_on_the_walk_is_a_refusal(code, tmp_path, monkeypatch):
    """RED WHEN either errno leaves the refusal set. Linux reports a swapped
    symlink as ENOTDIR; other kernels report ELOOP, so both are injected."""
    root = tmp_path / "teams"
    (root / TEAM / "inboxes").mkdir(parents=True)
    real_open = os.open

    def swapped(path, flags, *args, **kwargs):
        if kwargs.get("dir_fd") is not None and flags & os.O_DIRECTORY:
            raise OSError(code, os.strerror(code))
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(state_file.os, "open", swapped)
    with pytest.raises(FileNotFoundError) as refused:
        state_file.read_text(root / TEAM / "inboxes" / "w.json", root)
    assert isinstance(refused.value.__cause__, OSError)


def test_a_component_swapped_for_a_file_is_refused(tmp_path, monkeypatch):
    """RED WHEN ENOTDIR leaves the refusal set."""
    root, team, _outside = _team_and_outside(tmp_path)
    real_resolve = state_file._resolve

    def resolve_then_replace(path, root_):
        resolved = real_resolve(path, root_)
        team.rename(team.with_name(team.name + ".moved"))
        team.write_text("not a directory", encoding="utf-8")
        return resolved

    monkeypatch.setattr(state_file, "_resolve", resolve_then_replace)
    with pytest.raises(FileNotFoundError) as refused:
        state_file.read_text(team / "inboxes" / "w.json", root)
    assert isinstance(refused.value.__cause__, OSError)


def _refusal_case(case: str, tmp_path: Path, monkeypatch) -> tuple[Path, Path]:
    """A read target under root that read_text must refuse, for each refusal shape."""
    root, team, outside = _team_and_outside(tmp_path)
    if case == "out-of-root":
        team.rename(team.with_name(team.name + ".moved"))
        team.symlink_to(outside, target_is_directory=True)
    elif case == "swapped-to-symlink":
        _swap_after_resolve(monkeypatch, team, outside)
    elif case == "already-a-file":
        team.rename(team.with_name(team.name + ".moved"))
        team.write_text("not a directory", encoding="utf-8")
    return root, team / "inboxes" / "w.json"


@pytest.mark.parametrize("case", ["out-of-root", "swapped-to-symlink", "already-a-file"])
def test_a_refused_read_raises_the_public_refused_type(case, tmp_path, monkeypatch):
    """RED WHEN read_text raises a plain FileNotFoundError for a refusal: a caller
    could then tell refusal from absence only by its cause."""
    root, target = _refusal_case(case, tmp_path, monkeypatch)
    with pytest.raises(state_file.Refused) as refused:
        state_file.read_text(target, root)
    assert isinstance(refused.value, FileNotFoundError), "callers treating it as absent keep working"
    assert isinstance(refused.value.__cause__, OSError)


def test_absence_is_not_a_refusal(tmp_path):
    """Guard arm: a missing file and a missing directory raise a plain
    FileNotFoundError, never Refused, so an absence-retrying caller retries."""
    root = tmp_path / "teams"
    (root / TEAM).mkdir(parents=True)
    for target in (root / TEAM / "w.json", root / TEAM / "inboxes" / "w.json"):
        with pytest.raises(FileNotFoundError) as absent:
            state_file.read_text(target, root)
        assert not isinstance(absent.value, state_file.Refused)


def test_a_missing_directory_reads_as_plain_absence(tmp_path):
    """Guard arm: a directory that does not exist yet is absence, not refusal,
    so a caller that retries on absence still retries."""
    root = tmp_path / "teams"
    root.mkdir()
    with pytest.raises(FileNotFoundError) as absent:
        state_file.read_text(root / TEAM / "inboxes" / "w.json", root)
    assert absent.value.__cause__ is None


def test_a_team_link_inside_the_root_still_reads(tmp_path):
    """Guard arm: the walk follows the resolved path, so an in-root link still reads."""
    root = tmp_path / "teams"
    real_team = root / "real-team"
    real_team.mkdir(parents=True)
    (root / TEAM).symlink_to(real_team, target_is_directory=True)
    (real_team / "s.json").write_text("{}", encoding="utf-8")
    assert state_file.read_text(root / TEAM / "s.json", root) == "{}"


@pytest.mark.parametrize("reader", ["read_text", "_current_text"])
def test_a_directory_at_the_path_raises_and_leaks_no_descriptor(reader, tmp_path, monkeypatch):
    """`os.open` succeeds on a directory and `os.fdopen` then raises
    IsADirectoryError without closing the fd it was handed. Both readers must
    still raise IsADirectoryError, unchanged, and must close that fd.

    The fd is captured from the real `os.open` and probed with `os.fstat`
    straight after the call: EBADF means it was closed. RED WHEN the fdopen
    in either reader is no longer wrapped (the fd stays open).
    """
    root = tmp_path / "root"
    target = root / "state.json"
    target.mkdir(parents=True)

    opened = []
    real_open = os.open

    def recording_open(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        if os.fspath(path).endswith("state.json"):
            opened.append(fd)
        return fd

    monkeypatch.setattr(os, "open", recording_open)
    with pytest.raises(IsADirectoryError):
        if reader == "read_text":
            state_file.read_text(target, root)
        else:
            state_file._current_text(target)
    monkeypatch.undo()

    assert len(opened) == 1, f"control: expected one open of the target, got {opened}"
    with pytest.raises(OSError) as closed:
        os.fstat(opened[0])
    assert closed.value.errno == errno.EBADF, f"the fd was left open: {closed.value!r}"


# ---------------------------------------------------------------------------
# The older state writers: all-or-nothing writes, and production containment.
# ---------------------------------------------------------------------------

OLDER_WRITER_SEEDS = {
    "write_idle_counts": '{"seed": 1}',
    "_atomic_update_idle_counts": '{"seed": 1}',
    "save_tracked_files": '{"files": [], "session_id": "seed"}',
    "track_file": '{"files": [], "session_id": "seed"}',
    "track_edit": "[]",
}


def _json_that_cannot_serialise():
    """A `json` stand-in whose loads is real and whose dump/dumps raise."""

    def refuse(*_args, **_kwargs):
        raise ValueError("simulated serialiser fault")

    return types.SimpleNamespace(
        loads=json.loads,
        load=json.load,
        JSONDecodeError=json.JSONDecodeError,
        dump=refuse,
        dumps=refuse,
    )


@pytest.mark.parametrize("writer", sorted(OLDER_WRITER_SEEDS))
def test_a_serialisation_failure_leaves_the_previous_file_intact(writer, tmp_path, monkeypatch):
    """A writer whose serialiser fails must leave the file exactly as it was.

    Truncating in place empties the file before the new content is produced,
    so a serialiser fault leaves nothing behind.
    """
    import file_tracker
    import teammate_idle
    import track_files

    path = tmp_path / "state.json"
    path.write_text(OLDER_WRITER_SEEDS[writer], encoding="utf-8")
    stand_in = _json_that_cannot_serialise()
    if writer == "write_idle_counts":
        monkeypatch.setattr(teammate_idle, "json", stand_in)
        call = lambda: teammate_idle.write_idle_counts(str(path), {"coder": 1})  # noqa: E731
    elif writer == "_atomic_update_idle_counts":
        monkeypatch.setattr(teammate_idle, "json", stand_in)
        call = lambda: teammate_idle._atomic_update_idle_counts(  # noqa: E731
            str(path), lambda counts: {**counts, "coder": 1}
        )
    elif writer in ("save_tracked_files", "track_file"):
        monkeypatch.setattr(track_files, "get_session_tracking_file", lambda: path)
        monkeypatch.setattr(track_files, "json", stand_in)
        if writer == "save_tracked_files":
            call = lambda: track_files.save_tracked_files({"files": [], "session_id": "x"})  # noqa: E731
        else:
            call = lambda: track_files.track_file("/src/app.py", "Edit")  # noqa: E731
    else:
        monkeypatch.setattr(file_tracker, "json", stand_in)
        call = lambda: file_tracker.track_edit("/src/app.py", "coder", "Edit", str(path))  # noqa: E731
    try:
        call()
    except ValueError:
        pass
    assert path.read_text(encoding="utf-8") == OLDER_WRITER_SEEDS[writer], (
        f"{writer} changed the file when its serialiser failed"
    )


# Functions that write or read the older state files through a caller-owned
# path. Their `root` defaults to the path's own directory, so a production call
# that omits `root=` would silently give up containment.
OLDER_WRITER_HELPERS = frozenset({
    "write_idle_counts",
    "_atomic_update_idle_counts",
    "read_idle_counts",
    "check_idle_cleanup",
    "reset_idle_count",
    "track_edit",
    "check_conflict",
    "get_environment_delta",
})


def _older_writer_calls():
    """(file:line name, passes_root) for every call to an older-writer helper under hooks/."""
    calls = []
    # The index, not the working tree: an untracked scratch hook must not
    # change which production calls this scan reports.
    for path in _shared_tracked_files(HOOKS_DIR.parent, HOOKS_DIR.name):
        if path.suffix != ".py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = (
                func.id if isinstance(func, ast.Name)
                else func.attr if isinstance(func, ast.Attribute)
                else None
            )
            if name in OLDER_WRITER_HELPERS:
                site = f"{path.relative_to(HOOKS_DIR)}:{node.lineno} {name}"
                calls.append((site, any(k.arg == "root" for k in node.keywords)))
    return calls


def test_untracked_hook_cannot_join_the_root_scan(tmp_path, monkeypatch):
    """The root= scan reads the index; an untracked hook is invisible.

    Reverting ``_older_writer_calls`` to ``HOOKS_DIR.rglob("*.py")`` keeps the
    shipped tree green; this arm drives the assertion and reddens naming the
    untracked call. The seeded tracked calls are the positive control.
    """
    repo = tmp_path / "repo"
    plugin = repo / "pact-plugin"
    hooks = plugin / "hooks"
    hooks.mkdir(parents=True)
    (hooks / "known.py").write_text(
        "def f(root, path):\n"
        "    write_idle_counts(path, root=root)\n"
        "    _atomic_update_idle_counts(path, root=root)\n"
        "    read_idle_counts(path, root=root)\n"
        "    check_idle_cleanup(path, root=root)\n"
        "    reset_idle_count(path, root=root)\n"
        "    track_edit(path, root=root)\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    monkeypatch.setitem(globals(), "HOOKS_DIR", hooks)

    calls = _older_writer_calls()
    assert len(calls) >= 5, f"positive control: found only {len(calls)} calls"
    (hooks / "zzprobe.py").write_text(
        "def f(path):\n    get_environment_delta(path)\n", encoding="utf-8")

    test_every_production_call_to_an_older_state_writer_passes_a_root()


def test_every_production_call_to_an_older_state_writer_passes_a_root():
    """Production code must pass `root=`, so the tests-only default never ships."""
    calls = _older_writer_calls()
    assert len(calls) >= 5, f"found only {len(calls)} production calls; the scan is not seeing hooks/"
    missing = [site for site, passes_root in calls if not passes_root]
    assert missing == [], (
        "these production calls omit root=, so their writes are not contained "
        f"to the config root: {missing}"
    )


def test_file_tracker_main_writes_nothing_through_a_symlinked_team_directory(
    config_root, monkeypatch, capsys
):
    """The production entry point refuses a team directory linked outside teams/,
    exits 0 and prints no traceback."""
    import io

    import file_tracker

    outside = _link_team_outside(config_root)
    monkeypatch.setattr(file_tracker.pact_context, "init", lambda _data: None)
    monkeypatch.setattr(file_tracker, "frame_team_and_name", lambda _data: (TEAM, ""))
    monkeypatch.setattr(file_tracker, "resolve_agent_name", lambda _data: "coder")
    monkeypatch.setattr(file_tracker, "get_session_id", lambda: "sid")
    frame = {"tool_name": "Edit", "tool_input": {"file_path": "/src/app.py"}, "session_id": "sid"}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(frame)))
    with pytest.raises(SystemExit) as exc:
        file_tracker.main()
    assert exc.value.code == 0
    assert "Traceback" not in capsys.readouterr().err
    assert sorted(p.name for p in outside.iterdir()) == [], (
        "file_tracker.main wrote through a symlinked team directory"
    )


def test_teammate_idle_main_writes_nothing_through_a_symlinked_team_directory(
    config_root, monkeypatch
):
    """The production entry point refuses idle counts in a team directory linked outside teams/."""
    import io

    import teammate_idle

    outside = _link_team_outside(config_root)
    monkeypatch.setattr(teammate_idle.pact_context, "init", lambda _data: None)
    monkeypatch.setattr(teammate_idle, "frame_team_and_name", lambda _data: (TEAM, ""))
    monkeypatch.setattr(
        teammate_idle, "iter_team_task_jsons",
        lambda _team: iter([{"id": "3", "status": "completed", "owner": "coder"}]),
    )
    frame = {"hook_event_name": "TeammateIdle", "teammate_name": "coder"}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(frame)))
    with pytest.raises(SystemExit) as exc:
        teammate_idle.main()
    assert exc.value.code == 0
    assert sorted(p.name for p in outside.iterdir()) == [], (
        "teammate_idle.main wrote idle counts through a symlinked team directory"
    )


# --- held nonblocking locks -------------------------------------------------


def test_held_lock_rejects_contention_and_releases_on_close(tmp_path):
    path = tmp_path / "state" / "watcher.lock"
    with state_file.hold_lock_nonblocking(path, tmp_path):
        with pytest.raises(state_file.AlreadyLocked):
            with state_file.hold_lock_nonblocking(path, tmp_path):
                pass
    with state_file.hold_lock_nonblocking(path, tmp_path):
        pass


def test_held_lock_releases_after_an_exception_and_writes_no_holder_state(tmp_path):
    path = tmp_path / "state" / "watcher.lock"
    path.parent.mkdir()
    path.write_text("sentinel", encoding="utf-8")
    with pytest.raises(RuntimeError, match="boom"):
        with state_file.hold_lock_nonblocking(path, tmp_path):
            raise RuntimeError("boom")
    with state_file.hold_lock_nonblocking(path, tmp_path):
        assert path.read_text(encoding="utf-8") == "sentinel"
    assert path.read_text(encoding="utf-8") == "sentinel"


def test_held_lock_without_create_makes_neither_the_file_nor_its_directory(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    path = root / "state" / "watcher.lock"
    with pytest.raises(FileNotFoundError):
        with state_file.hold_lock_nonblocking(path, root, create=False):
            pass
    assert list(root.iterdir()) == []

    path.parent.mkdir()
    with pytest.raises(FileNotFoundError):
        with state_file.hold_lock_nonblocking(path, root, create=False):
            pass
    assert list(path.parent.iterdir()) == []


def test_held_lock_without_create_locks_a_file_that_exists(tmp_path):
    path = tmp_path / "watcher.lock"
    path.write_text("sentinel", encoding="utf-8")
    with state_file.hold_lock_nonblocking(path, tmp_path, create=False):
        with pytest.raises(state_file.AlreadyLocked):
            with state_file.hold_lock_nonblocking(path, tmp_path):
                pass
    assert path.read_text(encoding="utf-8") == "sentinel"


def test_held_lock_refuses_a_containment_escape(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    root = tmp_path / "root"
    root.mkdir()
    (root / "linked").symlink_to(outside, target_is_directory=True)
    with pytest.raises(OSError):
        with state_file.hold_lock_nonblocking(
            root / "linked" / "watcher.lock", root
        ):
            pass
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("create", [True, False])
def test_held_lock_refuses_a_parent_swapped_for_a_symlink_after_the_check(
    tmp_path, monkeypatch, create
):
    """The parent directory turns into a symlink out of the root between
    the containment check and the open: the lock is refused, and nothing is
    created or locked outside the root."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "watcher.lock").write_text("outside", encoding="utf-8")
    root = tmp_path / "root"
    parent = root / "state"
    parent.mkdir(parents=True)
    if not create:
        (parent / "watcher.lock").write_text("inside", encoding="utf-8")
    real_resolve = state_file._resolve
    checked = []

    def swap_after_check(path, root_dir):
        # Every check answers as the first did, before the swap, so only the
        # open itself can notice the symlink.
        if not checked:
            checked.append(real_resolve(path, root_dir))
            (parent / "watcher.lock").unlink(missing_ok=True)
            parent.rmdir()
            parent.symlink_to(outside, target_is_directory=True)
        return checked[0]

    monkeypatch.setattr(state_file, "_resolve", swap_after_check)
    with pytest.raises(OSError):
        with state_file.hold_lock_nonblocking(parent / "watcher.lock", root, create=create):
            pass
    assert sorted(p.name for p in outside.iterdir()) == ["watcher.lock"]
    assert (outside / "watcher.lock").read_text(encoding="utf-8") == "outside"


@pytest.mark.parametrize("create", [True, False])
def test_held_lock_refuses_a_lock_leaf_that_is_a_symlink(tmp_path, create):
    """The lock name is a symlink to a regular file inside the root: the
    leaf open refuses it rather than following it, and the target is
    neither locked nor changed."""
    root = tmp_path / "root"
    parent = root / "state"
    parent.mkdir(parents=True)
    real = parent / "real.lock"
    real.write_text("inside", encoding="utf-8")
    (parent / "watcher.lock").symlink_to(real)
    with pytest.raises(OSError) as raised:
        with state_file.hold_lock_nonblocking(parent / "watcher.lock", root, create=create):
            pass
    assert raised.value.errno == errno.ELOOP
    assert real.read_text(encoding="utf-8") == "inside"
    with open(real) as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)


@pytest.mark.parametrize("create", [True, False])
def test_held_lock_opens_the_leaf_in_the_walked_directory(tmp_path, monkeypatch, create):
    """After the walk hands back its directory, the parent is renamed and
    its name replaced by a symlink out of the root: the lock is taken in the
    walked (renamed) directory, and nothing outside is created or locked."""
    outside = tmp_path / "outside"
    outside.mkdir()
    root = tmp_path / "root"
    parent = root / "state"
    moved = root / "moved"
    parent.mkdir(parents=True)
    if not create:
        (parent / "watcher.lock").write_text("inside", encoding="utf-8")
    real_open = state_file.open_contained_directory

    def swap_after_walk(path, root_dir):
        dir_fd = real_open(path, root_dir)
        parent.rename(moved)
        parent.symlink_to(outside, target_is_directory=True)
        return dir_fd

    monkeypatch.setattr(state_file, "open_contained_directory", swap_after_walk)
    with state_file.hold_lock_nonblocking(parent / "watcher.lock", root, create=create) as lock_fd:
        assert os.fstat(lock_fd).st_ino == (moved / "watcher.lock").stat().st_ino
        with open(moved / "watcher.lock") as handle:
            with pytest.raises(BlockingIOError):
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    assert list(outside.iterdir()) == []


def test_held_lock_nested_escape_writes_no_directory_outside_root(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    root = tmp_path / "root"
    root.mkdir()
    (root / "linked").symlink_to(outside, target_is_directory=True)

    with pytest.raises(OSError):
        with state_file.hold_lock_nonblocking(
            root / "linked" / "new-child" / "watcher.lock", root
        ):
            pass

    assert list(outside.iterdir()) == []
