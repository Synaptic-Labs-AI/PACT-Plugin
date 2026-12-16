"""Lead turn end and the inert class of the filler gate.

The hook runs as a subprocess against a real team, a real transcript JSONL and
a real flock held by a child process. Rows of the decision table:
  END-W  lead + a watcher launched by this session holds its lock: exit 0,
         continue:false, at the first filler.
  END-R  lead, no watcher, a team resolves, filler already denied in this
         turn, whatever the command and at any tier.
  else   today's deny, exit 2.
Plus the inert-class INSIDE/OUTSIDE pins, the teammate rows, the error rows,
and the acceptance-stall gate running on the same frame.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from helpers import CHILD_PYTHON
from test_acceptance_stall_gate import HOOK as STALL_HOOK
from test_acceptance_stall_gate import LEAD_SESSION, LEAD_TYPE, TEAM, Seam

HOOKS = Path(__file__).resolve().parents[1] / "hooks"
FILLER_HOOK = HOOKS / "wait_filler_gate.py"
FIXTURE = Path(__file__).parent / "fixtures" / "turn_opener_transcript.jsonl"

END_W = (
    "PACT-WAIT-END: this filler call was denied and your turn is ended. A "
    "watcher in this session is still running; when it finishes, it reports "
    "to whoever launched it, you or a teammate. Do not arm another for the "
    "same task."
)
END_R = (
    "PACT-WAIT-END: this filler call was denied and your turn is ended, "
    "because filler was already denied in this turn. Your next turn starts "
    "with the next teammate message, or with the user's next prompt if none "
    "is coming."
)

_HOLDER = """
import fcntl, json, os, sys, time
path, session, mode, left = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
record = {"pid": os.getpid(), "locked_at": "2000-01-01T00:00:00+00:00"}
if left:
    record["until"] = int(time.time()) + int(left)
if session:
    record["session"] = session
os.write(fd, json.dumps(record).encode())
fcntl.flock(fd, fcntl.LOCK_EX if mode == "ex" else fcntl.LOCK_SH)
print("held", flush=True)
sys.stdin.read()
"""


def lock_name(session: str, name: str = "a") -> str:
    """A watcher lock file name as pact_wait writes it for session."""
    digest = hashlib.sha256(name.encode()).hexdigest()
    return f"wait-{session}-{digest}.lock" if session else f"wait-{digest}.lock"


def _opener(uuid: str) -> str:
    return json.dumps({
        "type": "user",
        "uuid": uuid,
        "message": {"role": "user", "content": "Another Claude session sent a message"},
    })


def _tool_result(uuid: str) -> str:
    return json.dumps({
        "type": "user",
        "uuid": uuid,
        "toolUseResult": {"stdout": ""},
        "message": {"role": "user", "content": [{"type": "tool_result", "content": ""}]},
    })


class World:
    """A lead session with a resolvable team, a transcript and a state root."""

    def __init__(self, root: Path, *, config_name: str = "config", export_config: bool = True):
        self.seam = Seam(root, config_name=config_name, export_config=export_config)
        self.config = self.seam.config
        self.state_root = self.config / "pact-filler-state"
        self.state_root.mkdir(parents=True, exist_ok=True)
        self.transcript = root / "transcript.jsonl"
        self.transcript.write_text(_opener("turn-1") + "\n", encoding="utf-8")
        self.holders: list = []

    def new_turn(self, uuid: str) -> None:
        with self.transcript.open("a", encoding="utf-8") as handle:
            handle.write(_tool_result(uuid + "-result") + "\n")
            handle.write(_opener(uuid) + "\n")

    def hold(
        self, session: str = LEAD_SESSION, mode: str = "ex", name: str = "a", left: str = "900",
        file_name: str | None = None,
    ) -> None:
        """A child process holding a watcher lock whose record names session and,
        when left is not empty, a watch deadline left seconds from now. The file
        is named for session unless file_name is given."""
        path = self.state_root / (file_name or lock_name(session, name))
        proc = subprocess.Popen(
            [CHILD_PYTHON, "-c", _HOLDER, str(path), session, mode, left],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        )
        assert proc.stdout.readline().strip() == "held"
        self.holders.append(proc)

    def stale_lock(self, session: str = LEAD_SESSION) -> None:
        path = self.state_root / lock_name(session, "stale")
        path.write_text(json.dumps(
            {"pid": 1, "locked_at": "x", "session": session, "until": 4102444800}
        ))

    def release(self) -> None:
        for proc in self.holders:
            proc.stdin.close()
            proc.wait(timeout=30)
        self.holders = []

    def frame(self, command: str, *, agent_type=LEAD_TYPE, transcript=True, extra=None) -> dict:
        frame = {
            "hook_event_name": "PreToolUse",
            "session_id": LEAD_SESSION,
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "tool_use_id": "toolu_0123456789abcdef",
        }
        if agent_type is not None:
            frame["agent_type"] = agent_type
        if transcript is True:
            frame["transcript_path"] = str(self.transcript)
        elif transcript is not None:
            frame["transcript_path"] = transcript
        frame.update(extra or {})
        return frame

    def env(self) -> dict:
        env = os.environ.copy()
        env.update({
            "HOME": str(self.seam.root),
            "CLAUDE_CONFIG_DIR": str(self.config),
            "CLAUDE_PROJECT_DIR": str(self.seam.project),
        })
        if not self.seam.export_config:
            del env["CLAUDE_CONFIG_DIR"]
        return env

    def run(self, frame: dict, hook: Path = FILLER_HOOK) -> subprocess.CompletedProcess:
        return subprocess.run(
            [CHILD_PYTHON, str(hook)], input=json.dumps(frame), capture_output=True,
            text=True, env=self.env(), timeout=60, check=False,
        )

    def call(self, command: str = "true", **kwargs) -> subprocess.CompletedProcess:
        return self.run(self.frame(command, **kwargs))


@pytest.fixture
def world(tmp_path):
    made = World(tmp_path)
    yield made
    made.release()


def _ended(proc, reason: str) -> None:
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert out["continue"] is False
    assert out["stopReason"] == reason
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert out["hookSpecificOutput"]["permissionDecisionReason"] == reason


def _denied(proc) -> str:
    assert proc.returncode == 2, proc.stderr
    out = json.loads(proc.stdout)
    assert "continue" not in out
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    return out["hookSpecificOutput"]["permissionDecisionReason"]


def _allowed(proc) -> None:
    assert proc.returncode == 0, proc.stderr
    assert "permissionDecision" not in proc.stdout
    assert "continue" not in proc.stdout


# --- END-W -------------------------------------------------------------------


def test_lead_with_a_live_watcher_of_this_session_ends_at_the_first_filler(world):
    world.hold()
    _ended(world.call("true"), END_W)


def test_a_watcher_of_another_session_does_not_end_the_turn(world):
    world.hold(session="another-session")
    assert "FILLER-LOCK" not in _denied(world.call("true"))


def test_a_stale_lock_naming_this_session_does_not_end_the_turn(world):
    world.stale_lock()
    _denied(world.call("true"))


def test_a_lock_held_only_shared_is_no_watcher(world):
    world.hold(mode="sh")
    _denied(world.call("true"))


@pytest.mark.parametrize("left", ["-5", ""])
def test_a_held_lock_whose_watch_has_ended_is_no_watcher(world, left):
    """The session-end reaper holds a stale lock exclusively for a moment: a
    record whose deadline has passed, or that names none, is no watcher."""
    world.hold(left=left)
    assert "FILLER-LOCK" not in _denied(world.call("true"))


def test_end_w_with_the_config_variable_unset(tmp_path):
    """With CLAUDE_CONFIG_DIR unset the gate reads the root pact_wait writes,
    home/.claude, so END-W and END-R both fire."""
    unset = World(tmp_path, config_name=".claude", export_config=False)
    try:
        assert "CLAUDE_CONFIG_DIR" not in unset.env()
        _denied(unset.call("true"))
        _ended(unset.call("echo hi"), END_R)
        unset.hold()
        _ended(unset.call("true"), END_W)
    finally:
        unset.release()


def test_state_degrade_keeps_end_w_and_otherwise_denies_at_tier_one(world):
    (world.state_root / (LEAD_SESSION + ".json")).write_text("{not json", encoding="utf-8")
    reason = _denied(world.call("true"))
    assert reason.startswith("Passive waiting is the protocol")
    world.hold()
    _ended(world.call("true"), END_W)


@pytest.mark.parametrize("agent_type", ["pact-backend-coder", "Explore"])
def test_teammate_and_subagent_frames_keep_todays_deny(world, agent_type):
    world.hold()
    for _ in range(3):
        _denied(world.call("true", agent_type=agent_type))


def test_non_filler_with_a_live_watcher_is_allowed(world):
    world.hold()
    for command in ("git status", "python3 script.py", "ls"):
        _allowed(world.call(command))


# --- END-R -------------------------------------------------------------------


def test_second_filler_in_one_turn_ends_the_turn(world):
    assert "FILLER-LOCK" not in _denied(world.call("true"))
    _ended(world.call("true"), END_R)


def test_second_varied_filler_in_one_turn_ends_the_turn_at_tier_one(world):
    """Each command is new, so the gradient stays at tier 1; the turn still
    ends at the second filler denial."""
    import wait_filler_gate

    assert _denied(world.call("echo 1")) == wait_filler_gate._INERT_DENY_REASON
    _ended(world.call("echo 2"), END_R)


def test_first_filler_of_a_turn_is_denied(world):
    _denied(world.call("true"))
    _ended(world.call("echo a"), END_R)
    world.new_turn("turn-2")
    _denied(world.call("echo b"))
    _ended(world.call("echo c"), END_R)


def test_team_resolution_error_gives_todays_deny(world, monkeypatch, capsys):
    import wait_filler_gate

    def boom(_frame):
        raise RuntimeError("boom")

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(world.config))
    monkeypatch.setattr(wait_filler_gate, "_tier3_frame_identity", boom)
    for _ in range(3):
        code, out = _main(world.frame("true"), capsys)
        assert code == 2 and "continue" not in out


def test_respellings_share_one_count_and_the_cap_keeps_end_r(world):
    """Inert commands key on their words, and a section at the pair cap
    still records the turn's denials."""
    state = world.state_root / (LEAD_SESSION + ".json")
    _denied(world.call("echo  hi"))
    world.new_turn("turn-2")
    _denied(world.call("echo hi"))
    section = json.loads(state.read_text(encoding="utf-8"))[LEAD_TYPE]
    assert list(section["pairs"].values()) == [2]
    section["pairs"] = {f"k{n:02x}": 1 for n in range(64)}
    state.write_text(json.dumps({LEAD_TYPE: section}), encoding="utf-8")
    world.new_turn("turn-3")
    _denied(world.call("echo x"))
    _ended(world.call("echo y"), END_R)
    assert len(json.loads(state.read_text(encoding="utf-8"))[LEAD_TYPE]["pairs"]) == 64


@pytest.mark.parametrize("transcript", [None, "relative/transcript.jsonl", "missing"])
def test_unknown_turn_never_ends_the_turn(world, transcript):
    path = str(world.seam.root / "absent.jsonl") if transcript == "missing" else transcript
    for _ in range(5):
        assert _denied(world.call("true", transcript=path))


def test_transcript_with_no_opener_never_ends_the_turn(world):
    world.transcript.write_text(_tool_result("only-results") + "\n", encoding="utf-8")
    for _ in range(5):
        _denied(world.call("true"))


def test_end_texts_match_the_hook():
    import wait_filler_gate

    assert wait_filler_gate._END_W_REASON == END_W
    assert wait_filler_gate._END_R_REASON == END_R


# --- errors deny, never allow ----------------------------------------------


def _main(frame: dict, capsys):
    import wait_filler_gate

    with patch("sys.stdin", io.StringIO(json.dumps(frame))):
        with pytest.raises(SystemExit) as exc:
            wait_filler_gate.main()
    out = capsys.readouterr().out
    return exc.value.code, (json.loads(out) if out.strip() else None)


def test_turn_scope_errors_give_todays_deny(world, monkeypatch, capsys):
    import wait_filler_gate

    class Broken:
        @staticmethod
        def transcript_tail(frame):
            raise RuntimeError("boom")

        @staticmethod
        def live_session_watcher(root, session):
            raise RuntimeError("boom")

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(world.config))
    monkeypatch.setattr(wait_filler_gate, "_load_turn_scope", lambda: Broken)
    code, out = _main(world.frame("true"), capsys)
    assert code == 2 and "continue" not in out
    monkeypatch.setattr(wait_filler_gate, "_load_turn_scope", lambda: None)
    code, out = _main(world.frame("true"), capsys)
    assert code == 2 and "continue" not in out


def test_allow_path_runs_no_classifier_work(monkeypatch, capsys):
    import wait_filler_gate

    calls = []

    def boom(*_args, **_kwargs):
        calls.append(1)
        raise AssertionError("classifier ran on the allow path")

    monkeypatch.setattr(wait_filler_gate, "_shell_tokens", boom)
    monkeypatch.setattr(wait_filler_gate, "_is_inert_python", boom)
    code, out = _main({"tool_name": "Bash", "tool_input": {"command": "git status"}}, capsys)
    assert code == 0 and "hookSpecificOutput" not in (out or {})
    # The classifier swallows the raise, so the record is the check.
    assert calls == []
    # Positive control: a prefixed command does reach the classifier, whose
    # failure means "not inert", so it is still allowed.
    code, out = _main({"tool_name": "Bash", "tool_input": {"command": "echo hi"}}, capsys)
    assert code == 0 and "hookSpecificOutput" not in (out or {})
    assert calls


# --- inert class ---------------------------------------------------------------

INSIDE = [
    "true; :",
    "echo 'done' && true",
    "echo hi",
    "printf 'ok\\n'",
    "echo a\\;b",
    "python3 - <<'PY'\nprint('...')\nPY",
    "python3 <<PY\npass\nPY",
    "python3 <<-PY\n\tprint(1)\n\tPY",
]
OUTSIDE = [
    "echo $HOME",
    "echo `x`",
    "echo a > f",
    "echo *",
    "printf '%s' \"$X\"",
    "echo a | cat",
    "echo a &",
    "FOO=1 echo a",
    "python3 -c 'print(1)'",
    "python3 -c 'print(1)#'>f",
    "printf %x 255",
    "printf -v x hi",
    "python3 -c \"print(f'{1}')\"",
    "python3 -c 'print(open(\"f\"))'",
    "python3 -c 'import os;print(os.getcwd())'",
    "python3 script.py",
    "python3 -c 'print(1)' > f",
    "python3 - <<'PY'\nimport os\nos.getcwd()\nPY",
    "python3 <<PY\nprint(\"$HOME\")\nPY",
    "python3 - <<'PY'\nprint(1)\nPY\nrm x",
    "echo " + "a" * 5000,
]


@pytest.mark.parametrize("command", INSIDE)
def test_inert_inside_is_denied(world, command):
    _denied(world.call(command, agent_type="pact-backend-coder"))


@pytest.mark.parametrize("command", OUTSIDE)
def test_inert_outside_is_allowed(world, command):
    _allowed(world.call(command, agent_type="pact-backend-coder"))


@pytest.mark.parametrize("agent_type", ["pact-backend-coder", LEAD_TYPE])
def test_inert_filler_gets_the_no_op_tier_one_text(world, agent_type):
    """An inert denial names a no-op command, not a bare true/sleep; a bare
    true keeps the frozen text. Tier 2 builds on the same no-op text."""
    import wait_filler_gate

    reason = _denied(world.call("echo hi", agent_type=agent_type))
    assert reason == wait_filler_gate._INERT_DENY_REASON
    assert "true/sleep" not in reason and "echo" in reason
    world.new_turn("turn-2")
    assert _denied(world.call("true", agent_type=agent_type)) == wait_filler_gate._DENY_REASON
    if agent_type != LEAD_TYPE:
        again = _denied(world.call("echo hi", agent_type=agent_type))
        assert again.startswith(wait_filler_gate._INERT_DENY_REASON + " This exact call")


def test_lock_probe_error_other_than_contention_gives_the_plain_deny(
    world, monkeypatch, capsys
):
    """A flock probe failing for any reason but a held lock says nothing
    about a watcher: the lead gets the plain deny, never a turn end, even
    with a held watcher and an earlier denial in the turn."""
    import errno
    import types

    import wait_filler_gate

    module = _turn_scope()

    def broken_flock(_fd, operation):
        raise OSError(errno.ENOLCK, "no locks available")

    module.fcntl = types.SimpleNamespace(
        flock=broken_flock, LOCK_SH=1, LOCK_NB=4, LOCK_UN=8
    )
    world.hold()
    with pytest.raises(module.LockProbeError):
        module.live_session_watcher(str(world.state_root), LEAD_SESSION)
    for name, value in world.env().items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(wait_filler_gate, "_load_turn_scope", lambda: module)
    for _ in range(2):
        code, out = _main(world.frame("true"), capsys)
        assert code == 2 and "continue" not in out


def test_lock_probe_contention_reads_as_held(world):
    module = _turn_scope()
    world.hold()
    assert module.live_session_watcher(str(world.state_root), LEAD_SESSION) is True


def test_inert_filler_ends_the_lead_turn_with_a_watcher(world):
    world.hold()
    _ended(world.call("python3 - <<'PY'\nprint('...')\nPY"), END_W)


# --- both PreToolUse hooks on one frame ----------------------------------------


def test_stall_and_filler_gates_on_one_frame_deny_and_end(world):
    world.seam.add_gate(1)
    world.hold()
    frame = world.frame("echo still waiting")
    _ended(world.run(frame), END_W)
    # The stall gate decides on its own count: the first two counted calls
    # run, the third and fourth are denied, the fifth ends the turn.
    verdicts = []
    for _ in range(5):
        stall = world.run(frame, STALL_HOOK)
        assert stall.returncode == 0, stall.stderr
        verdicts.append(json.loads(stall.stdout))
    assert verdicts[0] == verdicts[1] == {"suppressOutput": True}
    for denied in verdicts[2:4]:
        assert "continue" not in denied
        assert denied["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert verdicts[4]["continue"] is False
    assert verdicts[4]["stopReason"].startswith("PACT acceptance-stall:")


# --- turn_scope ----------------------------------------------------------------


def _turn_scope():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "_test_turn_scope", HOOKS / "shared" / "turn_scope.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_turn_opener_on_anonymised_real_transcript_lines():
    """Lines taken from a real lead transcript: a human prompt, a teammate
    message and a task notification open a turn; a tool result, a tool
    result with no toolUseResult key, meta text and Stop hook feedback do not."""
    turn_scope = _turn_scope()
    lines = FIXTURE.read_bytes().splitlines()
    for line in lines:
        entry = json.loads(line)
        expected = entry["uuid"].startswith("open-")
        assert turn_scope.turn_opener(line + b"\n") == (entry["uuid"] if expected else None), entry["uuid"]
    assert turn_scope.turn_opener(FIXTURE.read_bytes()) == "open-task-notification"


def test_a_line_carrying_any_tool_result_opens_no_turn():
    turn_scope = _turn_scope()
    mixed = json.dumps({
        "type": "user",
        "uuid": "mixed",
        "message": {"role": "user", "content": [
            {"type": "tool_result", "content": ""},
            {"type": "text", "text": "a hook note"},
        ]},
    }).encode()
    text_only = mixed.replace(b'{"type": "tool_result", "content": ""}, ', b"")
    assert turn_scope.turn_opener(mixed + b"\n") is None
    assert turn_scope.turn_opener(text_only + b"\n") == "mixed"


@pytest.mark.parametrize("case", ["absolute", "relative", "unopenable", "null", "missing-key"])
def test_transcript_tail_matches_the_stall_gate_reader(tmp_path, case):
    import acceptance_stall_gate

    turn_scope = _turn_scope()
    real = tmp_path / "t.jsonl"
    real.write_bytes(b"x" * 10)
    frame = {
        "absolute": {"transcript_path": str(real)},
        "relative": {"transcript_path": "t.jsonl"},
        "unopenable": {"transcript_path": str(tmp_path / "missing")},
        "null": {"transcript_path": os.devnull},
        "missing-key": {},
    }[case]
    assert turn_scope.transcript_tail(frame) == acceptance_stall_gate._transcript_tail(frame)


def _opened_locks(monkeypatch, turn_scope) -> list:
    """Record each lock file live_session_watcher opens."""
    opened = []
    real = turn_scope._held_by_session

    def spy(path, session_id):
        opened.append(os.path.basename(path))
        return real(path, session_id)

    monkeypatch.setattr(turn_scope, "_held_by_session", spy)
    return opened


def test_live_session_watcher_finds_its_lock_among_many_others(world, monkeypatch):
    """Hundreds of other sessions' locks and expired locks of this session
    (more than any scan cap) still leave this session's live watcher found,
    and only this session's lock names are opened."""
    turn_scope = _turn_scope()
    past = json.dumps({"pid": 1, "locked_at": "x", "session": LEAD_SESSION, "until": 1})
    for index in range(300):
        (world.state_root / lock_name("other-session", f"o{index}")).write_text(past)
        (world.state_root / lock_name(LEAD_SESSION, f"e{index}")).write_text(past)
    (world.state_root / lock_name("", "legacy")).write_text(past)
    world.hold(name="live")
    opened = _opened_locks(monkeypatch, turn_scope)
    assert turn_scope.live_session_watcher(str(world.state_root), LEAD_SESSION) is True
    assert opened and all(name.startswith(f"wait-{LEAD_SESSION}-") for name in opened)
    _ended(world.call("true"), END_W)
    assert turn_scope.live_session_watcher(str(world.state_root / "none"), LEAD_SESSION) is False


def test_a_session_whose_id_extends_another_is_not_matched(world, monkeypatch):
    """Session 'abc' does not open or count the locks of session 'abc-def',
    even one whose record names 'abc': the name is matched in full."""
    turn_scope = _turn_scope()
    world.hold(session="abc", file_name=lock_name("abc-def"))
    opened = _opened_locks(monkeypatch, turn_scope)
    assert turn_scope.live_session_watcher(str(world.state_root), "abc") is False
    assert opened == []
    world.hold(session="abc-def", file_name=lock_name("abc-def", "b"))
    assert turn_scope.live_session_watcher(str(world.state_root), "abc-def") is True


def test_session_id_rule_matches_what_pact_wait_records():
    import pact_wait
    import wait_filler_gate

    assert wait_filler_gate._SAFE_SESSION_ID.pattern == pact_wait._HOLDER_SESSION.pattern


def test_a_frame_session_other_than_the_recorded_one_never_gets_end_w(world, monkeypatch, capsys):
    """A 65-character session id is not the 64-character one a watcher
    recorded, nor any id pact_wait would record: today's deny."""
    long_id = "s" * 64
    world.hold(session=long_id)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(world.config))
    frame = world.frame("true")
    frame["session_id"] = long_id + "s"
    code, out = _main(frame, capsys)
    assert code == 2 and "continue" not in out
    frame["session_id"] = long_id
    code, out = _main(frame, capsys)
    assert code == 0 and out["continue"] is False


def test_a_lock_without_the_session_in_its_name_is_ignored(world):
    """A held lock named the old way (no session in the name) is not this
    session's watcher, even when its record names this session."""
    turn_scope = _turn_scope()
    world.hold(file_name=lock_name(""))
    assert turn_scope.live_session_watcher(str(world.state_root), LEAD_SESSION) is False
    _denied(world.call("true"))


# --- TEST phase: arms the coder's tests did not kill under their mutant -------


def test_code_mode_calls_with_distinct_ids_stay_one_turn(world):
    """Each call made inside one REPL call carries its own repl_ id; the turn is
    the transcript's opener, not the call id."""
    _denied(world.call("true", extra={"tool_use_id": "repl_a"}))
    _ended(world.call("true", extra={"tool_use_id": "repl_b"}), END_R)


def test_end_r_text_of_the_hook_names_no_watcher():
    import wait_filler_gate

    assert "arm" not in wait_filler_gate._END_R_REASON.lower()
    assert "pact_wait" not in wait_filler_gate._END_R_REASON


def test_allow_path_never_calls_the_classifier(monkeypatch, capsys):
    """Counts calls instead of raising: a raise inside the classifier is
    swallowed by the hook's fail-open and would read as an allow either way."""
    import wait_filler_gate

    calls = []
    real_tokens = wait_filler_gate._shell_tokens

    def counting(command):
        calls.append(command)
        return real_tokens(command)

    monkeypatch.setattr(wait_filler_gate, "_shell_tokens", counting)
    for command in ("git status", "ls -la", "npm test", "rm -rf build"):
        code, out = _main({"tool_name": "Bash", "tool_input": {"command": command}}, capsys)
        assert code == 0 and "hookSpecificOutput" not in (out or {})
    assert calls == []
    # Positive control: a prefixed command does reach the classifier.
    _main({"tool_name": "Bash", "tool_input": {"command": "echo hi; git status"}}, capsys)
    assert calls == ["echo hi; git status"]


INSIDE_EDGES = [
    # The original allow arms A5 and A14 of test_wait_filler_gate, now inert.
    "echo true",
    "true && true",
    "echo hi\n",
    "echo hi\n\n",
    "echo \"'a'\"",
    "echo -e 'x'",
    "echo a;",
    "; ".join(["true"] * 16),
    "echo " + " ".join(["a"] * 64),
    "python3 - <<'PY'\nprint(1, end='')\n'doc'\nPY",
    "python3 - <<'PY'\n" + "\n".join(["print(1)"] * 64) + "\nPY",
]
OUTSIDE_EDGES = [
    # One pin per excluded shell character.
    "echo a < f",
    "echo a?",
    "echo [ab]",
    "echo {a,b}",
    "echo ~",
    "echo '(x'",
    "echo 'x)'",
    "echo a #b",
    "echo hi!",
    "echo a <<< b",
    "echo \"$(git rev-parse HEAD)\"",
    "echo '$HOME'",
    # Operators and segment shape. A background & is not a connective.
    "true & true",
    "true && && true",
    "echo a &&",
    "echo a;; true",
    "true && git status",
    "echo ok; exit 0",
    # Limits, one past each.
    "; ".join(["true"] * 17),
    "echo " + " ".join(["a"] * 65),
    "python3 - <<'PY'\n" + "\n".join(["print(1)"] * 65) + "\nPY",
    # printf conversions and options compute or assign.
    "printf %s hi",
    "printf '%s\\n' a b",
    "printf -- hi",
    # The python3 -c form is never inert.
    "python3 -c 'print(1, end=\"\")'",
    "python3 -c '\"doc\"'",
    # Python programs that do something, or could.
    "python3 -c 'open(\"f\", \"w\")'",
    "python3 -c 'import antigravity'",
    "python3 -c 'x = 1'",
    # No terminator: bash feeds every line to python, the last one included.
    "python3 - <<'PY'\nprint(1)\nopen('f', 'w')",
    "python3 -c 'print(1, file=open(\"f\", \"w\"))'",
    "python3 -c 'print(*\"ab\")'",
    "python3 -c '(x := 1)'",
    "python3 -c 'print((lambda: 1)())'",
    "python3 -c 'print(\"a\" * 10 ** 9)'",
    "python3 -c \"print('$(date)')\"",
    "python3 -c 'print(1)' extra",
    "python3 -I -c 'print(1)'",
    "python3 -c 'print(" + "(" * 300 + "1" + ")" * 300 + ")'",
    "python3 <<PY\nprint('a\\\\b')\nPY",
    "python3 - <<'PY' > out.txt\nprint(1)\nPY",
    # Lookalikes and near names run something else.
    "еcho hi",
    "echoo hi",
    "trueish",
    "echo hi\nrm x",
    "printf hi\r\ngit status",
]


@pytest.mark.parametrize("command", INSIDE_EDGES)
def test_inert_edge_inside_is_denied(world, command):
    _denied(world.call(command, agent_type="pact-backend-coder"))


@pytest.mark.parametrize("command", OUTSIDE_EDGES)
def test_inert_edge_outside_is_allowed(world, command):
    _allowed(world.call(command, agent_type="pact-backend-coder"))


def test_a_session_with_no_team_never_gets_end_r(world, tmp_path):
    """END-R needs a resolved team: a session outside PACT keeps today's
    tier-3 deny however often it fills in one turn."""
    empty = tmp_path / "no-team-config"
    empty.mkdir()
    env = world.env()
    env.update({"CLAUDE_CONFIG_DIR": str(empty), "HOME": str(empty)})
    frame = world.frame("true", agent_type=None)
    for _ in range(5):
        proc = subprocess.run(
            [CHILD_PYTHON, str(FILLER_HOOK)], input=json.dumps(frame), capture_output=True,
            text=True, env=env, timeout=60, check=False,
        )
        _denied(proc)


@pytest.mark.parametrize("command", [
    "echo hello", ":", "printf done", "python3 - <<'EOF'\nprint(1)\nEOF",
])
def test_inert_command_in_a_session_with_no_team_is_allowed(world, tmp_path, command):
    """Outside a PACT session an inert command is what the user asked for:
    allowed. Bare true and sleep stay denied there."""
    empty = tmp_path / "no-team-config"
    empty.mkdir()
    env = world.env()
    env.update({"CLAUDE_CONFIG_DIR": str(empty), "HOME": str(empty)})

    def run(text):
        return subprocess.run(
            [CHILD_PYTHON, str(FILLER_HOOK)],
            input=json.dumps(world.frame(text, agent_type=None)),
            capture_output=True, text=True, env=env, timeout=60, check=False,
        )

    allowed = run(command)
    assert allowed.returncode == 0 and "deny" not in allowed.stdout, allowed
    for filler in ("true", "sleep 5"):
        _denied(run(filler))


def test_inert_command_is_allowed_when_team_resolution_fails(world, monkeypatch, capsys):
    import wait_filler_gate

    def boom(_frame):
        raise RuntimeError("boom")

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(world.config))
    monkeypatch.setattr(wait_filler_gate, "_tier3_frame_identity", boom)
    with patch("sys.stdin", io.StringIO(json.dumps(world.frame("echo hello")))):
        with pytest.raises(SystemExit) as exc:
            wait_filler_gate.main()
    captured = capsys.readouterr()
    assert exc.value.code == 0 and "deny" not in captured.out
    assert "internal error" not in captured.err


_SHARED_DUMP = (
    "import atexit, os, runpy, sys; hook = sys.argv[1]; "
    "atexit.register(lambda: print('SHARED=' + str(any("
    "m == 'shared' or m.startswith('shared.') for m in sys.modules)), file=sys.stderr)); "
    "sys.argv = [hook]; runpy.run_path(hook, run_name='__main__')"
)


def _run_dumping_shared(env, frame):
    return subprocess.run(
        [CHILD_PYTHON, "-c", _SHARED_DUMP, str(FILLER_HOOK)], input=json.dumps(frame),
        capture_output=True, text=True, timeout=60, check=False,
        # The hook's own directory, as running it as a script would give.
        env=dict(env, PYTHONPATH=str(FILLER_HOOK.parent)),
    )


def test_inert_allow_outside_pact_never_imports_shared(world, tmp_path):
    """No PACT team can resolve: 'echo hi' is allowed and the shared package
    is never imported. Control: in a PACT lead session the same command is
    denied after the full team resolution, which imports it."""
    empty = tmp_path / "no-team-config"
    empty.mkdir()
    env = dict(world.env(), CLAUDE_CONFIG_DIR=str(empty), HOME=str(empty))
    allowed = _run_dumping_shared(env, world.frame("echo hi"))
    assert allowed.returncode == 0 and "deny" not in allowed.stdout, allowed
    assert "SHARED=False" in allowed.stderr, allowed.stderr
    denied = _run_dumping_shared(world.env(), world.frame("echo hi"))
    assert denied.returncode == 2, denied
    assert "SHARED=True" in denied.stderr, denied.stderr


def _prefilter(config, frame, monkeypatch):
    import wait_filler_gate

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    return wait_filler_gate._may_have_pact_team(frame)


def test_inert_prefilter_route_a_context_file(tmp_path, monkeypatch):
    folder = tmp_path / "pact-sessions" / "proj" / "sid-1"
    folder.mkdir(parents=True)
    context = folder / "pact-session-context.json"
    context.write_text(json.dumps({"team_name": ""}))
    assert _prefilter(tmp_path, {"session_id": "sid-1"}, monkeypatch) is False
    context.write_text(json.dumps({"team_name": "t"}))
    assert _prefilter(tmp_path, {"session_id": "sid-1"}, monkeypatch) is True
    assert _prefilter(tmp_path, {"session_id": "sid-2"}, monkeypatch) is False
    real = tmp_path / "real.json"
    real.write_text(json.dumps({"team_name": "t"}))
    context.unlink()
    context.symlink_to(real)
    assert _prefilter(tmp_path, {"session_id": "sid-1"}, monkeypatch) is False


def test_inert_prefilter_route_a_maps_the_id_as_the_context_folder(
    tmp_path, monkeypatch
):
    """pact_context.init names the folder after the id with each run of
    unsafe characters replaced by '_', so the pre-filter looks there too."""
    folder = tmp_path / "pact-sessions" / "proj" / "sid_1"
    folder.mkdir(parents=True)
    (folder / "pact-session-context.json").write_text(json.dumps({"team_name": "t"}))
    assert _prefilter(tmp_path, {"session_id": "sid.:1"}, monkeypatch) is True
    assert _prefilter(tmp_path, {"session_id": ""}, monkeypatch) is False


def test_inert_prefilter_route_a_session_id_store(tmp_path, monkeypatch):
    (tmp_path / "tasks" / "sid-1").mkdir(parents=True)
    assert _prefilter(tmp_path, {"session_id": "SID-1"}, monkeypatch) is True


@pytest.mark.parametrize("frame, admitted", [
    ({"team_name": "t"}, True),
    # agent_id is never read, so a name@team id alone admits nothing.
    ({"agent_id": "coder@t"}, False),
    ({"agent_id": "abackend-coder-0123456789abcdef"}, False),
    ({"team_name": ""}, False),
])
def test_inert_prefilter_route_b_frame_fields(tmp_path, monkeypatch, frame, admitted):
    assert _prefilter(tmp_path, frame, monkeypatch) is admitted


def test_inert_prefilter_route_c_registry_tail(tmp_path, monkeypatch):
    import wait_filler_gate

    registry = tmp_path / "pact-sessions" / ".teammate-registry.jsonl"
    registry.parent.mkdir(parents=True)
    line = json.dumps({"session_id": "sid-1", "value": "coder@t"}) + "\n"
    registry.write_text(line)
    assert _prefilter(tmp_path, {"session_id": "sid-1"}, monkeypatch) is True
    # Only the tail is read: an entry pushed out of it is not seen.
    registry.write_text(line + "x" * wait_filler_gate._REGISTRY_TAIL_BYTES)
    assert _prefilter(tmp_path, {"session_id": "sid-1"}, monkeypatch) is False


def test_inert_prefilter_error_allows_the_inert_command(world, monkeypatch, capsys):
    import wait_filler_gate

    def boom():
        raise RuntimeError("boom")

    for name, value in world.env().items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(wait_filler_gate, "_config_root", boom)
    with patch("sys.stdin", io.StringIO(json.dumps(world.frame("echo hi")))):
        with pytest.raises(SystemExit) as exc:
            wait_filler_gate.main()
    captured = capsys.readouterr()
    assert exc.value.code == 0 and "deny" not in captured.out
    assert "internal error" not in captured.err


def test_team_is_resolved_only_for_an_inert_command(world, monkeypatch, capsys):
    import wait_filler_gate

    calls = []
    real = wait_filler_gate._tier3_frame_identity
    for name, value in world.env().items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(
        wait_filler_gate, "_tier3_frame_identity",
        lambda frame: calls.append(1) or real(frame),
    )
    code, _out = _main(world.frame("ls -la"), capsys)
    assert code == 0 and calls == []
    code, _out = _main(world.frame("echo hello"), capsys)
    assert code == 2 and calls


def test_tmux_teammate_frame_never_ends_its_turn(world, monkeypatch):
    """The captured separate-process (tmux) teammate frame, resolved to its
    team through the member record and the session registry, with a held
    watcher of its OWN session and three fillers in one turn: every call gets
    today's exit-2 deny, never continue:false, and the third the
    separate-process tier-3 text."""
    import wait_filler_gate
    from fixtures.role_frames import captured_pretooluse_teammate_tmux

    frame = captured_pretooluse_teammate_tmux()
    frame.pop("_meta", None)
    session = frame["session_id"]
    config_file = world.config / "teams" / TEAM / "config.json"
    config = json.loads(config_file.read_text(encoding="utf-8"))
    config["members"].append(
        {"name": "tester", "agentType": frame["agent_type"], "backendType": "tmux"}
    )
    config_file.write_text(json.dumps(config), encoding="utf-8")
    registry = world.config / "pact-sessions" / ".teammate-registry.jsonl"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text(
        json.dumps({"session_id": session, "value": f"tester@{TEAM}"}) + "\n",
        encoding="utf-8",
    )
    frame.update({
        "tool_name": "Bash",
        "tool_input": {"command": "true"},
        "transcript_path": str(world.transcript),
        "cwd": str(world.seam.project),
    })
    world.hold(session=session)
    reasons = [_denied(world.run(frame)) for _ in range(3)]
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(world.config))
    assert reasons[2] == wait_filler_gate._TIER3_TEAMMATE_SEPARATE_PROCESS_REASON.format(
        command=wait_filler_gate._tier3_arm_command(TEAM), count=3, total=3
    )
