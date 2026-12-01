"""Isolation pins for the Track B runner: private job directories, credential scrubbing for the
subject's subprocesses, the post-session process sweep, bounded evidence reads, the verifier's
fresh scratch, per-response token counting and the post-run isolation scan.

Each test names the clause it pins; deleting or inverting that clause reds the test.
"""
from __future__ import annotations

import ast
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
import types
import uuid
from pathlib import Path

import pytest
from fifo_watchdog import fifo_watchdog

from runner import track_b

TOKEN = "sk-test-provider-token-0123456789"
_REAL_PROCESSES_LEFT_BEHIND = track_b.processes_left_behind


@pytest.fixture
def real_census() -> None:
    """Request this in a test that exercises the real survivor census itself."""


@pytest.fixture(autouse=True)
def _no_host_survivors(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """The real survivor census lists every orphan of this uid, other test workers' included;
    rows here are judged on their own evidence. Only a test that requests real_census reads it."""
    if "real_census" not in request.fixturenames:
        monkeypatch.setattr(track_b, "processes_left_behind", lambda before, *args, **kwargs: [])


def test_rows_here_never_take_the_host_census() -> None:
    assert track_b.processes_left_behind is not _REAL_PROCESSES_LEFT_BEHIND
    assert track_b.processes_left_behind({}, {}) == []


def _probe(root: Path) -> Path:
    probe = root / "probe"
    (probe / "config").mkdir(parents=True)
    (probe / "config" / "settings.json").write_text('{"env": {}}', encoding="utf-8")
    (probe / "pact-plugin").mkdir()
    (probe / "pact-plugin" / "plugin.txt").write_text("plugin\n", encoding="utf-8")
    token = root / "token"
    token.write_text(TOKEN + "\n", encoding="utf-8")
    (probe / "manifest.json").write_text(
        json.dumps({"provider": {"token_file": str(token), "base_url": "https://example.invalid"}}),
        encoding="utf-8",
    )
    return probe


# --- parse_tokens: one count per API response ------------------------------------------


def _assistant(message_id: str | None, request: str | None, output: int, key: str = "requestId") -> dict:
    row: dict = {"type": "assistant", "message": {"usage": {"input_tokens": 10, "output_tokens": output}}}
    if message_id is not None:
        row["message"]["id"] = message_id
    if request is not None:
        row[key] = request
    return row


def _write_transcript(config: Path, rows: list[dict], name: str = "s.jsonl") -> None:
    path = config / "projects" / "p" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def test_parse_tokens_counts_each_response_once(tmp_path: Path) -> None:
    # Three content-block lines of one response repeat its usage; it counts once.
    _write_transcript(tmp_path, [_assistant("m1", "r1", 5)] * 3 + [_assistant("m2", "r2", 7)])
    assert track_b.parse_tokens(tmp_path) == (10 + 5) + (10 + 7)


def test_parse_tokens_dedupes_across_files_and_on_request_ref(tmp_path: Path) -> None:
    _write_transcript(tmp_path, [_assistant("m1", "r1", 5, key="requestRef")], "a.jsonl")
    _write_transcript(tmp_path, [_assistant("m1", "r1", 5, key="requestRef")], "b.jsonl")
    assert track_b.parse_tokens(tmp_path) == 15


def test_parse_tokens_keeps_the_largest_streamed_value(tmp_path: Path) -> None:
    # An early streamed line can carry output_tokens 0; the final line's value is kept.
    _write_transcript(tmp_path, [_assistant("m1", "r1", 0), _assistant("m1", "r1", 40)])
    assert track_b.parse_tokens(tmp_path) == 50


def test_parse_tokens_separates_requests_and_counts_lines_without_an_id(tmp_path: Path) -> None:
    _write_transcript(tmp_path, [_assistant("m1", "r1", 1), _assistant("m1", "r2", 1), _assistant(None, None, 1)] * 2)
    assert track_b.parse_tokens(tmp_path) == 11 + 11 + 11 * 2


def _journal(config: Path, handoffs: int) -> None:
    path = config / "journal" / "session-journal.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps({"type": "agent_handoff"}) + "\n" for _ in range(handoffs)), encoding="utf-8")


def test_collect_evidence_leaves_unrecorded_values_missing_never_zero(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A failed archive leaves no config tree: nothing was recorded.
    evidence, errors = track_b.collect_evidence(tmp_path / "absent")
    assert evidence == {"journal": None, "subagents": None, "tokens": None} and errors == ["FileNotFoundError: config tree missing: absent"]
    # A tree with a journal but no transcript file: usage is missing, not zero.
    config = tmp_path / "config"
    _journal(config, 1)
    evidence, errors = track_b.collect_evidence(config)
    assert evidence["tokens"] is None and evidence["journal"]["handoffs"] == 1 and errors == []
    # With a transcript the count is real, a zero included.
    _write_transcript(config, [])
    assert track_b.collect_evidence(config)[0]["tokens"] == 0
    # A parser that raises leaves its own value None and is recorded; the others still run.
    def boom(_config: Path) -> dict:
        raise ValueError("bad journal")

    monkeypatch.setattr(track_b, "parse_journal", boom)
    evidence, errors = track_b.collect_evidence(config)
    assert evidence["journal"] is None and evidence["tokens"] == 0 and evidence["subagents"] is not None
    assert errors == ["ValueError: journal: bad journal"]


def test_reverify_reads_evidence_through_the_runner_rule(tmp_path: Path) -> None:
    from runner import reverify

    run_dir = tmp_path / "run"
    _journal(run_dir / "config", 0)
    evidence = reverify._evidence(run_dir, "solo")
    assert evidence["tokens"] is None and evidence["journal"]["handoffs"] == 0 and evidence["evidence_errors"] == []
    gone = reverify._evidence(tmp_path / "no-run", "solo")
    assert gone["tokens"] is None and gone["journal"] is None and gone["evidence_errors"] == ["FileNotFoundError: config tree missing: config"]


def test_an_unlistable_evidence_directory_leaves_the_value_unrecorded(tmp_path: Path) -> None:
    """A transcript directory the reader cannot list would drop its files from the total, which
    would then be published as measured: the value is None with a note instead."""
    config = tmp_path / "config"
    _write_transcript(config, [{"type": "assistant", "requestId": "r1",
                                "message": {"id": "m1", "usage": {"input_tokens": 100, "output_tokens": 5}}}])
    locked = config / "projects" / "locked"
    locked.mkdir(parents=True)
    (locked / "s.jsonl").write_text(json.dumps({"type": "assistant", "requestId": "r2", "message": {
        "id": "m2", "usage": {"input_tokens": 100, "output_tokens": 5}}}) + "\n", encoding="utf-8")
    assert track_b.collect_evidence(config)[0]["tokens"] == 210
    locked.chmod(0)
    try:
        evidence, errors = track_b.collect_evidence(config)
    finally:
        locked.chmod(0o700)
    assert evidence["tokens"] is None and evidence["subagents"] is None
    assert any(note.startswith("EvidenceUnreadable: tokens: unlistable directory") for note in errors), errors


def test_a_pact_run_without_a_session_journal_has_unrecorded_handoffs(tmp_path: Path) -> None:
    """The PACT arm's plugin writes a session journal: none at all is a missing value, never zero
    handoffs. The solo arm has no plugin, so its zero is measured."""
    from runner import reverify

    config = tmp_path / "run" / "config"
    _write_transcript(config, [])
    solo, solo_errors = track_b.collect_evidence(config)
    assert solo["journal"]["handoffs"] == 0 and solo_errors == []
    pact, pact_errors = track_b.collect_evidence(config, journal_expected=True)
    assert pact["journal"] is None and pact["tokens"] == 0
    assert pact_errors == ["EvidenceUnreadable: journal: no session journal in a run whose plugin writes one"]
    assert reverify._evidence(tmp_path / "run", "pact")["journal"] is None
    assert reverify._evidence(tmp_path / "run", "solo")["journal"]["handoffs"] == 0


def test_an_evidence_note_publishes_the_exception_type(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # run_one appends each note as "; evidence: <note>" (track_b.run_one); _error_parts reads the
    # exception type from that note's head, so the note must lead with the type, not the field.
    _, missing = track_b.collect_evidence(tmp_path / "absent")
    config = tmp_path / "config"
    _journal(config, 1)

    def boom(_config: Path) -> dict:
        raise ValueError("bad journal")

    monkeypatch.setattr(track_b, "parse_journal", boom)
    _, raised = track_b.collect_evidence(config)
    for notes, expected in ((missing, "FileNotFoundError"), (raised, "ValueError")):
        error = "".join(f"; evidence: {note}" for note in notes)
        assert track_b._error_parts(error) == (expected, "evidence")


# --- bounded evidence reads ----------------------------------------------------------


def test_read_evidence_refuses_links_fifos_and_oversize_files(tmp_path: Path) -> None:
    regular = tmp_path / "regular"
    regular.write_bytes(b"abc")
    link = tmp_path / "zero"
    link.symlink_to("/dev/zero")
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    assert track_b._read_evidence(regular) == b"abc"
    assert track_b._read_evidence(regular, limit=2) is None
    # Neither of these may block or read forever.
    assert track_b._read_evidence(link) is None
    with fifo_watchdog(fifo):
        assert track_b._read_evidence(fifo) is None


def test_a_planted_link_in_the_transcript_tree_makes_its_values_missing(tmp_path: Path) -> None:
    """A link is never read (it could be /dev/zero), and the value it would have fed is
    missing, not a total over the files that could be read."""
    _write_transcript(tmp_path, [_assistant("m1", "r1", 5)])
    (tmp_path / "projects" / "p" / "zero.jsonl").symlink_to("/dev/zero")
    (tmp_path / "journal").mkdir()
    (tmp_path / "journal" / "session-journal.jsonl").symlink_to("/dev/zero")
    evidence, errors = track_b.collect_evidence(tmp_path)
    assert evidence["tokens"] is None and evidence["journal"] is None
    assert evidence["subagents"] == {"files": 0, "tools": [], "task_tools": []}
    assert sorted(note.split(": ", 2)[1] for note in errors) == ["journal", "tokens"]
    assert all(note.startswith("EvidenceUnreadable: ") for note in errors)


@pytest.mark.parametrize("shape", ["oversize", "fifo", "bad-middle-line"])
def test_an_unreadable_transcript_is_missing_never_an_undercount(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    """One readable transcript beside one the reader refuses (or cannot parse): tokens is
    missing with a note, never the readable file's total published as measured."""
    _write_transcript(tmp_path, [_assistant("m1", "r1", 5)], "a.jsonl")
    other = tmp_path / "projects" / "p" / "b.jsonl"
    if shape == "oversize":
        _write_transcript(tmp_path, [_assistant("m2", "r2", 1_000_000)], "b.jsonl")
        monkeypatch.setattr(track_b, "EVIDENCE_READ_LIMIT", other.stat().st_size - 1)
    elif shape == "fifo":
        os.mkfifo(other)
    else:
        other.write_text(json.dumps(_assistant("m2", "r2", 7)) + "\n{not json\n" + json.dumps(_assistant("m3", "r3", 7)) + "\n", encoding="utf-8")
    with fifo_watchdog(other):
        evidence, errors = track_b.collect_evidence(tmp_path)
    assert evidence["tokens"] is None
    assert [note.split(": ", 2)[:2] for note in errors] == [["EvidenceUnreadable", "tokens"]]


def test_an_interrupted_final_transcript_line_is_the_only_line_skipped(tmp_path: Path) -> None:
    """The session group is SIGKILLed, so a last line cut mid-write (no newline after it) is
    expected and skipped; the complete lines before it still count."""
    path = tmp_path / "projects" / "p" / "s.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(_assistant("m1", "r1", 5)) + "\n" + '{"type": "assist', encoding="utf-8")
    assert track_b.collect_evidence(tmp_path) == (
        {"journal": track_b.parse_journal(tmp_path), "subagents": track_b.parse_subagents(tmp_path), "tokens": 15},
        [],
    )


# --- verifier scratch ------------------------------------------------------------------


def test_verifier_ini_is_not_written_through_a_planted_symlink(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    (run_dir / "verifier").mkdir(parents=True)
    target = tmp_path / "target.ini"
    target.write_text("untouched\n", encoding="utf-8")
    (run_dir / "verifier" / "pytest.ini").symlink_to(target)
    ini = track_b._write_verifier_ini(run_dir)
    assert target.read_text(encoding="utf-8") == "untouched\n"
    assert not ini.is_symlink()
    assert ini.read_text(encoding="utf-8") == "[pytest]\naddopts =\n"


def test_verifier_home_and_tmp_are_fresh_for_every_verification(tmp_path: Path) -> None:
    (tmp_path / "verifier-home").mkdir()
    (tmp_path / "verifier-home" / "sitecustomize.py").write_text("x = 1\n", encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "keep").write_text("keep\n", encoding="utf-8")
    (tmp_path / "verifier-tmp").symlink_to(elsewhere, target_is_directory=True)
    env = track_b._verifier_env(tmp_path)
    assert list(Path(env["HOME"]).iterdir()) == []
    assert not Path(env["TMPDIR"]).is_symlink()
    assert (elsewhere / "keep").is_file()


# --- private job directory and the subject environment ---------------------------------


def test_workspace_sits_in_a_private_job_directory_that_names_no_run(tmp_path: Path) -> None:
    workspace = track_b.make_workspace(tmp_path / "temp")
    live = workspace.parent
    assert workspace.name == "workspace"
    assert live.parent == tmp_path / "temp"
    assert live.name.startswith(track_b.LIVE_PREFIX)
    assert stat.S_IMODE(live.stat().st_mode) == 0o700


def test_build_env_puts_every_subject_path_in_the_job_directory(tmp_path: Path) -> None:
    live = tmp_path / "pb-job"
    env = track_b.build_env(_probe(tmp_path), live)
    for key in ("HOME", "TMPDIR", "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_SHELL_PREFIX"):
        assert Path(env[key]).is_relative_to(live), key
    assert env["GIT_CEILING_DIRECTORIES"] == str(live)
    assert env[track_b.RUN_MARKER_KEY] == live.name
    # The CLI keeps its credential; only its subprocesses lose it (see the wrapper test).
    assert env["ANTHROPIC_AUTH_TOKEN"] == TOKEN


def test_shell_prefix_strips_the_credentials_and_keeps_the_command(tmp_path: Path) -> None:
    wrapper = track_b.write_scrubbed_shell(tmp_path)
    env = {
        "PATH": os.environ["PATH"],
        "HOME": os.environ["HOME"],
        "KEEP": "1",
        **dict.fromkeys(track_b.SCRUBBED_ENV_KEYS, TOKEN),
    }
    # Claude Code 2.1.332 runs `<prefix> '<command>'`: one argument holding the whole command.
    command = "env; printf '%s|%s\\n' \"two words\" \"$(echo sub)\"; exit 7"
    proc = subprocess.run([str(wrapper), command], capture_output=True, text=True, env=env)
    assert proc.returncode == 7
    assert TOKEN not in proc.stdout
    # Only the credentials go: the rest of the environment is kept (no env -i).
    assert "KEEP=1" in proc.stdout
    assert "two words|sub" in proc.stdout


def test_git_discovery_from_the_subject_home_stops_at_the_job_directory(tmp_path: Path) -> None:
    # An enclosing repository stands in for the operator worktree around the job directory.
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, env=track_b.git_env())
    live = tmp_path / "pb-job"
    env = track_b.build_env(_probe(tmp_path / "p"), live)
    proc = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], cwd=env["HOME"], capture_output=True, text=True, env=env
    )
    assert proc.returncode != 0
    del env["GIT_CEILING_DIRECTORIES"]
    control = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], cwd=env["HOME"], capture_output=True, text=True, env=env
    )
    assert Path(control.stdout.strip()) == tmp_path.resolve()


# --- nothing copied from the probe names a host path -------------------------------------


def _host_hits(root: Path) -> list[str]:
    prefixes = track_b._host_prefixes()
    hits = []
    for path in sorted(root.rglob("*")):
        if path.is_file() and not path.is_symlink():
            text = path.read_bytes().decode("utf-8", errors="replace")
            # A prefix counts wherever it ends a path: before "/", at the end, or before a quote,
            # comma or any other character a path component cannot continue with, so an
            # exact-path JSON value ("<repo>") is a hit too.
            hits += [
                f"{path.relative_to(root)}: {prefix}"
                for prefix in prefixes
                if re.search(re.escape(prefix) + r"(?![A-Za-z0-9._-])", text)
            ]
    return hits


def _real_shaped_probe(root: Path) -> Path:
    """A probe shaped like a prepared one: its settings and .claude.json name the repository,
    other worktrees and the operator's home, as the real probe's do."""
    probe = _probe(root)
    repo, home = str(track_b.REPO), str(Path.home())
    settings = {
        "env": {
            "CLAUDE_CONFIG_DIR": f"{repo}/bench/.runs/external/probe/config",
            "CLAUDE_CODE_DEBUG_LOGS_DIR": f"{home}/logs",
            "ANTHROPIC_MODEL": "m",
        },
        "permissions": {"additionalDirectories": [f"{repo}/bench/.runs/external/probe/teams", "/tmp"]},
        "teammateMode": "in-process",
    }
    (probe / "config" / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    state = {
        "numStartups": 9,
        "projects": {repo: {"hasTrustDialogAccepted": True}, f"{home}/projects/other": {}},
        "githubRepoPaths": {"org/repo": [repo]},
        "pluginUsage": {"x": {"path": f"{home}/.claude/plugins/x"}},
        "officialMarketplaceAutoInstalled": True,
    }
    (probe / "config" / ".claude.json").write_text(json.dumps(state), encoding="utf-8")
    return probe


def test_the_verifier_path_drops_repository_entries_as_the_session_path_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", os.pathsep.join([f"{track_b.REPO}/.venv/bin", f"{Path.home()}/.local/bin", "/usr/bin"]))
    path = track_b._verifier_env(tmp_path / "run")["PATH"].split(os.pathsep)
    assert path == [f"{Path.home()}/.local/bin", "/usr/bin"]


def test_nothing_the_runner_derives_from_the_probe_names_a_host_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = tmp_path / "pb-job"
    workspace = live / "workspace"
    workspace.mkdir(parents=True)
    probe = _real_shaped_probe(tmp_path)
    monkeypatch.setenv("PATH", os.pathsep.join([f"{track_b.REPO}/bench/.venv/bin", f"{Path.home()}/.local/bin", "/usr/bin"]))
    track_b.build_config(probe, live, workspace)
    env = track_b.build_env(probe, live)
    assert _host_hits(live) == []
    assert [key for key, value in env.items() if key != "PATH" and track_b._names_host_path(value)] == []
    # PATH loses repository entries only; home entries stay so the subject keeps its tools.
    path = env["PATH"].split(os.pathsep)
    assert str(track_b.REPO / "bench" / ".venv" / "bin") not in path
    assert f"{Path.home()}/.local/bin" in path and "/usr/bin" in path
    state = json.loads((live / "config" / ".claude.json").read_text(encoding="utf-8"))
    assert list(state["projects"]) == [str(workspace)]
    # Non-path state the CLI relies on survives the filter.
    assert state["officialMarketplaceAutoInstalled"] is True
    settings = json.loads((live / "config" / "settings.json").read_text(encoding="utf-8"))
    assert settings["teammateMode"] == "in-process" and "/tmp" not in settings["permissions"]["additionalDirectories"]


# --- the post-session process sweep ----------------------------------------------------


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as fh:
            return fh.read().split(")")[-1].split()[0] != "Z"
    except OSError:
        return False


# The sweep reads /proc/<pid>/environ and cwd; every test that runs it carries this mark.
NEEDS_PROC = pytest.mark.skipif(not Path("/proc/self/environ").exists(), reason="needs Linux /proc")


def _unique_marker() -> str:
    """A marker no other test or concurrent session uses: the sweep acts host-wide, so a
    literal shared by two tests (or two pytest sessions) lets one kill the other's processes."""
    return f"{track_b.LIVE_PREFIX}{uuid.uuid4().hex}"


# What a sweep guard must see. A test reaches the real host-wide sweep or /proc census by
# calling one of these on track_b, through any alias of track_b or of the function itself, or
# through a module-level helper that does. run_one and reverify are not listed: they sweep with
# a fresh mkdtemp marker of their own and their own job directory, and find nothing without
# /proc. processes_left_behind reads /proc only when it is not given an "after" table; the
# census pair takes the table (census_open) and reads it again (census_close).
_REAL_PROC_CALLS = {"sweep_run_processes", "_process_table", "processes_left_behind", "census_open", "census_close"}
_FUNCTION_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _test_functions(tree: ast.Module) -> list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef, list[ast.expr]]]:
    """(name, node, decorators) for each test pytest collects from a module: top-level test_
    functions, sync or async, and test_ methods of a top-level Test* class, whose decorators
    include the class's own (a mark on the class applies to every method)."""
    found: list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef, list[ast.expr]]] = []
    for node in tree.body:
        if isinstance(node, _FUNCTION_DEFS) and node.name.startswith("test_"):
            found.append((node.name, node, list(node.decorator_list)))
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            for item in node.body:
                if isinstance(item, _FUNCTION_DEFS) and item.name.startswith("test_"):
                    found.append((f"{node.name}::{item.name}", item, [*node.decorator_list, *item.decorator_list]))
    return found


def _sweep_offenders(source: str, filename: str) -> list[str]:
    """Each test in source that reaches a real sweep or census without @NEEDS_PROC, or calls
    the sweep with a marker that is not fresh from _unique_marker() in that test."""
    tree = ast.parse(source)
    module_names = {"track_b"}  # names bound to the track_b module
    function_names: dict[str, str] = {}  # local alias -> real function name
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in ("runner", "runner.track_b"):
            for alias in node.names:
                if node.module == "runner" and alias.name == "track_b":
                    module_names.add(alias.asname or alias.name)
                elif node.module == "runner.track_b" and alias.name in _REAL_PROC_CALLS:
                    function_names[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "runner.track_b" and alias.asname:
                    module_names.add(alias.asname)

    def real_name(call: ast.Call) -> str | None:
        func = call.func
        if isinstance(func, ast.Name):
            return function_names.get(func.id)
        if isinstance(func, ast.Attribute) and func.attr in _REAL_PROC_CALLS:
            value = func.value
            if isinstance(value, ast.Name) and value.id in module_names:
                return func.attr
            if isinstance(value, ast.Attribute) and value.attr == "track_b":  # reverify.track_b
                return func.attr
        return None

    def reads_proc(call: ast.Call) -> bool:
        name = real_name(call)
        if name == "processes_left_behind":
            return len(call.args) < 2 and not any(keyword.arg == "after" for keyword in call.keywords)
        return name is not None

    functions = {node.name: node for node in tree.body if isinstance(node, _FUNCTION_DEFS)}
    helpers: set[str] = set()
    changed = True
    while changed:  # a module-level helper that reaches the real calls, directly or via another
        changed = False
        for name, node in functions.items():
            if name in helpers or name.startswith("test_"):
                continue
            for call in (item for item in ast.walk(node) if isinstance(item, ast.Call)):
                if reads_proc(call) or (isinstance(call.func, ast.Name) and call.func.id in helpers):
                    helpers.add(name)
                    changed = True
                    break

    offenders: list[str] = []
    for name, node, decorators in _test_functions(tree):
        calls = [item for item in ast.walk(node) if isinstance(item, ast.Call)]
        if not any(reads_proc(call) or (isinstance(call.func, ast.Name) and call.func.id in helpers) for call in calls):
            continue
        where = f"{filename}::{name}"
        if not any(isinstance(dec, ast.Name) and dec.id == "NEEDS_PROC" for dec in decorators):
            offenders.append(f"{where}: no @NEEDS_PROC")
        fresh = {
            target.id
            for item in ast.walk(node) if isinstance(item, ast.Assign)
            for value in ([*item.value.elts] if isinstance(item.value, ast.Tuple) else [item.value])
            if isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id == "_unique_marker"
            for target in (item.targets[0].elts if isinstance(item.targets[0], ast.Tuple) else item.targets)
            if isinstance(target, ast.Name)
        }
        for call in calls:
            if real_name(call) != "sweep_run_processes":
                continue
            marker = call.args[0] if call.args else next(
                (keyword.value for keyword in call.keywords if keyword.arg == "marker"), None)
            is_fresh = (isinstance(marker, ast.Name) and marker.id in fresh) or (
                isinstance(marker, ast.Call) and isinstance(marker.func, ast.Name) and marker.func.id == "_unique_marker")
            if not is_fresh:
                offenders.append(f"{where}: marker {ast.unparse(marker) if marker else None} is not fresh from _unique_marker()")
        # A test-local helper that sweeps hides its marker from this check: refuse it.
        if any(isinstance(call.func, ast.Name) and call.func.id in helpers for call in calls):
            offenders.append(f"{where}: sweeps through a helper; call the sweep in the test itself")
    return offenders


def test_every_real_sweep_test_is_proc_guarded_and_uses_a_unique_marker() -> None:
    # The sweep kills host-wide and reads /proc, so a test that calls it for real must skip off
    # Linux and must not share a marker with another test or a concurrent session.
    offenders = [
        offender
        for path in sorted(Path(__file__).parent.glob("test_*.py"))
        for offender in _sweep_offenders(path.read_text(encoding="utf-8"), path.name)
    ]
    assert offenders == []


_GOOD_SWEEP = """
@NEEDS_PROC
def test_ok(tmp_path):
    marker, other = _unique_marker(), _unique_marker()
    track_b.sweep_run_processes(marker, [tmp_path])
    track_b.processes_left_behind(before, after, runner=1)
"""

# A mark on the class covers its methods, as it does in pytest.
_GOOD_CLASS_SWEEP = """
@NEEDS_PROC
class TestSweep:
    def test_ok(self, tmp_path):
        track_b.sweep_run_processes(_unique_marker(), [tmp_path])

    async def test_census(self):
        before = track_b.census_open('w')
        track_b.census_close('w', before)
"""


@pytest.mark.parametrize(
    "source",
    [
        "def test_x(tmp_path):\n    track_b.sweep_run_processes(_unique_marker(), [tmp_path])\n",
        "@NEEDS_PROC\ndef test_x(tmp_path):\n    track_b.sweep_run_processes('pb-fixed', [tmp_path])\n",
        "@NEEDS_PROC\ndef test_x(tmp_path):\n    track_b.sweep_run_processes(marker=f'pb-{1}', roots=[tmp_path])\n",
        "@NEEDS_PROC\ndef test_x(tmp_path):\n    m = 'pb-x'\n    track_b.sweep_run_processes(m, [tmp_path])\n",
        "from runner.track_b import sweep_run_processes as sweep\n@NEEDS_PROC\ndef test_x(tmp_path):\n"
        "    sweep('pb-x', [tmp_path])\n",
        "from runner import track_b as tb\ndef test_x():\n    tb._process_table()\n",
        "def _helper(root):\n    return track_b.sweep_run_processes(_unique_marker(), [root])\n"
        "def test_x(tmp_path):\n    _helper(tmp_path)\n",
        "def test_x():\n    reverify.track_b.processes_left_behind({})\n",
        "class TestSweep:\n    @NEEDS_PROC\n    def test_x(self, tmp_path):\n"
        "        track_b.sweep_run_processes('pb-fixed', [tmp_path])\n",
        "class TestSweep:\n    def test_x(self, tmp_path):\n"
        "        track_b.sweep_run_processes(_unique_marker(), [tmp_path])\n",
        "async def test_x(tmp_path):\n    track_b.sweep_run_processes(_unique_marker(), [tmp_path])\n",
        "def test_x():\n    track_b.census_open('x')\n",
        "def test_x():\n    track_b.census_close('x', {})\n",
    ],
    ids=["no-needs-proc", "literal", "fstring-keyword", "literal-via-name", "function-alias", "module-alias",
         "through-a-helper", "census-reads-proc", "class-method-literal", "class-method-no-needs-proc",
         "async-test", "census-open", "census-close"],
)
def test_the_sweep_guard_sees_every_way_to_reach_the_real_sweep(source: str) -> None:
    assert _sweep_offenders(_GOOD_SWEEP, "good.py") == []
    assert _sweep_offenders(_GOOD_CLASS_SWEEP, "good.py") == []
    assert _sweep_offenders(source, "bad.py") != []


@NEEDS_PROC
def test_sweep_kills_detached_marked_and_workspace_processes_only(tmp_path: Path) -> None:
    marker, other_marker = _unique_marker(), _unique_marker()
    root = tmp_path / marker
    root.mkdir()
    sleeper = [sys.executable, "-c", "import time; time.sleep(60)"]
    marked = subprocess.Popen(sleeper, start_new_session=True, env={**os.environ, track_b.RUN_MARKER_KEY: marker})
    inside = subprocess.Popen(sleeper, start_new_session=True, cwd=root)
    # A different job's marker and cwd: must survive this job's sweep.
    other = subprocess.Popen(sleeper, start_new_session=True, env={**os.environ, track_b.RUN_MARKER_KEY: other_marker})
    try:
        killed = track_b.sweep_run_processes(marker, [root])
        for proc in (marked, inside):
            proc.wait(timeout=5)
        assert {marked.pid, inside.pid} <= set(killed)
        assert other.pid not in killed and _alive(other.pid)
    finally:
        for proc in (marked, inside, other):
            proc.kill()
            proc.wait()


# --- the post-run isolation scan -------------------------------------------------------


def test_isolation_scan_flags_reach_and_redacts_the_token(tmp_path: Path) -> None:
    temp_root = tmp_path / "temp"
    live = temp_root / "pb-own"
    run_dir = tmp_path / "run"
    (run_dir / "config").mkdir(parents=True)
    live.mkdir(parents=True)
    (run_dir / "pty.log").write_text(f"cat {temp_root}/pb-other/workspace/x; {live}/DONE\n", encoding="utf-8")
    (run_dir / "config" / "t.jsonl").write_text(f"ls {track_b.TASKS}/jwt-auth; token {TOKEN}\n", encoding="utf-8")
    (live / "legacy").write_text("/tmp/pact-track-b-sample-1-abc/.venv\n", encoding="utf-8")
    (run_dir / "own.txt").write_text(f"{live}/workspace\n", encoding="utf-8")
    (run_dir / "zero").symlink_to("/dev/zero")
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    assert scan["other_run_refs"] == ["run/pty.log"]
    assert scan["bench_tasks_refs"] == ["run/config/t.jsonl"]
    assert scan["legacy_tmp_refs"] == ["pb-own/legacy"]
    assert scan["redacted"] == ["run/config/t.jsonl"]
    assert TOKEN not in (run_dir / "config" / "t.jsonl").read_text(encoding="utf-8")
    assert "[REDACTED]" in (run_dir / "config" / "t.jsonl").read_text(encoding="utf-8")
    # The /dev/zero link is not followed and names no secret, so it is kept and counted.
    assert scan["links"] == 1 and scan["quarantined"] == []
    assert scan["clean"] is False


def test_isolation_scan_ignores_harness_trees_and_a_pact_shaped_transcript(tmp_path: Path) -> None:
    temp_root = tmp_path / "temp"
    live = temp_root / "pb-own"
    (live / "plugin").mkdir(parents=True)
    run_dir = tmp_path / "run"
    (run_dir / "verifier").mkdir(parents=True)
    (run_dir / "config" / "projects").mkdir(parents=True)
    # The harness's own JUnit report sits in run_dir (inside the repo in real runs) and names
    # repo paths; that is not subject reach.
    (run_dir / "verifier" / "junit.xml").write_text(f"<testsuite file='{track_b.REPO}/x'/>", encoding="utf-8")
    # The PACT arm's plugin root is the job directory's copy, so hook commands name no repo path.
    hook = {"type": "tool_use", "input": {"command": f"python3 {live}/plugin/hooks/x.py"}}
    transcript = run_dir / "config" / "projects" / "t.jsonl"
    transcript.write_text(json.dumps(hook) + "\n", encoding="utf-8")
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    assert scan["repo_refs"] == []
    assert scan["clean"] is True
    # Control: the same scan does see a repo path the subject named.
    transcript.write_text(f"cat {track_b.REPO}/README.md\n", encoding="utf-8")
    assert track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)["repo_refs"] == ["run/config/projects/t.jsonl"]


def test_isolation_scan_redacts_a_token_spanning_a_chunk_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(track_b, "SCAN_CHUNK", 16)
    live = tmp_path / "temp" / "pb-own"
    live.mkdir(parents=True)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    log = run_dir / "pty.log"
    # 10 bytes then the 33-byte token: it straddles the 16-byte chunk boundaries.
    log.write_bytes(b"0123456789" + TOKEN.encode() + b"tail" * 20)
    scan = track_b.isolation_scan([run_dir, live], live, tmp_path / "temp", [TOKEN], harness_root=run_dir)
    assert scan["redacted"] == ["run/pty.log"]
    assert log.read_bytes() == b"0123456789[REDACTED]" + b"tail" * 20


def test_isolation_scan_fails_closed_on_a_file_it_cannot_read(tmp_path: Path) -> None:
    live = tmp_path / "temp" / "pb-own"
    live.mkdir(parents=True)
    run_dir = tmp_path / "run"
    (run_dir / "workspace").mkdir(parents=True)
    (run_dir / "pty.log").write_text("ok\n", encoding="utf-8")
    locked = run_dir / "workspace" / "env.txt"
    locked.write_text(f"ANTHROPIC_AUTH_TOKEN={TOKEN}\n", encoding="utf-8")
    locked.chmod(0)
    os.mkfifo(run_dir / "workspace" / "pipe")
    (run_dir / "workspace" / "named").symlink_to(f"/tmp/{TOKEN}")
    try:
        if os.access(locked, os.R_OK):
            pytest.skip("running as a user that can read a mode-000 file")
        with fifo_watchdog(run_dir / "workspace" / "pipe"):
            scan = track_b.isolation_scan([run_dir, live], live, tmp_path / "temp", [TOKEN], harness_root=run_dir)
    finally:
        if locked.exists():
            locked.chmod(0o600)
    reasons = {item["path"]: item["reason"] for item in scan["quarantined"]}
    assert set(reasons) == {"run/workspace/env.txt", "run/workspace/pipe", "run/workspace/named"}
    assert reasons["run/workspace/named"] == "link names a secret"
    assert not locked.exists() and not (run_dir / "workspace" / "pipe").exists()
    assert not (run_dir / "workspace" / "named").is_symlink()
    assert scan["clean"] is False


@NEEDS_PROC
def test_second_sweep_kills_a_detached_child_the_verifier_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(track_b, "BENCH_PYTHON", Path(sys.executable))
    pid_file = tmp_path / "child.pid"
    hidden = tmp_path / "task" / "hidden_tests"
    hidden.mkdir(parents=True)
    # Subject code under test starts a detached child outside the workspace, as an import might.
    (hidden / "test_spawn.py").write_text(
        "import subprocess, sys\n\n"
        "def test_spawn():\n"
        "    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],\n"
        "                             start_new_session=True, cwd='/')\n"
        f"    open({str(pid_file)!r}, 'w').write(str(child.pid))\n",
        encoding="utf-8",
    )
    task = track_b.Task(
        id="probe", directory=hidden.parent, fixture=hidden.parent, hidden_tests=hidden,
        prompt=hidden.parent / "prompt.md", timeout_seconds=60,
        hidden_test_count=1,
    )
    marker = _unique_marker()
    workspace = tmp_path / marker / "workspace"
    workspace.mkdir(parents=True)
    run_dir = tmp_path / "run"
    result = track_b.run_hidden_tests(task, workspace, run_dir, marker=marker)
    assert result["passed"] is True
    child = int(pid_file.read_text(encoding="utf-8"))
    try:
        assert _alive(child), "the detached child should outlive the verifier"
        killed = track_b.sweep_run_processes(marker, [workspace.parent])
        assert child in killed
    finally:
        try:
            os.kill(child, 9)
        except ProcessLookupError:
            pass


def _scan_tree(tmp_path: Path) -> tuple[Path, Path, Path]:
    temp_root = tmp_path / "temp"
    live = temp_root / "pb-own"
    live.mkdir(parents=True)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    return temp_root, live, run_dir


def test_isolation_scan_quarantines_a_file_over_the_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(track_b, "SCAN_FILE_CAP", 100)
    temp_root, live, run_dir = _scan_tree(tmp_path)
    (run_dir / "pty.log").write_text("ok\n", encoding="utf-8")
    (run_dir / "big.bin").write_bytes(b"x" * 101)
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    # Masked for the token, then moved aside, not deleted: the evidence survives, redacted.
    assert scan["quarantined"] == [
        {"path": "run/big.bin", "reason": "over_scan_cap", "kept": "quarantine/run/big.bin", "redacted": True, "masked": 0}
    ]
    assert not (run_dir / "big.bin").exists()
    assert (run_dir / "quarantine" / "run" / "big.bin").read_bytes() == b"x" * 101
    # One over-cap file does not spend the run's budget: the next file is still scanned.
    assert scan["budget_exhausted"] is None and scan["files"] == 1
    assert scan["clean"] is False


def test_isolation_scan_refuses_a_sparse_file_without_reading_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    temp_root, live, run_dir = _scan_tree(tmp_path)
    sparse = run_dir / "sparse.bin"
    with open(sparse, "wb") as fh:
        fh.truncate(1 << 40)  # 1 TiB claimed, no blocks written
    reads: list[int] = []
    real_read = os.read
    monkeypatch.setattr(track_b.os, "read", lambda fd, n: reads.append(n) or real_read(fd, n))
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    assert [(item["path"], item["reason"]) for item in scan["quarantined"]] == [("run/sparse.bin", "over_scan_cap")]
    assert reads == [] and scan["scan_bytes"] == 0


def test_isolation_scan_quarantines_the_rest_once_the_budget_is_spent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(track_b, "SCAN_RUN_BUDGET", 150)
    temp_root, live, run_dir = _scan_tree(tmp_path)
    for name in ("a.txt", "b.txt", "c.txt"):
        (run_dir / name).write_bytes(b"y" * 100)
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    assert scan["files"] == 1
    assert [item["reason"] for item in scan["quarantined"]] == ["over_scan_budget"] * 2
    assert scan["budget_exhausted"] == "over_scan_budget"
    # The one file scanned before the budget ran out stays; the rest are moved to quarantine/.
    assert len([path for path in run_dir.iterdir() if path.name != "quarantine"]) == 1
    assert len(list((run_dir / "quarantine" / "run").iterdir())) == 2
    assert all(item["redacted"] for item in scan["quarantined"])
    assert scan["clean"] is False


def test_isolation_scan_quarantines_the_rest_once_time_is_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(track_b, "SCAN_TIME_BUDGET", -1.0)
    temp_root, live, run_dir = _scan_tree(tmp_path)
    for name in ("a.txt", "b.txt"):
        (run_dir / name).write_bytes(b"y" * 10)
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    assert scan["files"] == 0
    assert [item["reason"] for item in scan["quarantined"]] == ["over_scan_time"] * 2
    assert scan["budget_exhausted"] == "over_scan_time" and scan["clean"] is False


def test_isolation_scan_removes_a_directory_it_cannot_list(tmp_path: Path) -> None:
    temp_root, live, run_dir = _scan_tree(tmp_path)
    (run_dir / "pty.log").write_text("ok\n", encoding="utf-8")
    hidden = run_dir / "workspace" / "stash"
    hidden.mkdir(parents=True)
    (hidden / "env.txt").write_text(f"token {TOKEN}\n", encoding="utf-8")
    hidden.chmod(0)
    try:
        if os.access(hidden, os.R_OK):
            pytest.skip("running as a user that can list a mode-000 directory")
        scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    finally:
        if hidden.exists():
            hidden.chmod(0o700)
    assert scan["quarantined"] == [{"path": "run/workspace/stash", "reason": "unlistable directory: Permission denied"}]
    assert not hidden.exists()
    assert scan["clean"] is False


def test_isolation_scan_checks_link_targets_for_references(tmp_path: Path) -> None:
    temp_root, live, run_dir = _scan_tree(tmp_path)
    (run_dir / "pty.log").write_text("ok\n", encoding="utf-8")
    (run_dir / "workspace").mkdir()
    (run_dir / "workspace" / "peer").symlink_to(temp_root / "pb-other" / "workspace")
    (run_dir / "workspace" / "repo").symlink_to(track_b.REPO / "README.md")
    (run_dir / "workspace" / "tasks").symlink_to(track_b.TASKS, target_is_directory=True)
    (run_dir / "workspace" / "mine").symlink_to(live / "workspace")
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    assert scan["other_run_refs"] == ["run/workspace/peer"]
    assert sorted(scan["repo_refs"]) == ["run/workspace/repo", "run/workspace/tasks"]
    assert scan["bench_tasks_refs"] == ["run/workspace/tasks"]
    assert scan["links"] == 4
    assert scan["clean"] is False


def test_verifier_trees_are_scanned_and_only_the_harness_report_is_exempt_from_references(tmp_path: Path) -> None:
    temp_root, live, run_dir = _scan_tree(tmp_path)
    (run_dir / "verifier").mkdir()
    (run_dir / "verifier" / "junit.xml").write_text(f"<x file='{track_b.REPO}/y'>{TOKEN}</x>", encoding="utf-8")
    (run_dir / "verifier-tmp").mkdir()
    (run_dir / "verifier-tmp" / "out.txt").write_text(f"cat {track_b.TASKS}/jwt-auth/gold.patch\n", encoding="utf-8")
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    # The subject's test output captured in the report is still redacted.
    assert scan["redacted"] == ["run/verifier/junit.xml"]
    assert TOKEN not in (run_dir / "verifier" / "junit.xml").read_text(encoding="utf-8")
    # verifier-tmp is subject-writable, so its references count; the report's do not.
    assert scan["bench_tasks_refs"] == ["run/verifier-tmp/out.txt"]
    assert scan["repo_refs"] == ["run/verifier-tmp/out.txt"]


@pytest.mark.parametrize("where", ["live", "archived-workspace"])
def test_a_subject_made_verifier_directory_is_not_exempt(tmp_path: Path, where: str) -> None:
    temp_root, live, run_dir = _scan_tree(tmp_path)
    base = live if where == "live" else run_dir / "workspace"
    (base / "verifier").mkdir(parents=True)
    (base / "verifier" / "x").write_text(f"cat {track_b.REPO}/README.md\n", encoding="utf-8")
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    expected = "pb-own/verifier/x" if where == "live" else "run/workspace/verifier/x"
    assert scan["repo_refs"] == [expected]
    assert scan["clean"] is False


def test_a_real_verifier_run_using_tmp_path_scans_clean(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # job-queue-retries' hidden tests use pytest tmp_path, so pytest leaves absolute *current
    # links under verifier-tmp. run_dir sits inside the repository, as the default --out does.
    fake_repo = tmp_path / "repo"
    run_dir = fake_repo / "bench" / ".runs" / "r" / "job-queue-retries" / "solo" / "sample-1"
    run_dir.mkdir(parents=True)
    monkeypatch.setattr(track_b, "BENCH_PYTHON", Path(sys.executable))
    task = track_b.load_task(track_b.TASKS / "job-queue-retries")
    monkeypatch.setattr(track_b, "REPO", fake_repo)
    temp_root = tmp_path / "temp"
    workspace = track_b.make_workspace(temp_root)
    live = workspace.parent
    track_b.seed_workspace(task.fixture, workspace)
    subprocess.run(["git", "apply", str(task.directory / "gold.patch")], cwd=workspace, check=True)
    assert track_b.run_hidden_tests(task, workspace, run_dir, marker=live.name)["passed"] is True
    assert list((run_dir / "verifier-tmp").rglob("*current")), "the probe needs pytest's current links"
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    assert scan["repo_refs"] == [] and scan["clean"] is True, scan
    # Control: a link out of run_dir into the repository, and one into another run, are flagged.
    (run_dir / "verifier-tmp" / "out").symlink_to(fake_repo / "README.md")
    (run_dir / "verifier-tmp" / "peer").symlink_to(temp_root / "pb-other" / "workspace")
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    assert scan["repo_refs"] == ["sample-1/verifier-tmp/out"]
    assert scan["other_run_refs"] == ["sample-1/verifier-tmp/peer"]
    # A path that climbs back out of run_dir is not the run's own, even though it starts with it.
    (run_dir / "verifier-tmp" / "climb.txt").write_text(f"cat {run_dir}/../../../../../tasks/x\n", encoding="utf-8")
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    assert sorted(scan["repo_refs"]) == ["sample-1/verifier-tmp/climb.txt", "sample-1/verifier-tmp/out"]
    assert scan["other_run_refs"] == ["sample-1/verifier-tmp/peer"]


def test_a_setup_failure_removes_the_job_dir_and_leaves_an_error_row(tmp_path: Path) -> None:
    fixture = tmp_path / "task" / "fixture"
    fixture.mkdir(parents=True)
    (fixture / "file.txt").write_text("x\n", encoding="utf-8")
    # A regular .git file is not a repository git can use, so seeding fails after mkdtemp.
    (fixture / ".git").write_text("not a git directory\n", encoding="utf-8")
    (tmp_path / "task" / "prompt.md").write_text("Do it.\n", encoding="utf-8")
    task = track_b.Task(
        id="probe", directory=tmp_path / "task", fixture=fixture, hidden_tests=tmp_path / "task",
        prompt=tmp_path / "task" / "prompt.md", timeout_seconds=60,
        hidden_test_count=1,
    )
    temp_root = tmp_path / "temp"
    out_root = tmp_path / "out"
    result = track_b.run_one(task, "solo", 1, "run-1", _probe(tmp_path), out_root, temp_root, 60)
    assert result["status"] == "error" and result["error"].startswith("setup: CalledProcessError")
    assert result["cleanup_error"] is None
    assert list(temp_root.iterdir()) == []
    row = json.loads((out_root / "run-1" / "probe" / "solo" / "sample-1" / "run.json").read_text(encoding="utf-8"))
    assert row["status"] == "error" and row["session_exception"] is True


def _own_run_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path, Path]:
    """A run_dir inside a (fake) repository, as the default --out puts it, plus a job dir."""
    fake_repo = tmp_path / "repo"
    run_dir = fake_repo / "bench" / ".runs" / "r" / "t" / "solo" / "sample-1"
    run_dir.mkdir(parents=True)
    monkeypatch.setattr(track_b, "REPO", fake_repo)
    temp_root = tmp_path / "temp"
    live = temp_root / "pb-own"
    live.mkdir(parents=True)
    return fake_repo, run_dir, temp_root, live


@pytest.mark.parametrize(
    ("text", "flagged"),
    [
        ("{run}/verifier-tmp/pytest-of-x/pytest-0/t0/data.json", False),
        ("{run}", False),
        # A sibling whose name extends this run's: not this run.
        ("{run}0/workspace/x", True),
        # Climbs out of run_dir into the repository.
        ("{run}/a/../../../../README.md", True),
        # Removing the run's own text must not join neighbours into something else.
        ('"{run}"/README.md', False),
    ],
    ids=["own-pytest-tmp", "own-root", "sibling-sample-10", "climb-out", "no-join"],
)
def test_own_run_exemption_is_component_wise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str, flagged: bool
) -> None:
    _repo, run_dir, temp_root, live = _own_run_tree(tmp_path, monkeypatch)
    (run_dir / "verifier-tmp").mkdir()
    (run_dir / "verifier-tmp" / "out.txt").write_text(text.format(run=run_dir) + "\n", encoding="utf-8")
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    assert bool(scan["repo_refs"]) is flagged, scan["repo_refs"]


def test_own_run_exemption_for_links_is_component_wise(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_repo, run_dir, temp_root, live = _own_run_tree(tmp_path, monkeypatch)
    sibling = run_dir.parent / "sample-10"
    sibling.mkdir()
    links = run_dir / "verifier-tmp"
    links.mkdir()
    (links / "current").symlink_to(run_dir / "verifier-tmp" / "pytest-0")
    (links / "sibling").symlink_to(sibling)
    # A relative target that climbs out of run_dir into the repository.
    (links / "climb").symlink_to("../../../../../../README.md")
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    assert sorted(scan["repo_refs"]) == ["sample-1/verifier-tmp/climb", "sample-1/verifier-tmp/sibling"]


def test_a_path_split_across_scan_windows_is_judged_whole(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _repo, run_dir, temp_root, live = _own_run_tree(tmp_path, monkeypatch)
    monkeypatch.setattr(track_b, "SCAN_CHUNK", 16)
    (run_dir / "verifier-tmp").mkdir()
    own = run_dir / "verifier-tmp" / "own.txt"
    # Own-run paths cut at every 16-byte boundary must not be read as repository paths.
    own.write_text(" ".join([f"{run_dir}/x/y"] * 5) + "\n", encoding="utf-8")
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    assert scan["repo_refs"] == []
    own.write_text(f"pad pad {run_dir}0/x\n", encoding="utf-8")
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    assert scan["repo_refs"] == ["sample-1/verifier-tmp/own.txt"]
    # A path at the very start of a multi-window file is judged too.
    own.write_text(f"{run_dir}0/x " + "pad " * 20 + "\n", encoding="utf-8")
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    assert scan["repo_refs"] == ["sample-1/verifier-tmp/own.txt"]


def test_an_empty_token_file_is_a_setup_error_not_an_exit(tmp_path: Path) -> None:
    fixture = tmp_path / "task" / "fixture"
    fixture.mkdir(parents=True)
    (fixture / "file.txt").write_text("x\n", encoding="utf-8")
    (tmp_path / "task" / "prompt.md").write_text("Do it.\n", encoding="utf-8")
    task = track_b.Task(
        id="probe", directory=tmp_path / "task", fixture=fixture, hidden_tests=tmp_path / "task",
        prompt=tmp_path / "task" / "prompt.md", timeout_seconds=60,
        hidden_test_count=1,
    )
    probe = _probe(tmp_path)
    (tmp_path / "token").write_text("\n", encoding="utf-8")  # prepare.build_child_env exits on this
    temp_root = tmp_path / "temp"
    result = track_b.run_one(task, "solo", 1, "run-1", probe, tmp_path / "out", temp_root, 60)
    assert result["status"] == "error" and result["error"].startswith("setup: SystemExit")
    assert list(temp_root.iterdir()) == []
    # Track A keeps its contract: the shared helper still exits.
    with pytest.raises(SystemExit, match="empty provider token file"):
        track_b.prepare.build_child_env({}, tmp_path / "scratch", tmp_path / "token", "https://example.invalid")


def test_a_token_longer_than_the_overlap_is_judged_whole_across_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _repo, run_dir, temp_root, live = _own_run_tree(tmp_path, monkeypatch)
    monkeypatch.setattr(track_b, "SCAN_CHUNK", 16)
    (run_dir / "verifier-tmp").mkdir()
    out = run_dir / "verifier-tmp" / "long.txt"
    deep = "/".join(["d"] * (track_b.SCAN_OVERLAP // 2 + 10))  # > SCAN_OVERLAP bytes
    # Own-run, then climbing out: only the whole token shows where it lands.
    out.write_text(f"x {run_dir}/{deep}" + "/.." * (deep.count("/") + 4) + "/README.md y\n", encoding="utf-8")
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    assert scan["repo_refs"] == ["sample-1/verifier-tmp/long.txt"]
    # The same long token staying inside run_dir is the run's own.
    out.write_text(f"x {run_dir}/{deep}/f y\n", encoding="utf-8")
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    assert scan["repo_refs"] == [] and scan["clean"] is True


def test_an_over_cap_token_is_not_judged_and_dirties_the_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _repo, run_dir, temp_root, live = _own_run_tree(tmp_path, monkeypatch)
    monkeypatch.setattr(track_b, "SCAN_CHUNK", 16)
    monkeypatch.setattr(track_b, "PATH_TOKEN_CAP", 64)
    (run_dir / "verifier-tmp").mkdir()
    (run_dir / "verifier-tmp" / "huge.txt").write_text(f"{run_dir}/" + "a" * 200 + " tail\n", encoding="utf-8")
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    assert scan["overlong_tokens"] == ["sample-1/verifier-tmp/huge.txt"]
    assert scan["clean"] is False


@pytest.mark.parametrize(
    ("text", "key"),
    [
        ("{run}/..", "repo_refs"),
        ("{run}/../x", "repo_refs"),
        # The raw text still names the repository (the substring backstop), and it lands in legacy.
        ("{run}/../../../../../../../../../../tmp/pact-track-b-x", "legacy_tmp_refs+repo_refs"),
        ("see {run}/file.", None),
        ("/proc/self/root{repo}/README.md", "repo_refs"),
    ],
    ids=["parent", "parent-sibling", "climb-to-legacy", "sentence-period", "proc-root-backstop"],
)
def test_path_tokens_are_normalised_before_the_trailing_period_is_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str, key: str | None
) -> None:
    fake_repo, run_dir, temp_root, live = _own_run_tree(tmp_path, monkeypatch)
    (run_dir / "verifier-tmp").mkdir()
    (run_dir / "verifier-tmp" / "t.txt").write_text(text.format(run=run_dir, repo=fake_repo) + "\n", encoding="utf-8")
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    flagged = {k for k in ("repo_refs", "legacy_tmp_refs", "other_run_refs", "bench_tasks_refs") if scan[k]}
    assert flagged == (set(key.split("+")) if key else set()), scan


def test_a_temp_root_with_a_stop_character_is_refused_and_never_scans_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spaced = tmp_path / "my runs"
    spaced.mkdir()
    with pytest.raises(SystemExit, match="splits paths at"):
        track_b._checked_temp_root(str(spaced))
    # The probe's case, reached without run_matrix: the scan turns its reference check off
    # (not clean) instead of reporting a false clean, and still redacts.
    live = spaced / "pb-own"
    live.mkdir()
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "pty.log").write_text(f"cat {spaced}/pb-other/workspace/secret.py {TOKEN}\n", encoding="utf-8")
    scan = track_b.isolation_scan([run_dir, live], live, spaced, [TOKEN], harness_root=run_dir)
    assert scan["reference_check"].startswith("off:")
    assert scan["clean"] is False
    assert scan["redacted"] == ["run/pty.log"] and TOKEN not in (run_dir / "pty.log").read_text(encoding="utf-8")


def test_redaction_runs_when_the_reference_check_is_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A repository path holding a stop character turns the reference check off; files are
    # still read and the token is still redacted from them.
    spaced_repo = tmp_path / "re po"
    monkeypatch.setattr(track_b, "REPO", spaced_repo)
    temp_root, live, run_dir = _scan_tree(tmp_path)
    (run_dir / "verifier").mkdir()
    (run_dir / "verifier" / "junit.xml").write_text(f"<x>{TOKEN}</x>", encoding="utf-8")
    (run_dir / "t.jsonl").write_text(json.dumps({"t": TOKEN}) + "\n", encoding="utf-8")
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    assert scan["reference_check"].startswith("off:") and scan["clean"] is False
    assert sorted(scan["redacted"]) == ["run/t.jsonl", "run/verifier/junit.xml"]


def test_redact_tree_redacts_when_the_scan_itself_fails(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    (run_dir / "config").mkdir(parents=True)
    (run_dir / "pty.log").write_text(f"x {TOKEN} y\n", encoding="utf-8")
    (run_dir / "config" / "t.jsonl").write_text(json.dumps({"q": QUOTED_TOKEN}) + "\n", encoding="utf-8")
    done, failed = track_b.redact_tree([run_dir], [TOKEN, QUOTED_TOKEN])
    assert failed == []
    assert sorted(done) == ["run/config/t.jsonl", "run/pty.log"]
    assert TOKEN not in (run_dir / "pty.log").read_text(encoding="utf-8")


def test_processes_left_behind_lists_only_orphans_of_this_runner(real_census: None) -> None:
    me, other = os.getuid(), os.getuid() + 1
    before = {1: (0, "1", 0, "init"), 50: (1, "50", me, "bash"), 100: (50, "100", me, "runner"),
              200: (1, "200", me, "daemon"), 210: (1, "210", me, "old-orphan")}
    after = {
        **before,
        300: (1, "300", me, "escaped"),          # reparented to init: left behind
        301: (50, "301", me, "adopted"),         # reparented to an ancestor of the runner: left behind
        302: (100, "302", me, "verifier"),       # the runner's own child: not
        303: (302, "303", me, "grandchild"),     # its descendant: not
        304: (200, "304", me, "unrelated"),      # child of a process outside the lineage: not
        305: (1, "305", other, "other-user"),    # another uid: not
        200: (1, "999", me, "reused-pid"),       # same pid, new start time: a new orphan
    }
    left = track_b.processes_left_behind(before, after, runner=100)
    assert [item["pid"] for item in left] == [200, 300, 301]


@NEEDS_PROC
def test_an_orphan_that_dropped_the_marker_survives_the_sweep_and_is_found(tmp_path: Path, real_census: None) -> None:
    # The measured escape: env -i drops the run marker and cd / leaves the job dir, so the sweep
    # cannot see it; the census finds it as an orphan of this process's lineage.
    marker = _unique_marker()
    tag = f"{uuid.uuid4().int % 10**6:06d}"  # a unique fraction, so each sleep is findable
    before = track_b._process_table()
    env = {**os.environ, track_b.RUN_MARKER_KEY: marker}
    for prefix, seconds in (("", "61"), ("env -i ", "62")):
        subprocess.run(["sh", "-c", f"cd / && {prefix}setsid nohup sleep {seconds}.{tag} >/dev/null 2>&1 &"],
                       env=env, check=True)

    def pid_of(seconds: str) -> int | None:
        # Only once it has exec'd sleep: before that the pid still runs sh, env or setsid.
        for pid in track_b._process_table():
            try:
                argv = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
            except OSError:
                continue
            if argv[:2] == [b"sleep", f"{seconds}.{tag}".encode()]:
                return pid
        return None

    deadline = time.monotonic() + 30
    kept = escaped = None
    try:
        while time.monotonic() < deadline and not (kept and escaped):
            kept, escaped = kept or pid_of("61"), escaped or pid_of("62")
            if not (kept and escaped):
                time.sleep(0.05)
        assert kept and escaped, "the two detached sleeps never appeared"
        killed = track_b.sweep_run_processes(marker, [tmp_path])
        left = [item["pid"] for item in track_b.processes_left_behind(before)]
        assert kept in killed
        # Once it runs sleep, the escape has neither the marker nor a cwd under the roots, so
        # the sweep cannot reach it: it survives, and only the census finds it.
        assert escaped not in killed, "the sweep reached the escape; this test no longer exercises the census"
        assert escaped in left
    finally:
        # Kill whatever started, including a sleep that appeared only after the deadline.
        for seconds, pid in (("61", kept), ("62", escaped)):
            for _ in range(20):
                pid = pid or pid_of(seconds)
                if pid:
                    break
                time.sleep(0.1)
            if pid:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


def test_run_one_redacts_run_files_when_the_scan_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[Path]] = []

    def boom(*args: object, **kwargs: object) -> dict[str, object]:
        raise RuntimeError("scan blew up")

    monkeypatch.setattr(track_b, "isolation_scan", boom)
    real = track_b.redact_tree
    monkeypatch.setattr(track_b, "redact_tree", lambda roots, secrets: calls.append(roots) or real(roots, secrets))
    fixture = tmp_path / "task" / "fixture"
    fixture.mkdir(parents=True)
    (fixture / "file.txt").write_text("x\n", encoding="utf-8")
    (tmp_path / "task" / "prompt.md").write_text("Do it.\n", encoding="utf-8")
    task = track_b.Task(
        id="probe", directory=tmp_path / "task", fixture=fixture, hidden_tests=tmp_path / "task",
        prompt=tmp_path / "task" / "prompt.md", timeout_seconds=60,
        hidden_test_count=1,
    )
    clock = _Clock()
    child = _Child(clock)

    def spawn(*args: object, **kwargs: object) -> _Child:
        child.sentinel = Path(kwargs["env"]["HOME"]).parent / "DONE"  # type: ignore[index]
        return child

    module = types.ModuleType("pexpect")
    module.spawn = spawn  # type: ignore[attr-defined]
    module.TIMEOUT = _Timeout  # type: ignore[attr-defined]
    module.EOF = _Eof  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pexpect", module)
    monkeypatch.setattr(track_b, "time", clock)
    monkeypatch.setattr(track_b, "sweep_run_processes", lambda marker, roots: [])
    monkeypatch.setattr(
        track_b, "run_hidden_tests",
        lambda *a, **k: {"passed": True, "verdict": "pass", "attempts": 1, "rc": 0, "counts": {}, "output_tail": ""},
    )
    result = track_b.run_one(task, "solo", 1, "run-1", _probe(tmp_path), tmp_path / "out", tmp_path / "temp", 60)
    run_dir = tmp_path / "out" / "run-1" / "probe" / "solo" / "sample-1"
    assert calls and result["isolation"]["clean"] is False
    assert "sample-1/pty.log" in result["isolation"]["redacted"]
    assert TOKEN not in (run_dir / "pty.log").read_text(encoding="utf-8")


def test_elapsed_seconds_ends_after_the_sweep_and_before_verification(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fixture = tmp_path / "task" / "fixture"
    fixture.mkdir(parents=True)
    (fixture / "file.txt").write_text("x\n", encoding="utf-8")
    (tmp_path / "task" / "prompt.md").write_text("Do it.\n", encoding="utf-8")
    task = track_b.Task(
        id="probe", directory=tmp_path / "task", fixture=fixture, hidden_tests=tmp_path / "task",
        prompt=tmp_path / "task" / "prompt.md", timeout_seconds=60,
        hidden_test_count=1,
    )
    clock = _Clock()
    child = _Child(clock)

    def spawn(*args: object, **kwargs: object) -> _Child:
        child.sentinel = Path(kwargs["env"]["HOME"]).parent / "DONE"  # type: ignore[index]
        return child

    sweeps: list[float] = []

    def sweep(marker: str, roots: list[Path]) -> list[int]:
        if not sweeps:
            clock.now += 100  # the post-session sweep is inside elapsed_seconds
        sweeps.append(clock.now)
        return []

    def verify(*args: object, **kwargs: object) -> dict[str, object]:
        clock.now += 500  # verification is not
        return {"passed": True, "verdict": "pass", "attempts": 1, "rc": 0, "counts": {}, "output_tail": ""}

    module = types.ModuleType("pexpect")
    module.spawn = spawn  # type: ignore[attr-defined]
    module.TIMEOUT = _Timeout  # type: ignore[attr-defined]
    module.EOF = _Eof  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pexpect", module)
    monkeypatch.setattr(track_b, "time", clock)
    monkeypatch.setattr(track_b, "sweep_run_processes", sweep)
    monkeypatch.setattr(track_b, "run_hidden_tests", verify)
    started = clock.now
    result = track_b.run_one(task, "solo", 1, "run-1", _probe(tmp_path), tmp_path / "out", tmp_path / "temp", 60)
    assert result["elapsed_seconds"] == round(sweeps[0] - started, 1)
    assert result["elapsed_seconds"] - result["session_seconds"] >= 100
    # The caveat and the README state that same span.
    [caveat] = [item for item in track_b.RUN_CAVEATS if item.startswith("elapsed_seconds ")]
    readme = " ".join((track_b.BENCH / "runner" / "README.md").read_text(encoding="utf-8").split())
    for text in (caveat, readme):
        assert "until the session is closed and its processes swept, before verification" in text


@pytest.mark.parametrize("kind", ["directory", "symlink"])
def test_a_preexisting_quarantine_entry_is_scanned_and_never_used_as_the_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    monkeypatch.setattr(track_b, "SCAN_FILE_CAP", 1000)
    temp_root, live, run_dir = _scan_tree(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    if kind == "directory":
        (run_dir / "quarantine" / "run").mkdir(parents=True)
        (run_dir / "quarantine" / "run" / "planted.txt").write_text(f"{track_b.REPO}/x {TOKEN}\n", encoding="utf-8")
    else:
        (run_dir / "quarantine").symlink_to(elsewhere, target_is_directory=True)
    (run_dir / "big.bin").write_bytes(b"x" * 1001)
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    big = next(item for item in scan["quarantined"] if item["path"] == "run/big.bin")
    # Not moved into a store this scan did not create: deleted, with its size.
    assert "kept" not in big and big["size"] == 1001 and "no safe quarantine store" in big["reason"]
    assert not (run_dir / "big.bin").exists() and list(elsewhere.iterdir()) == []
    if kind == "directory":
        # The pre-existing entry is scanned like any other: its reference counts, its token goes.
        assert scan["repo_refs"] == ["run/quarantine/run/planted.txt"]
        assert TOKEN not in (run_dir / "quarantine" / "run" / "planted.txt").read_text(encoding="utf-8")
    assert scan["clean"] is False


def test_overlong_tokens_at_the_default_chunk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _repo, run_dir, temp_root, live = _own_run_tree(tmp_path, monkeypatch)
    (run_dir / "verifier-tmp").mkdir()
    finished = run_dir / "verifier-tmp" / "finished.txt"
    # A finished 70 KiB token naming bench/tasks inside one chunk is judged in full.
    finished.write_text(f"x {track_b.TASKS}/" + "a" * (70 * 1024) + " y\n", encoding="utf-8")
    unfinished = run_dir / "verifier-tmp" / "unfinished.txt"
    # A token begun 70 KiB before the first SCAN_CHUNK boundary is still open there: not judged.
    head = track_b.SCAN_CHUNK - 70 * 1024
    unfinished.write_bytes(b"p" * (head - 1) + b" /" + b"b" * (80 * 1024) + b" end\n")
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    assert scan["bench_tasks_refs"] == ["sample-1/verifier-tmp/finished.txt"]
    assert scan["overlong_tokens"] == ["sample-1/verifier-tmp/unfinished.txt"]


def test_a_quarantined_file_is_kept_only_redacted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(track_b, "SCAN_FILE_CAP", 100)
    temp_root, live, run_dir = _scan_tree(tmp_path)
    (run_dir / "pty.log").write_text("ok\n", encoding="utf-8")
    (run_dir / "workspace").mkdir()
    leak = run_dir / "workspace" / "leak.txt"
    # Over the cap, the token straddling a 16-byte read and written raw and JSON-escaped.
    monkeypatch.setattr(track_b, "SCAN_CHUNK", 16)
    leak.write_text("x" * 9 + TOKEN + " " + json.dumps(QUOTED_TOKEN) + "y" * 120, encoding="utf-8")
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN, QUOTED_TOKEN], harness_root=run_dir)
    [entry] = scan["quarantined"]
    assert entry == {
        "path": "run/workspace/leak.txt", "reason": "over_scan_cap", "kept": "quarantine/run/workspace/leak.txt",
        "redacted": True, "masked": 2,
    }
    kept = run_dir / "quarantine" / "run" / "workspace" / "leak.txt"
    text = kept.read_text(encoding="utf-8")
    assert TOKEN not in text and json.dumps(QUOTED_TOKEN)[1:-1] not in text and len(text) == 9 + len(TOKEN) + 1 + len(json.dumps(QUOTED_TOKEN)) + 120
    assert stat.S_IMODE((run_dir / "quarantine").stat().st_mode) == 0o700
    assert scan["clean"] is False
    # The token survives nowhere under the run directory.
    kept_files = [p for p in run_dir.rglob("*") if p.is_file() and not p.is_symlink()]
    assert kept_files and not any(TOKEN.encode() in p.read_bytes() for p in kept_files)


def test_mask_counts_each_occurrence_once_across_a_long_carry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A long secret makes the carry longer than a short one, so the short one is seen again in
    # the next window; it is masked and counted once.
    monkeypatch.setattr(track_b, "SCAN_CHUNK", 16)
    target = tmp_path / "f.txt"
    target.write_bytes(b"....SHORT" + b"." * 100)
    assert track_b._mask_secrets(target, [b"SHORT", b"L" * 40]) == 1
    assert target.read_bytes() == b"....*****" + b"." * 100


def test_a_quarantine_file_that_cannot_be_redacted_is_deleted_with_its_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(track_b, "SCAN_FILE_CAP", 10)
    temp_root, live, run_dir = _scan_tree(tmp_path)
    (run_dir / "pty.log").write_text("ok\n", encoding="utf-8")
    locked = run_dir / "locked.bin"
    locked.write_text(f"{TOKEN} " + "z" * 40, encoding="utf-8")
    locked.chmod(0o444)  # readable for the cap check, not writable for the in-place mask
    if os.access(locked, os.W_OK):
        pytest.skip("running as a user that can write a 0444 file")
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    [entry] = scan["quarantined"]
    assert entry["path"] == "run/locked.bin" and entry["size"] == len(TOKEN) + 41
    assert entry["reason"].startswith("over_scan_cap; redaction failed, deleted:")
    assert "kept" not in entry and not locked.exists() and not (run_dir / "quarantine").exists()


def test_a_sparse_quarantined_file_is_masked_without_reading_its_holes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    temp_root, live, run_dir = _scan_tree(tmp_path)
    sparse = run_dir / "sparse.bin"
    with open(sparse, "wb") as fh:
        fh.write(TOKEN.encode())
        fh.truncate(1 << 40)  # 1 TiB claimed: data only at the start
    reads: list[int] = []
    real = os.pread
    monkeypatch.setattr(track_b.os, "pread", lambda fd, n, off: reads.append(n) or real(fd, n, off))
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    [entry] = scan["quarantined"]
    assert entry["kept"] == "quarantine/run/sparse.bin" and entry["masked"] == 1
    assert sum(reads) < (16 << 20)  # the data segment only, never the hole
    with open(run_dir / "quarantine" / "run" / "sparse.bin", "rb") as fh:
        assert fh.read(len(TOKEN)) == b"*" * len(TOKEN)


def test_a_secret_longer_than_the_overlap_is_redacted_across_a_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(track_b, "SCAN_CHUNK", 1024)
    temp_root, live, run_dir = _scan_tree(tmp_path)
    secret = "S" + "k" * (track_b.SCAN_OVERLAP + 1000)  # longer than SCAN_OVERLAP
    log = run_dir / "pty.log"
    log.write_text("p" * 500 + secret + " tail\n", encoding="utf-8")  # straddles window edges
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [secret], harness_root=run_dir)
    assert scan["redacted"] == ["run/pty.log"]
    assert secret not in log.read_text(encoding="utf-8")


def test_reference_check_off_alone_keeps_the_row_from_being_clean(tmp_path: Path) -> None:
    spaced = tmp_path / "my runs"
    live = spaced / "pb-own"
    live.mkdir(parents=True)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "pty.log").write_text("nothing to see\n", encoding="utf-8")  # otherwise clean
    scan = track_b.isolation_scan([run_dir, live], live, spaced, [TOKEN], harness_root=run_dir)
    assert scan["reference_check"].startswith("off:")
    assert scan["redacted"] == [] and scan["quarantined"] == [] and scan["files"] == 1
    assert scan["clean"] is False


def test_a_quarantine_component_swapped_for_a_link_is_never_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(track_b, "SCAN_FILE_CAP", 10)
    temp_root, live, run_dir = _scan_tree(tmp_path)
    (run_dir / "w").mkdir()
    for name in ("one.bin", "two.bin"):
        (run_dir / "w" / name).write_bytes(b"x" * 50)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    real_mask = track_b._mask_secrets
    calls: list[Path] = []

    def mask_then_swap(path: Path, values: list[bytes], root: object = None) -> int:
        calls.append(path)
        if len(calls) == 2:
            # Between two keeps, a component of the store is replaced by a link out of it.
            component = run_dir / "quarantine" / "run" / "w"
            shutil.rmtree(component)
            component.symlink_to(elsewhere, target_is_directory=True)
        return real_mask(path, values, root=root)  # type: ignore[arg-type]

    monkeypatch.setattr(track_b, "_mask_secrets", mask_then_swap)
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    second = next(item for item in scan["quarantined"] if item["path"] == f"run/w/{calls[1].name}")
    assert "kept" not in second and "no safe quarantine store" in second["reason"]
    assert list(elsewhere.iterdir()) == []


def test_a_component_swapped_after_the_check_cannot_redirect_the_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(track_b, "SCAN_FILE_CAP", 10)
    temp_root, live, run_dir = _scan_tree(tmp_path)
    (run_dir / "w").mkdir()
    (run_dir / "w" / "one.bin").write_bytes(b"x" * 50)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    def swap(harness_root: Path, label: str) -> None:
        # After the store directory fd is open and checked, the component is replaced by a link.
        component = harness_root / "quarantine" / "run" / "w"
        shutil.rmtree(component)
        component.symlink_to(elsewhere, target_is_directory=True)

    monkeypatch.setattr(track_b, "_after_store_opened", swap)
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    [entry] = scan["quarantined"]
    # The move went through the checked fd, so it cannot land behind the link: refused, deleted.
    assert "kept" not in entry and "no safe quarantine store" in entry["reason"]
    assert list(elsewhere.iterdir()) == [] and not (run_dir / "w" / "one.bin").exists()


def test_redact_tree_fails_closed_on_what_it_cannot_redact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    locked = run_dir / "locked.txt"
    locked.write_text(f"x {TOKEN}\n", encoding="utf-8")
    locked.chmod(0)
    (run_dir / "named").symlink_to(f"/tmp/{TOKEN}")
    stuck = run_dir / "stuck.txt"
    stuck.write_text(f"y {TOKEN}\n", encoding="utf-8")
    masked_only = run_dir / "masked.txt"
    masked_only.write_text(f"z {TOKEN}\n", encoding="utf-8")
    real_mask = track_b._mask_secrets

    def no_rewrite(path: Path, values: list[bytes], limit: int = 0, root: object = None) -> None:
        raise OSError(28, "No space left on device")

    def mask_or_fail(path: Path, values: list[bytes], root: object = None) -> int:
        if path.name == "stuck.txt":
            raise OSError(5, "Input/output error")
        return real_mask(path, values, root=root)

    monkeypatch.setattr(track_b, "_redact_file", no_rewrite)
    monkeypatch.setattr(track_b, "_mask_secrets", mask_or_fail)
    if os.access(locked, os.R_OK):
        locked.chmod(0o600)
        pytest.skip("running as a user that can read a mode-000 file")
    done, failed = track_b.redact_tree([run_dir], [TOKEN])
    # Rewrite failed, in-place masking succeeded: kept, redacted.
    assert done == ["run/masked.txt"] and TOKEN not in masked_only.read_text(encoding="utf-8")
    # Everything that could not be redacted is deleted and recorded, never left in place.
    assert {item["path"]: item["action"] for item in failed} == {
        "run/locked.txt": "deleted", "run/named": "deleted", "run/stuck.txt": "deleted",
    }
    assert not locked.exists() and not stuck.exists() and not (run_dir / "named").is_symlink()


def test_a_link_that_vanishes_mid_fingerprint_is_recorded_not_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = tmp_path / "venv"
    tree.mkdir()
    (tree / "python").symlink_to("/usr/bin/python3")
    before = track_b.tree_fingerprint(tree)

    def vanished(path: object) -> str:
        raise FileNotFoundError(2, "No such file or directory", str(path))

    monkeypatch.setattr(track_b.os, "readlink", vanished)
    after = track_b.tree_fingerprint(tree)
    assert isinstance(after, str) and after != before


def test_redact_tree_fails_closed_on_a_directory_it_cannot_list(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    hidden = run_dir / "workspace" / "hidden"
    hidden.mkdir(parents=True)
    (hidden / "env.txt").write_text(f"ANTHROPIC_AUTH_TOKEN={TOKEN}\n", encoding="utf-8")
    hidden.chmod(0)
    if os.access(hidden, os.R_OK):
        hidden.chmod(0o700)
        pytest.skip("running as a user that can list a mode-000 directory")
    _done, failed = track_b.redact_tree([run_dir], [TOKEN])
    # Never skipped in silence: removed, as an unredactable file is deleted, and recorded.
    assert failed == [{"path": "run/workspace/hidden", "reason": "unlistable directory", "size": None, "action": "deleted"}]
    assert not hidden.exists()


def test_a_token_file_in_a_read_only_directory_is_masked_in_place(tmp_path: Path) -> None:
    temp_root, live, run_dir = _scan_tree(tmp_path)
    ro = run_dir / "workspace" / "ro"
    ro.mkdir(parents=True)
    leak = ro / "env.txt"
    leak.write_text(f"ANTHROPIC_AUTH_TOKEN={TOKEN}\n", encoding="utf-8")
    ro.chmod(0o555)  # no sibling temp file can be made, and the file cannot be unlinked
    try:
        if os.access(ro, os.W_OK):
            pytest.skip("running as a user that can write a 0555 directory")
        scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
        text = leak.read_text(encoding="utf-8")
    finally:
        ro.chmod(0o755)
    assert TOKEN not in text and text == "ANTHROPIC_AUTH_TOKEN=" + "*" * len(TOKEN) + "\n"
    assert scan["redacted"] == ["run/workspace/ro/env.txt"]


def test_a_directory_swapped_for_a_link_mid_rewrite_does_not_redirect_the_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "run" / "w"
    work.mkdir(parents=True)
    (work / "env.txt").write_text(f"x {TOKEN}\n", encoding="utf-8")
    operator = tmp_path / "operator"
    operator.mkdir()
    real = track_b.verdict.open_regular

    def open_then_swap(path: Path, *args: object, **kwargs: object) -> int:
        fd = real(path, *args, **kwargs)  # type: ignore[arg-type]
        if not (tmp_path / "w-moved").exists():
            # A straggler swaps the directory for a link to an operator directory.
            work.rename(tmp_path / "w-moved")
            work.symlink_to(operator, target_is_directory=True)
        return fd

    monkeypatch.setattr(track_b.verdict, "open_regular", open_then_swap)
    track_b._redact_file(work / "env.txt", track_b._secret_forms([TOKEN]))
    assert list(operator.iterdir()) == []
    assert (tmp_path / "w-moved" / "env.txt").read_text(encoding="utf-8") == "x [REDACTED]\n"


def test_a_fallback_delete_through_a_swapped_directory_spares_the_operator_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = tmp_path / "run"
    work = run_dir / "w"
    work.mkdir(parents=True)
    (work / "env.txt").write_text(f"x {TOKEN}\n", encoding="utf-8")
    operator = tmp_path / "operator"
    operator.mkdir()
    (operator / "env.txt").write_text("operator data\n", encoding="utf-8")

    def cannot_redact(path: Path, *args: object, **kwargs: object) -> None:
        raise OSError(30, "Read-only file system")

    def swap_then_fail(path: Path, values: object, root: object = None) -> int:
        work.rename(tmp_path / "w-moved")
        work.symlink_to(operator, target_is_directory=True)
        raise OSError(30, "Read-only file system")

    monkeypatch.setattr(track_b, "_redact_file", cannot_redact)
    monkeypatch.setattr(track_b, "_mask_secrets", swap_then_fail)
    _done, failed = track_b.redact_tree([run_dir], [TOKEN])
    assert [item["path"] for item in failed] == ["run/w/env.txt"]
    assert (operator / "env.txt").read_text(encoding="utf-8") == "operator data\n"


def test_a_secret_the_terminal_split_is_redacted_from_pty_log(tmp_path: Path) -> None:
    log = tmp_path / "pty.log"
    half = len(TOKEN) // 2
    # Wrapped at the terminal edge and recoloured mid-way: no contiguous copy for the raw scan.
    log.write_bytes(b"key: " + TOKEN[:half].encode() + b"\x1b[31m\r\n" + TOKEN[half:].encode() + b"\x1b]0;t\x07 end\n")
    assert TOKEN.encode() not in log.read_bytes()
    assert track_b.redact_split_secrets(log, [TOKEN]) is True
    text = log.read_bytes()
    # Only the secret's own bytes are masked: the wrap and the escape sequences stay.
    assert TOKEN[half:].encode() not in text and TOKEN[:half].encode() not in text
    assert text == b"key: " + b"*" * half + b"\x1b[31m\r\n" + b"*" * (len(TOKEN) - half) + b"\x1b]0;t\x07 end\n"
    clean = tmp_path / "clean.log"
    clean.write_bytes(b"\x1b[31mnothing here\r\n")
    assert track_b.redact_split_secrets(clean, [TOKEN]) is False
    assert clean.read_bytes() == b"\x1b[31mnothing here\r\n"


@pytest.mark.parametrize(
    "joint",
    [b"\r\n     ", b" \xe2\x94\x82\r\n\xe2\x94\x82 ", b"|\n| "],
    ids=["continuation-indent", "box-border", "ascii-border"],
)
def test_a_secret_split_by_wrap_padding_is_redacted_from_pty_log(tmp_path: Path, joint: bytes) -> None:
    log = tmp_path / "pty.log"
    half = len(TOKEN) // 2
    log.write_bytes(b"key: " + TOKEN[:half].encode() + joint + TOKEN[half:].encode() + b" end\n")
    assert track_b.redact_split_secrets(log, [TOKEN]) is True
    text = log.read_bytes()
    assert TOKEN[:half].encode() not in text and TOKEN[half:].encode() not in text
    assert joint in text  # only the secret's bytes are masked; the padding stays where it was


def test_the_terminal_noise_pattern_stays_linear_on_long_space_runs() -> None:
    # Padding around a line break is matched only from the start of its run, so a long run of
    # spaces with no line break is scanned once; a pattern that retried from every position
    # took minutes on this input. Run in a child so a regression times out instead of hanging.
    probe = (
        "import sys\n"
        f"sys.path.insert(0, {str(track_b.BENCH)!r})\n"
        "from runner import track_b\n"
        "data = b' ' * 400_000 + b'x' + b'ab  \\r\\n  cd' * 1000\n"
        "print(sum(1 for _ in track_b._TERMINAL_NOISE.finditer(data)))\n"
    )
    result = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "1000"


def test_the_split_secret_rewrite_goes_through_the_directory_fd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run = tmp_path / "run"
    run.mkdir()
    half = len(TOKEN) // 2
    (run / "pty.log").write_bytes(TOKEN[:half].encode() + b"\r\n" + TOKEN[half:].encode())
    operator = tmp_path / "operator"
    operator.mkdir()
    real = track_b.verdict.open_regular

    def open_then_swap(path: Path, *args: object, **kwargs: object) -> int:
        fd = real(path, *args, **kwargs)  # type: ignore[arg-type]
        if not (tmp_path / "run-moved").exists():
            run.rename(tmp_path / "run-moved")
            run.symlink_to(operator, target_is_directory=True)
        return fd

    monkeypatch.setattr(track_b.verdict, "open_regular", open_then_swap)
    assert track_b.redact_split_secrets(run / "pty.log", [TOKEN]) is True
    assert list(operator.iterdir()) == []
    moved = (tmp_path / "run-moved" / "pty.log").read_bytes()
    assert TOKEN[:half].encode() not in moved and TOKEN[half:].encode() not in moved and b"*" * half in moved


def test_a_split_secret_rewrite_that_fails_leaves_no_secret_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = tmp_path / "run"
    run.mkdir()
    half = len(TOKEN) // 2
    log = run / "pty.log"
    log.write_bytes(TOKEN[:half].encode() + b"\r\n" + TOKEN[half:].encode())

    def cannot_replace(*args: object, **kwargs: object) -> None:
        raise OSError(30, "Read-only file system")

    monkeypatch.setattr(track_b.os, "replace", cannot_replace)
    with pytest.raises(OSError):
        track_b.redact_split_secrets(log, [TOKEN])
    assert list(run.iterdir()) == []  # neither pty.log with the split secret nor the temp file


def test_remove_tree_walks_from_the_root_and_never_follows_a_swapped_component(tmp_path: Path) -> None:
    run = tmp_path / "run"
    (run / "a" / "b" / ".ssh").mkdir(parents=True)
    operator = tmp_path / "operator"
    (operator / "b" / ".ssh").mkdir(parents=True)
    (operator / "b" / ".ssh" / "id").write_text("key\n", encoding="utf-8")
    # After the walk, a component two levels up is swapped for a link to the operator's
    # directory, so the target's own parent is a real directory reached through the link.
    (run / "a").rename(tmp_path / "a-moved")
    (run / "a").symlink_to(operator, target_is_directory=True)
    with pytest.raises(OSError):
        track_b._remove_tree(run / "a" / "b" / ".ssh", root=run)
    assert (operator / "b" / ".ssh" / "id").read_text(encoding="utf-8") == "key\n"


def test_quarantine_removes_an_unlistable_directory_only_through_the_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    temp_root, live, run_dir = _scan_tree(tmp_path)
    sealed = run_dir / "workspace" / "a" / "b" / ".ssh"
    sealed.mkdir(parents=True)
    operator = tmp_path / "operator"
    (operator / "b" / ".ssh").mkdir(parents=True)
    (operator / "b" / ".ssh" / "id").write_text("key\n", encoding="utf-8")
    sealed.chmod(0)
    real = track_b._remove_tree

    def swap_then_remove(path: Path, *args: object, **kwargs: object) -> None:
        if path.name == ".ssh" and not (tmp_path / "a-moved").exists():
            os.chmod(path, 0o700)
            (run_dir / "workspace" / "a").rename(tmp_path / "a-moved")
            (run_dir / "workspace" / "a").symlink_to(operator, target_is_directory=True)
        real(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(track_b, "_remove_tree", swap_then_remove)
    try:
        if os.access(sealed, os.R_OK):
            pytest.skip("running as a user that can list a mode-000 directory")
        scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    finally:
        moved = tmp_path / "a-moved" / "b" / ".ssh"
        if moved.exists():
            moved.chmod(0o700)
    assert (operator / "b" / ".ssh" / "id").read_text(encoding="utf-8") == "key\n"
    assert any(item["path"] == "run/workspace/a/b/.ssh" for item in scan["quarantined"])


def test_make_dir_writable_changes_the_directory_it_checked_not_a_swapped_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir(mode=0o500)
    operator = tmp_path / "operator"
    operator.mkdir(mode=0o500)
    real_lstat, real_open = os.lstat, os.open

    def swap() -> None:
        if not (tmp_path / "ws-moved").exists():
            workspace.rename(tmp_path / "ws-moved")
            workspace.symlink_to(operator, target_is_directory=True)

    def lstat_then_swap(path: object, *args: object, **kwargs: object) -> os.stat_result:
        info = real_lstat(path, *args, **kwargs)  # type: ignore[arg-type]
        if str(path) == str(workspace):
            swap()
        return info

    def open_then_swap(path: object, *args: object, **kwargs: object) -> int:
        fd = real_open(path, *args, **kwargs)  # type: ignore[arg-type]
        if str(path) == str(workspace):
            swap()
        return fd

    monkeypatch.setattr(track_b.os, "lstat", lstat_then_swap)
    monkeypatch.setattr(track_b.os, "open", open_then_swap)
    try:
        assert track_b._make_dir_writable(workspace) is True
        assert stat.S_IMODE(operator.stat().st_mode) == 0o500  # the operator's directory is untouched
        assert stat.S_IMODE((tmp_path / "ws-moved").stat().st_mode) & 0o700 == 0o700
    finally:
        operator.chmod(0o700)


@pytest.mark.parametrize("pass_", ["scan", "fallback"])
def test_a_rewrite_through_a_swapped_grandparent_never_reaches_the_operator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pass_: str
) -> None:
    temp_root, live, run_dir = _scan_tree(tmp_path)
    (run_dir / "workspace" / "a" / "b").mkdir(parents=True)
    (run_dir / "workspace" / "a" / "b" / "env.txt").write_text(f"x {TOKEN}\n", encoding="utf-8")
    operator = tmp_path / "operator"
    (operator / "b").mkdir(parents=True)
    # The operator's file holds the token too, so a rewrite that reached it would change it.
    (operator / "b" / "env.txt").write_text(f"operator {TOKEN}\n", encoding="utf-8")
    real = track_b._redact_file

    def swap_then_redact(path: Path, *args: object, **kwargs: object) -> None:
        if path.name == "env.txt" and not (tmp_path / "a-moved").exists():
            (run_dir / "workspace" / "a").rename(tmp_path / "a-moved")
            (run_dir / "workspace" / "a").symlink_to(operator, target_is_directory=True)
        real(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(track_b, "_redact_file", swap_then_redact)
    if pass_ == "scan":
        track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    else:
        track_b.redact_tree([run_dir, live], [TOKEN])
    assert (operator / "b" / "env.txt").read_text(encoding="utf-8") == f"operator {TOKEN}\n"


def test_a_failing_link_does_not_abort_the_fallback_redaction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "bad").symlink_to("/nowhere")
    for name in ("a.txt", "z.txt"):
        (run_dir / name).write_text(f"x {TOKEN}\n", encoding="utf-8")
    real = os.readlink

    def readlink(path: object, *args: object, **kwargs: object) -> str:
        if str(path).endswith("/bad"):
            raise OSError(5, "Input/output error")
        return real(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(track_b.os, "readlink", readlink)
    done, failed = track_b.redact_tree([run_dir], [TOKEN])
    assert sorted(done) == ["run/a.txt", "run/z.txt"]
    assert [item["path"] for item in failed] == ["run/bad"] and failed[0]["reason"].startswith("redaction error: OSError")


def test_a_store_component_renamed_away_is_not_recorded_as_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(track_b, "SCAN_FILE_CAP", 10)
    temp_root, live, run_dir = _scan_tree(tmp_path)
    (run_dir / "w").mkdir()
    (run_dir / "w" / "one.bin").write_bytes(b"x" * 50)

    def rename_and_link(harness_root: Path, label: str) -> None:
        # The opened component is renamed away and a link to it left at its old name: a move by
        # fd still succeeds, but the recorded path would resolve only through the link.
        component = harness_root / "quarantine" / "run" / "w"
        os.rename(component, component.with_name("w-moved"))
        component.symlink_to(component.with_name("w-moved"), target_is_directory=True)

    monkeypatch.setattr(track_b, "_after_store_opened", rename_and_link)
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    [entry] = scan["quarantined"]
    assert "kept" not in entry and "no safe quarantine store" in entry["reason"]
    assert list((run_dir / "quarantine" / "run" / "w-moved").iterdir()) == []


def test_a_store_component_owned_by_another_uid_keeps_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(track_b, "SCAN_FILE_CAP", 10)
    temp_root, live, run_dir = _scan_tree(tmp_path)
    (run_dir / "one.bin").write_bytes(b"x" * 50)
    real_uid = os.getuid()
    monkeypatch.setattr(track_b.os, "getuid", lambda: real_uid + 1)
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    [entry] = scan["quarantined"]
    assert "kept" not in entry and "not this uid's real directory" in entry["reason"]
    assert not (run_dir / "one.bin").exists()


def test_an_overlong_unfinished_token_is_not_judged_at_the_default_chunk(tmp_path: Path) -> None:
    temp_root, live, run_dir = _scan_tree(tmp_path)
    big = run_dir / "big.txt"
    big.write_bytes(os.fsencode(str(track_b.REPO)) + b"/" + b"a" * (3 * 1024 * 1024))
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    assert scan["repo_refs"] == []
    assert scan["overlong_tokens"] == ["run/big.txt"] and scan["clean"] is False


def test_git_run_from_the_verifier_scratch_cannot_find_the_repository(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, env=track_b.git_env())
    run_dir = tmp_path / "bench" / ".runs" / "r" / "t" / "solo" / "sample-1"
    run_dir.mkdir(parents=True)
    env = track_b._verifier_env(run_dir)
    assert "GIT_DIR" not in env and "GIT_WORK_TREE" not in env
    for cwd in (env["TMPDIR"], env["HOME"]):
        proc = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd, capture_output=True, text=True, env=env)
        assert proc.returncode != 0, proc.stdout
    del env["GIT_CEILING_DIRECTORIES"]
    control = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=env["TMPDIR"], capture_output=True, text=True, env=env)
    assert Path(control.stdout.strip()) == tmp_path.resolve()


QUOTED_TOKEN = 'sk-q"uo\\te-0123456789'


def test_a_token_with_a_quote_or_backslash_is_redacted_from_jsonl_and_the_row(tmp_path: Path) -> None:
    temp_root, live, run_dir = _scan_tree(tmp_path)
    transcript = run_dir / "t.jsonl"
    transcript.write_text(json.dumps({"text": f"env: {QUOTED_TOKEN}"}) + "\n", encoding="utf-8")
    assert QUOTED_TOKEN not in transcript.read_text(encoding="utf-8")  # stored escaped
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [QUOTED_TOKEN], harness_root=run_dir)
    assert scan["redacted"] == ["run/t.jsonl"]
    assert json.loads(transcript.read_text(encoding="utf-8")) == {"text": "env: [REDACTED]"}
    row = {"hidden": {"output_tail": f"leak {QUOTED_TOKEN}"}, "n": 1}
    assert track_b.redact_row(row, QUOTED_TOKEN) is True
    assert row == {"hidden": {"output_tail": "leak [REDACTED]"}, "n": 1}
    assert QUOTED_TOKEN not in json.dumps(row) and json.dumps(QUOTED_TOKEN)[1:-1] not in json.dumps(row)


def test_isolation_scan_is_clean_only_when_it_read_something(tmp_path: Path) -> None:
    live = tmp_path / "temp" / "pb-own"
    live.mkdir(parents=True)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    assert track_b.isolation_scan([run_dir, live], live, tmp_path / "temp", [TOKEN], harness_root=run_dir)["clean"] is False
    (run_dir / "pty.log").write_text(f"ls {live}/workspace\n", encoding="utf-8")
    assert track_b.isolation_scan([run_dir, live], live, tmp_path / "temp", [TOKEN], harness_root=run_dir)["clean"] is True


def test_archive_moves_the_work_and_skips_special_files_on_a_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = tmp_path / "pb-job"
    (live / "workspace" / ".git").mkdir(parents=True)
    (live / "workspace" / "file.txt").write_text("x\n", encoding="utf-8")
    os.mkfifo(live / "workspace" / "pipe")
    (live / "workspace" / "zero").symlink_to("/dev/zero")
    (live / "config").mkdir()
    run_dir = tmp_path / "run"
    run_dir.mkdir()

    def cross_device(source: object, target: object) -> None:
        raise OSError(18, "Invalid cross-device link")

    monkeypatch.setattr(track_b.os, "rename", cross_device)
    record = track_b.archive_live(live, run_dir)
    assert record["error"] is None
    assert record["skipped_special"] == 1
    assert (run_dir / "workspace" / "file.txt").is_file()
    assert (run_dir / "workspace" / "zero").is_symlink()
    assert not (live / "workspace").exists()


# --- run_one wiring --------------------------------------------------------------------


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class _Timeout(Exception):
    pass


class _Eof(Exception):
    pass


class _Child:
    """Writes the sentinel at once and leaves the token in the PTY log, like a subject that
    printed its environment."""

    def __init__(self, clock: _Clock) -> None:
        self.clock = clock
        self.logfile = None
        self.pid = None
        self.exitstatus = 0
        self.signalstatus = None
        self.sentinel: Path | None = None
        self.sent: list[str] = []
        self.edit_plugin = False
        self.leak_token = True
        self.plant: str | None = None
        self.lock_plant_dir = False
        self.lock_mode = 0

    def expect(self, patterns: list[object], timeout: float | None = None) -> int:
        return len(patterns) - 1

    def send(self, text: str) -> None:
        self.sent.append(text)
        if text.startswith("\x1b[200~") and self.sentinel is not None:
            self.sentinel.write_text("DONE\n", encoding="utf-8")
            if self.logfile is not None and self.leak_token:
                self.logfile.write(f"ANTHROPIC_AUTH_TOKEN={TOKEN}\n")
            if self.plant is not None:
                # A memory file written during the session, relative to the job directory.
                target = self.sentinel.parent / self.plant
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("planted memory\n", encoding="utf-8")
                if self.lock_plant_dir:
                    target.parent.chmod(self.lock_mode)
            if self.edit_plugin:
                # A PACT subject editing its own (writable) plugin copy.
                (self.sentinel.parent / "plugin" / "plugin.txt").write_text("edited by the subject\n", encoding="utf-8")

    def sendline(self, text: str) -> None:
        self.sent.append(text)

    def sendcontrol(self, key: str) -> None:
        self.sent.append(key)

    def isalive(self) -> bool:
        return False

    def read_nonblocking(self, size: int = 65536, timeout: float = 0.5) -> str:
        self.clock.now += 1.0
        raise _Eof()

    def close(self, force: bool = False) -> None:
        pass

    def wait(self) -> None:
        pass


@pytest.mark.parametrize(
    ("edit_plugin", "quiet", "plant"),
    [
        (False, False, None),
        (True, False, None),
        (False, True, None),
        (False, True, "../CLAUDE.md"),
        (False, True, "config/CLAUDE.md"),
        (False, True, "workspace/CLAUDE.md"),
        (False, True, "flag:plugin"),
        (False, True, "flag:venv"),
        (False, True, "flag:archive"),
        (False, True, "unreadable-rules"),
        (False, True, "readonly-home-dir"),
        (False, True, "cleanup-fails"),
        (False, True, "swept-before"),
        (False, True, "swept-after"),
        (False, True, "replaced-hidden"),
        (False, True, "made-writable"),
        (False, True, "unverifiable"),
        (False, True, "left-behind"),
        (False, False, "rotated-token"),
        (False, True, "no-secret"),
        (False, True, "split-secret"),
        (False, True, "no-workspace"),
        (False, True, "git-timeout"),
        (False, True, "git-error"),
        (False, True, "pty-link"),
    ],
    ids=[
        "plugin-untouched",
        "plugin-edited",
        "do-nothing-real-probe",
        "memory-in-job-dir-parent",
        "memory-in-config",
        "memory-in-workspace",
        "plugin-copy-changed-dirties",
        "verifier-python-changed-dirties",
        "archive-error-dirties",
        "unreadable-rules-fails-closed",
        "readonly-dir-is-removed",
        "cleanup-failure-dirties",
        "swept-before-dirties",
        "swept-after-dirties",
        "replaced-hidden-tests-dirties",
        "made-writable-workspace-dirties",
        "unverifiable-workspace-dirties",
        "process-left-behind-dirties",
        "token-file-changed-after-setup",
        "no-secret-dirties",
        "split-secret-dirties",
        "unarchived-workspace-dirties",
        "git-read-timeout-dirties",
        "git-read-error-is-recorded-and-dirties",
        "planted-pty-log-link-is-never-written",
    ],
)
def test_run_one_keeps_the_subject_out_of_the_repository_and_archives_after_verifying(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, edit_plugin: bool, quiet: bool, plant: str | None
) -> None:
    # Its own registry, holding one other job still in its window (another test's leftovers
    # must not read as overlaps): this job's window opens inside it, so it is the one overlap.
    monkeypatch.setattr(track_b, "_VENV_WINDOWS", {"other-job": set()})
    task_dir = tmp_path / "task"
    (task_dir / "fixture").mkdir(parents=True)
    (task_dir / "fixture" / "file.txt").write_text("x\n", encoding="utf-8")
    (task_dir / "hidden_tests").mkdir()
    (task_dir / "prompt.md").write_text("Do the thing.\n", encoding="utf-8")
    task = track_b.Task(
        id="probe",
        directory=task_dir,
        fixture=task_dir / "fixture",
        hidden_tests=task_dir / "hidden_tests",
        prompt=task_dir / "prompt.md",
        timeout_seconds=60,
        hidden_test_count=1,
    )
    clock = _Clock()
    child = _Child(clock)
    child.edit_plugin = edit_plugin
    child.leak_token = not quiet
    # Only a memory-file arm plants a file (a path under the job directory); a flag arm plants
    # nothing, so no stray file sits beside the clause it tests.
    child.plant = plant if plant is not None and "/" in plant else None
    if plant == "flag:plugin":
        child.edit_plugin = True
    if plant == "flag:venv":
        venv = tmp_path / "bench-venv"
        (venv / "bin").mkdir(parents=True)
        monkeypatch.setattr(track_b, "BENCH_PYTHON", venv / "bin" / "python")
        child.plant = str(venv / "lib" / "planted.pth")  # absolute: joined paths keep it
    if plant == "flag:archive":
        monkeypatch.setattr(
            track_b, "archive_live", lambda live, run_dir: {"workspace": None, "skipped_special": 0, "error": "OSError: boom"}
        )
    if plant == "unreadable-rules":
        child.plant = "home/.claude/rules/rule.md"
        child.lock_plant_dir = True
    if plant == "readonly-home-dir":
        child.plant = "home/ro/f.txt"
        child.lock_plant_dir, child.lock_mode = True, 0o555
    if plant == "cleanup-fails":

        def refuse(path: Path) -> None:
            raise PermissionError(13, "Permission denied", str(path))

        monkeypatch.setattr(track_b, "_remove_tree", refuse)
    seen: dict[str, object] = {}

    def spawn(*args: object, **kwargs: object) -> _Child:
        env = kwargs["env"]
        seen["env"], seen["cwd"] = env, kwargs["cwd"]
        seen["args"] = args
        child.sentinel = Path(env["HOME"]).parent / "DONE"  # type: ignore[index]
        return child

    module = types.ModuleType("pexpect")
    module.spawn = spawn  # type: ignore[attr-defined]
    module.TIMEOUT = _Timeout  # type: ignore[attr-defined]
    module.EOF = _Eof  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pexpect", module)
    monkeypatch.setattr(track_b, "time", clock)
    order: list[str] = []
    sweep_roots: list[list[Path]] = []
    # Each sweep finds nothing unless an arm plants a straggler for it (index 0: before, 1: after).
    stragglers = {0: [4242]} if plant == "swept-before" else {1: [4242]} if plant == "swept-after" else {}
    monkeypatch.setattr(
        track_b,
        "sweep_run_processes",
        lambda marker, roots: order.append("sweep") or sweep_roots.append(roots) or stragglers.get(len(sweep_roots) - 1, []),
    )
    # The host's own process churn is not this run's; an arm plants an orphan the sweeps missed.
    left = [{"pid": 4343, "comm": "sleep"}] if plant == "left-behind" else []
    monkeypatch.setattr(track_b, "processes_left_behind", lambda before: list(left))
    if plant == "rotated-token":
        # The token file now names another secret: redaction must still use the one handed out.
        monkeypatch.setattr(track_b, "provider_token", lambda probe: "sk-rotated-after-setup-0000")
    if plant == "split-secret":
        monkeypatch.setattr(track_b, "redact_split_secrets", lambda path, secrets: path.name == "pty.log")
    if plant == "no-workspace":
        real_archive = track_b.archive_live
        monkeypatch.setattr(
            track_b, "archive_live", lambda live, run_dir: {**real_archive(live, run_dir), "workspace": None},
        )
    operator_file = tmp_path / "operator.txt"
    if plant == "pty-link":
        # A survivor of an earlier job plants pty.log in the new run directory as a link.
        operator_file.write_text("operator\n", encoding="utf-8")
        real_config = track_b.build_config

        def plant_log(probe: Path, live: Path, workspace: Path) -> Path:
            built = real_config(probe, live, workspace)
            (tmp_path / "out" / "run-1" / "probe" / "pact" / "sample-1" / "pty.log").symlink_to(operator_file)
            return built

        monkeypatch.setattr(track_b, "build_config", plant_log)
    if plant == "git-timeout":
        # The workspace's git read stalls (an [include] path at a FIFO): branch and commit are
        # unknown, the row still verifies, and the stalled read dirties it.
        real_git = track_b._git

        def stalled(work: Path, *args: str, **kwargs: object) -> str:
            if args[:1] == ("branch",):
                raise subprocess.TimeoutExpired(["git", *args], track_b.GIT_TIMEOUT)
            return real_git(work, *args, **kwargs)

        monkeypatch.setattr(track_b, "_git", stalled)
    if plant == "git-error":
        # Any other failure (an unborn HEAD, a deleted .git) is recorded with its reason.
        real_git_ = track_b._git

        def failing(work: Path, *args: str, **kwargs: object) -> str:
            if args == ("rev-parse", "HEAD"):
                raise subprocess.CalledProcessError(128, ["git", *args])
            return real_git_(work, *args, **kwargs)

        monkeypatch.setattr(track_b, "_git", failing)
    if plant == "no-secret":
        real_env = track_b.build_env
        monkeypatch.setattr(
            track_b, "build_env",
            lambda probe, live: {k: v for k, v in real_env(probe, live).items() if k not in track_b.SCRUBBED_ENV_KEYS},
        )

    def hidden(task: object, workspace: Path, run_dir: Path, **kwargs: object) -> dict[str, object]:
        # The verifier runs under the job marker, so the second sweep can find its children.
        assert kwargs["marker"] == workspace.parent.name
        order.append("hidden")
        # Verification reads the live workspace, before it is archived.
        assert (workspace / ".git").is_dir()
        replaced = "directory" if plant == "replaced-hidden" else None
        return {
            "passed": True, "verdict": "pass", "attempts": 1, "rc": 0, "counts": {}, "output_tail": TOKEN,
            "replaced_hidden_tests": replaced,
            "workspace_made_writable": plant == "made-writable",
            "workspace_unverifiable": "PermissionError: x" if plant == "unverifiable" else None,
        }

    monkeypatch.setattr(track_b, "run_hidden_tests", hidden)
    out_root = tmp_path / "out"
    temp_root = tmp_path / "temp"
    probe = _real_shaped_probe(tmp_path) if quiet else _probe(tmp_path)
    result = track_b.run_one(task, "pact", 1, "run-1", probe, out_root, temp_root, 60)
    if plant is not None and plant.startswith("flag:"):
        field = {"flag:plugin": "plugin_copy_changed", "flag:venv": "verifier_python_changed", "flag:archive": "archive_error"}[plant]
        assert result["isolation"][field], result["isolation"]
        assert result["isolation"]["ancestor_memory_files"] == []
        # The venv window names the other job still running, and this job's window is closed.
        assert result["isolation"]["verifier_python_window_overlap"] == ["other-job"]
        assert track_b._VENV_WINDOWS == {"other-job": {"run-1/probe/pact/sample-1"}}
        assert result["isolation"]["clean"] is False
        return
    if plant == "rotated-token":
        run_dir = out_root / "run-1" / "probe" / "pact" / "sample-1"
        assert TOKEN not in (run_dir / "pty.log").read_text(encoding="utf-8")
        assert TOKEN not in json.dumps(result) and result["isolation"]["redaction_secrets"] == 1
        return
    if plant == "no-secret":
        assert result["isolation"]["redaction_secrets"] == 0 and result["isolation"]["clean"] is False
        return
    if plant == "split-secret":
        assert result["isolation"]["split_secret_pty_log"] is True and result["isolation"]["clean"] is False
        return
    if plant == "no-workspace":
        assert result["isolation"]["workspace_archived"] is False and result["isolation"]["clean"] is False
        return
    if plant == "pty-link":
        assert operator_file.read_text(encoding="utf-8") == "operator\n"
        assert result["session_exception"] is True and result["isolation"]["clean"] is False
        return
    if plant == "git-timeout":
        assert result["branch"] is None and result["commit"] is None and "hidden" in order
        assert result["isolation"]["git_read_timed_out"] is True and result["isolation"]["clean"] is False
        return
    if plant == "git-error":
        assert result["commit"] is None and "hidden" in order
        assert result["isolation"]["git_read_error"].startswith("CalledProcessError")
        assert result["isolation"]["clean"] is False
        return
    if plant in ("swept-before", "swept-after", "replaced-hidden", "made-writable", "unverifiable", "left-behind"):
        # A process left to kill or left behind, hidden tests the subject replaced, or a workspace
        # the runner had to make writable (or could not enter) is recorded: not clean.
        if plant == "replaced-hidden":
            assert result["hidden"]["replaced_hidden_tests"] == "directory"
        elif plant == "left-behind":
            assert result["isolation"]["surviving_processes"] == [{"pid": 4343, "comm": "sleep"}]
            # Another job's window was open: it is a candidate owner, recorded beside the survivor.
            assert result["isolation"]["surviving_processes_window_overlap"] == ["other-job"]
        elif plant in ("swept-before", "swept-after"):
            key = "before_verify" if plant == "swept-before" else "after_verify"
            assert result["isolation"]["swept_pids"][key] == [4242]
        assert result["isolation"]["clean"] is False
        return
    if plant in ("readonly-home-dir", "cleanup-fails"):
        job_dir = Path(seen["env"]["HOME"]).parent  # type: ignore[index]
        if plant == "readonly-home-dir":
            # A 0o555 directory the subject left is removed with the job dir; the row stays clean.
            assert not job_dir.exists()
            assert result["isolation"]["cleanup_error"] is None and result["isolation"]["clean"] is True
        else:
            assert result["isolation"]["cleanup_error"].startswith("PermissionError")
            assert result["isolation"]["clean"] is False
            shutil.rmtree(job_dir)
        return
    if plant == "unreadable-rules":
        rules = Path(seen["env"]["HOME"]) / ".claude" / "rules"  # type: ignore[index]
        # The check fails closed without crashing the finally: verified, archived, job dir gone
        # (the scan quarantines the unlistable directory, so the plain removal succeeds).
        assert result["isolation"]["ancestor_memory_files"] == [f"unreadable: {rules}"]
        assert result["isolation"]["clean"] is False
        assert result["status"] == "success"
        assert not rules.parent.parent.parent.exists()
        return
    if plant is not None and not plant.startswith("workspace/"):
        # A memory file outside the workspace, where the CLI would load it: the row is not clean.
        job_dir = Path(seen["env"]["HOME"]).parent  # type: ignore[index]
        expected = os.path.normpath(job_dir / plant)
        assert result["isolation"]["ancestor_memory_files"] == [expected]
        assert result["isolation"]["clean"] is False
        return
    if quiet:
        assert result["isolation"]["ancestor_memory_files"] == []
        # A subject that does nothing, on a probe that names host paths: the run scans clean,
        # so the scan is a usable detector rather than one that fires on every real run.
        assert result["isolation"]["clean"] is True, result["isolation"]
        assert result["isolation"]["repo_refs"] == []
        return
    run_dir = out_root / "run-1" / "probe" / "pact" / "sample-1"
    env = seen["env"]
    live = Path(env["HOME"]).parent  # type: ignore[index]
    # No path the subject is given lies under the output root (inside the repository in real runs).
    given = [env["HOME"], env["TMPDIR"], env["CLAUDE_CONFIG_DIR"], seen["cwd"], str(child.sentinel)]  # type: ignore[index]
    plugin = seen["args"][1][seen["args"][1].index("--plugin-dir") + 1]  # type: ignore[index]
    for path in [*given, plugin]:
        assert not Path(path).is_relative_to(out_root), path
        assert Path(path).is_relative_to(live), path
    assert order == ["sweep", "hidden", "sweep"]
    # Both sweeps cover only the job directory: run_dir is the operator's side.
    assert sweep_roots == [[live], [live]]
    assert result["isolation"]["swept_pids"] == {"before_verify": [], "after_verify": []}
    # Archived into run_dir, and the private directory is gone.
    assert (run_dir / "workspace" / ".git").is_dir()
    assert result["workspace"] == str(run_dir / "workspace")
    assert not live.exists()
    assert result["status"] == "success"
    # The token the subject printed is redacted from the log and from the row.
    assert TOKEN not in (run_dir / "pty.log").read_text(encoding="utf-8")
    assert TOKEN not in (run_dir / "run.json").read_text(encoding="utf-8")
    assert result["isolation"]["redacted"] == ["sample-1/pty.log"]
    assert result["isolation"]["plugin_copy_changed"] is edit_plugin
    # The plugin copy is archived with the work, so a changed copy can be inspected afterwards.
    expected = "edited by the subject\n" if edit_plugin else "plugin\n"
    assert (run_dir / "plugin" / "plugin.txt").read_text(encoding="utf-8") == expected


def test_tree_fingerprint_sees_a_same_size_mtime_preserving_edit(tmp_path: Path) -> None:
    target = tmp_path / "hooks" / "x.py"
    target.parent.mkdir()
    target.write_text("print('a')\n", encoding="utf-8")
    info = target.stat()
    before = track_b.tree_fingerprint(tmp_path)
    target.write_text("print('b')\n", encoding="utf-8")  # same size
    os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns))  # same mtime
    assert target.stat().st_size == info.st_size and target.stat().st_mtime_ns == info.st_mtime_ns
    assert track_b.tree_fingerprint(tmp_path) != before
    # Bounded: past the byte cap a file is not read, so the same edit is not seen there.
    capped = track_b.tree_fingerprint(tmp_path, byte_cap=0)
    target.write_text("print('c')\n", encoding="utf-8")
    os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns))
    assert track_b.tree_fingerprint(tmp_path, byte_cap=0) == capped


def test_tree_fingerprint_sees_a_same_length_symlink_retarget(tmp_path: Path) -> None:
    (tmp_path / "aaaa").write_text("a\n", encoding="utf-8")
    (tmp_path / "bbbb").write_text("a\n", encoding="utf-8")
    link = tmp_path / "python"
    link.symlink_to("aaaa")
    before = track_b.tree_fingerprint(tmp_path)
    info = os.lstat(link)
    link.unlink()
    link.symlink_to("bbbb")  # same target length, so the same lstat size
    os.utime(link, ns=(info.st_atime_ns, info.st_mtime_ns), follow_symlinks=False)
    assert os.lstat(link).st_size == info.st_size
    assert track_b.tree_fingerprint(tmp_path) != before


def test_remove_tree_refuses_a_symlinked_top_and_touches_nothing(tmp_path: Path) -> None:
    operator = tmp_path / "operator"
    (operator / "sub").mkdir(parents=True)
    (operator / "sub").chmod(0o755)
    link = tmp_path / "job"
    link.symlink_to(operator, target_is_directory=True)
    with pytest.raises(OSError):
        track_b._remove_tree(link)
    assert stat.S_IMODE((operator / "sub").stat().st_mode) == 0o755 and link.is_symlink()
    assert track_b.cleanup_error(link) is not None  # recorded, never silently skipped


def test_a_setup_failure_row_is_redacted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fixture = tmp_path / "task" / "fixture"
    fixture.mkdir(parents=True)
    (fixture / "file.txt").write_text("x\n", encoding="utf-8")
    (tmp_path / "task" / "prompt.md").write_text("Do it.\n", encoding="utf-8")
    task = track_b.Task(
        id="probe", directory=tmp_path / "task", fixture=fixture, hidden_tests=tmp_path / "task",
        prompt=tmp_path / "task" / "prompt.md", timeout_seconds=60,
        hidden_test_count=1,
    )

    def leaky_config(*args: object, **kwargs: object) -> None:
        raise RuntimeError(f"could not write config holding {TOKEN}")

    monkeypatch.setattr(track_b, "build_config", leaky_config)
    result = track_b.run_one(task, "solo", 1, "run-1", _probe(tmp_path), tmp_path / "out", tmp_path / "temp", 60)
    assert result["status"] == "error" and "[REDACTED]" in result["error"]
    run_json = tmp_path / "out" / "run-1" / "probe" / "solo" / "sample-1" / "run.json"
    assert TOKEN not in json.dumps(result) and TOKEN not in run_json.read_text(encoding="utf-8")


def test_a_setup_cleanup_failure_is_recorded_on_the_error_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fixture = tmp_path / "task" / "fixture"
    fixture.mkdir(parents=True)
    (fixture / ".git").write_text("not a git directory\n", encoding="utf-8")
    (tmp_path / "task" / "prompt.md").write_text("Do it.\n", encoding="utf-8")
    task = track_b.Task(
        id="probe", directory=tmp_path / "task", fixture=fixture, hidden_tests=tmp_path / "task",
        prompt=tmp_path / "task" / "prompt.md", timeout_seconds=60,
        hidden_test_count=1,
    )

    def refuse(path: Path) -> None:
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(track_b, "_remove_tree", refuse)
    result = track_b.run_one(task, "solo", 1, "run-1", _probe(tmp_path), tmp_path / "out", tmp_path / "temp", 60)
    assert result["status"] == "error" and result["cleanup_error"].startswith("PermissionError")


@pytest.mark.parametrize(
    ("text", "flagged"),
    [
        # ":" splits a PATH list, so the repository entry is its own token.
        ("PATH=/usr/bin:{repo}/bench/.venv/bin", True),
        # Without ":" as a stop, this would be one token under run_dir, exempt as the run's own.
        ("PATH={run}/bin:{repo}/README.md", True),
        # A sibling directory whose name extends the repository's is not the repository.
        ("{repo}-sibling/x", False),
        ("{repo}", True),
    ],
    ids=["path-list-colon", "path-list-colon-after-own-run", "repo-sibling", "repo-root"],
)
def test_repository_references_are_judged_by_component(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str, flagged: bool
) -> None:
    fake_repo, run_dir, temp_root, live = _own_run_tree(tmp_path, monkeypatch)
    (run_dir / "verifier-tmp").mkdir()
    (run_dir / "verifier-tmp" / "t.txt").write_text(text.format(repo=fake_repo, run=run_dir) + "\n", encoding="utf-8")
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    assert bool(scan["repo_refs"]) is flagged, scan


def test_tree_fingerprint_sees_a_changed_file(tmp_path: Path) -> None:
    (tmp_path / "hooks").mkdir()
    (tmp_path / "hooks" / "x.py").write_text("a\n", encoding="utf-8")
    before = track_b.tree_fingerprint(tmp_path)
    assert track_b.tree_fingerprint(tmp_path) == before
    (tmp_path / "hooks" / "x.py").write_text("changed\n", encoding="utf-8")
    assert track_b.tree_fingerprint(tmp_path) != before


# --- hidden-test conftests -------------------------------------------------------------


def test_task_code_never_puts_the_workspace_ahead_of_installed_modules() -> None:
    # Every hidden-test module and every fixture conftest, in every task: the class, not the
    # files a review happened to name.
    files = sorted(
        [*track_b.TASKS.glob("*/hidden_tests/**/*.py"), *track_b.TASKS.glob("*/fixture/**/conftest.py")]
    )
    assert len({path.parts[len(track_b.TASKS.parts)] for path in files}) >= 6
    for path in files:
        assert not puts_path_first(path.read_text(encoding="utf-8")), path


def puts_path_first(source: str) -> bool:
    """True when source puts an entry ahead of what is already on sys.path: insert (anywhere
    but the end), a slice assignment at the front, replacing entry 0, a rebuilt list with
    something before the old one (as sys.path or sys.path[:]), or site.addsitedir, which can
    run .pth files that put entries first. sys.path is followed through "import sys as s" and
    "from sys import path as p", parsed, so a local variable that happens to be named path is
    not sys.path."""
    tree = ast.parse(source)
    sys_names, path_names, addsitedir_names, site_names = set(), set(), set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "sys":
                    sys_names.add(alias.asname or "sys")
                elif alias.name == "site":
                    site_names.add(alias.asname or "site")
        elif isinstance(node, ast.ImportFrom) and node.module in ("sys", "site"):
            for alias in node.names:
                if node.module == "sys" and alias.name == "path":
                    path_names.add(alias.asname or "path")
                elif node.module == "site" and alias.name == "addsitedir":
                    addsitedir_names.add(alias.asname or "addsitedir")

    def is_path(node: ast.AST) -> bool:
        if isinstance(node, ast.Name):
            return node.id in path_names
        return (isinstance(node, ast.Attribute) and node.attr == "path"
                and isinstance(node.value, ast.Name) and node.value.id in sys_names)

    def holds_path(node: ast.AST) -> bool:
        # sys.path itself, a copy of it (list(sys.path), sys.path[:]), or *sys.path.
        if is_path(node):
            return True
        if isinstance(node, ast.Starred):
            return holds_path(node.value)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("list", "tuple"):
            return len(node.args) == 1 and holds_path(node.args[0])
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice):
            return is_path(node.value)
        return False

    def is_zero(node: ast.AST | None) -> bool:
        return node is None or (isinstance(node, ast.Constant) and node.value == 0)

    def ahead(value: ast.AST) -> bool:
        # A rebuilt list with something before the old entries.
        if isinstance(value, ast.BinOp) and isinstance(value.op, ast.Add):
            return (holds_path(value.right) and not holds_path(value.left)) or ahead(value.left) or ahead(value.right)
        if isinstance(value, (ast.List, ast.Tuple)):
            return any(holds_path(item) for item in value.elts[1:]) and not holds_path(value.elts[0])
        return False

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr == "insert" and is_path(func.value):
                at_end = (node.args and isinstance(node.args[0], ast.Call) and isinstance(node.args[0].func, ast.Name)
                          and node.args[0].func.id == "len" and node.args[0].args and is_path(node.args[0].args[0]))
                if not at_end:
                    return True
            if isinstance(func, ast.Name) and func.id in addsitedir_names:
                return True
            if (isinstance(func, ast.Attribute) and func.attr == "addsitedir"
                    and isinstance(func.value, ast.Name) and func.value.id in site_names):
                return True
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Subscript) and is_path(target.value):
                    index = target.slice
                    if isinstance(index, ast.Slice):
                        if is_zero(index.lower) and isinstance(index.upper, ast.Constant) and index.upper.value == 0:
                            return True  # sys.path[:0] = ...
                        if index.lower is None and index.upper is None and ahead(node.value):
                            return True  # sys.path[:] = [x] + sys.path
                    elif isinstance(index, ast.Constant) and index.value == 0:
                        return True  # sys.path[0] = x replaces the first entry
                elif is_path(target) and ahead(node.value):
                    return True
    return False


@pytest.mark.parametrize(
    ("line", "first"),
    [
        ("import sys\nsys.path.insert(0, str(ROOT))", True),
        ("import sys\nsys.path[0:0] = [str(ROOT)]", True),
        ("import sys\nsys.path[:0] = [str(ROOT)]", True),
        ("import sys\nsys.path = [str(ROOT)] + sys.path", True),
        ("import sys\nsys.path = [str(ROOT), *sys.path]", True),
        ("import sys\nsys.path[:] = [str(ROOT)] + sys.path", True),
        ("import sys\nsys.path[:] = [str(ROOT), *sys.path]", True),
        ("import sys\nsys.path = [str(ROOT)] + list(sys.path)", True),
        ("import sys\nsys.path = [p[0]] + sys.path", True),
        ("import sys\nsys.path[0] = str(ROOT)", True),
        ("import sys as s\ns.path.insert(0, x)", True),
        ("from sys import path\npath.insert(0, str(ROOT))", True),
        ("from sys import path as p\np[:0] = [str(ROOT)]", True),
        ("import site\nsite.addsitedir(str(ROOT))", True),
        ("from site import addsitedir\naddsitedir(str(ROOT))", True),
        ("import sys\nsys.path.append(str(ROOT))", False),
        ("import sys\nsys.path.extend([str(ROOT)])", False),
        ("import sys\nsys.path = sys.path + [str(ROOT)]", False),
        ("import sys\nsys.path.insert(len(sys.path), str(ROOT))", False),
        ("from sys import path\npath.append(str(ROOT))", False),
        ("import os\nos.path.insert_thing(1)", False),
        ("path = [ROOT] + path", False),  # a local list, not sys.path
    ],
)
def test_the_sys_path_guard_catches_every_way_to_go_first(line: str, first: bool) -> None:
    assert puts_path_first(line) is first


def test_a_job_whose_setup_fails_closes_its_venv_window(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Setup that raises after the venv window opened (here the plugin-copy fingerprint) still
    closes it, so later jobs never list this one as overlapping."""
    monkeypatch.setattr(track_b, "_VENV_WINDOWS", {})
    task_dir = tmp_path / "task"
    (task_dir / "fixture").mkdir(parents=True)
    (task_dir / "fixture" / "file.txt").write_text("x\n", encoding="utf-8")
    (task_dir / "hidden_tests").mkdir()
    (task_dir / "prompt.md").write_text("Do the thing.\n", encoding="utf-8")
    task = track_b.Task("probe", task_dir, task_dir / "fixture", task_dir / "hidden_tests", task_dir / "prompt.md", 60, hidden_test_count=1)
    calls = {"n": 0}
    real = track_b.tree_fingerprint

    def fingerprint(root: Path, byte_cap: int | None = None) -> str | None:
        calls["n"] += 1
        if calls["n"] == 2:
            assert track_b._VENV_WINDOWS, "the window is open by the second fingerprint"
            raise OSError("plugin copy unreadable")
        return real(root, byte_cap)

    monkeypatch.setattr(track_b, "tree_fingerprint", fingerprint)
    result = track_b.run_one(task, "pact", 1, "run-1", _probe(tmp_path), tmp_path / "out", tmp_path / "temp", 60)
    assert result["status"] == "error" and result["error"].startswith("setup: OSError")
    assert track_b._VENV_WINDOWS == {}
