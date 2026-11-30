from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "bench-harness.yml"
RUN_HERMETIC = ROOT / "bench" / "run_hermetic.sh"
BOOTSTRAP = ROOT / "bench" / "bootstrap.sh"
BENCH_LOCK = ROOT / "bench" / "constraints.txt"
SCAFFOLD = ROOT / "bench" / "external" / "native-evals" / "evals" / "bootstrap" / "scaffold.sh"
CI_LOCK = ROOT / "constraints-ci.txt"
GITIGNORE = ROOT / ".gitignore"

PATHS = [
    "bench/**",
    ".github/workflows/bench-harness.yml",
    "constraints-ci.txt",
    "scripts/verify_ci_environment.py",
    "BENCHMARKS.md",
    "CHANGELOG.md",
    "pyproject.toml",
    ".gitignore",
]
HASHED_INSTALL = "--only-binary=:all: --require-hashes -r"
VERIFY = "python scripts/verify_ci_environment.py"
STEPS = [
    ("uses", "actions/checkout"),
    ("uses", "actions/setup-python"),
    ("run", f"python -m pip install {HASHED_INSTALL} constraints-ci.txt"),
    ("run", "ruff check --select F401,F821 --target-version py312 bench/ bench/pact-bench"),
    ("run", "bash bench/bootstrap.sh"),
    ("run", VERIFY),
    ("run", "bash bench/run_hermetic.sh"),
    ("run", VERIFY),
]


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _steps() -> list[dict]:
    jobs = _workflow()["jobs"]
    assert list(jobs) == ["hermetic"]
    return jobs["hermetic"]["steps"]


def _lock(path: Path) -> dict[str, tuple[str, frozenset[str]]]:
    """Name -> (version, sha256 hashes) for every pin; asserts each pin has a hash."""
    pins: dict[str, tuple[str, frozenset[str]]] = {}
    name = None
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^([A-Za-z0-9._-]+)==([^\s;]+)", line)
        if m:
            name = m.group(1).lower()
            assert line.rstrip().endswith("\\"), f"{path.name}: {name} does not continue onto its hashes"
            pins[name] = (m.group(2), frozenset())
        elif name and (h := re.match(r"^\s+--hash=sha256:([0-9a-f]{64})", line)):
            pins[name] = (pins[name][0], pins[name][1] | {h.group(1)})
    unhashed = sorted(n for n, (_, hashes) in pins.items() if not hashes)
    assert not unhashed, f"{path.name}: pins with no hash: {unhashed}"
    return pins


def test_workflow_triggers_and_paths() -> None:
    doc = _workflow()
    on = doc.get("on", doc.get(True))  # PyYAML reads a bare `on` key as True
    assert on == {
        "pull_request": {"paths": PATHS},
        "push": {"branches": ["main"], "paths": PATHS},
    }
    assert doc["permissions"] == {"contents": "read"}
    assert "github.ref" in doc["concurrency"]["group"]


def _matches(rel: str, pattern: str) -> bool:
    """Only the two pattern shapes PATHS uses: an exact path, or `<dir>/**` (every
    file under <dir>, at any depth, dotfiles included). Anything else is refused."""
    if pattern.endswith("/**"):
        prefix = pattern[:-3]
        assert prefix and not set(prefix) & set("*?[]!+"), f"unsupported pattern {pattern!r}"
        return rel.startswith(prefix + "/")
    assert not set(pattern) & set("*?[]!+"), f"unsupported pattern {pattern!r}"
    return rel == pattern


def _covered(rel: str, patterns: list[str] = PATHS) -> bool:
    return any(_matches(rel, pattern) for pattern in patterns)


def test_path_matcher_shapes() -> None:
    assert _covered("bench/tests/x.py", ["bench/**"])
    assert _covered("bench/.venv/x", ["bench/**"])
    assert not _covered("bench", ["bench/**"])
    assert not _covered("benchmarks/x", ["bench/**"])
    assert _covered("BENCHMARKS.md", ["BENCHMARKS.md"])
    assert not _covered("BENCHMARKSxmd", ["BENCHMARKS.md"])
    for pattern in ("bench/*", "*.md", "a?b", "[ab]", "!x", "a+", "**", "b*/**"):
        with pytest.raises(AssertionError, match="unsupported"):
            _covered("x", [pattern])


def test_path_filter_covers_every_literal_root_read_in_bench_tests(pytestconfig: pytest.Config) -> None:
    # Every ROOT / "..." or REPO_ROOT / "..." literal chain in a bench test module that names an
    # existing path, plus pytest's own config file. A chain naming nothing on disk (an --out
    # target a test creates) is not a read. Reads made through helpers or constants (for example
    # runner.TASKS) are NOT visible to this scan; they are covered only because they sit under
    # bench/**, which the workflow filter matches wholesale.
    read = set()
    for module in (ROOT / "bench" / "tests").glob("*.py"):
        for chain in re.findall(r'\b(?:REPO_)?ROOT((?:\s*/\s*"[^"]+")+)', module.read_text(encoding="utf-8")):
            read.add("/".join(re.findall(r'"([^"]+)"', chain)))
    read = {rel for rel in read if (ROOT / rel).exists()}
    # control: the scan sees known reads, including one through prepare.REPO_ROOT (test_prepare).
    assert {"BENCHMARKS.md", "constraints-ci.txt", "bench/results", "bench/README.md"} <= read
    inipath = pytestconfig.inipath
    if inipath is not None and inipath.is_relative_to(ROOT):
        read.add(inipath.relative_to(ROOT).as_posix())
    assert "pyproject.toml" in read  # control: the run's config file was seen
    # GitHub filters changed FILES, so a directory read is covered only if every file under it is.
    files = set()
    for rel in read:
        path = ROOT / rel
        files |= ({p.relative_to(ROOT).as_posix() for p in path.rglob("*") if p.is_file()}
                  if path.is_dir() else {rel})
    missing = sorted(rel for rel in files if not _covered(rel))
    assert not missing, f"read by bench tests but outside the workflow path filter: {missing}"


def test_workflow_steps_are_pinned_and_bracketed() -> None:
    steps = _steps()
    shape = [("uses", s["uses"].split("@")[0]) if "uses" in s else ("run", s["run"].strip())
             for s in steps]
    assert shape == STEPS
    for step in steps:
        if "uses" in step:
            assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", step["uses"]), step["uses"]
        else:
            assert not {"env", "shell", "continue-on-error", "working-directory"} & set(step), step
    assert set(_workflow()["jobs"]["hermetic"]) == {"runs-on", "timeout-minutes", "steps"}
    assert steps[0]["with"]["persist-credentials"] is False
    assert steps[1]["with"] == {"python-version": "3.12"}
    assert steps[-1].get("if") == "always()"
    assert all("if" not in s for s in steps[:-1])
    # The bench suite on bench/.venv takes about 3 minutes plus the venv build: 20 leaves room.
    assert _workflow()["jobs"]["hermetic"]["timeout-minutes"] == 20


def test_workflow_uses_no_secrets_or_model_calls() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert not re.search(r"secrets\.|ANTHROPIC|OPENAI|claude\s+-p|claude plugin eval", text)


def test_run_hermetic_runs_only_bench_tests_from_repo_root() -> None:
    text = RUN_HERMETIC.read_text(encoding="utf-8")
    assert 'cd "$(dirname "$0")/.."' in text
    assert re.search(r'^exec "\$py" -m pytest bench/tests -q "\$@"$', text, re.M)
    assert re.search(r'^py=bench/\.venv/bin/python$', text, re.M)
    assert re.search(r'^\s+py=python$', text, re.M)
    assert re.search(r'^\s+command -v "\$py" >/dev/null 2>&1 \|\| py=python3$', text, re.M)


@pytest.mark.parametrize("venv", ["empty-dir", "dangling-link"])
def test_run_hermetic_refuses_a_broken_bench_venv(venv: str, tmp_path: Path) -> None:
    (tmp_path / "bench").mkdir()
    script = tmp_path / "bench" / "run_hermetic.sh"
    script.write_text(RUN_HERMETIC.read_text(encoding="utf-8"), encoding="utf-8")
    target = tmp_path / "bench" / ".venv"
    if venv == "empty-dir":
        target.mkdir()
    else:
        target.symlink_to(tmp_path / "gone")
    proc = subprocess.run(["bash", str(script)], cwd="/", capture_output=True, text=True,
                          env={"PATH": os.environ["PATH"], "HOME": str(tmp_path)})
    assert proc.returncode == 1
    assert "rerun bench/bootstrap.sh" in proc.stderr


def test_bootstrap_installs_the_hashed_bench_lock() -> None:
    text = BOOTSTRAP.read_text(encoding="utf-8")
    assert "sys.version_info < (3, 12)" in text
    # Build, install and import-check in bench/.venv-new.*, then swap; on a failed swap the old venv returns.
    assert 'tmp="$(mktemp -d "$here/.venv-new.XXXXXX")"' in text
    install = text.index(f'"$tmp/venv/bin/python" -m pip install {HASHED_INSTALL} "$here/constraints.txt"')
    smoke = text.index('"$tmp/venv/bin/python" - <<\'PY\'')
    aside = text.index('mv "$venv" "$tmp/old"')
    assert text.index('python3 -m venv "$tmp/venv"') < install < smoke < aside < text.index('mv "$tmp/venv" "$venv"')
    assert 'if [ -e "$tmp/old" ]; then mv "$tmp/old" "$venv"; fi' in text
    assert 'rm -rf "$venv"' not in text
    assert "--upgrade" not in text
    bench = _lock(BENCH_LOCK)
    assert {"pip", "pytest", "pyyaml"} <= set(bench)
    ci = _lock(CI_LOCK)
    drift = {n: (v[0], ci[n][0]) for n, v in bench.items() if n in ci and ci[n] != v}
    assert not drift, f"bench/constraints.txt version or hashes differ from constraints-ci.txt: {drift}"


def test_bootstrap_build_dir_is_gitignored() -> None:
    # bench/.venv and bootstrap's bench/.venv-new.* build dir must never show as untracked.
    # bench/.venv is checked as the entry itself, never a path below it: git refuses a path
    # beyond a symlink, and a bench/.venv that is a symlink is a shape run_hermetic.sh accepts.
    assert GITIGNORE.is_file()
    for path in ("bench/.venv", "bench/.venv-new.abc123/x"):
        assert subprocess.run(["git", "-C", str(ROOT), "check-ignore", "-q", path]).returncode == 0, path


@pytest.mark.parametrize("shape", ["directory", "symlink"])
def test_a_bench_venv_of_either_shape_is_not_untracked(tmp_path: Path, shape: str) -> None:
    # run_hermetic.sh accepts bench/.venv as a directory or as a link to a venv elsewhere; the
    # repository's own .gitignore must hide both, so neither shows in git status.
    repo = tmp_path / "repo"
    (repo / "bench").mkdir(parents=True)
    (repo / ".gitignore").write_bytes(GITIGNORE.read_bytes())
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
    if shape == "directory":
        shutil.copytree(venv, repo / "bench" / ".venv")
    else:
        (repo / "bench" / ".venv").symlink_to(venv, target_is_directory=True)
    env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"}
    subprocess.run(["git", "init", "-q"], cwd=repo, env=env, check=True)
    status = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=repo, env=env,
                            check=True, capture_output=True, text=True).stdout
    assert status.splitlines() == ["?? .gitignore"], status


def test_scaffold_seed_ignores_host_git_config_and_hooks(tmp_path: Path) -> None:
    # One hostile input per isolation layer: a system and a global config that each
    # ignore README.md (defeated by GIT_CONFIG_NOSYSTEM and GIT_CONFIG_GLOBAL=/dev/null),
    # and a template dir whose pre-commit hook fails and leaves a marker (core.hooksPath).
    marker = tmp_path / "hook-ran"
    hooks = tmp_path / "template" / "hooks"
    hooks.mkdir(parents=True)
    hook = hooks / "pre-commit"
    hook.write_text(f"#!/bin/sh\ntouch {marker}\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    (home / "ignore").write_text("README.md\n", encoding="utf-8")
    ignore_cfg = f"[core]\n\texcludesFile = {home / 'ignore'}\n"
    (home / ".gitconfig").write_text(ignore_cfg, encoding="utf-8")
    (tmp_path / "system.gitconfig").write_text(ignore_cfg, encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "GIT_TEMPLATE_DIR": str(tmp_path / "template"),
           "GIT_CONFIG_SYSTEM": str(tmp_path / "system.gitconfig")}
    subprocess.run(["bash", str(SCAFFOLD)], cwd=work, env=env, check=True)
    assert not marker.exists()
    log = subprocess.run(["git", "log", "--format=%s"], cwd=work, env=env, capture_output=True, text=True, check=True)
    assert log.stdout.strip() == "seed"
