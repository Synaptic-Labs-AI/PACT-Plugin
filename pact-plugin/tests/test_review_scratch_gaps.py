"""Arms for review_scratch.py branches no other test covered.

Each arm pins one deletion- or refusal-deciding branch so that breaking the
branch reds the arm: the future-slack edge of the sweep's liveness rule, the
heartbeat's foreign-owner refusal, the private-root owner check, and the
identity re-check before a swept root's final rmdir.
"""

import ast
import ctypes
import errno
import io
import json
import os
import re
import tempfile
import time
import tokenize
import types
from pathlib import Path

import pytest

import review_scratch  # pyright: ignore[reportMissingImports]  # conftest adds scripts/ to sys.path

NOW = int(time.time()) + 365 * 24 * 3600  # a year past the real clock, so real ctimes read old on any date
HOUR = 3600
OWN = "11111111"


@pytest.fixture(autouse=True)
def _isolate_temp_dirs(tmp_path, monkeypatch):
    """No arm may reach the real temp directory: begin sweeps dirname(root)."""
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.delenv("PACT_REVIEW_ORPHAN_HOURS", raising=False)


@pytest.fixture
def clock(monkeypatch):
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)


def run(capsys, *argv):
    rc = review_scratch.main(list(argv))
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


def _fake_stat(st, **overrides):
    fields = {
        name: getattr(st, name)
        for name in (
            "st_mode", "st_ino", "st_dev", "st_uid", "st_gid", "st_size", "st_mtime", "st_ctime"
        )
    }
    fields.update(overrides)
    return types.SimpleNamespace(**fields)


def make_session_root(parent, tag, files, age_hours=200):
    """A marked root holding a round directory, every file aged past the orphan age."""
    root = parent / f"pact-review-{tag}"
    root.mkdir(mode=0o700)
    marker = root / review_scratch.SESSION_MARKER
    marker.write_text(tag + "\n", encoding="utf-8")
    paths = [marker]
    for relative in files:
        target = root / relative
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        target.write_text("x", encoding="utf-8")
        paths.append(target)
    stamp = NOW - age_hours * HOUR
    for path in paths:
        os.utime(path, (stamp, stamp))
    return root


def make_review_root(tmp_path, tag="0a1b2c3d"):
    root = tmp_path / f"pact-review-{tag}"
    root.mkdir(mode=0o700)
    marker = root / review_scratch.SESSION_MARKER
    marker.write_text(tag + "\n", encoding="utf-8")
    return root, marker


@pytest.mark.parametrize(("ahead_seconds", "live"), [(HOUR, True), (HOUR + 1, False)])
def test_sweep_counts_a_file_exactly_one_hour_ahead(tmp_path, capsys, clock, ahead_seconds, live):
    """A file at most 1 h in the future is live evidence; one second past it
    keeps the root unjudged as dated in the future."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    root = make_session_root(parent, "0a1b2c3d", files=("r01/old.txt", "r01/ahead.txt"))
    ahead = NOW + ahead_seconds
    os.utime(root / "r01" / "ahead.txt", (ahead, ahead))
    rc, out, err = run(capsys, "sweep", "--session", OWN, "--parent", str(parent))
    assert rc == 0, err
    payload = json.loads(out)
    assert root.is_dir() and payload["swept"] == [], payload
    reasons = {os.path.basename(item["path"]): item["reason"] for item in payload["skipped"]}
    if live:
        assert reasons.get(root.name, "<absent>").startswith("live: ")
    else:
        assert reasons.get(root.name) == "no-evidence: contents dated in the future", payload


@pytest.mark.parametrize("command", ["begin", "end", "prune"])
def test_heartbeat_refuses_a_foreign_owned_marker(tmp_path, capsys, monkeypatch, command):
    """The marker's owner is read from the descriptor the heartbeat opened."""
    root, marker = make_review_root(tmp_path)
    os.utime(marker, (1_000, 1_000))
    marker_id = (marker.stat().st_dev, marker.stat().st_ino)
    real_fstat = os.fstat

    def foreign_marker(fd):
        st = real_fstat(fd)
        if (st.st_dev, st.st_ino) == marker_id:
            return _fake_stat(st, st_uid=os.geteuid() + 1)
        return st

    monkeypatch.setattr(review_scratch.os, "fstat", foreign_marker)
    session = root.name[len(review_scratch.ROOT_PREFIX):]
    argv = {
        "begin": ("begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0"),
        "end": ("end", "--root", str(root), "--label", "r01"),
        "prune": ("prune", "--root", str(root), "--keep", "1"),
    }[command]
    rc, _out, err = run(capsys, *argv, "--session", session)
    assert rc == review_scratch.REFUSED, err
    assert "session marker must be owned by the current user" in err
    assert marker.stat().st_mtime == 1_000


def _patch_owner_for_path(monkeypatch, target):
    """Report another uid for one absolute path's lstat; dir_fd-relative reads stay real."""
    real_stat = os.stat
    target = str(target)

    def patched(path, *args, **kwargs):
        st = real_stat(path, *args, **kwargs)
        if kwargs.get("dir_fd") is None and os.fspath(path) == target:
            return _fake_stat(st, st_uid=os.geteuid() + 1)
        return st

    monkeypatch.setattr(review_scratch.os, "stat", patched)


def test_private_root_owner_check_refuses_a_foreign_child(tmp_path, monkeypatch):
    child = tmp_path / "r01"
    child.mkdir(mode=0o700)
    _patch_owner_for_path(monkeypatch, child)
    with pytest.raises(review_scratch.Refusal, match="must be owned by the current user"):
        review_scratch.check_dir_safety(str(child), "round", private_root=True)


def test_end_refuses_a_foreign_owned_round_inside_a_private_root(tmp_path, capsys, monkeypatch):
    root, _marker = make_review_root(tmp_path)
    round_dir = root / "r01"
    round_dir.mkdir(mode=0o700)
    (round_dir / "f.txt").write_text("x", encoding="utf-8")
    _patch_owner_for_path(monkeypatch, round_dir)
    session = root.name[len(review_scratch.ROOT_PREFIX):]
    rc, _out, err = run(capsys, "end", "--root", str(root), "--label", "r01", "--session", session)
    assert rc == review_scratch.REFUSED, err
    assert (round_dir / "f.txt").is_file()


def test_prune_keeps_a_foreign_owned_round_inside_a_private_root(tmp_path, capsys, monkeypatch):
    root, _marker = make_review_root(tmp_path)
    round_dir = root / "r01"
    round_dir.mkdir(mode=0o700)
    (round_dir / "f.txt").write_text("x", encoding="utf-8")
    _patch_owner_for_path(monkeypatch, round_dir)
    session = root.name[len(review_scratch.ROOT_PREFIX):]
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0", "--session", session)
    assert rc == 0, err
    assert "not owned by the current user" in err
    assert (round_dir / "f.txt").is_file()
    assert root.is_dir()


def test_sweep_never_removes_a_directory_swapped_in_before_the_rmdir(
    tmp_path, capsys, clock, monkeypatch
):
    """The swept root is cleared through its pinned descriptor; if another directory
    takes its name before the final rmdir, that directory is left and reported."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    root = make_session_root(parent, "0a1b2c3d", files=("r01/old.txt",))
    real_clear = review_scratch.clear_dir_fd
    swapped = []

    def clear_then_swap(fd, display_path, failures, warnings, touch=None, keep=None):
        real_clear(fd, display_path, failures, warnings, touch, keep=keep)
        if keep is None and not swapped:  # after the last pass, which removes the marker
            os.rename(display_path, display_path + "-pinned")
            os.mkdir(display_path, 0o700)
            (parent / os.path.basename(display_path) / "keep.txt").write_text("k", encoding="utf-8")
            swapped.append(display_path)

    monkeypatch.setattr(review_scratch, "clear_dir_fd", clear_then_swap)
    rc, out, err = run(capsys, "sweep", "--session", OWN, "--parent", str(parent))
    assert swapped, "the swap hook never ran: the arm did not reach the final rmdir"
    payload = json.loads(out)
    assert rc == review_scratch.DELETE_FAILED, err
    assert [item["error"] for item in payload["failed"]] == ["changed before removal"]
    assert (parent / os.path.basename(swapped[0]) / "keep.txt").is_file()
    assert not root.exists()


def make_leftover(parent, tag, pid, changed_ago):
    """A sweeper's aside: a marked root holding one stale file, the directory itself
    last changed changed_ago seconds before the patched now."""
    leftover = parent / f"{review_scratch.SWEEPING_PREFIX}{tag}-{pid}-0badc0de"
    leftover.mkdir(mode=0o700)
    (leftover / review_scratch.SESSION_MARKER).write_text(tag + "\n", encoding="utf-8")
    (leftover / "r01").mkdir(mode=0o700)
    (leftover / "r01" / "f.txt").write_text("x", encoding="utf-8")
    stale = NOW - 200 * HOUR
    for path in (leftover / review_scratch.SESSION_MARKER, leftover / "r01" / "f.txt"):
        os.utime(path, (stale, stale))
    changed = NOW - changed_ago
    os.utime(leftover, (changed, changed))
    return leftover


@pytest.mark.parametrize(
    "pid", [os.getpid(), 424242, 0, 9999999999], ids=["this-process", "no-such-process", "zero", "past-pid_t"]
)
@pytest.mark.parametrize(("changed_ago", "kept"), [(HOUR - 1, True), (HOUR, False)])
def test_a_leftover_is_active_for_under_one_hour_whatever_its_pid(
    tmp_path, capsys, clock, changed_ago, kept, pid
):
    """A leftover counts as a running sweeper's only while it changed less than
    one hour ago, whatever PID its name carries: a live one (this process) does
    not keep an older aside, and one no process has here (a sweeper in another
    PID namespace looks like that), PID 0 or one past pid_t does not let a
    recent aside be taken over."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    leftover = make_leftover(parent, "0a1b2c3d", pid, changed_ago)
    rc, out, err = run(capsys, "sweep", "--session", OWN, "--parent", str(parent))
    assert rc == 0, err
    payload = json.loads(out)
    assert leftover.is_dir() is kept
    if kept:
        reasons = {os.path.basename(item["path"]): item["reason"] for item in payload["skipped"]}
        assert reasons.get(leftover.name) == "sweeper running"
    else:
        assert payload["swept"] == [str(leftover)]


def test_a_recent_ctime_alone_marks_a_leftover_active(tmp_path, capsys, clock, monkeypatch):
    """mtime two hours old, ctime a minute old: the newer of the two decides."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    leftover = make_leftover(parent, "0a1b2c3d", os.getpid(), 2 * HOUR)
    real_stat = os.stat

    def recent_ctime(path, *args, **kwargs):
        st = real_stat(path, *args, **kwargs)
        if kwargs.get("dir_fd") is not None and os.fspath(path) == leftover.name:
            return _fake_stat(st, st_ctime=NOW - 60)
        return st

    monkeypatch.setattr(review_scratch.os, "stat", recent_ctime)
    rc, out, err = run(capsys, "sweep", "--session", OWN, "--parent", str(parent))
    assert rc == 0, err
    reasons = {os.path.basename(item["path"]): item["reason"] for item in json.loads(out)["skipped"]}
    assert reasons.get(leftover.name) == "sweeper running"
    assert leftover.is_dir()


def test_a_second_sweeper_leaves_a_live_sweepers_aside_alone(tmp_path, capsys, clock, monkeypatch):
    """The first sweeper stamps its aside after the rename; a second sweeper that
    runs before the first deletes it reads the aside as a running sweeper's."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    root = make_session_root(parent, "0a1b2c3d", files=("r01/old.txt",))
    real_judge = review_scratch.judge_liveness_fd
    second = []

    def judge_with_a_concurrent_sweep(fd, display, now, threshold_s, deadline, **kwargs):
        name = os.path.basename(display)
        if not second and name.startswith(review_scratch.SWEEPING_PREFIX):
            # Flag first: an inner sweeper that judges this aside must reach the real walk.
            second.append((name, None))
            second[0] = (name, review_scratch.sweep_parent(str(parent), "22222222", 96, False, []))
        return real_judge(fd, display, now, threshold_s, deadline, **kwargs)

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", judge_with_a_concurrent_sweep)
    rc, out, err = run(capsys, "sweep", "--session", OWN, "--parent", str(parent))
    assert second, "the post-rename re-check never ran on the aside"
    aside, concurrent = second[0]
    reasons = {os.path.basename(item["path"]): item["reason"] for item in concurrent["skipped"]}
    assert reasons.get(aside) == "sweeper running"
    assert concurrent["swept"] == []
    assert rc == 0, err
    assert json.loads(out)["swept"] == [str(root)]


def _sweep_a_root_recreated_during_the_recheck(tmp_path, capsys, monkeypatch):
    """Sweep a stale root; while its aside is re-judged, recreate the original name as an
    empty directory and report the aside live, so the sweep must rename it back."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    root = make_session_root(parent, "0a1b2c3d", files=("r01/old.txt",))

    def judge_live_after_a_recreate(fd, display, now, threshold_s, deadline, **kwargs):
        if os.path.basename(display).startswith(review_scratch.SWEEPING_PREFIX):
            root.mkdir(mode=0o700)
            return ("fresh", "recreated")
        return ("stale", "")

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", judge_live_after_a_recreate)
    rc, out, err = run(capsys, "sweep", "--session", OWN, "--parent", str(parent))
    assert rc == 0, err
    asides = [p.name for p in parent.iterdir() if p.name.startswith(review_scratch.SWEEPING_PREFIX)]
    assert list(root.iterdir()) == [], "the recreated root was replaced by the aside"
    assert len(asides) == 1, sorted(p.name for p in parent.iterdir())
    message = f"live after rename; left as {parent}/{asides[0]} because {root.name} exists"
    assert f"review-scratch: warning: {message}" in err
    reasons = {os.path.basename(item["path"]): item["reason"] for item in json.loads(out)["skipped"]}
    assert reasons[root.name] == message


@pytest.mark.skipif(review_scratch._native_noreplace() is None, reason="no native no-replace rename")
def test_the_rename_back_never_replaces_a_recreated_root(tmp_path, capsys, clock, monkeypatch):
    """With the existence check blinded, the native no-replace rename alone keeps
    a root recreated after the check (rename onto an empty directory succeeds)."""
    monkeypatch.setattr(review_scratch, "_name_taken_at", lambda _fd, _name: False)
    _sweep_a_root_recreated_during_the_recheck(tmp_path, capsys, monkeypatch)


def _failing_native(err):
    def native(*_args):
        ctypes.set_errno(err)
        return -1

    return (native, review_scratch.RENAME_NOREPLACE)


@pytest.mark.parametrize("native", [None, "ENOSYS", "EINVAL", "ENOTSUP", "EOPNOTSUPP"])
def test_without_native_no_replace_the_rename_back_checks_first(
    tmp_path, capsys, clock, monkeypatch, native
):
    """No native call, or one whose call or flag is unsupported, falls back to check-then-rename."""
    if native is not None and not hasattr(errno, native):
        pytest.skip(f"errno.{native} does not exist on this platform")
    found = None if native is None else _failing_native(getattr(errno, native))
    monkeypatch.setattr(review_scratch, "_native_noreplace", lambda: found)
    _sweep_a_root_recreated_during_the_recheck(tmp_path, capsys, monkeypatch)


@pytest.mark.parametrize("command", ["end", "prune"])
def test_heartbeat_rewrites_a_whitespace_only_marker(tmp_path, capsys, command):
    """End and prune replace a marker that reads blank, as begin does."""
    root, marker = make_review_root(tmp_path)
    marker.write_text("  \n", encoding="utf-8")
    session = root.name[len(review_scratch.ROOT_PREFIX):]
    argv = {
        "end": ("end", "--root", str(root), "--label", "r01"),
        "prune": ("prune", "--root", str(root), "--keep", "1"),
    }[command]
    rc, _out, err = run(capsys, *argv, "--session", session)
    assert rc == 0, err
    assert marker.read_text(encoding="utf-8") == session + "\n"


def test_the_usage_lists_begin_orphan_hours():
    """The begin usage line names --orphan-hours."""
    doc = review_scratch.__doc__ or ""
    begin = doc[doc.index("  begin  "):doc.index("  end  ")]
    assert "[--orphan-hours 96]" in begin


COMMANDS = Path(review_scratch.__file__).resolve().parent.parent / "commands"
ONE_ROUND = "valid for this round only: for a later round, use only the path the lead sends and never construct one, and write nothing into a round after the lead ends it"


def test_task_b_template_and_list_carry_the_one_round_rule():
    """The Task B template's SCRATCH text and the Task B list both carry the rule."""
    lines = (COMMANDS / "peer-review.md").read_text(encoding="utf-8").splitlines()
    template = [line for line in lines if "SCRATCH: your scratch path is" in line]
    carries = [line for line in lines if "Task B's `description` carries the review mission" in line]
    assert len(template) == 1 and ONE_ROUND in template[0]
    assert len(carries) == 1 and ONE_ROUND in carries[0]


def _stale_parent(tmp_path, marker=True):
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    root = make_session_root(parent, "0a1b2c3d", files=("r01/old.txt", "r01/sub/old.txt"))
    if not marker:
        (root / review_scratch.SESSION_MARKER).unlink()
    return parent, root


def test_sweep_refuses_a_session_that_is_not_8_hex(tmp_path, capsys, clock):
    """A loose tag such as aaaaaaaa-6fce would drop the own-session skip."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    own = make_session_root(parent, "aaaaaaaa", files=("r01/old.txt",))
    rc, out, err = run(capsys, "sweep", "--session", "aaaaaaaa-6fce", "--parent", str(parent))
    assert rc == review_scratch.USAGE, err
    assert "exactly 8 lowercase hex" in err
    assert own.is_dir()


def test_a_non_hex_begin_skips_the_sweep_and_keeps_its_own_root(tmp_path, capsys, clock):
    """Begin accepts a tag sweep refuses; the sweep command that finishes what a
    round-start sweep leaves takes only an 8-hex --session, so begin skips the sweep
    with a warning and keeps its own exit. A stale foreign root is kept too."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    own = make_session_root(parent, "aaaaaaaa", files=("r01/old.txt",))
    other = make_session_root(parent, "0a1b2c3d", files=("r01/old.txt",))
    root = parent / "pact-review-aaaaaaaa-6fce"
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", "aaaaaaaa-6fce",
        "--label", "r01", "--min-free-gb", "0",
    )
    assert rc == 0, err
    assert (
        "review-scratch: warning: sweep skipped: --session 'aaaaaaaa-6fce' is not 8 "
        "lowercase hex characters, which the sweep command requires, so no sweep command "
        "could finish what this sweep leaves\n"
    ) in err
    assert json.loads(out)["swept"] == []
    assert own.is_dir() and other.is_dir()
    assert (root / "r01" / "tmp").is_dir()


def _literal_text(token):
    """The literal text of one STRING token: its value, or for an f-string (one
    token before Python 3.12) its parts outside the replacement fields."""
    prefix = re.match(r"[A-Za-z]*", token).group()
    if "f" not in prefix.lower():
        value = ast.literal_eval(token)
        return value.decode("utf-8", "replace") if isinstance(value, bytes) else value
    body = token[len(prefix):]
    quote = body[:3] if body[:3] in ('"""', "'''") else body[0]
    inner = re.sub(r"(?<!\{)\{[^{}]*\}(?!\})", "", body[len(quote):-len(quote)])
    rest = prefix.lower().replace("f", "")
    return ast.literal_eval(f"{rest}{quote}{inner}{quote}").replace("{{", "{").replace("}}", "}")


def _strings_and_comments(path):
    """Each run of adjacent string literals as one text, joined across line breaks
    and comments, and each run of comment lines without its '#'; runs are kept apart
    by a NUL, which folding leaves in place."""
    runs, strings, comments, fstrings = [], [], [], []

    def flush(run):
        if run:
            runs.append("".join(run) if run is strings else " ".join(run))
            run.clear()

    start = getattr(tokenize, "FSTRING_START", None)  # Python 3.12+ splits f-strings
    for tok in tokenize.generate_tokens(io.StringIO(path.read_text(encoding="utf-8")).readline):
        if start is not None and tok.type == start:
            fstrings.append([])
            continue
        if fstrings:
            if tok.type == tokenize.FSTRING_MIDDLE:
                fstrings[-1].append(tok.string)
            elif tok.type == tokenize.FSTRING_END:
                text = "".join(fstrings.pop())
                (fstrings[-1] if fstrings else strings).append(text)
            continue
        if tok.type == tokenize.STRING:
            flush(comments)
            strings.append(_literal_text(tok.string))
        elif tok.type == tokenize.COMMENT:
            comments.append(tok.string.lstrip("#"))
        elif tok.type != tokenize.NL:
            flush(strings)
            flush(comments)
    flush(strings)
    flush(comments)
    return "\0".join(runs)


def test_the_non_hex_skip_no_longer_gives_the_own_root_reason():
    """validate_root ties the root's name to its session, so a non-hex session's own
    root can never be mistaken for another's. No string literal of review_scratch.py
    (adjacent literals read as one, across line breaks and comments) and no run of
    comment lines claims it."""
    text = _strings_and_comments(Path(review_scratch.__file__))
    assert "cannot recognise this session's own root" not in " ".join(text.split()).casefold()


def _wrap_up_review_scratch_order():
    """The sweep and keep-0 prune in the order wrap-up's step 3 bullet runs them."""
    lines = (COMMANDS / "wrap-up.md").read_text(encoding="utf-8").splitlines()
    bullet = [line for line in lines if line.startswith("- **Sweep review scratch**")]
    assert len(bullet) == 1, "wrap-up.md no longer has exactly one review-scratch bullet"
    found = {
        "sweep": bullet[0].find(" sweep --session 3f2a9c1e"),
        "prune": bullet[0].find("prune --session 3f2a9c1e"),
    }
    assert -1 not in found.values(), found
    return sorted(found, key=found.get)


def test_wrap_ups_sweep_keeps_a_root_an_earlier_sweep_could_not_delete(tmp_path, capsys, monkeypatch):
    """A sweep that fails to delete a dead root
    records it in this session's own root; wrap-up, replayed in the order its
    step 3 states, must read that record (exit 0, the cached line) rather than
    prune the own root first and fail on the same root again."""
    box = [NOW]
    monkeypatch.setattr(review_scratch, "_now", lambda: box[0])
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    own = make_session_root(parent, OWN, files=("r01/live.txt",), age_hours=0)
    make_session_root(parent, "0a1b2c3d", files=("r01/f.txt",))
    real_unlink = os.unlink

    def undeletable(path, *args, **kwargs):
        if path == "f.txt" and kwargs.get("dir_fd") is not None:
            raise PermissionError(errno.EACCES, "Permission denied", "f.txt")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "unlink", undeletable)
    sweep = ("sweep", "--session", OWN, "--parent", str(parent))
    rc, _out, err = run(capsys, *sweep)
    assert rc == review_scratch.DELETE_FAILED, err

    box[0] = NOW + 2 * HOUR  # the session ends later, inside the orphan age
    steps = {
        "sweep": sweep,
        "prune": ("prune", "--session", OWN, "--root", str(own), "--keep", "0"),
    }
    results = {}
    for step in _wrap_up_review_scratch_order():
        results[step] = run(capsys, *steps[step])
    rc, _out, err = results["sweep"]
    assert rc == 0, f"wrap-up's sweep failed on the root again: {err}"
    assert 'although it is stale: "cannot delete: ' in err and '(cached)";' in err, err
    assert results["prune"][0] == 0, results["prune"][2]
    assert not own.exists()


def test_a_disabled_non_hex_begin_says_nothing_about_the_sweep(tmp_path, capsys, clock):
    """With an orphan age of 0 the sweep does nothing, so a begin
    with a non-8-hex tag prints no sweep line at all, the tag warning included."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    own = make_session_root(parent, "aaaaaaaa", files=("r01/old.txt",))
    root = parent / "pact-review-aaaaaaaa-6fce"
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", "aaaaaaaa-6fce",
        "--label", "r01", "--min-free-gb", "0", "--orphan-hours", "0",
    )
    assert rc == 0, err
    assert [line for line in err.splitlines() if "sweep" in line] == [], err
    assert json.loads(out)["swept"] == []
    assert own.is_dir()


def test_a_non_hex_begin_gets_no_pasteable_sweep_command(tmp_path, capsys, monkeypatch):
    """Sweep refuses a non-hex tag, so begin's exit-3 hint never prints one."""
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=1))
    root = tmp_path / "pact-review-test"
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", "test", "--label", "r01", "--min-free-gb", "15"
    )
    assert rc == review_scratch.BELOW_THRESHOLD, err
    # The sweep never ran, so the hint says so rather than promising one.
    assert "; the sweep did not run (--session is not 8 lowercase hex characters)" in err, err
    assert "are swept after" not in err
    assert " sweep --session" not in err


@pytest.mark.parametrize("source", ["--orphan-hours 0", "PACT_REVIEW_ORPHAN_HOURS=0"])
def test_an_exit3_hint_names_what_disabled_the_sweep(tmp_path, capsys, monkeypatch, source):
    """An exit-3 begin whose sweep is disabled names the flag or the
    environment variable that set the age to 0."""
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=1))
    argv = ["begin", "--root", str(tmp_path / f"pact-review-{OWN}"), "--session", OWN,
            "--label", "r01", "--min-free-gb", "15"]
    if source.startswith("--"):
        argv += ["--orphan-hours", "0"]
    else:
        monkeypatch.setenv("PACT_REVIEW_ORPHAN_HOURS", "0")
    rc, out, err = run(capsys, *argv)
    assert rc == review_scratch.BELOW_THRESHOLD, err
    assert f"; the sweep is disabled ({source})" in err, err


def test_an_exit3_begin_with_a_bad_orphan_age_env_says_why_the_sweep_did_not_run(
    tmp_path, capsys, monkeypatch
):
    """A bad PACT_REVIEW_ORPHAN_HOURS skips begin's sweep, so its exit-3
    hint names that error, and no sweep summary line reports an age never used."""
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=1))
    monkeypatch.setenv("PACT_REVIEW_ORPHAN_HOURS", "12")
    rc, out, err = run(
        capsys, "begin", "--root", str(tmp_path / f"pact-review-{OWN}"), "--session", OWN,
        "--label", "r01", "--min-free-gb", "15",
    )
    message = "orphan age must be 0 (disabled) or at least 24 hours: 12 (from PACT_REVIEW_ORPHAN_HOURS)"
    assert rc == review_scratch.BELOW_THRESHOLD, err
    assert out == ""
    assert f"; the sweep did not run ({message})" in err, err
    assert f"review-scratch: warning: sweep skipped: {message}\n" in err, err
    assert "review-scratch: sweep parent=" not in err, "a skipped sweep printed a summary line"
    assert "are swept after" not in err


def _unjudged_cases():
    def walk_limit(monkeypatch, root, parent):
        # The depth cap: the sweep command has no entry cap.
        monkeypatch.setattr(review_scratch, "WALK_DEPTH_LIMIT", 1)
        return "walk-limit"

    def mount_point(monkeypatch, root, parent):
        sub_ino = (root / "r01" / "sub").stat().st_ino
        real_stat = os.stat

        def other_device(path, *args, **kwargs):
            st = real_stat(path, *args, **kwargs)
            return _fake_stat(st, st_dev=st.st_dev + 1) if st.st_ino == sub_ino else st

        monkeypatch.setattr(review_scratch.os, "stat", other_device)
        return f"cannot judge: mount point at {json.dumps(str(root / 'r01' / 'sub'))}"

    def fd_exhaustion(monkeypatch, root, parent):
        real_open = os.open

        def no_fds(path, *args, **kwargs):
            if path == root.name:
                raise OSError(errno.EMFILE, "Too many open files")
            return real_open(path, *args, **kwargs)

        monkeypatch.setattr(review_scratch.os, "open", no_fds)
        return "cannot open: [Errno 24] Too many open files"

    def unreadable_entry(monkeypatch, root, parent):
        real_stat = os.stat

        def denied(path, *args, **kwargs):
            if path == root.name:
                raise PermissionError(errno.EACCES, "Permission denied")
            return real_stat(path, *args, **kwargs)

        monkeypatch.setattr(review_scratch.os, "stat", denied)
        return "unreadable: [Errno 13] Permission denied"

    def bad_marker(monkeypatch, root, parent):
        marker = root / review_scratch.SESSION_MARKER
        marker.unlink()
        marker.mkdir()
        return "marker: session marker must be a regular file"

    def round_probe(monkeypatch, root, parent):
        (root / review_scratch.SESSION_MARKER).unlink()

        def broken(_fd):
            raise OSError(errno.EIO, "I/O error")

        monkeypatch.setattr(review_scratch, "_has_round_dir", broken)
        return f"cannot judge: {root}: [Errno 5] I/O error"

    def after_rename(monkeypatch, root, parent):
        real_judge = review_scratch.judge_liveness_fd
        calls = []

        def stale_then_limit(fd, display, now, threshold_s, deadline, **kwargs):
            calls.append(display)
            return real_judge(fd, display, now, threshold_s, deadline, **kwargs) if len(calls) == 1 else ("walk-limit", "")

        monkeypatch.setattr(review_scratch, "judge_liveness_fd", stale_then_limit)
        return "walk-limit after rename"

    def after_rename_error(monkeypatch, root, parent):
        real_judge = review_scratch.judge_liveness_fd
        calls = []

        def stale_then_error(fd, display, now, threshold_s, deadline, **kwargs):
            calls.append(display)
            if len(calls) == 1:
                return real_judge(fd, display, now, threshold_s, deadline, **kwargs)
            return ("error", "mount point at X")

        monkeypatch.setattr(review_scratch, "judge_liveness_fd", stale_then_error)
        return "cannot judge after rename: mount point at X"

    return [
        walk_limit, mount_point, fd_exhaustion, unreadable_entry, bad_marker, round_probe,
        after_rename, after_rename_error,
    ]


@pytest.mark.parametrize("case", _unjudged_cases(), ids=lambda case: case.__name__)
def test_sweep_names_every_root_it_keeps_without_judging(tmp_path, capsys, clock, monkeypatch, case):
    """Each path that keeps a root without a liveness verdict prints the root
    and its reason, so an operator can remove it by hand."""
    parent, root = _stale_parent(tmp_path)
    reason = case(monkeypatch, root, parent)
    rc, out, err = run(capsys, "sweep", "--session", OWN, "--parent", str(parent))
    assert rc == 0, err
    assert root.is_dir()
    line = [x for x in err.splitlines() if x.startswith(review_scratch.UNJUDGED_PREFIX)]
    assert len(line) == 1, err
    assert line[0].startswith(f"{review_scratch.UNJUDGED_PREFIX}{root} without judging it: {reason}"), line[0]


def test_an_exit3_begin_names_the_roots_kept_without_judging(tmp_path, capsys, clock, monkeypatch):
    """The free-space refusal lists each unjudged root, here one kept for the
    entry limit, which only the sweep command judges again."""
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=1))
    monkeypatch.setattr(review_scratch, "WALK_LIMIT", 1)
    parent, stale = _stale_parent(tmp_path)
    root = parent / f"pact-review-{OWN}"
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01", "--min-free-gb", "15"
    )
    assert rc == review_scratch.BELOW_THRESHOLD, err
    assert f"{review_scratch.UNJUDGED_PREFIX}{stale} without judging it: entry-limit" in err
    summary = "the sweep kept 1 root(s) without judging them for a lasting reason (listed below)"
    kept = f"{review_scratch.UNJUDGED_PREFIX}{stale} without judging it: entry-limit"
    assert summary in err
    assert err.index(summary) < err.index(kept), "the kept roots print above the line that says below"
    assert stale.is_dir()


class _OrderedListing:
    """A scandir iterator whose entries come in a forced order."""

    def __init__(self, it, order):
        entries = list(it)
        it.close()
        if order == "reversed":
            entries.reverse()
        elif order == "marker-first":
            entries.sort(key=lambda e: e.name != review_scratch.SESSION_MARKER)
        elif order == "marker-last":
            entries.sort(key=lambda e: e.name == review_scratch.SESSION_MARKER)
        self._entries = iter(entries)

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._entries)

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.mark.parametrize("order", ["natural", "reversed", "marker-first", "marker-last"])
def test_a_running_delete_keeps_its_aside_active(tmp_path, capsys, monkeypatch, order):
    """The deleting sweeper re-stamps the aside at each directory it enters, so a
    delete that outlives LEFTOVER_ACTIVE_SECONDS still reads as active.

    Each listing order is forced, so the arm does not depend on the filesystem's
    own order. Only unlinks inside r01/a and r01/b are judged: in some orders the
    marker is unlinked after r01 is removed, which sets the aside's mtime to the
    real time, and the fake clock reads that as hours old."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    make_session_root(parent, "0a1b2c3d", files=("r01/a/f1.txt", "r01/b/f2.txt"))
    clock = [NOW]
    monkeypatch.setattr(review_scratch, "_now", lambda: clock[0])
    real_unlink = os.unlink
    seen = []

    def unlink_and_age(path, *args, **kwargs):
        aside = [p for p in parent.iterdir() if p.name.startswith(review_scratch.SWEEPING_PREFIX)]
        if aside and path in ("f1.txt", "f2.txt"):
            if not seen:
                clock[0] = NOW + 2 * HOUR  # the delete has now run past the active window
            seen.append(os.stat(aside[0], follow_symlinks=False))
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "unlink", unlink_and_age)
    if order != "natural":
        real_scandir = os.scandir
        monkeypatch.setattr(
            review_scratch.os, "scandir", lambda path=".": _OrderedListing(real_scandir(path), order)
        )
    rc, out, err = run(capsys, "sweep", "--session", OWN, "--parent", str(parent))
    assert rc == 0, err
    assert len(seen) >= 2, "the delete never reached a second file"
    assert review_scratch._leftover_active(seen[-1]), "the aside looked abandoned mid-delete"
