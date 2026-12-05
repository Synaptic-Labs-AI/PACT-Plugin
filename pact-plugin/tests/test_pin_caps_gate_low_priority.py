"""
LOW-priority coverage for pin_caps_gate.py addressing backend-coder-7's
HANDOFF items and auditor-2's residual sweep.

Items covered:
  1. failure_log classification assertions for the gate's error paths
     (_FAIL_BASELINE_READ, _FAIL_DECISION, _FAIL_UNEXPECTED). Every failure
     allows, a file the gate cannot read included.
  2. concurrent access — near-simultaneous hook invocations, which read
     the file without a lock, all complete and agree.

Item 3 (CLI parse_known_args silent-accept) is already covered in
test_pin_caps_phantom_green.py::TestPhantomGreen_CliBypass.

Item 4 (prune-memory.md end-to-end mock-curator integration) is already
covered in test_prune_memory_integration.py.
"""

import json
import os
import subprocess
import threading
from pathlib import Path

import pytest

from helpers import make_claude_md_with_pins, make_pin_entry, point_resolver_at, CHILD_PYTHON  # noqa: E402


# ---------------------------------------------------------------------------
# failure_log classification assertions
# ---------------------------------------------------------------------------


@pytest.fixture
def gate_with_captured_failures(tmp_path, monkeypatch, pact_context):
    """Capture append_failure calls without writing to the real ring buffer.

    Returns dict with:
        claude_md — Path to on-disk CLAUDE.md
        failures  — list appended to on every append_failure call
                    ({"classification", "error", "source"})
    """
    claude_md = tmp_path / "CLAUDE.md"
    pact_context(
        team_name="test-team",
        session_id="session-fail-log",
        project_dir=str(tmp_path),
    )

    point_resolver_at(monkeypatch, tmp_path)

    failures = []

    def _capture(classification, error=None, cwd=None, source=None):
        failures.append({
            "classification": classification,
            "error": error,
            "source": source,
        })

    # Patch in the gate module where append_failure is called.
    import pin_caps_gate
    monkeypatch.setattr(pin_caps_gate, "append_failure", _capture)

    return {"claude_md": claude_md, "failures": failures}


# Text an exception raised while reading a CLAUDE.md could carry. No hook
# message or failure record may repeat it.
SENTINEL = "### a pin title read from CLAUDE.md"


def _call_gate(input_data):
    # #878: the gate now keys lead-detection on is_lead (the harness-set
    # agent_type), not the old empty-resolve_agent_name heuristic. Default to a
    # LEAD frame (the unmarked case these DENY tests assume) unless the caller
    # supplies an explicit agent_type.
    from pin_caps_gate import _check_tool_allowed
    if "agent_type" not in input_data:
        input_data = {**input_data, "agent_type": "pact-orchestrator"}
    return _check_tool_allowed(input_data)


def _build_over_cap():
    entries = [make_pin_entry(title=f"Pin{i}", body_chars=4) for i in range(13)]
    return make_claude_md_with_pins(entries)


class TestFailureLogClassification:
    """Every fail-open bypass MUST record a failure_log entry with a
    correct classification (invariant #4). Without this, post-hoc
    diagnostics cannot distinguish between the gate's error paths.
    """

    def test_baseline_read_failure_records_classification(
        self, gate_with_captured_failures, monkeypatch
    ):
        """_FAIL_BASELINE_READ fires when the baseline read raises IOError."""
        env = gate_with_captured_failures
        # Write a legitimate file, then force _read_baseline to return
        # the error branch by patching it.
        env["claude_md"].write_text(
            make_claude_md_with_pins([
                make_pin_entry(title=f"Pin{i}", body_chars=4) for i in range(3)
            ]),
            encoding="utf-8",
        )
        import pin_caps_gate
        monkeypatch.setattr(
            pin_caps_gate,
            "_read_baseline",
            lambda _: (None, pin_caps_gate._FAIL_BASELINE_READ),
        )

        # Edit with unreadable baseline → fail-open (Edit is asymmetric-
        # exempt) AND classification recorded.
        result = _call_gate({
            "tool_name": "Edit",
            "tool_input": {
                "file_path": str(env["claude_md"]),
                "old_string": "x",
                "new_string": "y",
                "replace_all": False,
            },
        })
        assert result is None
        assert len(env["failures"]) == 1
        assert env["failures"][0]["classification"] == "pin_caps_gate_baseline_read"
        assert env["failures"][0]["source"] == "Edit"

    def test_decision_failure_allows_and_records_classification(
        self, gate_with_captured_failures, monkeypatch
    ):
        """A failure inside the cap decision allows, with the error advisory,
        and records _FAIL_DECISION."""
        env = gate_with_captured_failures
        env["claude_md"].write_text(
            make_claude_md_with_pins([
                make_pin_entry(title=f"Pin{i}", body_chars=4) for i in range(3)
            ]),
            encoding="utf-8",
        )
        from shared import pin_growth

        def raising_growth(*args, **kwargs):
            raise RuntimeError(SENTINEL)

        monkeypatch.setattr(pin_growth, "pin_growth", raising_growth)
        result = _call_gate({
            "tool_name": "Write",
            "tool_input": {"file_path": str(env["claude_md"]), "content": _build_over_cap()},
        })
        assert result is None
        decision_failures = [
            f for f in env["failures"]
            if f["classification"] == "pin_caps_gate_decision"
        ]
        assert len(decision_failures) == 1
        assert "RuntimeError" in decision_failures[0]["error"]
        assert SENTINEL not in decision_failures[0]["error"]

    def test_malformed_tool_input_allows_and_records_classification(
        self, gate_with_captured_failures, monkeypatch
    ):
        """An Edit whose new_string is not a string cannot be simulated: main()
        allows and records _FAIL_UNEXPECTED."""
        env = gate_with_captured_failures
        env["claude_md"].write_text(
            make_claude_md_with_pins([
                make_pin_entry(title=f"Pin{i}", body_chars=4) for i in range(3)
            ]),
            encoding="utf-8",
        )
        import io
        import pin_caps_gate

        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({
            "tool_name": "Edit",
            "agent_type": "pact-orchestrator",
            "tool_input": {"file_path": str(env["claude_md"]), "old_string": "x", "new_string": 5},
        })))
        with pytest.raises(SystemExit) as exc_info:
            pin_caps_gate.main()
        assert exc_info.value.code == 0
        unexpected = [f for f in env["failures"] if f["classification"] == "pin_caps_gate_unexpected"]
        assert len(unexpected) == 1 and "TypeError" in unexpected[0]["error"]

    def test_unexpected_failure_records_classification(
        self, tmp_path, monkeypatch, pact_context
    ):
        """_FAIL_UNEXPECTED fires from main()'s outer except.

        This path is exercised by forcing the decision to raise.
        main() catches, appends failure_log with _FAIL_UNEXPECTED, and
        fail-opens with suppressOutput + exit 0.
        """
        pact_context(
            team_name="test-team",
            session_id="session-unexpected",
            project_dir=str(tmp_path),
        )

        import pin_caps_gate

        failures = []

        def _capture(classification, error=None, cwd=None, source=None):
            failures.append({
                "classification": classification,
                "error": error,
                "source": source,
            })

        monkeypatch.setattr(pin_caps_gate, "append_failure", _capture)
        monkeypatch.setattr(
            pin_caps_gate,
            "_gate",
            lambda _: (_ for _ in ()).throw(RuntimeError(SENTINEL)),
        )

        import io
        stdin_payload = json.dumps({
            "tool_name": "Edit",
            "tool_input": {
                "file_path": str(tmp_path / "CLAUDE.md"),
                "old_string": "",
                "new_string": "",
            },
        })
        monkeypatch.setattr("sys.stdin", io.StringIO(stdin_payload))

        with pytest.raises(SystemExit) as exc_info:
            pin_caps_gate.main()
        assert exc_info.value.code == 0
        unexpected_failures = [
            f for f in failures
            if f["classification"] == "pin_caps_gate_unexpected"
        ]
        assert len(unexpected_failures) == 1
        # Source carries the tool_name for post-hoc correlation.
        assert unexpected_failures[0]["source"] == "Edit"
        # Error carries the exception type only: an exception's text can hold
        # CLAUDE.md text, which no PACT record or message may carry.
        assert unexpected_failures[0]["error"] == "RuntimeError"

    @pytest.mark.claude_md_ambient  # §11.3.1 (a)/M3: counter/absence outcome
    def test_a_write_over_an_unreadable_file_records_classification(
        self, gate_with_captured_failures
    ):
        """A Write over a CLAUDE.md the gate cannot read is allowed, and the
        read failure is still recorded in failure_log."""
        env = gate_with_captured_failures
        # A CLAUDE.md that resolves but cannot be read (a directory) →
        # IsADirectoryError on read → _FAIL_BASELINE_READ.
        env["claude_md"].mkdir()
        result = _call_gate({
            "tool_name": "Write",
            "tool_input": {
                "file_path": str(env["claude_md"]),
                "content": _build_over_cap(),
            },
        })
        assert result is None, result
        read_failures = [
            f for f in env["failures"]
            if f["classification"] == "pin_caps_gate_baseline_read"
        ]
        assert len(read_failures) == 1
        assert read_failures[0]["source"] == "Write"

    def test_write_parse_failure_over_cap_allows(
        self, gate_with_captured_failures, monkeypatch
    ):
        """A parse failure no longer refuses a Write: the decision allows with
        its error advisory and records _FAIL_DECISION."""
        env = gate_with_captured_failures
        env["claude_md"].write_text(
            make_claude_md_with_pins([
                make_pin_entry(title=f"Pin{i}", body_chars=4) for i in range(3)
            ]),
            encoding="utf-8",
        )
        from shared import pin_growth

        def raising_parse(_):
            raise RuntimeError("synthetic parse failure")

        monkeypatch.setattr(pin_growth, "parse", raising_parse)
        result = _call_gate({
            "tool_name": "Write",
            "tool_input": {"file_path": str(env["claude_md"]), "content": _build_over_cap()},
        })
        assert result is None
        decision_failures = [
            f for f in env["failures"]
            if f["classification"] == "pin_caps_gate_decision"
        ]
        assert len(decision_failures) == 1
        assert decision_failures[0]["source"] == "Write"

    def test_write_parse_failure_under_cap_allows(
        self, gate_with_captured_failures, monkeypatch
    ):
        """The same parse failure under the cap allows too."""
        env = gate_with_captured_failures
        env["claude_md"].write_text(
            make_claude_md_with_pins([
                make_pin_entry(title=f"Pin{i}", body_chars=4) for i in range(3)
            ]),
            encoding="utf-8",
        )
        from shared import pin_growth

        def raising_parse(_):
            raise RuntimeError("synthetic parse failure")

        monkeypatch.setattr(pin_growth, "parse", raising_parse)
        under_cap_content = make_claude_md_with_pins([
            make_pin_entry(title=f"P{i}", body_chars=4) for i in range(3)
        ])
        result = _call_gate({
            "tool_name": "Write",
            "tool_input": {"file_path": str(env["claude_md"]), "content": under_cap_content},
        })
        assert result is None


class TestExceptionTextStaysOut:
    """A hook message names an exception by its type, never by its text, which
    can hold CLAUDE.md text."""

    def test_the_decision_error_advisory_names_the_type_only(self, monkeypatch):
        from shared import pin_growth

        def raising_growth(*args, **kwargs):
            raise RuntimeError(SENTINEL)

        monkeypatch.setattr(pin_growth, "pin_growth", raising_growth)
        before = _build_over_cap()
        decision = pin_growth.pin_cap_decision(before, before, use_timer=False)
        assert decision.verdict == "ALLOW_ADVISORY" and decision.cause == "error", decision
        assert decision.reason == "PACT could not check the pin cap: RuntimeError"

    def test_the_load_failure_message_names_the_type_only(self, capsys):
        """stderr keeps the exception's text for a broken install: the module
        loads before the hook reads any CLAUDE.md (pinned below)."""
        import pin_caps_gate

        with pytest.raises(SystemExit) as exc_info:
            pin_caps_gate._emit_load_failure_allow("module imports", ImportError(SENTINEL))
        assert exc_info.value.code == 0
        out, err = capsys.readouterr()
        message = json.loads(out)["systemMessage"]
        assert message.endswith("(module imports): ImportError") and SENTINEL not in message
        assert err.strip() == f"{message}: {SENTINEL}"

    def test_loading_the_gate_module_reads_no_claude_md(self, tmp_path):
        """The load-failure handler runs while the module loads, so its
        exception cannot hold CLAUDE.md text as long as loading reads none."""
        import pin_caps_gate

        (tmp_path / ".claude").mkdir()
        for path in (tmp_path / "CLAUDE.md", tmp_path / ".claude" / "CLAUDE.md"):
            path.write_text(_build_over_cap(), encoding="utf-8")
        script = (
            "import sys\n"
            "from pathlib import Path\n"
            "opened = []\n"
            "sys.addaudithook(lambda event, args: opened.append(str(args[0])) "
            "if event == 'open' and args and isinstance(args[0], (str, bytes)) else None)\n"
            "import pin_caps_gate\n"
            "loading = sum(Path(p).name.casefold() == 'claude.md' for p in opened)\n"
            "count = len(opened)\n"
            f"pin_caps_gate._read_baseline(Path({str(tmp_path / 'CLAUDE.md')!r}))\n"
            "print(loading, sum(Path(p).name.casefold() == 'claude.md' for p in opened[count:]))\n"
        )
        result = subprocess.run([CHILD_PYTHON, "-c", script], capture_output=True, text=True, cwd=tmp_path,
                                env={**os.environ, "CLAUDE_PROJECT_DIR": str(tmp_path),
                                     "PYTHONPATH": str(Path(pin_caps_gate.__file__).parent)}, timeout=600)
        assert result.returncode == 0, result.stderr
        loading, control = (int(count) for count in result.stdout.split())
        # None while loading. The control only shows the hook sees a read: on
        # Python 3.9 one read_text is two open events (io.open, then os.open
        # through pathlib's opener), so it is at least one, not exactly one.
        assert loading == 0 and control >= 1, result.stdout


# ---------------------------------------------------------------------------
# Concurrent gate calls
# ---------------------------------------------------------------------------


class TestFileLockContention:
    """The gate reads CLAUDE.md without a lock. Near-simultaneous hook
    invocations must all complete, without a torn result or a hang.

    Uses threading.Barrier(N+1) — the standard pattern from MEMORY.md
    (feedback_threading_barrier_race_detection). Each reader thread
    calls the gate; we assert every thread returns a consistent result.
    """

    def test_two_concurrent_gate_calls_both_complete(
        self, tmp_path, monkeypatch, pact_context
    ):
        """Two concurrent Edit gate calls against the same CLAUDE.md
        both terminate with sensible results (no deadlock).

        Both calls target an under-cap state → both ALLOW, and none blocks.
        """
        claude_md = tmp_path / "CLAUDE.md"
        entries = [
            make_pin_entry(title=f"Pin{i}", body_chars=4) for i in range(3)
        ]
        claude_md.write_text(
            make_claude_md_with_pins(entries), encoding="utf-8"
        )
        pact_context(
            team_name="test-team",
            session_id="session-concurrent",
            project_dir=str(tmp_path),
        )

        point_resolver_at(monkeypatch, tmp_path)

        N_THREADS = 4
        barrier = threading.Barrier(N_THREADS)
        results: list = [None] * N_THREADS
        errors: list = [None] * N_THREADS

        def worker(idx):
            try:
                barrier.wait(timeout=600.0)  # Release all threads in sync.
                results[idx] = _call_gate({
                    "tool_name": "Edit",
                    "tool_input": {
                        "file_path": str(claude_md),
                        "old_string": "x",
                        "new_string": "y",
                        "replace_all": False,
                    },
                })
            except Exception as e:  # noqa: BLE001 — test-scope capture
                errors[idx] = e

        threads = [
            threading.Thread(target=worker, args=(i,)) for i in range(N_THREADS)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=600.0)
            assert not t.is_alive(), (
                "a gate call hung — worker did not terminate"
            )

        # No thread raised.
        assert all(e is None for e in errors), f"errors: {errors}"
        # All N threads got the same (None — under-cap ALLOW) result.
        assert all(r is None for r in results), f"results: {results}"

    def test_concurrent_denies_all_see_consistent_deny_reason(
        self, tmp_path, monkeypatch, pact_context
    ):
        """All concurrent over-cap Writes deny with the SAME reason —
        no observable torn state.
        """
        claude_md = tmp_path / "CLAUDE.md"
        # Pre-load at-cap baseline.
        entries = [
            make_pin_entry(title=f"Pin{i}", body_chars=4) for i in range(12)
        ]
        claude_md.write_text(
            make_claude_md_with_pins(entries), encoding="utf-8"
        )
        pact_context(
            team_name="test-team",
            session_id="session-concurrent-deny",
            project_dir=str(tmp_path),
        )

        point_resolver_at(monkeypatch, tmp_path)

        N_THREADS = 4
        barrier = threading.Barrier(N_THREADS)
        results: list = [None] * N_THREADS

        def worker(idx):
            barrier.wait(timeout=600.0)
            results[idx] = _call_gate({
                "tool_name": "Write",
                "tool_input": {
                    "file_path": str(claude_md),
                    "content": _build_over_cap(),
                },
            })

        threads = [
            threading.Thread(target=worker, args=(i,)) for i in range(N_THREADS)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=600.0)
            assert not t.is_alive()

        # All threads denied with the same rendered reason.
        assert all(r is not None for r in results)
        assert all("Pin count cap" in r for r in results)
        # Identical reason strings — no torn state produced a divergent
        # count value in the rendered text.
        assert len(set(results)) == 1, (
            f"concurrent gate calls produced divergent deny reasons: {set(results)}"
        )
