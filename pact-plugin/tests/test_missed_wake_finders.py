"""Behavioural pins for the lead-side finders and their ENTRY POINT.

Location: pact-plugin/tests/test_missed_wake_finders.py
Summary: pins `find_mutual_waits`, `find_unanchored_waits`,
         `build_unanchored_surface`, and that every finder in FINDERS is
         reached from `run_surface` — the registered entry point — rather
         than only from a test calling them directly.
Used by: the suite. No module-level sys.path.insert — path setup is
         conftest-owned; see tests/test_path_setup_pin.py.

🔴 WHY THE ENTRY-POINT ARMS EXIST, and it is the reason this file is not just
finder arms. Five non-vacuity arms were run against `find_unanchored_waits`
and all five called it DIRECTLY. **Every one would have passed with the caller
broken** — and the caller really was broken at one point, by a use-before-
assignment inside a bare `except Exception: pass`, which would have made the
alarm silently never fire while every finder arm stayed green. Testing a finder
is not testing that anything calls it.

STRUCTURAL REACHABILITY IS NOT ENOUGH ON ITS OWN AND IS PAIRED HERE
DELIBERATELY. An AST reachability check was measured earlier to PASS against
code that raises: the call is textually present, so the walk finds it, while
execution never arrives. Structure catches *nothing calls it*; behaviour
catches *the call is never reached*. Neither subsumes the other, so both are
below.

PROOF STANDARD FOR THIS FILE: revert-to-pre-fix mutation, never a total break.
Measured on a sibling surface — destroying a function killed nine pre-existing
arms while reverting it to the previous behaviour killed zero of 124.
"""

from __future__ import annotations

import ast
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import missed_wake_scan as mw
from fixtures.role_frames import captured_lead_userpromptsubmit_qualified

SOURCE = Path(__file__).resolve().parents[1] / "hooks" / "missed_wake_scan.py"
ENTRY_POINT = "run_surface"
FINDERS = ("find_stale_missed_wakes", "find_mutual_waits", "find_unanchored_waits",
           "find_stale_peer_waits")

AGED_MIN = 90     # past the 30-minute staleness threshold
FRESH_MIN = 2     # well inside it


def _ago(minutes: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()


def _task(task_id, owner, resolver="peer", since=AGED_MIN, anchor=None,
          status="in_progress") -> dict:
    wait = {"reason": "awaiting_blocker_resolution",
            "expected_resolver": resolver, "since": _ago(since)}
    if anchor is not None:
        wait["covers_since"] = _ago(anchor)
    return {"id": task_id, "owner": owner, "subject": "s", "status": status,
            "metadata": {"intentional_wait": wait}}


class TestMutualWaitsNeedsTwoDistinctPeersAndAge:
    """Two or more agents each waiting on a peer, none of them working.

    WHAT IT DETECTS IS A CANDIDATE, NOT A PROVEN CYCLE. `expected_resolver`
    records the KIND of resolver and never which one, so the task store cannot
    say X waits on Y and Y waits on X. Two agents independently waiting on a
    third looks identical from outside. Both are worth a look; only one is a
    deadlock, and the surface must not claim otherwise.
    """

    def test_two_distinct_peers_both_aged_are_DETECTED(self):
        assert mw.find_mutual_waits(
            [_task("1", "alice"), _task("2", "bob")]) != []

    def test_a_RESTAMPED_PAIR_is_still_detected(self):
        """🔴 THE CASE THIS ARC ACTUALLY HIT, and the reason the age gate reads
        the ANCHOR rather than `since`.

        Both waits were re-stamped two minutes ago and both anchors are ninety
        minutes old. Under a `since`-based gate this pair is ZERO stale and is
        never detected — and re-stamping is BOTH what makes a mutual wait
        dangerous and what makes it look fresh. A `since` gate therefore shows
        exactly the population that is fine and hides the one that is not.
        """
        pair = [_task("1", "alice", since=FRESH_MIN, anchor=AGED_MIN),
                _task("2", "bob", since=FRESH_MIN, anchor=AGED_MIN)]
        assert mw.find_mutual_waits(pair) != [], (
            "a re-stamped pair must still age via its ANCHOR; gating on "
            "`since` inverts the signal and hides every dangerous case"
        )

    def test_ONE_owner_holding_two_waits_is_not_a_cycle(self):
        """Needs two DISTINCT owners. One agent with two waits is idle, not
        deadlocked, and surfacing it would train the alarm to be ignored."""
        assert mw.find_mutual_waits(
            [_task("1", "alice"), _task("2", "alice")]) == []

    def test_a_peer_waiting_alongside_a_LEAD_waiter_is_not_a_cycle(self):
        assert mw.find_mutual_waits(
            [_task("1", "alice"), _task("2", "bob", resolver="lead")]) == []

    def test_two_peers_both_FRESH_are_not_detected(self):
        """The age gate, from the other side — without this the aged arm could
        pass on an implementation that detects any two peers at all."""
        assert mw.find_mutual_waits(
            [_task("1", "alice", since=FRESH_MIN),
             _task("2", "bob", since=FRESH_MIN)]) == []

    def test_a_NON_STRING_owner_is_not_counted_and_does_not_raise(self):
        """An owner that is not a string is not an agent. It must not count
        toward the two distinct owners, and it must not raise: this finder runs
        outside any try in `run_surface`, where one raise drops every surface."""
        odd = _task("1", "alice")
        odd["owner"] = ["x"]
        try:
            found = mw.find_mutual_waits([odd, _task("2", "carol")])
        except Exception as exc:
            pytest.fail("a non-string owner made find_mutual_waits raise %r" % (exc,))
        assert found == [], (
            "only one real owner is waiting, so this is not a mutual wait: %r" % (found,)
        )

    def test_CHARACTERIZATION_a_user_resolver_cycle_is_INVISIBLE(self):
        """🔴 THIS ARM PINS A KNOWN LIMITATION, NOT A REQUIREMENT.

        `user` and `external` are not task-store entities, so a cycle running
        through the human cannot be REPRESENTED here — it is not that such
        cycles are rare, it is that this instrument has no way to see them. An
        empty result must never be read as "no deadlock".

        IF YOU HAVE TAUGHT THE DETECTOR TO SEE USER CYCLES, DELETE THIS ARM.
        Its reddening is the fix landing, not a regression you caused. It is
        pinned rather than left in prose because a documented blind spot with
        no arm is what this codebase has repeatedly watched evaporate — the
        `covers_since` contract lives in a skill file and nothing enforces it.
        """
        both_user = [_task("1", "alice", resolver="user"),
                     _task("2", "bob", resolver="user")]
        assert mw.find_mutual_waits(both_user) == [], (
            "KNOWN LIMITATION, pinned deliberately: `expected_resolver` records "
            "the KIND of resolver, so user/external cycles cannot be "
            "represented. If this now returns a detection, the instrument has "
            "been extended — DELETE THIS ARM rather than restoring the old "
            "behaviour. Its failure is the improvement landing."
        )


@pytest.fixture
def registry(tmp_path, monkeypatch):
    """A real team-scoped registry on disk, returning a seeder.

    Not a mock of the loader: the finder reaches the registry through the same
    team-path resolution production uses, so a seam regression reddens here.
    """
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    team = "finder-team"
    (tmp_path / "teams" / team).mkdir(parents=True)
    path = tmp_path / "teams" / team / "background_work.json"

    def seed(launched_minutes_ago):
        if launched_minutes_ago is None:
            path.write_text(json.dumps({"records": []}))
            return team
        path.write_text(json.dumps({"records": [{
            "agent_name": "alice", "session_id": "s", "task_ids": ["7"],
            "registered_at": _ago(launched_minutes_ago)}]}))
        return team

    return seed


class TestUnanchoredWaitsGateOnACoveredRecord:
    """The surface fires only where the missing anchor has actually DECIDED
    something — i.e. where a record exists that the fallback covers.

    An unanchored wait still works; what is missing is the field pinning
    WHICH launches it covers. Agents write that field on every SET, so its
    absence means the wait predates the field, came from an older instruction
    or a template that omits it, or lost the field on a re-SET. With no covered
    record there is nothing for the absence to have affected and nothing to
    tell the lead.
    """

    def test_an_unanchored_wait_covering_a_record_FIRES(self, registry):
        team = registry(100)
        assert mw.find_unanchored_waits([_task("7", "alice")], team) != []

    def test_an_ANCHORED_wait_is_silent(self, registry):
        team = registry(100)
        assert mw.find_unanchored_waits(
            [_task("7", "alice", anchor=AGED_MIN)], team) == []

    def test_an_unanchored_wait_covering_NOTHING_is_silent(self, registry):
        """The gate is a COVERED record, not mere absence of an anchor. The
        launch here is more recent than the wait, so the fallback does not
        reach it and the absence has decided nothing."""
        team = registry(10)
        assert mw.find_unanchored_waits([_task("7", "alice")], team) == []

    def test_a_FRESH_TEAM_with_no_records_is_silent(self, registry):
        """Silence here is the GENERAL RULE with an empty record set, not a
        special case — and an integration arm depends on it.

        🔴 ITS SILENCE IS OVER-DETERMINED, AND SAYING SO IS THE POINT.
        MEASURED: two independent mechanisms produce it — the `if not records`
        early return, and the covered-record gate downstream (with no records,
        nothing is covered). Reverting EITHER alone leaves this arm GREEN;
        only the COMBINED revert reddens it. So this arm does not pin either
        mechanism on its own and must not be read as doing so — the sibling
        arm above is what pins the covered-record gate specifically.

        What it does pin is the OUTCOME a fresh team must see, which is worth
        having because an integration arm depends on that silence and because
        both mechanisms would have to go for it to break. An earlier draft of
        this docstring claimed it reddens when absence-of-anchor becomes
        sufficient; measured, it does not, and the claim is corrected rather
        than removed so the next reader knows the difference was checked.
        """
        team = registry(None)
        assert mw.find_unanchored_waits([_task("7", "alice")], team) == []

    def test_the_surface_renders_and_names_the_FALLBACK_ANCHOR(self, registry):
        team = registry(100)
        rows = mw.find_unanchored_waits([_task("7", "alice")], team)
        surface = mw.build_unanchored_surface(rows)
        assert surface is not None and "FALLBACK ANCHOR" in surface

    def test_no_rows_render_NOTHING(self, registry):
        """Paired with the arm above so neither passes on a builder that always
        returns a string."""
        assert mw.build_unanchored_surface([]) is None


@pytest.fixture(scope="module")
def tree() -> ast.Module:
    """Module-scoped, and a plain function rather than a class instance method:
    a class-scoped fixture defined as a method is deprecated and would add a
    third PytestRemovedIn10Warning to the suite's standing two."""
    return ast.parse(SOURCE.read_text(encoding="utf-8"))


class TestBothFindersAreReachedFromTheRegisteredEntryPoint:
    """STRUCTURE AND BEHAVIOUR, PAIRED — neither is sufficient alone."""

    @pytest.mark.parametrize("finder", FINDERS)
    def test_STRUCTURAL_each_finder_is_called_from_run_surface(self, tree, finder):
        """Catches a finder being ORPHANED — no caller at all.

        Does NOT catch the call being unreachable at runtime: an AST walk finds
        a call that a raise above it never arrives at. The behavioural arm
        below is what covers that, and removing either leaves a real hole.
        """
        entry = next(n for n in tree.body
                     if isinstance(n, ast.FunctionDef) and n.name == ENTRY_POINT)
        called = {n.func.id for n in ast.walk(entry)
                  if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
        assert finder in called, (
            f"{finder} is no longer called from {ENTRY_POINT}; a finder nothing "
            "reaches is an alarm that cannot fire, however green its own arms are"
        )

    def test_BEHAVIOURAL_run_surface_actually_produces_the_unanchored_text(
        self, registry, monkeypatch
    ):
        """The arm that a raise inside `run_surface` would redden and the
        structural one would not.

        Drives the registered entry point with a lead frame and asserts the
        composed output, so a use-before-assignment swallowed by the bare
        `except` — which really happened — cannot present as correct silence.
        """
        team = registry(100)
        task = _task("7", "alice")
        monkeypatch.setattr(mw, "get_task_list", lambda: [task])
        monkeypatch.setattr(mw, "read_events", lambda et: [])
        monkeypatch.setattr(mw, "append_event", lambda e: True)
        monkeypatch.setattr(mw, "get_journal_path", lambda: "/tmp/fake.jsonl")
        from shared import pact_context
        monkeypatch.setattr(pact_context, "get_team_name", lambda: team)

        out = mw.run_surface(captured_lead_userpromptsubmit_qualified())
        assert out is not None and "FALLBACK ANCHOR" in out, (
            "the unanchored alarm did not reach the lead from the registered "
            "entry point. A finder arm cannot see this: the finder works and "
            "nothing calls it, or the call is never reached."
        )


class TestTheMutualWaitSurfaceReachesTheLead:
    """The mutual-wait alarm, driven through the registered entry point.

    The structural arm sees the finder CALLED. It cannot see the finder's
    result dropped before it reaches the output, and it cannot see a raise
    that stops the call being reached. Only the composed text shows either.
    """

    @pytest.fixture
    def surface(self, tmp_path, monkeypatch):
        """Run `run_surface` as a lead on a given task list.

        No team name, so the registry-backed alarms stay out of the output and
        nothing reads a config root outside tmp_path. The journal is stubbed so
        no alarm can write anywhere.
        """
        from shared import pact_context

        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
        monkeypatch.setattr(pact_context, "get_team_name", lambda: None)
        monkeypatch.setattr(mw, "read_events", lambda et: [])
        monkeypatch.setattr(mw, "append_event", lambda e: True)
        monkeypatch.setattr(mw, "get_journal_path", lambda: str(tmp_path / "journal.jsonl"))

        def run(tasks):
            monkeypatch.setattr(mw, "get_task_list", lambda: tasks)
            return mw.run_surface(captured_lead_userpromptsubmit_qualified()) or ""

        return run

    def test_an_aged_peer_pair_reaches_the_lead_as_a_MUTUAL_WAIT(self, surface):
        out = surface([_task("1", "alice"), _task("2", "bob")])
        assert "POSSIBLE MUTUAL WAIT" in out, (
            "two distinct agents each idling on a peer past the threshold did "
            "not reach the lead. A finder can be called and its result still "
            "dropped, and only the output shows that: %r" % (out,)
        )
        assert "- Task #1 (alice" in out and "- Task #2 (bob" in out, out

    def test_a_FRESH_peer_pair_does_not_reach_the_lead(self, surface):
        """Paired with the arm above, so neither passes on an entry point that
        prints the header for any two peers. Both anchors are fresh: a fresh
        `since` over an old `covers_since` still reads stale, by design."""
        out = surface([_task("1", "alice", since=FRESH_MIN, anchor=FRESH_MIN),
                       _task("2", "bob", since=FRESH_MIN, anchor=FRESH_MIN)])
        assert "POSSIBLE MUTUAL WAIT" not in out, out

    def test_a_task_with_NON_DICT_metadata_does_not_blank_the_surface(self, surface):
        """The finder runs outside any try in `run_surface`, so a malformed task
        that raises there drops every lead surface, not only this one."""
        malformed = {"id": "3", "status": "in_progress", "owner": "carol",
                     "metadata": ["not", "a", "dict"]}
        try:
            out = surface([_task("1", "alice"), _task("2", "bob"), malformed])
        except Exception as exc:
            pytest.fail("a task whose metadata is not a dict made run_surface "
                        "raise %r, which drops every lead surface" % (exc,))
        assert "POSSIBLE MUTUAL WAIT" in out, (
            "one task whose metadata is not a dict blanked the mutual-wait "
            "surface, so a single malformed task hid the lead's alarm for a "
            "real aged peer pair: %r" % (out,)
        )


def _peer_wait(task_id, owner, since=AGED_MIN, reason="awaiting_peer_response",
               status="in_progress") -> dict:
    wait = {"reason": reason, "expected_resolver": "peer", "since": _ago(since),
            "covers_since": _ago(since)}
    return {"id": task_id, "owner": owner, "subject": "s", "status": status,
            "metadata": {"intentional_wait": wait}}


class TestSinglePeerWaitReachesTheLead:
    """A single teammate blocked on a peer's answer. It sent the lead its
    question and never re-sends, and an idle teammate cannot self-wake, so a
    question the lead missed leaves the wait stale with nothing else to surface
    it: find_mutual_waits needs two or more owners."""

    @pytest.fixture
    def fire(self, monkeypatch, tmp_path):
        from shared import pact_context

        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
        monkeypatch.setattr(pact_context, "get_team_name", lambda: None)
        journal = []
        monkeypatch.setattr(
            mw, "read_events",
            lambda et: [e for e in journal if e.get("type") == et])
        monkeypatch.setattr(mw, "append_event", lambda e: journal.append(e) or True)
        monkeypatch.setattr(mw, "get_journal_path", lambda: str(tmp_path / "j.jsonl"))

        def run(tasks):
            monkeypatch.setattr(mw, "get_task_list", lambda: tasks)
            return mw.run_surface(captured_lead_userpromptsubmit_qualified()) or ""

        run.journal = journal
        return run

    def test_a_single_stale_peer_wait_surfaces_once(self, fire):
        tasks = [_peer_wait("7", "alice")]
        out = fire(tasks)
        assert "PACT peer-wait alarm" in out, out
        assert out.count("- Task #7 (alice") == 1, out
        fire(tasks)  # a second prompt re-shows the surface but records nothing new
        events = [e for e in fire.journal if e.get("type") == "missed_wake"]
        assert len(events) == 1, events
        assert events[0].get("reason") == "awaiting_peer_response", events

    def test_a_RESET_wait_writes_one_record_keyed_on_its_anchor(self, fire):
        """A blocked teammate re-SETs `since` on every wake; the anchor stays.
        Two runs with one covers_since and two different `since` values are
        one wait, so they write one journal record, keyed on the anchor."""
        anchor = _ago(AGED_MIN)

        def restamped(minutes):
            task = _peer_wait("7", "alice", since=minutes)
            task["metadata"]["intentional_wait"]["covers_since"] = anchor
            return task

        assert "PACT peer-wait alarm" in fire([restamped(2)])
        assert "PACT peer-wait alarm" in fire([restamped(1)])
        events = [e for e in fire.journal if e.get("type") == "missed_wake"]
        assert len(events) == 1, events
        assert events[0].get("since") == anchor, events

    def test_a_fresh_peer_wait_does_not_surface(self, fire):
        out = fire([_peer_wait("7", "alice", since=FRESH_MIN)])
        assert "PACT peer-wait alarm" not in out, out

    def test_a_task_in_a_mutual_set_is_not_double_reported(self, fire):
        """A mutual-set task is reported once, inside the mutual surface, and
        that surface still sends the lead to the teammate's question: it must
        not say nobody is waiting on the lead."""
        tasks = [_peer_wait("7", "alice"), _peer_wait("8", "bob")]
        out = fire(tasks)
        assert "POSSIBLE MUTUAL WAIT" in out, out
        assert "PACT peer-wait alarm" not in out, out
        assert out.count("- Task #7 (alice") == 1, out
        assert "Nobody here is waiting on you" not in out, out
        assert "- Task #7 (alice: s) — sent you a `question:`" in out, out
        assert "answer it or route it" in out, out
        mutual = mw.find_mutual_waits(tasks)
        assert mw.find_stale_peer_waits(tasks, mutual=mutual) == []

    def test_a_SECOND_wait_of_a_mutual_owner_surfaces_once(self, fire):
        """Exclusion is by task, not owner: alice's paired wait stays with the
        mutual surface, and her other stale peer wait, which the pair does not
        list, is surfaced once and recorded once. #10's expected_resolver=lead
        on awaiting_peer_response is a question asked of the lead itself (the
        skill's waiting rule): find_mutual_waits does not list it, and the
        per-task exclusion lets it still reach the single alarm."""
        other = _peer_wait("10", "alice")
        other["metadata"]["intentional_wait"]["expected_resolver"] = "lead"
        tasks = [_peer_wait("7", "alice"), _peer_wait("8", "bob"), other]
        mutual = mw.find_mutual_waits(tasks)
        assert other not in mutual, mutual
        assert mw.find_stale_peer_waits(tasks, mutual=mutual) == [other]
        out = fire(tasks)
        assert "POSSIBLE MUTUAL WAIT" in out and "PACT peer-wait alarm" in out, out
        assert out.count("#10 (alice") == 1 and out.count("#7 (alice") == 1, out
        fire(tasks)
        events = [e for e in fire.journal if e.get("type") == "missed_wake"]
        assert sorted(e["task_id"] for e in events) == ["10", "7", "8"], events

    def test_an_INT_id_mutual_task_stays_off_the_single_alarm(self):
        """Exclusion matches str(id), so an int-id task in the mutual set, or an
        equal copy of it, is not on the single alarm; a task outside the set is."""
        import copy

        pair = [_peer_wait(7, "alice"), _peer_wait(8, "bob")]
        other = _peer_wait(10, "carol")
        other["metadata"]["intentional_wait"]["expected_resolver"] = "lead"
        tasks = pair + [other]
        mutual = mw.find_mutual_waits(tasks)
        assert [t["id"] for t in mutual] == [7, 8], mutual
        assert mw.find_stale_peer_waits(tasks, mutual=mutual) == [other]
        copies = copy.deepcopy(mutual)
        assert mw.find_stale_peer_waits(tasks, mutual=copies) == [other]

    def test_mutual_askers_write_one_record_each_and_none_on_a_rerun(self, fire):
        """Every stale peer wait writes one record, including teammates the
        mutual surface names rather than the single peer-wait surface."""
        tasks = [_peer_wait("7", "alice"), _peer_wait("8", "bob")]
        out = fire(tasks)
        assert "POSSIBLE MUTUAL WAIT" in out, out
        events = [e for e in fire.journal if e.get("type") == "missed_wake"]
        assert sorted(e["task_id"] for e in events) == ["7", "8"], events
        assert {e.get("reason") for e in events} == {"awaiting_peer_response"}, events
        fire(tasks)
        assert len([e for e in fire.journal if e.get("type") == "missed_wake"]) == 2

    def test_ONE_asker_beside_another_peer_resolver_is_marked(self, fire):
        """One teammate asked the lead; the other waits on a peer for another
        reason. The asker is marked and the lead is told to answer or route it;
        only the other one is described as unable to resolve itself."""
        tasks = [_peer_wait("7", "alice"),
                 _peer_wait("8", "bob", reason="awaiting_blocker_resolution")]
        out = fire(tasks)
        assert "- Task #7 (alice: s) — sent you a `question:`" in out, out
        assert "- Task #8 (bob: s)\n" in out, out
        assert "answer it or route it" in out, out
        assert "Nobody here is waiting on you" not in out, out
        assert "The others will not resolve themselves" in out, out
        events = [e for e in fire.journal if e.get("type") == "missed_wake"]
        assert [e["task_id"] for e in events] == ["7"], events

    def test_when_EVERY_listed_task_asked_there_are_no_others(self, fire):
        out = fire([_peer_wait("7", "alice"), _peer_wait("8", "bob")])
        assert "answer it or route it" in out, out
        assert "The others" not in out, out

    def test_an_UNHASHABLE_journal_event_does_not_suppress_the_others(self, fire):
        """One journal event with an unhashable task_id is skipped; the valid
        record beside it still dedups, and a new wait still records."""
        seven, eight = _peer_wait("7", "alice"), _peer_wait("8", "bob", since=80)
        anchor = seven["metadata"]["intentional_wait"]["covers_since"]
        fire.journal.extend([
            {"type": "missed_wake", "task_id": ["x"], "agent": "z", "since": "s"},
            {"type": "missed_wake", "task_id": "7", "agent": "alice",
             "since": anchor, "reason": "awaiting_peer_response"},
        ])
        fire([seven, eight])
        peer = [e for e in fire.journal if e.get("reason") == "awaiting_peer_response"]
        assert sorted(e["task_id"] for e in peer) == ["7", "8"], fire.journal

    def test_a_RAISING_record_does_not_stop_the_later_ones(self, fire, monkeypatch):
        """Each record is written in its own try: the first append raising
        leaves the second record written."""
        calls = []

        def flaky(event):
            calls.append(event)
            if len(calls) == 1:
                raise OSError("disk full")
            fire.journal.append(event)
            return True

        monkeypatch.setattr(mw, "append_event", flaky)
        fire([_peer_wait("7", "alice"), _peer_wait("8", "bob")])
        assert len(calls) == 2, calls
        written = [e for e in fire.journal if e.get("type") == "missed_wake"]
        assert len(written) == 1, written

    def test_a_mutual_set_with_no_question_keeps_the_nobody_waiting_line(self, fire):
        """Peer waits on another reason never sent the lead a question."""
        tasks = [_peer_wait("7", "alice", reason="awaiting_blocker_resolution"),
                 _peer_wait("8", "bob", reason="awaiting_blocker_resolution")]
        out = fire(tasks)
        assert "Nobody here is waiting on you" in out, out
        assert "sent you a `question:`" not in out, out

    @pytest.mark.parametrize("bad_owner", [["x"], {"k": 1}])
    def test_an_unhashable_owner_does_not_blank_the_lead_surfaces(self, fire, bad_owner):
        """find_mutual_waits returns every aged peer task, whatever its owner,
        and run_surface calls the single finder outside any try. An unhashable
        owner there must not drop the mutual or the lead-completion surface."""
        lead_wait = _peer_wait("9", "carol", reason="awaiting_lead_completion")
        lead_wait["metadata"]["intentional_wait"]["expected_resolver"] = "lead"
        tasks = [_peer_wait("7", "alice"), _peer_wait("8", "bob"),
                 _peer_wait("3", bad_owner), lead_wait]
        try:
            out = fire(tasks)
        except Exception as exc:
            pytest.fail("an unhashable owner made run_surface raise %r" % (exc,))
        assert "POSSIBLE MUTUAL WAIT" in out, out
        assert "PACT missed-wake alarm" in out, out

    def test_a_lead_record_does_not_suppress_a_peer_record_with_the_same_since(self, fire):
        """The dedup key carries the reason, so two alarms on one task that
        share a `since` string each write their own record."""
        task = _peer_wait("7", "alice")
        since = task["metadata"]["intentional_wait"]["covers_since"]
        fire.journal.append({"type": "missed_wake", "task_id": "7", "agent": "alice",
                             "since": since, "reason": "awaiting_lead_completion"})
        fire([task])
        peer = [e for e in fire.journal if e.get("reason") == "awaiting_peer_response"]
        assert len(peer) == 1, fire.journal

    def test_a_reasonless_record_still_dedups_a_lead_completion_wait(self, fire):
        """Records written before the reason joined the key carry no reason;
        they were all lead-completion records and must still dedup one."""
        task = _peer_wait("9", "carol", reason="awaiting_lead_completion")
        task["metadata"]["intentional_wait"]["expected_resolver"] = "lead"
        since = task["metadata"]["intentional_wait"]["since"]
        fire.journal.append({"type": "missed_wake", "task_id": "9", "agent": "carol",
                             "since": since})
        assert "PACT missed-wake alarm" in fire([task])
        assert len([e for e in fire.journal if e.get("type") == "missed_wake"]) == 1, fire.journal

    def test_a_non_peer_reason_is_ignored(self, fire):
        out = fire([_peer_wait("7", "alice", reason="awaiting_blocker_resolution")])
        assert "PACT peer-wait alarm" not in out, out
        assert mw.find_stale_peer_waits(
            [_peer_wait("7", "alice", reason="awaiting_lead_completion")]) == []

    def test_a_malformed_task_does_not_raise(self):
        malformed = {"id": "3", "status": "in_progress", "owner": "carol",
                     "metadata": ["not", "a", "dict"]}
        assert mw.find_stale_peer_waits([malformed, None, "x"]) == []



NOW = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)


def _peer_wait_at(task_id, owner, age, since=None):
    """A peer wait aged exactly `age` before NOW. `since` overrides the
    stamp, for malformed values; covers_since always equals since."""
    stamp = since if since is not None else (NOW - age).isoformat()
    wait = {"reason": "awaiting_peer_response", "expected_resolver": "peer",
            "since": stamp, "covers_since": stamp}
    return {"id": task_id, "owner": owner, "subject": "s",
            "status": "in_progress", "metadata": {"intentional_wait": wait}}


class TestSinglePeerWaitAdversarial:
    """Edges of the single-peer-wait alarm. Every arm passes a fixed clock, so
    the threshold is hit exactly, not raced against the wall clock."""

    @pytest.mark.parametrize("resolver, alarms", [
        ("peer", True), ("lead", True),
        ("user", False), ("external", False), ("other", False), (None, False)])
    def test_only_a_question_resolver_reaches_the_single_alarm(
            self, resolver, alarms):
        """A question: wait resolves by peer or lead. A wait on the same reason
        resolved by the user or an external party sent the lead no question,
        so the alarm stays off; a missing resolver is not a well-formed wait."""
        task = _peer_wait_at("7", "alice", timedelta(minutes=90))
        wait = task["metadata"]["intentional_wait"]
        if resolver is None:
            del wait["expected_resolver"]
        else:
            wait["expected_resolver"] = resolver
        found = mw.find_stale_peer_waits([task], mutual=[], now=NOW)
        assert (task in found) is alarms, found

    @pytest.fixture
    def fire(self, monkeypatch, tmp_path):
        from shared import pact_context

        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
        monkeypatch.setattr(pact_context, "get_team_name", lambda: None)
        journal = []
        monkeypatch.setattr(
            mw, "read_events",
            lambda et: [e for e in journal if e.get("type") == et])
        monkeypatch.setattr(mw, "append_event", lambda e: journal.append(e) or True)
        monkeypatch.setattr(mw, "get_journal_path", lambda: str(tmp_path / "j.jsonl"))

        def run(tasks):
            monkeypatch.setattr(mw, "get_task_list", lambda: tasks)
            return mw.run_surface(
                captured_lead_userpromptsubmit_qualified(), now=NOW) or ""

        run.journal = journal
        run.monkeypatch = monkeypatch
        return run

    def test_a_wait_aged_EXACTLY_the_threshold_is_stale(self):
        """wait_stale compares age >= threshold, so the boundary minute fires."""
        at = _peer_wait_at("7", "alice", timedelta(minutes=30))
        assert mw.find_stale_peer_waits([at], now=NOW) == [at]

    def test_a_wait_one_second_UNDER_the_threshold_is_not_stale(self):
        under = _peer_wait_at("7", "alice", timedelta(minutes=30) - timedelta(seconds=1))
        assert mw.find_stale_peer_waits([under], now=NOW) == []

    def test_a_MALFORMED_since_is_skipped_without_raising(self, fire):
        """validate_wait rejects an unparseable since before any age check, so
        the wait is not surfaced and the other alarms still render."""
        bad = _peer_wait_at("7", "alice", None, since="not-a-time")
        good = _peer_wait_at("9", "dave", timedelta(minutes=90))
        assert mw.find_stale_peer_waits([bad], now=NOW) == []
        out = fire([bad, good])
        assert "- Task #9 (dave" in out, out
        assert "#7 (alice" not in out, out

    def test_exclusion_is_PER_TASK_not_all_or_nothing(self):
        """Only tasks the mutual list names are excluded: with alice's #7 and
        bob's #8 listed, carol's aged #9 still comes back."""
        old = timedelta(minutes=90)
        tasks = [_peer_wait_at("7", "alice", old), _peer_wait_at("8", "bob", old),
                 _peer_wait_at("9", "carol", old)]
        pair = tasks[:2]
        single = mw.find_stale_peer_waits(tasks, mutual=pair, now=NOW)
        assert [t["owner"] for t in single] == ["carol"], single

    def test_a_MUTUAL_task_is_reported_once_through_run_surface(self, fire):
        old = timedelta(minutes=90)
        out = fire([_peer_wait_at("7", "alice", old), _peer_wait_at("8", "bob", old)])
        assert out.count("#7 (alice") == 1 and out.count("#8 (bob") == 1, out
        assert "PACT peer-wait alarm" not in out, out

    def test_DEDUP_two_runs_one_event_and_a_new_anchor_records_a_second(self, fire):
        """The peer record is keyed on the wait's anchor: a second scan of the
        same wait records nothing, and a wait with a new covers_since is a new
        wait and records a fresh event."""
        first = _peer_wait_at("7", "alice", timedelta(minutes=90))
        fire([first])
        fire([first])
        events = [e for e in fire.journal if e.get("type") == "missed_wake"]
        assert len(events) == 1, events
        new_anchor = _peer_wait_at("7", "alice", timedelta(minutes=45))
        fire([new_anchor])
        events = [e for e in fire.journal if e.get("type") == "missed_wake"]
        assert len(events) == 2, events
        assert {e.get("reason") for e in events} == {"awaiting_peer_response"}

    def test_a_RESTAMPED_wait_ages_from_covers_since(self):
        """A teammate woken without its answer re-SETs a fresh since and
        carries covers_since forward; the alarm must still fire."""
        restamped = _peer_wait_at("7", "alice", timedelta(minutes=2))
        restamped["metadata"]["intentional_wait"]["covers_since"] = (
            NOW - timedelta(minutes=90)).isoformat()
        assert mw.find_stale_peer_waits([restamped], now=NOW) == [restamped]

    def test_a_FRESH_anchor_over_an_old_since_is_not_stale(self):
        """The anchor, not since, decides: an old since under a fresh
        covers_since does not fire."""
        wait = _peer_wait_at("7", "alice", timedelta(minutes=90))
        wait["metadata"]["intentional_wait"]["covers_since"] = (
            NOW - timedelta(minutes=2)).isoformat()
        assert mw.find_stale_peer_waits([wait], now=NOW) == []

    @pytest.mark.parametrize("anchor", [None, "not-a-time"], ids=["absent", "malformed"])
    def test_an_absent_or_malformed_anchor_falls_back_to_since(self, anchor):
        wait = _peer_wait_at("7", "alice", timedelta(minutes=90))
        iw = wait["metadata"]["intentional_wait"]
        if anchor is None:
            del iw["covers_since"]
        else:
            iw["covers_since"] = anchor
        assert mw.find_stale_peer_waits([wait], now=NOW) == [wait]

    def test_the_surface_tells_the_lead_to_ANSWER_OR_ROUTE(self, fire):
        out = fire([_peer_wait_at("7", "alice", timedelta(minutes=90))])
        assert "then answer it or route it to a teammate who can" in out, out
        assert "- Task #7 (alice: s) — idle ~90min on awaiting_peer_response" in out, out


    @staticmethod
    def _lead_wait_at(task_id, owner, age):
        stamp = (NOW - age).isoformat()
        wait = {"reason": "awaiting_lead_completion", "expected_resolver": "lead",
                "since": stamp, "covers_since": stamp}
        return {"id": task_id, "owner": owner, "subject": "s",
                "status": "in_progress", "metadata": {"intentional_wait": wait}}

    def test_an_UNHASHABLE_owner_in_the_mutual_set_does_not_blank_the_surface(self, fire):
        """A list owner rides into the mutual result (only string owners are
        counted toward the pair) and must not raise when the single-wait finder
        builds its exclusion set: every other alarm still reaches the lead."""
        old = timedelta(minutes=90)
        odd = _peer_wait_at("9", ["x"], old)
        tasks = [_peer_wait_at("7", "alice", old), _peer_wait_at("8", "bob", old),
                 odd, self._lead_wait_at("4", "carol", old)]
        mutual = mw.find_mutual_waits(tasks, now=NOW)
        assert odd in mutual, mutual
        assert mw.find_stale_peer_waits(tasks, mutual=mutual, now=NOW) is not None
        out = fire(tasks)
        assert "PACT missed-wake alarm" in out and "#4 (carol" in out, out
        assert "POSSIBLE MUTUAL WAIT" in out, out

    def test_MUTUAL_peer_waiters_keep_answer_or_route(self, fire):
        """Each mutual owner sent the lead its blocked question, so the lead is
        what they wait on: the surface tells the lead to answer or route and
        never says nobody is waiting on it."""
        old = timedelta(minutes=90)
        out = fire([_peer_wait_at("7", "alice", old), _peer_wait_at("8", "bob", old)])
        assert "POSSIBLE MUTUAL WAIT" in out, out
        assert "answer it or route it to a teammate who can" in out, out
        assert "Nobody here is waiting on you" not in out, out

    def test_a_LEAD_record_with_the_same_since_does_not_suppress_the_peer_record(self, fire):
        """The dedup key carries the reason: a missed_wake record for the same
        task and since under awaiting_lead_completion is a different record."""
        wait = _peer_wait_at("7", "alice", timedelta(minutes=90))
        anchor = wait["metadata"]["intentional_wait"]["covers_since"]
        fire.journal.append({"type": "missed_wake", "task_id": "7", "since": anchor,
                             "reason": "awaiting_lead_completion"})
        fire([wait])
        peer = [e for e in fire.journal if e.get("type") == "missed_wake"
                and e.get("reason") == "awaiting_peer_response"]
        assert len(peer) == 1, fire.journal

    def test_a_LEGACY_record_without_reason_counts_as_a_lead_record(self, fire):
        """A record written before reason was recorded is a lead-completion
        record: it still dedups the lead alarm and does not suppress a peer
        record with the same task and since."""
        lead = self._lead_wait_at("4", "carol", timedelta(minutes=90))
        lead_since = lead["metadata"]["intentional_wait"]["since"]
        peer = _peer_wait_at("7", "alice", timedelta(minutes=90))
        peer_anchor = peer["metadata"]["intentional_wait"]["covers_since"]
        fire.journal.extend([
            {"type": "missed_wake", "task_id": "4", "since": lead_since},
            {"type": "missed_wake", "task_id": "7", "since": peer_anchor},
        ])
        fire([lead, peer])
        new = fire.journal[2:]
        assert [e for e in new if e.get("task_id") == "4"] == [], new
        assert [e.get("reason") for e in new if e.get("task_id") == "7"] == [
            "awaiting_peer_response"], new


    def _records(self, journal):
        return [e for e in journal if e.get("type") == "missed_wake"]

    def test_MUTUAL_peer_waiters_each_write_ONE_record_across_runs(self, fire):
        """A mutual pair that asked the lead leaves a forensic record per
        waiter, keyed on its anchor, and a second scan adds nothing."""
        old = timedelta(minutes=90)
        pair = [_peer_wait_at("7", "alice", old), _peer_wait_at("8", "bob", old)]
        assert "POSSIBLE MUTUAL WAIT" in fire(pair)
        fire(pair)
        records = self._records(fire.journal)
        assert sorted(e.get("task_id") for e in records) == ["7", "8"], records
        assert {e.get("reason") for e in records} == {"awaiting_peer_response"}
        anchor = pair[0]["metadata"]["intentional_wait"]["covers_since"]
        assert records[0].get("since") == anchor, records

    def test_MUTUAL_waiters_on_ANOTHER_reason_write_no_record(self, fire):
        """Only a waiter that sent the lead a question is a stale peer wait."""
        old = timedelta(minutes=90)
        pair = [_peer_wait_at("7", "alice", old), _peer_wait_at("8", "bob", old)]
        for task in pair:
            task["metadata"]["intentional_wait"]["reason"] = "awaiting_blocker_resolution"
        assert "POSSIBLE MUTUAL WAIT" in fire(pair)
        assert self._records(fire.journal) == [], fire.journal

    def test_a_MUTUAL_waiter_left_SINGLE_does_not_write_a_second_record(self, fire):
        """The mutual record and the single record share one key, so a pair
        that breaks up leaves the remaining waiter with its one record."""
        old = timedelta(minutes=90)
        alice = _peer_wait_at("7", "alice", old)
        fire([alice, _peer_wait_at("8", "bob", old)])
        assert "PACT peer-wait alarm" in fire([alice])
        records = [e for e in self._records(fire.journal) if e.get("task_id") == "7"]
        assert len(records) == 1, fire.journal

    def test_an_ALL_MARKED_mutual_set_has_no_OTHERS_sentence(self, fire):
        old = timedelta(minutes=90)
        out = fire([_peer_wait_at("7", "alice", old), _peer_wait_at("8", "bob", old)])
        assert "sent you a `question:`" in out, out
        assert "The others will not resolve themselves" not in out, out

    def test_a_MIXED_mutual_set_keeps_the_OTHERS_sentence(self, fire):
        old = timedelta(minutes=90)
        other = _peer_wait_at("8", "bob", old)
        other["metadata"]["intentional_wait"]["reason"] = "awaiting_blocker_resolution"
        out = fire([_peer_wait_at("7", "alice", old), other])
        assert "- Task #7 (alice: s) — sent you a `question:`" in out, out
        assert "- Task #8 (bob: s)\n" in out, out
        assert "The others will not resolve themselves" in out, out


    def test_a_MUTUAL_record_is_keyed_on_covers_since_and_a_reset_writes_none(self, fire):
        """A mutual waiter whose since was re-stamped is still one wait: its
        record carries covers_since, and a later re-SET adds nothing."""
        old, anchor = timedelta(minutes=90), (NOW - timedelta(minutes=90)).isoformat()

        def pair(stamp_minutes):
            tasks = [_peer_wait_at("7", "alice", old), _peer_wait_at("8", "bob", old)]
            for task in tasks:
                wait = task["metadata"]["intentional_wait"]
                wait["since"] = (NOW - timedelta(minutes=stamp_minutes)).isoformat()
                wait["covers_since"] = anchor
            return tasks

        assert "POSSIBLE MUTUAL WAIT" in fire(pair(40))
        fire(pair(35))
        records = self._records(fire.journal)
        assert len(records) == 2, records
        assert {e.get("since") for e in records} == {anchor}, records


    def test_UNHASHABLE_journal_values_do_not_suppress_other_records(self, fire):
        """A malformed earlier event (unhashable reason, task_id or since) is
        skipped on its own: every stale wait still writes its record, and a
        well-formed earlier record still dedups its wait."""
        old = timedelta(minutes=90)
        peer = _peer_wait_at("7", "alice", old)
        lead = self._lead_wait_at("4", "carol", old)
        done = self._lead_wait_at("5", "dave", old)
        anchor = peer["metadata"]["intentional_wait"]["covers_since"]
        done_since = done["metadata"]["intentional_wait"]["since"]
        fire.journal.extend([
            {"type": "missed_wake", "task_id": "7", "since": anchor, "reason": ["r"]},
            {"type": "missed_wake", "task_id": ["7"], "since": anchor},
            {"type": "missed_wake", "task_id": "4", "since": {"at": 1}},
            {"type": "missed_wake", "task_id": "5", "since": done_since,
             "reason": "awaiting_lead_completion"},
        ])
        out = fire([peer, lead, done])
        assert "PACT missed-wake alarm" in out and "PACT peer-wait alarm" in out, out
        new = fire.journal[4:]
        assert sorted((e.get("task_id"), e.get("reason")) for e in new) == [
            ("4", "awaiting_lead_completion"), ("7", "awaiting_peer_response")], new

    def test_a_record_that_RAISES_does_not_stop_later_records(self, fire):
        """One failed append loses only its own record; the next run writes it,
        and a third run writes nothing."""
        old = timedelta(minutes=90)
        tasks = [self._lead_wait_at("4", "carol", old),
                 self._lead_wait_at("5", "dave", old)]
        calls = []

        def flaky(event):
            calls.append(event)
            if len(calls) == 1:
                raise OSError("disk full")
            fire.journal.append(event)
            return True

        fire.monkeypatch.setattr(mw, "append_event", flaky)
        assert "PACT missed-wake alarm" in fire(tasks)
        assert len(self._records(fire.journal)) == 1, fire.journal
        fire(tasks)
        fire(tasks)
        records = self._records(fire.journal)
        assert sorted(e.get("task_id") for e in records) == ["4", "5"], records


    def test_REAL_JOURNAL_three_rescans_write_one_peer_record(self, monkeypatch, tmp_path):
        """No journal fake: the session dir comes from a real context file, so
        the record is written to and read back from the journal on disk. Three
        scans of one wait re-stamped each time leave one record keyed on its
        covers_since."""
        import json
        from shared import pact_context
        from shared.pact_context import project_slug

        sid, project = "rj-sid", "/real/journal/project"
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", project)
        session_dir = tmp_path / "pact-sessions" / project_slug(project) / sid
        session_dir.mkdir(parents=True)
        (session_dir / "pact-session-context.json").write_text(
            json.dumps({"session_id": sid, "project_dir": project}))
        pact_context.reset_for_tests()
        pact_context.init({"session_id": sid})
        assert mw.get_journal_path().startswith(str(session_dir)), mw.get_journal_path()

        anchor = (NOW - timedelta(minutes=90)).isoformat()
        for minutes in (40, 20, 5):
            task = _peer_wait_at("7", "alice", timedelta(minutes=90))
            wait = task["metadata"]["intentional_wait"]
            wait["since"] = (NOW - timedelta(minutes=minutes)).isoformat()
            wait["covers_since"] = anchor
            monkeypatch.setattr(mw, "get_task_list", lambda t=task: [t])
            out = mw.run_surface(captured_lead_userpromptsubmit_qualified(), now=NOW) or ""
            assert "PACT peer-wait alarm" in out, out

        lines = Path(mw.get_journal_path()).read_text(encoding="utf-8").splitlines()
        records = [e for e in map(json.loads, lines) if e.get("type") == "missed_wake"]
        assert len(records) == 1, records
        assert records[0].get("since") == anchor, records
        assert records[0].get("reason") == "awaiting_peer_response", records
        assert records[0].get("task_id") == "7", records


    @pytest.mark.parametrize("relative", [
        "hooks/missed_wake_scan.py", "hooks/shared/session_journal.py"])
    def test_no_line_in_the_hook_EXCEEDS_100_characters(self, relative):
        """Every line, comments and docstrings included, with no allowlist."""
        path = Path(__file__).resolve().parents[1] / relative
        long = [(n, len(line)) for n, line in enumerate(
            path.read_text(encoding="utf-8").splitlines(), 1) if len(line) > 100]
        assert long == [], f"{relative}: (line, width) over 100: {long}"


    def _second_wait_world(self):
        """alice (#7) and bob (#8) wait on each other; alice's second wait (#10)
        sets expected_resolver=lead on awaiting_peer_response: a question asked
        of the team-lead itself, per the skill's waiting rule. The mutual set
        does not list it, and the per-task exclusion lets it still reach the
        single alarm and its own record."""
        old = timedelta(minutes=90)
        second = _peer_wait_at("10", "alice", old)
        second["metadata"]["intentional_wait"]["expected_resolver"] = "lead"
        return [_peer_wait_at("7", "alice", old), _peer_wait_at("8", "bob", old), second]

    def test_a_SECOND_wait_of_a_mutual_owner_is_surfaced_and_recorded_ONCE(self, fire):
        tasks = self._second_wait_world()
        out = fire(tasks)
        fire(tasks)
        alarm = out.split("PACT peer-wait alarm", 1)
        assert len(alarm) == 2, out
        assert alarm[1].count("Task #10 (alice") == 1, out
        assert out.count("Task #10 (alice") == 1, out
        ids = sorted(e.get("task_id") for e in self._records(fire.journal))
        assert ids == ["10", "7", "8"], fire.journal

    def test_a_MUTUAL_task_stays_out_of_the_single_alarm_beside_a_second_wait(self, fire):
        out = fire(self._second_wait_world())
        alarm = out.split("PACT peer-wait alarm", 1)[1]
        assert "Task #7 (alice" not in alarm and "Task #8 (bob" not in alarm, out
        assert out.count("Task #7 (alice") == 1, out


    def test_a_NONE_id_single_wait_is_not_matched_to_a_NONE_id_mutual_task(self):
        """An id of None matches nothing: a different None-id stale peer wait
        stays on the single alarm beside a None-id mutual task. Pinned at the
        find_stale_peer_waits level, where the guard lives; find_mutual_waits
        does list None-id tasks, so run_surface can reach this state."""
        old = timedelta(minutes=90)
        mutual = [_peer_wait_at(None, "alice", old), _peer_wait_at("8", "bob", old)]
        single = _peer_wait_at(None, "carol", old)
        found = mw.find_stale_peer_waits(mutual + [single], mutual=mutual, now=NOW)
        assert single in found, found
        assert [t["owner"] for t in found] == ["alice", "carol"], found


    def test_the_single_alarm_says_a_question_may_be_for_the_lead(self, fire):
        """A blocked teammate may have asked the lead itself, so the alarm must
        not send the lead looking only for a named peer."""
        out = fire([_peer_wait_at("7", "alice", timedelta(minutes=90))])
        alarm = out.split("PACT peer-wait alarm", 1)
        assert len(alarm) == 2, out
        assert "it names the peer it asked, or says the question is for you" in alarm[1], out
