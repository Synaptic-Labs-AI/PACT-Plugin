"""
Location: pact-plugin/tests/clock_shift/clock_shift_census.py
Summary: Fails a clock-shift sweep in which a child process ran on the real clock.
Used by: tests/conftest.py, whose pytest_configure installs it, whose
         pytest_testnodedown collects each xdist worker's findings, and whose
         pytest_sessionfinish reports; tests/test_clock_shift_instrument.py
         loads the same module in its child runs.

Does nothing unless PACT_TEST_CLOCK_SHIFT_SECONDS is set. Two checks:

1. A child launched as a Python interpreter or a shell (bash, sh, zsh) is a miss
   when the environment it receives drops PACT_TEST_CLOCK_SHIFT_SECONDS, when
   its PYTHONPATH does not carry this directory, or when an entry ahead of this
   directory holds a sitecustomize that does not import clock_shift_shim. The
   environment is the explicit `env` when one is passed, else this process's.
2. When a Python child that writes THIS run's ledger ran, and no child process
   wrote to it, the shim did not load in children. A child whose env points the
   ledger elsewhere still gets check 1 but is not counted here.

A launch whose explicit env carries PACT_TEST_CLOCK_SHIFT_CENSUS_EXEMPT is not
checked. Only tests/test_clock_shift_instrument.py sets it, on the launches that
deliberately run unshifted or without the shim, and a guard arm there pins that.

Launches are seen through the `subprocess.Popen` and `os.posix_spawn` audit
events. The suite launches nothing through os.system, os.exec* or os.spawn*,
which raise other events, so a launch added through one of those is not seen.

Under xdist a worker cannot fail the run (the controller ignores a worker's exit
status), and check 2 is vacuous inside a worker, because every sibling worker and
the controller also write the ledger. So a worker's finish() hands its misses,
its Python child count and its pid to the controller through workeroutput,
collect() gathers them as each worker goes down, and the controller's finish()
runs check 2 once for the whole run: the workers' children counted, and the
controller's and workers' own ledger lines ignored. The controller's own Python
launches are its workers, so they get check 1 but are not counted for check 2:
the controller counts only what workers hand over once any worker has been
reported down, whether or not a pid came with it.
A worker that crashes before its finish() hands over no misses and no child
count. Its pid is still excluded from check 2, taken for every node, crashed or
restarted, from the subprocess its execnet popen gateway holds (xdist's
workerinfo carries no pid). A gateway that exposes no such subprocess gives no
pid, and then that worker's own ledger lines would count as a child's. That path
is execnet's private gateway._io.popen.pid, so
tests/test_clock_shift_instrument.py's
test_under_xdist_a_crashed_workers_ledger_line_is_not_a_childs pins it: a real
xdist worker crashes under the locked xdist and execnet, and the arm fails if
the path gives that worker no pid or a pid other than its own.

Each problem line names its test from PYTEST_CURRENT_TEST at launch time. A test
that deletes that variable, to reach a refusal it gates, prints as "<outside a
test>"; the lines around it follow launch order and place it.
"""
import os
import sys
from pathlib import Path

SHIFT_ENV = "PACT_TEST_CLOCK_SHIFT_SECONDS"
LEDGER_ENV = "PACT_TEST_CLOCK_SHIFT_LEDGER"
SHIM_DIR = Path(__file__).resolve().parent
CHAIN_LINE = "import clock_shift_shim"
EXEMPT_ENV = "PACT_TEST_CLOCK_SHIFT_CENSUS_EXEMPT"
_SHELLS = frozenset({"bash", "sh", "zsh"})

WORKEROUTPUT_KEY = "clock_shift_census"

_state = {"installed": False, "misses": [], "python_children": 0, "workers": [], "worker_children": 0,
          "collected": set()}


def installed():
    return _state["installed"]


def install():
    """Install the launch audit hook once, and only while the shift is on."""
    if _state["installed"] or not os.environ.get(SHIFT_ENV):
        return
    # Python calls every audit hook on every audit event. Measured per event on
    # Python 3.12.3, Neoverse-V1: no hooks 213 ns, one census about 445 ns, the
    # ordinary session's two (HOME and child-pytest) about 550 ns, all three 636
    # ns (the clock-shift census installs only when PACT_TEST_CLOCK_SHIFT_SECONDS
    # is set); +1.4% to +1.8% wall-clock on test_session_init and test_merge_guard.
    # A do-nothing hook alone adds about 214 ns, which no early return removes; one
    # dispatcher shared by the censuses would save about 86 ns (about 0.4%), not taken.
    sys.addaudithook(_audit)
    _state["installed"] = True


def _audit(event, args):
    if event == "subprocess.Popen":
        executable, argv, cwd, env = args
    elif event == "os.posix_spawn":
        (executable, argv, env), cwd = args, None
    else:
        return
    try:
        _check(executable, argv, cwd, env)
    except Exception as exc:  # a raising audit hook would break the launch it watches
        _record("the census could not inspect a launch: %r" % (exc,))


def _capture_process_interpreter():
    """The process interpreter's absolute path, captured once at import.

    A process started through a relative PATH entry spells sys.executable
    relatively; resolving it at import, before any chdir, is the same doctrine
    the interpreter blocks use. A non-string or empty sys.executable yields
    None rather than an import-time crash. A BARE name yields None too: it has
    no directory component, so ``realpath("")`` would resolve to the working
    directory and fabricate ``<cwd>/<name>`` -- the input the canonical block
    refuses. Such a launch stays classifiable by the name-prefix clause and
    by spelling equality with ``sys.executable``. A relative spelling whose
    resolved path does not exist (for example whose directory was removed)
    yields None too. The spelling-equality clause in
    ``_same_file_as_process_interpreter`` is separate and unchanged: a launch
    spelling equal to ``sys.executable`` is still accepted by spelling.
    """
    executable = sys.executable  # guard-allow-raw-binding
    if not isinstance(executable, str) or not executable:
        return None
    if not os.path.dirname(executable):
        return None
    if "\x00" in executable:
        return None
    if os.path.isabs(executable):
        return executable
    try:
        resolved = os.path.join(  # guard-allow-raw-binding
            os.path.realpath(os.path.dirname(executable)),
            os.path.basename(executable),
        )
    except (OSError, ValueError, TypeError):
        return None
    return resolved if os.path.exists(resolved) else None


_PROCESS_INTERPRETER = _capture_process_interpreter()


def _same_file_as_process_interpreter(word, cwd=None):
    """True when `word` names the process interpreter's physical file.

    Physical identity, not spelling: a renamed or non-standard interpreter
    name matches no basename prefix, and a relative process spelling defeats
    string equality. A NON-absolute word is resolved against `cwd`, the
    launch's working directory from the audit event, because the census
    process may be running somewhere else; an absolute word is compared as
    written. The comparison against the import-time capture does not depend
    on a later chdir of this process. A non-string, missing or unstattable
    word is not an interpreter; no exception escapes.
    """
    if not isinstance(word, str) or not word:
        return False
    executable = sys.executable  # guard-allow-raw-binding
    if isinstance(executable, str) and word == executable:
        return True
    if _PROCESS_INTERPRETER is None:
        return False
    candidate = word
    if not os.path.isabs(candidate) and cwd:
        candidate = os.path.join(os.fsdecode(cwd), candidate)
    if candidate == _PROCESS_INTERPRETER:
        return True
    try:
        return os.path.samefile(candidate, _PROCESS_INTERPRETER)
    except (OSError, ValueError, TypeError):
        return False


def _check(executable, argv, cwd, env):
    current = os.environ.get("PYTEST_CURRENT_TEST", "")
    argv = [os.fsdecode(a) for a in ([argv] if isinstance(argv, (str, bytes)) else (argv or []))]
    names = [os.fsdecode(executable)] if executable else []
    names += argv[:1]
    is_python = any(
        os.path.basename(n).startswith("python")
        or _same_file_as_process_interpreter(n, cwd)
        for n in names
    )
    if not (is_python or any(os.path.basename(n) in _SHELLS for n in names)):
        return
    explicit = env is not None and env is not os.environ
    env = {os.fsdecode(k): os.fsdecode(v) for k, v in env.items()} if explicit else os.environ
    if explicit and env.get(EXEMPT_ENV):
        return
    if is_python and (not explicit or env.get(LEDGER_ENV) == os.environ.get(LEDGER_ENV)):
        _state["python_children"] += 1
    if explicit and not env.get(SHIFT_ENV):
        problem = "its env drops %s" % SHIFT_ENV
    else:
        problem = _pythonpath_problem(env.get("PYTHONPATH", ""), os.fsdecode(cwd) if cwd else None)
    if problem:
        _record("%s: %s -- %s" % (current or "<outside a test>", " ".join(" ".join(argv).split())[:160], problem))


def _pythonpath_problem(pythonpath, cwd):
    base = Path(cwd) if cwd else Path.cwd()
    shadowed = None
    first_site_seen = False
    for entry in pythonpath.split(os.pathsep):
        if not entry:
            continue
        path = (base / entry).resolve()
        if path == SHIM_DIR:
            return shadowed
        if first_site_seen:
            continue
        source = _sitecustomize_source(path)
        if source is not None:
            # Only the first sitecustomize on the path is imported.
            first_site_seen = True
            if CHAIN_LINE not in source:
                shadowed = "the sitecustomize in %s runs instead of the shim and does not import it" % path
    return shadowed or "its PYTHONPATH does not carry %s" % SHIM_DIR


def _sitecustomize_source(directory):
    module, package = directory / "sitecustomize.py", directory / "sitecustomize"
    if module.is_file():
        target = module
    elif package.is_dir():
        target = package / "__init__.py"
    else:
        return None
    try:
        return target.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _record(line):
    if line not in _state["misses"]:
        _state["misses"].append(line)


def _children_wrote_ledger(own=()):
    ledger = os.environ.get(LEDGER_ENV)
    if not ledger:
        return False
    try:
        lines = Path(ledger).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return False
    own = {str(os.getpid()), *(str(pid) for pid in own)}
    return any(line.split(" ", 1)[0] not in own for line in lines if line.strip())


def _gateway_pid(node):
    """The pid of the process a popen gateway started for an xdist node, or None.

    xdist's workerinfo carries no pid, and a crashed worker hands nothing over,
    so the pid comes from the subprocess execnet's popen gateway holds.
    """
    io = getattr(getattr(node, "gateway", None), "_io", None)
    pid = getattr(getattr(io, "popen", None), "pid", None)
    return pid if isinstance(pid, int) else None


def collect(node):
    """Controller side: take what a finished xdist worker handed over, and every
    worker's pid, a crashed one's included, so its own ledger lines never count
    as a child's. A finished worker's gateway pid and handed-over pid are
    normally the same process and are recorded once; if they differ, both are.
    Each worker is taken once: xdist reports a worker stopped by a keyboard
    interrupt down twice (worker_workerfinished, then worker_errordown), and a
    worker it restarts after a crash is a new node with a new gateway id."""
    key = getattr(getattr(node, "gateway", None), "id", None) or id(node)
    if key in _state["collected"]:
        return
    _state["collected"].add(key)
    found = (getattr(node, "workeroutput", None) or {}).get(WORKEROUTPUT_KEY)
    pid = _gateway_pid(node)
    if pid is not None:
        _state["workers"].append(pid)
    if not found:
        return
    name = getattr(getattr(node, "gateway", None), "id", "worker")
    if found["pid"] != pid:
        _state["workers"].append(found["pid"])
    _state["worker_children"] += found["python_children"]
    for line in found["misses"]:
        _state["misses"].append("[%s] %s" % (name, line))


def finish(session):
    """Report every problem and fail the session when there is one; a worker hands
    its findings to the controller instead."""
    if not _state["installed"]:
        return
    workeroutput = getattr(session.config, "workeroutput", None)
    if workeroutput is not None:
        workeroutput[WORKEROUTPUT_KEY] = {
            "misses": list(_state["misses"]),
            "python_children": _state["python_children"],
            "pid": os.getpid(),
        }
        return
    problems = list(_state["misses"])
    if _state["collected"]:  # an xdist controller: any worker reported down
        children, own = _state["worker_children"], _state["workers"]
    else:
        children, own = _state["python_children"], ()
    if children and not _children_wrote_ledger(own):
        problems.append(
            "the shim did not load in children: %d Python launch(es) writing this run's "
            "ledger seen, and no child process wrote to %s (%s)"
            % (children, LEDGER_ENV, os.environ.get(LEDGER_ENV, "unset"))
        )
    if not problems:
        return
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    # xdist's progress can leave the terminal mid-line ("....[100%]"), which
    # write_line does not break, so the report would join it. Start a new line.
    if reporter is not None and getattr(getattr(reporter, "_tw", None), "width_of_current_line", 0):
        reporter.write("\n")
    write = reporter.write_line if reporter is not None else (lambda line: print(line, file=sys.stderr))
    write("clock-shift census: %d problem(s); this run did not shift every clock" % len(problems))
    for line in problems:
        write("  " + line)
    # Raise a clean status only: an interrupted, internal-error or usage-error
    # session keeps the status that says so.
    if int(session.exitstatus) == 0:
        session.exitstatus = 1
