"""CLI pre-flight boundary refusal for auto-loaded pytest/ruff config files.

Exercises cmd_check over a temp git repo with a fake gh on PATH: a PR diff
that adds a pytest/ruff auto-loaded config file (pytest.toml, .pytest.toml,
.pytest.ini, ruff.toml, .ruff.toml, setup.cfg, tox.ini — root or under
pact-plugin) must be refused with boundary:ci_scripts_instructions before any
policy check runs, leaving no check receipt and no marker file.
"""

import json
import os
import subprocess
from pathlib import Path

import pytest

from helpers import CHILD_PYTHON

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "auto_mode.py"

FAKE_GH = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
state = json.loads(Path(os.environ["FAKE_GH_STATE"]).read_text(encoding="utf-8"))
args = sys.argv[1:]
def emit(payload):
    sys.stdout.write(json.dumps(payload))
    sys.exit(0)
if args[:2] == ["repo", "view"]:
    emit(state["repo_view"])
if args[:2] == ["api", "user"]:
    emit({"login": "test-holder"})
if args[:1] == ["api"] and args[1] == "repos/owner/repo/git/ref/heads/main":
    emit({"object": {"sha": state["main_sha"]}})
if args[:2] == ["pr", "view"]:
    emit(state["pr_view"])
sys.stderr.write("unhandled: " + " ".join(args) + "\\n")
sys.exit(1)
"""

POLICY = """schema_version = 1
motions = ["bugs"]
open_pr_cap = 10
trusted_authors = ["michael-wojcik"]
judges = [".pact/auto-mode.toml"]
boundary_extra_paths = []
rules = []
main_red_local_checks = false

[[checks]]
name = "marker"
run = "touch check_ran"
"""


def _git(repo, *args):
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, f"git {' '.join(args)} failed: {proc.stderr}"
    return proc.stdout.strip()


def _write(repo, rel, content):
    target = Path(repo) / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def _commit(repo, message):
    _git(repo, "add", "-A")
    proc = subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "-m",
            message,
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    return _git(repo, "rev-parse", "HEAD")


def _run_cli(args, env, cwd):
    proc = subprocess.run(
        [CHILD_PYTHON, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(cwd),
        timeout=90,
    )
    return proc, json.loads(proc.stdout)


@pytest.mark.parametrize(
    "config_path",
    [
        ".pytest.ini",
        "pytest.toml",
        ".pytest.toml",
        ".ruff.toml",
        "ruff.toml",
        "setup.cfg",
        "tox.ini",
        "pact-plugin/.pytest.ini",
        "pact-plugin/tests/.pytest.ini",
        "pact-plugin/.ruff.toml",
        "pact-plugin/tests/ruff.toml",
        ".venv/bin/python",
        "pact-plugin/pytest.py",
        "pact-plugin/pytest/__init__.py",
    ],
)
def test_check_refuses_preflight_for_auto_loaded_config(tmp_path, config_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    marker = tmp_path / "check_ran"
    policy = POLICY.replace("touch check_ran", f"touch {marker}")
    _git(repo, "init", "-b", "main")
    _write(repo, ".pact/auto-mode.toml", policy)
    _write(repo, "README.md", "start\n")
    base_sha = _commit(repo, "initial")
    _git(repo, "checkout", "-b", "feat")
    _write(repo, config_path, "config = true\n")
    head_sha = _commit(repo, "add auto-loaded config")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(FAKE_GH, encoding="utf-8")
    gh.chmod(0o755)
    state_file = tmp_path / "gh_state.json"
    state_file.write_text(
        json.dumps(
            {
                "repo_view": {
                    "nameWithOwner": "owner/repo",
                    "defaultBranchRef": {"name": "main"},
                },
                "main_sha": base_sha,
                "pr_view": {
                    "headRefOid": head_sha,
                    "baseRefOid": base_sha,
                    "baseRefName": "main",
                    "author": {"login": "michael-wojcik"},
                },
            }
        ),
        encoding="utf-8",
    )
    env = dict(os.environ)
    env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    env["FAKE_GH_STATE"] = str(state_file)
    env["PACT_AUTO_MODE_ALLOW_POLICY_REF"] = "1"
    env.pop("GIT_DIR", None)
    state_dir = tmp_path / "state"
    common = ["--state-dir", str(state_dir), "--policy-ref", "main", "--repo", str(repo)]

    proc, begin = _run_cli(["begin", *common], env, repo)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    proc, payload = _run_cli(
        ["check", "--token", begin["token"], "--pr", "12", *common], env, repo
    )
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert payload["reasons"] == ["boundary:ci_scripts_instructions"]
    assert not marker.exists()
    rows = [
        json.loads(line)
        for line in (state_dir / "ledger.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert not any(row["event"] == "receipt" for row in rows)
