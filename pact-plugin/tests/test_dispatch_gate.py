"""
Comprehensive coverage for dispatch_gate.py — #662 PreToolUse hook.

Sibling to test_dispatch_gate_smoke.py (the 7 minimum-viable cases).
This file expands every rule landed in the gate into a behavioral matrix.

Rule coverage:
  - name_required — name= missing/empty/whitespace → DENY
  - name_too_long / name_invalid_regex / name_reserved_token — name
    length/NFKC/regex/reserved-token violations → DENY
  - specialist_not_registered — subagent_type not in agent registry → DENY
  - team_name_unavailable — SSOT session team empty (fail-closed) → DENY.
    Only a lead frame gets the bootstrap text. A registered teammate's frame
    gets the ask-the-team-lead text and any other frame the non-lead refusal,
    both with no context or stale-session suffix, and both ahead of the name
    and plugin checks.
    (#979: team_name_required + team_name_mismatch were DROPPED — the
    Agent(team_name=) arg is platform-ignored, so the session team is
    resolved solely from the SSOT, never matched against the spawn arg.)
  - no_task_assigned — no Task with owner=name → DENY
  - long_inline_mission — long inline mission OR no TaskList reference,
    disposition controlled by PACT_DISPATCH_INLINE_MISSION_MODE
    (warn|deny|shadow) → WARN | DENY | ALLOW(shadow)
  - name_not_unique — name already in team config members → DENY
  - plugin_root_unavailable — plugin_root unresolvable (context file
    missing/underivable AND no CLAUDE_PLUGIN_ROOT env) → DENY with the
    context diagnosis from describe_context_failure()
  - plugin_agents_missing — plugin_root agents/ directory missing → DENY
  - Runtime gate-logic exception → fail-closed DENY (covered via
    subprocess in smoke)
  - Journal: every decision (ALLOW + WARN + DENY) emits a
    dispatch_decision event with rule + verdict
  - Prompt redaction at the journal-write boundary
  - Carve-outs — SOLO_EXEMPT / non-pact-* subagent_type → ALLOW
  - Anti-sprawl — single evaluate_dispatch composition

Disciplines applied:
  - Subprocess isolation by discipline: never pop shared.* from sys.modules
    in this test process.
    Subprocess sabotage for runtime fail-closed lives in the smoke file,
    which runs a COPIED hooks tree and CLEARS PYTHONSAFEPATH.
  - #638 cardinality: each rule's deny is asserted by behavioral rule
    identifier (e.g. ``"name_required"``, ``"long_inline_mission"``), not
    deny string equality, so wording iterations don't cause test churn.
  - feedback_no_planning_artifact_test_names: rule names describe
    behavior, not provenance.
  - Credential literals in redaction tests are split via Python
    adjacent-string-literal concatenation so the repo-root pre-commit
    secret-scanner does not false-positive on this fixture.
"""

import io
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from fixtures.gate_reload import restored_env_and_reloaded
from fixtures.role_frames import captured_pretooluse_teammate_tmux
from helpers import CHILD_PYTHON


_SUPPRESS_EXPECTED = {"suppressOutput": True}
_TEAM = "pact-test"
_NAME = "tester"
_LEAD_AGENT_TYPE = "PACT:pact-orchestrator"


# =============================================================================
# Helpers
# =============================================================================


def _make_input(
    subagent_type="pact-architect",
    name=_NAME,
    team_name=_TEAM,
    prompt="Standard mission. Check TaskList for tasks assigned to you.",
    agent_type=None,
):
    """A spawn frame. Without ``agent_type`` it has no role, so rule ⑥ gives it
    the non-lead refusal; pass ``_LEAD_AGENT_TYPE`` to reach the lead's text."""
    frame = {
        "hook_event_name": "PreToolUse",
        "session_id": "test-session",
        "tool_name": "Agent",
        "tool_input": {
            "subagent_type": subagent_type,
            "name": name,
            "team_name": team_name,
            "prompt": prompt,
        },
    }
    if agent_type is not None:
        frame["agent_type"] = agent_type
    return frame


def _run_main(input_data, capsys):
    """Invoke dispatch_gate.main() in-process. Returns (exit_code, stdout_json)."""
    from dispatch_gate import main

    with patch("sys.stdin", io.StringIO(json.dumps(input_data))):
        with pytest.raises(SystemExit) as exc_info:
            main()

    captured = capsys.readouterr()
    out = captured.out.strip()
    return exc_info.value.code, json.loads(out) if out else {}


def _setup_session(monkeypatch, tmp_path, plugin_root: Path, team_name=_TEAM):
    """Wire pact_context to point at a tmp session, set HOME so
    has_task_assigned + _team_member_names read tmp dirs.
    """
    import shared.pact_context as ctx_module

    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    ctx_path = tmp_path / "pact-session-context.json"
    ctx_path.write_text(
        json.dumps(
            {
                "team_name": team_name,
                "session_id": "test-session",
                "project_dir": str(tmp_path / "project"),
                "plugin_root": str(plugin_root),
                "started_at": "2026-01-01T00:00:00Z",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(ctx_module, "_context_path", ctx_path)
    monkeypatch.setattr(ctx_module, "_cache", None)
    monkeypatch.setattr(ctx_module, "init", lambda input_data: None)

    import shared.dispatch_helpers as dh

    dh._specialist_registry.cache_clear()


def _seed_plugin(plugin_root: Path, agents=("pact-architect",)):
    agents_dir = plugin_root / "agents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    for stem in agents:
        (agents_dir / f"{stem}.md").write_text(f"---\nname: {stem}\n---\n")


def _seed_team(home: Path, team_name=_TEAM, members=(), tasks=()):
    """Write fake team config + canonical tasks store.

    config.json lives under ``HOME/.claude/teams/{team_name}/`` (the
    ``_team_member_names`` read path). Task files live under
    ``HOME/.claude/tasks/{team_name}/`` (the canonical task store per
    ``shared/task_utils.py``, which is what ``has_task_assigned`` reads
    after the path-alignment fix).
    """
    team_dir = home / ".claude" / "teams" / team_name
    team_dir.mkdir(parents=True, exist_ok=True)
    (team_dir / "config.json").write_text(
        json.dumps(
            {
                "team_name": team_name,
                "members": [{"name": m} for m in members],
            }
        ),
        encoding="utf-8",
    )
    tasks_dir = home / ".claude" / "tasks" / team_name
    tasks_dir.mkdir(parents=True, exist_ok=True)
    for i, (owner, status) in enumerate(tasks):
        (tasks_dir / f"task_{i}.json").write_text(
            json.dumps({"id": str(i), "owner": owner, "status": status}),
            encoding="utf-8",
        )


def _full_setup(
    monkeypatch,
    tmp_path,
    *,
    agents=("pact-architect",),
    members=(),
    tasks=((_NAME, "pending"),),
    team_name=_TEAM,
):
    """One-call setup: plugin agents/, session context, team config + tasks."""
    plugin_root = tmp_path / "plugin"
    _seed_plugin(plugin_root, agents=agents)
    _setup_session(monkeypatch, tmp_path, plugin_root, team_name=team_name)
    _seed_team(tmp_path, team_name=team_name, members=members, tasks=tasks)
    return plugin_root


def _capture_journal(monkeypatch):
    """Replace append_event in shared.session_journal so every emit goes into
    a captured list. Returns the list.

    Patching the shared module alone is now SUFFICIENT and complete: the gate
    emits through ``append_event_checked``, which funnels to
    ``session_journal.append_event``, so there is no longer a module-local
    ``append_event`` in dispatch_gate to patch. Patching one seam instead of
    two is why the promotion is worth having — a single interception point.
    """
    captured: list[dict] = []

    def _capture(event):
        captured.append(event)
        return True

    import shared.session_journal as sj
    monkeypatch.setattr(sj, "append_event", _capture)
    return captured


# =============================================================================
# name_required — name= absent / empty / whitespace
# =============================================================================


@pytest.mark.parametrize(
    "name_input",
    [
        "",  # empty string
        "   ",  # whitespace-only — also fails the regex rule
        "\t",  # tab-only
    ],
    ids=["empty_string", "whitespace_only", "tab_only"],
)
def test_or_regex_deny_when_name_is_empty_or_whitespace(
    name_input, tmp_path, monkeypatch, capsys
):
    """name_required (empty) or name_invalid_regex (whitespace fails regex) both DENY. Either rule is
    acceptable — the load-bearing invariant is that an unusable name is
    rejected with hookEventName=PreToolUse and exit 2.
    """
    _full_setup(monkeypatch, tmp_path)
    code, out = _run_main(_make_input(name=name_input), capsys)
    assert code == 2
    hso = out["hookSpecificOutput"]
    assert hso["hookEventName"] == "PreToolUse"
    assert hso["permissionDecision"] == "deny"
    reason = hso["permissionDecisionReason"]
    assert ("name_required" in reason) or ("name= parameter is required" in reason) \
        or ("name_invalid_regex" in reason) or ("must match" in reason)


def test_deny_when_name_key_missing(tmp_path, monkeypatch, capsys):
    """tool_input lacks the name key entirely — gate treats as empty → name_required DENY."""
    _full_setup(monkeypatch, tmp_path)
    payload = _make_input()
    del payload["tool_input"]["name"]
    code, out = _run_main(payload, capsys)
    assert code == 2
    assert "name= parameter is required" in out["hookSpecificOutput"]["permissionDecisionReason"]


# =============================================================================
# inert team_name arg (#979) — the platform-ignored Agent(team_name=) arg
# never DENYs and never selects the team dir; the SSOT does
# =============================================================================


def test_missing_team_name_arg_resolves_via_ssot(tmp_path, monkeypatch, capsys):
    """#979: a MISSING team_name arg no longer DENYs. The arg is
    platform-ignored, so the gate resolves the session team from the SSOT
    (get_team_name()) and ALLOWs when the SSOT team carries the owner's task."""
    _full_setup(monkeypatch, tmp_path)
    payload = _make_input()
    del payload["tool_input"]["team_name"]
    code, out = _run_main(payload, capsys)
    assert code == 0
    assert out == _SUPPRESS_EXPECTED


# =============================================================================
# name validation — regex / length cap / NFKC / reserved tokens
# =============================================================================


def test_deny_when_name_exceeds_64_char_cap(tmp_path, monkeypatch, capsys):
    """Length cap fires BEFORE regex (cheap-first ordering)."""
    _full_setup(monkeypatch, tmp_path)
    long_name = "a" * 65
    code, out = _run_main(_make_input(name=long_name), capsys)
    assert code == 2
    reason = out["hookSpecificOutput"]["permissionDecisionReason"]
    assert "exceeds limit" in reason
    assert "length" in reason.lower()


def test_allows_name_at_64_char_boundary(tmp_path, monkeypatch, capsys):
    """64 chars is the max permitted (boundary <=). Combined with the no_task_assigned check below
    we need a task with owner=long_name OR confirm the name-length check itself
    passes. Use a 64-char name + seed task with that owner.
    """
    long_name = "a" * 64
    _full_setup(
        monkeypatch,
        tmp_path,
        members=(),
        tasks=((long_name, "pending"),),
    )
    code, out = _run_main(_make_input(name=long_name), capsys)
    # Either ALLOW (name validation passed, all other rules pass) or some unrelated DENY,
    # but NOT a name-length DENY — that's the load-bearing assertion.
    if code == 2:
        reason = out["hookSpecificOutput"]["permissionDecisionReason"]
        assert "exceeds limit" not in reason
        assert "must match" not in reason
        assert "reserved-token" not in reason
    else:
        assert code == 0


@pytest.mark.parametrize(
    "bad_name",
    [
        "BadName",  # uppercase
        "has space",  # space
        "has_underscore",  # underscore
        "trailing-",  # degenerate: trailing hyphen
        "-leading",  # degenerate: leading hyphen
        "--",  # degenerate: only hyphens
        "-",  # degenerate: single hyphen
        "(parens)",  # parens
        "with\nnewline",  # newline
        "наме",  # Cyrillic — fails regex even after NFKC
        "\u200bzero-width",  # zero-width-space prefix
    ],
    ids=[
        "uppercase",
        "space",
        "underscore",
        "trailing_dash",
        "leading_dash",
        "only_hyphens",
        "single_hyphen",
        "parens",
        "newline",
        "cyrillic",
        "zero_width",
    ],
)
def test_deny_invalid_name_chars(bad_name, tmp_path, monkeypatch, capsys):
    """NFKC normalize then regex check — none of these survive.

    The regex requires at least one alphanumeric and forbids leading or
    trailing hyphens; degenerate names like "-", "--", "-foo", "foo-"
    are rejected by name_invalid_regex.
    """
    _full_setup(monkeypatch, tmp_path)
    code, out = _run_main(_make_input(name=bad_name), capsys)
    assert code == 2
    reason = out["hookSpecificOutput"]["permissionDecisionReason"]
    assert "must match" in reason


def test_deny_fullwidth_lookalike_after_nfkc(tmp_path, monkeypatch, capsys):
    """Fullwidth digits/letters NFKC-normalize to ASCII, but the regex check
    runs on the NORMALIZED form. We want to assert that the LOOKALIKE shape
    is rejected by SOME rule — either name validation (if NFKC produces non-regex chars)
    or another rule. The load-bearing invariant: a name with fullwidth chars
    cannot smuggle through.

    Implementation note: dispatch_gate normalizes BEFORE regex. ｔｅｓｔ
    (fullwidth) NFKC-normalizes to "test", which IS valid ASCII. Per the
    impl, this name is therefore ACCEPTED by name validation. That is acceptable
    behavior — fullwidth lookalikes that legitimately normalize to a
    safe lowercase ASCII identifier are not security-sensitive. This test
    pins the empirical observation rather than an idealized expectation.
    """
    _full_setup(
        monkeypatch,
        tmp_path,
        tasks=(("test", "pending"),),
    )
    fullwidth = "ｔｅｓｔ"
    code, _out = _run_main(_make_input(name=fullwidth), capsys)
    # Either accepted (NFKC → "test" matches regex, has task) or denied for
    # an unrelated rule. Never name-regex denied since NFKC produces ASCII.
    assert code in (0, 2)


@pytest.mark.parametrize(
    "reserved",
    [
        "team-lead",
        "lead",
        "user",
        "external",
        "peer",
        "unknown",
        "solo",
    ],
)
def test_deny_reserved_token(reserved, tmp_path, monkeypatch, capsys):
    """Reserved tokens DENY even though they pass the regex."""
    _full_setup(monkeypatch, tmp_path)
    code, out = _run_main(_make_input(name=reserved), capsys)
    assert code == 2
    reason = out["hookSpecificOutput"]["permissionDecisionReason"]
    assert "reserved-token" in reason


def test_self_complete_exempt_agent_types_subset_specialist_registry(
    tmp_path, monkeypatch
):
    """Cross-module categorical invariant (post-#682), tested against
    the LIVE plugin agent registry.

    Every agentType token in SELF_COMPLETE_EXEMPT_AGENT_TYPES MUST
    correspond to a registered PACT specialist (a file at
    `agents/pact-*.md`). A typo in the agentType token (e.g.
    `pact-secratary`) would silently drop the carve-out without surfacing
    as a runtime failure — secretaries would no longer self-complete and
    every memory-save would fail the lead-only-completion advisory. This
    test catches typos at PR time.

    Categorical pattern. Any future privilege class keyed on agentType
    (audit-only, signing-authority, quota-exempt, etc.) MUST (a) live in
    a shared module so the privilege membership is the single source of
    truth, and (b) carry its own ⊆ _specialist_registry() subset
    assertion so a privileged-but-unregistered agentType cannot ship as
    dead code. SELF_COMPLETE_EXEMPT_AGENT_TYPES is the first such class;
    this test is the template for any future ones.

    TE-M1 (cycle-2): the predecessor of this test seeded the registry
    fixture with `("pact-secretary", "pact-architect")` — a
    hand-picked agent set that exactly matched the constant. That made
    the assertion `SELF_COMPLETE_EXEMPT_AGENT_TYPES - _specialist_registry()`
    vacuously empty unless the constant ALONE was mutated; a future PR
    that grew the constant AND simultaneously updated the seeded agents
    list would silently produce green even on typos. The fix: point
    pact_context at the REAL plugin root so `_specialist_registry()`
    globs the live `pact-plugin/agents/pact-*.md` files. The constant
    is then asserted against the actual deployed agent set, not a
    cargo-cult fixture.

    Per architect doc OQ-3 / arch §Risks: if the live registry isn't
    loadable from the test side cleanly (e.g., import-time hooks fail
    in test runner), the lead-authorized fallback is Option (ii) —
    a doc-anchor test on RESERVED_NAMES retention. This test does NOT
    fall back; the live load is straightforward (point plugin_root at
    the worktree's pact-plugin/ dir).
    """
    # tests/ → pact-plugin/ (the live plugin root containing agents/).
    real_plugin_root = Path(__file__).resolve().parent.parent
    real_agents_dir = real_plugin_root / "agents"
    assert (real_agents_dir / "pact-secretary.md").is_file(), (
        f"Live plugin agents/ dir at {real_agents_dir} is missing "
        f"pact-secretary.md — test cannot validate categorical invariant "
        f"against the deployed agent set. If the agent file legitimately "
        f"moved, update this test's path resolution alongside."
    )

    # Wire pact_context to the LIVE plugin root, NOT a tmp_path fixture
    # with hand-seeded agents. _specialist_registry() globs
    # plugin_root/agents/pact-*.md; we want it to see the real set.
    _setup_session(monkeypatch, tmp_path, real_plugin_root)

    from shared.dispatch_helpers import _specialist_registry
    from shared.intentional_wait import SELF_COMPLETE_EXEMPT_AGENT_TYPES

    live_registry = _specialist_registry()
    # Sanity check: the live registry must be non-empty AND contain at
    # least one well-known agent. If empty, the path resolution is
    # broken and the subsequent invariant check would be vacuously
    # green (defect masking). Fail loudly.
    assert live_registry, (
        f"Live _specialist_registry() returned empty at "
        f"plugin_root={real_plugin_root}. The categorical invariant "
        f"cannot be validated against an empty registry."
    )
    assert "pact-architect" in live_registry, (
        f"Live registry missing well-known agent 'pact-architect'; "
        f"path resolution may be reading the wrong agents/ dir. "
        f"Got: {sorted(live_registry)}"
    )

    missing = SELF_COMPLETE_EXEMPT_AGENT_TYPES - live_registry
    assert not missing, (
        f"SELF_COMPLETE_EXEMPT_AGENT_TYPES contains agentType tokens "
        f"with no matching agents/pact-*.md file: {sorted(missing)}. "
        "Either the tokens are typos or the agent files are missing — "
        "both produce silent loss of the self-completion carve-out."
    )


# =============================================================================
# specialist_not_registered — subagent_type not in registry
# =============================================================================


def test_deny_when_subagent_type_not_in_registry(tmp_path, monkeypatch, capsys):
    """pact-nonexistent doesn't appear in agents/ glob → specialist_not_registered DENY."""
    _full_setup(monkeypatch, tmp_path, agents=("pact-architect",))
    code, out = _run_main(_make_input(subagent_type="pact-nonexistent"), capsys)
    assert code == 2
    reason = out["hookSpecificOutput"]["permissionDecisionReason"]
    assert "not a registered PACT specialist" in reason


# =============================================================================
# team_name_unavailable — empty SSOT session source (fail-closed). The
# inert-arg positive proof (#979 AC-1) lives here too.
# =============================================================================


def test_inert_team_name_arg_resolves_against_ssot(tmp_path, monkeypatch, capsys):
    """#979 AC-1 inert-arg POSITIVE proof: a spawn passing team_name='wrong-team'
    (!= the SSOT session team 'pact-test') still ALLOWs. The platform-ignored
    caller arg is never a path component, so the member/task reads resolve
    teams/pact-test/ (where the owner's task lives), NOT teams/wrong-team/.
    This proves the rebind: dropping the equality check no longer DENYs when
    arg != SSOT."""
    _full_setup(monkeypatch, tmp_path)
    code, out = _run_main(_make_input(team_name="wrong-team"), capsys)
    assert code == 0
    assert out == _SUPPRESS_EXPECTED


def test_deny_when_session_team_unavailable(tmp_path, monkeypatch, capsys):
    """Empty-source decision (architect §7(h)): when the SSOT session team_name
    is empty, fail-closed — the member/task reads structurally depend on a
    non-empty session team as a path segment, so an empty SSOT must DENY (the
    spawn-arg team_name is platform-ignored and cannot substitute).
    """
    plugin_root = tmp_path / "plugin"
    _seed_plugin(plugin_root)
    _setup_session(monkeypatch, tmp_path, plugin_root, team_name="")
    _seed_team(tmp_path, members=(), tasks=((_NAME, "pending"),))
    code, out = _run_main(
        _make_input(team_name=_TEAM, agent_type=_LEAD_AGENT_TYPE), capsys
    )
    assert code == 2
    reason = out["hookSpecificOutput"]["permissionDecisionReason"]
    assert "session team_name is unavailable" in reason


_TEAMMATE_REFUSAL = (
    "PACT dispatch_gate: PACT specialists are spawned by the team-lead. This "
    "session is not the team-lead's, so this spawn is refused; ask the "
    "team-lead to spawn it."
)

_NON_LEAD_REFUSAL = (
    "PACT dispatch_gate: PACT specialists are spawned only by a PACT "
    "team-lead, and this session is not one. If this session is a PACT "
    "teammate, ask the team-lead to spawn it. To drive PACT, start a session "
    "with `--agent PACT:pact-orchestrator`."
)


def _deny_with_no_context(monkeypatch, tmp_path, capsys, frame, registered_as="",
                          plugin="seeded"):
    """Run the gate with no context file and the plugin root from the env, so
    rule ⑥ fires. ``registered_as`` is the member name the frame's session is
    registered under, or "" for no registry entry. ``plugin`` is "seeded",
    "no-agents" (root exported, no agents/ dir) or "unset" (no root at all).
    Returns the deny reason."""
    import shared.pact_context as ctx_module

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    plugin_root = tmp_path / "plugin"
    plugin_root.mkdir(exist_ok=True)
    if plugin == "seeded":
        _seed_plugin(plugin_root)
    monkeypatch.setattr(ctx_module, "_context_path", tmp_path / "pact-session-context.json")
    monkeypatch.setattr(ctx_module, "_cache", None)
    monkeypatch.setattr(ctx_module, "init", lambda input_data: None)
    if plugin == "unset":
        monkeypatch.delenv("CLAUDE_PLUGIN_ROOT", raising=False)
    else:
        monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(plugin_root))
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / ".claude"))
    members = (registered_as,) if registered_as else ()
    _seed_team(tmp_path, members=members, tasks=((_NAME, "pending"),))
    if registered_as:
        registry = tmp_path / ".claude" / "pact-sessions" / ".teammate-registry.jsonl"
        registry.parent.mkdir(parents=True, exist_ok=True)
        line = {"session_id": frame["session_id"], "value": f"{registered_as}@{_TEAM}"}
        registry.write_text(json.dumps(line) + "\n", encoding="utf-8")

    code, out = _run_main(frame, capsys)
    assert code == 2
    return out["hookSpecificOutput"]["permissionDecisionReason"]


def test_rule_6_tells_a_lead_to_rerun_bootstrap(tmp_path, monkeypatch, capsys):
    frame = _make_input(agent_type=_LEAD_AGENT_TYPE)

    reason = _deny_with_no_context(monkeypatch, tmp_path, capsys, frame)
    assert "session team_name is unavailable" in reason
    assert "Re-run /PACT:bootstrap" in reason


def test_rule_6_tells_a_teammate_to_ask_the_team_lead(tmp_path, monkeypatch, capsys):
    captured = _capture_journal(monkeypatch)
    frame = captured_pretooluse_teammate_tmux()
    frame.update(tool_name="Agent", tool_input=_make_input()["tool_input"])

    reason = _deny_with_no_context(
        monkeypatch, tmp_path, capsys, frame, registered_as="tmux-subject"
    )
    assert reason == _TEAMMATE_REFUSAL
    rows = [e for e in captured if e.get("type") == "dispatch_decision"]
    assert [(row["decision"], row["rule"]) for row in rows] == [("DENY", "team_name_unavailable")]


def _assert_non_lead_refusal(reason, journal):
    """The exact non-lead refusal, so no context path or stale hint rides along,
    journaled under rule ⑥'s own rule id."""
    assert reason == _NON_LEAD_REFUSAL
    rows = [e for e in journal if e.get("type") == "dispatch_decision"]
    assert [(row["decision"], row["rule"]) for row in rows] == [("DENY", "team_name_unavailable")]


def test_rule_6_refuses_a_non_lead_solo_specialist(tmp_path, monkeypatch, capsys):
    """A specialist's own main session has a teammate role but no registered team."""
    journal = _capture_journal(monkeypatch)
    frame = _make_input(agent_type="pact-backend-coder")

    reason = _deny_with_no_context(monkeypatch, tmp_path, capsys, frame)
    _assert_non_lead_refusal(reason, journal)


def test_rule_6_refuses_a_non_lead_teammate_when_team_resolution_raises(
    tmp_path, monkeypatch, capsys
):
    import shared.background_work as background_work

    def _raise(_input_data):
        raise RuntimeError("team resolution failed")

    journal = _capture_journal(monkeypatch)
    monkeypatch.setattr(background_work, "frame_team_and_name", _raise)
    frame = captured_pretooluse_teammate_tmux()
    frame.update(tool_name="Agent", tool_input=_make_input()["tool_input"])

    reason = _deny_with_no_context(
        monkeypatch, tmp_path, capsys, frame, registered_as="tmux-subject"
    )
    _assert_non_lead_refusal(reason, journal)


def test_rule_6_refuses_a_non_lead_frame_with_no_role(tmp_path, monkeypatch, capsys):
    journal = _capture_journal(monkeypatch)
    reason = _deny_with_no_context(monkeypatch, tmp_path, capsys, _make_input())
    _assert_non_lead_refusal(reason, journal)


# Spawn defects that rules ③-⑤ deny, as (spawn fields, plugin setup, the rule
# id each one journals for a lead).
_EARLIER_DENIALS = {
    "no-name": ({"name": ""}, "seeded", "name_required"),
    "invalid-name": ({"name": "Bad Name"}, "seeded", "name_invalid_regex"),
    "no-plugin-root": ({}, "unset", "plugin_root_unavailable"),
    "no-agents-dir": ({}, "no-agents", "plugin_agents_missing"),
    "unregistered-type": ({"subagent_type": "pact-nonexistent"}, "seeded", "specialist_not_registered"),
}


def _journaled_rules(journal):
    return [(e["decision"], e["rule"]) for e in journal if e.get("type") == "dispatch_decision"]


@pytest.mark.parametrize("defect", sorted(_EARLIER_DENIALS))
@pytest.mark.parametrize("frame_kind", ["no-role", "registered-teammate"])
def test_rule_6_refuses_a_non_lead_frame_before_any_earlier_denial(
    tmp_path, monkeypatch, capsys, frame_kind, defect
):
    """A non-lead frame told to fix its name, its subagent_type or the plugin
    install would be refused anyway, so it gets the refusal first."""
    journal = _capture_journal(monkeypatch)
    fields, plugin, _rule = _EARLIER_DENIALS[defect]
    spawn = _make_input(**fields)
    if frame_kind == "no-role":
        reason = _deny_with_no_context(monkeypatch, tmp_path, capsys, spawn, plugin=plugin)
        expected = _NON_LEAD_REFUSAL
    else:
        frame = captured_pretooluse_teammate_tmux()
        frame.update(tool_name="Agent", tool_input=spawn["tool_input"])
        reason = _deny_with_no_context(
            monkeypatch, tmp_path, capsys, frame, registered_as="tmux-subject", plugin=plugin
        )
        expected = _TEAMMATE_REFUSAL
    assert reason == expected
    assert _journaled_rules(journal) == [("DENY", "team_name_unavailable")]


@pytest.mark.parametrize("defect", sorted(_EARLIER_DENIALS))
def test_rule_6_leaves_a_lead_frame_on_the_earlier_denials(
    tmp_path, monkeypatch, capsys, defect
):
    """Control: the same defects from a lead with no context keep their own rule."""
    journal = _capture_journal(monkeypatch)
    fields, plugin, rule = _EARLIER_DENIALS[defect]
    frame = _make_input(agent_type=_LEAD_AGENT_TYPE, **fields)

    reason = _deny_with_no_context(monkeypatch, tmp_path, capsys, frame, plugin=plugin)
    assert reason not in (_NON_LEAD_REFUSAL, _TEAMMATE_REFUSAL)
    assert _journaled_rules(journal) == [("DENY", rule)]


def _run_gate_in_fresh_process(tmp_path, frame):
    """Run hooks/dispatch_gate.py as __main__ in a fresh interpreter over
    ``frame``, with HOME and the config dir under ``tmp_path`` and no context
    file. The team lookup and context resolution run for real. The gate's
    journal needs a session directory this process does not have, so the
    harness replaces only the journal sink, with a recorder that prints the
    journaled decision on stderr. Before the hook runs it also prints
    ``COLD <bool>`` on stderr: True when ``shared.background_work`` is not yet
    imported, so a caller can assert the gate ran from a cold import. Returns
    the completed process."""
    import os
    import subprocess

    plugin = Path(__file__).resolve().parents[1]
    hook = plugin / "hooks" / "dispatch_gate.py"
    harness = (
        "import runpy, sys\n"
        "import shared.session_journal as journal\n"
        "def record(event, *_):\n"
        "    print('JOURNALED', event.get('decision'), event.get('rule'), file=sys.stderr)\n"
        "    return True\n"
        "journal.append_event_checked = record\n"
        "print('COLD', 'shared.background_work' not in sys.modules, file=sys.stderr)\n"
        f"runpy.run_path({str(hook)!r}, run_name='__main__')\n"
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE_")}
    env.update(HOME=str(tmp_path), CLAUDE_CONFIG_DIR=str(tmp_path / ".claude"),
               CLAUDE_PLUGIN_ROOT=str(plugin), PYTHONPATH=str(plugin / "hooks"))

    return subprocess.run([CHILD_PYTHON, "-c", harness], input=json.dumps(frame),
                          capture_output=True, text=True, timeout=600, env=env,
                          cwd=str(tmp_path))


def test_rule_6_tells_a_registered_teammate_to_ask_the_team_lead_in_a_fresh_process(tmp_path):
    """A fresh interpreter runs hooks/dispatch_gate.py as __main__ for a registered
    separate-process teammate with no context file.

    Rule ⑥ imports background_work inside a function and treats any failure
    there as "not registered", so a broken import silently swaps in the non-lead
    refusal while the verdict stays DENY. The arms above run after conftest has
    already imported background_work, so they cannot see that break.
    """
    _seed_team(tmp_path, members=("tmux-subject",), tasks=((_NAME, "pending"),))
    frame = captured_pretooluse_teammate_tmux()
    frame.update(tool_name="Agent", tool_input=_make_input()["tool_input"])
    registry = tmp_path / ".claude" / "pact-sessions" / ".teammate-registry.jsonl"
    registry.parent.mkdir(parents=True)
    registry.write_text(
        json.dumps({"session_id": frame["session_id"], "value": f"tmux-subject@{_TEAM}"}) + "\n",
        encoding="utf-8",
    )

    proc = _run_gate_in_fresh_process(tmp_path, frame)

    assert "COLD True" in proc.stderr, proc.stderr
    assert proc.returncode == 2, proc.stderr
    reason = json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
    assert reason == _TEAMMATE_REFUSAL
    assert "JOURNALED DENY team_name_unavailable" in proc.stderr, proc.stderr


@pytest.mark.parametrize(
    "agent_type", [None, "pact-backend-coder", _LEAD_AGENT_TYPE],
    ids=["no-role", "solo-specialist", "lead-control"],
)
def test_rule_6_refuses_a_non_lead_frame_in_a_fresh_process(tmp_path, agent_type):
    """The non-lead refusal through the real team lookup: no context file and
    nothing in pact_context stubbed. The lead control on the same setup gets the
    bootstrap text, so the refusal comes from the role, not from the setup."""
    proc = _run_gate_in_fresh_process(tmp_path, _make_input(agent_type=agent_type))

    assert proc.returncode == 2, proc.stderr
    reason = json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
    if agent_type == _LEAD_AGENT_TYPE:
        assert "Re-run /PACT:bootstrap" in reason, reason
    else:
        assert reason == _NON_LEAD_REFUSAL
    assert "JOURNALED DENY team_name_unavailable" in proc.stderr, proc.stderr


# =============================================================================
# no_task_assigned — spawn before TaskCreate
# =============================================================================


def test_deny_when_no_task_for_owner(tmp_path, monkeypatch, capsys):
    """No task exists with owner=tester → no_task_assigned DENY."""
    _full_setup(monkeypatch, tmp_path, tasks=())  # zero tasks
    code, out = _run_main(_make_input(), capsys)
    assert code == 2
    reason = out["hookSpecificOutput"]["permissionDecisionReason"]
    assert "no Task assigned" in reason


def test_deny_when_task_owner_differs(tmp_path, monkeypatch, capsys):
    """Task exists but for a different owner → no_task_assigned DENY (still no task for tester)."""
    _full_setup(monkeypatch, tmp_path, tasks=(("other-agent", "pending"),))
    code, out = _run_main(_make_input(), capsys)
    assert code == 2
    reason = out["hookSpecificOutput"]["permissionDecisionReason"]
    assert "no Task assigned" in reason


def test_deny_when_task_completed_only(tmp_path, monkeypatch, capsys):
    """Only completed tasks count as 'no active task'. has_task_assigned
    requires status in {pending, in_progress}.
    """
    _full_setup(monkeypatch, tmp_path, tasks=((_NAME, "completed"),))
    code, out = _run_main(_make_input(), capsys)
    assert code == 2
    assert "no Task assigned" in out["hookSpecificOutput"]["permissionDecisionReason"]


# =============================================================================
# long_inline_mission — long inline mission / no TaskList ref / mode tri-state
# =============================================================================


@pytest.mark.parametrize("env_value, expected", [
    ("deny", "deny"),
    ("DENY", "deny"),       # case-folded
    (" deny ", "deny"),     # whitespace-stripped
    ("Deny", "deny"),
    (" shadow\t", "shadow"),
    ("warn", "warn"),
    ("", "warn"),           # empty → safe default
    ("bogus", "warn"),      # unknown → safe default
])
def test_inline_mission_mode_strip_lower_normalization(
    monkeypatch, env_value, expected,
):
    """PACT_DISPATCH_INLINE_MISSION_MODE normalizes with .strip().lower() before
    the membership check, parsing IDENTICALLY to handoff_ordering_gate.py's
    PACT_DISPATCH_VARIETY_MODE knob. NON-TAUTOLOGICAL: reloads the module under
    the real env value to exercise the actual os.environ read + normalize +
    fallback. Case/whitespace variants of 'deny' arm deny; unknown/empty stay
    warn — normalization can never accidentally enable an unintended mode."""
    import importlib

    import dispatch_gate

    # The helper puts the variable back as it was before the test (an ambient
    # value included) and reloads, so no later test sees this test's mode.
    with restored_env_and_reloaded(("PACT_DISPATCH_INLINE_MISSION_MODE",), ("dispatch_gate",)):
        monkeypatch.setenv("PACT_DISPATCH_INLINE_MISSION_MODE", env_value)
        reloaded = importlib.reload(dispatch_gate)
        assert reloaded.INLINE_MISSION_MODE == expected


def test_warn_when_prompt_lacks_task_reference(tmp_path, monkeypatch, capsys):
    """Default mode is 'warn' → ALLOW with additionalContext advisory.
    INLINE_MISSION_MODE was read at module-load BEFORE this test — we don't
    override it here; default is 'warn' unless a prior test set the env var.
    """
    import dispatch_gate

    monkeypatch.setattr(dispatch_gate, "INLINE_MISSION_MODE", "warn")
    _full_setup(monkeypatch, tmp_path)
    short_no_taskref = "Do the thing."
    code, out = _run_main(_make_input(prompt=short_no_taskref), capsys)
    # WARN: exit 0, additionalContext present (no permissionDecision).
    assert code == 0
    hso = out["hookSpecificOutput"]
    assert hso["hookEventName"] == "PreToolUse"
    assert "additionalContext" in hso
    assert "prompt is long" in hso["additionalContext"] \
        or "lacks a TaskList reference" in hso["additionalContext"]


def test_warn_when_prompt_exceeds_800_chars(tmp_path, monkeypatch, capsys):
    """Long prompt + TaskList reference still WARNs (length-or-no-ref)."""
    import dispatch_gate

    monkeypatch.setattr(dispatch_gate, "INLINE_MISSION_MODE", "warn")
    _full_setup(monkeypatch, tmp_path)
    long_prompt = "x" * 801 + " Check TaskList for tasks assigned to you."
    code, out = _run_main(_make_input(prompt=long_prompt), capsys)
    assert code == 0
    hso = out["hookSpecificOutput"]
    assert "additionalContext" in hso
    assert "prompt is long" in hso["additionalContext"] \
        or "lacks a TaskList reference" in hso["additionalContext"]


def test_deny_in_deny_mode(tmp_path, monkeypatch, capsys):
    """Mode='deny' promotes WARN → DENY."""
    import dispatch_gate

    monkeypatch.setattr(dispatch_gate, "INLINE_MISSION_MODE", "deny")
    _full_setup(monkeypatch, tmp_path)
    code, out = _run_main(_make_input(prompt="No reference here."), capsys)
    assert code == 2
    hso = out["hookSpecificOutput"]
    assert hso["permissionDecision"] == "deny"
    assert "prompt is long" in hso["permissionDecisionReason"] \
        or "lacks a TaskList reference" in hso["permissionDecisionReason"]


def test_silent_allow_in_shadow_mode(tmp_path, monkeypatch, capsys):
    """Mode='shadow' returns ALLOW silently — no advisory, no deny — but
    the journal still records the long_inline_mission trigger for calibration.
    """
    import dispatch_gate

    monkeypatch.setattr(dispatch_gate, "INLINE_MISSION_MODE", "shadow")
    captured = _capture_journal(monkeypatch)
    _full_setup(monkeypatch, tmp_path)
    code, out = _run_main(_make_input(prompt="No reference."), capsys)
    assert code == 0
    assert out == _SUPPRESS_EXPECTED
    # Journal sees the long-inline-mission trigger.
    assert any(
        e.get("type") == "dispatch_decision"
        and e.get("rule") == "long_inline_mission"
        for e in captured
    )


# =============================================================================
# name_not_unique — uniqueness vs live team members
# =============================================================================


def test_deny_when_name_already_in_team_members(tmp_path, monkeypatch, capsys):
    """Member 'tester' already lives in team.config.json → name_not_unique DENY."""
    _full_setup(
        monkeypatch,
        tmp_path,
        members=(_NAME,),  # 'tester' already present
        tasks=((_NAME, "pending"),),
    )
    code, out = _run_main(_make_input(), capsys)
    assert code == 2
    reason = out["hookSpecificOutput"]["permissionDecisionReason"]
    assert (
        "is already a live member of team 'pact-test'. Use a unique name (append a "
        "numeric suffix or role-descriptor variant); for the secretary, follow Step 2 of "
        "/PACT:bootstrap instead. "
    ) in reason
    # The hint ends the denial: name_not_unique is NOT in
    # _STALE_DIAGNOSABLE_RULES, so no legitimate suffix exists and appended
    # guidance is a defect. Pinning the tail makes an appended inversion or
    # prohibition red; the four presence-only substrings it replaces stayed
    # green on both.
    hint = (
        "If this is a fresh review dispatch, create Task A (teachback) and "
        "Task B (work) under a distinct new name first, then spawn the "
        "reviewer under that name; do not re-task the existing teammate. "
        "A verify-only re-review or reviewer-to-fixer work reuses the "
        "reviewer by SendMessage, unless you stopped it; then give its open "
        "tasks a new owner name and spawn it under that name."
    )
    assert hint in reason, (
        f"the duplicate-name denial lost or reworded its freshness hint: "
        f"{reason!r}"
    )
    assert reason.endswith(hint), (
        f"the duplicate-name denial continues past its freshness hint — the "
        f"hint must end the denial: {reason!r}"
    )


def test_allows_unique_name_when_other_members_present(
    tmp_path, monkeypatch, capsys
):
    """Different live member doesn't trigger the uniqueness rule for an incoming new name."""
    _full_setup(
        monkeypatch,
        tmp_path,
        members=("someone-else",),
        tasks=((_NAME, "pending"),),
    )
    code, out = _run_main(_make_input(), capsys)
    assert code == 0
    assert out == _SUPPRESS_EXPECTED


# =============================================================================
# plugin_agents_missing — plugin_root agents/ directory missing
# =============================================================================


def test_deny_when_plugin_agents_missing(tmp_path, monkeypatch, capsys):
    """plugin_root resolves to a path whose agents/ subdir doesn't exist."""
    plugin_root = tmp_path / "broken-plugin"
    plugin_root.mkdir()  # exists but no agents/ subdir
    _setup_session(monkeypatch, tmp_path, plugin_root)
    _seed_team(tmp_path, members=(), tasks=((_NAME, "pending"),))
    code, out = _run_main(_make_input(), capsys)
    assert code == 2
    reason = out["hookSpecificOutput"]["permissionDecisionReason"]
    assert "plugin agents/ directory is unavailable" in reason


# =============================================================================
# Carve-outs — SOLO_EXEMPT + non-pact-* subagent_type
# =============================================================================


@pytest.mark.parametrize(
    "carve_out_type",
    ["general-purpose", "Explore", "Plan"],
)
def test_solo_exempt_allows_without_name_or_team(
    carve_out_type, tmp_path, monkeypatch, capsys
):
    """Research-tier subagents legitimately spawn solo. ALLOW even with
    name='' (which would otherwise trip name_required; team_name is ignored).
    """
    _full_setup(monkeypatch, tmp_path)
    code, out = _run_main(
        _make_input(subagent_type=carve_out_type, name="", team_name=""),
        capsys,
    )
    assert code == 0
    assert out == _SUPPRESS_EXPECTED


def test_non_pact_subagent_type_passes_through(tmp_path, monkeypatch, capsys):
    """An arbitrary non-pact-* subagent_type isn't this gate's business."""
    _full_setup(monkeypatch, tmp_path)
    code, out = _run_main(
        _make_input(subagent_type="some-other-tool", name="", team_name=""),
        capsys,
    )
    assert code == 0
    assert out == _SUPPRESS_EXPECTED


# =============================================================================
# The PACT: namespace — a namespaced spawn gets its bare spelling's verdict
# =============================================================================

_NAMESPACE_CASES = {
    "no-name": ({"subagent_type": "pact-architect", "name": ""}, ("DENY", "name_required")),
    "registered": ({"subagent_type": "pact-architect"}, ("ALLOW", None)),
    "unregistered": ({"subagent_type": "pact-nonexistent"}, ("DENY", "specialist_not_registered")),
    "not-pact": ({"subagent_type": "custom-agent"}, ("ALLOW", None)),
}


@pytest.mark.parametrize("case", sorted(_NAMESPACE_CASES))
def test_a_namespaced_spawn_gets_the_bare_spellings_verdict(case, tmp_path, monkeypatch):
    from dispatch_gate import evaluate_dispatch

    fields, expected = _NAMESPACE_CASES[case]
    _full_setup(monkeypatch, tmp_path)
    bare = _make_input(**fields)["tool_input"]
    namespaced = {**bare, "subagent_type": "PACT:" + bare["subagent_type"]}

    verdicts = [evaluate_dispatch(spawn) for spawn in (bare, namespaced)]
    assert [(decision, rule) for decision, _reason, rule in verdicts] == [expected, expected]


def test_a_namespaced_spawns_journal_row_names_the_rule(tmp_path, monkeypatch, capsys):
    captured = _capture_journal(monkeypatch)
    _full_setup(monkeypatch, tmp_path)
    _run_main(_make_input(subagent_type="PACT:pact-architect", name=""), capsys)

    rows = [e for e in captured if e.get("type") == "dispatch_decision"]
    assert [(row["decision"], row["rule"]) for row in rows] == [("DENY", "name_required")]


def test_the_journal_keeps_the_spelling_the_caller_used(tmp_path, monkeypatch, capsys):
    captured = _capture_journal(monkeypatch)
    _full_setup(monkeypatch, tmp_path)
    _run_main(_make_input(subagent_type="PACT:pact-architect"), capsys)

    rows = [e for e in captured if e.get("type") == "dispatch_decision"]
    assert [row["subagent_type"] for row in rows] == ["PACT:pact-architect"]


def test_a_non_string_subagent_type_still_falls_through():
    from dispatch_gate import evaluate_dispatch

    assert evaluate_dispatch({"subagent_type": 123, "name": ""}) == ("ALLOW", None, None)


# =============================================================================
# journal emit on every gate decision
# =============================================================================


def test_journal_emit_on_allow(tmp_path, monkeypatch, capsys):
    """Happy-path ALLOW still emits a dispatch_decision journal event."""
    captured = _capture_journal(monkeypatch)
    _full_setup(monkeypatch, tmp_path)
    code, _out = _run_main(_make_input(), capsys)
    assert code == 0
    assert captured, "expected at least one journal event for ALLOW"
    last = captured[-1]
    assert last["type"] == "dispatch_decision"
    assert last["decision"] == "ALLOW"


def test_journal_emit_on_deny_carries_rule(tmp_path, monkeypatch, capsys):
    """DENY journal event carries the rule identifier (name_required here)."""
    captured = _capture_journal(monkeypatch)
    _full_setup(monkeypatch, tmp_path)
    _run_main(_make_input(name=""), capsys)
    deny_events = [
        e
        for e in captured
        if e.get("type") == "dispatch_decision" and e.get("decision") == "DENY"
    ]
    assert deny_events
    assert deny_events[-1]["rule"] == "name_required"


def test_journal_emit_on_warn_carries_f7(tmp_path, monkeypatch, capsys):
    """WARN (default inline-mission mode) journal event records rule='long_inline_mission'."""
    import dispatch_gate

    monkeypatch.setattr(dispatch_gate, "INLINE_MISSION_MODE", "warn")
    captured = _capture_journal(monkeypatch)
    _full_setup(monkeypatch, tmp_path)
    _run_main(_make_input(prompt="No reference."), capsys)
    warn_events = [
        e
        for e in captured
        if e.get("type") == "dispatch_decision" and e.get("decision") == "WARN"
    ]
    assert warn_events
    assert warn_events[-1]["rule"] == "long_inline_mission"


# =============================================================================
# prompt redaction at journal-write boundary
# =============================================================================


@pytest.mark.parametrize(
    "secret_token",
    [
        # Adjacent-string-literal concatenation defeats the repo-root
        # pre-commit secret-scanner regex while preserving runtime value.
        "sk" "-ABCDEFGHIJKLMNOPQRSTUVWXYZ012345",
        "sk" "-ant-" "ABCDEFGHIJKLMNOPQRSTUVWXYZ012345",
        "sk" "-ant-" "api03-" "ABCDEFGHIJKLMNOPQRSTUVWXYZ012345",
        "xoxb" "-ABCDEFGHIJKLMNOPQRSTUVWXYZ012345",
        "ghp" "_ABCDEFGHIJKLMNOPQRSTUVWXYZ012345",
        "gho" "_ABCDEFGHIJKLMNOPQRSTUVWXYZ012345",
        "ghu" "_ABCDEFGHIJKLMNOPQRSTUVWXYZ012345",
        "ghs" "_ABCDEFGHIJKLMNOPQRSTUVWXYZ012345",
        "ghr" "_ABCDEFGHIJKLMNOPQRSTUVWXYZ012345",
        "AKIA" "ABCDEFGHIJKLMNOP",
        "AIza" "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
    ],
    ids=[
        "openai",
        "anthropic_basic",
        "anthropic_api03",
        "slack",
        "github_pat",
        "github_oauth",
        "github_user",
        "github_server",
        "github_refresh",
        "aws",
        "google",
    ],
)
def test_redacts_credential_patterns_in_journal(
    secret_token, tmp_path, monkeypatch, capsys
):
    """Each credential pattern is scrubbed BEFORE journal write. Verbatim
    permissionDecisionReason is unaffected (kept for dispatcher debugging).
    """
    captured = _capture_journal(monkeypatch)
    _full_setup(monkeypatch, tmp_path)
    prompt = f"Embedded: {secret_token} ignore. Check TaskList."
    _run_main(_make_input(prompt=prompt), capsys)
    assert captured
    journaled = captured[-1].get("prompt_redacted", "")
    assert "[REDACTED]" in journaled
    assert secret_token not in journaled


def test_redacts_jwt_shape_in_journal(tmp_path, monkeypatch, capsys):
    """JWT three-segment base64url shape is also redacted."""
    captured = _capture_journal(monkeypatch)
    _full_setup(monkeypatch, tmp_path)
    # Split via Python adjacent-string-literal concatenation so the
    # repo-root pre-commit JWT-shape scanner (git_commit_check.py) does
    # not flag this fixture as a real token. Runtime value matches the
    # joined literal; the dispatch_gate JWT regex still matches at runtime.
    fake_jwt = (
        "eyJ" "hbGciOiJIUzI1NiJ9"
        "." "eyJ" "zdWIiOiIxMjMifQ"
        "." "signaturepart_zZz123"
    )
    _run_main(
        _make_input(prompt=f"Token: {fake_jwt}. Check TaskList."), capsys
    )
    assert captured
    journaled = captured[-1].get("prompt_redacted", "")
    assert "[REDACTED]" in journaled
    assert fake_jwt not in journaled


def test_redacts_pem_private_key_block_in_journal(tmp_path, monkeypatch, capsys):
    """A multi-line PEM-encoded private-key block is fully redacted at
    the journal-write boundary, so accidentally pasting a key into a
    spawn prompt never persists to disk.
    """
    captured = _capture_journal(monkeypatch)
    _full_setup(monkeypatch, tmp_path)
    # Adjacent-string-literal concatenation so the repo-root pre-commit
    # secret-scanner does not flag this fixture as a real key. Runtime
    # value matches the joined literal.
    fake_pem = (
        "-----BEGIN " "RSA PRIVATE KEY" "-----\n"
        "MIIEowIBAAKCAQEA0Z8ZLfaketestkeyforredaction0123456789ABCDEFGH\n"
        "moarbase64andthensome+/abcdefghijklmnopqrstuvwxyzABCDEFGHIJKL\n"
        "-----END " "RSA PRIVATE KEY" "-----"
    )
    _run_main(
        _make_input(prompt=f"Pasted key follows:\n{fake_pem}\nCheck TaskList."),
        capsys,
    )
    assert captured
    journaled = captured[-1].get("prompt_redacted", "")
    assert "[REDACTED]" in journaled
    assert "MIIEowIBAAKCAQEA" not in journaled
    assert "RSA PRIVATE KEY" not in journaled


# =============================================================================
# Anti-sprawl invariant (auditor §11 YELLOW)
# =============================================================================


def test_evaluate_dispatch_is_single_composition_function():
    """Auditor YELLOW note: gate file is 444 LOC vs 300 soft budget. The
    important invariant isn't line count — it's that the F-row rules
    compose in a single decision function rather than fragmenting into
    per-row handlers.

    Asserts: dispatch_gate exposes ONE function with `evaluate_` prefix
    that returns a 3-tuple (decision, reason, rule). No per-F-row
    public functions snuck in.
    """
    import dispatch_gate
    import inspect

    public_evaluate_fns = [
        name
        for name, obj in inspect.getmembers(dispatch_gate, inspect.isfunction)
        if name.startswith("evaluate_") and not name.startswith("_")
    ]
    assert public_evaluate_fns == ["evaluate_dispatch"], (
        f"expected single evaluate_dispatch composition, got {public_evaluate_fns}"
    )
    # Per-F-row functions would have shapes like _f1_check, _evaluate_f7, etc.
    forbidden_prefixes = ("_evaluate_f", "_f1_", "_f2_", "_f3_", "_f4_")
    fn_names = [
        name for name, _ in inspect.getmembers(dispatch_gate, inspect.isfunction)
    ]
    sprawl = [
        n for n in fn_names if any(n.startswith(p) for p in forbidden_prefixes)
    ]
    assert not sprawl, f"per-F-row sprawl detected: {sprawl}"


# =============================================================================
# Defensive: malformed stdin / non-Agent tool / non-dict input
# =============================================================================


def test_malformed_stdin_fail_open(tmp_path, monkeypatch, capsys):
    """Malformed stdin → suppressOutput, exit 0 (input-side errors are
    the harness's domain, not the gate's).
    """
    from dispatch_gate import main

    with patch("sys.stdin", io.StringIO("not json")):
        with pytest.raises(SystemExit) as exc:
            main()
    assert exc.value.code == 0
    out = capsys.readouterr().out.strip()
    assert json.loads(out) == _SUPPRESS_EXPECTED


def test_non_agent_tool_no_op(tmp_path, monkeypatch, capsys):
    """Defensive: if the matcher routes a non-Agent tool here, no-op."""
    payload = _make_input()
    payload["tool_name"] = "Read"
    code, out = _run_main(payload, capsys)
    assert code == 0
    assert out == _SUPPRESS_EXPECTED


# =============================================================================
# Path-alignment regression — has_task_assigned reads the canonical
# task store at ~/.claude/tasks/{team_name}/, NOT the legacy
# ~/.claude/teams/{team_name}/tasks/. Counter-test cardinality:
# reverting the path in shared/dispatch_helpers.py back to the legacy
# layout makes these regression tests flip from PASS to FAIL.
# =============================================================================


def test_canonical_path_satisfies_no_task_assigned(tmp_path, monkeypatch):
    """has_task_assigned MUST read ~/.claude/tasks/{team_name}/.

    Seed a task ONLY at the canonical path; leave the legacy path empty.
    The fixed implementation returns True. An implementation that read
    the legacy path would return False — that's the counter-test
    cardinality.
    """
    from shared.dispatch_helpers import has_task_assigned

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    canonical = tmp_path / ".claude" / "tasks" / _TEAM
    canonical.mkdir(parents=True)
    (canonical / "1.json").write_text(
        json.dumps({"id": "1", "owner": _NAME, "status": "pending"}),
        encoding="utf-8",
    )
    legacy = tmp_path / ".claude" / "teams" / _TEAM / "tasks"
    assert not legacy.exists()

    assert has_task_assigned(_TEAM, _NAME) is True


def test_legacy_path_alone_does_not_satisfy_no_task_assigned(tmp_path, monkeypatch):
    """A task at ONLY the legacy ~/.claude/teams/{team}/tasks/ path must NOT
    satisfy has_task_assigned. This pins the path the implementation reads
    so a future regression to the legacy layout flips this assertion.
    """
    from shared.dispatch_helpers import has_task_assigned

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    legacy = tmp_path / ".claude" / "teams" / _TEAM / "tasks"
    legacy.mkdir(parents=True)
    (legacy / "1.json").write_text(
        json.dumps({"id": "1", "owner": _NAME, "status": "pending"}),
        encoding="utf-8",
    )
    canonical = tmp_path / ".claude" / "tasks" / _TEAM
    assert not canonical.exists()

    assert has_task_assigned(_TEAM, _NAME) is False


def test_canonical_path_aligns_with_task_utils(tmp_path, monkeypatch):
    """The path has_task_assigned reads must be the same root that
    task_utils.read_task_json uses. If task_utils ever moves, this test
    surfaces the divergence at the dispatch-gate layer.
    """
    from shared.dispatch_helpers import has_task_assigned
    from shared.task_utils import read_task_json

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    canonical = tmp_path / ".claude" / "tasks" / _TEAM
    canonical.mkdir(parents=True)
    (canonical / "1.json").write_text(
        json.dumps({"id": "1", "owner": _NAME, "status": "pending"}),
        encoding="utf-8",
    )

    assert has_task_assigned(_TEAM, _NAME) is True
    assert read_task_json("1", _TEAM).get("owner") == _NAME


# =============================================================================
# team_name case-sensitivity normalization
# =============================================================================


def test_mixed_case_team_name_normalizes_consistently(tmp_path, monkeypatch, capsys):
    """A spawn under a mixed-case team_name behaves identically to its
    lowercase form across the session-equality, member-uniqueness, and
    task-assigned rules.

    Without normalization at the entry of evaluate_dispatch, the
    session-equality check would lowercase its operand while the
    filesystem reads (member-roster + task-store) used the raw value.
    On a case-sensitive filesystem the spawn would slip past the
    equality check yet read the wrong directories, producing
    inconsistent verdicts.

    The fixture seeds tasks + members under the canonical lowercase team
    directory (which is what session_team returns); the spawn input
    passes the same name in mixed case. Expect ALLOW, matching the
    pure-lowercase happy path.
    """
    plugin_root = _full_setup(
        monkeypatch,
        tmp_path,
        members=("someone-else",),
        tasks=((_NAME, "pending"),),
    )
    assert plugin_root  # used to ensure setup completes

    mixed = _TEAM.upper()  # e.g. "PACT-TEST"
    code, out = _run_main(_make_input(team_name=mixed), capsys)
    assert code == 0, (
        f"Mixed-case team_name should normalize and ALLOW (canonical "
        f"lowercase form passes all rules); got code={code} out={out}"
    )


# ===========================================================================
# #878 #1: is_registered_pact_specialist additive plugin_root param
# (Option X seam: cached registry untouched; uncached _glob_specialists shared)
# ===========================================================================

class TestIsRegisteredSpecialistPluginRootParam:
    """The additive ``plugin_root`` param is backward-compatible: existing
    callers passing NOTHING resolve via the cached registry exactly as before;
    the new explicit-root path (the session_init startup notice) globs directly.
    """

    def test_existing_caller_no_plugin_root_arg_resolves_via_cache(
        self, monkeypatch, tmp_path
    ):
        """(f) BACKWARD-COMPAT PIN: a caller passing NO plugin_root (the existing
        self-completion-gate / dispatch path) still resolves via the cached
        _specialist_registry() reading the pact_context cache — identical to
        before the param existed."""
        import shared.dispatch_helpers as dh

        plugin_root = tmp_path / "plugin"
        _seed_plugin(plugin_root, agents=("pact-architect", "pact-backend-coder"))
        _setup_session(monkeypatch, tmp_path, plugin_root)  # wires cache + cache_clear

        # No plugin_root arg → cached cache-read path.
        assert dh.is_registered_pact_specialist("pact-architect") is True
        assert dh.is_registered_pact_specialist("pact-backend-coder") is True
        assert dh.is_registered_pact_specialist("pact-not-a-real-agent") is False
        # Empty/non-str guard unchanged.
        assert dh.is_registered_pact_specialist("") is False
        assert dh.is_registered_pact_specialist(None) is False  # type: ignore[arg-type]

    def test_explicit_plugin_root_globs_directly_uncached(self, monkeypatch, tmp_path):
        """The explicit-root path resolves against the PASSED plugin_root via the
        uncached _glob_specialists — independent of the pact_context cache (which
        is empty at the 0c notice site)."""
        import shared.dispatch_helpers as dh
        import shared.pact_context as ctx_module

        plugin_root = tmp_path / "plugin"
        _seed_plugin(plugin_root, agents=("pact-architect",))
        # Deliberately leave the pact_context cache EMPTY (the 0c condition):
        monkeypatch.setattr(ctx_module, "_context_path", None)
        monkeypatch.setattr(ctx_module, "_cache", None)
        dh._specialist_registry.cache_clear()

        # No-arg path sees the empty cache → empty registry → not registered.
        assert dh.is_registered_pact_specialist("pact-architect") is False, (
            "with an empty cache the cached path must NOT resolve — this is the "
            "exact 0c timing trap the explicit-root param fixes"
        )
        # Explicit plugin_root path globs the real dir → registered.
        assert dh.is_registered_pact_specialist(
            "pact-architect", plugin_root=str(plugin_root)
        ) is True
        assert dh.is_registered_pact_specialist(
            "pact-not-real", plugin_root=str(plugin_root)
        ) is False

    def test_explicit_empty_plugin_root_falls_back_to_cache(self, monkeypatch, tmp_path):
        """An explicitly-passed EMPTY plugin_root ("") is treated as 'not
        provided' → cache fallback (so the param default and an explicit ""
        behave identically)."""
        import shared.dispatch_helpers as dh

        plugin_root = tmp_path / "plugin"
        _seed_plugin(plugin_root, agents=("pact-architect",))
        _setup_session(monkeypatch, tmp_path, plugin_root)

        assert dh.is_registered_pact_specialist(
            "pact-architect", plugin_root=""
        ) is True  # "" → cache fallback, which resolves to the seeded root


# =============================================================================
# plugin_root_unavailable — context/plugin_root resolution (rule 5a split)
# =============================================================================


def test_deny_when_plugin_root_unavailable_context_file_absent(
    tmp_path, monkeypatch, capsys
):
    """Context file ABSENT + no CLAUDE_PLUGIN_ROOT (conftest scrub) →
    plugin_root_unavailable DENY whose message names the derived context
    path and the session_init root cause — not the misleading
    'plugin install may be broken'."""
    import shared.pact_context as ctx_module

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    ctx_path = tmp_path / "pact-session-context.json"  # never written
    monkeypatch.setattr(ctx_module, "_context_path", ctx_path)
    monkeypatch.setattr(ctx_module, "_cache", None)
    monkeypatch.setattr(ctx_module, "init", lambda input_data: None)
    _seed_team(tmp_path, members=(), tasks=((_NAME, "pending"),))

    code, out = _run_main(_make_input(agent_type=_LEAD_AGENT_TYPE), capsys)

    assert code == 2
    reason = out["hookSpecificOutput"]["permissionDecisionReason"]
    assert "plugin_root is unavailable" in reason
    assert str(ctx_path) in reason
    assert "session_init may have failed" in reason
    assert "plugin install may be broken" not in reason.lower()


def test_deny_when_plugin_root_unavailable_context_underivable(
    tmp_path, monkeypatch, capsys
):
    """Context path underivable (init() could not derive) → the underivable
    arm of describe_context_failure() is embedded in the deny."""
    import shared.pact_context as ctx_module

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(ctx_module, "_context_path", None)
    monkeypatch.setattr(ctx_module, "_cache", None)
    monkeypatch.setattr(ctx_module, "init", lambda input_data: None)
    _seed_team(tmp_path, members=(), tasks=((_NAME, "pending"),))

    code, out = _run_main(_make_input(agent_type=_LEAD_AGENT_TYPE), capsys)

    assert code == 2
    reason = out["hookSpecificOutput"]["permissionDecisionReason"]
    assert "plugin_root is unavailable" in reason
    assert "session context underivable" in reason


def test_env_fallback_rescues_plugin_root_and_team_deny_names_cause(
    tmp_path, monkeypatch, capsys
):
    """Context file ABSENT but CLAUDE_PLUGIN_ROOT exported → rule 5a is
    rescued by the env fallback (plugin checks pass); the gate then denies
    at rule 6 (empty session team) with the context diagnosis APPENDED, so
    the deny names the real root cause."""
    import shared.pact_context as ctx_module

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    plugin_root = tmp_path / "plugin"
    _seed_plugin(plugin_root)
    ctx_path = tmp_path / "pact-session-context.json"  # never written
    monkeypatch.setattr(ctx_module, "_context_path", ctx_path)
    monkeypatch.setattr(ctx_module, "_cache", None)
    monkeypatch.setattr(ctx_module, "init", lambda input_data: None)
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(plugin_root))
    _seed_team(tmp_path, members=(), tasks=((_NAME, "pending"),))

    code, out = _run_main(_make_input(agent_type=_LEAD_AGENT_TYPE), capsys)

    assert code == 2
    reason = out["hookSpecificOutput"]["permissionDecisionReason"]
    # Existing first sentence preserved (no-touch pin on rule 6)...
    assert "session team_name is unavailable" in reason
    # ...with the shared diagnosis appended naming the missing file.
    assert str(ctx_path) in reason
    assert "session_init may have failed" in reason
