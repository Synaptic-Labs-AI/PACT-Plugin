"""dispatch_site — the hook-side emit that carries the coverage DENOMINATOR.

One event per dispatched Task-B. A first dispatch is recorded at the `Agent`
call that spawns its owner; this file covers that branch's filters and the
owner-write witness — any TaskUpdate naming an existing pact-specialist
member as `owner` on a non-teachback, non-exempt task. The event's EXISTENCE is a dispatch site; the OPTIONAL `variety` within
it is the numerator. Both terms come from one stream, which is what makes
coverage > 1.0 structurally impossible rather than merely guarded.

MEMBERSHIP IS WITNESSED, NEVER INFERRED. Live dispatch practice wires
owners in SPLIT writes (owner in one update, blockers at creation or in
another), so the population leg is the owner-BEARING shape, not the composite
owner+addBlockedBy the ordering gate keys on — a composite-keyed population is
dark by construction on every real arc. Teachback Task-A gates are excluded by
the SUBJECT carve-out alone (the named dependence: an owner-only write is
exactly the split wiring a gate receives); membership is otherwise PATH-BLIND
— a reviewer dispatch with owner wiring is a site like any work dispatch.

THE DARK SET AND ITS CARDINALITY ARE THE SSOT'S, NOT THIS FILE'S. The
authoritative text is `protocols/pact-protocols.md` § "Q5 Dispatch Variety
Calibration (Wrap-Up Aggregation)", the Population paragraph — which also owns
the task-scoped dedup and the `review_dispatch` relationship. Do not restate
the enumeration here: a mirrored copy drifts silently whenever the SSOT
changes, which is what falsified this docstring twice in this change. The arms
below pin two of the dark-set legs — the teachback carve-out (T2) and the
owner-resolution leg (T1/T6).

WHY THE TaskUpdate BRANCH AND NOT BESIDE dispatch_variety: that emit lives in
the TaskCreate branch and keys on metadata.variety PRESENCE, because
TaskCreate(B) leaves owner empty — an owner-wiring predicate placed there would
return False forever and Q5 would stay dark with every test still green. These
tests pin the emit to the branch where an owner-bearing write is observable.

Each step of the evaluation order gets a negation test, because every one of
them fails SILENTLY: a wrong frame gate zeroes the population, a dropped
team_name precondition craters coverage while the number still renders, and a
missing dedup claim turns one dispatch into two sites. None of those produce an
exception or a red anywhere else.

Drives tlg.evaluate_lifecycle against a real on-disk team config, task store
and O_EXCL marker root, with tlg.append_event spied to capture events — EXCEPT
the seam-integration class at the bottom, which leaves the journal write real.
"""
import errno
import fcntl
import json
import os
from pathlib import Path
from unittest import mock

import pytest

import task_lifecycle_gate as tlg  # noqa: E402
import shared.session_journal as sj  # noqa: E402

TEAM = "test-team"
LEAD = "PACT:pact-orchestrator"
TEAMMATE = "pact-devops-engineer"

MEMBERS = [
    {"name": "backend-coder", "agentType": "pact-backend-coder"},
    {"name": "auditor", "agentType": "pact-auditor"},
    {"name": "secretary", "agentType": "pact-secretary"},
    {"name": "explorer", "agentType": "general-purpose"},
]

# The 5 canonical keys the projection must keep. The *_rationale strings are
# calibration noise in a GC-immune journal and must be dropped.
CANONICAL = {"novelty", "scope", "uncertainty", "risk", "total"}

STAMP = {
    "novelty": 3, "novelty_rationale": "new shape",
    "scope": 2, "scope_rationale": "two files",
    "uncertainty": 2, "uncertainty_rationale": "closed spec",
    "risk": 4, "risk_rationale": "silent failure modes",
    "total": 11,
}


@pytest.fixture
def env(tmp_path, monkeypatch, pact_context):
    """Real team config + specialist registry + task store + marker root."""
    import shared.dispatch_helpers as dh
    import shared.pact_context as ctx

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)

    team_dir = tmp_path / ".claude" / "teams" / TEAM
    team_dir.mkdir(parents=True, exist_ok=True)
    (team_dir / "config.json").write_text(
        json.dumps({"leadSessionId": "s1", "members": MEMBERS}), encoding="utf-8"
    )

    plugin_root = tmp_path / "plugin"
    agents = plugin_root / "agents"
    agents.mkdir(parents=True, exist_ok=True)
    for m in MEMBERS:
        at = m["agentType"]
        if at.startswith("pact-"):
            (agents / f"{at}.md").write_text(f"---\nname: {at}\n---\n", "utf-8")
    monkeypatch.setattr(ctx, "get_plugin_root", lambda: str(plugin_root))
    dh._specialist_registry.cache_clear()

    pact_context(team_name=TEAM, session_id="s1", project_dir=str(tmp_path))
    return tmp_path


@pytest.fixture
def events(monkeypatch):
    captured: list[dict] = []
    monkeypatch.setattr(sj, "append_event", lambda e: captured.append(e) or True)
    return captured


def seed(tmp_path, task_id="42", subject="backend-coder: implement the thing",
         owner="backend-coder", metadata=None):
    d = tmp_path / ".claude" / "tasks" / TEAM
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{task_id}.json").write_text(json.dumps({
        "id": task_id, "subject": subject, "owner": owner,
        "metadata": metadata if metadata is not None else {},
    }), encoding="utf-8")


def wiring(task_id="42", *, owner="backend-coder", blockers=("41",),
           agent_type=LEAD, metadata=None, session_id=None):
    ti = {"taskId": task_id, "status": "in_progress"}
    if owner is not None:
        ti["owner"] = owner
    if blockers:
        ti["addBlockedBy"] = list(blockers)
    if metadata is not None:
        ti["metadata"] = metadata
    payload = {"tool_name": "TaskUpdate", "tool_input": ti}
    if agent_type is not None:
        payload["agent_type"] = agent_type
    if session_id is not None:
        payload["session_id"] = session_id
    return payload


def sites(events):
    return [e for e in events if e.get("type") == "dispatch_site"]


class TestEmitsAtTheOwnerWitnessWrite:
    def test_owner_only_split_wiring_write_NOW_EMITS(self, env, events):
        """CARRIED FORWARD AND FLIPPED — this arm was
        ``test_partial_wiring_owner_only_does_not_emit`` (a pin of the OLD
        composite membership) before the owner-witnessed population change;
        it is flipped, never deleted, so the suite's record of the membership
        change is the flip itself.

        THE SHAPE IS THE LIVE ONE: real dispatch practice wires the work
        task's owner in a SPLIT write — owner set in one TaskUpdate, blockers
        at creation or in a separate update — which the composite shape
        (owner AND addBlockedBy in the same write) never matches. Under the
        composite, this exact write was the reason an arc that dispatched
        produced ZERO dispatch_site events with nothing suppressed. Under the
        owner-bearing leg it is the primary witness of a dispatch."""
        seed(env, metadata={"variety": STAMP})
        tlg.evaluate_lifecycle(wiring(blockers=()))
        s = sites(events)
        assert len(s) == 1, (
            "an owner-only write on a stamped specialist work task must "
            "witness a dispatch site"
        )
        assert s[0]["variety"]["total"] == 11

    def test_stamped_dispatch_emits_one_site_with_variety(self, env, events):
        seed(env, metadata={"variety": STAMP})
        tlg.evaluate_lifecycle(wiring())
        s = sites(events)
        assert len(s) == 1
        assert s[0]["task_id"] == "42"
        assert set(s[0]["variety"]) == CANONICAL, "rationales must be dropped"
        assert s[0]["variety"]["total"] == 11

    def test_unstamped_dispatch_emits_a_site_with_NO_variety(self, env, events):
        """The coverage GAP. The event must still fire — it is the denominator
        — and `variety` must be ABSENT rather than empty or null, because
        absence is what the consumer reads as un-stamped."""
        seed(env, metadata={})
        tlg.evaluate_lifecycle(wiring())
        s = sites(events)
        assert len(s) == 1
        assert "variety" not in s[0]

    def test_incoming_stamp_in_the_same_write_is_not_missed(self, env, events):
        """If a lead stamps variety in the SAME update that wires the owner, a
        disk-only read would record an un-stamped site for a stamped dispatch
        — a false negative biasing coverage DOWN."""
        seed(env, metadata={})
        tlg.evaluate_lifecycle(wiring(metadata={"variety": STAMP}))
        s = sites(events)
        assert len(s) == 1 and s[0]["variety"]["total"] == 11

    def test_incoming_REPLACES_disk_rather_than_overlaying_it(self, env, events):
        """RE-POINTED, because the arm this replaces could not observe the
        model it was named for. It seeded a complete disk stamp, wrote
        `{"total": 16}` and asserted `total == 16` — which is true under the
        union AND under the replace, since both agree on a key the write
        names. Its truth value never depended on the question, so it reported
        green either way while its name asserted the retired vocabulary.

        The assertion is now on the WHOLE projected stamp, which is where the
        two models disagree: replace yields `{"total": 16}` alone, union
        yields it beside the four disk dimensions."""
        seed(env, metadata={"variety": {**STAMP, "total": 4}})
        tlg.evaluate_lifecycle(wiring(metadata={"variety": {"total": 16}}))
        assert sites(events)[0]["variety"] == {"total": 16}, (
            "the recorded sample kept disk dimensions the write dropped — "
            "a complete-looking stamp for a dispatch that post-write holds "
            "only a total"
        )

    def test_partial_restamp_records_the_POST_WRITE_stamp(
        self, env, events
    ):
        """THE SAMPLE MUST BE A STAMP THE TASK ACTUALLY ENDS UP WITH.

        `TaskUpdate` replaces `metadata.variety` wholesale, so a one-key
        re-stamp leaves the task holding ONLY that key. Recording the union
        instead would emit a complete-looking sample — old dimensions beside
        the new one, and a total inconsistent with them — for a dispatch that
        post-write resolves to nothing. The calibration delta is the metric
        this arc preserved; feeding it a value that never existed on disk is
        the failure mode that matters here, not a cosmetic divergence."""
        seed(env, metadata={"variety": STAMP})
        tlg.evaluate_lifecycle(wiring(metadata={"variety": {"risk": 1}}))
        v = sites(events)[0]["variety"]
        assert v == {"risk": 1}, (
            "the emit recorded a stamp the task does not hold post-write — "
            f"surviving disk keys mean this is still the union: {v!r}"
        )


def project(disk_variety, incoming_metadata=None):
    """Call `_dispatch_site_variety` DIRECTLY — no journal, no team config,
    no task store, no marker root. Just the (tool_input, task) pair it
    projects from, so an arm here survives a refactor of the emit caller.

    `disk_variety=None` seeds a task whose metadata carries no `variety`;
    `incoming_metadata=None` sends a write that names no metadata at all.
    """
    task = {"id": "42", "metadata": {}}
    if disk_variety is not None:
        task["metadata"]["variety"] = disk_variety
    tool_input = {"taskId": "42"}
    if incoming_metadata is not None:
        tool_input["metadata"] = incoming_metadata
    return tlg._dispatch_site_variety(tool_input, task)


class TestDispatchSiteVarietyProjectsThePostWriteStamp:
    """THE RECORDED SAMPLE MUST BE A STAMP THE TASK ACTUALLY ENDS UP WITH.

    Direct coverage of the projection, housed beside the end-to-end arms
    rather than replacing them: the E2E arms prove the emit REACHES this
    function with the right arguments, these prove the function ANSWERS
    correctly, and neither substitutes for the other.

    WHY THIS IS PINNED AT ALL, given the gate is the half that can refuse:
    a security review that measures `permissionDecision` sees nothing on
    this path, so its zero-delta here is silence rather than evidence. The
    failure it cannot see is a PHANTOM SAMPLE — old disk dimensions recorded
    beside a new one, with a total inconsistent with them, for a dispatch
    that post-write resolves to nothing. The calibration delta is the one
    metric this arc preserved, and a plausible wrong number reaching it is
    worse than an absent one, because absence is legible as the coverage gap
    and a phantom is not.

    THE THREE PARTIALNESS SHAPES ARE COVERED HERE TOO, and shape (a) is why
    the class exists: the emit's end-to-end rebuild pinned only the SUBSET
    shape, so a disjoint write — the one a containment reading excludes —
    was unpinned on this path as well as on the gate's.
    """

    def test_DISJOINT_partial_records_only_what_the_write_sent(self):
        """SHAPE (a). The write names `novelty`/`scope`, which the disk stamp
        LACKS, and drops the `total` it held. Post-write the task carries
        exactly what was sent.

        THE PHANTOM IS THE POINT: under the union this returns a `total` of
        11 sitting beside dimensions from a different write — a sample that
        existed on no version of this task, for a dispatch that post-write
        resolves to nothing. Discriminating: green here, red under the
        union."""
        got = project({"total": 11}, {"variety": {"novelty": 3, "scope": 2}})
        assert got == {"novelty": 3, "scope": 2}, (
            f"the projection kept a disk key the write dropped: {got!r}"
        )
        assert "total" not in got, (
            "a total the task does not hold post-write reached the "
            "calibration sample"
        )

    def test_SUBSET_partial_records_only_what_the_write_sent(self):
        """SHAPE (b). Every incoming key is already on disk, so only the
        DROPPED keys distinguish the models. Discriminating: green here, red
        under the union, which would return all five."""
        got = project(STAMP, {"variety": {"risk": 1}})
        assert got == {"risk": 1}, (
            f"surviving disk keys mean this is still the union: {got!r}"
        )

    def test_a_COMPLETE_stamp_in_the_write_survives_whole(self):
        """SHAPE (c) — the must-hold twin, and the non-vacuity control for
        the two arms above. A projection rebuilt to drop everything an
        incoming write names would satisfy both of those and be useless;
        only an arm that must still record a full sample separates them.

        Deliberately NOT discriminating against the union: with no disk
        stamp the two models agree, so a move here means the change
        over-reached rather than a model being told apart."""
        got = project(None, {"variety": STAMP})
        assert set(got) == CANONICAL and got["total"] == 11

    def test_disk_stands_when_the_write_names_no_variety(self):
        """A write that does not name `variety` leaves the disk stamp
        untouched — the ordinary wiring case, where the stamp landed at
        TaskCreate and this write only wires the owner."""
        assert project(STAMP, {"handoff": {"produced": ["f.py"]}})["total"] == 11
        assert project(STAMP)["total"] == 11

    def test_a_variety_DELETE_records_nothing(self):
        """`metadata={"variety": None}` is the platform's delete-the-key
        form. It NAMES `variety`, so post-write the stamp is absent and the
        caller renders no `variety` on the event — the un-stamped answer,
        which is the truthful one."""
        assert project(STAMP, {"variety": None}) == {}

    def test_rationale_strings_never_reach_the_sample(self):
        """The projection's own job, asserted separately from the write
        model so a regression in either is attributable. Rationales are
        calibration noise in a GC-immune journal."""
        got = project(STAMP)
        assert set(got) == CANONICAL
        assert not any(k.endswith("_rationale") for k in got)

    def test_a_non_canonical_key_is_dropped_even_though_it_RESOLVES(self):
        """`score` is a legal candidate for `resolve_variety_total`, so the
        enforcement gate reads a stamp of `{"score": 12}` as RESOLVED and
        stays silent. The event must not record that dispatch as un-stamped:
        the projection drops the `score` key and writes the resolved value
        under the canonical `total`. Reds if `score` itself reaches the
        event, or if the value is lost."""
        assert project({"score": 12}) == {"total": 12}

    def test_no_stamp_on_either_side_is_an_EMPTY_dict(self):
        """Empty, not None: the caller renders an ABSENT `variety` key from
        this, which is what the consumer reads as un-stamped."""
        assert project(None) == {}
        assert project(None, {"variety": {}}) == {}


class TestEvaluationOrderNegations:
    """Every one of these fails silently in production. Each gets its own arm."""

    def test_non_canonical_frame_does_not_emit(self, env, events):
        """A tmux teammate frame (session_id != leadSessionId) writes a
        DIFFERENT journal; emitting there silos the event."""
        seed(env, metadata={"variety": STAMP})
        tlg.evaluate_lifecycle(
            wiring(agent_type=TEAMMATE, session_id="other-session")
        )
        assert sites(events) == []

    def test_class_3_lead_without_agent_type_STILL_emits(self, env, events):
        """THE ARM THAT MAKES THE FRAME-GATE CHOICE LOAD-BEARING.

        A lead launched without `--agent` carries NO agent_type, so is_lead is
        False — but its session_id IS the team's leadSessionId, so it writes
        the canonical journal and MUST emit. is_canonical_journal_frame
        survives this via its topology leg; is_lead does not.

        Without this arm the gate choice is untested: the tmux-teammate arm
        above is rejected by BOTH predicates, so swapping the gate to is_lead
        would leave the suite green while silently zeroing the entire
        population in exactly the frame the design named Class 3."""
        seed(env, metadata={"variety": STAMP})
        tlg.evaluate_lifecycle(wiring(agent_type=None, session_id="s1"))
        assert len(sites(events)) == 1, (
            "a no---agent lead writes the canonical journal and must emit"
        )

    def test_team_name_gate_holds_when_the_leg_that_subsumes_it_stops_blocking(
        self, env, events, monkeypatch
    ):
        """Isolates step (2), the store-name precondition. With no team name
        anywhere, step (4)'s is_pact_specialist_owner fails closed too, so it is
        forced open here and step 2 is the only thing left standing. The
        arm below covers the input that needs no stub.

        The positive control matters: without it, an assertion of 'no emit'
        would pass even if the fixture could never emit at all."""
        seed(env, metadata={"variety": STAMP})
        monkeypatch.setattr(tlg, "is_pact_specialist_owner", lambda *_a, **_k: True)

        # POSITIVE CONTROL — subsuming leg forced open, team_name VALID:
        # the emit fires, proving this fixture can produce an event.
        tlg.evaluate_lifecycle(wiring())
        assert len(sites(events)) == 1, "control: fixture must be able to emit"

        # THE GUARDED CASE — team_name unresolvable. Only step (2) stands here.
        # Stub BOTH context surfaces the resolver seam reads: the persisted
        # name AND the aligned resolver (get_team_name memoizes per process, so
        # the control phase's aligned value would otherwise leak through the
        # aligned-first candidate and mask the flip this case exists to make).
        events.clear()
        monkeypatch.setattr(
            tlg.pact_context, "get_pact_context", lambda: {"team_name": ""}
        )
        monkeypatch.setattr(tlg.pact_context, "get_team_name", lambda: "")
        tlg.evaluate_lifecycle(wiring("43"))
        assert sites(events) == [], (
            "an unresolvable team_name must stop the emit even when the "
            "specialist leg no longer blocks it"
        )

    def test_an_ambiguous_store_does_not_emit(self, env, events, monkeypatch):
        """The membership team resolves and the store does not, so step (4)
        accepts the owner and only step (2) stops the emit."""
        seed(env, metadata={"variety": STAMP})
        with monkeypatch.context() as m:
            m.setattr(tlg, "resolve_task_dir", lambda *_a, **_k: None)
            tlg.evaluate_lifecycle(wiring())
        assert sites(events) == []
        tlg.evaluate_lifecycle(wiring())
        assert len(sites(events)) == 1, "control: the same write is recordable"

    def test_a_write_without_owner_witnesses_only_as_a_claim(self, env, events):
        """A write that names no owner is no witness, whatever the lane, unless
        it claims the task: then the owner on disk stands for it."""
        seed(env, metadata={"variety": STAMP})
        write = wiring(owner=None)
        del write["tool_input"]["status"]
        tlg.evaluate_lifecycle(write)
        assert sites(events) == []
        tlg.evaluate_lifecycle(wiring(owner=None))
        assert len(sites(events)) == 1

    def test_non_specialist_owner_does_not_emit(self, env, events):
        seed(env, owner="explorer", metadata={"variety": STAMP})
        tlg.evaluate_lifecycle(wiring(owner="explorer"))
        assert sites(events) == []

    def test_owner_absent_from_team_config_does_not_emit(self, env, events):
        seed(env, owner="ghost", metadata={"variety": STAMP})
        tlg.evaluate_lifecycle(wiring(owner="ghost"))
        assert sites(events) == []

    def test_teachback_task_a_does_not_emit(self, env, events):
        seed(env, subject="backend-coder: TEACHBACK for the thing",
             metadata={"variety": STAMP})
        tlg.evaluate_lifecycle(wiring())
        assert sites(events) == []

    def test_teachback_exempt_owner_does_not_emit(self, env, events):
        """The secretary is teachback-exempt: its task-system work is rote and
        skill-defined, so it is not a variety-eligible dispatch. Keying on
        is_teachback_exempt (NOT is_self_complete_exempt) is what makes this
        arm correct — the two answer different questions."""
        seed(env, owner="secretary", subject="secretary: harvest",
             metadata={"variety": STAMP})
        tlg.evaluate_lifecycle(wiring(owner="secretary"))
        assert sites(events) == []


class TestDedup:
    def test_two_owner_bearing_writes_yield_ONE_site(self, env, events):
        """Without the O_EXCL claim a repeat wiring write doubles the
        denominator: a correctly-stamped dispatch reads coverage 0.5."""
        seed(env, metadata={"variety": STAMP})
        tlg.evaluate_lifecycle(wiring())
        tlg.evaluate_lifecycle(wiring())
        assert len(sites(events)) == 1

    def test_same_task_DIFFERENT_owner_emits_ONE_site(self, env, events):
        """OWNER-INDEPENDENCE. Re-wiring the SAME Task-B to a DIFFERENT owner
        is the SAME dispatch site, so it must emit ONCE.

        WHY THE OPPOSITE OF THE agent_handoff SIBLING, and this is the half
        that keeps either from reading as a mistake. Both families share the
        same ``already_emitted`` primitive and differ ONLY in the third key
        argument, so the two policies sit one argument apart:

          * ``agent_handoff`` records an OCCURRENCE — who handed off what. A
            different occupant is a genuinely different handoff, so
            re-emission on a changed occupant is WANTED. It is occupant-keyed,
            and `test_handoff_b1_b2_dedup.py` pins that a different owner
            emits TWICE.
          * ``dispatch_site`` records a POSITION — one Task-B is one site, and
            the site IS the coverage denominator. A re-wired Task-B is the
            same position, so a second event FABRICATES a denominator entry.

        One counts occurrences, the other counts positions. Neither is a
        mistake, and **aligning them "for consistency" is the defect** — it
        does not take carelessness, only a maintainer who reads the pinned
        sibling and tidies this family to match.

        THE COST OF GETTING IT WRONG IS SILENT AND IN THE HARMFUL DIRECTION:
        the fabricated second site carries no variety, so a correctly-stamped
        dispatch reports 1 of 2 = 0.500 where the truth is 1 of 1 = 1.000 —
        a compliance gap invented out of a re-wire. Measured: an
        owner-dependent key applied to the claim and its unclaim twin passes
        the entire suite without this pin.

        Paired with the eligibility control directly below — read them
        together, because this assertion alone cannot tell you WHY there is
        one event."""
        seed(env, "42", metadata={"variety": STAMP})
        tlg.evaluate_lifecycle(wiring("42", owner="backend-coder"))
        tlg.evaluate_lifecycle(wiring("42", owner="auditor"))
        s = sites(events)
        assert len(s) == 1, (
            "a re-wired Task-B is the SAME dispatch site; a second event "
            "fabricates a denominator entry and drives coverage down"
        )
        assert "variety" in s[0], (
            "the surviving site must be the STAMPED first write — suppressing "
            "the first and keeping the un-stamped second would preserve the "
            "count while inverting the numerator"
        )

    def test_control_the_second_owner_IS_emit_eligible(self, env, events):
        """ELIGIBILITY CONTROL for the pin above. Do not delete.

        `len(sites) == 1` has a SECOND, CHEAPER SOURCE than dedup: it is also
        what you get if the second write was never eligible to emit at all —
        a non-specialist owner, a teachback-exempt owner, a teachback-shaped
        subject, a non-canonical frame, an unresolvable team. Every one of
        those yields one event for a reason that has nothing to do with the
        marker key, and an assertion whose truth has a cheaper source than the
        mechanism it names is decorative however true it reads.

        Worse, that decorative version would pass BOTH directions of the usual
        check — green at HEAD and red under an owner-dependent mutation —
        because the mutation changes the key and an ineligible write stays
        ineligible either way.

        This arm removes the ambiguity: the SAME owner-B wiring write, against
        a DIFFERENT task_id, emits. So owner-B is demonstrably eligible, and
        the single event above is dedup collapsing it — not the gate refusing
        it."""
        seed(env, "42", metadata={"variety": STAMP})
        seed(env, "43", metadata={"variety": STAMP})
        tlg.evaluate_lifecycle(wiring("42", owner="backend-coder"))
        tlg.evaluate_lifecycle(wiring("43", owner="auditor"))
        assert len(sites(events)) == 2, (
            "owner 'auditor' must be emit-eligible in this fixture, or "
            "the one-event assertion above proves nothing about dedup"
        )

    def test_distinct_tasks_are_not_deduped_against_each_other(self, env, events):
        seed(env, task_id="42", metadata={"variety": STAMP})
        seed(env, task_id="43", metadata={"variety": STAMP})
        tlg.evaluate_lifecycle(wiring("42"))
        tlg.evaluate_lifecycle(wiring("43"))
        assert {e["task_id"] for e in sites(events)} == {"42", "43"}

    def test_marker_key_constant_must_be_non_empty(self, env):
        """NON-VACUITY ON THE THIRD KEY COMPONENT — the pin that catches a
        future 'simplification' dropping the constant.

        already_emitted's degenerate guard FAIL-OPENS on an empty occupant: no
        marker is written, nothing raises, and dedup silently never fires while
        looking like it works. Every other dedup test would still pass. This
        arm asserts (a) the hazard is real, so the constant is load-bearing
        rather than decorative, and (b) the constant this module actually binds
        is not falsy.

        Asserted against the marker primitive directly, because the wrapper
        hard-binds the constant and therefore cannot express the broken case."""
        from shared.agent_handoff_marker import already_emitted

        # (a) the hazard: an empty occupant never suppresses.
        empty = [
            already_emitted(TEAM, "9001", "", namespace=".probe_ns")
            for _ in range(2)
        ]
        assert empty == [False, False], (
            "an empty occupant must fail open — if this ever starts deduping, "
            "the constant below is no longer load-bearing and this test should "
            "be re-derived rather than deleted"
        )

        # (b) what the module binds is not falsy, and does suppress.
        assert tlg._DISPATCH_SITE_MARKER_KEY, "marker key must be non-empty"
        real = [
            already_emitted(TEAM, "9002", tlg._DISPATCH_SITE_MARKER_KEY,
                            namespace=tlg.DISPATCH_SITE_MARKER_NAMESPACE)
            for _ in range(2)
        ]
        assert real == [False, True], "the bound constant must claim then dedup"

    def test_failed_write_rolls_the_claim_back(self, env, monkeypatch):
        """A claim whose write then failed must be released, or the site is
        suppressed forever with no journal entry to show for it."""
        seed(env, metadata={"variety": STAMP})
        monkeypatch.setattr(sj, "append_event", lambda e: False)
        tlg.evaluate_lifecycle(wiring())

        captured: list[dict] = []
        monkeypatch.setattr(sj, "append_event", lambda e: captured.append(e) or True)
        tlg.evaluate_lifecycle(wiring())
        assert len(sites(captured)) == 1, "rollback did not release the marker"


class TestTheClaimIsALock:
    """Two opens of one file lock each other out within a process too, so closing
    a claim stands for the death of the process that held it."""

    def test_a_dead_claim_is_taken_over_once(self, env):
        first = tlg._claim_dispatch_site(TEAM, "42")
        assert first >= 0 and tlg._claim_dispatch_site(TEAM, "42") is None
        os.close(first)
        second = tlg._claim_dispatch_site(TEAM, "42")
        assert second >= 0 and tlg._claim_dispatch_site(TEAM, "42") is None
        tlg.mark_done(second)
        assert tlg._claim_dispatch_site(TEAM, "42") is None

    def test_a_claim_that_cannot_be_locked_is_never_taken_over(self, env, monkeypatch):
        with monkeypatch.context() as no_locks:
            no_locks.setattr("fcntl.flock", mock.Mock(side_effect=OSError(errno.ENOLCK, "")))
            assert tlg._claim_dispatch_site(TEAM, "42") == -1
            assert tlg._claim_dispatch_site(TEAM, "42") is None
        assert tlg._claim_dispatch_site(TEAM, "42") is None

    def test_a_marker_deleted_before_the_lock_is_not_taken_over(self, env, monkeypatch):
        """Its recorder failed to write and gave it back; a new marker at the
        same path can be another process's."""
        os.close(tlg._claim_dispatch_site(TEAM, "42"))
        marker = (env / ".claude" / "teams" / TEAM
                  / tlg.DISPATCH_SITE_MARKER_NAMESPACE / "42-dispatch_site")
        real = fcntl.flock

        def flock(fd, how):
            marker.unlink()
            real(fd, how)

        with monkeypatch.context() as late:
            late.setattr("fcntl.flock", flock)
            assert tlg._claim_dispatch_site(TEAM, "42") is None
        claim = tlg._claim_dispatch_site(TEAM, "42")
        assert claim >= 0
        os.close(claim)


    def test_a_failed_recorder_deletes_its_marker_before_it_unlocks(self, env, monkeypatch):
        """Unlocked first, the marker is taken over and then deleted under its
        new owner, and the next witness gets the claim as well."""
        first, others, real = tlg._claim_dispatch_site(TEAM, "42"), [], tlg.unclaim

        def unclaim(*args, **kwargs):
            others.append(tlg._claim_dispatch_site(TEAM, "42"))
            real(*args, **kwargs)
            others.append(tlg._claim_dispatch_site(TEAM, "42"))

        monkeypatch.setattr(tlg, "unclaim", unclaim)
        tlg._dispatch_site_unclaim(TEAM, "42", first)
        before, after = others
        assert before is None and after >= 0
        os.close(after)


class TestAntiWidening:
    @pytest.mark.parametrize("signal", [
        {"completion_type": "signal", "type": "blocker"},
        {"completion_type": "signal", "type": "algedonic"},
        {"type": "blocker"},
        {"type": "algedonic", "level": "HALT", "category": "SECURITY"},
    ], ids=["blocker", "algedonic", "blocker-type-only", "algedonic-type-only"])
    def test_signal_shaped_dispatch_STILL_emits(self, env, events, signal):
        """TRIPWIRE. completion_type alone is not a variety boundary: an auditor's
        observation task carries it, is a real dispatch, and has to be stamped.
        This reddens if anyone exempts completion_type=signal from the emit.

        The boundary is type blocker or algedonic, with or without
        completion_type. Such a task reports a problem and is no dispatch;
        the first half holds that side."""
        seed(env, "43", owner="auditor", subject="BLOCKER: x", metadata=signal)
        tlg.evaluate_lifecycle(wiring("43", owner="auditor"))
        assert sites(events) == []
        seed(env, owner="auditor", subject="auditor: observe wave 2",
             metadata={"completion_type": "signal"})
        tlg.evaluate_lifecycle(wiring(owner="auditor"))
        s = sites(events)
        assert len(s) == 1, "a signal-shaped dispatch must COUNT as a site"
        assert "variety" not in s[0], "and it counts as an un-stamped one"


class TestLiveDispatchShapes:
    """Regression: the live dispatch shapes that left the stream DARK on an
    arc that dispatched (issue #1531 — 5 dispatch_variety, 0 dispatch_site,
    0 journal_emit_skipped; nothing was suppressed, the ladder simply never
    matched). Three shapes adjudicated from that arc's journal and task
    snapshots; the owner-only WORK-task arm is the flipped pin in
    TestEmitsAtTheOwnerWitnessWrite above."""

    def test_split_wiring_teachback_gate_does_not_emit(self, env, events):
        """A teachback Task-A gate receives the SAME owner-only split wiring
        the work task does — the subject carve-out is the SOLE discriminator.
        This arm pins that discriminator against the gate shape."""
        seed(env, subject="backend-coder: TEACHBACK for the thing",
             metadata={"variety": STAMP})
        tlg.evaluate_lifecycle(wiring(blockers=()))
        assert sites(events) == []

    def test_gate_without_the_subject_marker_is_counted(self, env, events):
        """THE NAMED DEPENDENCE, MADE EXECUTABLE. Membership depends on the
        TEACHBACK subject convention: a Task-A gate whose subject does not
        carry the marker is indistinguishable from a work task at the
        owner-witnessing write and IS counted as a site. This arm documents
        the dependence by asserting it — if this ever reddens, someone added a
        beyond-subject discriminator and this docstring (plus the membership
        prose) must be updated, not just the assertion."""
        seed(env, subject="backend-coder: verify understanding for the thing",
             metadata={"variety": STAMP})
        tlg.evaluate_lifecycle(wiring(blockers=()))
        s = sites(events)
        assert len(s) == 1, (
            "under subject-only discrimination a marker-less gate subject "
            "must be counted — the convention dependence is real"
        )

    def test_review_dispatch_shape_never_owner_wired_no_site(self, env, events):
        """A review-shaped task that is never owner-wired is dark BY
        MECHANISM, not by lane: membership is path-blind, so a reviewer
        dispatch WITH owner wiring would be a site — but this task never
        receives one, and whatever else lands on it (status flips, blocker
        writes) witnesses nothing."""
        seed(env, owner="", subject="review-coder: review PR #99 on the thing",
             metadata={"variety": STAMP})
        # The writes a never-owner-wired task receives: blockers-only and
        # bare status updates. Neither names an owner.
        tlg.evaluate_lifecycle(wiring(owner=None, blockers=("5",)))
        tlg.evaluate_lifecycle({"tool_name": "TaskUpdate",
                                "tool_input": {"taskId": "42",
                                               "status": "in_progress"},
                                "agent_type": LEAD})
        assert sites(events) == []


class TestReviewerInclusionPin:
    """The inclusion pin: an owner-wired reviewer dispatch IS a dispatch_site.

    Membership is PATH-BLIND — the same ladder legs that witness a work
    dispatch witness a review dispatch — so the reviewer lane needs no
    special-case arm of the ladder. These arms are the executable
    counterpart of the rewritten owner-less arm's rationale ("a reviewer
    dispatch WITH owner wiring would be a site"): a lane-shaped carve-out
    (any predicate dropping reviewer-shaped subjects) reddens T1, and the
    cruder subject-TEXT carve-out reddens T5 too — the collision argument
    against widening the inference made executable, because at the
    owner-witnessing write a work subject containing 'review' is
    indistinguishable from a reviewer subject.

    Mutation teeth, MEASURED and reverted (a future verifier can re-derive
    these without redesigning the runs): a lane-keyed carve-out (subject
    name-prefix 'review-') reddens exactly T1 — cardinality 1; a
    'review'-substring carve-out reddens T1 and T5 together — cardinality 2;
    breaking the registration leg itself (a no-op _register_reviewer)
    reddens T1, T2 and T6 together — cardinality 3 — because each no-site
    arm self-checks that registration landed.

    T2 and T6 are SELF-ATTRIBUTING on the registration leg: each asserts
    the reviewer is present in the team config after _register_reviewer, so
    a failed or skipped registration reddens the arm directly instead of
    leaving its darkness to pass for any broken leg. T1 remains the
    positive control for the other shared legs (frame, team resolution,
    owner-bearing write), which cannot be distinguished inside a no-site
    arm.
    """

    REVIEWER = "review-coder"  # deliberately NOT in MEMBERS: registered per-arm

    def _register_reviewer(self, env, agent_type="pact-backend-coder"):
        """Register the reviewer owner in team config, PRESERVING every key
        already present (merge, never rebuild — a rebuild-from-scratch would
        silently drop unknown config keys). Registration is LOAD-BEARING for
        the emit itself (the owner must resolve to a pact specialist or step
        4 fails closed), not merely for a count."""
        cfg = env / ".claude" / "teams" / TEAM / "config.json"
        data = json.loads(cfg.read_text(encoding="utf-8"))
        data.setdefault("members", []).append(
            {"name": self.REVIEWER, "agentType": agent_type})
        cfg.write_text(json.dumps(data), encoding="utf-8")

    def _assert_reviewer_registered(self, env):
        """The member must be ON DISK before the owner-bearing write:
        resolution fail-closes on member-not-found, so without this check a
        no-site arm would pass for a failed registration rather than its own
        exclusion leg."""
        cfg = env / ".claude" / "teams" / TEAM / "config.json"
        data = json.loads(cfg.read_text(encoding="utf-8"))
        members = data.get("members", [])
        assert any(m.get("name") == self.REVIEWER for m in members), (
            "reviewer must be registered before the write — an absent member "
            "makes this arm's darkness unattributable"
        )

    def test_T1_owner_wired_reviewer_dispatch_IS_a_site(self, env, events):
        """A reviewer-shaped Task B (the peer-review subject convention
        '{name}: review {feature}') whose owner write names a registered
        specialist emits ONE dispatch_site carrying the stamp. Live-confirmed
        before this pin existed: reviewer Task Bs emitted with their stamps
        while their TEACHBACK gates stayed dark."""
        self._register_reviewer(env)
        seed(env, owner=self.REVIEWER,
             subject="review-coder: review PR #99 on the thing",
             metadata={"variety": STAMP})
        tlg.evaluate_lifecycle(wiring(owner=self.REVIEWER))
        s = sites(events)
        assert len(s) == 1, "an owner-wired reviewer dispatch is a site"
        assert s[0]["variety"]["total"] == 11, "and it carries the stamp"

    def test_T2_reviewer_teachback_gate_stays_dark(self, env, events):
        """The reviewer TEACHBACK Task A carries the SAME owner wiring its
        Task B does, so the anchored subject predicate is the sole thing
        keeping it dark — one site per reviewer pair, never two. The arm
        asserts registration landed before the write, so a failed
        registration reddens it rather than passing it dark for the wrong
        reason; the frame and owner-write legs are shared with T1."""
        self._register_reviewer(env)
        self._assert_reviewer_registered(env)
        seed(env, owner=self.REVIEWER,
             subject="review-coder: TEACHBACK for review of PR #99",
             metadata={"variety": STAMP})
        tlg.evaluate_lifecycle(wiring(owner=self.REVIEWER))
        assert sites(events) == []

    def test_T5_work_subject_containing_review_still_emits(self, env, events):
        """COLLISION ARM. A WORK dispatch whose subject merely contains
        'review' emits like any work dispatch: membership keys on the
        owner-witnessing write rather than the dispatching path or a
        subject-text heuristic, so a subject-TEXT carve-out eats work lanes."""
        seed(env, owner="backend-coder",
             subject="backend-coder: review the failing suite",
             metadata={"variety": STAMP})
        tlg.evaluate_lifecycle(wiring(owner="backend-coder"))
        s = sites(events)
        assert len(s) == 1, "a work subject containing 'review' is still a site"

    def test_T6_registered_owner_with_non_specialist_agentType_stays_dark(
        self, env, events
    ):
        """RESOLVED-NON-SPECIALIST leg, reviewer-lane variant: the owner IS
        a registered member but its agentType is not a pact specialist, so
        member resolution SUCCEEDS and the specialist check fails closed —
        no site. The generic leg is pinned by
        test_non_specialist_owner_does_not_emit (explorer); this variant
        guards the registration helper's own agentType boundary. The arm
        asserts registration landed, so a missing member reddens it rather
        than passing it dark."""
        self._register_reviewer(env, agent_type="general-purpose")
        self._assert_reviewer_registered(env)
        seed(env, owner=self.REVIEWER,
             subject="review-coder: review PR #99 on the thing",
             metadata={"variety": STAMP})
        tlg.evaluate_lifecycle(wiring(owner=self.REVIEWER))
        assert sites(events) == []

    def test_registration_round_trip_preserves_unknown_config_keys(self, env):
        """FIX-E pin: _register_reviewer MERGES into the config, never
        rebuilds it — an unknown top-level key seeded before registration
        SURVIVES the round-trip. A rebuild-from-scratch helper drops it and
        this reddens."""
        cfg = env / ".claude" / "teams" / TEAM / "config.json"
        data = json.loads(cfg.read_text(encoding="utf-8"))
        data["umbrellaTaskId"] = "99"
        cfg.write_text(json.dumps(data), encoding="utf-8")
        self._register_reviewer(env)
        after = json.loads(cfg.read_text(encoding="utf-8"))
        assert after.get("umbrellaTaskId") == "99", (
            "registration must merge into the config, not rebuild it"
        )


class TestRealJournalSeam:
    """NON-MOCKED SEAM INTEGRATION — the real session-journal write path.

    Every other class in this file spies ``sj.append_event`` to CAPTURE
    events; that mock is exactly the seam a regression hides behind, because
    an emit that never reaches a real journal still "fires" against the spy.
    These arms use the ``env`` fixture ONLY (real team config, real task
    store, real O_EXCL marker root, real context) and leave the journal write
    entirely real, then read the journal FILE bytes back from disk. A seam
    regression — the emit resolving the wrong session dir, or the write
    failing on the real path — turns these red while the spied arms stay
    green. Do NOT "tidy" these to use the events fixture.
    """

    def _journal_lines(self, env):
        path = sj.get_journal_path()
        p = Path(path)
        assert p.is_file(), f"no journal file at {path} — the write never landed"
        return [json.loads(line) for line in
                p.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_live_shape_owner_wiring_lands_in_the_real_journal(self, env):
        """The acceptance shape: a live-shape owner-wiring dispatch (owner
        set in a split write) must produce a dispatch_site event IN THE REAL
        JOURNAL FILE, not merely in a spied capture list."""
        seed(env, metadata={"variety": STAMP})
        tlg.evaluate_lifecycle(wiring(blockers=()))
        site_events = [e for e in self._journal_lines(env)
                       if e.get("type") == "dispatch_site"]
        assert len(site_events) == 1
        assert site_events[0]["task_id"] == "42"
        assert site_events[0]["variety"]["total"] == 11

    def test_repeat_write_yields_ONE_site_in_the_real_journal(self, env):
        """Dedup through the REAL O_EXCL marker root and a REAL journal file:
        a second owner-bearing write appends nothing new."""
        seed(env, metadata={"variety": STAMP})
        tlg.evaluate_lifecycle(wiring(blockers=()))
        tlg.evaluate_lifecycle(wiring(blockers=()))
        site_events = [e for e in self._journal_lines(env)
                       if e.get("type") == "dispatch_site"]
        assert len(site_events) == 1


class TestBareBaseRecordIsNotThisStoresTask:
    """The dispatch_site ladder reads task_a for the teachback carve-out and
    the variety projection. A record that exists only at the BARE tasks base
    is not this store's task, so an owner write for it is no dispatch. Kills:
    deleting task_a's base_fallback=False."""

    def _bare(self, tmp_path, **fields):
        base = tmp_path / ".claude" / "tasks"
        base.mkdir(parents=True, exist_ok=True)
        (base / "42.json").write_text(json.dumps({"id": "42", **fields}),
                                      encoding="utf-8")

    def test_bare_base_record_is_no_dispatch(self, env, events):
        self._bare(env, subject="backend-coder: implement x",
                   owner="backend-coder", metadata={"variety": STAMP})
        tlg.evaluate_lifecycle(wiring())
        assert sites(events) == []

    def test_control_named_store_subject_is_read(self, env, events):
        seed(env, subject="backend-coder: TEACHBACK for x")
        tlg.evaluate_lifecycle(wiring())
        assert sites(events) == []

    def test_control_named_store_variety_is_read(self, env, events):
        seed(env, metadata={"variety": STAMP})
        tlg.evaluate_lifecycle(wiring())
        assert [set(e.get("variety", {})) for e in sites(events)] == [CANONICAL]


class TestSpawnRecordsFirstDispatches:
    """_record_spawned_dispatches: name and type come from the Agent call, so the
    owner is a name the config does not list. The full frame sequence through
    real hook processes is in test_spawn_dispatch_record_seam.py."""

    NAME = "new-coder"

    def _seed(self, env, task_id="42", status="pending", owner=NAME, **kw):
        seed(env, task_id, owner=owner, **kw)
        path = env / ".claude" / "tasks" / TEAM / f"{task_id}.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "status": status}))

    def _spawn(self, agent_type="PACT:pact-backend-coder", response=None, frame=None, **ti):
        return tlg._record_spawned_dispatches({
            "tool_name": "Agent", "agent_type": LEAD,
            "tool_input": {"name": self.NAME, "subagent_type": agent_type, **ti},
            "tool_response": {"status": "ok"} if response is None else response,
            **(frame or {}),
        })

    @pytest.mark.parametrize("agent_type", ["pact-backend-coder", "PACT:pact-backend-coder"])
    def test_stamped_task_is_recorded_once_without_advice(self, env, events, agent_type):
        self._seed(env, metadata={"variety": STAMP})
        assert self._spawn(agent_type) == []
        assert self._spawn(agent_type) == []
        assert [(e["task_id"], e["variety"]["total"]) for e in sites(events)] == [("42", 11)]

    def test_only_live_work_tasks_of_that_name_are_recorded(self, env, events):
        self._seed(env, "1", subject="new-coder: TEACHBACK for x")
        self._seed(env, "2")
        self._seed(env, "3", status="in_progress")
        self._seed(env, "4", status="completed")
        self._seed(env, "5", owner="backend-coder")
        rules = [rule for rule, _ in self._spawn()]
        assert sorted(e["task_id"] for e in sites(events)) == ["2", "3"]
        assert rules == ["variety_missing_on_recorded_dispatch"]

    @pytest.mark.parametrize("kwargs", [
        {"agent_type": "PACT:pact-secretary"},
        {"agent_type": "PACT:pact-orchestrator"},
        {"agent_type": "general-purpose"},
        {"agent_type": None},
        {"name": ""},
        {"name": None},
        {"response": "Error: spawn failed"},
        {"frame": {"agent_type": TEAMMATE}},
        {"frame": {"agent_type": None, "session_id": "other-session"}},
        {"frame": {"tool_input": "not a dict"}},
    ])
    def test_not_recorded(self, env, events, kwargs):
        self._seed(env)
        assert self._spawn(**kwargs) == []
        assert sites(events) == []
        assert self._spawn() and len(sites(events)) == 1, "control: this task is recordable"

    @pytest.mark.parametrize("frame", [
        {"agent_type": "pact-orchestrator"},
        {"agent_type": LEAD, "agent_id": "a0123456789abcdef"},
        {"agent_type": None, "session_id": "s1"},
    ])
    def test_every_lead_frame_is_recorded(self, env, events, frame):
        self._seed(env)
        assert len(self._spawn(frame=frame)) == 1 and len(sites(events)) == 1

    @pytest.mark.parametrize("variety,problem", [
        (None, "it carries no metadata.variety stamp"),
        ({**STAMP, "total": None, "risk": 9}, "its metadata.variety stamp resolves to no total"),
        ({**STAMP, "risk_rationale": " "}, "its metadata.variety stamp is not valid: per-dimension"),
    ])
    def test_follow_up_owner_write_gives_the_advice_once(self, env, events, variety, problem):
        seed(env, metadata={"variety": variety} if variety else {})
        rule = "variety_missing_on_recorded_dispatch"
        first = [m for r, m in tlg.evaluate_lifecycle(wiring(blockers=())) if r == rule]
        again = [m for r, m in tlg.evaluate_lifecycle(wiring(blockers=())) if r == rule]
        assert len(first) == 1 and problem in first[0] and again == []
        assert len(sites(events)) == 1

    def test_a_stamp_in_the_owner_write_needs_no_advice(self, env, events):
        """The write is judged as it lands, not by an older record on disk."""
        seed(env)
        seed(env, "43")
        rules = [r for r, _ in tlg.evaluate_lifecycle(
            wiring(blockers=(), metadata={"variety": STAMP}))]
        assert "variety_missing_on_recorded_dispatch" not in rules
        assert [e["variety"]["total"] for e in sites(events)] == [11]
        control = [r for r, _ in tlg.evaluate_lifecycle(wiring("43", blockers=()))]
        assert "variety_missing_on_recorded_dispatch" in control
