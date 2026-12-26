"""
Tests for the pact-wait carve-out in shared/turn_end_gate.py: a RUNNING
pact-wait watcher is the arming frame's own scheduled wake, exempt from the
turn-end shell-job block; a lookalike command that merely mentions the
watcher, or a partial invocation missing an arm flag, still counts.

The carve-out applies to exactly the roles whose own completion notice
starts their next turn: the LEAD and a SEPARATE-PROCESS teammate. An
IN-PROCESS teammate is deliberately NOT exempt — its block text is the one
that says the completion notice will NOT wake them, so its watcher stays
accountable and the remedy stays the intentional_wait coverage path.

Driven through the PRODUCTION hook (stop_background_gate.py) with the same
hermetic World layout the stop-gate matrix uses, so the carve-out is proven
at the surface real traffic takes. The PAIR the dispatch names:
  (a) a watcher-shaped job does not block the lead's turn end;
  (b) a lookalike non-watcher command still counts.
Same-identity contention is covered by the watcher process tests: the second
process rejects before polling, so only the one live watcher reaches this layer.
"""
import json
import os
import subprocess
from pathlib import Path

import pytest
from helpers import CHILD_PYTHON

HOOKS_DIR = Path(__file__).resolve().parent.parent / "hooks"
HOOK = HOOKS_DIR / "stop_background_gate.py"

TEAM = "session-stopgate"
LEAD_SID = "aaaaaaaa-0000-4000-8000-000000000001"
LEAD_TYPE = "PACT:pact-orchestrator"
MATE_SID = "bbbbbbbb-0000-4000-8000-000000000002"
MATE = "backend-coder"
SUPPRESS = {"suppressOutput": True}


def _arm_command(
    watcher_path="/plugins/cache/pact-plugin/hooks/pact_wait.py", task_id="12"
):
    """The command the arm-supply advisories emit, built by the shared
    builder itself so this fixture cannot drift from the emitters."""
    from shared.wait_target import arm_command

    return arm_command(TEAM, task_id, "handoff", 1800, watcher=watcher_path)


def job(job_id: str, command: str, job_type: str = "shell") -> dict:
    return {
        "id": job_id,
        "type": job_type,
        "status": "running",
        "description": f"background job {job_id}",
        "command": command,
    }


def stop_frame(jobs=()) -> dict:
    return {
        "hook_event_name": "Stop",
        "session_id": LEAD_SID,
        "transcript_path": "<transcript_path>",
        "cwd": "<cwd>",
        "permission_mode": "bypassPermissions",
        "last_assistant_message": "done",
        "background_tasks": list(jobs),
        "session_crons": [],
        "stop_hook_active": False,
        "agent_type": LEAD_TYPE,
    }


class World:
    """The hermetic config root a live PACT team leaves behind (the minimal
    lead-side subset of the stop-gate matrix's World)."""

    def __init__(self, tmp_path: Path):
        self.config = tmp_path / "config"
        self.project = tmp_path / "proj"
        self.project.mkdir()
        team_dir = self.config / "teams" / TEAM
        team_dir.mkdir(parents=True)
        (team_dir / "config.json").write_text(json.dumps({
            "leadSessionId": LEAD_SID,
            "members": [
                {"name": "team-lead", "agentType": "pact-orchestrator"},
                {"name": MATE, "agentType": "pact-backend-coder"},
            ],
        }))
        (self.config / "tasks" / TEAM).mkdir(parents=True)
        session_dir = (
            self.config / "pact-sessions" / self.project.resolve().name / LEAD_SID
        )
        session_dir.mkdir(parents=True)
        (session_dir / "pact-session-context.json").write_text(json.dumps({
            "team_name": TEAM,
            "session_id": LEAD_SID,
            "project_dir": str(self.project),
            "plugin_root": "",
            "started_at": "2026-09-13T00:00:00Z",
        }))

    def run(self, frame: dict) -> subprocess.CompletedProcess:
        env = {
            k: v for k, v in os.environ.items() if k != "PYTEST_CURRENT_TEST"
        }
        env["CLAUDE_CONFIG_DIR"] = str(self.config)
        env["CLAUDE_PROJECT_DIR"] = str(self.project)
        return subprocess.run(
            [CHILD_PYTHON, str(HOOK)],
            input=json.dumps(frame), capture_output=True, text=True,
            env=env, timeout=60, check=False,
        )

    def register_teammate(self, session_id: str, name: str) -> None:
        path = self.config / "pact-sessions" / ".teammate-registry.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as registry:
            registry.write(
                json.dumps({"session_id": session_id, "value": f"{name}@{TEAM}"})
                + "\n"
            )

    def output(self, proc: subprocess.CompletedProcess):
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout) if proc.stdout.strip() else None


# --- the PAIR ---------------------------------------------------------------

def test_watcher_does_not_block_lead_turn_end(tmp_path):
    """PAIR (a): a running pact-wait watcher is the scheduled wake itself —
    the lead's turn end is allowed, no block printed, nothing marked told."""
    world = World(tmp_path)
    frame = stop_frame(jobs=[job("w1", _arm_command())])
    assert world.output(world.run(frame)) == SUPPRESS


def test_lookalike_non_watcher_still_counts(tmp_path):
    """PAIR (b): a command that merely MENTIONS the watcher inside an echo
    is not a watcher — the lead is still blocked over it."""
    world = World(tmp_path)
    lookalike = (
        "echo 'python3 /x/pact_wait.py --team t --task 1 "
        "--predicate handoff --deadline 5'"
    )
    frame = stop_frame(jobs=[job("w2", lookalike)])
    out = world.output(world.run(frame))
    assert out["decision"] == "block"
    assert "`w2`" in out["reason"]


def test_partial_invocation_still_counts(tmp_path):
    """A pact_wait invocation missing a required arm flag is not the armed
    shape: still counted (over-block is the safe direction)."""
    world = World(tmp_path)
    partial = "python3 /x/pact_wait.py --team t --task 1 --predicate handoff"
    frame = stop_frame(jobs=[job("w3", partial)])
    out = world.output(world.run(frame))
    assert out["decision"] == "block"
    assert "`w3`" in out["reason"]


def test_watcher_spaced_quoted_install_does_not_block_turn_end(tmp_path):
    """A live install under a path with spaces emits the arm command with a
    QUOTED path — the classifier must read that command as the scheduled
    wake, or the lead stays blocked over their own watcher and the
    filler-loop this mechanism replaces re-forms. Red on the pre-fix
    charset (which admitted no spaces even inside the quotes), green
    after."""
    world = World(tmp_path)
    frame = stop_frame(jobs=[
        job("wsp1", _arm_command("/opt/my plugins dir/pact_wait.py"))
    ])
    assert world.output(world.run(frame)) == SUPPRESS


def test_watcher_exempt_real_job_still_blocks_on_the_real_job(tmp_path):
    """The carve-out removes only the watcher from the must-account-for
    list: a real unowned job beside it still blocks, listing that job and
    never the watcher id."""
    world = World(tmp_path)
    frame = stop_frame(jobs=[
        job("watcher1", _arm_command()),
        job("real1", "sleep 300"),
    ])
    out = world.output(world.run(frame))
    assert out["decision"] == "block"
    assert "`real1`" in out["reason"]
    assert "`watcher1`" not in out["reason"]


def test_two_watchers_on_two_tasks_are_both_exempt(tmp_path):
    """A lead waiting on two teammates holds two live watchers at once, one
    per task. Each is its own scheduled wake: neither blocks the turn end,
    and a real job beside them is still the only one listed."""
    world = World(tmp_path)
    watchers = [
        job("watcher-a", _arm_command(task_id="12")),
        job("watcher-b", _arm_command(task_id="13")),
    ]
    assert world.output(world.run(stop_frame(jobs=watchers))) == SUPPRESS
    out = world.output(world.run(stop_frame(
        jobs=[*watchers, job("real1", "sleep 300")]
    )))
    assert out["decision"] == "block"
    assert "`real1`" in out["reason"]
    assert "`watcher-a`" not in out["reason"]
    assert "`watcher-b`" not in out["reason"]


# --- the teammate extension -------------------------------------------------

def teammate_stop_frame(jobs=()) -> dict:
    """A SEPARATE-PROCESS teammate's Stop frame: its own session id, its
    real agent type, no agent_id, a registry entry, no context file."""
    return {
        "hook_event_name": "Stop",
        "session_id": MATE_SID,
        "transcript_path": "<transcript_path>",
        "cwd": "<cwd>",
        "permission_mode": "bypassPermissions",
        "last_assistant_message": "done",
        "background_tasks": list(jobs),
        "session_crons": [],
        "stop_hook_active": False,
        "agent_type": "pact-backend-coder",
    }


def test_watcher_does_not_block_separate_process_teammate_turn_end(tmp_path):
    """A separate-process teammate that armed a watcher gets the same
    carve-out as the lead: its own completion notice starts its next turn,
    so the running watcher IS its scheduled wake and must not block the
    turn end it was armed to end."""
    world = World(tmp_path)
    world.register_teammate(MATE_SID, MATE)
    frame = teammate_stop_frame(jobs=[job("mw1", _arm_command())])
    assert world.output(world.run(frame)) == SUPPRESS


def test_monitor_watcher_does_not_block_separate_process_teammate_turn_end(tmp_path):
    """A Monitor transport carrying the exact watcher command retains the
    separate-process teammate carve-out."""
    world = World(tmp_path)
    world.register_teammate(MATE_SID, MATE)
    frame = teammate_stop_frame(jobs=[job("mm1", _arm_command(), "monitor")])
    assert world.output(world.run(frame)) == SUPPRESS


def test_monitor_lookalike_still_counts_for_separate_process_teammate(tmp_path):
    """A compound Monitor command is not the exact watcher and still blocks."""
    world = World(tmp_path)
    world.register_teammate(MATE_SID, MATE)
    frame = teammate_stop_frame(jobs=[
        job("mm2", _arm_command() + " && true", "monitor")
    ])
    out = world.output(world.run(frame))
    assert out["decision"] == "block"
    assert "`mm2`" in out["reason"]


def test_in_process_teammate_watcher_still_counts(tmp_path, monkeypatch):
    """The deliberate asymmetry: an IN-PROCESS teammate's watcher does NOT
    get the carve-out. Its completion notice will not wake them (their
    block text says so), so the watcher stays in the must-account-for list
    and the remedy stays the intentional_wait coverage path. Pinned at the
    _candidates fork, because that is the line the role split lives on.
    The config root points at tmp_path, so the intentional_wait lookup
    reads an empty task store instead of the real one."""
    from shared import turn_end_gate

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))

    records = [
        {"agent_name": MATE, "harness_task_id": "iw1", "launched_at": "2026-11-21T00:00:00Z"}
    ]
    running = [{"id": "iw1", "type": "shell", "command": _arm_command()}]
    monkeypatch.setattr(
        turn_end_gate.background_work,
        "load_records_for_discharge",
        lambda team: records,
    )

    subagent_stop = turn_end_gate._candidates(
        {"hook_event_name": "SubagentStop"}, turn_end_gate.ROLE_TEAMMATE,
        MATE, TEAM, running,
    )
    stop = turn_end_gate._candidates(
        {"hook_event_name": "Stop"}, turn_end_gate.ROLE_TEAMMATE,
        MATE, TEAM, running,
    )
    # SubagentStop (in-process): the watcher stays accountable.
    assert [e["id"] for e in subagent_stop] == ["iw1"]
    # Stop (separate-process): the watcher is exempt.
    assert stop == []


# --- the holder wait a DUPLICATE line hands out ------------------------------

_LOCK = "/home/u/.claude/pact-filler-state/wait-" + "ab" * 32 + ".lock"


def _holder_wait(lock_path=_LOCK, seconds=3600):
    """The command pact_wait prints, built by the shared builder itself."""
    from shared.wait_target import holder_wait_command

    return holder_wait_command(lock_path, seconds)


def test_holder_wait_does_not_block_lead_or_separate_process_teammate(tmp_path):
    """The command a DUPLICATE line tells a reader to run in the background
    and then end the turn is that reader's scheduled wake: the real stop
    gate lets the turn end, for a config root that needs quoting too."""
    world = World(tmp_path)
    world.register_teammate(MATE_SID, MATE)
    spaced = _holder_wait("/Users/it's me/.claude/pact-filler-state/wait-" + "0f" * 32 + ".lock")
    for command in (_holder_wait(), spaced):
        assert world.output(world.run(stop_frame(jobs=[job("h1", command)]))) == SUPPRESS
        assert world.output(
            world.run(teammate_stop_frame(jobs=[job("h2", command)]))
        ) == SUPPRESS


def _wrapped(core: str) -> dict:
    """Every wrapper form the watcher shape admits, around `core` (a
    command starting with a bare python3): a recorded command may carry any
    of them."""
    return {
        "cd-prefix": "cd /repo/work && " + core,
        "cd-quoted": "cd '/repo/my work' && " + core,
        "env-prefix": "PYTHONUNBUFFERED=1 TMPDIR=/tmp/x " + core,
        "python-by-path": core.replace("python3", "/usr/bin/python3", 1),
        "python-versioned": core.replace("python3", "/opt/py/bin/python3.12", 1),
        "stderr-merged": core + " 2>&1",
        "all-of-them": (
            "cd /repo && A=1 " + core.replace("python3", "/usr/bin/python3", 1) + " 2>&1"
        ),
        "tab-after-python": core.replace("python3 ", "python3\t", 1),
        "surrounding-whitespace": "\n  " + core + " \n",
    }


def test_holder_wait_in_every_admitted_wrapper_does_not_block_the_lead(tmp_path):
    """The same wrappers around a watcher arm command and around the holder
    wait classify alike, and the real stop gate lets each wrapped holder
    wait through: the two classifiers agree on what a recorded command may
    look like."""
    from shared.wait_target import is_holder_wait_command, is_wait_watcher_command

    watcher_forms = _wrapped(_arm_command())
    for name, command in _wrapped(_holder_wait()).items():
        assert is_holder_wait_command(command), name
        assert is_wait_watcher_command(watcher_forms[name]), name
        (tmp_path / name).mkdir()
        world = World(tmp_path / name)
        frame = stop_frame(jobs=[job("hw", command)])
        assert world.output(world.run(frame)) == SUPPRESS, name


def _holder_wait_near_misses():
    emitted = _holder_wait()
    return {
        "other-code": emitted.replace("LOCK_SH", "LOCK_EX"),
        "code-does-more": emitted.replace("LOCK_SH)", "LOCK_SH);import os"),
        "composed-after": emitted + "; rm -rf x",
        "composed-and": emitted + " && true",
        "redirect": emitted + " > /tmp/x",
        "extra-argument": emitted + " extra",
        "not-a-watcher-lock": emitted.replace("wait-" + "ab" * 32 + ".lock", "other.lock"),
        "short-digest": emitted.replace("ab" * 32, "abcd"),
        "expansion-in-path": emitted.replace("/home/u", '"$(id)"'),
        "newline-then-command": emitted + "\ntrue",
        "other-interpreter": emitted.replace("python3", "/usr/bin/env python3", 1),
        "not-python3": emitted.replace("python3", "/usr/bin/python2", 1),
        "composed-before": "true && " + emitted,
        "cd-then-composed": "cd /repo && true; " + emitted,
        "redirect-other": emitted + " 2>/tmp/x",
        "tab-inside-the-code": emitted.replace("import fcntl", "import\tfcntl"),
        "no-bound": emitted.rsplit(" ", 1)[0],
        "no-lock-argument": emitted.replace(" " + _LOCK, "", 1),
        "bound-zero": emitted.rsplit(" ", 1)[0] + " 0",
        "bound-over-a-day": emitted.rsplit(" ", 1)[0] + " 86401",
        "bound-leading-zero": emitted.rsplit(" ", 1)[0] + " 03600",
        "bound-signed": emitted.rsplit(" ", 1)[0] + " +3600",
        "bound-fraction": emitted.rsplit(" ", 1)[0] + " 3600.5",
        "bound-quoted": emitted.rsplit(" ", 1)[0] + " '3600'",
        "bound-expansion": emitted.rsplit(" ", 1)[0] + " $((3600))",
        "bound-huge": emitted.rsplit(" ", 1)[0] + " " + "9" * 5000,
        "code-without-alarm": emitted.replace("signal.alarm(int(sys.argv[2]));", "", 1),
        "code-without-handler": emitted.replace(
            "signal.signal(signal.SIGALRM,lambda*_:os._exit(0));", "", 1
        ),
    }


def test_holder_wait_bound_spans_one_second_to_one_day():
    """The builder takes a bound of 1 to 86400 seconds, the classifier
    accepts exactly what it builds at each end, and the builder refuses a
    bound outside that range rather than print one the gate would count."""
    from shared.wait_target import holder_wait_command, is_holder_wait_command

    for seconds in (1, 86400):
        command = holder_wait_command(_LOCK, seconds)
        assert command.endswith(f" {seconds}")
        assert is_holder_wait_command(command), seconds
    for seconds in (0, -1, 86401, True, "60", 1.5):
        with pytest.raises(ValueError):
            holder_wait_command(_LOCK, seconds)


@pytest.mark.parametrize("seconds", [0, -1, 86401, True, False, "60", 1.5])
def test_holder_wait_builder_refuses_a_bound_by_its_own_range_check(seconds):
    """The builder's own type and range check refuses each bad bound, with
    its own message, before the classifier backstop is reached."""
    from shared.wait_target import holder_wait_command

    with pytest.raises(ValueError, match="holder wait bound out of range"):
        holder_wait_command(_LOCK, seconds)


def test_holder_wait_builder_refuses_a_value_it_cannot_emit_safely():
    """The builder refuses, rather than prints, a lock path that is over
    4096 bytes, holds a control character, or is not a watcher lock file; a
    path of exactly 4096 bytes is built and classified."""
    from shared.wait_target import holder_wait_command, is_holder_wait_command

    name = "/wait-" + "ab" * 32 + ".lock"
    longest = "/" + "d" * (4096 - len(name) - 1) + name
    assert len(longest.encode()) == 4096
    assert is_holder_wait_command(holder_wait_command(longest, 60))
    for lock_path in (
        "/" + "d" * (4097 - len(name) - 1) + name,
        "/home/u/.claude/pact-filler-state/other.lock",
        "/home/u/wait-abcd.lock",
        "/home/u/pact-filler-state" + name + "/",
        "/home/u/new\nline" + name,
        "/home/u/nul\x00" + name,
    ):
        with pytest.raises(ValueError):
            holder_wait_command(lock_path, 60)


def test_holder_wait_near_misses_still_block_the_lead(tmp_path):
    """Anything but the exact emitted shape is a job to account for."""
    from shared.wait_target import is_holder_wait_command

    assert is_holder_wait_command(_holder_wait())
    for name, command in _holder_wait_near_misses().items():
        assert not is_holder_wait_command(command), name
    for name in ("other-code", "composed-after", "not-a-watcher-lock", "composed-before"):
        # A fresh world each: the gate refuses one job once.
        (tmp_path / name).mkdir()
        world = World(tmp_path / name)
        frame = stop_frame(jobs=[job("n1", _holder_wait_near_misses()[name])])
        out = world.output(world.run(frame))
        assert out["decision"] == "block", name
        assert "`n1`" in out["reason"], name


def test_in_process_teammate_holder_wait_still_counts(tmp_path, monkeypatch):
    """No completion notice wakes an in-process teammate, so its holder wait
    stays accountable exactly as its watcher does."""
    from shared import turn_end_gate

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    records = [
        {"agent_name": MATE, "harness_task_id": "ih1", "launched_at": "2026-11-21T00:00:00Z"}
    ]
    running = [{"id": "ih1", "type": "shell", "command": _holder_wait()}]
    monkeypatch.setattr(
        turn_end_gate.background_work,
        "load_records_for_discharge",
        lambda team: records,
    )
    subagent_stop = turn_end_gate._candidates(
        {"hook_event_name": "SubagentStop"}, turn_end_gate.ROLE_TEAMMATE,
        MATE, TEAM, running,
    )
    assert [e["id"] for e in subagent_stop] == ["ih1"]


# --- classifier shape table (in-process, fast) ------------------------------

def test_is_wait_watcher_command_shape_table():
    """The anchored shape: closed prefix set, full arm flags required, every
    value one shell-inert word, AND nothing after the deadline value but an
    optional `2>&1`. The exempt rows are the shapes the builder emits (any
    install path, quoted as shlex.quote renders it) and their harmless
    spellings (cd prefix, env assignment, interpreter by path or version,
    trailing redirection); every counted row is a mention, a partial, a
    reordered invocation, or a composition — spaced or glued, in any slot
    — and a spaced UNQUOTED path still counts (the shell word-splits it,
    so it cannot be the armed command)."""
    from shared.turn_end_gate import is_wait_watcher_command

    exempt = [
        _arm_command(),
        _arm_command("/opt/x/pact_wait.py"),
        _arm_command("/opt/my plugins dir/pact_wait.py"),
        f"cd /repo && {_arm_command()}",
        f"FOO=1 {_arm_command()}",
        _arm_command().replace("python3 ", "python3.12 "),
        _arm_command().replace("python3 ", "/usr/bin/python3 "),
        _arm_command().replace("python3 ", "/repo/.venv/bin/python3 "),
        _arm_command() + " 2>&1",
        _arm_command() + "  ",
        # Leading and trailing whitespace of any kind runs nothing.
        _arm_command() + "\n",
        "\n" + _arm_command(),
        _arm_command().replace(" ", "\t"),
        _arm_command("/opt/o'brien/hooks/pact_wait.py"),
        _arm_command('/opt/"q"/hooks/pact_wait.py'),
        # A quoted spaced task id is ONE shell word: the builder renders a
        # pathological id exactly this way, so it is the armed command.
        "pact_wait.py --team t --task '1 2' --predicate h --deadline 5",
        # A special-char install path (+ is in shlex.quote's no-op set): the
        # emitted command renders it UNQUOTED, so the classifier must admit
        # the same set or a +cache-style install stays blocked over its own
        # scheduled wake (cold round 12).
        "python3 /opt/pact+cache/hooks/pact_wait.py --team t --task 1 "
        "--predicate h --deadline 5",
    ]
    counted = [
        "echo 'pact_wait.py --team t --task 1 --predicate h --deadline 5'",
        # An echo MENTION of the spaced quoted command still counts: the
        # prefix guard must hold under the widened quoted charset.
        "echo 'python3 \"/opt/my plugins dir/pact_wait.py\" --team t "
        "--task 1 --predicate h --deadline 5'",
        "pact_wait.py --team t --task 1 --predicate h",
        "pact_wait.py --task 1 --team t --predicate h --deadline 5",
        "pact_wait.py --team t --task 1 --predicate h --deadline 5 & sleep 1",
        "true; pact_wait.py --team t --task 1 --predicate h --deadline 5",
        "cat pact_wait.py --team t --task 1 --predicate h --deadline 5",
        "pact_wait.py --team t --task 1 --predicate h --deadline 1800 extra",
        # A NEWLINE between slots ends the command: the next line runs as
        # another job, so none of these is the bare wake.
        _arm_command() + "\nmake",
        _arm_command().replace(" --team", "\n--team"),
        _arm_command().replace("python3 ", "python3\n"),
        "FOO=1\n" + _arm_command(),
        "cd /repo\n&& " + _arm_command(),
        _arm_command() + "\n2>&1",
        # GLUED compositions: the shell splits && ; | & BEFORE argv, so
        # each arms a watcher plus a second command — not the bare wake.
        "pact_wait.py --team t --task 1 --predicate h --deadline 5&&rm-rf-x",
        "pact_wait.py --team t --task 1 --predicate h --deadline 5;true",
        "pact_wait.py --team t;make --task 1 --predicate h --deadline 5",
        "pact_wait.py --team t --task 1 --predicate h --deadline 5|tee x",
        "pact_wait.py --team t --task 1 --predicate h --deadline 5 2>&1; make",
        # A compound before the watcher, in the cd slot or an assignment.
        "cd /repo; make && pact_wait.py --team t --task 1 --predicate h "
        "--deadline 5",
        "cd $(make) && pact_wait.py --team t --task 1 --predicate h "
        "--deadline 5",
        "X=$(make) pact_wait.py --team t --task 1 --predicate h --deadline 5",
        # An expansion inside a value slot runs a command too.
        'pact_wait.py --team "$(id)" --task 1 --predicate h --deadline 5',
        "pact_wait.py --team t --task `id` --predicate h --deadline 5",
        # A script that is not named exactly pact_wait.py.
        "python3 /x/not_pact_wait.py --team t --task 1 --predicate h "
        "--deadline 5",
        "python3 /x/pact_wait.py.bak --team t --task 1 --predicate h "
        "--deadline 5",
        # A spaced path left UNQUOTED is not the emitted shape: the shell
        # word-splits it, so it cannot be the armed command — counted
        # (documented over-block lean).
        "python3 /opt/my plugins dir/pact_wait.py --team t --task 1 "
        "--predicate h --deadline 5",
        # A shell-wrapper invocation is a composition, not the bare wake:
        # counted (over-block is the deliberate direction — the wrapper
        # costs the lead one advisory, exemption would acquit a real job).
        "bash -c 'pact_wait.py --team t --task 1 --predicate h --deadline 5'",
        "sleep 300",
        None,
        123,
    ]
    assert all(is_wait_watcher_command(c) for c in exempt)
    assert not any(is_wait_watcher_command(c) for c in counted)


def _separator_variants():
    """Every single-space separator of the fullest admitted arm command (a
    cd prefix, an env assignment, the interpreter, the script, each flag
    and value, and the trailing 2>&1), found from the rendered command's
    own token boundaries rather than a hand-written list."""
    command = f"cd /repo && FOO=1 {_arm_command()} 2>&1"
    positions = [i for i, ch in enumerate(command) if ch == " "]
    return command, positions


def test_newline_at_every_separator_counts_and_tab_classifies():
    """A newline ends a shell command, so replacing ANY one separator with a
    newline makes a second job and must not classify; a tab is the same
    separator to the shell and must classify. A leading or trailing
    newline runs nothing and classifies."""
    from shared.turn_end_gate import is_wait_watcher_command

    command, positions = _separator_variants()
    assert is_wait_watcher_command(command)
    assert len(positions) >= 14, positions
    for i in positions:
        newline = command[:i] + "\n" + command[i + 1:]
        tab = command[:i] + "\t" + command[i + 1:]
        assert not is_wait_watcher_command(newline), repr(newline)
        assert is_wait_watcher_command(tab), repr(tab)
    assert is_wait_watcher_command("\n" + command)
    assert is_wait_watcher_command(command + "\n")
