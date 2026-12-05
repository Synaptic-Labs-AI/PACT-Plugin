"""The in-band record must be the certifying run's true account.

Each scenario runs a REAL pytest session in a rig checkout that carries the
plugin module and a marker, then reads the record the plugin wrote. The
record is checked field by field against the run's known outcome, and the
real ``scripts/verify_full_run.py`` is run against it so the record's schema
is tested where it is consumed, not only where it is produced.

The deletion proof for the record is the same as for the rest of the lane:
a record that exists only on success cannot evidence a failure, so the
failing-session scenario asserts the file still exists.
"""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import ci_contract
from ci_full_run_record import (
    OWNER_ENV,
    RECORD_NAME,
    WORKER_OUTPUT_KEY,
    FullRunRecord,
    aggregate_worker_collection_counts,
)
from helpers import env_without_pytest_vars, CHILD_PYTHON

PLUGIN = Path(__file__).with_name("ci_full_run_record.py")
COLLECTION_RECORD_NAME = ".full-collection-record.json"

PASSING_SUITE = '''\
import pytest


def test_pass():
    assert True


def test_skip():
    pytest.skip("legitimate skip")


@pytest.mark.xfail
def test_xfail():
    assert False


@pytest.mark.xfail
def test_xpass():
    assert True
'''

FAILING_SUITE = '''\
def test_fail():
    assert False
'''

RIG_CONFTEST = '''\
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "tests"))
from ci_full_run_record import FullRunRecord


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("full-run-record"):
        config.pluginmanager.register(FullRunRecord(), "full-run-record")
'''


NESTING_SUITE = '''\
import os
import subprocess
import sys
from pathlib import Path

RECORD = Path(os.environ["GITHUB_WORKSPACE"]) / "{record_name}"


def test_a_nested_session_runs_while_the_outer_one_is_open():
    plugin_root = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    if os.environ.get("RIG_NESTED_UNCLAIMED") == "1":
        env.pop("{owner}", None)
    proc = subprocess.run(
        [{python}, "-m", "pytest", "-q", "-p", "no:cacheprovider",
         "-p", "no:randomly",
         str(plugin_root / "inner_case.py")],
        cwd=str(plugin_root), capture_output=True, text=True, env=env,
        timeout=120)
    assert "2 passed" in proc.stdout, proc.stdout + proc.stderr
    expect_written = os.environ.get("RIG_NESTED_UNCLAIMED") == "1"
    assert RECORD.exists() is expect_written, (
        "nested session record state was not the expected one")
'''.replace("{owner}", OWNER_ENV).replace(
    "{record_name}", RECORD_NAME).replace(
    "{python}", repr(str(CHILD_PYTHON)))

INNER_CASE = '''\
def test_inner_one():
    assert True


def test_inner_two():
    assert True
'''

SILENT_REMOVAL_CONFTEST = '''

def pytest_collection_modifyitems(items):
    del items[-1]
'''


def _rig(tmp_path, suite_text, extra_conftest=""):
    root = tmp_path / "rig"
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "marketplace.json").write_text(
        "{}", encoding="utf-8")
    plugin_root = root / "pact-plugin"
    (plugin_root / "tests").mkdir(parents=True)
    shutil.copy2(PLUGIN, plugin_root / "tests" / PLUGIN.name)
    (plugin_root / "conftest.py").write_text(
        RIG_CONFTEST + extra_conftest, encoding="utf-8")
    (plugin_root / "tests" / "test_sample.py").write_text(
        suite_text, encoding="utf-8")
    workspace = root / "workspace"
    workspace.mkdir()
    return root, plugin_root, workspace


def _child_environ():
    """This process's environment without any PYTEST_* name, so a child pytest
    takes no PYTEST_ADDOPTS, PYTEST_PLUGINS or PYTEST_DISABLE_PLUGIN_AUTOLOAD
    (nor this session's xdist or current-test names) from the shell that runs
    the suite. A rig adds back what it sets on purpose."""
    return env_without_pytest_vars()


def _run(plugin_root, workspace=None, args=(), gated=True, extra_env=None):
    env = _child_environ()
    env.pop("GITHUB_ACTIONS", None)
    env.pop("GITHUB_WORKSPACE", None)
    # The certifying session that runs THIS module has claimed ownership;
    # the rig session is a fresh outermost session and must claim its own.
    env.pop(OWNER_ENV, None)
    if gated:
        env["GITHUB_ACTIONS"] = "true"
    if workspace is not None:
        env["GITHUB_WORKSPACE"] = str(workspace)
    env.update(extra_env or {})
    proc = subprocess.run(
        [CHILD_PYTHON, "-m", "pytest", "-q", "-p", "no:cacheprovider",
         "-p", "no:randomly",
         *args],
        cwd=str(plugin_root), capture_output=True, text=True, env=env,
        timeout=180)
    return proc


def _record(workspace):
    return json.loads((workspace / RECORD_NAME).read_text(encoding="utf-8"))


def _allowlist_for(record):
    """An allowlist admitting exactly the record's own skip sites.

    A record with no skips gets an empty allowlist: the verifier fails on
    any entry no skip uses, so a placeholder entry would fail the rig.
    """
    return {"schema_version": 1, "about": "rig allowlist", "entries": [
        {"file": site["file"], "reason": site["reason"], "match": "exact",
         "allowed": site["count"]} for site in record["skip_sites"]]}


def _verify(root, record_path, collection_count=None, allowlist=None):
    """Run the real verifier against the record and a matching collection record.

    The collection record is written beside the run record with the run's
    own collected count (or `collection_count`), and the allowlist admits
    the record's own skips (or is `allowlist`), so each scenario reaches the
    condition it is about rather than a collection or skip mismatch.
    """
    record = json.loads(Path(record_path).read_text(encoding="utf-8"))
    allowlist_path = Path(record_path).with_name("skip-allowlist.json")
    allowlist_path.write_text(json.dumps(
        allowlist if allowlist is not None else _allowlist_for(record)),
        encoding="utf-8")
    collection = Path(record_path).with_name(COLLECTION_RECORD_NAME)
    collection.write_text(json.dumps({
        "schema_version": 1,
        "collected_items": (record["collected"] if collection_count is None
                            else collection_count),
        "run_id": os.environ.get("GITHUB_RUN_ID"),
        "run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
    }), encoding="utf-8")
    verifier = ci_contract.require_root("the full-run verifier") / "scripts" / "verify_full_run.py"
    proc = subprocess.run(
        [CHILD_PYTHON, str(verifier), "--record", str(record_path),
         "--collection-record", str(collection),
         "--skip-allowlist", str(allowlist_path)],
        capture_output=True, text=True, timeout=120)
    return proc


def test_a_passing_session_records_skips_and_xfail_xpass(tmp_path):
    root, plugin_root, workspace = _rig(tmp_path, PASSING_SUITE)
    proc = _run(plugin_root, workspace)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    record = _record(workspace)
    assert not (root / RECORD_NAME).exists(), (
        "the record must land under GITHUB_WORKSPACE, never the repo root")
    assert record["schema_version"] == 3
    # The skip is recorded as the -ra summary prints it: plugin-relative
    # path, verbatim reason, no "Skipped: " prefix. The xfail is not a skip.
    assert record["skip_sites"] == [{
        "file": "tests/test_sample.py", "reason": "legitimate skip",
        "count": 1}], record["skip_sites"]
    assert record["items_before_modifyitems"] == 4
    assert record["items_after_modifyitems"] == 4
    assert record["run_id"] == os.environ.get("GITHUB_RUN_ID")
    assert record["run_attempt"] == os.environ.get("GITHUB_RUN_ATTEMPT")
    assert record["collected"] == 4
    assert record["passed"] == 1
    assert record["skipped"] == 1
    assert record["xfailed"] == 1
    assert record["xpassed"] == 1
    assert record["failed"] == 0
    assert record["errors"] == 0
    assert record["deselected"] == 0
    assert record["exitstatus"] == 0
    assert len(record["terminal_node_ids"]) == record["collected"]
    assert len(set(record["terminal_node_ids"])) == record["collected"]
    # The summary line is the terminal source, not a fabricated string: the
    # counts part appears in the run's own output.
    assert record["summary_line"]
    counts_part = record["summary_line"].split(" in ")[0]
    assert counts_part in proc.stdout
    # ci_contract's parser is used here so it is exercised by a real summary.
    assert ci_contract.summary_line(record["summary_line"]) == record["summary_line"]
    parsed = ci_contract.summary_counts(record["summary_line"])
    assert parsed["passed"] == 1 and parsed["skipped"] == 1
    verdict = _verify(root, workspace / RECORD_NAME)
    assert verdict.returncode == 0, verdict.stderr
    assert "FULL-RUN-OK" in verdict.stdout


def test_a_failing_session_still_writes_the_record(tmp_path):
    root, plugin_root, workspace = _rig(tmp_path, FAILING_SUITE)
    proc = _run(plugin_root, workspace)
    assert proc.returncode != 0
    record = _record(workspace)
    assert record["failed"] == 1
    assert record["exitstatus"] != 0
    assert len(record["terminal_node_ids"]) == record["collected"] == 1
    verdict = _verify(root, workspace / RECORD_NAME)
    assert verdict.returncode == 1
    assert "RUN-VERIFY-FAILURE FAILED:" in verdict.stderr


CENSUS = Path(__file__).with_name("child_pytest_census.py")

# The child-pytest census behind a plain conftest sessionfinish, as its Plugin
# runs it in the suite: a sessionfinish that raises the session's status after
# pytest has passed the old one to every sessionfinish hook.
CENSUS_CONFTEST = '''

import importlib.util as _util

_spec = _util.spec_from_file_location("child_pytest_census", {census!r})
_census = _util.module_from_spec(_spec)
_spec.loader.exec_module(_census)
_census.install()


def pytest_sessionfinish(session):
    _census.finish(session)
'''.format(census=str(CENSUS))

SWALLOWED_MISS_SUITE = '''\
import subprocess
import sys


def test_swallows_a_census_refusal():
    try:
        subprocess.run([{python}, "-m", "pytest", "--version"],
                       capture_output=True, timeout=60)
    except Exception:
        pass
{tail}
'''


def test_generated_suites_launch_by_the_passed_interpreter() -> None:
    """The generated suites embed the absolute interpreter the parent passes
    instead of a raw sys.executable spelling, so the fixture is not safe only
    because its parent happens to launch it correctly."""
    python = repr(str(CHILD_PYTHON))
    assert "sys.executable" not in NESTING_SUITE
    assert python in NESTING_SUITE
    assert "sys.executable" not in SWALLOWED_MISS_SUITE
    assert "{python}" in SWALLOWED_MISS_SUITE
    rendered = SWALLOWED_MISS_SUITE.format(tail="", python=python)
    assert python in rendered and "sys.executable" not in rendered


def test_the_record_carries_the_status_a_census_raised(tmp_path):
    """MUTANT: the recorder writes the status pytest passed to sessionfinish, or
    runs before the census. Every test passed, the census raised the session to
    1, and the record must say 1 where the process exits 1."""
    root, plugin_root, workspace = _rig(
        tmp_path, SWALLOWED_MISS_SUITE.format(
            tail="", python=repr(str(CHILD_PYTHON))), CENSUS_CONFTEST)
    proc = _run(plugin_root, workspace)
    output = proc.stdout + proc.stderr
    assert "CHILD PYTEST CENSUS: 1 " in output and "1 passed" in output, output
    assert proc.returncode == 1, output
    record = _record(workspace)
    assert (record["failed"], record["errors"], record["exitstatus"]) == (0, 0, 1), record


def test_an_interrupted_session_keeps_its_status_in_the_record(tmp_path):
    """MUTANT: the census overwrites the session's status with 1. An interrupted
    session exits 2 and its record must say 2, census miss or not."""
    tail = "\n\ndef test_interrupts():\n    raise KeyboardInterrupt\n"
    root, plugin_root, workspace = _rig(
        tmp_path, SWALLOWED_MISS_SUITE.format(
            tail=tail, python=repr(str(CHILD_PYTHON))), CENSUS_CONFTEST)
    proc = _run(plugin_root, workspace)
    output = proc.stdout + proc.stderr
    assert "CHILD PYTEST CENSUS: 1 " in output, output
    assert proc.returncode == 2, output
    assert _record(workspace)["exitstatus"] == 2


def test_serial_deselection_reflects_the_deselection_events_not_the_item_list(tmp_path):
    root, plugin_root, workspace = _rig(tmp_path, PASSING_SUITE)
    proc = _run(plugin_root, workspace, ["-k", "test_pass or test_skip"])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    record = _record(workspace)
    assert record["deselected"] == 2, record
    assert record["collected"] == 2
    verdict = _verify(root, workspace / RECORD_NAME)
    assert verdict.returncode == 1
    assert "RUN-VERIFY-FAILURE DESELECTED:" in verdict.stderr


def test_the_serial_record_consumes_the_hook_accumulation(tmp_path, monkeypatch):
    """The record's serial deselected count is the recorder's own counter.

    In a real session the counter and the terminal reporter's stats are
    equal, so this rig makes them disagree on purpose: the hook counted 2,
    the fake reporter's stats claim 3. The record must carry the hook's 2 —
    the same counter the worker-publish role reads — and a regression to a
    stats read reddens here. The counts are driven through the recorder's
    real hooks: the collection wrapper (opened and closed, as a hook caller
    would drive it) and pytest_deselected.
    """
    record = _controller(tmp_path, monkeypatch)
    items = [object(), object(), object(), object()]
    wrapper = record.pytest_collection_modifyitems(None, None, items)
    next(wrapper)
    wrapper.close()
    record.pytest_deselected([object(), object()])
    session = _fake_session(tmp_path, testscollected=4,
                            options={"tx": [], "dist": "no"})
    original_get_plugin = session.config.pluginmanager.get_plugin

    def _dissenting_reporter(name):
        reporter = original_get_plugin(name)
        if reporter is not None:
            reporter.stats = {
                "passed": [object()],
                "deselected": [object(), object(), object()],
            }
        return reporter

    monkeypatch.setattr(session.config.pluginmanager, "get_plugin",
                        _dissenting_reporter)
    record.pytest_sessionfinish(session, 0)
    written = json.loads((tmp_path / RECORD_NAME).read_text(encoding="utf-8"))
    assert written["deselected"] == 2, written
    assert written["items_before_modifyitems"] == 4, written
    assert written["items_after_modifyitems"] == 4, written


def test_an_ungated_local_run_writes_nothing(tmp_path):
    root, plugin_root, workspace = _rig(tmp_path, PASSING_SUITE)
    proc = _run(plugin_root, workspace, gated=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not (workspace / RECORD_NAME).exists(), (
        "a run with GITHUB_ACTIONS unset wrote a record; ordinary local runs "
        "must write nothing")
    assert not (root / RECORD_NAME).exists()


def test_a_gated_run_without_a_workspace_writes_nothing_and_says_so(tmp_path):
    root, plugin_root, _ = _rig(tmp_path, PASSING_SUITE)
    proc = _run(plugin_root, workspace=None, gated=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not (root / RECORD_NAME).exists(), (
        "a gated run with no GITHUB_WORKSPACE must not fall back to the repo "
        "root")
    assert "GITHUB_WORKSPACE is empty" in proc.stderr

def test_a_collect_only_session_writes_nothing(tmp_path):
    """A collection is not a run, so it never leaves a run record behind."""
    root, plugin_root, workspace = _rig(tmp_path, PASSING_SUITE)
    proc = _run(plugin_root, workspace, ["--collect-only"])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not (workspace / RECORD_NAME).exists(), (
        "a collect-only session wrote a run record")


def test_a_nested_session_cannot_stand_in_for_the_outer_one(tmp_path):
    """Only the outermost gated session writes; a nested one is silent.

    The rig's single test spawns a nested gated session that inherits the
    whole environment and checks, while the outer session is still open,
    that the nested run left no record. The record that exists afterwards is
    the outer session's: one test, not the nested session's two.
    """
    root, plugin_root, workspace = _rig(tmp_path, NESTING_SUITE)
    (plugin_root / "inner_case.py").write_text(INNER_CASE, encoding="utf-8")
    proc = _run(plugin_root, workspace)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    record = _record(workspace)
    assert record["collected"] == 1 and record["passed"] == 1, record
    assert record["terminal_node_ids"] == [
        "tests/test_sample.py::"
        "test_a_nested_session_runs_while_the_outer_one_is_open"], record


def test_an_unclaimed_nested_session_would_write(tmp_path):
    """Counter-arm: without the ownership claim the nested session writes.

    This proves the nested session in the arm above is gated and reaches
    the writer, so its silence there is the ownership claim at work and not
    an inert rig.
    """
    root, plugin_root, workspace = _rig(tmp_path, NESTING_SUITE)
    (plugin_root / "inner_case.py").write_text(INNER_CASE, encoding="utf-8")
    proc = _run(plugin_root, workspace,
                extra_env={"RIG_NESTED_UNCLAIMED": "1"})
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_an_unreported_item_removal_fails_the_verifier(tmp_path):
    """A hook that drops an item without deselecting it is caught."""
    root, plugin_root, workspace = _rig(
        tmp_path, PASSING_SUITE, extra_conftest=SILENT_REMOVAL_CONFTEST)
    proc = _run(plugin_root, workspace)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    record = _record(workspace)
    assert record["items_before_modifyitems"] == 4, record
    assert record["items_after_modifyitems"] == 3, record
    assert record["deselected"] == 0, record
    assert record["passed"] == 1, record
    verdict = _verify(root, workspace / RECORD_NAME)
    assert verdict.returncode == 1, verdict.stdout + verdict.stderr
    assert "RUN-VERIFY-FAILURE COLLECTION-HOOK-NARROWING:" in verdict.stderr


# --- xdist aggregation: the policy runs in CI; the seam is probe-only ---


def _agg(triples, collected, ready=None):
    """Aggregate triples reported by nodes gw0, gw1, ... in order.

    ``ready`` defaults to exactly the reporting nodes, so a test about the
    triples' content never refuses on the population.
    """
    by_node = {f"gw{index}": triple for index, triple in enumerate(triples)}
    return aggregate_worker_collection_counts(
        by_node, collected, set(by_node) if ready is None else ready)


def test_the_aggregate_is_the_triple_every_worker_agrees_on():
    assert _agg([(4, 4, 0), (4, 4, 0)], 4) == (4, 4, 0)


def test_the_aggregate_is_not_a_sum_of_workers():
    """Every worker collected the whole corpus; a sum would be 16."""
    assert _agg([(4, 4, 0)] * 4, 4) == (4, 4, 0)


def test_disagreeing_workers_have_no_faithful_aggregate():
    assert _agg([(4, 4, 0), (4, 3, 0)], 4) is None


def test_an_aggregate_inconsistent_with_collected_is_refused():
    assert _agg([(4, 4, 0)], 3) is None


def test_the_aggregate_carries_a_narrowed_triple():
    """The identity reads AFTER, not BEFORE or DESELECTED.

    Every other fixture here has before == after and deselected == 0, so a
    check on the wrong element passes them all; this is the only case that
    can tell ``triples[0][1]`` from ``triples[0][0]`` or ``triples[0][2]``.
    The triple is a legitimate deselection (4 taken to 3, one reported), which
    must be RETURNED rather than refused so the verifier can see it.
    """
    assert _agg([(4, 3, 1)], 3) == (4, 3, 1)


def test_no_worker_reports_have_no_aggregate():
    assert _agg([], 4) is None
    assert _agg([None], 4) is None


def test_a_non_integer_triple_value_has_no_aggregate():
    """float and bool are the shapes the identity check cannot reject.

    ``4.0 == 4`` and ``True == 1``, so without the type guard each would be
    returned as a faithful triple. A None entry would be caught downstream by
    the collected check and so would not exercise this guard. The third
    element is asserted separately: a guard that checked only before/after
    would miss it.
    """
    assert _agg([(4.0, 4.0, 0)], 4) is None
    assert _agg([(True, True, 0)], 1) is None
    assert _agg([(4, 4, 0.0)], 4) is None


def test_a_non_integer_collected_has_no_aggregate():
    assert _agg([(4, 4, 0)], 4.0) is None
    assert _agg([(1, 1, 0)], True) is None


def test_an_input_of_the_wrong_length_has_no_aggregate():
    """An input of the wrong length is refused, not unpacked.

    Both lengths are kept in one test on purpose: the 2-element case is the
    migration trap (a value that used to be the shape now has to be refused),
    and a separate test could be deleted without this one noticing.
    """
    assert _agg([(4, 3)], 3) is None
    assert _agg([(4, 4, 0, 0)], 4) is None


def test_a_lost_worker_has_no_aggregate():
    """A ready worker that never reported leaves no aggregate.

    One triple from two ready workers is indistinguishable, by content, from
    a faithful aggregate over the survivors; only the ready set tells them
    apart.
    """
    assert _agg([(4, 4, 0)], 4, ready={"gw0", "gw1"}) is None
    # Control: the same population with every ready worker reporting does
    # aggregate, so the refusal is not a blanket one.
    assert _agg([(4, 4, 0), (4, 4, 0)], 4, ready={"gw0", "gw1"}) == (4, 4, 0)


def test_a_report_from_a_node_that_never_became_ready_has_no_aggregate():
    """The reporting set must EQUAL the ready set, not merely cover it.

    Equal sizes are kept on purpose: a size comparison would accept a report
    from gw1 standing in for a ready gw2 that never reported.
    """
    assert _agg([(4, 4, 0), (4, 4, 0)], 4, ready={"gw0", "gw2"}) is None


_DISTRIBUTED = {"numprocesses": 2, "tx": ["popen", "popen"], "dist": "load"}


def _fake_session(tmp_path, *, testscollected, options=None,
                  workerinput=None, workeroutput=None):
    """A session carrying only the attributes the recorder's finish hook reads.

    Nothing of xdist is imitated beyond its contract with this plugin: a
    worker's config has ``workerinput`` and ``workeroutput``, a controller's
    has neither, and ``options`` are the option values xdist leaves after
    parsing (``-n 2`` sets ``tx`` to two popen specs and ``dist`` to load).
    """

    class _Option:
        collectonly = False

    for name, value in (_DISTRIBUTED if options is None else options).items():
        setattr(_Option, name, value)

    class _Elapsed:
        seconds = 0

    class _SessionStart:
        @staticmethod
        def elapsed():
            return _Elapsed()

    class _Reporter:
        # One passing test keeps the verifier's NOTHING-PASSED check from
        # masking the collection failure a test is about.
        stats = {"passed": [object()], "deselected": []}
        _session_start = _SessionStart()

        @staticmethod
        def build_summary_stats_line():
            return ([("1 passed", None)], None)

    class _PluginManager:
        @staticmethod
        def get_plugin(name):
            return _Reporter() if name == "terminalreporter" else None

    class _InvocationParams:
        dir = tmp_path

    class _Config:
        option = _Option()
        pluginmanager = _PluginManager()
        invocation_params = _InvocationParams()

    _Config.workerinput = workerinput
    if workeroutput is not None:
        _Config.workeroutput = workeroutput

    class _Session:
        config = _Config()
        exitstatus = 0

    _Session.testscollected = testscollected
    return _Session()


def _node(gateway_id, triple=None):
    """A worker node as the controller's hooks see it: an id and its output."""
    output = {} if triple is None else {WORKER_OUTPUT_KEY: triple}
    return SimpleNamespace(gateway=SimpleNamespace(id=gateway_id),
                           workeroutput=output)


def _controller(tmp_path, monkeypatch):
    """A recorder that owns the record, as the certifying controller does."""
    monkeypatch.setattr("ci_full_run_record._gated_repo_root", lambda: None)
    monkeypatch.setenv("GITHUB_WORKSPACE", str(tmp_path))
    record = FullRunRecord()
    record._root = tmp_path
    return record


def test_a_lost_worker_leaves_the_record_fields_null(tmp_path, monkeypatch,
                                                     capsys):
    """The refusal reaches the record, and the diagnostic names both sets.

    A null field is what makes the verifier fail closed; the printed ready
    nodes and triples are what lets a lost worker be told from a
    disagreement in the log.
    """
    record = _controller(tmp_path, monkeypatch)
    record.pytest_testnodeready(_node("gw0"))
    record.pytest_testnodeready(_node("gw1"))
    record.pytest_testnodedown(_node("gw0", (4, 4, 0)), None)
    record.pytest_sessionfinish(_fake_session(tmp_path, testscollected=4), 0)

    record_path = tmp_path / RECORD_NAME
    written = json.loads(record_path.read_text(encoding="utf-8"))
    assert written["items_before_modifyitems"] is None, written
    assert written["items_after_modifyitems"] is None, written
    err = capsys.readouterr().err
    assert "ready nodes ['gw0', 'gw1']" in err, err
    assert "(4, 4, 0)" in err, err
    # The controller never collects, so its own deselected count (0) is a
    # number nobody measured; with no aggregate it must not be recorded.
    assert written["deselected"] is None, written

    # The nulls are only worth anything if the gate fails closed on them,
    # and on one of the nulled fields rather than on an unrelated condition.
    verdict = _verify(tmp_path, record_path)
    assert verdict.returncode == 1, verdict.stdout + verdict.stderr
    assert any(f"RUN-VERIFY-FAILURE BAD-FIELD-{field}:" in verdict.stderr
               for field in ("DESELECTED", "ITEMS_BEFORE_MODIFYITEMS",
                             "ITEMS_AFTER_MODIFYITEMS")), verdict.stderr


def test_a_worker_publishes_its_own_triple_for_the_controller(tmp_path,
                                                            monkeypatch):
    """A worker's finish hook puts (before, after, deselected) under the key.

    The counts differ in every position, so publishing one count in another's
    place cannot pass: before-as-after in particular would hide a collection
    hook that dropped an item, because every worker would agree on it.
    A worker never owns the record, so this also pins that the publish runs
    ahead of the ownership guard.
    """
    monkeypatch.setattr("ci_full_run_record._gated_repo_root", lambda: None)
    record = FullRunRecord()
    record._items_before = 4
    record._items_after = 3
    record.pytest_deselected(["x"])
    output = {}
    session = _fake_session(tmp_path, testscollected=3, workerinput={},
                            workeroutput=output)
    record.pytest_sessionfinish(session, 0)
    assert output == {WORKER_OUTPUT_KEY: (4, 3, 1)}


def test_the_controller_records_the_triple_its_workers_agreed_on(
        tmp_path, monkeypatch):
    """Ready and down events carry the agreed triple into the record.

    The deselected count is deliberately not ``before - after``: a record
    that derived it, or took the controller's own stats (always 0 under
    xdist), would show a different number here.
    """
    record = _controller(tmp_path, monkeypatch)
    for gateway_id in ("gw0", "gw1"):
        record.pytest_testnodeready(_node(gateway_id))
    for gateway_id in ("gw0", "gw1"):
        record.pytest_testnodedown(_node(gateway_id, (5, 3, 1)), None)
    record.pytest_sessionfinish(_fake_session(tmp_path, testscollected=3), 0)

    written = json.loads((tmp_path / RECORD_NAME).read_text(encoding="utf-8"))
    assert (written["items_before_modifyitems"],
            written["items_after_modifyitems"],
            written["deselected"]) == (5, 3, 1), written


def test_the_recorder_identifies_ready_workers(tmp_path, monkeypatch):
    """The ready set comes from pytest_testnodeready, keyed on the node id.

    Without this hook the refusal is inert: the ready set stays empty and a
    lost worker's short population aggregates as if it were complete. A
    repeated announcement from one node stays one node.
    """
    record = _controller(tmp_path, monkeypatch)
    for gateway_id in ("gw0", "gw1", "gw1"):
        record.pytest_testnodeready(_node(gateway_id))
    assert record._ready_nodes == {"gw0", "gw1"}


def test_a_recorder_that_does_not_own_the_record_ignores_worker_events(
        monkeypatch):
    """Both node hooks are inert in a session that never claimed the record.

    A nested session carries the recorder too; only the owning controller's
    population may decide the aggregate.
    """
    monkeypatch.setattr("ci_full_run_record._gated_repo_root", lambda: None)
    record = FullRunRecord()
    assert record._root is None
    record.pytest_testnodeready(_node("gw0"))
    record.pytest_testnodedown(_node("gw0", (4, 4, 0)), None)
    assert record._ready_nodes == set()
    assert record._worker_triples == {}


def test_a_repeated_down_event_cannot_stand_in_for_a_lost_worker(
        tmp_path, monkeypatch):
    """xdist can report one node down twice; that is still one worker.

    Two ready nodes and two down events, both from gw0: counted, the events
    would match the ready population and aggregate; identified, gw1 is
    missing and the aggregate is refused.
    """
    record = _controller(tmp_path, monkeypatch)
    for gateway_id in ("gw0", "gw1"):
        record.pytest_testnodeready(_node(gateway_id))
    record.pytest_testnodedown(_node("gw0", (4, 4, 0)), None)
    record.pytest_testnodedown(_node("gw0", (4, 4, 0)), None)
    record.pytest_sessionfinish(_fake_session(tmp_path, testscollected=4), 0)
    written = json.loads((tmp_path / RECORD_NAME).read_text(encoding="utf-8"))
    assert written["items_after_modifyitems"] is None, written


def test_a_repeated_down_event_with_a_different_report_is_unprovable(
        tmp_path, monkeypatch):
    """A node that reports two different triples has no trustworthy one.

    Neither report may win: keeping the last would let a late report replace
    the one the node first gave, and keeping the first would ignore the
    contradiction.
    """
    record = _controller(tmp_path, monkeypatch)
    record.pytest_testnodeready(_node("gw0"))
    record.pytest_testnodedown(_node("gw0", (4, 4, 0)), None)
    record.pytest_testnodedown(_node("gw0", (4, 3, 0)), None)
    assert record._worker_triples == {"gw0": None}


def test_distribution_by_tx_without_n_reaches_the_diagnostic(
        tmp_path, monkeypatch, capsys):
    """``--tx`` with a dist mode distributes without ``-n``.

    xdist then leaves ``numprocesses`` unset, so a check on ``-n`` alone
    would treat the run as serial: no diagnostic, and the controller's own
    deselected count recorded as if measured. The control is the same
    session with distribution off, which must stay silent.
    """
    tx_only = {"numprocesses": None, "tx": ["popen", "popen"], "dist": "load"}
    record = _controller(tmp_path, monkeypatch)
    record.pytest_sessionfinish(
        _fake_session(tmp_path, testscollected=4, options=tx_only), 0)
    written = json.loads((tmp_path / RECORD_NAME).read_text(encoding="utf-8"))
    assert "no faithful cross-worker collection aggregate" in (
        capsys.readouterr().err)
    assert written["deselected"] is None, written

    serial = {"numprocesses": 0, "tx": [], "dist": "no"}
    record = _controller(tmp_path, monkeypatch)
    record.pytest_sessionfinish(
        _fake_session(tmp_path, testscollected=4, options=serial), 0)
    written = json.loads((tmp_path / RECORD_NAME).read_text(encoding="utf-8"))
    assert "cross-worker" not in capsys.readouterr().err
    assert written["deselected"] == 0, written


def test_the_recorder_counts_deselected_items_from_the_hook(monkeypatch):
    """The published deselected count comes from pytest_deselected.

    Under xdist the controller never collects, so its own stats report 0 and
    a controller-sourced count would be a number nobody measured. This is
    the only CI-visible pin on the source: the hook fires in the session
    that deselected, and the triple carries what it counted.
    """
    monkeypatch.setattr("ci_full_run_record._gated_repo_root", lambda: None)
    record = FullRunRecord()
    record.pytest_deselected(["a", "b", "c"])
    record.pytest_deselected(["d"])
    assert record._deselected == 4


WORKER_ITEM_ID_MISMATCH_CONFTEST = '''

def pytest_collection_modifyitems(session, config, items):
    worker = getattr(config, "workerinput", {}).get("workerid")
    if worker is None:
        return
    for item in items:
        if item.name == "test_pass":
            item._id = item.nodeid.replace("test_pass", f"test_pass_{worker}")
'''


def test_xdist_workers_agree_and_the_record_verifies(tmp_path):
    """Identical worker collections produce a verifiable schema-v3 record."""
    pytest.importorskip("xdist")
    root, plugin_root, workspace = _rig(tmp_path, PASSING_SUITE)
    proc = _run(plugin_root, workspace,
                args=("-n", "2", "--dist", "loadfile"))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    record = _record(workspace)
    assert record["items_before_modifyitems"] == 4, record
    assert record["items_after_modifyitems"] == 4, record
    assert record["collected"] == 4, record
    verdict = _verify(root, workspace / RECORD_NAME)
    assert verdict.returncode == 0, verdict.stdout + verdict.stderr
    assert "FULL-RUN-OK" in verdict.stdout, verdict.stdout


def test_xdist_same_count_different_item_ids_are_refused(tmp_path):
    """A same-count collection ID mismatch fails pytest and the verifier."""
    pytest.importorskip("xdist")
    root, plugin_root, workspace = _rig(
        tmp_path, PASSING_SUITE,
        extra_conftest=WORKER_ITEM_ID_MISMATCH_CONFTEST)
    proc = _run(plugin_root, workspace,
                args=("-n", "2", "--dist", "loadfile"))
    output = proc.stdout + proc.stderr
    assert proc.returncode != 0, output
    assert "Different tests were collected" in output, output
    record = _record(workspace)
    assert record["collected"] == 4, record
    assert record["errors"] == 1, record
    assert record["exitstatus"] != 0, record
    verdict = _verify(root, workspace / RECORD_NAME)
    assert verdict.returncode == 1, verdict.stdout + verdict.stderr
    assert "RUN-VERIFY-FAILURE ERRORS:" in verdict.stderr, verdict.stderr


def test_xdist_narrowing_reaches_the_narrowing_check(tmp_path):
    """A silent per-worker item removal fails the narrowing verifier check."""
    pytest.importorskip("xdist")
    root, plugin_root, workspace = _rig(
        tmp_path, PASSING_SUITE, extra_conftest=SILENT_REMOVAL_CONFTEST)
    proc = _run(plugin_root, workspace,
                args=("-n", "2", "--dist", "loadfile"))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    record = _record(workspace)
    assert record["items_before_modifyitems"] == 4, record
    assert record["items_after_modifyitems"] == 3, record
    assert record["deselected"] == 0, record
    verdict = _verify(root, workspace / RECORD_NAME)
    assert verdict.returncode == 1, verdict.stdout + verdict.stderr
    assert "RUN-VERIFY-FAILURE COLLECTION-HOOK-NARROWING:" in verdict.stderr, (
        verdict.stderr)


NESTED_XDIST_ENV_CONFTEST = '''

import json
import os


def pytest_sessionstart(session):
    if getattr(session.config, "workerinput", None) is not None:
        return
    marker = Path(os.environ["GITHUB_WORKSPACE"]) / ".controller-xdist-env"
    marker.write_text(json.dumps(sorted(
        name for name in os.environ if name.startswith("PYTEST_XDIST_"))),
        encoding="utf-8")
'''


def test_nested_session_does_not_inherit_outer_xdist_environment(
        tmp_path, monkeypatch):
    """The nested controller starts without any of the parent's xdist variables."""
    _, plugin_root, workspace = _rig(
        tmp_path, PASSING_SUITE, extra_conftest=NESTED_XDIST_ENV_CONFTEST)
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw1")
    monkeypatch.setenv("PYTEST_XDIST_WORKER_COUNT", "4")
    monkeypatch.setenv("PYTEST_XDIST_TESTRUNUID", "outer-run")
    proc = _run(plugin_root, workspace)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    marker = workspace / ".controller-xdist-env"
    assert json.loads(marker.read_text(encoding="utf-8")) == []


EIGHT_PASSING_SUITE = "".join(
    f"def test_{name}():\n    assert True\n\n" for name in "abcdefgh")

LATE_WORKER_INTERNAL_ERROR_CONFTEST = '''

import os
import time

import pytest


def pytest_testnodedown(node, error):
    if node.gateway.id != "gw0":
        return
    marker = Path(os.environ["GITHUB_WORKSPACE"]) / ".gw0-down"
    marker.write_text("down\\n", encoding="utf-8")


def _wait_for_gw0_down():
    marker = Path(os.environ["GITHUB_WORKSPACE"]) / ".gw0-down"
    deadline = time.monotonic() + 10
    while not marker.exists():
        if time.monotonic() >= deadline:
            raise RuntimeError(
                "LATE-WORKER-SYNCHRONIZATION-FAILURE: "
                "gw0 down marker not observed")
        time.sleep(0.01)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtestloop(session):
    worker = getattr(session.config, "workerinput", {}).get("workerid")
    yield
    if worker == "gw1":
        _wait_for_gw0_down()
        raise RuntimeError("internal error on gw1 after its tests")
'''


def test_xdist_exit_zero_internal_error_is_refused_by_the_ready_set(
        tmp_path):
    """A worker lost after passing its tests fails closed on the ready set."""
    pytest.importorskip("xdist")
    root, plugin_root, workspace = _rig(
        tmp_path, EIGHT_PASSING_SUITE,
        extra_conftest=LATE_WORKER_INTERNAL_ERROR_CONFTEST)
    proc = _run(plugin_root, workspace, args=("-n", "2"))
    output = proc.stdout + proc.stderr
    assert proc.returncode == 0, output
    # gw1 must fail with its own error after gw0 went down; a timed-out wait
    # also raises late and exits 0, so only its absence proves the ordering.
    assert "internal error on gw1 after its tests" in output, output
    assert "LATE-WORKER-SYNCHRONIZATION-FAILURE" not in output, output
    record = _record(workspace)
    assert (record["exitstatus"], record["passed"]) == (0, 8), record
    assert record["items_before_modifyitems"] is None, record
    assert record["items_after_modifyitems"] is None, record
    assert record["deselected"] is None, record
    verdict = _verify(root, workspace / RECORD_NAME)
    assert verdict.returncode == 1, verdict.stdout + verdict.stderr
    assert "RUN-VERIFY-FAILURE BAD-FIELD-DESELECTED:" in verdict.stderr, (
        verdict.stderr)


MODULE_SKIP_SUITE = '''\
import pytest

pytest.skip("module unavailable here", allow_module_level=True)


def test_never():
    assert True
'''


def _shifted(suite_text, lines):
    """The same suite with blank lines above it, so every skip moves."""
    return "\n" * lines + suite_text


def test_a_moved_skip_records_the_same_site_and_still_verifies(tmp_path):
    """The allowlist key carries no line number, so moving code is harmless."""
    root, plugin_root, workspace = _rig(tmp_path / "a", PASSING_SUITE)
    assert _run(plugin_root, workspace).returncode == 0
    before = _record(workspace)
    allowlist = _allowlist_for(before)
    root2, plugin_root2, workspace2 = _rig(
        tmp_path / "b", _shifted(PASSING_SUITE, 40))
    proc = _run(plugin_root2, workspace2)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    after = _record(workspace2)
    assert after["skip_sites"] == before["skip_sites"]
    verdict = _verify(root2, workspace2 / RECORD_NAME, allowlist=allowlist)
    assert verdict.returncode == 0, verdict.stderr


def test_an_unlisted_skip_fails_the_verifier_by_name(tmp_path):
    root, plugin_root, workspace = _rig(tmp_path, PASSING_SUITE)
    assert _run(plugin_root, workspace).returncode == 0
    allowlist = {"schema_version": 1, "entries": [{
        "file": "tests/test_sample.py", "reason": "some other reason",
        "match": "exact", "allowed": 1}]}
    verdict = _verify(root, workspace / RECORD_NAME, allowlist=allowlist)
    assert verdict.returncode == 1
    assert "RUN-VERIFY-FAILURE SKIP-UNLISTED:" in verdict.stderr
    assert "legitimate skip" in verdict.stderr


def test_a_module_level_skip_is_recorded_as_a_site(tmp_path):
    root, plugin_root, workspace = _rig(tmp_path, PASSING_SUITE)
    (plugin_root / "tests" / "test_module_skip.py").write_text(
        MODULE_SKIP_SUITE, encoding="utf-8")
    proc = _run(plugin_root, workspace, ["-ra"])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    record = _record(workspace)
    assert {"file": "tests/test_module_skip.py",
            "reason": "module unavailable here",
            "count": 1} in record["skip_sites"], record["skip_sites"]
    assert sum(site["count"] for site in record["skip_sites"]) == (
        record["skipped"]), record
    # The recorded site is the one -ra prints.
    assert "tests/test_module_skip.py:3: module unavailable here" in (
        proc.stdout), proc.stdout
    assert record["skipped_at_collection"] == 1, record
    verdict = _verify(root, workspace / RECORD_NAME)
    assert verdict.returncode == 0, verdict.stderr


def test_xdist_module_skip_accounting_matches_serial(tmp_path):
    """Serial and xdist runs record the same module-skip accounting."""
    pytest.importorskip("xdist")
    records = []
    for label, args in (
            ("serial", ("-ra",)),
            ("xdist", ("-ra", "-n", "2", "--dist", "loadfile"))):
        root, plugin_root, workspace = _rig(tmp_path / label, PASSING_SUITE)
        (plugin_root / "tests" / "test_module_skip.py").write_text(
            MODULE_SKIP_SUITE, encoding="utf-8")
        proc = _run(plugin_root, workspace, args)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        record = _record(workspace)
        verdict = _verify(root, workspace / RECORD_NAME)
        assert verdict.returncode == 0, verdict.stdout + verdict.stderr
        assert "FULL-RUN-OK" in verdict.stdout, verdict.stdout
        records.append(record)

    serial, distributed = records
    for key in ("collected", "passed", "skipped", "skipped_at_collection",
                "deselected", "exitstatus", "skip_sites"):
        assert distributed[key] == serial[key], (key, serial, distributed)
    assert len(distributed["terminal_node_ids"]) == len(
        serial["terminal_node_ids"])
    for record in records:
        terminal_ids = record["terminal_node_ids"]
        assert len(terminal_ids) == record["collected"], record
        assert len(set(terminal_ids)) == len(terminal_ids), record


def test_the_verifier_and_the_recorder_name_the_same_record_file():
    """One file name, two homes: scripts/ cannot import from tests/.

    The recorder's constant is the source of truth; the verifier's copy is
    pinned to it here, so changing one without the other reddens.
    """
    verifier = ci_contract.require_root("the full-run verifier") / "scripts" / "verify_full_run.py"
    spec = importlib.util.spec_from_file_location("verify_full_run", verifier)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.RECORD_NAME == RECORD_NAME, (module.RECORD_NAME, RECORD_NAME)


def test_the_gitignore_lists_the_record_file():
    """A run record must never be committed, so .gitignore names it exactly."""
    root = ci_contract.require_root("the gitignore record entry")
    lines = [line.strip() for line in
             (root / ".gitignore").read_text(encoding="utf-8").splitlines()]
    assert RECORD_NAME in lines, (
        f".gitignore has no line {RECORD_NAME!r}; a renamed record would be "
        f"committable")


_PLUGIN_ROOT = Path(__file__).resolve().parents[1]


def _plugin_file(plugin):
    """The file a hook's plugin was loaded from: a module's own, or the module
    that defines a plugin object's class."""
    name = getattr(plugin, "__file__", None) or getattr(
        sys.modules.get(type(plugin).__module__), "__file__", None)
    return Path(name).resolve() if name else None


def _sessionfinish_order_problems(config):
    """Why the recorder would not read the final exit status in this process:
    a sessionfinish hook of the suite's own (any plugin loaded from under
    pact-plugin/) that pytest calls after the recorder, the CI environment
    binding's hook called before another of the suite's (its note names the
    status they left), or a missing member of the hooks known to raise the
    status today."""
    manager = config.pluginmanager
    recorder = manager.get_plugin("full-run-record")
    if recorder is None:
        return ["the full-run-record plugin is not registered"]
    # pluggy calls a hook's implementations last-listed first; wrappers wrap
    # the calls rather than taking a turn among them.
    calls = [impl for impl in reversed(config.hook.pytest_sessionfinish.get_hookimpls())
             if not (impl.hookwrapper or getattr(impl, "wrapper", False))]
    last = [impl.plugin for impl in calls].index(recorder)
    suite = {}
    for position, impl in enumerate(calls):
        where = _plugin_file(impl.plugin)
        if impl.plugin is recorder or where is None or _PLUGIN_ROOT not in where.parents:
            continue
        suite[where.relative_to(_PLUGIN_ROOT).as_posix()] = position
    problems = ["%s's sessionfinish runs after the recorder's" % name
                for name, position in sorted(suite.items()) if position > last]
    binding = suite.get("tests/ci_environment_binding.py")
    if binding is not None:
        problems += ["%s's sessionfinish runs after the CI binding's" % name
                     for name, position in sorted(suite.items())
                     if position > binding and name != "tests/ci_environment_binding.py"]
    for member in ("tests/conftest.py", "tests/home_census.py",
                   "tests/child_pytest_census.py", "tests/ci_environment_binding.py"):
        if member not in suite:
            problems.append("%s registers no sessionfinish hook in this process" % member)
    return problems


def test_the_recorder_reads_the_status_after_every_suite_sessionfinish_hook(request):
    """In this process (an xdist worker under the suite's own -n runs, else the
    only process), every sessionfinish hook loaded from under pact-plugin/ is
    ordered before the recorder's, and before the CI binding's, so the status
    the censuses raise is the one both read. This row COMPUTES the order from
    the registrations of the suite's own running session, which the probe below
    cannot see; the probe below is the one that OBSERVES pytest's call order."""
    assert _sessionfinish_order_problems(request.config) == []


# A plugin for a real child session. Once every sessionfinish implementation is
# registered it wraps each one (not the wrappers, which take no turn) with a spy
# that records the implementation's file as it is called, so the order is the
# one pytest really calls them in, never one worked out from the registrations.
# The spy replaces pluggy's HookImpl.function, the attribute pluggy 1.x's
# _multicall reads at call time (`hook_impl.function(*args)`); a pluggy that
# stopped reading it would record no call, and the test's member check fails.
_ORDER_PROBE = """
import json
import os
import sys
from pathlib import Path

import pytest

_CALLS = []
_ROOT = Path(os.environ["PACT_ORDER_PROBE_ROOT"]).resolve()


def _where(plugin):
    name = getattr(plugin, "__file__", None) or getattr(
        sys.modules.get(type(plugin).__module__), "__file__", None)
    if not name:
        return "<unknown>"
    path = Path(name).resolve()
    return path.relative_to(_ROOT).as_posix() if _ROOT in path.parents else "<outside>"


def _spy(function, where):
    def spy(*args, **kwargs):
        _CALLS.append(where)
        return function(*args, **kwargs)
    return spy


@pytest.hookimpl(trylast=True)
def pytest_sessionstart(session):
    for impl in session.config.hook.pytest_sessionfinish.get_hookimpls():
        if not (impl.hookwrapper or getattr(impl, "wrapper", False)):
            impl.function = _spy(impl.function, _where(impl.plugin))


@pytest.hookimpl(hookwrapper=True)
def pytest_sessionfinish(session):
    yield
    where = getattr(session.config, "workerinput", {}).get("workerid", "controller")
    path = os.path.join(os.environ["PACT_ORDER_PROBE_DIR"], where + ".json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(_CALLS, handle)
"""

# The sessionfinish implementations that raise the exit status (the clock-shift
# census through tests/conftest.py, the HOME and child-pytest censuses through
# their Plugins), the CI binding that names the status they left, and the
# recorder that must read it last.
_STATUS_RAISERS = ("tests/conftest.py", "tests/home_census.py", "tests/child_pytest_census.py")
_BINDING = "tests/ci_environment_binding.py"
_RECORDER = "tests/ci_full_run_record.py"


def _observed_order_problems(calls):
    """Why an observed sessionfinish call sequence would not let the recorder
    read the final status, or the CI binding name it. Reads only the calls."""
    suite = [where for where in calls if not where.startswith("<")]
    problems = ["%s was called %d time(s), not once" % (member, suite.count(member))
                for member in (*_STATUS_RAISERS, _BINDING, _RECORDER)
                if suite.count(member) != 1]
    if problems:
        return problems
    if suite[-1] != _RECORDER:
        problems.append("the recorder was not the suite's last sessionfinish call: %s" % suite)
    binding = suite.index(_BINDING)
    problems += ["%s was called after the CI binding" % member
                 for member in _STATUS_RAISERS if suite.index(member) > binding]
    return problems


def test_the_recorder_reads_the_status_last_on_the_controller_and_a_worker(tmp_path):
    """A real `-n 1` session rooted at the plugin. On the controller and on its
    worker, the observed sessionfinish calls put every status-raising census
    before the CI binding and the recorder last among the suite's calls. The
    order is watched as pytest calls the implementations, not computed."""
    pytest.importorskip("xdist")
    (tmp_path / "pact_order_probe.py").write_text(_ORDER_PROBE, encoding="utf-8")
    results = tmp_path / "results"
    results.mkdir()
    env = {key: value for key, value in _child_environ().items()
           if not key.startswith("GITHUB_")}
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(tmp_path), env.get("PYTHONPATH")]))
    env["PACT_ORDER_PROBE_DIR"] = str(results)
    env["PACT_ORDER_PROBE_ROOT"] = str(_PLUGIN_ROOT)
    proc = subprocess.run(
        [CHILD_PYTHON, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:randomly",
         "-n", "1", "-p", "pact_order_probe", "tests/test_session_home_sandbox.py"],
        cwd=_PLUGIN_ROOT, env=env, capture_output=True, text=True, timeout=300)
    output = proc.stdout + proc.stderr
    assert proc.returncode == 0, output
    found = {path.stem: json.loads(path.read_text(encoding="utf-8"))
             for path in results.glob("*.json")}
    assert sorted(found) == ["controller", "gw0"], (found, output)
    problems = {where: _observed_order_problems(calls) for where, calls in found.items()}
    assert problems == {"controller": [], "gw0": []}, (problems, found)


def test_the_observed_order_check_refuses_a_wrong_order():
    """The observed-order check fails a sequence with the recorder before a
    census, the binding before a census, or a member missing."""
    good = ["<outside>", "conftest.py", *_STATUS_RAISERS, _BINDING, _RECORDER]
    assert _observed_order_problems(good) == []
    assert _observed_order_problems([*_STATUS_RAISERS[:2], _BINDING, _RECORDER,
                                     _STATUS_RAISERS[2]])
    assert _observed_order_problems([_STATUS_RAISERS[0], _BINDING, *_STATUS_RAISERS[1:],
                                     _RECORDER])
    assert _observed_order_problems([*_STATUS_RAISERS, _RECORDER])


def test_the_observed_order_check_refuses_a_recorder_that_is_not_last_on_its_own():
    """MUTANT: the 'not the last call' check is dropped. Every census is before
    the binding here, so that check alone refuses the sequence."""
    calls = [*_STATUS_RAISERS, _RECORDER, _BINDING]
    assert _observed_order_problems(calls) == [
        "the recorder was not the suite's last sessionfinish call: %s" % calls]


def _computed_order_config(called, recorder=True):
    """A config whose sessionfinish implementations pytest would call in the
    order `called` (plugin-relative files), the recorder among them as the
    'full-run-record' plugin when `recorder` is true."""
    plugins = {where: SimpleNamespace(__file__=str(_PLUGIN_ROOT / where)) for where in called}
    impls = [SimpleNamespace(plugin=plugins[where], hookwrapper=False, wrapper=False)
             for where in called]
    hook = SimpleNamespace(pytest_sessionfinish=SimpleNamespace(
        get_hookimpls=lambda: list(reversed(impls))))  # pluggy lists last-called first
    manager = SimpleNamespace(get_plugin=lambda name: (
        plugins.get(_RECORDER) if name == "full-run-record" and recorder else None))
    return SimpleNamespace(pluginmanager=manager, hook=hook)


@pytest.mark.parametrize("called, expected", [
    ([*_STATUS_RAISERS, _BINDING, _RECORDER], []),
    ([*_STATUS_RAISERS, _RECORDER, _BINDING],
     ["%s's sessionfinish runs after the recorder's" % _BINDING]),
    ([_STATUS_RAISERS[0], _BINDING, *_STATUS_RAISERS[1:], _RECORDER],
     ["%s's sessionfinish runs after the CI binding's" % member
      for member in sorted(_STATUS_RAISERS[1:])]),
    ([*_STATUS_RAISERS[:2], _BINDING, _RECORDER],
     ["%s registers no sessionfinish hook in this process" % _STATUS_RAISERS[2]]),
], ids=["in-order", "binding-after-recorder", "census-after-binding", "census-missing"])
def test_the_computed_order_check_refuses_each_wrong_order(called, expected):
    """MUTANTS: each of the computed check's three refusals is dropped in turn
    (after the recorder, after the binding, a missing member); each row names
    exactly one of them."""
    assert _sessionfinish_order_problems(_computed_order_config(called)) == expected


def test_the_computed_order_check_refuses_a_missing_recorder():
    config = _computed_order_config([*_STATUS_RAISERS, _BINDING, _RECORDER], recorder=False)
    assert _sessionfinish_order_problems(config) == [
        "the full-run-record plugin is not registered"]
