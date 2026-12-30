"""
Shared test fixtures and infrastructure.

This conftest.py is intentionally thin. It owns:
- sys.path setup for tests/, hooks/, skills/pact-memory/ (and its scripts/
  dir), skills/pact-coding-standards/scripts/, and plugin-level scripts/
- the genuinely cross-cutting ``pact_context`` fixture
- the suite-wide CLAUDE.md resolution redirect (``_isolate_claude_md_target``,
  opt-out via the ``claude_md_ambient`` marker)

Platforms: Linux decides (CI runs there); macOS is a development platform,
so a shell fixture uses POSIX sh and `printf`, never a GNU-only form.

Concern-specific helpers live in tests/fixtures/<concern>.py and are
imported directly by the test files that need them (direct-import
symbols); pytest-fixture-injected symbols would need a conftest
re-export to be discoverable, but none are currently defined there.
"""

import atexit
import functools
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

# A SANDBOX HOME FOR THE WHOLE SESSION, SET BEFORE ANY HOOK MODULE IS IMPORTED.
#
# The per-test `_isolate_config_root_to_tmp` fixture redirects `Path.home()` in
# this process only. A hook or CLI a test starts as a child resolves its config
# root from the environment it inherits, so without this every such child
# reached the operator's real ~/.claude. Every child now inherits a HOME under a
# throwaway directory, and `CLAUDE_CONFIG_DIR` is unset for the whole session (the
# fixture then scrubs it per test as before, so the `Path.home()` fallthrough that
# most tests rely on stays live). Set at import, not in `pytest_configure`, because
# the hook modules imported below run module-level code before that hook.
#
# The HuggingFace cache is derived from HOME, so it is pinned to the real one
# first: a sandbox HOME would otherwise hand every embedding test a cold cache
# and a network download.
if not os.environ.get("HF_HOME"):
    os.environ["HF_HOME"] = os.path.join(
        os.environ.get("XDG_CACHE_HOME", os.path.join(os.path.expanduser("~"), ".cache")),
        "huggingface",
    )
_CREATOR_PID = os.getpid()


def _remove_own_dir(path):
    """Remove a directory this process created. A process forked from this one
    inherits the exit handler and must not remove its parent's directory."""
    if os.getpid() == _CREATOR_PID:
        shutil.rmtree(path, ignore_errors=True)


def _process_temp_dir(prefix):
    """A temporary directory this process removes when it exits. Each process
    that loads this conftest (a serial session, an xdist controller and each of
    its workers, a session that errors at collection) runs its exit handlers,
    so none leaves its directory behind; a worker that crashes does."""
    path = tempfile.mkdtemp(prefix=prefix)
    atexit.register(_remove_own_dir, path)
    return path


_SESSION_HOME_DIR = _process_temp_dir("pact-home-suite-")
os.makedirs(os.path.join(_SESSION_HOME_DIR, ".claude"))
os.environ["HOME"] = _SESSION_HOME_DIR
os.environ.pop("CLAUDE_CONFIG_DIR", None)
# git reads its user config from $XDG_CONFIG_HOME/git/config as well as
# ~/.gitconfig; without XDG_CONFIG_HOME it reads $HOME/.config/git/config,
# which is inside the sandbox. The cache, data and state XDG directories are
# left as inherited: they hold no git config, and the model-cache path above
# is read from the inherited XDG_CACHE_HOME.
os.environ.pop("XDG_CONFIG_HOME", None)
# The sandbox HOME and the line above drop the operator's global git config;
# this drops the machine's system file, the remaining git config a test or
# child could read.
# The suite's own git calls on the real checkout (tracked-file listings) then
# rely on git's ownership check passing without a system safe.directory, which
# holds wherever the checkout belongs to the user running the suite. Every
# supported environment is that case: CI runs on the runner host, not in a
# container (.github/workflows/tests.yml `runs-on: ubuntu-latest`, no
# `container:`), and actions/checkout clones as the runner user and records
# its own safe.directory in the global config, which the sandbox HOME already
# drops; the Cursor cloud agent runs .cursor/install.sh in its workspace as
# its own user (the script calls sudo for apt) and sets no safe.directory; a
# developer runs the suite in their own clone. A checkout owned by another
# uid, trusted only through /etc/gitconfig, is not a supported environment.
os.environ["GIT_CONFIG_NOSYSTEM"] = "1"

# NO HYPOTHESIS EXAMPLE DATABASE, AND NO HYPOTHESIS STORAGE IN THE TREE.
# Hypothesis otherwise saves failing examples under .hypothesis/ in the working
# directory and replays them in later runs, so one run's outcome would depend on
# what an earlier run left there. With the database off it still writes a
# constants cache under the same directory, so its storage moves to the session
# HOME; children inherit the variable.
os.environ["HYPOTHESIS_STORAGE_DIRECTORY"] = os.path.join(_SESSION_HOME_DIR, ".hypothesis")
try:
    from hypothesis import settings as _hypothesis_settings
except ImportError:
    _hypothesis_settings = None
else:
    _hypothesis_settings.register_profile("pact-suite", database=None)
    _hypothesis_settings.load_profile("pact-suite")

# Add tests directory to path for helpers + fixtures module imports
sys.path.insert(0, str(Path(__file__).parent))

# NO GIT VARIABLE FROM THE SHELL REACHES A TEST'S GIT. Removed here, before any
# test or hook module runs git, so the process, every xdist worker and every
# child that inherits this environment find the repository, index and config
# from their own directory, never from the shell that started the run. A test
# that sets one itself (monkeypatch.setenv, its own env dict) still does.
from helpers import CHILD_PYTHON, is_git_redirecting_variable  # noqa: E402

for _name in [name for name in os.environ if is_git_redirecting_variable(name)]:
    del os.environ[_name]

# Add hooks directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent / "hooks"))

# Add pact-memory scripts to path (normalized: package-route imports build
# module __file__ from this entry, and instruments that string-compare
# __file__/co_filename against a resolved path break on a literal '..')
sys.path.insert(0, str(Path(__file__).parent.parent / "skills" / "pact-memory"))

# New-skill scripts coverage is owned by the plugin-root conftest's
# skills/*/scripts glob; the two explicit skill-scripts lines below remain as belt.

# Add the pact-memory scripts dir itself to path (bare-module imports)
sys.path.insert(0, str(Path(__file__).parent.parent / "skills" / "pact-memory" / "scripts"))

# Add pact-coding-standards scripts to path
sys.path.insert(0, str(Path(__file__).parent.parent / "skills" / "pact-coding-standards" / "scripts"))

# Add plugin-level scripts to path
sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

# The clock-shift census; tests/ is on sys.path from the insert above. The
# pytest-randomly seed gate and the HOME and child-pytest censuses run from
# pact-plugin/conftest.py, which every session under pact-plugin/ loads.
from clock_shift import clock_shift_census  # noqa: E402

# Direct-import helpers for the CLAUDE.md redirect fixture below; tests/ is
# on sys.path from the insert above, so these sit after it (E402-suppressed
# for the same reason the clock_shift import is).
from fixtures.claude_md_seed import seed_claude_md  # noqa: E402
from fixtures.embedding_model_cache import MARKER as _EMBEDDING_MARKER  # noqa: E402
from fixtures.embedding_model_cache import refuse_a_cold_cache  # noqa: E402
from fixtures.hf_cache import hf_cache_env  # noqa: E402
from fixtures.root_guard import MARKER as _NON_ROOT_MARKER  # noqa: E402
from fixtures.root_guard import non_root_skip_reason  # noqa: E402
from fixtures.session_marker import remove_importer_markers  # noqa: E402
from fixtures.sqlite_copy_probe import allowed_module as _sqlite_copy_allowed_module  # noqa: E402
from fixtures.sqlite_copy_probe import STDLIB_SQLITE3 as _STDLIB_SQLITE3  # noqa: E402
from fixtures.sqlite_copy_probe import ACTIVE as _ACTIVE_COPY_PROBES  # noqa: E402
from fixtures.sqlite_copy_probe import ModuleProbe as _ModuleProbe  # noqa: E402
from fixtures.watcher_clock import DrivenWatcherClock  # noqa: E402

# These copy names from shared modules at first import; loading them here keeps a test patch from being copied.
# tests/test_conftest_import_guard.py derives which modules need a line here.
import agent_handoff_emitter  # noqa: E402, F401
import bootstrap_gate  # noqa: E402, F401
import bootstrap_marker_writer  # noqa: E402, F401
import file_tracker  # noqa: E402, F401
import merge_guard_post  # noqa: E402, F401
import merge_guard_pre  # noqa: E402, F401
import missed_wake_scan  # noqa: E402, F401
import peer_inject  # noqa: E402, F401
import postcompact_archive  # noqa: E402, F401
import session_end  # noqa: E402, F401
import session_init  # noqa: E402, F401
import shared.background_work  # noqa: E402, F401
import shared.task_metadata_snapshot  # noqa: E402, F401
import shared.task_utils  # noqa: E402, F401
import task_claim_gate  # noqa: E402, F401
import task_lifecycle_gate  # noqa: E402, F401
import teammate_idle  # noqa: E402, F401
import track_files  # noqa: E402, F401
import validate_handoff  # noqa: E402, F401


@pytest.fixture(autouse=True)
def _no_real_grace_sleep(monkeypatch):
    """Fail any test that reaches the real grace sleep instead of waiting 10 seconds.

    main() swallows gate errors, so the raise only ends the loop; the teardown
    assertion is what reports the reach. Injected sleeps are unaffected, and a
    hook run as a subprocess is out of reach by design.
    """
    slept = []
    real_sleep = time.sleep

    def _refuse(seconds):
        slept.append(seconds)
        raise AssertionError("real grace sleep reached")

    def _guarded_sleep(seconds):
        # A reload rebinds the hold's default to time.sleep, i.e. to this wrapper.
        caller = sys._getframe(1).f_code
        if (caller.co_name == "wait_for_inbox_evidence"
                and caller.co_filename.endswith("teammate_idle.py")):
            _refuse(seconds)
        return real_sleep(seconds)

    monkeypatch.setattr(time, "sleep", _guarded_sleep)
    monkeypatch.setitem(
        teammate_idle.wait_for_inbox_evidence.__kwdefaults__, "sleep", _refuse
    )
    yield slept
    assert not slept, f"a test reached the real grace sleep: {slept}"


@pytest.fixture(autouse=True)
def _watcher_clock(monkeypatch):
    """Run every in-process watcher on a clock only its own sleeps move.

    pact_wait's `time` name is replaced for each test, so no in-process
    watcher reads the real clock or really sleeps, and a poll loop that never
    sleeps or never ends fails the test instead of hanging the run. The
    teardown assertion reports a fault the code under test swallowed. A
    watcher run as a subprocess is out of reach by design.
    """
    import pact_wait

    clock = DrivenWatcherClock()
    monkeypatch.setattr(pact_wait, "time", clock)
    yield clock
    clock.assert_no_fault()


# Name of the environment variable that relocates the PACT memory store.
#
# DUPLICATED FROM `scripts.config.MEMORY_DIR_ENV` ON PURPOSE. Importing it here
# would make the whole suite depend on the `scripts` package importing cleanly
# during conftest load, which turns a missing optional dependency into a total
# collection failure. The literal is pinned against its source by
# test_memory_store_isolation.py, so a rename fails loudly instead of silently
# un-isolating every test.
_MEMORY_DIR_ENV = "PACT_TEST_MEMORY_DIR"

# Session-wide fallback store, created once and reused. See pytest_configure.
_SESSION_MEMORY_DIR = os.path.join(_process_temp_dir("pact-memory-suite-"), "pact-memory")

# The variable that relocates memory_init's embedding markers, duplicated from
# `scripts.memory_init.MARKER_DIR_ENV` for the reason above, and the
# session-wide directory it names. See pytest_configure.
_MARKER_DIR_ENV = "PACT_TEST_MARKER_DIR"
_SESSION_MARKER_DIR = _process_temp_dir("pact-markers-suite-")


def pytest_configure(config):
    """Register markers that DECLARE an external dependency.

    A test whose pass depends on something outside the repo must say so.
    An undeclared dependency does not fail as a named condition — it fails
    as flakiness, in an environment nobody was watching, which is the same
    "reports success while measuring nothing" defect read backwards.

    These markers deliberately do NOT skip. The tests run everywhere by
    default; the marker exists so a constrained environment can DESELECT
    them explicitly (`-m 'not requires_embedding_backend'`) and so the
    deselection appears in the pytest header rather than as an anonymous
    skip. Skipping by default would hide the dependency inside the skip
    count, where a reviewer reading "N skipped" cannot tell an intentional
    environmental exclusion from a test quietly disabled to buy a green.

    ONE EXCEPTION, AND IT IS NEVER GREEN: with the embedding model absent
    from the local cache, the first `requires_embedding_backend` test of a
    process is refused at setup (one error) with the command that warms the
    cache, and the marked tests after it are skipped naming that test
    (tests/fixtures/embedding_model_cache.py).
    """
    config.addinivalue_line(
        "markers",
        "requires_embedding_backend: exercises the real pact-memory CLI "
        "save path, which spins the embedding backend and reads its model "
        "from a local cache. On a COLD cache the first such test errors with "
        "the command that warms it and the rest are skipped — warm the "
        "cache, or deselect in a sandboxed or offline environment.",
    )
    config.addinivalue_line(
        "markers",
        "claude_md_ambient: this test's subject REQUIRES the ambient/"
        "scrub-only CLAUDE.md world, so the suite-wide tmp redirect skips it "
        "— the redirect would pre-empt or pollute exactly what the test "
        "measures. Census classes (the parenthesized suffix tags at each "
        "marker site resolve HERE): (a) resolution/absence/fall-through "
        "outcome arms — the no-CLAUDE.md world is the precondition; "
        "(b) created-file lifecycle arms — no seed at either location can "
        "coexist with create-when-missing or neither-exists asserts; "
        "(d) refusal-path subjects — the test engineers an ambient refusal "
        "and asserts it; (f) CPD-presence sensitivity — behavior differs "
        "when CLAUDE_PROJECT_DIR is declared at all; M3 marker-count "
        "baselines — a count derives from the tree the test builds alone. "
        "Applying the marker to a module opts out every test in it; apply "
        "to a single test only when its subject needs the ambient world and "
        "its siblings' does not.",
    )

    # RELOCATE THE MEMORY STORE BEFORE COLLECTION BEGINS.
    #
    # This runs before any test module is imported, which is the property that
    # matters and the one no fixture can offer. A fixture runs per test, so a
    # module-level `from scripts.memory_api import ...` executed at COLLECTION
    # time would resolve the store before any fixture had a chance to redirect
    # it. Setting the variable here means every import, every fixture and every
    # spawned child sees the redirected store from the first instruction.
    #
    # It is also the only mechanism that CROSSES A PROCESS BOUNDARY. The suite's
    # `Path.home()` redirect cannot: a spawned CLI child is a fresh interpreter
    # in which that patch never happened, and the subprocess tests are the
    # larger half of the exposure this closes.
    #
    # DEFENCE IN DEPTH, NOT THE ONLY LAYER. `_isolate_memory_store_to_tmp`
    # overrides this per test with a `tmp_path` store. This one is the floor:
    # it catches anything that runs outside a fixture's reach.
    #
    # UNCONDITIONAL, NEVER `setdefault`. A contributor who has relocated their
    # own store already exports this variable, and honouring an inherited value
    # would point the whole suite at the very store this exists to protect. The
    # fail direction of `setdefault` here is ALLOW, and it is silent.
    os.environ[_MEMORY_DIR_ENV] = _SESSION_MEMORY_DIR
    # The embedding markers likewise, for the same two reasons: an import at
    # collection and a spawned child both read it before any fixture runs.
    os.environ[_MARKER_DIR_ENV] = _SESSION_MARKER_DIR

    # UNLIKE `requires_embedding_backend` AND `claude_md_ambient` ABOVE, THIS
    # MARKER SKIPS THE TEST. The first is left for the operator to deselect, and
    # the second only opts a test out of the CLAUDE.md redirect; each still
    # runs the test. Under uid 0 the failure a `requires_non_root` test builds
    # with chmod cannot exist, so there is nothing to deselect by choice. The
    # rationale and the decision live in tests/fixtures/root_guard.py.
    config.addinivalue_line(
        "markers",
        f"{_NON_ROOT_MARKER}: the test provokes a permission failure with file "
        "mode bits, which uid 0 bypasses, so it is SKIPPED when the suite runs "
        "as root. Prefer a mode-free fault (a directory where a file is "
        "expected) that keeps the test running under root.",
    )
    # NO RUN UNDER ROOT IS KEPT FOR THESE TESTS. The repository's CI job runs
    # on a hosted runner as an ordinary user (.github/workflows/tests.yml sets
    # no container), so every one of them runs there; under uid 0 they skip
    # with the reason above and what they pin is not checked.

    # CLOCK-SHIFT CENSUS. Inert unless PACT_TEST_CLOCK_SHIFT_SECONDS is set; the
    # sweep command is in tests/clock_shift/clock_shift_shim.py.
    clock_shift_census.install()


def pytest_runtest_setup(item):
    """Skip a `requires_non_root` test when the suite runs as root, and
    refuse the first test that needs the embedding model when its cache is
    cold, skipping the later ones (tests/fixtures/embedding_model_cache.py)."""
    if item.get_closest_marker(_NON_ROOT_MARKER) is not None:
        reason = non_root_skip_reason()
        if reason:
            pytest.skip(reason)
    if item.get_closest_marker(_EMBEDDING_MARKER) is not None:
        refuse_a_cold_cache(item.nodeid)


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node, error):
    """Collect the clock-shift census findings an xdist worker handed over."""
    clock_shift_census.collect(node)


def pytest_sessionfinish(session):
    """Fail a clock-shift sweep in which a child ran on the real clock."""
    clock_shift_census.finish(session)


@pytest.fixture
def pact_context(tmp_path, monkeypatch):
    """
    Factory fixture to create a mock PACT session context file for testing.

    Creates a temporary context file and patches _context_path
    so hooks read from it instead of the real session-scoped location.

    Usage:
        def test_something(pact_context):
            pact_context(team_name="test-team", session_id="test-session")
            # Now get_team_name() returns "test-team", etc.

    Returns:
        Function that writes a context file and returns its path
    """
    import shared.pact_context as ctx_module

    context_file = tmp_path / "pact-session-context.json"

    def _write(
        team_name="test-team",
        session_id="test-session",
        project_dir="/test/project",
        plugin_root="",
        started_at="2026-01-01T00:00:00Z",
    ):
        context_file.write_text(json.dumps({
            "team_name": team_name,
            "session_id": session_id,
            "project_dir": project_dir,
            "plugin_root": plugin_root,
            "started_at": started_at,
        }), encoding="utf-8")
        # Patch the resolved context path to point to our test file
        monkeypatch.setattr(ctx_module, "_context_path", context_file)
        # Clear the module-level cache so fresh reads happen
        monkeypatch.setattr(ctx_module, "_cache", None)
        # Materialize the LIVE team store the resolver seam needs: the migrated
        # hook sites resolve tasks/{team}/ through task_utils.resolve_task_dir,
        # which is EXISTENCE-ONLY — a context file alone no longer yields a
        # team name, and no store legitimately suppresses. The autouse
        # _isolate_config_root_to_tmp fixture already redirects
        # get_claude_config_dir() to this tmp tree, so the store lands beside
        # the context file. Gated on the safe-component allowlist: a
        # degenerate team_name (the hostile-name tests) creates NO store, so
        # the resolver's own gate stays the exercised surface there. A blank
        # session_id also creates NOTHING (no session -> no live store; tests
        # asserting a no-session world stays unwritten depend on that).
        from shared.paths import get_claude_config_dir as _config_root
        from shared.session_state import is_safe_path_component as _is_safe

        if session_id and _is_safe(team_name):
            _root = _config_root()
            (_root / "tasks" / team_name).mkdir(parents=True, exist_ok=True)
            (_root / "teams" / team_name).mkdir(parents=True, exist_ok=True)
        return context_file

    # Always reset module state at fixture setup (even if _write isn't called,
    # ensures no cross-test cache or path leakage)
    monkeypatch.setattr(ctx_module, "_cache", None)
    monkeypatch.setattr(ctx_module, "_context_path", None)

    return _write


@pytest.fixture(autouse=True)
def _reset_pact_context_state():
    """Unconditional cross-test isolation for shared.pact_context's
    module-global session cache. Runs for EVERY test (autouse).

    ``shared.pact_context`` memoizes the resolved session context in two
    module-level globals — ``_cache`` (the parsed context dict) and
    ``_context_path`` (the resolved context-file path), both defaulting to
    ``None`` at import. They are populated lazily on the first
    ``get_session_id()`` / ``get_team_name()`` call and then persist for the
    life of the process. That is correct in production (one session per
    process) but a cross-test LEAK under pytest, where a single process is
    reused across the whole suite: a test that populates the cache with a
    non-empty session (directly, or via the opt-in ``pact_context`` fixture)
    leaves it dirty for every later test in the run.

    Concrete failure this guards (the #845 order-dependent break): merge_guard's
    ``find_valid_token`` calls ``get_session_id()``; when the session is
    non-empty it rejects authorization tokens that carry no/mismatched
    ``session_id``. merge_guard's own tests write SESSIONLESS tokens and rely on
    the empty-session graceful-degradation path, so a leaked session from an
    upstream test made ~19 merge_guard tests fail under the full suite while
    passing standalone.

    This fixture force-resets that state to its import-time clean default
    before AND after every test by calling the module's own public
    ``reset_for_tests()`` hook (an unconditional reset, NOT a ``monkeypatch``
    revert, so it is immune to dirty-baseline chains where a polluting test's
    own ``monkeypatch.setattr(..., None)`` records an already-polluted value
    and "reverts" to it). Delegating to ``pact_context.reset_for_tests()``
    (rather than direct-assigning the private ``_cache`` / ``_context_path``
    globals here) keeps the reset co-located with the module that owns the
    state: a future rename of those internals updates the reset hook in the
    same module, instead of silently turning this fixture into a no-op. This
    autouse reset is the single source of truth for cross-test isolation; the
    opt-in ``pact_context`` fixture above layers on top of it to CONFIGURE a
    context for tests that need a populated session.
    """
    import shared.pact_context as ctx_module

    ctx_module.reset_for_tests()
    yield
    ctx_module.reset_for_tests()


@pytest.fixture(autouse=True)
def _reset_specialist_registry_cache():
    """Unconditional cross-test isolation for ``dispatch_helpers``'s
    ``_specialist_registry`` ``@lru_cache``. Runs for EVERY test (autouse).

    F1 (#883 fold-in). ``_specialist_registry`` memoizes the globbed
    ``agents/pact-*.md`` registry (keyed on the pact_context-resolved
    ``plugin_root``) for the life of the process. Like ``pact_context``'s
    ``_cache`` / ``_context_path`` (reset by the sibling fixture above), an
    uncleared lru_cache leaks a stale — or empty — registry across tests: the
    same #845-class order-dependent pollution vector, now more exposed since the
    suite exercises the registry more (the is_lead startup-notice path + the
    dispatch tests). Cleared before AND after every test (symmetric), mirroring
    the pact_context reset.

    DELIBERATELY A SEPARATE FIXTURE (SRP): the sibling
    ``_reset_pact_context_state`` is the documented single-source-of-truth for
    ``pact_context``'s module-globals; folding a second module's cache-clear into
    it would muddy that scope. Each autouse reset owns exactly one module's
    state. (``cache_clear`` is the lru_cache-provided reset; a future removal of
    the ``@lru_cache`` decorator on ``_specialist_registry`` must update this.)
    """
    import shared.dispatch_helpers as dispatch_helpers

    dispatch_helpers._specialist_registry.cache_clear()
    yield
    dispatch_helpers._specialist_registry.cache_clear()


@pytest.fixture(autouse=True)
def _reset_merge_guard_git_caches():
    """Clear ``merge_guard_common``'s two git lookups before and after every test.

    ``_git_config_aliases`` and ``_git_commands`` memoize what git reports, keyed
    on the cwd (None for the process's own directory) but not on
    ``os.environ``, so without this the first test in a worker to read them fixes
    the answer for every later test there, whatever git config those tests set.
    """
    import shared.merge_guard_common as merge_guard_common

    caches = (merge_guard_common._git_config_aliases, merge_guard_common._git_commands)
    for cache in caches:
        cache.cache_clear()
    yield
    for cache in caches:
        cache.cache_clear()


@pytest.fixture(autouse=True)
def _empty_git_unanswered_note():
    """Empty the note of a git wait before every test.

    ``shared.git_helpers`` keeps, per hook process, the seconds it waited on
    a git call that timed out (``_UNANSWERED``), and a later family call in
    that directory is answered from it without launching git. A test that
    turns the hook guard on and delivers a timeout arms it for every later
    test of the same worker. The census in tests/test_git_unanswered_note.py
    names a module that can; this reset makes the order of tests immaterial.
    The cache of what each hooks directory's hooks.json registers
    (``_REGISTERED_HOOKS``), which the hook-process guard reads, is emptied
    with it. Neither the import nor either cache is assumed: a context that
    cannot import the helper, or whose helper has neither (a source-only
    revert of it for the counter-test), has nothing to empty and must not
    fail here.
    """
    try:
        import shared.git_helpers as git_helpers
    except ImportError:
        return
    for cache in (getattr(git_helpers, "_UNANSWERED", None),
                  getattr(git_helpers, "_REGISTERED_HOOKS", None)):
        if cache is not None:
            cache.clear()


@pytest.fixture(autouse=True)
def _restore_sigterm_handler():
    """Put the process's SIGTERM handler back after every test.

    ``pact_wait.main()`` installs one for its process's life. A test that calls it
    in-process would leave it to every later test in the worker, and a child
    forked there would exit 143 on SIGTERM instead of dying by the signal.
    """
    before = signal.getsignal(signal.SIGTERM)
    yield
    # Only when changed: a test's own patch of ``signal.signal`` may still be active.
    if signal.getsignal(signal.SIGTERM) is not before:
        signal.signal(signal.SIGTERM, before)


@pytest.fixture(autouse=True)
def _scrub_claude_project_dir_env():
    """Pop + restore ``os.environ['CLAUDE_PROJECT_DIR']`` around every test.
    Runs for EVERY test (autouse).

    Two hazards, one variable:

    1. CROSS-TEST LEAK (#930). Some concurrency tests
       (test_working_memory_concurrency*.py) set ``CLAUDE_PROJECT_DIR`` via
       DIRECT assignment (NOT ``monkeypatch.setenv``), so it is never restored
       and LEAKS into later tests — an order-dependent pollution vector that
       redirects ``CLAUDE_PROJECT_DIR``-keyed resolvers (e.g.
       ``staleness.resolve_session_claude_md_path``) away from the test's intended
       root. The setup-time POP makes every test start from a
       guaranteed-unset baseline regardless of what an earlier test left
       behind — strictly stronger than the snapshot/restore-only posture this
       fixture used before (a leaked value could survive into the next test's
       setup when the snapshot recorded it).

    2. AMBIENT-ENV LEAK (the machine-state family). ``CLAUDE_PROJECT_DIR`` is
       a LIVE input to production code under test: ``pact_context.init()``
       derives the session context path from it, and
       ``backlog.project_root()`` anchors project resolution on it (NOT the
       process cwd). Running the suite inside a shell that exports the var
       (a Claude Code hook process, or a developer shell that sourced one)
       therefore flips environment-sensitive tests from deterministic to
       machine-dependent: measured as three pre-existing red failures on dev
       machines that are green on CI (where the var is unset) —
       test_backlog's "refusal: no root" exit-code arm (reconcile
       unexpectedly succeeds against the real repo), and both
       test_bootstrap_prompt_gate no-session tests (init() re-derives a
       path the test's ``_context_path = None`` patch cannot prevent, and
       the heal path can then WRITE a context file through the live root).
       Same posture as the sibling ``_scrub_claude_plugin_root_env`` /
       ``_scrub_claude_env_file_env``: POP at setup, restore the original
       ambient value at teardown. Tests that exercise the var set it
       explicitly via ``monkeypatch.setenv`` (which overrides the scrub for
       that test); the direct-assignment concurrency tests are unaffected
       (they set it after setup, inside the test body).

    Co-located with the other env/module-state autouse resets
    (``_reset_pact_context_state`` / ``_reset_specialist_registry_cache``).
    """
    _UNSET = object()
    original = os.environ.pop("CLAUDE_PROJECT_DIR", _UNSET)
    yield
    if original is _UNSET:
        os.environ.pop("CLAUDE_PROJECT_DIR", None)
    else:
        os.environ["CLAUDE_PROJECT_DIR"] = original


@pytest.fixture(autouse=True)
def _scrub_claude_code_remote_env():
    """Pop + restore ``os.environ['CLAUDE_CODE_REMOTE']`` around every test.
    Runs for EVERY test (autouse).

    ``CLAUDE_CODE_REMOTE`` is the cloud-harness signal (#1666), read only by
    ``pact_context.is_cloud_session()``. It flips the startup team-name
    default from ``session-<id8>`` to the full session id and the recorded
    lead address from ``team-lead`` to ``main``. A cloud container exports
    it as ``true``, so without this scrub the suite's local expectations
    would depend on where it runs. POP at setup, restore the ambient value at
    teardown — same posture as ``_scrub_claude_project_dir_env``. Tests that
    exercise the cloud path call ``monkeypatch.setenv("CLAUDE_CODE_REMOTE",
    "true")``, which overrides the scrub for that test.
    """
    _UNSET = object()
    original = os.environ.pop("CLAUDE_CODE_REMOTE", _UNSET)
    yield
    if original is _UNSET:
        os.environ.pop("CLAUDE_CODE_REMOTE", None)
    else:
        os.environ["CLAUDE_CODE_REMOTE"] = original


@pytest.fixture(autouse=True)
def _isolate_claude_md_target(
    # The scrub pops at setup; this fixture sets; the dependency parameter
    # forces pop-then-set: pytest orders the two setups by this edge, so the
    # scrub can never pop this fixture's redirect — regardless of definition
    # order in this file or its future reorganization.
    _scrub_claude_project_dir_env,
    request,
    tmp_path,
    monkeypatch,
):
    """Redirect every CLAUDE.md resolution to a per-test tmp tree.

    BOTH halves are required, and the second is the point: setting
    ``CLAUDE_PROJECT_DIR`` alone does NOT isolate, because the display
    resolver probes the env dir and CONTINUES when no CLAUDE.md is found
    there, falling through to the git walk and back onto the live file.
    Seeding a CLAUDE.md at the env dir is what makes the first probe
    succeed and terminate resolution before the walk. THE SEED TARGETS THE
    LEGACY SLOT — ``tmp_path/CLAUDE.md`` (``preferred=False``), never
    ``tmp_path/.claude``: the legacy slot is the LOWER-precedence probe, so
    a test seeding either location itself wins its own world back
    (preferred by probe order, legacy by same-path overwrite), never
    creating ``tmp_path/.claude`` keeps world-builder and absence arms
    intact, and the fixture's file exists only as the FALLBACK for tests
    that build nothing — the population this redirect protects. Measured
    at the resolver: CPD + legacy-only seed terminates branch 1 in-tmp
    (base=CPD); the git walk never runs.

    A third half rides the same inheritance: ``hf_cache_env`` pins the
    HuggingFace cache for every spawned child (the only way to reach a child
    is this process's environment; measured without it: 59 model-load
    attempts from children, each a cold-cache download wherever no warm
    cache exists — i.e. CI). The helper deliberately reads
    ``os.environ``/``os.path.expanduser`` rather than ``Path.home()``, which
    ``_isolate_config_root_to_tmp`` patches.

    Opt-out: items marked ``claude_md_ambient`` need the ambient/scrub-only
    CLAUDE.md world for their subject and skip this redirect. The census
    classes behind each marker site — (a) absence/resolution outcomes,
    (b) created-file lifecycle arms, (d) refusal-path subjects, (f)
    CPD-presence sensitivity, M3 marker-count baselines — are DEFINED in
    the marker's registration text in ``pytest_configure``; the suffix
    tags at the marker sites resolve there.
    ``grep claude_md_ambient pact-plugin/tests`` lists every opt-out.

    Teardown interplay: this fixture's ``monkeypatch`` undo REMOVES the
    variable, then the scrub's teardown restores the pre-suite ambient
    value. A test that sets the variable itself — by ``monkeypatch.setenv``
    or by direct assignment — overrides the redirect for its own body only;
    the scrub re-baselines the next test.
    """
    if request.node.get_closest_marker("claude_md_ambient"):
        return
    # Legacy-slot seed (preferred=False): the lower-precedence probe — see
    # the docstring. Never create tmp_path/.claude here.
    seed_claude_md(tmp_path, preferred=False)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    # The model cache rides the same inheritance (measured rationale was
    # test_memory_cli.py:130-135): the only way to reach spawned children is
    # this process's environment, so the pin belongs here, once.
    for key, value in hf_cache_env().items():
        monkeypatch.setenv(key, value)


@pytest.fixture(autouse=True)
def _scrub_claude_plugin_root_env():
    """Pop + restore ``os.environ['CLAUDE_PLUGIN_ROOT']`` around every test.
    Runs for EVERY test (autouse).

    ``shared.pact_context.get_plugin_root()`` falls back to the
    CLAUDE_PLUGIN_ROOT env var when the context-file value is empty or the
    file is missing. That fallback makes ambient process env VISIBLE to
    production code under test: running the suite inside an environment
    that exports CLAUDE_PLUGIN_ROOT (e.g. a Claude Code hook process, or a
    developer shell that sourced one) would silently flip the
    empty-plugin_root pins (test_pact_context.py
    ``test_returns_empty_when_plugin_root_missing``, test_bootstrap_gate.py
    ``test_rejects_when_plugin_root_missing``) from deterministic to
    environment-sensitive.

    Unlike the CLAUDE_PROJECT_DIR sibling above (snapshot/restore only —
    guarding cross-test LEAKS), this fixture POPS the var at setup so every
    test starts from a guaranteed-unset baseline, then restores the original
    value at teardown. Tests that exercise the fallback set the var
    explicitly via monkeypatch.setenv. This is the generalization the
    sibling fixture's closing comment anticipated for CLAUDE_PLUGIN_ROOT.
    """
    _UNSET = object()
    original = os.environ.pop("CLAUDE_PLUGIN_ROOT", _UNSET)
    yield
    if original is _UNSET:
        os.environ.pop("CLAUDE_PLUGIN_ROOT", None)
    else:
        os.environ["CLAUDE_PLUGIN_ROOT"] = original


@pytest.fixture(autouse=True)
def _scrub_claude_env_file_env():
    """Pop + restore ``os.environ['CLAUDE_ENV_FILE']`` around every test.
    Runs for EVERY test (autouse).

    session_init.main() reads ``CLAUDE_ENV_FILE`` and APPENDS an
    ``export CLAUDE_PROJECT_DIR=...`` line to it whenever the variable and
    ``CLAUDE_PROJECT_DIR`` are both present. A suite running inside a real
    hook process (or a developer shell that sourced one) carries a LIVE
    session env file in the environment, and every main()-driving test that
    sets ``CLAUDE_PROJECT_DIR`` would append a bogus export line to that live
    file — the same ambient-env hazard class ``_scrub_claude_plugin_root_env``
    closes. Same posture: POP at setup so every test starts from a
    guaranteed-unset baseline, restore the original at teardown. Tests that
    exercise the env-file channel set the variable explicitly via
    ``monkeypatch.setenv`` (which overrides the scrub for that test).
    """
    _UNSET = object()
    original = os.environ.pop("CLAUDE_ENV_FILE", _UNSET)
    yield
    if original is _UNSET:
        os.environ.pop("CLAUDE_ENV_FILE", None)
    else:
        os.environ["CLAUDE_ENV_FILE"] = original


@pytest.fixture(autouse=True)
def _isolate_config_root_to_tmp(tmp_path, monkeypatch):
    """Redirect the Claude Code config/state root to a per-test tmp tree for
    EVERY test (autouse, opt-OUT), via TWO mechanisms: scrub any inherited
    CLAUDE_CONFIG_DIR, then redirect ``Path.home()`` -> ``tmp_path / "home"``.
    Runs for EVERY test.

    ``get_claude_config_dir()`` (hooks/shared/paths.py) — the single source of
    truth every PACT state writer resolves through — honors ``$CLAUDE_CONFIG_DIR``
    FIRST (precedence-1), falling back to ``Path.home() / ".claude"`` ONLY when
    the var is unset. The two mechanisms make the redirect DETERMINISTIC
    regardless of contributor env:

    1. SCRUB CLAUDE_CONFIG_DIR at setup (POP any inherited value; restore the
       original at teardown) — same posture as the sibling
       ``_scrub_claude_plugin_root_env``. This makes the HOME fallthrough the
       LIVE resolution path. A contributor who exports CLAUDE_CONFIG_DIR (their
       real config) must NOT leak through — exactly the "forgetting is the
       default" gap #1186 exists to close.
    2. REDIRECT ``Path.home()`` -> ``tmp_path / "home"`` (``monkeypatch.setattr``,
       matching the suite's own isolation convention — e.g.
       test_artifact_paths_durability and the teammate_mode ``_ModeEnv``
       harness). In-process, ``get_claude_config_dir()`` now resolves to
       ``tmp_path / "home" / ".claude"``, so
       every SSOT-respecting in-process writer (``agent_handoff_marker._marker_dir``
       = ``get_claude_config_dir() / "teams" / team / namespace``; the registry
       reaper's default root; etc.) lands under the per-test tmp, NEVER the
       operator's real ``~/.claude``. This closes #1186's destructive leak (the
       marker writer is in-process).

    CHILD PROCESSES: ``monkeypatch.setattr`` does not cross to subprocesses. A
    child instead inherits the session-wide sandbox HOME this module sets at
    import (and no CLAUDE_CONFIG_DIR), so it never reaches the operator's real
    ``~/.claude``. A subprocess test that needs its child to resolve the SAME
    per-test tmp root still sets the env var ITSELF in-body (the established
    pattern — see test_pact_harvest_cli's subprocess test that does
    ``monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / ".claude"))``
    alongside its Path.home patch). A test that clears the environment and reads
    the home directory must keep HOME in the cleared environment, or the lookup
    falls back to the account's real home (the telegram ``test_*_cwd_is_home``
    tests do).

    CRITICAL — DO NOT SET CLAUDE_CONFIG_DIR HERE. Precedence-1 makes it shadow
    ``Path.home()`` entirely. The suite's pervasive isolation convention patches
    ``Path.home()`` (-> a tmp) and relies on the HOME fallthrough being ACTIVE;
    setting CLAUDE_CONFIG_DIR defeated that convention and broke ~336 tests (all
    HOME-patchers) while helping none. The SCRUB keeps the fallthrough live (it
    UNSETS the var); tests that genuinely need a specific config root set
    CLAUDE_CONFIG_DIR THEMSELVES in-body, and precedence-1 then overrides the
    scrub for that one test. Verified non-vacuity tests (e.g. test_task_utils
    ``TestReadTaskJsonResolverEnvSet``: sets CLAUDE_CONFIG_DIR + redirects HOME
    to an EMPTY dir to certify the env-set path) pass because their in-body
    patches override BOTH this fixture's scrub and HOME-redirect.

    Concrete leak this guards (#1186): the sibling autouse fixtures snapshot
    CLAUDE_PROJECT_DIR and scrub CLAUDE_PLUGIN_ROOT but redirect NEITHER HOME
    nor CLAUDE_CONFIG_DIR — the var (and its HOME fallback) governing every
    destructive path. ``agent_handoff_marker._marker_dir`` resolved
    ``get_claude_config_dir() / "teams" / team_name`` internally with no seam, so
    a test exercising the marker writer against the live resolver wrote
    test-fixture marker dirs into the operator's real ``~/.claude/teams/`` since
    ~2026-04-05. This fixture inverts opt-in to opt-OUT: every test gets a
    throwaway ``tmp_path / "home" / ".claude"`` root regardless of ambient env.

    THE HOME IS A SUBDIRECTORY OF tmp_path, NOT tmp_path ITSELF. A test that
    uses tmp_path as its project directory would otherwise be a session started
    in $HOME, whose canonical CLAUDE.md is the user-global file, and project
    memory refuses that directory by design. The home directory is NOT created
    here: nothing in the resolver needs it to exist, and an autouse mkdir
    collides with tests that patch the filesystem.

    A test that ONLY passed against the real ``~/.claude`` (or the operator's
    ambient ``CLAUDE_CONFIG_DIR``) was never isolated — under this fixture it
    surfaces as a failure, which IS the finding: fix the test to be isolated,
    never by re-pointing at the real home, weakening this redirect, or widening
    any reaper. ``Path.home`` is patched in-process (what
    ``get_claude_config_dir`` calls); subprocess tests that need their child to
    resolve tmp set the env var themselves in-body (see "CHILD PROCESSES"
    above).
    """
    _UNSET = object()
    original_cfg = os.environ.pop("CLAUDE_CONFIG_DIR", _UNSET)
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", lambda: home)
    yield
    if original_cfg is _UNSET:
        os.environ.pop("CLAUDE_CONFIG_DIR", None)
    else:
        os.environ["CLAUDE_CONFIG_DIR"] = original_cfg


@pytest.fixture(autouse=True)
def _isolate_merge_token_dir_to_tmp(tmp_path, monkeypatch):
    """Redirect the merge-guard token dir to the per-test config root.

    ``shared.merge_guard_common.TOKEN_DIR`` is computed once, at import, from
    the real config root, so the ``Path.home`` redirect above never reaches
    it; and every hook that imported it holds its own copy. Without this, an
    in-process ``session_init.main()`` globs the operator's real ``~/.claude``
    for orphan merge tokens and unlinks the stale ones. Every loaded hook
    module's ``TOKEN_DIR`` is pointed at ``tmp_path/.claude``; a test that
    patches ``TOKEN_DIR`` itself overrides this, and a module first imported
    later reads the patched value or resolves through the redirected home."""
    hooks_dir = str(Path(__file__).resolve().parent.parent / "hooks")
    for module in list(sys.modules.values()):
        if (isinstance(getattr(module, "TOKEN_DIR", None), Path)
                and (getattr(module, "__file__", None) or "").startswith(hooks_dir)):
            monkeypatch.setattr(module, "TOKEN_DIR", tmp_path / ".claude")


# (module, test) pairs whose bodies INSPECT the writer's identity and therefore
# need it unwrapped. Measured, not censused: see the fixture below.
_UNWRAPPED_WRITER_TESTS = frozenset({
    (
        "test_lock_identity_certification",
        "test_getsourcefile_is_not_a_usable_fallback",
    ),
})


@pytest.fixture(autouse=True)
def _refuse_claude_md_writes_outside_tmp(request, monkeypatch):
    """Refuse any CLAUDE.md write whose target lands outside the tmp tree.

    THE SIBLING OF ``_isolate_memory_store_to_tmp`` BELOW, AND THE HALF THAT
    WAS MISSING. A save has TWO destinations and they resolve INDEPENDENTLY:
    the store, which that fixture redirects, and the CLAUDE.md projection,
    which nothing bounded. So a test could write real Working Memory blocks
    naming records that only ever existed in a temp database.

    CONTAINMENT, NOT REDIRECTION, and the distinction is what keeps the
    resolution tests working. This does not choose where a write goes; it
    refuses one that has already resolved somewhere it must not be. A test
    that legitimately exercises resolution still resolves, and passes
    untouched so long as its target is under the tmp tree.

    PATCHED BY RUNTIME DISCOVERY RATHER THAN BY AN IMPORT LIST. The writer is
    defined twice (the memory skill and the hooks layer) and imported BY VALUE
    elsewhere, so a module that did ``from ... import _atomic_write_text`` at
    import time holds its own reference that patching the source module would
    not reach. Walking the loaded modules finds every binding without anyone
    having to keep a list correct.

    IT CANNOT SEE A CHILD PROCESS. ``monkeypatch`` does not cross the process
    boundary, so a spawned child writes unguarded. That gap is covered from
    the other direction: a checksum of the real file across a full run catches
    any writer, in-process or not.
    """
    # THE EXCLUSION IS KEYED PER TEST, NOT PER FILE, AND THE DIFFERENCE IS THE
    # WHOLE POINT OF ITS PRESENT SHAPE.
    #
    # `test_lock_identity_certification.py` certifies the IDENTITY of the two
    # writer twins -- it asserts `__module__` and `inspect.getsourcefile` report
    # the defining module for each. Any wrapper perturbs both, so a guard that
    # wraps them makes that file measure the guard instead of its subject.
    # `functools.wraps` restores `__module__` but cannot restore
    # `getsourcefile`, which resolves through `__code__.co_filename`.
    #
    # THIS WAS FIRST WRITTEN AS A MODULE-WIDE KEY, AND THAT WAS TOO WIDE. It
    # switched the guard off for every collected item in that file, including
    # the two that CALL the writer. Its justification was a census of where
    # those calls land today -- true, and no protection at all against a test
    # added tomorrow that writes to a real path, in the file nobody thinks to
    # check because its name is about lock identity rather than about writes.
    # The declared population was wider than the condition it was written for.
    #
    # THE POPULATION BELOW WAS MEASURED, NOT REASONED. Disarming the exclusion
    # entirely and running the file gives `1 failed, 38 passed` out of 39
    # collected: one test needs the unwrapped writer and thirty-eight do not.
    # Reading the file suggested the same answer, but a census by reading is the
    # instrument that produced the over-wide key in the first place, so the list
    # is the red set rather than the inspection.
    #
    # Re-measure the same way if this ever needs revisiting; do not add a name
    # because it looks like it belongs.
    _module = getattr(request.module, "__name__", "").rsplit(".", 1)[-1]
    # `__name__` is DOTTED under this suite's import mode ("tests.<module>"), so
    # an equality check on the full value silently never matches and the
    # exclusion reads as present while being inert. `originalname` is the
    # parametrisation-stable spelling: `name` carries the `[id]` suffix and
    # would miss a parametrised case.
    _test = getattr(request.node, "originalname", None) or request.node.name
    if (_module, _test) in _UNWRAPPED_WRITER_TESTS:
        return

    tmp_root = Path(tempfile.gettempdir()).resolve()

    def _wrap(real):
        # `functools.wraps` IS LOAD-BEARING, NOT TIDINESS. The two writers are
        # twins in different modules and a provenance guard elsewhere tells them
        # apart by `__module__`; a bare closure reports `tests.conftest` for
        # both, collapsing that discriminator and turning every provenance
        # assertion built on it into a tautology. That guard names this exact
        # decorator shape as what it exists to catch, and it caught this one.
        @functools.wraps(real)
        def guarded(target, content, project_root, *args, **kwargs):
            try:
                resolved = Path(target).resolve()
            except (OSError, RuntimeError):
                # THIS GUARD ADDS A SECOND, USERSPACE RESOLVER IN FRONT OF A
                # WRITER WHOSE OWN CONTAINMENT CHECK USES ONLY THE KERNEL, AND
                # THAT IS THE ONE THING THE WRITER WAS BUILT NOT TO HAVE.
                # `Path.resolve()` disagrees with itself across versions on a
                # symlink loop: 3.9 raises RuntimeError even when non-strict,
                # later versions do not raise at all. Uncaught, that turns a
                # containment REFUSAL into an interpreter-dependent crash --
                # measured, as a 3.9-only CI failure on the two loop arms of
                # test_containment_certification.py, which pass everywhere else.
                #
                # BOTH EXCEPTION TYPES ARE CAUGHT SO THE BEHAVIOUR DOES NOT
                # DEPEND ON WHICH INTERPRETER IS RUNNING, and the handler
                # DELEGATES rather than deciding: a guard that cannot resolve a
                # path cannot prove containment either way, and the real writer
                # refuses this input on its own. Refusing here instead would
                # answer a question this guard did not resolve.
                return real(target, content, project_root, *args, **kwargs)
            if not (resolved == tmp_root or tmp_root in resolved.parents):
                # RECORD BEFORE RAISING, BECAUSE THE RAISE IS SWALLOWED.
                # `memory_api`'s sync is wrapped in `except Exception`, which
                # catches this refusal, sets `sync_status = failed` and logs it.
                # So a guard that only raises fires INVISIBLY, and "no refusals
                # in the log" cannot be told apart from "the guard is inert" --
                # the same ambiguous null this guard exists to resolve. The
                # side-channel makes firing observable; set PACT_TEST_CLAUDE_MD_
                # REFUSALS to a path to collect them.
                sink = os.environ.get("PACT_TEST_CLAUDE_MD_REFUSALS")
                if sink:
                    with open(sink, "a", encoding="utf-8") as handle:
                        handle.write(f"{request.node.nodeid}\t{resolved}\n")
                raise AssertionError(
                    "REFUSED a CLAUDE.md write outside the tmp tree: "
                    f"{resolved}. A test resolved a real document and would "
                    "have written to it. Bind the destination (pass a tmp "
                    "root, or set CLAUDE_PROJECT_DIR to one) rather than "
                    "relaxing this guard."
                )
            return real(target, content, project_root, *args, **kwargs)
        return guarded

    for module in list(sys.modules.values()):
        writer = getattr(module, "_atomic_write_text", None)
        if not callable(writer):
            continue
        origin = getattr(writer, "__module__", "") or ""
        if origin.endswith(("working_memory", "claude_md_manager")):
            monkeypatch.setattr(module, "_atomic_write_text", _wrap(writer))


@pytest.fixture(autouse=True)
def _isolate_memory_store_to_tmp(tmp_path, monkeypatch):
    """Redirect the PACT memory DATABASE to a per-test tmp tree for EVERY test.

    DELIBERATELY A SEPARATE FIXTURE from `_isolate_config_root_to_tmp`, matching
    the one-module-per-reset convention its siblings follow.

    WHICH SUBTREE EACH ONE REACHES, because neither owns the store root alone.
    This fixture sets `PACT_TEST_MEMORY_DIR`, which governs
    `config.get_memory_dir()` and therefore the DATABASE. The sibling patches
    `Path.home()` and clears `CLAUDE_CONFIG_DIR`, and that is what moves
    `session-tracking/` -- written by `hooks/track_files.py` through
    `get_claude_config_dir()` -- even though that subtree lives INSIDE the same
    root. Covering the whole tree takes BOTH, and they redirect through
    DIFFERENT mechanisms because they have to.

    WHY AN ENVIRONMENT VARIABLE AND NOT A `Path.home()` PATCH. The sibling's
    `monkeypatch.setattr(Path, "home", ...)` is in-process only, and it was
    measured insufficient for this store on BOTH axes:

      1. It does not cross a process boundary. A spawned CLI child is a fresh
         interpreter in which the patch never happened, so it resolved the real
         home. The subprocess tests were the larger half of the exposure.
      2. `scripts.config` used to bind its paths AT IMPORT, so the patch reached
         them only when that module first imported INSIDE a test. Any
         module-level `from scripts.memory_api import ...` imports it at
         COLLECTION time instead, and the redirect then reached nothing. The
         protection was real, accidental, and decided by import order.

    `scripts.config` now resolves at use time, which fixes (2) on its own. The
    variable is what fixes (1), because a child inherits the environment and
    nothing else survives the boundary.

    SCOPE: this is a redirect, not a refusal. Production is unaffected, since
    nothing sets the variable there and the resolver falls back to the real
    home exactly as before. Any production entry point that legitimately wants
    the real store keeps getting it.
    """
    monkeypatch.setenv(_MEMORY_DIR_ENV, str(tmp_path / ".claude" / "pact-memory"))


@pytest.fixture(autouse=True)
def _scrub_session_id_from_test_env(monkeypatch):
    """Remove the developer's live session id from the test environment.

    NOT redundant with the ``PYTEST_CURRENT_TEST`` refusal in
    ``pact_session._discover_session_id``. The two fail on DIFFERENT signals:
    the refusal fails if a spawn-environment allowlist keeps
    ``CLAUDE_CODE_SESSION_ID`` and drops ``PYTEST_CURRENT_TEST``; this scrub
    still holds there, because it removes the id itself rather than depending
    on the pytest signal. Removing either one leaves that case uncovered.

    Both fail open if their signal goes missing, so this is a dependency
    upgrade rather than a safety guarantee.
    """
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


@pytest.fixture(autouse=True)
def _confine_embedding_markers(tmp_path_factory, monkeypatch):
    """Point memory_init's marker directory at a directory of this test's own.
    Runs for EVERY test (autouse).

    `memory_init` writes its embedding markers in `_MARKER_DIR` (`/tmp` in
    production), and a session's marker outlives its process by design, so
    without this a run leaves markers in the real /tmp. The variable carries
    the directory to a child the test spawns; the session-wide one set in
    pytest_configure covers what runs outside a test. The bare `memory_init`
    module some tests import is pointed at the same directory, so a marker
    it writes is one the importer-id guard sees. A test that sets
    `_MARKER_DIR` itself replaces this one for that test.

    NOT COVERED: a child whose environment the test builds without this
    variable. It writes its marker in the real /tmp while it runs and
    removes it at exit (a killed child leaves it), so a test that runs a
    memory verb in a child passes the variable on.

    One directory per test, not one per session: a marker one test writes
    must not be the "already attempted" the next test reads.
    """
    try:
        from scripts import memory_init
    except Exception:  # noqa: BLE001 — a broken import fails its own tests
        yield
        return
    # A folder of a random name inside one `markers` folder of the run's base
    # temp directory, not `mktemp`: that lists the base temp directory to
    # number its folder, which costs more the more tests have run, and a
    # folder per test placed there would lengthen every other listing of it.
    root = tmp_path_factory.getbasetemp() / "markers"
    root.mkdir(exist_ok=True)
    markers = Path(tempfile.mkdtemp(dir=root))
    # A child spawned by the test reads the variable at import.
    monkeypatch.setenv(_MARKER_DIR_ENV, str(markers))
    monkeypatch.setattr(memory_init, "_MARKER_DIR", markers)
    # The bare `memory_init` (the scripts directory is on sys.path) is a
    # second module object with its own directory, bound when it was first
    # imported; it writes here too, where the importer-id guard looks.
    bare = sys.modules.get("memory_init")
    if bare is not None and bare is not memory_init:
        monkeypatch.setattr(bare, "_MARKER_DIR", markers)
    yield


@pytest.fixture(scope="module", autouse=True)
def _sqlite_copy_probe_for_module(request):
    """The probe for an ALLOWED module (fixtures/sqlite_copy_probe.py), or
    None. Module-scoped and autouse, so it is installed before the module's
    own module-scoped fixtures run and a connection they open is probed too
    (a session- or package-scoped fixture there is refused by
    tests/test_store_sqlite_copy_guard.py). An overlap no test reported, such
    as one in a module fixture's teardown, fails the module's teardown."""
    name = request.node.path.name
    if not _sqlite_copy_allowed_module(request.node.path):
        yield None
        return
    try:
        from scripts import database
    except Exception:  # noqa: BLE001 — a broken import fails its own tests
        yield None
        return
    patcher = pytest.MonkeyPatch()
    probe = _ModuleProbe(_STDLIB_SQLITE3, database.sqlite3)
    probe.install(patcher)
    _ACTIVE_COPY_PROBES[name] = probe
    try:
        yield probe
    finally:
        _ACTIVE_COPY_PROBES.pop(name, None)
        patcher.undo()
    left = probe.unreported()
    assert not left, (
        "a standard-library and a store-code connection to one file overlapped "
        "(two SQLite copies corrupt its WAL): " + "; ".join(left)
    )


@pytest.fixture(autouse=True)
def _probe_sqlite_copies(_sqlite_copy_probe_for_module):
    """Fail a test of an ALLOWED module (fixtures/sqlite_copy_probe.py) during
    or before which a standard-library sqlite3 connection to a file was open
    while a store-code connection to the same file opened or closed, or the
    reverse. Those modules import the standard module beside the memory
    scripts; where pysqlite3 links SQLite statically that is a second SQLite
    copy, and an overlap corrupts the store's WAL. Every other test module
    keeps the standard module, and the plugin modules that open it
    (`STDLIB_SQLITE3_USERS`), out of its own imports
    (tests/test_store_sqlite_copy_guard.py), so only these are wrapped. A
    standard-library connection reached any other way is not seen.
    """
    probe = _sqlite_copy_probe_for_module
    yield
    if probe is None:
        return
    overlaps = probe.unreported()
    assert not overlaps, (
        "a standard-library and a store-code connection to one file overlapped "
        "(two SQLite copies corrupt its WAL): " + "; ".join(overlaps)
    )


@pytest.fixture(autouse=True)
def _refuse_a_marker_under_an_importer_session_id():
    """Fail a test after which an importer session id's embedding marker exists.

    A module constant from `fixtures.session_marker.importer_session_id()` is
    bound once by every module that imports it, so a save that reaches
    `maybe_embed_pending()` under it would leave a marker shared by every later
    test in the process. The id is unique to this process, so the marker is
    this process's own: remove it, then fail with the remedy.
    """
    yield
    removed = remove_importer_markers()
    assert not removed, (
        f"a save reached the embedding marker under an importer session id "
        f"({', '.join(str(path) for path in removed)}). Give the test its own "
        f"session id with fixtures.session_marker.fresh_session_id."
    )


@pytest.fixture(autouse=True)
def _reset_memory_init_state():
    """Clear the process-global lazy-init flag before EVERY test.

    `memory_init._initialized` is a MODULE-LEVEL global, and
    `ensure_memory_ready()` returns early on it BEFORE resolving any path. Two
    of the three things it guards are PER-DATABASE. That was coherent while the
    store path was constant per process; it stopped being coherent once the
    store became per-test, so a test that runs after one which initialised a
    DIFFERENT store is told the work is already done for a store that has never
    been touched. Measured, not inferred: with the flag left set, a second test
    under its own `tmp_path` store received none of the work.

    WHAT THIS DOES NOT CLOSE, stated here so the reset is not read as more than
    it is. `maybe_embed_pending()` has a SECOND, INDEPENDENT guard: a marker
    file `pact_embedding_attempted_<session>` (in a per-test directory, see
    `_confine_embedding_markers`), which is session-scoped, not per-database,
    and which this fixture deliberately does not remove -- outside the suite
    the marker belongs to the session, and
    `memory_init` separates `clear_embedding_marker()` from
    `reset_initialization()` for exactly that reason. So a second store still
    gets "Already attempted this session" for the catch-up. This fixture
    restores the migration step, not the catch-up.

    NOT the API singleton. `memory_api._instance` is also process-global and
    also unreset, but it does NOT bind a store: it holds `_db_path = None` and
    every operation resolves through `get_db_path()` at call time. Resetting it
    would change no store-related outcome, so it is left alone.

    Imported inside the fixture on purpose. A module-level import would make
    the whole suite's collection depend on `scripts` importing cleanly, turning
    a missing optional dependency into a total collection failure -- the same
    reason `_MEMORY_DIR_ENV` is duplicated as a literal above.
    """
    import sys

    scripts_parent = Path(__file__).parent.parent / "skills" / "pact-memory"
    if str(scripts_parent) not in sys.path:
        sys.path.insert(0, str(scripts_parent))
    try:
        from scripts.memory_init import reset_initialization
    except Exception:
        # The suite must not fail to COLLECT because an optional dependency of
        # the memory package is absent. A test that needs the reset will fail
        # on its own assertion, which is a better signal than a collection error.
        return
    reset_initialization()


# The memory CLI. Reached by subprocess, never imported, for the same reason
# `_MEMORY_DIR_ENV` is a literal above: a module-level import of the memory
# package turns a missing optional dependency into a total collection failure.
_MEMORY_CLI = (
    Path(__file__).parent.parent / "skills" / "pact-memory" / "scripts" / "cli.py"
)


@pytest.fixture
def memory_store(tmp_path):
    """Bring a memory store into existence at a caller path, and return it.

    WHY THIS FIXTURE IS NECESSARY, AND IT IS A CONTRACT AND NOT A CONVENIENCE.
    `cli.main` refuses a `--db-path` that names a store that is ABSENT, for each
    command other than `setup`. A path a caller TYPED is a spelling somebody
    chose, so an absent store there is a typo. `setup` is the one command
    allowed to create at such a path, because bringing a store into existence at
    a named location is its operation.

    So a test that scopes itself with `--db-path` must ASK for its store first.
    Use this fixture rather than a bare `tmp_path / "x.db"`, which names a store
    that does not yet exist and which each command other than `setup` refuses.

    IT SPAWNS `setup` RATHER THAN CALLING `initialize_database`. Two reasons.
    The subprocess binds no store scope in the test process, which the store
    isolation depends on. And it drives the exemption through the real boundary,
    so this fixture fails if the exemption breaks.

    Usage:
        def test_x(self, memory_store):
            db = memory_store("m.db")      # a Path, and the store is present
    """
    def _make(name="memory.db"):
        path = tmp_path / name
        if path.exists():
            return path
        proc = subprocess.run(
            [CHILD_PYTHON, str(_MEMORY_CLI), "setup", "--db-path", str(path)],
            capture_output=True, text=True, timeout=600,
        )
        assert proc.returncode == 0, (
            f"the memory store could not be created at {path}, so the test "
            f"below would measure this failure rather than its own subject. "
            f"rc={proc.returncode} stderr={proc.stderr[:400]!r}"
        )
        assert path.exists(), (
            f"`setup` reported success and left no store at {path}"
        )
        return path

    return _make


@pytest.fixture(autouse=True)
def _confine_agent_definition_scan(tmp_path, monkeypatch):
    """Keep the shadow-definition scan inside the test's own tree. Runs for
    EVERY test (autouse).

    ``actor_identity._definition_dirs`` walks from the frame's cwd up to the
    filesystem root looking for ``.claude/agents``. A test's cwd lives under
    pytest's basetemp, so on a machine where an ancestor of basetemp holds an
    agents directory (TMPDIR under ``$HOME``, or ``HOME=/tmp``), the walk
    reaches the operator's real ``~/.claude/agents``. PACT itself installs
    ``pact-*.md`` symlinks there, and with the config root redirected by
    ``_isolate_config_root_to_tmp`` those links point outside the test's
    plugin cache, so they read as non-plugin shadows and flip the verdict of
    every bare-type test (#1670 final test review, MA2: 15 tests).

    The wrapper keeps the REAL scan and drops only the directories outside
    ``tmp_path`` and the redirected config root, so every directory a test
    builds is still scanned. A test that needs another root patches
    ``_definition_dirs`` itself, which replaces this wrapper for that test.
    """
    try:
        from shared import actor_identity
        from shared.paths import get_claude_config_dir
    except Exception:  # noqa: BLE001 — a broken import fails its own tests
        yield
        return
    real = actor_identity._definition_dirs

    def _confined(input_data):
        roots = [tmp_path.resolve(), get_claude_config_dir().resolve()]
        kept = []
        for directory in real(input_data):
            try:
                resolved = directory.resolve()
            except OSError:
                continue
            if any(resolved == root or root in resolved.parents for root in roots):
                kept.append(directory)
        return kept

    monkeypatch.setattr(actor_identity, "_definition_dirs", _confined)
    yield
