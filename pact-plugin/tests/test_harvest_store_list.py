"""Which task stores the harvest reads in full, by the rule and the command that
Step 1 of the harvest skill gives, on real session folders. The arms of
`test_harvest_step3_exec.py` cover the Step 3 block that takes the result."""

import re
import subprocess

import pytest

import test_harvest_step3_exec as step3

_A, _B, _C = (f"{c * 8}-0000-4000-8000-000000000001" for c in "abc")
_TEAM_A, _TEAM_B, _TEAM_C, _LATER = "session-" + "a" * 8, "session-" + "b" * 8, "session-" + "c" * 8, "session-0e0e0e0e"


def _start(team, session_id, **more):
    return {"type": "session_start", "team": team, "session_id": session_id, **more}


def _moved(old, new):
    return {"type": "team_realigned", "from": old, "to": new}


@pytest.fixture
def folders(tmp_path):
    for session in (f"one/{_A}", f"two/{_A}", f"two/{_B}", f"one/{_C}"):
        (tmp_path / "pact-sessions" / session).mkdir(parents=True)
    return tmp_path


def _names_another_session(name, own_id, config_dir):
    """Run the shipped command for `name`; (another session's?, error?)."""
    command, = re.findall(r"`(find '\{config_dir\}/pact-sessions/' [^`]*! -name [^`]*)`", step3.SKILL_TEXT)
    for blank, value in (("{config_dir}", str(config_dir)), ("{session_id}", own_id),
                         ("XXXXXXXX", name.removeprefix("session-")[:8])):
        assert blank in command
        command = command.replace(blank, value)
    done = subprocess.run(["bash", "-c", command], capture_output=True, text=True, timeout=60)
    return bool(done.stdout or done.returncode), bool(done.returncode)


@pytest.mark.parametrize("name, own_id, another", [
    (_TEAM_B, _A, True), (_B, _A, True), (_TEAM_A, _A, False), (_A, _A, False),
    (_TEAM_A, _B, True), (_LATER, _A, False), ("session-bbbbbbb0", _A, False),
], ids=["other-project", "full-id", "own", "own-full-id", "recovery", "no-folder", "near"])
def test_the_command_finds_another_sessions_folder(folders, name, own_id, another):
    assert _names_another_session(name, own_id, folders) == (another, False)


def test_a_command_that_fails_leaves_the_name_out(folders):
    assert _names_another_session(_TEAM_B, _A, folders / "absent") == (True, True)


def _listed(journal, own_id, this, config_dir):
    """The stores Step 1 lists beside this one, by its rule and its command."""
    fields = {"team_realigned": ("from", "to"), "session_start": ("team", "saved_team", "session_id")}
    names, _ = step3.handoff_merge.safe_from_teams(
        [{"from": e.get(f)} for e in journal for f in fields.get(e["type"], ())], this)
    first = next(e["team"] for e in journal if e["type"] == "session_start")
    return [n for n in names if n == first
            or not _names_another_session(n, own_id, config_dir)[0]]


@pytest.mark.parametrize("own_id, this, journal, listed", [
    # A resume can leave a team that no `from` names.
    (_A, _LATER, [_start(_TEAM_A, _A), _moved(_TEAM_A, step3._MIDDLE), _moved(_TEAM_A, _LATER)],
     [_TEAM_A, _A, step3._MIDDLE]),
    # A moved into the team of B, which is alive, and out again.
    (_A, _LATER, [_start(_TEAM_A, _A), _moved(_TEAM_A, _TEAM_B), _moved(_TEAM_B, _LATER)],
     [_TEAM_A, _A]),
    # C began in A's team, after a /clear, and moved.
    (_C, _TEAM_C, [_start(_TEAM_A, _C, source="clear"), _moved(_TEAM_A, _TEAM_C)],
     [_TEAM_A, _C]),
], ids=["middle", "beside-a-live-session", "after-a-clear"])
def test_each_store_of_the_session_is_read_in_full_and_no_other(folders, own_id, this, journal, listed):
    """A listed store gives also a finished task that has no HANDOFF; of a store
    that is not listed only the file of a task that an event names is read."""
    quiet = {"owner": "auditor", "subject": "q", "metadata": {"audit_summary": "GREEN"}}
    names = {n for e in journal for n in (e.get("from"), e.get("to"), e.get("team")) if n} - {this}
    stores = {n: {"5": step3.task(sib=n), "6": quiet} for n in names}
    assert _listed(journal, own_id, this, folders) == listed
    census = {n: set(stores.get(n, ())) for n in listed}
    run = step3.Run([*journal, *(step3.ev("5", n) for n in names), step3.ev("6", handoff=step3._handoff("old"))],
              stores, this=this, realign=(), census=census)
    units = [(s, (m or {}).get("audit_summary"), (m or {}).get("sib")) for s, _, m in run.processed]
    for name in names:
        assert units.count((f"team={name}", None, name)) == 1
        assert units.count((f"team={name}", "GREEN", None)) == (name in listed)
        assert ((name, "6") in run.reads) == (name in listed)
