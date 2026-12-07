"""
Location: pact-plugin/tests/test_earlier_canonical_bucket.py
Summary: A canonical bucket of this repository under an earlier id (the origin
renamed, transferred or respelled) is not read, but a read names it once with
the command that moves it into this checkout's id, and `project-id show` gives
it that command. Placement takes only a file row linked by a memory saved after
this checkout's clone (dated), never a file that merely exists here, so an
unrelated bucket sharing a README stays silent, as does one whose rows lie
elsewhere; and a store whose other buckets have no row under this checkout asks
git nothing more.
Used by: pytest; drives PACTMemory._read_project_scopes and the CLI's
`project-id show` on a real repository and store.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from fixtures.identity_git import assert_outside_repository, make_repo, run_git

from scripts import memory_api
from scripts.database import db_connection, ensure_initialized
from scripts.memory_api import PACTMemory

OLD = "github.com/acme/widget"
NEW = "github.com/acme/renamed"
SHARED = "github.com/a/x"
ELSEWHERE = "github.com/other/thing"
LIVE = "github.com/acme/beta"
NESTED = "github.com/acme/lib"
OLD_STAMP = "2020-01-01T00:00:00+00:00"


def _later() -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()


def _memory(conn, memory_id, bucket, stamp, path=None):
    conn.execute(
        "INSERT INTO memories (id, context, project_id, created_at, updated_at) "
        "VALUES (?, 'c', ?, ?, ?)",
        (memory_id, bucket, stamp, stamp),
    )
    if path is not None:
        conn.execute(
            "INSERT INTO files (id, path, project_id) VALUES (?, ?, ?)",
            ("f-" + memory_id, str(path), bucket),
        )
        conn.execute(
            "INSERT INTO memory_files (memory_id, file_id) VALUES (?, ?)",
            (memory_id, "f-" + memory_id),
        )


def _fresh(monkeypatch, repo):
    monkeypatch.chdir(repo)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    for name in ("_LEGACY_SCOPE_CACHE", "_EARLIER_CANONICAL", "_EARLIER_CANONICAL_WARNED"):
        getattr(memory_api, name).clear()


@pytest.fixture
def renamed(tmp_path, monkeypatch):
    """A checkout whose origin was renamed after it saved a memory linked to a
    file in it (and one with no file); a bucket of another repository linked
    (in 2020) to the README this checkout also has; one whose row lies
    elsewhere; and a live repository beta whose memory, saved after this
    clone, links a file here while its other memory links its own file."""
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "widget", remote="https://github.com/acme/widget.git")
    (repo / "src").mkdir()
    (repo / "src" / "a.py").write_text("x\n", encoding="utf-8")
    (repo / "README").write_text("r\n", encoding="utf-8")
    elsewhere = tmp_path / "other" / "b.py"
    elsewhere.parent.mkdir()
    elsewhere.write_text("y\n", encoding="utf-8")
    beta = make_repo(tmp_path / "beta", remote="https://github.com/acme/beta.git")
    (beta / "own.py").write_text("z\n", encoding="utf-8")
    lib = make_repo(repo / "vendor" / "lib", remote="https://github.com/acme/lib.git")
    (lib / "l.py").write_text("l\n", encoding="utf-8")
    store = tmp_path / "store.db"
    with db_connection(store) as conn:
        ensure_initialized(conn)
        _memory(conn, "m1", OLD, _later(), repo / "src" / "a.py")
        _memory(conn, "m2", SHARED, OLD_STAMP, repo / "README")
        _memory(conn, "m3", ELSEWHERE, _later(), elsewhere)
        _memory(conn, "m1b", OLD, _later())
        # This checkout's own memory linked to the same file row: it is not
        # OLD's, so it neither dates OLD nor counts among OLD's linked ones.
        _memory(conn, "m8", NEW, _later())
        conn.execute("INSERT INTO memory_files (memory_id, file_id) VALUES ('m8', 'f-m1')")
        _memory(conn, "m4", LIVE, _later(), repo / "src" / "a.py")
        _memory(conn, "m5", LIVE, _later(), beta / "own.py")
        _memory(conn, "m6", NESTED, _later(), repo / "src" / "a.py")
        _memory(conn, "m7", NESTED, _later(), lib / "l.py")
        conn.commit()
    run_git("remote", "set-url", "origin", "git@github.com:Acme/Renamed.git", cwd=repo)
    _fresh(monkeypatch, repo)
    return repo, store


def test_a_renamed_origins_placed_bucket_is_named_with_its_command(renamed, caplog):
    """RED WHEN an earlier canonical bucket placed in this checkout is hidden
    with no notice, or when another repository's bucket is named: one whose
    only row here is a README it shares (linked before this clone), or one
    whose rows lie outside this checkout."""
    _repo, store = renamed
    memory = PACTMemory(session_id="s", db_path=store)
    with caplog.at_level(logging.WARNING):
        assert memory._read_project_scopes() == (NEW,)
        memory._read_project_scopes()
    notices = [r.getMessage() for r in caplog.records if "is not this checkout's id" in r.getMessage()]
    assert len(notices) == 1, notices
    assert f"project bucket {OLD!r} holds 2 memories, 1 linked to files in this checkout" in notices[0], notices
    assert "may be this repository under an earlier id" in notices[0], notices
    assert "transferred" not in notices[0], notices
    assert f"--from={OLD}" in notices[0] and f"--to={NEW}" in notices[0], notices
    assert SHARED not in caplog.text and ELSEWHERE not in caplog.text
    assert LIVE not in caplog.text, "a live repository cross-linking one file here was named"
    assert NESTED not in caplog.text, "a checkout nested in this one was named"


def test_the_earlier_id_answer_lives_one_detection_pass(renamed):
    """The earlier-id answer is kept only while a detection pass is open and
    is emptied when it ends, as the read-scope cache is. RED WHEN it outlives
    the pass, or is kept by a read outside any pass."""
    from scripts import memory_api

    _repo, store = renamed
    memory_api._EARLIER_CANONICAL.clear()
    PACTMemory(session_id="s", db_path=store)._read_project_scopes()
    assert memory_api._EARLIER_CANONICAL == {}
    with memory_api.detection_pass():
        PACTMemory(session_id="s", db_path=store)._read_project_scopes()
        assert memory_api._EARLIER_CANONICAL
    assert memory_api._EARLIER_CANONICAL == {}


def test_a_read_verb_judges_the_buckets_once(renamed, monkeypatch):
    """A read verb outside a detection pass judges its scope once: the scope
    _ensure_ready_for_read computed is the one the verb reads. RED WHEN the
    verb computes it again."""
    from unittest.mock import patch

    from scripts import memory_api

    _repo, store = renamed
    calls = []
    real = memory_api.PACTMemory._earlier_canonical_buckets

    def counting(self, *args, **kwargs):
        calls.append(1)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(memory_api.PACTMemory, "_earlier_canonical_buckets", counting)
    memory = PACTMemory(session_id="s", db_path=store)
    calls.clear()
    with patch("scripts.memory_api._ensure_ready"):
        memory.list(limit=5)
    assert len(calls) == 1, calls
    # A verb that does not take a prepared scope leaves none behind: one
    # left over from an earlier read (planted here, since `get` by full id
    # prepares none) is cleared when the verb's store call ends.
    memory._ready_read_scope = ("left", "over")
    with patch("scripts.memory_api._ensure_ready"):
        memory.get("0" * 32)
    assert getattr(memory, "_ready_read_scope", None) is None


def test_status_names_the_earlier_id_as_project_id_show_does(renamed):
    """status's census is the one project-id show builds: the earlier id is
    an earlier_id row with its rekey command. RED WHEN status passes no
    earlier ids and lists it as another bucket with no command."""
    from unittest.mock import patch

    _repo, store = renamed
    memory = PACTMemory(session_id="s", db_path=store)
    with patch("scripts.memory_api._ensure_ready"):
        status = memory.get_status()
    rows = {row["id"]: row for row in status["project_candidates"]}
    assert rows[OLD]["relation"] == "earlier_id", rows
    assert rows[OLD]["rekey"] and "project-id rekey" in rows[OLD]["rekey"], rows


def test_project_id_show_gives_the_earlier_id_a_rekey_command(renamed, capsys):
    from scripts.cli import main

    _repo, store = renamed
    with pytest.raises(SystemExit) as exit_info:
        main(["project-id", "show", "--db-path", str(store)])
    assert exit_info.value.code == 0
    rows = {row["id"]: row for row in json.loads(capsys.readouterr().out)["result"]["candidates"]}
    assert rows[OLD]["relation"] == "earlier_id", rows
    assert f"--from={OLD}" in rows[OLD]["rekey"] and f"--to={NEW}" in rows[OLD]["rekey"], rows
    for other in (SHARED, ELSEWHERE, LIVE, NESTED):
        assert (rows[other]["relation"], rows[other]["rekey"]) == ("other", None), rows


@pytest.mark.parametrize("apply", [False, True], ids=["dry-run", "apply"])
def test_the_earlier_id_moves_into_this_checkouts_id_with_no_override(renamed, capfd, apply):
    """An earlier id is this repository's own bucket, so its printed move runs
    with no --from-another-repository, while another repository's canonical
    bucket into the same id is refused. RED WHEN the earlier id is refused, or
    the foreign one is not."""
    from scripts.cli import main

    _repo, store = renamed

    def buckets():
        with db_connection(store) as conn:
            return sorted(tuple(row) for row in conn.execute("SELECT id, project_id FROM memories"))

    before = buckets()
    for source, expected in ((ELSEWHERE, 1), (OLD, 0)):
        with pytest.raises(SystemExit) as exit_info:
            main(["project-id", "rekey", f"--from={source}", f"--to={NEW}",
                  "--db-path", str(store), *(["--apply"] if apply else [])])
        captured = capfd.readouterr()
        envelope = json.loads(captured.out or captured.err)
        assert exit_info.value.code == expected, envelope
    assert envelope["result"]["memories"] == 2, envelope
    # The store itself: a dry run moves nothing; an apply moves exactly the
    # earlier id's two memories, and the refused bucket stays where it was.
    moved = {memory_id for memory_id, project in before if project == OLD}
    assert len(moved) == 2, before  # control
    expected_rows = before if not apply else sorted(
        (memory_id, NEW if memory_id in moved else project) for memory_id, project in before
    )
    assert buckets() == expected_rows


@pytest.mark.parametrize("source, reason", [
    (SHARED, "(its 1 file row here comes only from memories saved before this clone and does not show"),
    (ELSEWHERE, "(no file row here places it)"),
])
def test_the_refusal_says_why_a_canonical_bucket_is_no_detected_earlier_id(renamed, capfd, source, reason):
    """A repository cloned again after its rename has its old rows inside the
    checkout, saved before this clone, so they do not make the bucket a
    detected earlier id; the refusal says that, not that no row is here.
    RED WHEN the reason is not the bucket's own."""
    from scripts.cli import main

    _repo, store = renamed
    with pytest.raises(SystemExit) as exit_info:
        main(["project-id", "rekey", f"--from={source}", f"--to={NEW}", "--db-path", str(store)])
    captured = capfd.readouterr()
    envelope = json.loads(captured.out or captured.err)
    assert exit_info.value.code == 1 and envelope["error"] == "REKEY_REFUSED", envelope
    assert reason in envelope["message"], envelope
    assert "--from-another-repository" in envelope["message"], envelope
    assert "earlier id of this repository that could not be detected" in envelope["message"], envelope
    hint = "cloned again, whose rows here predate this clone" if source == SHARED else "that has no file row here"
    assert hint in envelope["message"], envelope
    assert envelope["message"].count(", so ") <= 1, envelope


@pytest.mark.parametrize("verb", [["list"], ["search", "c"]])
def test_list_and_search_name_the_earlier_id_on_stdout(renamed, capfd, verb):
    """The earlier id's bucket is left out of the read, so list and search
    name it on stdout with its rekey command, beside result. RED WHEN only
    stderr names it."""
    from scripts.cli import main

    _repo, store = renamed
    with pytest.raises(SystemExit) as exit_info:
        main([*verb, "--db-path", str(store)])
    assert exit_info.value.code == 0
    envelope = json.loads(capfd.readouterr().out)
    earlier = {row["id"]: row["rekey"] for row in envelope["earlier_ids"]}
    assert list(earlier) == [OLD], envelope
    assert f"--from={OLD}" in earlier[OLD] and f"--to={NEW}" in earlier[OLD], earlier


def test_buckets_with_no_row_under_this_checkout_ask_for_no_gate_roots(tmp_path, monkeypatch):
    """Forty other canonical buckets whose rows lie elsewhere, and a live
    repository that cross-links one file here: the scan asks for the gate
    roots (a `git worktree list`) not once. RED WHEN the scan walks every
    canonical bucket with file rows, or one with an existing file outside."""
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "proj", remote="https://github.com/o/proj.git")
    store = tmp_path / "store.db"
    with db_connection(store) as conn:
        ensure_initialized(conn)
        for index in range(40):
            _memory(conn, f"m{index}", f"github.com/o/other{index}", _later(),
                    tmp_path / "elsewhere" / f"{index}.py")
        # A live repository cross-linking one file here: its own file outside
        # rules it out before any git call.
        own = tmp_path / "beta" / "own.py"
        own.parent.mkdir()
        own.write_text("b\n", encoding="utf-8")
        (repo / "x.py").write_text("x\n", encoding="utf-8")
        _memory(conn, "mx", "github.com/o/beta", _later(), repo / "x.py")
        _memory(conn, "my", "github.com/o/beta", _later(), own)
        conn.commit()
    _fresh(monkeypatch, repo)
    asked = []
    real = PACTMemory._legacy_gate_roots
    monkeypatch.setattr(PACTMemory, "_legacy_gate_roots",
                        lambda self, root: asked.append(root) or real(self, root))
    memory = PACTMemory(session_id="s", db_path=store)
    assert memory._earlier_canonical_buckets("github.com/o/proj") == {}
    assert asked == [], asked


def test_an_old_shared_file_alone_asks_for_no_gate_roots(tmp_path, monkeypatch):
    """A bucket whose only row here is a README this checkout shares, linked
    by a memory older than the clone, can never be named: a read asks for the
    gate roots (a `git worktree list`) not once. RED WHEN the pre-git filter
    keeps a bucket with no row linked after the clone."""
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "proj", remote="https://github.com/o/proj.git")
    (repo / "README").write_text("r\n", encoding="utf-8")
    store = tmp_path / "store.db"
    with db_connection(store) as conn:
        ensure_initialized(conn)
        _memory(conn, "m1", SHARED, OLD_STAMP, repo / "README")
        conn.commit()
    _fresh(monkeypatch, repo)
    asked = []
    real = PACTMemory._legacy_gate_roots
    monkeypatch.setattr(PACTMemory, "_legacy_gate_roots",
                        lambda self, root: asked.append(root) or real(self, root))
    memory = PACTMemory(session_id="s", db_path=store)
    assert memory._read_project_scopes() == ("github.com/o/proj",)
    assert memory._earlier_canonical == {}
    assert asked == [], asked


def test_a_checkout_with_no_description_names_no_earlier_id(tmp_path, monkeypatch, caplog):
    """No `.git/description` dates the clone, so no row is dated and no
    earlier id is named: neither an old bucket on a shared README nor one
    linked today. RED WHEN a missing description counts as dated on the
    earlier-id path, in the evidence walk (see the bucket_evidence test) or
    the pre-git filter (a gate-roots call). The rename test above is the
    control with a description."""
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "proj", remote="https://github.com/o/proj.git")
    (repo / "README").write_text("r\n", encoding="utf-8")
    (repo / "a.py").write_text("a\n", encoding="utf-8")
    os.remove(repo / ".git" / "description")
    store = tmp_path / "store.db"
    with db_connection(store) as conn:
        ensure_initialized(conn)
        _memory(conn, "m1", SHARED, OLD_STAMP, repo / "README")
        _memory(conn, "m2", OLD, _later(), repo / "a.py")
        conn.commit()
    _fresh(monkeypatch, repo)
    asked = []
    real = PACTMemory._legacy_gate_roots
    monkeypatch.setattr(PACTMemory, "_legacy_gate_roots",
                        lambda self, root: asked.append(root) or real(self, root))
    memory = PACTMemory(session_id="s", db_path=store)
    with caplog.at_level(logging.WARNING):
        memory._read_project_scopes()
    assert memory._earlier_canonical == {}
    assert "is not this checkout's id" not in caplog.text
    assert asked == [], "the pre-git filter let an undated bucket ask git"


def test_a_bucket_with_no_memories_is_not_an_earlier_id(tmp_path, monkeypatch):
    """A canonical bucket whose only content is a file row here, linked by a
    memory of ANOTHER bucket saved after the clone, has nothing of its own
    to move. RED WHEN it enters the earlier-id map (and project-id show's
    earlier_id row) with a rekey command."""
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "proj", remote="https://github.com/o/proj.git")
    (repo / "a.py").write_text("a\n", encoding="utf-8")
    store = tmp_path / "store.db"
    stamp = _later()
    with db_connection(store) as conn:
        ensure_initialized(conn)
        conn.execute(
            "INSERT INTO memories (id, context, project_id, created_at, updated_at) "
            "VALUES ('m1', 'c', 'github.com/o/proj', ?, ?)",
            (stamp, stamp),
        )
        conn.execute("INSERT INTO files (id, path, project_id) VALUES ('f1', ?, ?)",
                     (str(repo / "a.py"), OLD))
        conn.execute("INSERT INTO memory_files (memory_id, file_id) VALUES ('m1', 'f1')")
        conn.commit()
    _fresh(monkeypatch, repo)
    memory = PACTMemory(session_id="s", db_path=store)
    memory._read_project_scopes()
    assert memory._earlier_canonical == {}


def test_a_submodule_is_not_an_earlier_id_of_its_superproject(tmp_path, monkeypatch, caplog):
    """A real submodule, added from a local path (so its own origin is that
    path, and its memory is filed under the upstream's id): its dated memory
    on a file in it is the submodule's bucket, not the superproject's under
    an earlier id. RED WHEN the earlier-id path counts submodule rows as the
    superproject's (the submodule exemption)."""
    assert_outside_repository(tmp_path)
    upstream = make_repo(tmp_path / "libup", remote="https://github.com/acme/lib.git")
    sup = make_repo(tmp_path / "super", remote="https://github.com/acme/super.git")
    run_git("-c", "protocol.file.allow=always", "submodule", "add", "-q",
            str(upstream), "lib", cwd=sup)
    lib = sup / "lib"
    assert (lib / ".git").is_file()
    store = tmp_path / "store.db"
    with db_connection(store) as conn:
        ensure_initialized(conn)
        _memory(conn, "m1", "github.com/acme/lib", _later(), lib / "README")
        conn.commit()
    _fresh(monkeypatch, sup)
    memory = PACTMemory(session_id="s", db_path=store)
    with caplog.at_level(logging.WARNING):
        assert memory._read_project_scopes() == ("github.com/acme/super",)
    assert memory._earlier_canonical == {}
    assert "github.com/acme/lib" not in caplog.text


def test_a_submodule_row_does_not_hide_a_superprojects_earlier_id(tmp_path, monkeypatch, caplog):
    """The superproject's earlier bucket links a file of its own and a file
    in its submodule, both after the clone: the submodule row is skipped,
    neither placing nor ruling out the bucket, so the earlier id is named.
    RED WHEN a submodule row counts as a row outside this checkout."""
    assert_outside_repository(tmp_path)
    upstream = make_repo(tmp_path / "libup", remote="https://github.com/acme/lib.git")
    sup = make_repo(tmp_path / "super", remote="https://github.com/acme/super.git")
    run_git("-c", "protocol.file.allow=always", "submodule", "add", "-q",
            str(upstream), "lib", cwd=sup)
    store = tmp_path / "store.db"
    with db_connection(store) as conn:
        ensure_initialized(conn)
        _memory(conn, "m1", "github.com/acme/oldsuper", _later(), sup / "README")
        _memory(conn, "m2", "github.com/acme/oldsuper", _later(), sup / "lib" / "README")
        conn.commit()
    _fresh(monkeypatch, sup)
    memory = PACTMemory(session_id="s", db_path=store)
    with caplog.at_level(logging.WARNING):
        memory._read_project_scopes()
    assert "github.com/acme/oldsuper" in memory._earlier_canonical


def test_a_bucket_mostly_in_a_submodule_gets_no_rekey_command(tmp_path, monkeypatch, caplog, capfd):
    """Five memories link a file in the submodule and one links the
    superproject's README, all after the clone: the bucket is still named,
    but its submodule rows are left out of the linked count, the notice says
    they may be the submodule's, and no rekey command is offered (a whole-
    bucket rekey would move them into the superproject). RED WHEN a bucket
    with submodule rows is offered the command or counts them as linked here."""
    from scripts.cli import main

    assert_outside_repository(tmp_path)
    upstream = make_repo(tmp_path / "libup", remote="https://github.com/acme/lib.git")
    (upstream / "x.py").write_text("x\n", encoding="utf-8")
    run_git("add", "x.py", cwd=upstream)
    run_git("commit", "-qm", "x", cwd=upstream)
    sup = make_repo(tmp_path / "super", remote="https://github.com/acme/super.git")
    run_git("-c", "protocol.file.allow=always", "submodule", "add", "-q",
            str(upstream), "lib", cwd=sup)
    store = tmp_path / "store.db"
    bucket = "github.com/acme/oldlib"
    with db_connection(store) as conn:
        ensure_initialized(conn)
        conn.execute("INSERT INTO files (id, path, project_id) VALUES ('fx', ?, ?)",
                     (str(sup / "lib" / "x.py"), bucket))
        for index in range(5):
            _memory(conn, f"s{index}", bucket, _later())
            conn.execute("INSERT INTO memory_files (memory_id, file_id) VALUES (?, 'fx')",
                         (f"s{index}",))
        _memory(conn, "r1", bucket, _later(), sup / "README")
        conn.commit()
    _fresh(monkeypatch, sup)
    memory = PACTMemory(session_id="s", db_path=store)
    with caplog.at_level(logging.WARNING):
        memory._read_project_scopes()
    assert bucket in memory._earlier_canonical
    assert memory._earlier_canonical[bucket] is None
    notice = [r.getMessage() for r in caplog.records if bucket in r.getMessage()]
    assert len(notice) == 1, notice
    assert "holds 6 memories, 1 linked to files in this checkout outside its submodules" in notice[0]
    assert "1 of its file rows lies in a submodule of this checkout" in notice[0]
    assert "--from=" not in notice[0], notice[0]
    _fresh(monkeypatch, sup)
    with pytest.raises(SystemExit) as exit_info:
        main(["project-id", "show", "--db-path", str(store)])
    assert exit_info.value.code == 0
    rows = {row["id"]: row for row in json.loads(capfd.readouterr().out)["result"]["candidates"]}
    assert (rows[bucket]["relation"], rows[bucket]["rekey"]) == ("earlier_id", None), rows
    # NO COMMAND IS SHOWN, SO NONE IS ACCEPTED: a flagless rekey, dry run and
    # --apply alike, is refused, and --from-another-repository moves it. RED
    # WHEN the rekey moves a bucket show offers no move without the flag.
    argv = ["project-id", "rekey", f"--from={bucket}", "--to=github.com/acme/super", "--db-path", str(store)]
    for extra in ([], ["--apply"]):
        _fresh(monkeypatch, sup)
        with pytest.raises(SystemExit) as exit_info:
            main(argv + extra)
        captured = capfd.readouterr()
        # The envelope starts a line; the read's notice may precede it.
        raw = (captured.out or captured.err).strip()
        refused = json.loads(raw[raw.rfind("\n{") + 1:])
        assert exit_info.value.code == 1 and refused["error"] == "REKEY_REFUSED", refused
        assert "submodule" in refused["message"] and "--from-another-repository" in refused["message"], refused
        # Nothing shows its rows are another repository's either: the
        # refusal says a move MAY merge them. RED WHEN it says "would".
        assert "may merge another repository's rows" in refused["message"], refused
    _fresh(monkeypatch, sup)
    with pytest.raises(SystemExit) as exit_info:
        main(argv + ["--from-another-repository", "--apply"])
    applied = json.loads(capfd.readouterr().out)
    assert exit_info.value.code == 0 and applied["result"]["memories"] == 6, applied


def test_many_submodule_rows_do_not_hide_the_notice(tmp_path, monkeypatch):
    """Twenty file rows in the submodule, on a connection whose SQLite allows
    fifteen bound variables: the bucket is still named, with one linked
    memory. RED WHEN the submodule rows are bound one per variable into the
    linked-count query, which then fails and hides every earlier id."""
    assert_outside_repository(tmp_path)
    upstream = make_repo(tmp_path / "libup", remote="https://github.com/acme/lib.git")
    sup = make_repo(tmp_path / "super", remote="https://github.com/acme/super.git")
    run_git("-c", "protocol.file.allow=always", "submodule", "add", "-q",
            str(upstream), "lib", cwd=sup)
    store = tmp_path / "store.db"
    bucket = "github.com/acme/oldlib"
    with db_connection(store) as conn:
        ensure_initialized(conn)
        for index in range(20):
            _memory(conn, f"s{index}", bucket, _later(), sup / "lib" / f"f{index}.py")
        _memory(conn, "r1", bucket, _later(), sup / "README")
        conn.commit()
    _fresh(monkeypatch, sup)
    memory = PACTMemory(session_id="s", db_path=store)
    conn = sqlite3.connect(str(store))  # the standard module: it can lower the limit
    try:
        conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 15)
        assert memory._earlier_canonical_buckets("github.com/acme/super", conn) == {bucket: None}
    finally:
        conn.close()


def test_another_buckets_memories_do_not_date_an_earlier_id(tmp_path, monkeypatch):
    """Bucket widget has one memory and no link of its own; its file row here
    is linked only by memories of this checkout's own bucket, saved after the
    clone. RED WHEN any bucket's memory dates the row, in the pre-git filter
    (a gate-roots call) or in the evidence walk (widget is named)."""
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "proj", remote="https://github.com/acme/renamed.git")
    (repo / "a.py").write_text("a\n", encoding="utf-8")
    store = tmp_path / "store.db"
    with db_connection(store) as conn:
        ensure_initialized(conn)
        _memory(conn, "w1", OLD, _later())
        conn.execute("INSERT INTO files (id, path, project_id) VALUES ('fw', ?, ?)",
                     (str(repo / "a.py"), OLD))
        for index in range(3):
            _memory(conn, f"n{index}", NEW, _later())
            conn.execute("INSERT INTO memory_files (memory_id, file_id) VALUES (?, 'fw')",
                         (f"n{index}",))
        conn.commit()
    _fresh(monkeypatch, repo)
    asked = []
    real = PACTMemory._legacy_gate_roots
    monkeypatch.setattr(PACTMemory, "_legacy_gate_roots",
                        lambda self, root: asked.append(root) or real(self, root))
    memory = PACTMemory(session_id="s", db_path=store)
    memory._read_project_scopes()
    assert memory._earlier_canonical == {}
    assert asked == [], "the pre-git filter let another bucket's memory date it"
    monkeypatch.setattr(PACTMemory, "_legacy_gate_roots", real)
    _fresh(monkeypatch, repo)
    memory = PACTMemory(session_id="s", db_path=store)
    monkeypatch.setattr(memory, "_project_common_dir", None)
    assert memory._earlier_canonical_buckets(NEW) == {}, "the evidence walk dated it"


def test_a_quiet_first_read_does_not_silence_a_later_one(renamed, caplog):
    """RED WHEN a read under legacy_notices_quiet (rekey --apply) caches the
    answer and the next read in the process never names the bucket. Both
    reads run inside one detection pass, the only place an answer is
    cached."""
    _repo, store = renamed
    memory = PACTMemory(session_id="s", db_path=store)
    with caplog.at_level(logging.WARNING):
        with memory_api.detection_pass():
            with memory_api.legacy_notices_quiet():
                memory._read_project_scopes()
            assert "is not this checkout's id" not in caplog.text
            memory._read_project_scopes()
    assert f"project bucket {OLD!r}" in caplog.text


def test_the_legacy_check_reuses_the_earlier_scans_gate_roots(renamed, monkeypatch):
    """A legacy candidate (the folder's old name) and an earlier id in one
    read: the gate roots (a `git worktree list`) are asked for once. RED WHEN
    the legacy verdict asks again."""
    repo, store = renamed
    with db_connection(store) as conn:
        _memory(conn, "lg", "widget", OLD_STAMP, repo / "src" / "a.py")
        conn.commit()
    _fresh(monkeypatch, repo)
    asked = []
    real = PACTMemory._legacy_gate_roots
    monkeypatch.setattr(PACTMemory, "_legacy_gate_roots",
                        lambda self, root: asked.append(root) or real(self, root))
    memory = PACTMemory(session_id="s", db_path=store)
    scopes = memory._read_project_scopes()
    assert OLD in memory._earlier_canonical
    assert "widget" in scopes, scopes
    assert len(asked) == 1, asked


def test_a_reads_shared_worktree_list_does_not_outlive_it(renamed):
    """The earlier-id scan's worktree list, shared with the legacy check in
    the same read, is gone when the read returns, so a later write-path
    verdict lists again. RED WHEN it is cleared only by the next read."""
    _repo, store = renamed
    memory = PACTMemory(session_id="s", db_path=store)
    memory._read_project_scopes()
    assert OLD in memory._earlier_canonical
    assert hasattr(memory, "_read_gate_roots")  # control: a renamed attribute fails here
    assert memory._read_gate_roots is None


def test_a_new_store_stamp_replaces_the_cached_answer(renamed):
    """RED WHEN each store stamp adds a cache entry that is never trimmed
    within a pass (the cache lives one detection pass)."""
    _repo, store = renamed
    with memory_api.detection_pass():
        memory = PACTMemory(session_id="s", db_path=store)
        memory._read_project_scopes()
        with db_connection(store) as conn:
            _memory(conn, "m9", ELSEWHERE, _later())
            conn.commit()
        memory._read_project_scopes()
        assert len(memory_api._EARLIER_CANONICAL) == 1, list(memory_api._EARLIER_CANONICAL)


def test_a_bucket_with_no_memories_is_not_named(caplog):
    with caplog.at_level(logging.WARNING):
        memory_api._note_earlier_canonical("s.db", OLD, NEW, 0, 0, "cmd")
    assert not caplog.records


def test_a_row_that_climbs_out_of_the_checkout_is_no_row_here(renamed, capfd):
    """The refusal's "file rows here" count is the gate's own row rule: a
    stored path that climbs out of this checkout with '..' is not here, even
    though its string starts with the checkout's path. RED WHEN the count
    compares the stored string."""
    from scripts.cli import main

    repo, store = renamed
    other = repo.parent / "other" / "b.py"
    with db_connection(store) as conn:
        _memory(conn, "m9", "github.com/z/climb", _later())
        conn.execute(
            "INSERT INTO files (id, path, project_id) VALUES ('f-climb', ?, 'github.com/z/climb')",
            (str(repo) + "/../other/b.py",),
        )
        conn.execute("INSERT INTO memory_files (memory_id, file_id) VALUES ('m9', 'f-climb')")
        conn.commit()
    assert other.exists()
    with pytest.raises(SystemExit) as exit_info:
        main(["project-id", "rekey", "--from=github.com/z/climb", f"--to={NEW}", "--db-path", str(store)])
    captured = capfd.readouterr()
    envelope = json.loads(captured.out or captured.err)
    assert exit_info.value.code == 1, envelope
    assert "(no file row here places it)" in envelope["message"], envelope


# ---------------------------------------------------------------------------
# An earlier name with no file row here: named by sessions recorded here
# ---------------------------------------------------------------------------


def _session_store(tmp_path, rows, stamp=None):
    """A store holding (memory id, bucket, session id) memories, no file rows,
    dated `stamp` (OLD_STAMP when omitted)."""
    stamp = stamp or OLD_STAMP
    store = tmp_path / "m.db"
    with db_connection(store) as conn:
        ensure_initialized(conn)
        for memory_id, bucket, session in rows:
            conn.execute(
                "INSERT INTO memories (id, context, project_id, session_id, created_at, updated_at) "
                "VALUES (?, 'c', ?, ?, ?, ?)",
                (memory_id, bucket, session, stamp, stamp),
            )
        conn.commit()
    return store


@pytest.mark.parametrize(("old", "new"), [
    ("github.com/acme/widget", "github.com/acme/gadget"),
    ("github.com/olduser/widget", "github.com/neworg/widget"),
], ids=["rename", "transfer"])
def test_an_earlier_name_written_by_sessions_here_is_named(tmp_path, monkeypatch, caplog, capfd, old, new):
    """A renamed or transferred origin whose old bucket's memories link no file:
    sessions recorded at this checkout wrote them and none recorded elsewhere,
    and the old id shares the host and the owner or the repository name. The
    read names it once as maybe an earlier name, with the rekey command,
    list carries it in earlier_ids, and the printed command is accepted.
    RED WHEN such a bucket stays silent."""
    from fixtures.identity_git import seed_session_evidence
    from scripts.cli import main

    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "widget", remote=f"https://{new}.git")
    record = seed_session_evidence(tmp_path / "home" / ".claude", repo, "s-here")
    # The memories are dated after the session's start, as a session's own
    # writes are.
    started = datetime.fromisoformat(json.loads(record.read_text(encoding="utf-8"))["started_at"])
    written = (started + timedelta(seconds=1)).isoformat()
    store = _session_store(tmp_path, [("m1", old, "s-here"), ("m2", old, "s-here")], stamp=written)
    _fresh(monkeypatch, repo)
    with caplog.at_level(logging.WARNING):
        memory = PACTMemory(session_id="s", db_path=store)
        assert memory._read_project_scopes() == (new,)
    notes = [r.getMessage() for r in caplog.records if "may be an earlier name of this repository" in r.getMessage()]
    assert len(notes) == 1 and repr(old) in notes[0], notes
    # Sessions alone cannot tell a rename from a save into another live
    # repository, so no flagless command is printed.
    assert "--from=" not in notes[0] and "--from-another-repository" in notes[0], notes
    assert old in memory._earlier_canonical and memory._earlier_canonical[old] is None, memory._earlier_canonical
    _fresh(monkeypatch, repo)
    with pytest.raises(SystemExit) as listed:
        main(["list", "--db-path", str(store)])
    assert listed.value.code == 0
    envelope = json.loads(capfd.readouterr().out)
    assert envelope["earlier_ids"] == [{"id": old, "rekey": None}], envelope
    _fresh(monkeypatch, repo)
    with pytest.raises(SystemExit) as exit_info:
        main(["project-id", "rekey", f"--from={old}", f"--to={new}", "--db-path", str(store)])
    captured = capfd.readouterr()
    refused = json.loads(captured.out or captured.err)
    assert exit_info.value.code == 1 and refused["error"] == "REKEY_REFUSED", refused
    _fresh(monkeypatch, repo)
    with pytest.raises(SystemExit) as exit_info:
        main(["project-id", "rekey", f"--from={old}", f"--to={new}", "--from-another-repository",
              "--db-path", str(store)])
    plan = json.loads(capfd.readouterr().out)
    assert exit_info.value.code == 0 and plan["result"]["memories"] == 2, plan


@pytest.mark.parametrize("shape", ["sibling recorded elsewhere", "no session record", "other host"])
def test_a_same_named_bucket_without_sessions_here_stays_silent(tmp_path, monkeypatch, caplog, shape):
    """Controls: a sibling repository of the same owner whose sessions are
    recorded at its own checkout, a same-owner bucket with no session record,
    and a same-named repository on another host, though sessions here wrote
    it, are not named. RED WHEN the owner or name match alone names a bucket."""
    from fixtures.identity_git import seed_session_evidence

    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "widget", remote="https://github.com/acme/widget.git")
    bucket = "gitlab.com/acme/widget" if shape == "other host" else "github.com/acme/other"
    session = None if shape == "no session record" else "s-1"
    store = _session_store(tmp_path, [("m1", bucket, session)])
    config = tmp_path / "home" / ".claude"
    if shape == "sibling recorded elsewhere":
        sibling = make_repo(tmp_path / "other", remote="https://github.com/acme/other.git")
        seed_session_evidence(config, sibling, "s-1")
    elif shape == "other host":
        seed_session_evidence(config, repo, "s-1")
    _fresh(monkeypatch, repo)
    with caplog.at_level(logging.WARNING):
        memory = PACTMemory(session_id="s", db_path=store)
        memory._read_project_scopes()
    assert not memory._earlier_canonical, memory._earlier_canonical
    assert "may be an earlier name" not in caplog.text


def test_a_sibling_saved_into_from_this_checkout_is_not_an_earlier_name(tmp_path, monkeypatch, caplog):
    """A session here saved into this checkout's own id and, with a payload
    project_id, into the sibling github.com/acme/other. That session is no
    evidence the sibling is an earlier name: a rename falls between sessions,
    a cross-save within one. RED WHEN the sibling is named with a rekey into
    this id."""
    from fixtures.identity_git import seed_session_evidence

    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "widget", remote="https://github.com/acme/widget.git")
    store = _session_store(tmp_path, [
        ("m1", "github.com/acme/widget", "s-here"),
        ("m2", "github.com/acme/other", "s-here"),
    ])
    seed_session_evidence(tmp_path / "home" / ".claude", repo, "s-here")
    _fresh(monkeypatch, repo)
    with caplog.at_level(logging.WARNING):
        memory = PACTMemory(session_id="s", db_path=store)
        memory._read_project_scopes()
    assert not memory._earlier_canonical, memory._earlier_canonical
    assert "may be an earlier name" not in caplog.text


def test_a_sibling_with_a_file_in_its_own_checkout_is_not_an_earlier_name(tmp_path, monkeypatch, caplog):
    """A session recorded here saved one memory into the live sibling
    github.com/acme/other, linked to a file that exists in the sibling's own
    checkout, and never saved into this id. The existing file outside this
    checkout rules the sibling out of the file-row scan, and it must stay out
    of the session branch too. RED WHEN the sibling is named with a rekey
    into this id."""
    from fixtures.identity_git import seed_session_evidence

    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "widget", remote="https://github.com/acme/widget.git")
    sibling = make_repo(tmp_path / "other", remote="https://github.com/acme/other.git")
    (sibling / "own.py").write_text("x\n")
    store = _session_store(tmp_path, [("m1", "github.com/acme/other", "s-here")])
    with db_connection(store) as conn:
        conn.execute(
            "INSERT INTO files (id, path, project_id) VALUES ('f1', ?, 'github.com/acme/other')",
            (str(sibling / "own.py"),),
        )
        conn.execute("INSERT INTO memory_files (memory_id, file_id) VALUES ('m1', 'f1')")
        conn.commit()
    seed_session_evidence(tmp_path / "home" / ".claude", repo, "s-here")
    _fresh(monkeypatch, repo)
    with caplog.at_level(logging.WARNING):
        memory = PACTMemory(session_id="s", db_path=store)
        memory._read_project_scopes()
    assert not memory._earlier_canonical, memory._earlier_canonical
    assert "may be an earlier name" not in caplog.text


def test_a_sibling_cloned_inside_this_checkout_is_not_an_earlier_name(tmp_path, monkeypatch, caplog):
    """A sibling repository cloned inside this checkout (vendor/other), whose
    memory, written by a session recorded at this root, links a file in that
    nested clone: the evidence walk rules the bucket out (the row lies in a
    checkout nested here), and the session branch must not name it either.
    RED WHEN the session branch ignores what the file-row checks ruled out."""
    from fixtures.identity_git import seed_session_evidence

    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "widget", remote="https://github.com/acme/widget.git")
    nested = make_repo(repo / "vendor" / "other", remote="https://github.com/acme/other.git")
    (nested / "own.py").write_text("x\n")
    store = _session_store(tmp_path, [])
    stamp = _later()
    with db_connection(store) as conn:
        conn.execute(
            "INSERT INTO memories (id, context, project_id, session_id, created_at, updated_at) "
            "VALUES ('m1', 'c', 'github.com/acme/other', 's-here', ?, ?)", (stamp, stamp))
        conn.execute(
            "INSERT INTO files (id, path, project_id) VALUES ('f1', ?, 'github.com/acme/other')",
            (str(nested / "own.py"),))
        conn.execute("INSERT INTO memory_files (memory_id, file_id) VALUES ('m1', 'f1')")
        conn.commit()
    seed_session_evidence(tmp_path / "home" / ".claude", repo, "s-here")
    _fresh(monkeypatch, repo)
    with caplog.at_level(logging.WARNING):
        memory = PACTMemory(session_id="s", db_path=store)
        memory._read_project_scopes()
    assert not memory._earlier_canonical, memory._earlier_canonical
    assert "may be an earlier name" not in caplog.text


def test_the_earlier_name_notice_counts_memories_no_session_wrote(tmp_path, monkeypatch, caplog):
    """An earlier name with 1 memory written by a session here and 20 with no
    recorded session is still named, and its flagless move takes all 21, so
    the notice says 20 came from no recorded session, in the legacy warning's
    words. RED WHEN the notice omits them."""
    from fixtures.identity_git import seed_session_evidence

    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "widget", remote="https://github.com/acme/gadget.git")
    rows = [("m0", "github.com/acme/widget", "s-here")]
    rows += [(f"u{index}", "github.com/acme/widget", None) for index in range(20)]
    store = _session_store(tmp_path, rows)
    seed_session_evidence(tmp_path / "home" / ".claude", repo, "s-here")
    _fresh(monkeypatch, repo)
    with caplog.at_level(logging.WARNING):
        memory = PACTMemory(session_id="s", db_path=store)
        memory._read_project_scopes()
    assert "github.com/acme/widget" in memory._earlier_canonical, memory._earlier_canonical
    notes = [r.getMessage() for r in caplog.records if "may be an earlier name" in r.getMessage()]
    assert len(notes) == 1, notes
    assert "holds 21 memories, 1 written by sessions recorded at this checkout" in notes[0], notes
    assert (
        "20 of its memories came from no recorded session, so nothing shows "
        "they are this repository's"
    ) in notes[0], notes


def test_the_earlier_name_notice_counts_sessions_a_cut_ledger_may_have_dropped(tmp_path, monkeypatch, caplog):
    """An earlier name with 1 memory written by a session here and 1 by a
    session found in no record while a prune ledger is cut: that session may
    have been recorded at another folder, so the notice counts it apart,
    names the cut ledger and keeps its hedge. RED WHEN the notice drops that
    count, or counts it as from no recorded session."""
    import shutil

    import session_end
    from fixtures.identity_git import seed_session_evidence
    from shared.pact_context import PRUNE_LEDGER_NAME

    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "widget", remote="https://github.com/acme/gadget.git")
    store = _session_store(tmp_path, [
        ("m0", "github.com/acme/widget", "s-here"),
        ("g0", "github.com/acme/widget", "s-gone"),
    ])
    config = tmp_path / "home" / ".claude"
    seed_session_evidence(config, repo, "s-here")
    # An unrelated folder's ledger, cut: its tail is past the part read.
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()
    context = seed_session_evidence(config, unrelated, "s-unrelated")
    session_end._record_pruned_session(context.parent.parent, context.parent)
    shutil.rmtree(context.parent)
    filler = '{"session_id": "filler", "project_dir": "/nowhere", "started_at": "x"}\n'
    with (context.parent.parent / PRUNE_LEDGER_NAME).open("a", encoding="utf-8") as handle:
        handle.write(filler * (memory_api._PRUNE_LEDGER_TAIL_BYTES // len(filler) + 10))
    _fresh(monkeypatch, repo)
    with caplog.at_level(logging.WARNING):
        memory = PACTMemory(session_id="s", db_path=store)
        memory._read_project_scopes()
    assert "github.com/acme/widget" in memory._earlier_canonical, memory._earlier_canonical
    notes = [r.getMessage() for r in caplog.records if "may be an earlier name" in r.getMessage()]
    assert len(notes) == 1, notes
    assert "holds 2 memories, 1 written by sessions recorded at this checkout" in notes[0], notes
    assert (
        "; 1 of its memories came from sessions found in no session record "
        "while a prune ledger is longer than the part read or has lost lines, "
        "so they may have been recorded at another folder"
    ) in notes[0], notes
    assert "no recorded session" not in notes[0], notes


@pytest.mark.parametrize("unattributed", [0, 5], ids=["cross-saved only", "with unattributed rows"])
def test_a_live_sibling_written_from_here_needs_the_flag_to_move(tmp_path, monkeypatch, caplog, capfd, unattributed):
    """A live sibling repository github.com/acme/other, checked out beside this
    one, whose bucket a session recorded here wrote into (and never into this
    checkout's own id), with no file row; in one arm 5 more of its memories
    came from no recorded session. Sessions alone cannot tell that from a
    rename, so the read names it with no command, and the rekey refuses a
    flagless move, the dry run and --apply alike, while
    --from-another-repository moves every row. RED WHEN the sibling is
    offered a flagless rekey, or a flagless --apply moves its rows."""
    from fixtures.identity_git import seed_session_evidence
    from scripts.cli import main

    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "widget", remote="https://github.com/acme/widget.git")
    make_repo(tmp_path / "other", remote="https://github.com/acme/other.git")
    sibling = "github.com/acme/other"
    record = seed_session_evidence(tmp_path / "home" / ".claude", repo, "s-here")
    started = datetime.fromisoformat(json.loads(record.read_text(encoding="utf-8"))["started_at"])
    written = (started + timedelta(seconds=1)).isoformat()
    rows = [("x1", sibling, "s-here")] + [(f"u{index}", sibling, None) for index in range(unattributed)]
    store = _session_store(tmp_path, rows, stamp=written)
    _fresh(monkeypatch, repo)
    with caplog.at_level(logging.WARNING):
        memory = PACTMemory(session_id="s", db_path=store)
        memory._read_project_scopes()
    assert memory._earlier_canonical == {sibling: None}, memory._earlier_canonical
    notes = [r.getMessage() for r in caplog.records if "may be an earlier name" in r.getMessage()]
    assert len(notes) == 1, notes
    assert "--from=" not in notes[0] and "--from-another-repository" in notes[0], notes

    def moved():
        with db_connection(store) as conn:
            return conn.execute(
                "SELECT COUNT(*) FROM memories WHERE project_id = 'github.com/acme/widget'"
            ).fetchone()[0]

    argv = ["project-id", "rekey", f"--from={sibling}", "--to=github.com/acme/widget", "--db-path", str(store)]
    for extra in ([], ["--apply"]):
        _fresh(monkeypatch, repo)
        with pytest.raises(SystemExit) as exit_info:
            main(argv + extra)
        captured = capfd.readouterr()
        refused = json.loads(captured.out or captured.err)
        assert exit_info.value.code == 1 and refused["error"] == "REKEY_REFUSED", refused
        assert "--from-another-repository" in refused["message"], refused
        # With no pin it is a possible earlier id, and the refusal says so.
        assert "may be an earlier id of this repository" in refused["message"], refused
        assert "own origin names" not in refused["message"], refused
        assert moved() == 0
    _fresh(monkeypatch, repo)
    with pytest.raises(SystemExit) as exit_info:
        main(argv + ["--from-another-repository", "--apply"])
    applied = json.loads(capfd.readouterr().out)
    assert exit_info.value.code == 0, applied
    assert moved() == 1 + unattributed


# ---------------------------------------------------------------------------
# The bucket this checkout's own origin names, when a pin gives another id
# ---------------------------------------------------------------------------

PINNED = "example.org/team/pinned"
OLDER = "github.com/acme/older"


@pytest.mark.parametrize(("placed_by", "bucket", "origin_named"), [
    ("sessions", OLD, True),
    ("file", OLD, True),
    ("file", OLDER, False),
], ids=["origin-id-by-sessions", "origin-id-by-file", "another-id-by-file"])
def test_the_origin_named_bucket_a_pin_overrides_is_not_called_an_earlier_name(
    tmp_path, monkeypatch, caplog, capfd, placed_by, bucket, origin_named
):
    """A pin gives this checkout an id other than the one its origin names,
    and the origin-named bucket's rows are placed here (by sessions recorded
    here, or by a file row linked after the clone). The read names it once
    as the id the origin names, which the pin overrides, with its rekey
    command, and list carries it in earlier_ids. another-id-by-file: a
    different canonical bucket placed the same way under the same pin keeps
    the earlier-id wording. RED WHEN the origin-named bucket is called an
    earlier id or name of this repository (nothing was renamed), when the
    other bucket takes the pin wording, or when either loses its notice,
    its command or its earlier_ids entry."""
    from fixtures.identity_git import seed_session_evidence, write_common_dir_override
    from scripts.cli import main

    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "widget", remote=f"https://{OLD}.git")
    write_common_dir_override(repo, PINNED)
    (repo / "a.py").write_text("x\n", encoding="utf-8")
    if placed_by == "sessions":
        record = seed_session_evidence(tmp_path / "home" / ".claude", repo, "s-here")
        started = datetime.fromisoformat(json.loads(record.read_text(encoding="utf-8"))["started_at"])
        store = _session_store(
            tmp_path, [("m1", bucket, "s-here")], stamp=(started + timedelta(seconds=1)).isoformat()
        )
    else:
        store = tmp_path / "m.db"
        with db_connection(store) as conn:
            ensure_initialized(conn)
            _memory(conn, "m1", bucket, _later(), repo / "a.py")
            conn.commit()
    _fresh(monkeypatch, repo)
    with caplog.at_level(logging.WARNING):
        memory = PACTMemory(session_id="s", db_path=store)
        assert memory._read_project_scopes() == (PINNED,)
    (note,) = [r.getMessage() for r in caplog.records if r.getMessage().startswith(f"project bucket {bucket!r}")]
    pin_wording = (
        "It is the id this checkout's own origin names, and the pin gives this checkout the id "
        f"{PINNED!r} instead, so it is NOT in this read scope."
    )
    # The prose only: the printed command's script path and store path may
    # hold any word.
    prose = note.split(" preview the move with:")[0]
    assert prose != note  # control: the notice does print a command after its prose
    assert (pin_wording in prose) is origin_named, note
    assert ("earlier" in prose) is not origin_named, note
    assert "rename" not in prose, note
    assert f"project-id rekey --from={bucket} --to={PINNED}" in note, note
    _fresh(monkeypatch, repo)
    with pytest.raises(SystemExit) as listed:
        main(["list", "--db-path", str(store)])
    assert listed.value.code == 0
    envelope = json.loads(capfd.readouterr().out)
    assert [entry["id"] for entry in envelope["earlier_ids"]] == [bucket], envelope


@pytest.mark.parametrize(("cut", "extra"), [
    (False, []),
    (True, []),
    (True, ["--apply"]),
], ids=["no cut ledger", "cut ledger, dry run", "cut ledger, --apply"])
def test_the_pinned_origin_bucket_loses_its_command_under_a_cut_ledger(
    tmp_path, monkeypatch, caplog, capfd, cut, extra
):
    """Under a pin, the bucket this checkout's origin names holds one memory
    by a session recorded here and one by a session found in no record. With
    no ledger cut it keeps its rekey command and a flagless dry run plans the
    move (control). With a ledger cut, that session may have been recorded at
    another folder: the bucket gets no command and a flagless rekey is
    refused, the dry run and --apply alike, and --apply moves no row. RED
    WHEN the origin-named bucket keeps its command while a ledger is cut, so
    a whole-bucket move runs without approval."""
    import shutil

    import session_end
    from fixtures.identity_git import seed_session_evidence, write_common_dir_override
    from scripts.cli import main
    from shared.pact_context import PRUNE_LEDGER_NAME

    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "widget", remote=f"https://{OLD}.git")
    write_common_dir_override(repo, PINNED)
    config = tmp_path / "home" / ".claude"
    record = seed_session_evidence(config, repo, "s-here")
    started = datetime.fromisoformat(json.loads(record.read_text(encoding="utf-8"))["started_at"])
    store = _session_store(
        tmp_path, [("m1", OLD, "s-here"), ("g1", OLD, "s-gone")],
        stamp=(started + timedelta(seconds=1)).isoformat(),
    )
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()
    context = seed_session_evidence(config, unrelated, "s-unrelated")
    session_end._record_pruned_session(context.parent.parent, context.parent)
    shutil.rmtree(context.parent)
    if cut:
        filler = '{"session_id": "filler", "project_dir": "/nowhere", "started_at": "x"}\n'
        with (context.parent.parent / PRUNE_LEDGER_NAME).open("a", encoding="utf-8") as handle:
            handle.write(filler * (memory_api._PRUNE_LEDGER_TAIL_BYTES // len(filler) + 10))
    _fresh(monkeypatch, repo)
    with caplog.at_level(logging.WARNING):
        memory = PACTMemory(session_id="s", db_path=store)
        assert memory._read_project_scopes() == (PINNED,)
    assert OLD in memory._earlier_canonical, memory._earlier_canonical
    assert (memory._earlier_canonical[OLD] is None) is cut, memory._earlier_canonical
    (note,) = [r.getMessage() for r in caplog.records if r.getMessage().startswith(f"project bucket {OLD!r}")]
    assert ("while a prune ledger is longer than the part read" in note) is cut, note
    _fresh(monkeypatch, repo)
    with pytest.raises(SystemExit) as exit_info:
        main(["project-id", "rekey", f"--from={OLD}", f"--to={PINNED}", *extra, "--db-path", str(store)])
    captured = capfd.readouterr()
    raw = (captured.out or captured.err).strip()
    code, envelope = exit_info.value.code, json.loads(raw[raw.rfind("\n{") + 1:])
    if not cut:
        assert code == 0 and envelope["result"]["dry_run"], envelope
        return
    assert code == 1 and envelope["error"] == "REKEY_REFUSED", (extra, envelope)
    assert "--from-another-repository" in envelope["message"], envelope
    # The refusal names the bucket and the real cause, not an earlier id.
    assert "is the id this checkout's own origin names, which the pin overrides" in envelope["message"], envelope
    assert "while a prune ledger is longer than the part read" in envelope["message"], envelope
    assert "may be an earlier id" not in envelope["message"], envelope
    with db_connection(store) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM memories WHERE project_id = ?", (PINNED,)
        ).fetchone()[0] == 0, extra
