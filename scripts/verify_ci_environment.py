#!/usr/bin/env python3
"""Check that the running interpreter's environment is the pinned CI set.

Compares the distributions this interpreter can import (along its own
sys.path) with constraints-ci.txt at the repository root:

- every pinned name, pip included, is installed at its pinned version, and
  every package the pins require is installed;
- nothing is installed outside the pins' Requires-Dist closure, plus pip
  and RUNNER_BASELINE;
- no distribution is installed twice along the path (the first copy is the
  one Python imports, so that is the one checked);
- `python3` on PATH is this interpreter, so a child started as `python3`
  imports from the same environment.

CI runs it immediately before the test step and as the job's last step;
the test suite runs the same check inside its own process, at the start
and end of the pytest session. It is dev tooling and does not ship with
the plugin.

Not covered:
- isolated-environment tools started from Python code (the word check reads only workflow, action, `.cursor/install.sh` and tracked shell and Makefile text);
- an unpinned package installed and then removed between two checks, by a route other than `pip uninstall` (removing a pinned package, or a package the pins require, is reported as MISSING);
- integrity: the hashes in constraints-ci.txt are checked by pip at install time (`--require-hashes`), not here; this script checks names and versions only;
- `pip wheel`, `pip download` and package builds, which do not change the tested environment;
- vendored code without distribution metadata.

constraints-ci.txt is a lock generated from constraints-ci.in: every
distribution of the closure is pinned, so the closure equals the pin set and
every installed distribution is version-checked.

Usage: python scripts/verify_ci_environment.py [--report] [--constraints PATH]
Exit codes: 0 ok (always 0 under --report), 1 drift, 2 a constraints line
that is not an exact pin or its hash, or a usage error (2 even under --report).

Import-time dependencies are stdlib only; `packaging` is imported inside
functions, falling back to pip's vendored copy.

No `from __future__ import annotations`: with string annotations, the
dataclass below fails to build when a caller loads this file by path
without registering it in sys.modules, which is how the tests load it.
"""

import argparse
import dataclasses
import importlib.metadata
import os
import pathlib
import re
import shutil
import sys
from collections.abc import Mapping, Sequence

# Normalized distribution name -> reason. Distributions the CI runner image
# ships with. They are closure ROOTS, so their own dependencies are allowed
# too. Measured EMPTY on the CI runner (Python 3.12.15, ubuntu-latest): the
# image adds nothing outside the pins' closure. If a runner-image update adds
# a package, CI goes red with it under UNEXPECTED; confirm with a --report run
# that it comes from the image, not from an install, then add it here with
# the reason.
RUNNER_BASELINE: dict[str, str] = {}

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
DEFAULT_CONSTRAINTS = REPO_ROOT / "constraints-ci.txt"

_PIN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*==[A-Za-z0-9._+!-]+")
_HASH_RE = re.compile(r"--hash=sha256:[0-9a-f]{64}")
_CONTINUATION = " \\"
_TRAILING_COMMENT_RE = re.compile(r"\s+#.*$")
_NO_PYTHON3 = "<no python3 on PATH>"


class ConstraintsError(ValueError):
    """constraints-ci.txt has a line that is not an exact pin or its hash."""


def normalize(name: str) -> str:
    """PEP 503 name: lowercase, runs of `-`, `_` and `.` become one `-`."""
    return re.sub(r"[-_.]+", "-", name).lower()


def read_lock(path: pathlib.Path) -> dict[str, tuple[str, tuple[str, ...]]]:
    """Normalized name -> (exact version, its sha256 hashes).

    A pin is `name==version`, alone or with a trailing ` # comment`, or ending
    in ` \\` to continue onto hash lines. A continuation line holds exactly
    one `--hash=sha256:<64 lowercase hex>`, itself ending in ` \\` when another
    follows. Blank and full-line-comment lines are skipped outside a
    continuation. Anything else raises ConstraintsError naming its line: a
    wildcard, marker, extras, URL or option line; a hash line that no pin
    continues onto; a continuation that reaches a blank line, a comment or the
    end of the file; and a name pinned twice. A pin with no hash lines is
    accepted here; the shipped file's hashes are pinned by a test and enforced
    by `--require-hashes` at install time.
    """
    pins: dict[str, tuple[str, tuple[str, ...]]] = {}
    current: tuple[str, str, list[str]] | None = None
    continued = False
    number = 0
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        stripped = raw.strip()
        if continued:
            line = stripped
            continued = line.endswith(_CONTINUATION)
            if continued:
                line = line[:-len(_CONTINUATION)].rstrip()
            if not _HASH_RE.fullmatch(line):
                raise ConstraintsError(
                    f"{path}:{number}: a continued pin must be followed by a "
                    f"`--hash=sha256:<64 hex>` line: {stripped!r}")
            current[2].append(line.partition(":")[2])
            continue
        if current is not None:
            name, version, hashes = current
            pins[normalize(name)] = (version, tuple(hashes))
            current = None
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("--hash"):
            raise ConstraintsError(
                f"{path}:{number}: a hash line that no pin continues onto: {stripped!r}")
        continued = stripped.endswith(_CONTINUATION)
        line = (stripped[:-len(_CONTINUATION)].rstrip() if continued
                else _TRAILING_COMMENT_RE.sub("", stripped).strip())
        if not _PIN_RE.fullmatch(line):
            raise ConstraintsError(
                f"{path}:{number}: not an exact `name==version` pin: {stripped!r}")
        name, version = line.split("==", 1)
        if normalize(name) in pins:
            raise ConstraintsError(f"{path}:{number}: {name!r} is pinned twice")
        current = (name, version, [])
    if continued:
        raise ConstraintsError(
            f"{path}:{number}: the file ends inside a continued pin")
    if current is not None:
        name, version, hashes = current
        pins[normalize(name)] = (version, tuple(hashes))
    return pins


def read_pins(path: pathlib.Path) -> dict[str, str]:
    """Normalized name -> exact version; see read_lock for the accepted lines."""
    return {name: version for name, (version, _) in read_lock(path).items()}


@dataclasses.dataclass(frozen=True)
class Verdict:
    wrong_version: dict[str, tuple[str, str]]   # name -> (installed effective, pinned)
    missing: tuple[str, ...]                    # pinned or pin-required names not installed
    unexpected: tuple[str, ...]                 # installed, outside the closure
    shadowed: dict[str, tuple[str, ...]]        # name -> every location, sys.path order
    interpreter_mismatch: tuple[str, str] | None  # (which python3, sys.executable), unresolved

    @property
    def ok(self) -> bool:
        return not (self.wrong_version or self.missing or self.unexpected
                    or self.shadowed or self.interpreter_mismatch)

    def render(self) -> str:
        if self.ok:
            return "CI environment matches constraints-ci.txt."
        out: list[str] = []
        remedies: list[str] = []
        if self.wrong_version:
            out.append("WRONG VERSION (installed, pinned):")
            out += [f"  {n}: {got} != {want}"
                    for n, (got, want) in sorted(self.wrong_version.items())]
        if self.missing:
            out.append("MISSING (pinned or required by a pin, not installed):")
            out += [f"  {n}" for n in self.missing]
        if self.wrong_version or self.missing:
            # The workflows install with --only-binary=:all:, which refuses a
            # source build; a developer machine may have no wheel for a pin.
            if os.environ.get("GITHUB_ACTIONS") == "true":
                remedies.append(
                    "install the pinned set: python -m pip install --only-binary=:all: --require-hashes -r constraints-ci.txt")
            else:
                remedies.append(
                    "install the pinned set: python -m pip install --require-hashes -r constraints-ci.txt"
                    " (where a pin has no wheel for this platform, pip builds it from source,"
                    " and that build's own dependencies install without hash checks)")
        if self.unexpected:
            out.append("UNEXPECTED (installed, outside the pinned set's dependency closure):")
            out += [f"  {n}" for n in self.unexpected]
            remedies.append(
                "an unpinned package: pin it in constraints-ci.in and refresh the lock "
                "(command in its header), or remove the install that added it")
            remedies.append(
                "a distribution that ships with the runner image: add it to "
                "RUNNER_BASELINE in scripts/verify_ci_environment.py with a reason")
        if self.shadowed:
            out.append("SHADOWED (installed more than once; the first is imported):")
            for n, locations in sorted(self.shadowed.items()):
                out.append(f"  {n}:")
                out += [f"    {loc}" for loc in locations]
            remedies.append(
                "a shadowed or out-of-path package: remove the extra path or install")
        if self.interpreter_mismatch:
            which, exe = self.interpreter_mismatch
            out.append("INTERPRETER MISMATCH (python3 on PATH is not this interpreter):")
            out.append(f"  python3 on PATH: {which}")
            out.append(f"  sys.executable:  {exe}")
            remedies.append(
                "an interpreter mismatch: fix PATH, and launch children "
                "through the absolute interpreter captured at import "
                "(CHILD_PYTHON in tests); do not launch a child through a "
                "raw sys.executable")
        out.append("Remedies:")
        out += [f"  - {r}" for r in remedies]
        return "\n".join(out)


def _requirement_class():
    try:
        from packaging.requirements import Requirement
    except ImportError:
        from pip._vendor.packaging.requirements import Requirement
    return Requirement


def _same_version(installed: str, pinned: str) -> bool:
    try:
        from packaging.version import InvalidVersion, Version
    except ImportError:
        from pip._vendor.packaging.version import InvalidVersion, Version
    try:
        return Version(installed) == Version(pinned)
    except InvalidVersion:
        return installed == pinned


def _bin_dir(executable: str) -> str:
    """The real directory an interpreter path sits in.

    Compared instead of the interpreter's own realpath: a venv's python is a
    symlink to the base interpreter, so a realpath comparison reads a venv
    and the system python3 as the same interpreter.
    """
    return os.path.realpath(os.path.dirname(os.path.abspath(executable)))


def _captured_interpreter(executable):
    """The process interpreter, absolute, using the six mirrors' derivation.

    An already-absolute spelling is kept byte-identical; a relative spelling
    resolves its DIRECTORY physically (the kernel follows a symlink before
    ``..``) and keeps the basename. The mirrors' malformed classes (a
    non-string, empty, bare-name or NUL-containing value) yield ``None``: a
    raw empty value has ``os.path.dirname('') == ''``, so ``_bin_dir('')``
    names the cwd's PARENT and ``_bin_dir('python3')`` names the cwd -- a
    directory the process does not occupy. Keeping such a value raw would
    make a `python3` found in that fabricated directory compare EQUAL, so the
    comparison must fail closed. The raw value is retained separately for the
    mismatch report. An OSError during physical resolution also yields None.
    """
    if (not isinstance(executable, str) or not executable
            or not os.path.dirname(executable)
            or "\x00" in executable):
        return None
    if os.path.isabs(executable):
        return executable
    try:
        return os.path.join(
            os.path.realpath(os.path.dirname(executable)),
            os.path.basename(executable),
        )
    except (OSError, ValueError, TypeError):
        return None


# The process interpreter's physical bin directory, captured AT IMPORT.
# `sys.executable` is fixed at process start: a relative spelling (the
# process was found through a relative PATH entry) is valid only against the
# START directory, so resolving it at check time made a chdir name the wrong
# directory and the comparison report a mismatch for one interpreter or
# equality across two. `found` stays call-time: `shutil.which` has just
# searched THIS cwd, so its relative result must be resolved against the
# same cwd. A broken capture yields None, and the comparison refuses it,
# reporting the raw value the process carried.
_RAW_INTERPRETER = sys.executable
_ABSOLUTE_INTERPRETER = _captured_interpreter(_RAW_INTERPRETER)
try:
    _INTERPRETER_BIN_DIR = (
        _bin_dir(_ABSOLUTE_INTERPRETER)
        if _ABSOLUTE_INTERPRETER is not None
        else None)
except (OSError, ValueError, TypeError):
    _INTERPRETER_BIN_DIR = None


def _effective_distributions(path: Sequence[str]):
    """(name -> first distribution along `path`, name -> every location)."""
    effective: dict[str, importlib.metadata.Distribution] = {}
    locations: dict[str, list[str]] = {}
    for entry in path:
        for dist in importlib.metadata.distributions(path=[entry]):
            raw_name = dist.metadata["Name"]
            if not raw_name:
                continue
            name = normalize(raw_name)
            where = os.path.realpath(str(getattr(dist, "_path", entry)))
            seen = locations.setdefault(name, [])
            if where not in seen:  # the same dist-info reached twice is one copy
                seen.append(where)
            effective.setdefault(name, dist)
    return effective, locations


def _closure(roots: Sequence[str], effective, required: set[str] | None = None) -> set[str]:
    """Names reachable from `roots` through Requires-Dist, honouring the
    extras each requirement requests. When `required` is given, every name
    reached through a Requires-Dist edge is added to it, installed or not."""
    Requirement = _requirement_class()
    done: dict[str, frozenset[str]] = {}
    work = [(name, frozenset()) for name in roots]
    while work:
        name, extras = work.pop()
        if name in done and extras <= done[name]:
            continue
        extras = done.get(name, frozenset()) | extras
        done[name] = extras
        dist = effective.get(name)
        if dist is None:
            continue
        for spec in dist.requires or []:
            try:
                req = Requirement(spec)
            except Exception:
                continue  # unparseable: its target stays outside the closure (fails closed)
            if req.marker is not None and not any(
                    req.marker.evaluate({"extra": e}) for e in {""} | extras):
                continue
            work.append((normalize(req.name), frozenset(req.extras)))
            if required is not None:
                required.add(normalize(req.name))
    return set(done)


def check_environment(
    pins: dict[str, str],
    *,
    path: Sequence[str] | None = None,
    baseline: Mapping[str, str] = RUNNER_BASELINE,
    check_interpreter: bool = True,
) -> Verdict:
    effective, locations = _effective_distributions(sys.path if path is None else path)
    roots = list(pins) + ["pip"] + [normalize(n) for n in baseline]
    closure = _closure(roots, effective)
    # Names the PINNED set requires (pip and baseline roots excluded): each
    # must be installed, so a removed transitive is reported, not ignored.
    required: set[str] = set()
    _closure(list(pins), effective, required)
    wrong_version: dict[str, tuple[str, str]] = {}
    missing = {n for n in required if n not in effective}
    for name, pinned in sorted(pins.items()):
        dist = effective.get(name)
        if dist is None:
            missing.add(name)
        elif not _same_version(dist.version, pinned):
            wrong_version[name] = (dist.version, pinned)
    mismatch = None
    if check_interpreter:
        found = shutil.which("python3")
        if (found is None or _INTERPRETER_BIN_DIR is None
                or _bin_dir(found) != _INTERPRETER_BIN_DIR):
            reported_interpreter = (
                _ABSOLUTE_INTERPRETER
                if isinstance(_ABSOLUTE_INTERPRETER, str)
                else repr(_RAW_INTERPRETER))
            mismatch = (os.path.abspath(found) if found else _NO_PYTHON3,
                        reported_interpreter)
    return Verdict(
        wrong_version=wrong_version,
        missing=tuple(sorted(missing)),
        unexpected=tuple(sorted(set(effective) - closure)),
        shadowed={n: tuple(locs) for n, locs in sorted(locations.items()) if len(locs) > 1},
        interpreter_mismatch=mismatch,
    )


def measurement(
    pins: dict[str, str],
    *,
    path: Sequence[str] | None = None,
    baseline: Mapping[str, str] = RUNNER_BASELINE,
) -> str:
    """The one-line measurement the CLI prints first: the interpreter, the
    python3 on PATH, and how many distributions are effective and allowed.
    The test session prints the same string, so the two lines always match."""
    effective, _ = _effective_distributions(sys.path if path is None else path)
    closure = _closure(list(pins) + ["pip"] + [normalize(n) for n in baseline], effective)
    return (f"sys.executable={sys.executable} which python3={shutil.which('python3')} "
            f"effective distributions={len(effective)} closure={len(closure)}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check this interpreter's environment against constraints-ci.txt.")
    parser.add_argument("--report", action="store_true",
                        help="print the verdict and every distribution, but exit 0")
    parser.add_argument("--constraints", type=pathlib.Path, default=DEFAULT_CONSTRAINTS,
                        help="constraints file (default: constraints-ci.txt at the repo root)")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # argparse exits 2 on a usage error, 0 on --help
        return 2 if exc.code else 0
    try:
        pins = read_pins(args.constraints)
    except (ConstraintsError, OSError) as exc:
        print(f"CONSTRAINTS ERROR: {exc}", file=sys.stderr)
        return 2
    effective, _ = _effective_distributions(sys.path)
    print(measurement(pins) + (" (report only)" if args.report else ""))
    verdict = check_environment(pins)
    if args.report:
        for name in sorted(effective):
            print(f"{name}=={effective[name].version}")
    print(verdict.render())
    if verdict.ok or args.report:
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
