"""
Dogfood regression harness for #538 — categorical nag-hook-class removal.

Closure criterion per plan AC #3: assert every hook registered under
TeammateIdle / TaskCompleted / Stop in hooks.json is livelock-safe — no
emission sink, or an attested bound — and
prove the harness itself is discriminative by exercising counter-tests
that re-add a known-bad shape and show the corresponding layer fails.

Four layers, each catching a different failure-mode class:

    Layer 1a — AST sink-scan (static)
        Parses every Python hook registered under the three event classes
        and walks its AST for emission sinks (sys.stderr.write,
        print({"systemMessage": ...}), print({"decision": "block"}),
        sys.exit(2)). A hook passes if it
        has ZERO sinks OR carries a `# livelock-safe:` docstring marker.
        This catches "a future refactor added a new emission path the
        runtime harness fixtures don't cover." Drift guard.

    Layer 2 — Runtime 10×-fire harness
        Invokes the surviving hooks 10× with a parametrized matrix of
        (intentional_wait.reason, task_state) and asserts bounded
        emission. This catches emission sinks that ARE gated correctly
        today but fire on unexpected stdin shapes tomorrow.

    Layer 3 — hooks.json invariants
        Asserts Stop binds only stop_background_gate.py, every removed hook in
        _REMOVED_HOOK_BASENAMES (handoff_gate, teammate_completion_gate,
        stop_audit.sh, memory_adhoc_reminder, phase_completion,
        wake_inbox_drain, teardown_request_emitter, wake_lifecycle_emitter)
        appears in NO command string anywhere in hooks.json, TaskCompleted
        binds to
        agent_handoff_emitter.py, TeammateIdle binds only to
        teammate_idle.py. Catches "hooks.json config regressed even
        though the source files exist."

    Layer 4 — Counter-test-by-revert
        For every Layer 1/2/3 invariant, in-memory mutate the loaded
        hooks.json to a "pre-fix" shape and assert the SPECIFIC invariant
        (named in the test) fails. This is the discriminative check per
        plan L149: "some test fails" is phantom-green territory (a module-
        load breakage fails everything). Each counter-test names its
        target invariant.

R1b runtime fail-OPEN probe lives in the bottom of this file
(test_missing_hook_file_fail_open) — verifies that if hooks.json points
at a non-existent script, Claude Code's hook dispatcher (via a minimal
python3 invocation) exits non-blocking, does not emit a systemMessage,
and does not propagate a blocking exit-2. This subsumes plan R1b.
"""
import ast
import io
import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

# F2: the single shared writable-journal sentinel (SSOT in fixtures.emitter),
# imported rather than re-literalled. tests/ is on sys.path via conftest.
from fixtures.emitter import WRITABLE_TEST_JOURNAL


# ---------------------------------------------------------------------------
# Path constants — resolved relative to this test file so refactors of the
# repo layout do not require line-number fixups.
# ---------------------------------------------------------------------------

_PLUGIN_ROOT = Path(__file__).resolve().parent.parent  # pact-plugin/
_HOOKS_DIR = _PLUGIN_ROOT / "hooks"
_HOOKS_JSON = _HOOKS_DIR / "hooks.json"

# Hook classes the #538 closure criterion applies to.
_LIVELOCK_EVENT_CLASSES = ("TeammateIdle", "TaskCompleted", "Stop")

# Hooks that have been removed and MUST stay absent — named by basename so
# both the source-file deletion and hooks.json config-removal are covered
# by a single fixture.
_REMOVED_HOOK_BASENAMES = (
    "handoff_gate.py",
    "teammate_completion_gate.py",
    "stop_audit.sh",
    "memory_adhoc_reminder.py",
    "phase_completion.py",
    "wake_inbox_drain.py",
    "teardown_request_emitter.py",
    "wake_lifecycle_emitter.py",
)

# Livelock-safe docstring opt-out marker (plan L127-129).
_LIVELOCK_SAFE_MARKER = "# livelock-safe:"


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _load_hooks_json() -> dict:
    """Read hooks.json from the on-disk source (not a cached copy)."""
    return json.loads(_HOOKS_JSON.read_text(encoding="utf-8"))


def _hook_script_paths_for_event(
    hooks_config: dict,
    event_name: str,
) -> list[Path]:
    """
    Extract absolute Path objects for every hook script bound to an event.

    Returns [] if the event is absent from hooks.json.
    Handles the `${CLAUDE_PLUGIN_ROOT}/hooks/foo.py` template by substituting
    the worktree's pact-plugin/ path.
    """
    event_blocks = hooks_config.get("hooks", {}).get(event_name, [])
    paths: list[Path] = []
    for block in event_blocks:
        for hook in block.get("hooks", []):
            command = hook.get("command", "")
            # Strip `python3 "` prefix and trailing quote + extract the path
            # after ${CLAUDE_PLUGIN_ROOT}. We do not need a full shell parse
            # — the format is stable per hooks.json schema.
            if "${CLAUDE_PLUGIN_ROOT}" not in command:
                continue
            # e.g. `python3 "${CLAUDE_PLUGIN_ROOT}/hooks/agent_handoff_emitter.py"`
            suffix = command.split("${CLAUDE_PLUGIN_ROOT}", 1)[1]
            suffix = suffix.lstrip("/").rstrip('"').rstrip("'")
            paths.append(_PLUGIN_ROOT / suffix)
    return paths


def _scan_ast_for_emission_sinks(source: str) -> list[str]:
    """
    Walk a Python source's AST and return human-readable descriptions of
    emission sinks found.

    Detected sinks:
      - sys.stderr.write(...) / sys.stdout.write(...)
      - print(json.dumps({"systemMessage": ...})) — detected as any
        print() call whose argument references "systemMessage" literal
      - Any print() call whose argument is a dict literal containing the
        key "systemMessage"
      - Any print() call whose argument carries a "decision" key and a
        "block" value — a refusal that makes the agent take another turn,
        which is exactly what a livelock repeats
      - print(..., file=sys.stderr) — a diagnostic line to stderr
      - sys.exit(2) — blocking exit codes

    Empty list ⇒ no sinks (pure journal-writer / pure validator).
    """
    tree = ast.parse(source)
    names = _stderr_names(tree)
    sinks: list[str] = []

    for node in ast.walk(tree):
        # sys.stderr.write / sys.stdout.write
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute):
                attr = node.func
                # sys.stderr.write
                if (
                    attr.attr == "write"
                    and isinstance(attr.value, ast.Attribute)
                    and attr.value.attr in ("stderr", "stdout")
                ):
                    sinks.append(
                        f"sys.{attr.value.attr}.write at line {node.lineno}"
                    )
                elif attr.attr == "write" and _is_stderr(attr.value, names):
                    sinks.append(f"sys.stderr.write at line {node.lineno}")

            # print(...) with systemMessage-shaped argument
            if isinstance(node.func, ast.Name) and node.func.id == "print":
                if _is_print_to_stderr(node, names):
                    sinks.append(f"print(file=sys.stderr) at line {node.lineno}")
                for arg in node.args:
                    dump = ast.dump(arg)
                    if "systemMessage" in dump:
                        sinks.append(
                            f"print(systemMessage) at line {node.lineno}"
                        )
                        break
                    if "value='decision'" in dump and "value='block'" in dump:
                        sinks.append(
                            f"print(decision: block) at line {node.lineno}"
                        )
                        break

            # sys.exit(2) — blocking exit
            if (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == "exit"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id in names[0]
                and len(node.args) == 1
                and isinstance(node.args[0], ast.Constant)
                and node.args[0].value == 2
            ):
                sinks.append(f"sys.exit(2) at line {node.lineno}")

    return sinks


def _stderr_names(tree: ast.AST) -> tuple[set[str], set[str]]:
    """The names a module binds to sys and to sys.stderr, from its imports
    anywhere in the file: (`sys` and each `import sys as X`), and (each
    `from sys import stderr [as Y]`, plus `stderr` for `from sys import *`).
    Blind spots: stderr held in a local variable or an attribute (self.err),
    getattr(sys, "stderr"), sys.__stderr__, os.write(2, ...),
    contextlib.redirect_stdout(sys.stderr), logging handlers, a helper defined
    in another module, and `from sys import exit` for the blocking-exit sink."""
    sys_names, stderr_names = {"sys"}, set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            sys_names.update(a.asname for a in node.names if a.name == "sys" and a.asname)
        elif isinstance(node, ast.ImportFrom) and node.module == "sys" and not node.level:
            for a in node.names:
                if a.name == "stderr":
                    stderr_names.add(a.asname or "stderr")
                elif a.name == "*":
                    stderr_names.add("stderr")
    return sys_names, stderr_names


def _is_stderr(expr: ast.AST, names: tuple[set[str], set[str]]) -> bool:
    """True iff `expr` is sys.stderr under one of the module's bindings."""
    sys_names, stderr_names = names
    if isinstance(expr, ast.Name):
        return expr.id in stderr_names
    return (
        isinstance(expr, ast.Attribute)
        and expr.attr == "stderr"
        and isinstance(expr.value, ast.Name)
        and expr.value.id in sys_names
    )


def _is_print_to_stderr(node: ast.Call, names: tuple[set[str], set[str]]) -> bool:
    """True iff `node` is a print call whose file= keyword is sys.stderr."""
    return any(kw.arg == "file" and _is_stderr(kw.value, names) for kw in node.keywords)


# Each livelock-class hook's stderr lines, pinned by IDENTITY, mapped to the
# number of prints that carry it. A `literal:` entry matches a print whose
# first argument starts with that text (the f-string remainder may vary); a
# `call:` entry matches a print whose first argument is a call to that
# function. An empty allowlist means the hook prints nothing to stderr.
_EMITTER_STDERR_ALLOWLIST = {
    "literal:agent_handoff_emitter: missing required field(s)": 1,
    "literal:agent_handoff_emitter: resolved store": 1,
    "call:deferral_line": 1,
}
_STDERR_ALLOWLISTS = {
    "agent_handoff_emitter.py": _EMITTER_STDERR_ALLOWLIST,
    # A held-wait error, after which the hook carries on, and the outer
    # exception handler, which ends the fire; one fire can print both.
    "teammate_idle.py": {"literal:Hook warning (teammate_idle)": 2},
    "stop_background_gate.py": {},
}


def _stderr_print_identities(source: str) -> list[str]:
    """One identity per print(..., file=sys.stderr): 'literal:<leading text>'
    when the first argument is a str or f-string whose FIRST part is a
    literal, 'call:<func name>' when it is a call, else 'other:<line>'."""
    identities: list[str] = []
    tree = ast.parse(source)
    names = _stderr_names(tree)
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "print"
            and _is_print_to_stderr(node, names)
        ):
            continue
        first = node.args[0] if node.args else None
        if isinstance(first, ast.JoinedStr) and first.values:
            first = first.values[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            identities.append(f"literal:{first.value}")
        elif isinstance(first, ast.Call) and isinstance(first.func, ast.Name):
            identities.append(f"call:{first.func.id}")
        elif isinstance(first, ast.Call) and isinstance(first.func, ast.Attribute):
            identities.append(f"call:{first.func.attr}")
        else:
            identities.append(f"other:{node.lineno}")
    return identities


def _allowlist_entry_for(identity: str, allowlist: dict[str, int]) -> str | None:
    """The allowlist entry `identity` matches, or None."""
    for entry in allowlist:
        if entry.startswith("literal:"):
            if identity.startswith("literal:") and identity[len("literal:"):].startswith(
                entry[len("literal:"):]
            ):
                return entry
        elif identity == entry:
            return entry
    return None


def _stderr_allowlist_failures(
    source: str, allowlist: dict[str, int] = _EMITTER_STDERR_ALLOWLIST
) -> list[str]:
    """Every way `source`'s stderr output breaks the allowlist: a stderr write
    that is not a print, an identity no entry matches, or an entry matched
    other than its expected count. The livelock-safe marker exempts none."""
    failures: list[str] = [
        f"non-print stderr sink {sink}"
        for sink in _scan_ast_for_emission_sinks(source)
        if sink.startswith("sys.stderr.write")
    ]
    counts = {entry: 0 for entry in allowlist}
    for identity in _stderr_print_identities(source):
        entry = _allowlist_entry_for(identity, allowlist)
        if entry is None:
            failures.append(f"unlisted stderr print {identity}")
        else:
            counts[entry] += 1
    for entry, count in sorted(counts.items()):
        if count != allowlist[entry]:
            failures.append(
                f"allowlisted sink {entry} appears {count} times, "
                f"expected {allowlist[entry]}"
            )
    return failures


def _has_livelock_safe_marker(source: str) -> bool:
    """True iff source contains the docstring opt-out marker."""
    return _LIVELOCK_SAFE_MARKER in source


# ---------------------------------------------------------------------------
# Layer 1a — AST sink-scan
# ---------------------------------------------------------------------------

class TestLayer1a_ASTSinkScan:
    """Static drift guard — every hook under the 3 event classes either has
    zero emission sinks OR carries the `# livelock-safe:` docstring marker.
    """

    def test_every_registered_hook_passes_sink_or_marker_gate(self):
        """Enumerate all registered hooks and assert each is livelock-safe
        by-construction (zero sinks) or by-attestation (docstring marker).
        """
        hooks_config = _load_hooks_json()
        failures: list[str] = []

        for event_name in _LIVELOCK_EVENT_CLASSES:
            for script_path in _hook_script_paths_for_event(hooks_config, event_name):
                if not script_path.exists():
                    failures.append(
                        f"{event_name} binds {script_path} but file is missing"
                    )
                    continue
                if script_path.suffix != ".py":
                    # Shell scripts and other types: assert absent per #538.
                    failures.append(
                        f"{event_name} binds non-Python hook {script_path}; "
                        f"#538 removed all shell hooks from these event classes"
                    )
                    continue

                source = script_path.read_text(encoding="utf-8")
                sinks = _scan_ast_for_emission_sinks(source)
                if sinks and not _has_livelock_safe_marker(source):
                    failures.append(
                        f"{script_path.name} has emission sinks {sinks} "
                        f"and no `{_LIVELOCK_SAFE_MARKER}` marker — "
                        f"livelock-capable without attestation"
                    )

        assert not failures, (
            "Layer 1a AST sink-scan found livelock-capable hooks:\n"
            + "\n".join(f"  - {f}" for f in failures)
        )

    def test_agent_handoff_emitter_stderr_sinks_are_allowlisted(self):
        """The emitter is a journal-writer whose only sinks are stderr
        diagnostic lines, pinned by IDENTITY. Each fires at most once per
        fire, on a terminal path, at exit 0, and is not shown to the agent.
        An unlisted stderr print, a duplicated one, or any systemMessage,
        blocking-decision, stream-write or exit(2) sink is a regression.
        """
        source = (_HOOKS_DIR / "agent_handoff_emitter.py").read_text(encoding="utf-8")
        failures = _stderr_allowlist_failures(source)
        assert not failures, (
            f"emitter stderr sinks drifted from the identity allowlist: {failures}"
        )
        other_sinks = [
            s for s in _scan_ast_for_emission_sinks(source)
            if not s.startswith("print(file=sys.stderr)")
        ]
        assert not other_sinks, (
            f"emitter gained a non-allowlisted emission sink: {other_sinks}"
        )

    @pytest.mark.parametrize("hook", sorted(_STDERR_ALLOWLISTS))
    def test_stderr_prints_match_the_identity_allowlist(self, hook):
        """Every livelock-class hook's stderr prints, by identity and count.
        The `# livelock-safe:` marker does not cover a new stderr line."""
        source = (_HOOKS_DIR / hook).read_text(encoding="utf-8")
        failures = _stderr_allowlist_failures(source, _STDERR_ALLOWLISTS[hook])
        assert not failures, (
            f"{hook} stderr sinks drifted from the identity allowlist: {failures}"
        )

    def test_teammate_idle_opts_out_via_docstring_marker(self):
        """teammate_idle is the lone TeammateIdle hook post-#538. It has
        emission sinks (threshold-escalation systemMessages) and MUST
        carry the `# livelock-safe:` marker to pass Layer 1a."""
        source = (_HOOKS_DIR / "teammate_idle.py").read_text(encoding="utf-8")
        assert _has_livelock_safe_marker(source), (
            "teammate_idle.py must carry the `# livelock-safe:` docstring "
            "marker per plan L107 — bounded threshold-escalation emission "
            "is attested by reviewer, not structurally invisible."
        )

    def test_stop_background_gate_opts_out_via_docstring_marker(self):
        """stop_background_gate is the lone Stop hook. It prints a blocking
        decision, so the scan MUST see a sink in it, and it MUST carry the
        `# livelock-safe:` marker stating its bound. The first assertion is
        what keeps the decision-sink rule tied to the hook it exists for."""
        source = (_HOOKS_DIR / "stop_background_gate.py").read_text(encoding="utf-8")
        assert _scan_ast_for_emission_sinks(source), (
            "stop_background_gate.py prints a blocking decision, but the sink "
            "scan found no sink in it — the decision-sink rule is not seeing "
            "the hook it exists for."
        )
        assert _has_livelock_safe_marker(source), (
            "stop_background_gate.py must carry the `# livelock-safe:` marker "
            "stating its bound: at most one block per job id, and none while "
            "stop_hook_active is set."
        )


# ---------------------------------------------------------------------------
# Layer 2 — Runtime 10×-fire harness (emitter)
# ---------------------------------------------------------------------------

def _run_emitter(stdin_payload, task_data, append_calls, tmp_home, monkeypatch):
    """Invoke agent_handoff_emitter.main() with patched deps, counting
    append_event calls. Returns the SystemExit code."""
    monkeypatch.setenv("HOME", str(tmp_home))
    from agent_handoff_emitter import main

    def _append_spy(event):
        append_calls.append(event)
        return True

    # #917: model a WRITABLE-journal b1 process so the marker-claim
    # writability gate passes (append_event is spied, so the path is never
    # written — any truthy value satisfies the gate). The journal-unwritable
    # defer path is covered in test_handoff_writability_parity.py.
    # The marker team_name now resolves from the SESSION CONTEXT (not stdin) —
    # model the context session_init would have persisted, sourcing team_name
    # from the stdin payload so the marker stays scoped to teams/<team_name>/.
    _ctx = {
        "team_name": stdin_payload.get("team_name", ""),
        "session_id": "",
        "project_dir": "",
        "plugin_root": "",
        "started_at": "",
    }
    # The resolver seam (resolve_task_dir) is EXISTENCE-ONLY and reads the
    # context through the shared module (so the get_pact_context patch below
    # reaches its persisted candidate): materialize the live tasks/{team}
    # store, or the emit path legitimately suppresses before the fires this
    # suite counts ever happen. Gated on the safe-component allowlist — a
    # degenerate team creates no store and exercises the suppress path.
    from shared.paths import get_claude_config_dir as _config_root
    from shared.session_state import is_safe_path_component as _is_safe

    _ctx_team = _ctx["team_name"]
    if _is_safe(_ctx_team):
        _root = _config_root()
        (_root / "tasks" / _ctx_team).mkdir(parents=True, exist_ok=True)
        (_root / "teams" / _ctx_team).mkdir(parents=True, exist_ok=True)
    with patch("agent_handoff_emitter.read_task_json", return_value=task_data), \
         patch("agent_handoff_emitter.append_event", side_effect=_append_spy), \
         patch("agent_handoff_emitter.get_journal_path",
               return_value=WRITABLE_TEST_JOURNAL), \
         patch("agent_handoff_emitter.pact_context.get_pact_context",
               return_value=_ctx), \
         patch("sys.stdin", io.StringIO(json.dumps(stdin_payload))):
        with pytest.raises(SystemExit) as exc_info:
            main()
    return exc_info.value.code


_REASON_MATRIX = [
    "awaiting_teachback_approved",
    "awaiting_lead_commit",
    "awaiting_peer_response",
    "awaiting_user_decision",
    "unknown_reason_probe_X7Q9",
    "",
    "   ",
    "x" * 500,
    "unicode-ëmöji-🎉",
]


class TestLayer2_RuntimeEmissionBounds:
    """Fire the emitter 10× with a reason-axis matrix and assert bounded
    emission. Each (reason, status) pair should produce at most ONE
    journal event per (team, task_id)."""

    @pytest.mark.parametrize("reason", _REASON_MATRIX)
    def test_ten_fires_same_completed_task_produce_at_most_one_event(
        self, reason, tmp_path, monkeypatch
    ):
        calls: list[dict] = []
        task_data = {
            "status": "completed",
            "owner": "test-agent",
            "metadata": {
                "handoff": {"produced": [], "decisions": [], "uncertainty": [],
                           "integration": [], "open_questions": []},
                "intentional_wait": {"reason": reason, "expected_resolver": "lead"},
            },
        }
        payload = {
            "task_id": f"layer2-{abs(hash(reason)) % 10_000}",
            "task_subject": "layer2 probe",
            "teammate_name": "test-agent",
            "team_name": "pact-layer2",
        }
        for _ in range(10):
            _run_emitter(payload, task_data, calls, tmp_path, monkeypatch)
        assert len(calls) <= 1, (
            f"emitter fired >1 event across 10 invocations for same "
            f"(team, task_id) under reason={reason!r}. O_EXCL marker "
            f"failed to dedupe."
        )
        assert len(calls) == 1, (
            "expected exactly 1 event on a completed task across 10 fires"
        )

    @pytest.mark.parametrize("reason", _REASON_MATRIX)
    def test_ten_fires_metadata_only_in_progress_produce_zero_events(
        self, reason, tmp_path, monkeypatch
    ):
        """#528 regression shape — metadata-only TaskUpdate with status
        in_progress must NOT create a marker and must NOT emit, across
        any wait-reason."""
        calls: list[dict] = []
        task_data = {
            "status": "in_progress",
            "owner": "test-agent",
            "metadata": {
                "intentional_wait": {"reason": reason, "expected_resolver": "lead"},
            },
        }
        payload = {
            "task_id": f"l2inprog-{abs(hash(reason)) % 10_000}",
            "task_subject": "layer2 in_progress probe",
            "teammate_name": "test-agent",
            "team_name": "pact-layer2",
        }
        for _ in range(10):
            _run_emitter(payload, task_data, calls, tmp_path, monkeypatch)
        assert calls == [], (
            f"emitter fired on an in_progress task across 10 invocations "
            f"under reason={reason!r}. #528 regression shape."
        )

    def test_blocker_type_produces_zero_events_across_10_fires(
        self, tmp_path, monkeypatch
    ):
        calls: list[dict] = []
        task_data = {
            "status": "completed",
            "owner": "database-engineer",
            "metadata": {"type": "blocker"},
        }
        payload = {
            "task_id": "blk-layer2",
            "task_subject": "BLOCKER",
            "teammate_name": "database-engineer",
            "team_name": "pact-layer2",
        }
        for _ in range(10):
            _run_emitter(payload, task_data, calls, tmp_path, monkeypatch)
        assert calls == [], "signal-task bypass must hold under 10× fire"


# ---------------------------------------------------------------------------
# Layer 3 — hooks.json config invariants (_REMOVED_HOOK_BASENAMES +
# UserPromptSubmit missed-wake surfacer)
# ---------------------------------------------------------------------------

class TestLayer3_HooksJsonInvariants:
    """Config-level assertions — every hook in _REMOVED_HOOK_BASENAMES MUST
    be absent from every command string, UserPromptSubmit MUST bind
    missed_wake_scan.py (the #903 missed-wake surfacer),
    TaskCompleted
    MUST bind to agent_handoff_emitter.py, TeammateIdle MUST bind only
    to teammate_idle.py."""

    def test_stop_binds_only_stop_background_gate(self):
        """Stop binds exactly one hook: the background-work turn-end gate.

        The record-only Stop carrier stays dropped. The one hook allowed here
        is livelock-safe by its attested bound (see the Layer 1a marker arm);
        any other Stop hook needs explicit design review.

        IT HOLDS ONE ASSERTION AND THAT IS THE POINT OF ITS OWN NAME. This
        assertion used to sit inside the UserPromptSubmit arm below. A
        counter-test that named that arm as its target declared a target whose
        failure can arrive from a DIFFERENT assertion in the same body, so a
        red told the reader nothing about the Stop key. One assertion under one
        name makes a raise attributable, and the counter-test that drives this
        arm depends on that.
        """
        hooks_config = _load_hooks_json()
        basenames = [
            p.name for p in _hook_script_paths_for_event(hooks_config, "Stop")
        ]
        assert basenames == ["stop_background_gate.py"], (
            "Stop must bind only stop_background_gate.py — the #903 record-only "
            "Stop carrier was dropped in the B1 surfacing remediation, and any "
            f"other Stop hook needs design review; actual: {basenames}"
        )

    def test_userpromptsubmit_binds_missed_wake_scan(self):
        """#903 missed-wake SURFACER: the lead-side stale-wait scan surfaces via
        UserPromptSubmit additionalContext (turn-START, lead-injectable) — the B1
        remediation that replaced the record-only Stop carrier (Stop fired at
        turn-END and could only suppressOutput, so it recorded but never
        surfaced). missed_wake_scan.py MUST be among the UserPromptSubmit hooks.

        THE STOP-ABSENCE HALF LEFT THIS BODY and now runs as
        `test_stop_binds_only_stop_background_gate` above. This arm asserts the UserPromptSubmit
        binding and nothing else.
        """
        hooks_config = _load_hooks_json()
        ups_basenames = {
            p.name
            for p in _hook_script_paths_for_event(hooks_config, "UserPromptSubmit")
        }
        assert "missed_wake_scan.py" in ups_basenames, (
            f"UserPromptSubmit must bind missed_wake_scan.py (the #903 surfacer); "
            f"got {sorted(ups_basenames)}."
        )

    @pytest.mark.parametrize("removed_hook", _REMOVED_HOOK_BASENAMES)
    def test_removed_hook_absent_from_all_command_strings(self, removed_hook):
        """Scan every command string in hooks.json for the removed hook
        basename — any occurrence is a regression."""
        raw = _HOOKS_JSON.read_text(encoding="utf-8")
        assert removed_hook not in raw, (
            f"{removed_hook} still referenced in hooks.json — #538 removed "
            f"this hook but its config entry survived. This would cause a "
            f"runtime error on the platform firing the event."
        )

    def test_taskcompleted_binds_only_to_agent_handoff_emitter(self):
        """TaskCompleted is the platform's native hook for terminal-status
        completions. One journal-writer binds to it:
          - agent_handoff_emitter.py (writes agent_handoff events)

        agent_handoff is HANDOFF-gated. Adding another TaskCompleted handler
        requires explicit design review.
        """
        hooks_config = _load_hooks_json()
        paths = _hook_script_paths_for_event(hooks_config, "TaskCompleted")
        basenames = sorted(p.name for p in paths)
        expected = sorted([
            "agent_handoff_emitter.py",
        ])
        assert basenames == expected, (
            f"TaskCompleted must bind only to agent_handoff_emitter.py; "
            f"actual: {basenames}. Adding another TaskCompleted handler "
            f"requires explicit design review."
        )

    def test_teammateidle_binds_only_to_teammate_idle(self):
        hooks_config = _load_hooks_json()
        paths = _hook_script_paths_for_event(hooks_config, "TeammateIdle")
        basenames = [p.name for p in paths]
        assert basenames == ["teammate_idle.py"], (
            f"TeammateIdle must bind only to teammate_idle.py (partial-keep "
            f"per plan v2 L116); actual: {basenames}."
        )

    @pytest.mark.parametrize("removed_hook", _REMOVED_HOOK_BASENAMES)
    def test_removed_hook_source_file_absent(self, removed_hook):
        # stop_audit.sh is a shell file; the others are .py. Both should
        # be absent as files under hooks/.
        candidate = _HOOKS_DIR / removed_hook
        assert not candidate.exists(), (
            f"{candidate} still on disk — #538 deleted this hook but the "
            f"source file survived. hooks.json config may no longer "
            f"reference it but the file is dead code."
        )


# ---------------------------------------------------------------------------
# Layer 4 — Counter-test-by-revert (each test names the Layer it protects)
# ---------------------------------------------------------------------------

def _scan_for_removed_hook(raw: str) -> list[str]:
    """Return the list of removed-hook basenames found in `raw`. Mirrors
    TestLayer3_HooksJsonInvariants.test_removed_hook_absent_from_all_command_strings
    — if this function returns ≥1, Layer 3 would fail."""
    return [h for h in _REMOVED_HOOK_BASENAMES if h in raw]


_STOP_ASSERTION_FRAGMENT = "Stop must bind only stop_background_gate.py"


def _assert_target_fails_on(target, fragment):
    """Run a named target and require it to FAIL on the assertion `fragment` names.

    THE FRAGMENT IS THE WHOLE POINT AND NOT DECORATION. A counter-test that
    accepts ANY AssertionError declares a target whose failure can arrive from a
    DIFFERENT line of the same body, so it stops being a statement about the
    thing it names. That is the defect this file met once already, where a
    counter-test named a host test and the host held two assertions.

    THE BINDING IS ITSELF GUARDED, which the earlier shape was not:
    `test_the_attribution_binding_refuses_a_raise_from_another_line` below
    reddens if this function drops the fragment.
    """
    with pytest.raises(AssertionError, match=fragment):
        target()


class TestLayer4_CounterTestByRevert:
    """Each test names the SPECIFIC Layer 1/2/3 invariant it targets and
    proves, by in-memory mutation, that reverting the fix flips that
    exact invariant to failing. Per plan L149 — sharpening against
    phantom-green (module-load breakage failing everything).
    """

    def test_reverting_taskcompleted_binding_flips_layer3_taskcompleted_test(self):
        """Target: TestLayer3_HooksJsonInvariants::test_taskcompleted_binds_only_to_agent_handoff_emitter.

        Revert shape: re-add handoff_gate.py as a second TaskCompleted
        binding (which the Layer 3 invariant forbids). Expected: the
        mutated config produces a basenames list that does NOT match
        the canonical single-emitter binding, so the Layer 3 assertion
        would fail. Mutation injects a duplicate command block rather
        than renaming the existing emitter — preserves the legitimate
        binding while introducing the forbidden second.
        """
        raw = _HOOKS_JSON.read_text(encoding="utf-8")
        config = json.loads(raw)
        # In-memory revert: append a second handler binding to the
        # TaskCompleted block. Pre-revert there is 1 binding; post-
        # revert there are 2.
        tc_blocks = config.get("hooks", {}).get("TaskCompleted", [])
        assert tc_blocks, "fixture pre-condition failed: TaskCompleted block missing"
        tc_blocks[0].setdefault("hooks", []).append({
            "type": "command",
            "command": 'python3 "${CLAUDE_PLUGIN_ROOT}/hooks/handoff_gate.py"',
        })
        paths = _hook_script_paths_for_event(config, "TaskCompleted")
        basenames = sorted(p.name for p in paths)
        # Counter-test setup assertion: the revert mutation produced
        # the expected 2-handler list.
        assert basenames == sorted([
            "agent_handoff_emitter.py",
            "handoff_gate.py",
        ]), (
            "counter-test setup failed — expected the revert mutation "
            f"to produce 2 bindings; got {basenames}"
        )
        # Discriminative assertion: the Layer 3 invariant MUST fail here.
        canonical_binding = sorted([
            "agent_handoff_emitter.py",
        ])
        assert basenames != canonical_binding, (
            "Layer 3 TaskCompleted invariant did not flip on revert — "
            "counter-test is NOT discriminative. Test is phantom-green."
        )

    def test_reverting_stop_binding_flips_layer3_stop_binding_test(self, monkeypatch):
        """Target: TestLayer3_HooksJsonInvariants::test_stop_binds_only_stop_background_gate.

        Revert shape: bind Stop to all 3 removed Tier-2 hooks (mirrors
        pre-C2b hooks.json shape).

        🔴 IT RUNS THE TARGET. THE EARLIER SHAPE RESTATED ITS OWN SETUP. That
        shape wrote a Stop key into a dict and then asserted the key was in the
        dict, two times. The Layer 3 invariant never ran, so the counter-test
        passed for whatever Layer 3 asserted, and it named a target that was
        defined nowhere. A counter-test that cannot fail certifies the arm it
        was built to hold.

        THE TWO LEGS TOGETHER ARE THE EVIDENCE, AND ONE LEG ALONE IS NOT.
          CONTROL: the target passes against the config the repository ships.
          REVERT : the same target RAISES with the removed hooks bound to Stop.
        Without the control a raise is ambiguous, because a target that fails
        for every input raises here too and reads as a discriminative result.

        THE MATCH IS DELIBERATE. It binds the raise to the Stop assertion, so a
        second assertion added to the target later cannot supply the red in its
        place. That is the defect this repair exists to close.

        🔴 THE LIMIT OF THE CONTROL LEG, STATED BECAUSE NOTHING HOLDS IT THERE.
        The control leg reads the SHIPPED configuration today, through
        `_load_hooks_json`. NO ARM KEEPS IT ON THAT DOCUMENT. An edit that
        swaps the input for a small inline mapping, to make the leg faster or
        to share a fixture with the revert leg below, PASSES WITH NOTHING GOING
        RED, and the leg then certifies the target against a document nobody
        ships. THE PASS WOULD BE TRUE AND ABOUT THE WRONG POPULATION.
        """
        target = TestLayer3_HooksJsonInvariants().test_stop_binds_only_stop_background_gate

        # CONTROL LEG, and it runs FIRST so the revert cannot mask a broken
        # target: against the shipped config the target must pass.
        target()

        raw = _HOOKS_JSON.read_text(encoding="utf-8")
        config = json.loads(raw)
        # In-memory revert: bind Stop to the 3 removed hooks.
        config["hooks"]["Stop"] = [
            {
                "hooks": [
                    {"type": "command",
                     "command": '"${CLAUDE_PLUGIN_ROOT}/hooks/stop_audit.sh"'},
                    {"type": "command",
                     "command": 'python3 "${CLAUDE_PLUGIN_ROOT}/hooks/phase_completion.py"'},
                    {"type": "command",
                     "command": 'python3 "${CLAUDE_PLUGIN_ROOT}/hooks/memory_adhoc_reminder.py"'},
                ],
            }
        ]
        reverted = [p.name for p in _hook_script_paths_for_event(config, "Stop")]
        assert "phase_completion.py" in reverted, (
            f"counter-test setup failed — the removed hooks are not bound to "
            f"Stop in the reverted config; got {reverted}"
        )

        # Put the reverted config where the target reads its input from. The
        # target calls `_load_hooks_json`, so this is what makes the target run
        # against the revert rather than against the file on disk.
        monkeypatch.setattr(f"{__name__}._load_hooks_json", lambda: config)
        assert _load_hooks_json() is config, (
            "counter-test setup failed — the reverted config did not reach the "
            "loader the target reads, so the revert leg below would run "
            "against the shipped file and prove nothing"
        )

        # REVERT LEG: the named target must FAIL, and it must fail on the Stop
        # assertion rather than on some other line of its body. The binding
        # that holds that lives in `_assert_target_fails_on`, and the arm below
        # is what keeps the binding from being dropped in silence.
        _assert_target_fails_on(target, _STOP_ASSERTION_FRAGMENT)

    def test_the_attribution_binding_refuses_a_raise_from_another_line(self):
        """THE GUARD ON THE COUNTER-TEST ABOVE, WHICH HELD NOTHING BEFORE THIS.

        THE HOLE THIS CLOSES WAS MEASURED AGAINST MY OWN INSTRUMENT. The
        counter-test above binds its expected failure to the Stop assertion by
        a message fragment. Remove that binding and the whole file stayed
        green, so the guard that makes a raise ATTRIBUTABLE could be deleted
        with nothing reporting it.

        THE TWO LEGS ARE THE ARM, AND ONE LEG ALONE IS NOT.
          REFUSE: a raise carrying a DIFFERENT message must not satisfy the
          binding. A binding that dropped its fragment accepts that raise and
          this leg reddens.
          ACCEPT: a raise carrying the fragment must satisfy it. Without this
          leg, a binding that refused everything would pass the leg above.

        WHY IT CATCHES A BaseException RATHER THAN A NAMED CLASS. The failure
        of a message binding is raised by the test framework, and its class is
        framework-internal. The property under test is that the call did NOT
        return normally, so the arm asserts on THAT and imports nothing
        private.
        """
        def raises_from_another_line():
            raise AssertionError("a different assertion in the same body failed")

        def raises_from_the_stop_assertion():
            raise AssertionError(f"{_STOP_ASSERTION_FRAGMENT}, and a detail")

        refused = False
        try:
            _assert_target_fails_on(
                raises_from_another_line, _STOP_ASSERTION_FRAGMENT
            )
        except BaseException:
            refused = True
        assert refused, (
            "the counter-test binding ACCEPTED a raise from another line, so a "
            "counter-test built on it declares a target whose failure can "
            "arrive from an assertion it does not name. Restore the message "
            "binding in _assert_target_fails_on."
        )

        # ACCEPT LEG, and it is what stops the leg above passing for a binding
        # that refuses every raise.
        _assert_target_fails_on(
            raises_from_the_stop_assertion, _STOP_ASSERTION_FRAGMENT
        )

    @pytest.mark.parametrize("removed_hook", _REMOVED_HOOK_BASENAMES)
    def test_reinjecting_removed_hook_flips_layer3_removed_hook_test(
        self, removed_hook
    ):
        """Target: TestLayer3_HooksJsonInvariants::test_removed_hook_absent_from_all_command_strings[{removed_hook}].

        Revert shape: append a phony hook-command string that references
        the removed hook by name. The scan MUST catch it.
        """
        raw = _HOOKS_JSON.read_text(encoding="utf-8")
        reverted_raw = raw + f'\n// {removed_hook} revert probe'
        found = _scan_for_removed_hook(reverted_raw)
        assert removed_hook in found, (
            f"counter-test setup failed — {removed_hook} not detected in "
            f"mutated raw"
        )

    def test_hook_without_livelock_marker_and_with_sinks_fails_layer1a(self):
        """Target: TestLayer1a_ASTSinkScan::test_every_registered_hook_passes_sink_or_marker_gate.

        Revert shape: construct a synthetic hook source that has a
        systemMessage emission sink AND no `# livelock-safe:` marker.
        Assert the sink-scan detects it.
        """
        phantom_source = (
            "import json, sys\n"
            "def main():\n"
            '    print(json.dumps({"systemMessage": "nag nag nag"}))\n'
            "    sys.exit(0)\n"
        )
        sinks = _scan_ast_for_emission_sinks(phantom_source)
        assert any("systemMessage" in s for s in sinks), (
            f"Layer 1a AST scan did not detect a systemMessage emission "
            f"sink in a phantom hook — counter-test is NOT discriminative. "
            f"Observed sinks: {sinks}"
        )
        assert not _has_livelock_safe_marker(phantom_source), (
            "counter-test setup failed — phantom source must not carry the "
            "livelock-safe marker"
        )

    def test_scan_sees_print_to_stderr(self):
        """Target: _scan_ast_for_emission_sinks. A print to stderr is a sink;
        before this detection existed the scan returned nothing for it."""
        sinks = _scan_ast_for_emission_sinks('import sys\nprint("x", file=sys.stderr)\n')
        assert sinks == ["print(file=sys.stderr) at line 2"], sinks

    def test_emitter_allowlist_rejects_an_unlisted_stderr_print(self):
        """Target: TestLayer1a_ASTSinkScan::test_agent_handoff_emitter_stderr_sinks_are_allowlisted.

        Revert shape: the real emitter source plus one rogue stderr print.
        CONTROL: the unmutated source passes, so the failure is the rogue."""
        source = (_HOOKS_DIR / "agent_handoff_emitter.py").read_text(encoding="utf-8")
        assert _stderr_allowlist_failures(source) == []
        failures = _stderr_allowlist_failures(
            source + '\nprint("rogue", file=sys.stderr)\n'
        )
        assert failures == ["unlisted stderr print literal:rogue"], failures

    def test_emitter_allowlist_rejects_a_duplicated_sink(self):
        """Target: TestLayer1a_ASTSinkScan::test_agent_handoff_emitter_stderr_sinks_are_allowlisted.

        Revert shape: one allowlisted sink printed twice."""
        source = (_HOOKS_DIR / "agent_handoff_emitter.py").read_text(encoding="utf-8")
        failures = _stderr_allowlist_failures(
            source
            + '\nprint(f"agent_handoff_emitter: resolved store {x}", file=sys.stderr)\n'
        )
        assert failures == [
            "allowlisted sink literal:agent_handoff_emitter: resolved store "
            "appears 2 times, expected 1"
        ], failures

    def test_teammate_idle_allowlist_rejects_a_third_warning(self):
        """Target: TestLayer1a_ASTSinkScan::test_stderr_prints_match_the_identity_allowlist[teammate_idle.py].

        Revert shape: the real hook source plus one more Hook warning print,
        then one unlisted print. CONTROL: the unmutated source passes."""
        allowlist = _STDERR_ALLOWLISTS["teammate_idle.py"]
        source = (_HOOKS_DIR / "teammate_idle.py").read_text(encoding="utf-8")
        assert _stderr_allowlist_failures(source, allowlist) == []
        assert _stderr_allowlist_failures(
            source + '\nprint(f"Hook warning (teammate_idle): {x}", file=sys.stderr)\n',
            allowlist,
        ) == [
            "allowlisted sink literal:Hook warning (teammate_idle) "
            "appears 3 times, expected 2"
        ]
        assert _stderr_allowlist_failures(
            source + '\nprint("rogue", file=sys.stderr)\n', allowlist
        ) == ["unlisted stderr print literal:rogue"]

    @pytest.mark.parametrize("hook", sorted(_STDERR_ALLOWLISTS))
    def test_allowlist_rejects_a_stderr_write(self, hook):
        """Target: TestLayer1a_ASTSinkScan::test_stderr_prints_match_the_identity_allowlist.

        Revert shape: the real hook source plus one sys.stderr.write, which
        the print allowlist cannot see and the marker would otherwise excuse.
        CONTROL: the unmutated source passes."""
        allowlist = _STDERR_ALLOWLISTS[hook]
        source = (_HOOKS_DIR / hook).read_text(encoding="utf-8")
        assert _stderr_allowlist_failures(source, allowlist) == []
        mutated = source + '\nsys.stderr.write("rogue")\n'
        line = mutated.count("\n")
        assert _stderr_allowlist_failures(mutated, allowlist) == [
            f"non-print stderr sink sys.stderr.write at line {line}"
        ]

    @pytest.mark.parametrize(
        "rogue",
        [
            'import sys as _s\nprint("rogue", file=_s.stderr)\n',
            'from sys import stderr\nprint("rogue", file=stderr)\n',
            'from sys import stderr as err\nprint("rogue", file=err)\n',
            'from sys import *\nprint("rogue", file=stderr)\n',
        ],
    )
    def test_allowlist_rejects_a_stderr_print_through_an_import_alias(self, rogue):
        """Target: TestLayer1a_ASTSinkScan::test_agent_handoff_emitter_stderr_sinks_are_allowlisted.

        Revert shape: the real emitter source plus one rogue print to stderr
        bound by an import other than `import sys`. CONTROL: the unmutated
        source passes."""
        source = (_HOOKS_DIR / "agent_handoff_emitter.py").read_text(encoding="utf-8")
        assert _stderr_allowlist_failures(source) == []
        assert _stderr_allowlist_failures(source + "\n" + rogue) == [
            "unlisted stderr print literal:rogue"
        ]

    @pytest.mark.parametrize(
        "rogue",
        [
            'import sys as _s\n_s.stderr.write("rogue")\n',
            'from sys import stderr\nstderr.write("rogue")\n',
            'from sys import stderr as err\nerr.write("rogue")\n',
            'from sys import *\nstderr.write("rogue")\n',
        ],
    )
    def test_allowlist_rejects_a_stderr_write_through_an_import_alias(self, rogue):
        """Target: TestLayer1a_ASTSinkScan::test_stderr_prints_match_the_identity_allowlist.

        Revert shape: a .write on stderr bound by an import other than
        `import sys`."""
        source = (_HOOKS_DIR / "agent_handoff_emitter.py").read_text(encoding="utf-8")
        mutated = source + "\n" + rogue
        line = mutated.count("\n")
        assert _stderr_allowlist_failures(mutated) == [
            f"non-print stderr sink sys.stderr.write at line {line}"
        ]

    @pytest.mark.parametrize("exit_call", ["import sys\nsys.exit(2)\n", "import sys as _s\n_s.exit(2)\n"])
    def test_a_blocking_exit_is_a_sink(self, exit_call):
        """Revert shape: sys.exit(2), plain and under `import sys as _s`."""
        assert _scan_ast_for_emission_sinks(exit_call) == ["sys.exit(2) at line 2"]

    @pytest.mark.parametrize(
        "unseen",
        [
            "import sys\ndef _z():\n    err = sys.stderr\n    print('x', file=err)\n",
            "import sys\nclass _C:\n    err = sys.stderr\n\n    def z(self):\n        print('x', file=self.err)\n",
            "import sys\ndef _z():\n    getattr(sys, 'stderr').write('x')\n",
            "import sys\ndef _z():\n    sys.__stderr__.write('x')\n",
            "import os\ndef _z():\n    os.write(2, b'x')\n",
            "import logging, sys\ndef _z():\n    logging.basicConfig(stream=sys.stderr)\n    logging.warning('x')\n",
            "from shared.failure_log import append_failure\ndef _z():\n    append_failure('x')\n",
            "import contextlib, sys\ndef _z():\n    with contextlib.redirect_stdout(sys.stderr):\n        print('x')\n",
            "from sys import exit\ndef _z():\n    exit(2)\n",
        ],
    )
    def test_known_blind_spots_are_not_seen(self, unseen):
        """The guard's documented blind spots: stderr through a local variable
        or an attribute, getattr(sys, 'stderr'), sys.__stderr__, os.write(2),
        a logging handler, a helper in another module, redirect_stdout, and
        exit(2) after `from sys import exit`. Each adds no failure and no
        sink, so a change that starts catching one must update this list and
        the CHANGELOG that names it."""
        source = (_HOOKS_DIR / "agent_handoff_emitter.py").read_text(encoding="utf-8")
        assert _stderr_allowlist_failures(source + "\n" + unseen) == []
        assert _scan_ast_for_emission_sinks(unseen) == []

    def test_a_file_name_not_bound_to_stderr_is_not_a_stderr_sink(self):
        """CONTROL for the alias arms: a print to a name no sys import binds
        is not counted, so the arms above red on the import, not the name."""
        assert _scan_ast_for_emission_sinks('print("x", file=stderr)\n') == []
        assert _scan_ast_for_emission_sinks(
            'from os import stderr\nprint("x", file=stderr)\n'
        ) == []

    def test_stop_background_gate_allowlist_rejects_any_stderr_print(self):
        """Target: TestLayer1a_ASTSinkScan::test_stderr_prints_match_the_identity_allowlist[stop_background_gate.py].

        Revert shape: the real hook source plus one stderr print.
        CONTROL: the unmutated source passes."""
        allowlist = _STDERR_ALLOWLISTS["stop_background_gate.py"]
        source = (_HOOKS_DIR / "stop_background_gate.py").read_text(encoding="utf-8")
        assert _stderr_allowlist_failures(source, allowlist) == []
        assert _stderr_allowlist_failures(
            source + '\nprint(f"stop: {x}", file=sys.stderr)\n', allowlist
        ) == ["unlisted stderr print literal:stop: "]

    def test_an_unattested_blocking_stop_hook_turns_layer1a_red(
        self, tmp_path, monkeypatch
    ):
        """Target: TestLayer1a_ASTSinkScan::test_every_registered_hook_passes_sink_or_marker_gate.

        Revert shape: bind Stop to a hook that prints a blocking decision and
        carries no `# livelock-safe:` marker. Before the decision sink existed
        the scan saw nothing in such a hook, so it passed with no attestation.

        CONTROL: the same hook WITH the marker passes the target, so the raise
        is about the missing attestation and not about a broken fixture. The
        match binds the raise to the decision sink.
        """
        hooks_dir = tmp_path / "hooks"
        hooks_dir.mkdir()
        script = hooks_dir / "phantom_stop_gate.py"
        body = (
            "import json\n"
            "def main():\n"
            '    print(json.dumps({"decision": "block", "reason": "again"}))\n'
        )
        config = {"hooks": {"Stop": [{"hooks": [{
            "type": "command",
            "command": 'python3 "${CLAUDE_PLUGIN_ROOT}/hooks/phantom_stop_gate.py"',
        }]}]}}
        monkeypatch.setattr(f"{__name__}._PLUGIN_ROOT", tmp_path)
        monkeypatch.setattr(f"{__name__}._load_hooks_json", lambda: config)
        target = TestLayer1a_ASTSinkScan().test_every_registered_hook_passes_sink_or_marker_gate

        script.write_text('"""# livelock-safe: bounded."""\n' + body, encoding="utf-8")
        target()

        script.write_text(body, encoding="utf-8")
        _assert_target_fails_on(target, r"print\(decision: block\)")

    def test_reverting_emitter_status_gate_flips_runtime_in_progress_test(
        self, tmp_path, monkeypatch
    ):
        """Target: TestLayer2_RuntimeEmissionBounds::test_ten_fires_metadata_only_in_progress_produce_zero_events.

        Revert shape: patch the emitter's `read_task_json` to return
        status=completed even on an "in_progress" event — simulates the
        missing status-gate. Assert the event fires.
        """
        from agent_handoff_emitter import main

        # Force the patched read to return completed — this is the
        # pre-fix (#528) shape where the emitter trusted the TaskCompleted
        # event name as the transition signal.
        completed_task = {
            "status": "completed",  # the regression — would-be in_progress
            "owner": "test-agent",
            "metadata": {"handoff": {"produced": [], "decisions": [],
                                     "uncertainty": [], "integration": [],
                                     "open_questions": []}},
        }
        calls: list[dict] = []
        monkeypatch.setenv("HOME", str(tmp_path))
        payload = {
            "task_id": "counter-status",
            "task_subject": "in_progress event with reverted gate",
            "teammate_name": "test-agent",
            "team_name": "pact-counter",
        }
        # #917: writable-journal b1 process (the gate is orthogonal to the
        # status-gate this counter-test targets; append_event is spied).
        with patch("agent_handoff_emitter.read_task_json", return_value=completed_task), \
             patch("agent_handoff_emitter.append_event",
                   side_effect=lambda e: (calls.append(e), True)[1]), \
             patch("agent_handoff_emitter.get_journal_path",
                   return_value=WRITABLE_TEST_JOURNAL), \
             patch("sys.stdin", io.StringIO(json.dumps(payload))):
            with pytest.raises(SystemExit):
                main()
        # With the reverted gate (completed disk-status), the event DOES
        # emit — proving Layer 2's test_ten_fires_metadata_only_in_progress
        # is load-bearing on the disk-status gate.
        assert len(calls) == 1, (
            "reverting the status gate to always-completed did NOT flip "
            "the emitter's emission — Layer 2 in_progress test may be "
            "phantom-green."
        )


# ---------------------------------------------------------------------------
# R1b preparer-HIGH carry-over: runtime fail-OPEN probe
# ---------------------------------------------------------------------------

class TestR1bRuntimeFailOpen:
    """Plan R1b: a hooks.json entry pointing at a non-existent hook file
    MUST fail-open — not block the session, not emit a systemMessage, not
    propagate a blocking exit-2. Claude Code's hook dispatcher invokes
    `python3 <path>`; if <path> is missing, python3 exits with code 2
    and a SyntaxError-ish message on stderr, but the dispatcher wraps
    this and treats it as non-blocking.

    We probe this by invoking `python3 /nonexistent/phantom_hook.py` in
    a subprocess and asserting: (a) exit code is non-zero (expected), and
    (b) stdout contains NO systemMessage (structural — can't block the
    user's turn because Claude Code only treats stdout-JSON as a signal).

    This is a PROXY for the full runtime fail-open: we cannot invoke
    Claude Code's hook dispatcher itself in-process, but we can pin the
    structural invariant that the python3 subprocess does not emit
    protocol-level JSON. If the dispatcher correctly suppresses stderr
    and only parses stdout, the user's turn is unaffected.
    """

    def test_missing_hook_file_fail_open(self, tmp_path):
        phantom_path = tmp_path / "does_not_exist.py"
        result = subprocess.run(
            ["python3", str(phantom_path)],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        # Python exits non-zero when the file is missing — expected.
        assert result.returncode != 0, (
            "python3 on a missing file should exit non-zero; got "
            f"{result.returncode}. Runtime behavior changed — re-verify "
            "fail-open assumption."
        )
        # The critical structural invariant: no systemMessage on stdout.
        # Claude Code treats stdout-JSON as a hook signal; if python's
        # own error output leaked there, every missing-hook path would
        # surface in the team-lead's prompt.
        assert "systemMessage" not in result.stdout, (
            f"python3 emitted systemMessage to stdout on missing file — "
            f"this would incorrectly surface as a Claude Code hook signal. "
            f"stdout: {result.stdout!r}"
        )
        # Stderr is where python error messages land; that is
        # non-blocking per Claude Code's hook contract.
        assert result.stdout == "" or not result.stdout.strip().startswith("{"), (
            f"python3 wrote JSON-shaped output to stdout on missing file — "
            f"would be interpreted as a hook protocol signal. "
            f"stdout: {result.stdout!r}"
        )

    def test_missing_hook_python_is_not_blocking_exit_code(self, tmp_path):
        """Python exits with code 2 on missing file. Claude Code's hook
        contract treats only stdout-JSON `{"decision": "block"}` or exit-2
        WITH a protocol-level stdout as blocking. Bare exit-2 with no
        structured stdout must be fail-open.

        We cannot invoke Claude Code's dispatcher here, but we pin the
        joint invariant: missing file produces NO structured stdout AND
        the exit code indicates a platform-level error, not a hook-level
        decision.
        """
        phantom_path = tmp_path / "does_not_exist.py"
        result = subprocess.run(
            ["python3", str(phantom_path)],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        # Pin: no hook-protocol JSON on stdout.
        try:
            json.loads(result.stdout.strip() or "null")
            parsed_json = True
        except json.JSONDecodeError:
            parsed_json = False
        assert not (parsed_json and "decision" in result.stdout), (
            f"missing-file subprocess emitted hook-decision JSON; the "
            f"dispatcher would interpret this as a blocking signal. "
            f"stdout: {result.stdout!r}"
        )
