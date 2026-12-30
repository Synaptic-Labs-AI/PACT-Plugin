"""CLI integration tests for scripts/auto_mode.py.

Every test drives the real script over a fresh temp git repo with a fake `gh`
executable on PATH, a temp `--state-dir`, and `--policy-ref` (never a real
remote, never the developer's home state). Verification-level coverage of the
CLI contract: policy reads, lease lifecycle, selection, receipts/gate
(including moved head/base), boundary parking, untrusted authors, check
running and main-check worktree cleanup, status/dry-run no-writes, and the
fail-closed exit codes.
"""

import base64
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

from helpers import CHILD_PYTHON

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "auto_mode.py"
PYTHON = CHILD_PYTHON

FAKE_GH = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

state_path = os.environ.get("FAKE_GH_STATE")
log_path = os.environ.get("FAKE_GH_LOG")
args = sys.argv[1:]
if log_path:
    with open(log_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(args) + "\\n")
state = json.loads(Path(state_path).read_text(encoding="utf-8"))
joined = " ".join(args)
for needle in state.get("fail_substrings", []):
    if needle in joined:
        sys.stderr.write("injected failure: " + needle + "\\n")
        sys.exit(1)

def emit(payload):
    sys.stdout.write(json.dumps(payload))
    sys.exit(0)

if args[:2] == ["repo", "view"]:
    emit(state["repo_view"])
if args[:2] == ["api", "user"]:
    emit(state.get("user", {"login": "test-holder"}))
if args[:1] == ["api"]:
    path = args[1]
    api = state.get("api", {})
    if path in api:
        value = api[path]
        if isinstance(value, dict) and "__status__" in value:
            sys.stderr.write("api error\\n")
            sys.exit(value["__status__"])
        emit(value)
    sys.stderr.write("unknown api path: " + path + "\\n")
    sys.exit(1)
if args[:2] == ["issue", "list"]:
    emit(state.get("issue_list", []))
if args[:2] == ["pr", "list"]:
    limit = "200"
    if "--limit" in args:
        limit = args[args.index("--limit") + 1]
    if limit == "1000":
        emit(state.get("pr_list_1000", state.get("pr_list", [])))
    emit(state.get("pr_list", []))
if args[:2] == ["pr", "view"]:
    number = args[2]
    view = state.get("pr_view", {}).get(number)
    if view is None:
        sys.stderr.write("no pr " + number + "\\n")
        sys.exit(1)
    emit(view)
sys.stderr.write("unhandled gh args: " + joined + "\\n")
sys.exit(1)
"""


def _git(repo, *args, check=True):
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if check and proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {proc.stderr}")
    return proc


def _git_out(repo, *args):
    return _git(repo, *args).stdout.strip()


def _commit(repo, message="change"):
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
    if proc.returncode != 0:
        raise AssertionError(f"commit failed: {proc.stderr}")
    return _git_out(repo, "rev-parse", "HEAD")


def _write(repo, rel, content):
    target = Path(repo) / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return target


def _policy_text(
    motions='["main-red", "bugs", "security", "backlog", "stack", "climb", "create"]',
    open_pr_cap=10,
    trusted_authors='["michael-wojcik", "cursor[bot]"]',
    checks='[[checks]]\nname = "ok"\nrun = "true"\npaths = ["src/**"]\n',
    main_red_local_checks=False,
    extra="",
):
    flag = "true" if main_red_local_checks else "false"
    return (
        "schema_version = 1\n"
        f"motions = {motions}\n"
        f"open_pr_cap = {open_pr_cap}\n"
        f"trusted_authors = {trusted_authors}\n"
        'judges = [".pact/auto-mode.toml"]\n'
        "boundary_extra_paths = []\n"
        "rules = []\n"
        f"main_red_local_checks = {flag}\n"
        f"{extra}\n"
        f"{checks}"
    )


def _setup_repo(tmp_path, policy_text=None, files=None):
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-b", "main")
    _write(repo, ".pact/auto-mode.toml", policy_text or _policy_text())
    for rel, content in (files or {"README.md": "start\n"}).items():
        _write(repo, rel, content)
    main_sha = _commit(repo, "initial")
    return repo, main_sha


def _state(main_sha, api_extra=None, **overrides):
    api = {
        "repos/owner/repo/git/ref/heads/main": {"object": {"sha": main_sha}},
        f"repos/owner/repo/commits/{main_sha}/check-runs?per_page=100&page=1": {
            "total_count": 0,
            "check_runs": [],
        },
    }
    if api_extra:
        api.update(api_extra)
    state = {
        "repo_view": {"nameWithOwner": "owner/repo", "defaultBranchRef": {"name": "main"}},
        "api": api,
        "issue_list": [],
        "pr_list": [],
        "pr_view": {},
        "user": {"login": "test-holder"},
    }
    state.update(overrides)
    return state


def _live_policy_api(repo, policy_text=None):
    """Fake gh contents API entry for reading the live policy from main."""
    main_tip = _git_out(repo, "rev-parse", "main")
    main_blob = _git_out(repo, "rev-parse", "main:.pact/auto-mode.toml")
    text = policy_text if policy_text is not None else _policy_text()
    return {
        f"repos/owner/repo/contents/.pact/auto-mode.toml?ref={main_tip}": {
            "sha": main_blob,
            "content": base64.b64encode(text.encode("utf-8")).decode("ascii"),
        }
    }


class Harness:
    def __init__(self, tmp_path, repo, state):
        self.tmp_path = tmp_path
        self.repo = repo
        self.bin_dir = tmp_path / "bin"
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        gh_path = self.bin_dir / "gh"
        gh_path.write_text(FAKE_GH, encoding="utf-8")
        gh_path.chmod(0o755)
        self.state_file = tmp_path / "gh_state.json"
        self.log_file = tmp_path / "gh_log.jsonl"
        self.state_dir = tmp_path / "state"
        self.set_state(state)
        self.env = dict(os.environ)
        self.env["PATH"] = str(self.bin_dir) + os.pathsep + self.env.get("PATH", "")
        self.env["FAKE_GH_STATE"] = str(self.state_file)
        self.env["FAKE_GH_LOG"] = str(self.log_file)
        self.env["PACT_AUTO_MODE_ALLOW_POLICY_REF"] = "1"
        self.env.pop("GIT_DIR", None)

    def set_state(self, state):
        self.state_file.write_text(json.dumps(state), encoding="utf-8")

    def run(self, *args, policy_ref="main", state_dir=True, cwd=None):
        argv = [PYTHON, str(SCRIPT), *[str(arg) for arg in args]]
        if state_dir:
            argv += ["--state-dir", str(self.state_dir)]
        if policy_ref:
            argv += ["--policy-ref", str(policy_ref)]
        argv += ["--repo", str(self.repo)]
        proc = subprocess.run(
            argv, capture_output=True, text=True, env=self.env, timeout=90, cwd=str(cwd or self.repo)
        )
        try:
            payload = json.loads(proc.stdout)
        except json.JSONDecodeError:
            payload = None
        return proc, payload

    def gh_log(self):
        if not self.log_file.exists():
            return []
        return [
            json.loads(line)
            for line in self.log_file.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def ledger_rows(self):
        path = self.state_dir / "ledger.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _begin(h, *extra):
    proc, payload = h.run("begin", *extra)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    return payload["token"], payload


def _append_gate_allow(h, pr, head_sha, base_sha, policy_sha=None):
    """Seed a matching allow gate row for a job-end merge-ready fixture."""
    if policy_sha is None:
        policy_sha = _git_out(
            h.repo, "rev-parse", "main:.pact/auto-mode.toml"
        )
    row = {
        "v": 1,
        "event": "gate",
        "pr": pr,
        "head_sha": head_sha,
        "base_sha": base_sha,
        "policy_sha": policy_sha,
        "decision": "allow",
        "reasons": [],
        "at": "2026-12-26T00:00:00Z",
    }
    path = h.state_dir / "ledger.jsonl"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row) + "\n")


# ---------------------------------------------------------------------------
# Policy read path
# ---------------------------------------------------------------------------


class TestPolicyReads:
    def test_policy_subcommand_from_git_ref(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        proc, payload = h.run("policy")
        assert proc.returncode == 0, proc.stderr
        assert payload["source"] == "ref:main"
        assert payload["policy_tip"] == main_sha
        assert payload["effective"]["open_pr_cap"] == 10
        assert payload["policy_sha"] == _git_out(repo, "rev-parse", "main:.pact/auto-mode.toml")

    def test_live_policy_read_ignores_loosened_worktree_copy(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path, _policy_text(open_pr_cap=10))
        main_blob = _git_out(repo, "rev-parse", "main:.pact/auto-mode.toml")
        _git(repo, "checkout", "-b", "feature")
        _write(repo, ".pact/auto-mode.toml", _policy_text(open_pr_cap=99))
        _commit(repo, "loosen policy")
        contents = {
            "sha": main_blob,
            "content": base64.b64encode(_policy_text(open_pr_cap=10).encode("utf-8")).decode("ascii"),
        }
        state = _state(
            main_sha,
            api_extra={
                f"repos/owner/repo/contents/.pact/auto-mode.toml?ref={main_sha}": contents,
            },
        )
        h = Harness(tmp_path, repo, state)
        proc, payload = h.run("policy", policy_ref=False)
        assert proc.returncode == 0, proc.stderr
        assert payload["source"] == "default-branch"
        assert payload["effective"]["open_pr_cap"] == 10
        assert payload["policy_sha"] == main_blob

    def test_malformed_and_missing_policy_exit_codes(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        _git(repo, "checkout", "-b", "bad")
        _write(repo, ".pact/auto-mode.toml", "not = [valid\n")
        _commit(repo, "bad policy")
        proc, payload = h.run("policy", policy_ref="bad")
        assert proc.returncode == 1
        assert payload["reasons"] == ["policy_malformed"]

        _git(repo, "checkout", "-b", "nopolicy", "main")
        _git(repo, "rm", "-q", ".pact/auto-mode.toml")
        _commit(repo, "drop policy")
        proc, payload = h.run("policy", policy_ref="nopolicy")
        assert proc.returncode == 3
        assert payload["error"] == "policy_unreadable"

        proc, payload = h.run("policy", policy_ref="does-not-exist")
        assert proc.returncode == 3
        assert payload["error"] == "policy_unreadable"

    def test_status_reports_policy_malformed_exit_1(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        _git(repo, "checkout", "-b", "bad")
        _write(repo, ".pact/auto-mode.toml", _policy_text(extra="unknown_key = 1\n"))
        _commit(repo, "unknown key")
        proc, payload = h.run("status", policy_ref="bad")
        assert proc.returncode == 1
        assert payload["reasons"] == ["policy_malformed"]

    def test_huge_integer_policy_is_policy_malformed_exit_1(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        _git(repo, "checkout", "-b", "hugepolicy")
        _write(
            repo,
            ".pact/auto-mode.toml",
            _policy_text(extra="huge = " + "9" * 5000 + "\n"),
        )
        _commit(repo, "huge integer policy")
        proc, payload = h.run("status", policy_ref="hugepolicy")
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["policy_malformed"]

    def test_malformed_policy_glob_is_policy_malformed_exit_1(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        _git(repo, "checkout", "-b", "badglob")
        base = _policy_text()
        bad = base.replace('judges = [".pact/auto-mode.toml"]', 'judges = ["docs/[]"]')
        assert bad != base
        _write(repo, ".pact/auto-mode.toml", bad)
        _commit(repo, "bad glob policy")
        for args in (
            ("policy",),
            ("status",),
            ("check", "--token", "t", "--pr", 12),
            ("gate", "--token", "t", "--pr", 12),
        ):
            proc, payload = h.run(*args, policy_ref="badglob")
            assert proc.returncode == 1, (args, proc.stdout, proc.stderr)
            assert payload["reasons"] == ["policy_malformed"], args
            assert "docs/[]" in payload["detail"], args

    def test_policy_ref_requires_test_seam_env_sentinel(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        saved = h.env.pop("PACT_AUTO_MODE_ALLOW_POLICY_REF", None)
        try:
            proc, payload = h.run("policy", policy_ref="main")
            assert proc.returncode == 2
            assert payload["error"] == "usage"
            assert "PACT_AUTO_MODE_ALLOW_POLICY_REF" in payload["detail"]
        finally:
            if saved is not None:
                h.env["PACT_AUTO_MODE_ALLOW_POLICY_REF"] = saved
        proc, payload = h.run("policy", policy_ref="main")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)

    def test_live_policy_read_keeps_slash_in_branch_ref(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        _git(repo, "branch", "release/main", main_sha)
        blob = _git_out(repo, "rev-parse", "release/main:.pact/auto-mode.toml")
        contents = {
            "sha": blob,
            "content": base64.b64encode(_policy_text().encode("utf-8")).decode("ascii"),
        }
        state = _state(
            main_sha,
            api_extra={
                f"repos/owner/repo/contents/.pact/auto-mode.toml?ref={main_sha}": contents,
                "repos/owner/repo/git/ref/heads/release/main": {
                    "object": {"sha": main_sha}
                },
            },
        )
        state["repo_view"] = {
            "nameWithOwner": "owner/repo",
            "defaultBranchRef": {"name": "release/main"},
        }
        h = Harness(tmp_path, repo, state)
        proc, payload = h.run("policy", policy_ref=False)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["source"] == "default-branch"
        assert payload["policy_sha"] == blob

    def test_live_policy_resolves_tip_before_fetching_contents_at_tip(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        main_blob = _git_out(repo, "rev-parse", "main:.pact/auto-mode.toml")
        right = {
            "sha": main_blob,
            "content": base64.b64encode(
                _policy_text(open_pr_cap=10).encode("utf-8")
            ).decode("ascii"),
        }
        wrong = {
            "sha": "f" * 40,
            "content": base64.b64encode(
                _policy_text(open_pr_cap=99).encode("utf-8")
            ).decode("ascii"),
        }
        state = _state(
            main_sha,
            api_extra={
                "repos/owner/repo/contents/.pact/auto-mode.toml?ref=main": wrong,
                f"repos/owner/repo/contents/.pact/auto-mode.toml?ref={main_sha}": right,
            },
        )
        h = Harness(tmp_path, repo, state)
        proc, payload = h.run("policy", policy_ref=False)
        assert proc.returncode == 0, proc.stderr
        assert payload["policy_sha"] == main_blob
        assert payload["policy_tip"] == main_sha
        assert payload["effective"]["open_pr_cap"] == 10
        log = h.gh_log()
        ref_idx = log.index(["api", "repos/owner/repo/git/ref/heads/main"])
        contents_idx = log.index(
            ["api", f"repos/owner/repo/contents/.pact/auto-mode.toml?ref={main_sha}"]
        )
        assert ref_idx < contents_idx
        assert not any(
            entry[:2] == ["api", "repos/owner/repo/contents/.pact/auto-mode.toml?ref=main"]
            for entry in log
        )


# ---------------------------------------------------------------------------
# Lease and state
# ---------------------------------------------------------------------------


class TestHelpJsonContract:
    def test_help_flags_emit_single_json_object(self):
        for args in (
            ("--help",),
            ("policy", "--help"),
            ("check", "--help"),
            ("select", "--help"),
        ):
            proc = subprocess.run(
                [PYTHON, str(SCRIPT), *args],
                capture_output=True,
                text=True,
                timeout=60,
            )
            assert proc.returncode == 0, (args, proc.stdout, proc.stderr)
            payload = json.loads(proc.stdout)
            assert isinstance(payload, dict) and payload.get("ok") is True, args
            assert isinstance(payload.get("help"), str) and payload["help"].strip(), args
            assert proc.stdout.strip().startswith("{"), args
            assert proc.stdout.count("\n") == 1, args
            assert proc.stderr == "", (args, proc.stderr)


class TestLeaseLifecycle:
    def test_begin_heartbeat_end_and_token_hygiene(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        token, begin = _begin(h)
        assert len(token) == 32
        assert len(begin["run_id"]) == 12
        assert begin["reclaimed"] is False
        assert begin["holder"] == "test-holder"
        assert begin["source"] == "ref:main"

        proc, payload = h.run("begin")
        assert proc.returncode == 1
        assert payload["reasons"] == ["lease_held"]
        assert payload["holder"] == "test-holder"
        assert "expires_at" in payload

        proc, payload = h.run("heartbeat", "--token", "deadbeef")
        assert proc.returncode == 1 and payload["reasons"] == ["lease_lost"]

        proc, payload = h.run("heartbeat", "--token", token)
        assert proc.returncode == 0 and payload["expires_at"].endswith("Z")

        proc, payload = h.run("end", "--token", "wrong")
        assert proc.returncode == 1 and payload["reasons"] == ["lease_lost"]

        proc, payload = h.run("end", "--token", token, "--why", "done")
        assert proc.returncode == 0 and payload == {"released": True}

        proc, payload = h.run("heartbeat", "--token", token)
        assert proc.returncode == 1 and payload["reasons"] == ["lease_lost"]

        ledger_text = (h.state_dir / "ledger.jsonl").read_text(encoding="utf-8")
        assert token not in ledger_text
        state_text = (h.state_dir / "state.json").read_text(encoding="utf-8")
        assert token not in state_text  # released lease is cleared from state.json
        events = [row["event"] for row in h.ledger_rows()]
        assert events == ["run", "run-end"]

    def test_expired_lease_is_reclaimed_by_begin(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        h.state_dir.mkdir(parents=True, exist_ok=True)
        expired = {
            "schema_version": 1,
            "lease": {
                "token": "0" * 32,
                "run_id": "0" * 12,
                "holder": "old",
                "started_at": "2026-12-26T00:00:00Z",
                "updated_at": "2026-12-26T00:00:00Z",
                "expires_at": "2026-12-26T00:00:01Z",
            },
        }
        (h.state_dir / "state.json").write_text(json.dumps(expired), encoding="utf-8")
        token, begin = _begin(h)
        assert begin["reclaimed"] is True
        assert token != "0" * 32

    def test_begin_dry_run_no_write(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        proc, payload = h.run("begin", "--dry-run")
        assert proc.returncode == 0
        assert payload["would_acquire"] is True
        assert not h.state_dir.exists()

        token, _ = _begin(h)
        proc, payload = h.run("begin", "--dry-run")
        assert proc.returncode == 1
        assert payload["reasons"] == ["lease_held"]

    def test_begin_append_failure_does_not_strand_lease(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        h.state_dir.mkdir(parents=True, exist_ok=True)
        (h.state_dir / "ledger.jsonl").mkdir()
        proc, payload = h.run("begin")
        assert proc.returncode == 3
        assert payload["error"] == "state_unwritable"
        state_path = h.state_dir / "state.json"
        if state_path.exists():
            state = json.loads(state_path.read_text(encoding="utf-8"))
            assert not state.get("lease")
        proc, payload = h.run("begin")
        assert proc.returncode == 3
        assert payload["error"] == "state_unwritable"
        assert payload.get("reasons") != ["lease_held"]
        (h.state_dir / "ledger.jsonl").rmdir()
        token, begin = _begin(h)
        assert token
        assert begin["reclaimed"] is False

    def test_unknown_token_writes_fail_lease_lost(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        proc, payload = h.run(
            "job", "--token", "bad", "--item", "issue:1", "--motion", "bugs", "--title", "T"
        )
        assert proc.returncode == 1 and payload["reasons"] == ["lease_lost"]
        proc, payload = h.run(
            "park", "--token", "bad", "--item", "issue:1", "--needs", "owner",
            "--tried", "t", "--recommendation", "r",
        )
        assert proc.returncode == 1 and payload["reasons"] == ["lease_lost"]
        assert token  # silence unused warning in strict linters


# ---------------------------------------------------------------------------
# Read-only surfaces
# ---------------------------------------------------------------------------


class TestReadOnlySurfaces:
    def test_status_and_dry_run_never_create_state_dir_or_touch_git(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        before = _git_out(repo, "status", "--porcelain")
        proc, payload = h.run("status")
        assert proc.returncode == 0, proc.stderr
        assert payload["state_dir"] == str(h.state_dir)
        assert payload["lease"]["held"] is False
        assert payload["main_health"]["state"] == "unknown"
        assert payload["recent_runs"] == []
        assert not h.state_dir.exists()

        proc, payload = h.run("dry-run")
        assert proc.returncode == 0, proc.stderr
        assert payload["action"] == "would_refuse"
        assert payload["reasons"] == ["nothing_actionable"]
        assert payload["create_ready"] is True
        assert payload["lease"] == {"would_acquire": True, "held": False}
        assert not h.state_dir.exists()
        assert _git_out(repo, "status", "--porcelain") == before

    def test_dry_run_reports_lease_held(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        _begin(h)
        proc, payload = h.run("dry-run")
        assert proc.returncode == 0
        assert payload["action"] == "would_refuse"
        assert payload["reasons"] == ["lease_held"]
        assert payload["lease"]["held"] is True

    def test_corrupt_ledger_is_exit_3(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        h.state_dir.mkdir(parents=True, exist_ok=True)
        (h.state_dir / "ledger.jsonl").write_text("{not json}\n", encoding="utf-8")
        proc, payload = h.run("status")
        assert proc.returncode == 3
        assert payload["error"] == "ledger_corrupt"
        proc, payload = h.run("select")
        assert proc.returncode == 3
        assert payload["error"] == "ledger_corrupt"

    def test_gh_failures_fail_closed(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha, fail_substrings=["git/ref/heads/main"]))
        proc, payload = h.run("status")
        assert proc.returncode == 3
        assert payload["error"] == "gh_unreadable"

        state = _state(main_sha)
        state["api"][f"repos/owner/repo/commits/{main_sha}/check-runs?per_page=100&page=1"] = {
            "__status__": 500
        }
        h.set_state(state)
        proc, payload = h.run("select")
        assert proc.returncode == 3
        assert payload["error"] == "main_health_unreadable"

    def test_alerts_security_source_failure_is_named(self, tmp_path):
        repo, main_sha = _setup_repo(
            tmp_path,
            _policy_text(extra='security_source = "alerts"\n'),
        )
        h = Harness(tmp_path, repo, _state(main_sha))
        proc, payload = h.run("select")
        assert proc.returncode == 3
        assert payload["error"] == "security_source_unreadable"
        assert "dependabot" in payload["detail"]


# ---------------------------------------------------------------------------
# Selection, job, park, answer
# ---------------------------------------------------------------------------


class TestSelectionFlows:
    def test_job_resume_park_answer_cycle(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path, _policy_text(motions='["bugs"]'))
        issue = {"number": 1, "title": "Bug one", "labels": [{"name": "bug"}]}
        h = Harness(tmp_path, repo, _state(main_sha, issue_list=[issue]))
        token, _ = _begin(h)

        proc, payload = h.run("select")
        assert proc.returncode == 0, proc.stderr
        assert payload["action"] == "start"
        assert payload["item"]["item_key"] == "issue:1"
        assert payload["item"]["motion"] == "bugs"
        assert payload["item"]["issue_number"] == 1

        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:1", "--motion", "bugs",
            "--title", "Bug one", "--opens-pr", "--stage", "planned",
            "--branch", "auto-mode/bugs-1", "--worktree", "/tmp/wt",
        )
        assert proc.returncode == 0, proc.stderr
        job_id = payload["job_id"]
        assert payload["stage"] == "planned" and payload["opens_pr"] is True

        proc, payload = h.run("select")
        assert payload["action"] == "resume"
        assert payload["job"]["job_id"] == job_id
        assert payload["job"]["branch"] == "auto-mode/bugs-1"
        assert payload["in_flight"][0]["item_key"] == "issue:1"

        proc, payload = h.run(
            "park", "--token", token, "--item", "issue:1", "--needs", "owner",
            "--tried", "plan", "--recommendation", "decide", "--reason", "blocked",
        )
        assert proc.returncode == 0 and payload["parked"] is True
        proc, payload = h.run("job-end", "--token", token, "--job", job_id, "--outcome", "parked")
        assert proc.returncode == 0 and payload["outcome"] == "parked"

        proc, payload = h.run("select")
        assert payload["action"] == "none"
        assert payload["reason"] == "parked_skip"
        assert payload["skipped"][0]["item_key"] == "issue:1"

        proc, payload = h.run("answer", "--item", "issue:1", "--text", "proceed")
        assert proc.returncode == 0 and payload["answered"] is True
        proc, payload = h.run("select")
        assert payload["action"] == "start"
        assert payload["item"]["item_key"] == "issue:1"
        assert payload["item"]["owner_answer"]["text"] == "proceed"
        assert payload["item"]["owner_answer"]["at"]

        proc, payload = h.run("answer", "--item", "issue:404", "--text", "x")
        assert proc.returncode == 2
        assert payload["error"] == "usage" and "unknown item" in payload["detail"]

    def test_policy_edit_job_wedge_recovers_via_park_and_job_end(
        self, tmp_path
    ):
        repo, main_sha = _setup_repo(
            tmp_path, _policy_text(motions='["bugs", "backlog"]')
        )
        bug = {"number": 1, "title": "Bug one", "labels": [{"name": "bug"}]}
        backlog = {"number": 2, "title": "Backlog item", "labels": []}
        h = Harness(
            tmp_path, repo, _state(main_sha, issue_list=[bug, backlog])
        )
        token, _ = _begin(h)
        proc, payload = h.run("select")
        assert proc.returncode == 0, proc.stderr
        assert payload["action"] == "start"
        assert payload["item"]["item_key"] == "issue:1"
        assert payload["item"]["motion"] == "bugs"
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:1", "--motion", "bugs",
            "--title", "Bug one", "--opens-pr", "--stage", "planned",
            "--branch", "auto-mode/bugs-1", "--worktree", "/tmp/wt",
        )
        assert proc.returncode == 0, proc.stderr
        job_id = payload["job_id"]

        _write(
            repo,
            ".pact/auto-mode.toml",
            _policy_text(motions='["backlog"]'),
        )
        new_main_sha = _commit(repo, "disable bugs motion")
        h.set_state(_state(new_main_sha, issue_list=[bug, backlog]))

        proc, payload = h.run("select")
        assert proc.returncode == 0, proc.stderr
        assert payload["action"] == "resume"
        assert payload["job"]["job_id"] == job_id
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:1", "--stage", "implemented"
        )
        assert proc.returncode == 1
        assert payload["reasons"] == ["motion_disabled"]

        proc, payload = h.run(
            "park", "--token", token, "--item", "issue:1", "--needs", "owner",
            "--tried", "plan", "--recommendation", "stop",
            "--reason", "motion_disabled",
        )
        assert proc.returncode == 0, proc.stderr
        proc, payload = h.run(
            "job-end", "--token", token, "--job", job_id, "--outcome", "parked"
        )
        assert proc.returncode == 0, proc.stderr

        proc, payload = h.run("select")
        assert proc.returncode == 0, proc.stderr
        assert payload["action"] == "start"
        assert payload["item"]["item_key"] == "issue:2"
        assert payload["item"]["motion"] == "backlog"

    def test_ae3_disabled_motion_and_job_refusals(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path, _policy_text(motions='["bugs"]'))
        h = Harness(tmp_path, repo, _state(main_sha))
        proc, payload = h.run("select", "--proposal", "an idea")
        assert proc.returncode == 0
        assert payload["action"] == "none" and payload["create_ready"] is False

        token, _ = _begin(h)
        proc, payload = h.run(
            "job", "--token", token, "--item", "create:abc", "--motion", "create", "--title", "Idea"
        )
        assert proc.returncode == 1
        assert payload["reasons"] == ["motion_disabled"]

        proc, payload = h.run("job", "--token", token, "--item", "issue:1", "--motion", "bugs")
        assert proc.returncode == 2 and payload["error"] == "usage"

        proc, payload = h.run(
            "job-end", "--token", token, "--job", "missing", "--outcome", "parked"
        )
        assert proc.returncode == 2 and payload["error"] == "usage"

        proc, payload = h.run(
            "park", "--token", token, "--item", "issue:1", "--needs", "nonsense",
            "--tried", "t", "--recommendation", "r",
        )
        assert proc.returncode == 2 and payload["error"] == "usage"

        proc, payload = h.run("select", "--token", token)
        assert proc.returncode == 2 and payload["error"] == "usage"

    def test_park_accepts_access_needs(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        proc, payload = h.run(
            "park", "--token", token, "--item", "issue:1", "--needs", "access",
            "--tried", "fetch", "--recommendation", "grant access",
            "--reason", "fetch failed",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["parked"] is True
        assert payload["needs"] == "access"

    def test_ae4_main_red_before_bugs(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        bug = {"number": 3, "title": "Bug", "labels": [{"name": "bug"}]}
        state = _state(
            main_sha,
            issue_list=[bug],
            api_extra={
                f"repos/owner/repo/commits/{main_sha}/check-runs?per_page=100&page=1": {
                    "total_count": 1,
                    "check_runs": [
                        {
                            "name": "ci",
                            "status": "completed",
                            "conclusion": "failure",
                            "completed_at": "2026-12-26T00:00:00Z",
                            "id": 1,
                        }
                    ],
                }
            },
        )
        h = Harness(tmp_path, repo, state)
        proc, payload = h.run("select")
        assert proc.returncode == 0, proc.stderr
        assert payload["main_health"]["state"] == "red"
        assert payload["item"]["motion"] == "main-red"
        assert payload["item"]["item_key"] == f"main-red:{main_sha}"

    def test_cap_counts_owned_prs_and_refuses_job(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path, _policy_text(open_pr_cap=1))
        pr = {
            "number": 5,
            "title": "Owned PR",
            "author": {"login": "michael-wojcik"},
            "labels": [],
            "headRefOid": "a" * 40,
            "baseRefOid": main_sha,
            "headRefName": "auto-mode/x",
            "baseRefName": "main",
        }
        h = Harness(tmp_path, repo, _state(main_sha, pr_list=[pr]))
        token, _ = _begin(h)
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:1", "--motion", "bugs",
            "--title", "T", "--pr", 5, "--stage", "reviewed",
            "--head", "a" * 40, "--base", main_sha,
            "--review-doc", str(review_doc),
        )
        assert proc.returncode == 0, proc.stderr
        _append_gate_allow(h, 5, "a" * 40, main_sha)
        proc, payload = h.run("job-end", "--token", token, "--job", payload["job_id"], "--outcome", "merge-ready")
        assert proc.returncode == 0
        proc, payload = h.run("select")
        assert proc.returncode == 0
        assert payload["action"] == "none"
        assert payload["reason"] == "cap_reached"
        assert payload["cap"]["open_auto_owned"] == 1
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:2", "--motion", "bugs",
            "--title", "T2", "--opens-pr",
        )
        assert proc.returncode == 1
        assert payload["reasons"] == ["cap_reached"]

    def _pr_entry(self, number, head_sha, base_sha):
        return {
            "number": number,
            "title": f"PR {number}",
            "author": {"login": "michael-wojcik"},
            "labels": [],
            "headRefOid": head_sha,
            "baseRefOid": base_sha,
            "headRefName": f"auto-mode/{number}",
            "baseRefName": "main",
        }

    def _seed_ledger(self, h, rows):
        h.state_dir.mkdir(parents=True, exist_ok=True)
        (h.state_dir / "ledger.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
        )

    def test_resumed_job_update_allowed_when_cap_already_reached(self, tmp_path):
        policy = _policy_text(open_pr_cap=1, motions='["bugs"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        pr = self._pr_entry(5, "a" * 40, main_sha)
        h = Harness(tmp_path, repo, _state(main_sha, pr_list=[pr]))
        at = "2026-12-26T00:00:00Z"
        self._seed_ledger(
            h,
            [
                {"v": 1, "event": "job", "at": at, "job_id": "j1", "item_key": "issue:1",
                 "motion": "bugs", "title": "T", "opens_pr": True, "stage": "reviewed", "pr": 5},
                {"v": 1, "event": "job-end", "at": at, "job_id": "j1", "outcome": "merge-ready"},
                {"v": 1, "event": "job", "at": at, "job_id": "j2", "item_key": "issue:2",
                 "motion": "bugs", "title": "T2", "opens_pr": True, "stage": "planned", "pr": None},
            ],
        )
        token, _ = _begin(h)
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:2", "--stage", "implemented"
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["job_id"] == "j2"
        assert payload["stage"] == "implemented"

    def test_new_job_with_pr_counts_toward_cap(self, tmp_path):
        policy = _policy_text(open_pr_cap=1, motions='["bugs"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        pr5 = self._pr_entry(5, "a" * 40, main_sha)
        pr7 = self._pr_entry(7, "b" * 40, main_sha)
        h = Harness(tmp_path, repo, _state(main_sha, pr_list=[pr5, pr7]))
        at = "2026-12-26T00:00:00Z"
        self._seed_ledger(
            h,
            [
                {"v": 1, "event": "job", "at": at, "job_id": "j1", "item_key": "pr:5",
                 "motion": "backlog", "title": "T", "opens_pr": True, "stage": "reviewed", "pr": 5},
                {"v": 1, "event": "job-end", "at": at, "job_id": "j1", "outcome": "merge-ready"},
            ],
        )
        token, _ = _begin(h)
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:9", "--motion", "bugs",
            "--title", "T", "--pr", 7,
        )
        assert proc.returncode == 1
        assert payload["reasons"] == ["cap_reached"]

    def test_untrusted_pr_not_fetched_or_selected(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path, _policy_text(motions='["backlog"]'))
        untrusted = {
            "number": 9,
            "title": "from stranger",
            "author": {"login": "stranger"},
            "labels": [],
            "headRefOid": "a" * 40,
            "baseRefOid": main_sha,
            "headRefName": "x",
            "baseRefName": "main",
        }
        h = Harness(tmp_path, repo, _state(main_sha, pr_list=[untrusted]))
        proc, payload = h.run("select")
        assert proc.returncode == 0, proc.stderr
        assert payload["action"] == "none"
        assert payload["item"] is None
        # the untrusted head was never requested and never materialized
        assert not any("/pulls/9/files" in " ".join(entry) for entry in h.gh_log())
        assert _git(repo, "cat-file", "-e", "a" * 40, check=False).returncode != 0

    def test_create_and_climb_flows(self, tmp_path):
        policy = _policy_text(
            motions='["climb", "create"]',
            extra='[[climb_targets]]\nid = "perf"\ntitle = "Speed up"\n',
        )
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        proc, payload = h.run("select")
        assert payload["action"] == "start"
        assert payload["item"]["item_key"] == "climb:perf"
        token, _ = _begin(h)
        proc, payload = h.run(
            "job", "--token", token, "--item", "climb:perf", "--motion", "climb",
            "--title", "Speed up", "--opens-pr",
        )
        assert proc.returncode == 0
        job_id = payload["job_id"]
        h.run("job-end", "--token", token, "--job", job_id, "--outcome", "abandoned")
        proc, payload = h.run("select")
        assert payload["action"] == "none"
        assert payload["create_ready"] is True
        assert payload["reason"] == "nothing_actionable"

        proc, payload = h.run("select", "--proposal", "  Add   a  widget ")
        assert payload["action"] == "start"
        assert payload["item"]["motion"] == "create"
        assert payload["item"]["title"] == "Add a widget"
        create_key = payload["item"]["item_key"]
        assert create_key.startswith("create:")
        proc, payload = h.run(
            "job", "--token", token, "--item", create_key, "--motion", "create",
            "--title", "Add a widget", "--opens-pr",
        )
        assert proc.returncode == 0
        h.run("job-end", "--token", token, "--job", payload["job_id"], "--outcome", "abandoned")
        proc, payload = h.run("select", "--proposal", "Add a widget")
        assert payload["action"] == "none"
        assert payload["reason"] == "nothing_actionable"
        assert payload["create_ready"] is True

    def test_untracked_status_reports_parked_and_digest(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:2", "--motion", "bugs",
            "--title", "T", "--opens-pr",
        )
        job_id = payload["job_id"]
        h.run(
            "park", "--token", token, "--item", "issue:2", "--needs", "owner",
            "--tried", "tried", "--recommendation", "do this", "--reason", "needs a person",
        )
        h.run("job-end", "--token", token, "--job", job_id, "--outcome", "parked")
        proc, payload = h.run("status")
        assert proc.returncode == 0
        assert payload["parked"] == [
            {
                "item_key": "issue:2",
                "needs": "owner",
                "reason": "needs a person",
                "tried": "tried",
                "recommendation": "do this",
            }
        ]
        proc, payload = h.run("digest")
        assert proc.returncode == 0
        assert payload["parked_for_other"][0]["item_key"] == "issue:2"
        assert payload["parked_for_other"][0]["tried"] == "tried"
        assert "issue:2" in payload["text"]
        assert "Parked for another need" in payload["text"]
        assert "tried: tried" in payload["text"]

    def test_parked_answered_pr_pre_gate_reselects(self, tmp_path):
        policy = _policy_text(motions='["backlog"]')
        repo, base_sha, head_sha = _feat_repo(
            tmp_path,
            files={"src/a.txt": "hello\n", "src/secret.key": "data\n"},
            policy_text=policy,
        )
        state = _pr_state(base_sha, head_sha)
        state["pr_list"] = [_open_pr_entry(12, head_sha, base_sha)]
        state["api"]["repos/owner/repo/pulls/12/files?per_page=100&page=1"] = [
            {"filename": "src/a.txt"},
            {"filename": "src/secret.key"},
        ]
        h = Harness(tmp_path, repo, state)
        token, _ = _begin(h)
        proc, created = h.run(
            "job", "--token", token, "--item", "pr:12", "--motion", "backlog",
            "--title", "PR 12", "--pr", 12, "--stage", "implemented",
            "--base", base_sha,
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        job_id = created["job_id"]
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert "boundary:secrets" in payload["reasons"]
        assert not any(row["event"] == "gate" for row in h.ledger_rows())
        proc, payload = h.run(
            "park", "--token", token, "--item", "pr:12", "--needs", "boundary",
            "--tried", "checked", "--recommendation", "retry",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run(
            "job-end", "--token", token, "--job", job_id, "--outcome", "parked"
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run("select")
        assert proc.returncode == 0, proc.stderr
        assert payload["action"] == "none"
        proc, payload = h.run("answer", "--item", "pr:12", "--text", "retry now")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run("select")
        assert proc.returncode == 0, proc.stderr
        assert payload["action"] == "start"
        assert payload["item"]["item_key"] == "pr:12"
        assert payload["item"]["motion"] == "backlog"
        assert payload["item"]["owner_answer"]["text"] == "retry now"

    def _park_answered_dependency_pr(self, tmp_path, policy):
        repo, base_sha, head_sha = _feat_repo(
            tmp_path,
            files={"requirements.txt": "requests==2.31.0\n"},
            policy_text=policy,
        )
        state = _pr_state(base_sha, head_sha)
        state["pr_list"] = [_open_pr_entry(12, head_sha, base_sha)]
        state["api"]["repos/owner/repo/pulls/12/files?per_page=100&page=1"] = [
            {"filename": "requirements.txt"}
        ]
        h = Harness(tmp_path, repo, state)
        token, _ = _begin(h)
        proc, created = h.run(
            "job", "--token", token, "--item", "pr:12", "--motion", "stack",
            "--title", "PR 12", "--pr", 12, "--stage", "planned",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run(
            "park", "--token", token, "--item", "pr:12", "--needs", "owner",
            "--tried", "checked", "--recommendation", "retry",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run(
            "job-end", "--token", token, "--job", created["job_id"],
            "--outcome", "parked",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run("answer", "--item", "pr:12", "--text", "retry now")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert not any(
            "/pulls/12/files" in " ".join(entry) for entry in h.gh_log()
        )
        return h

    def test_parked_answered_dependency_pr_stack_policy_fetches_files(self, tmp_path):
        h = self._park_answered_dependency_pr(
            tmp_path, _policy_text(motions='["stack"]')
        )
        proc, payload = h.run("select")
        assert proc.returncode == 0, proc.stderr
        assert payload["action"] == "start"
        assert payload["item"]["item_key"] == "pr:12"
        assert payload["item"]["motion"] == "stack"
        file_calls = [
            entry
            for entry in h.gh_log()
            if any("/pulls/12/files" in token for token in entry)
        ]
        assert len(file_calls) == 1

    def test_parked_answered_dependency_pr_default_policy_picks_stack(self, tmp_path):
        h = self._park_answered_dependency_pr(tmp_path, _policy_text())
        proc, payload = h.run("select")
        assert proc.returncode == 0, proc.stderr
        assert payload["action"] == "start"
        assert payload["item"]["item_key"] == "pr:12"
        assert payload["item"]["motion"] == "stack"

    def test_parked_issue_suppresses_stale_pr_and_answer_returns_pr_number(
        self, tmp_path
    ):
        policy = _policy_text(motions='["bugs", "backlog"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        head = "a" * 40
        issue = {"number": 1, "title": "Bug", "labels": [{"name": "bug"}]}
        pr = {
            "number": 12,
            "title": "Feature",
            "author": {"login": "michael-wojcik"},
            "labels": [],
            "headRefOid": head,
            "baseRefOid": main_sha,
            "headRefName": "feat",
            "baseRefName": "main",
        }
        api = {
            "repos/owner/repo/pulls/12/files?per_page=100&page=1": [
                {"filename": "src/a.py"}
            ]
        }
        h = Harness(
            tmp_path,
            repo,
            _state(main_sha, issue_list=[issue], pr_list=[pr], api_extra=api),
        )
        at = "2026-12-26T00:00:00Z"
        rows = [
            {
                "v": 1,
                "event": "job",
                "at": at,
                "job_id": "j1",
                "run_id": "r1",
                "item_key": "issue:1",
                "motion": "bugs",
                "title": "Bug",
                "opens_pr": True,
                "stage": "reviewed",
                "branch": None,
                "worktree": None,
                "plan_path": None,
                "pr": 12,
                "head_sha": head,
                "base_sha": "b" * 40,
                "review_doc": None,
            },
            {"v": 1, "event": "job-end", "at": at, "job_id": "j1", "outcome": "parked"},
            {
                "v": 1,
                "event": "gate",
                "at": at,
                "pr": 12,
                "head_sha": head,
                "base_sha": main_sha,
                "policy_sha": "p" * 40,
                "decision": "deny",
                "reasons": ["gate_denied"],
            },
            {
                "v": 1,
                "event": "park",
                "at": at,
                "item_key": "issue:1",
                "needs": "owner",
                "tried": "t",
                "recommendation": "r",
            },
        ]
        h.state_dir.mkdir(parents=True, exist_ok=True)
        (h.state_dir / "ledger.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
        )
        proc, payload = h.run("select")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["action"] == "none"
        assert payload["reason"] == "parked_skip"
        assert any(
            entry["item_key"] == "pr:12" and entry["reason"] == "parked_skip"
            for entry in payload["skipped"]
        )
        proc, _ = h.run("answer", "--item", "issue:1", "--text", "retry")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run("select")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["action"] == "start"
        assert payload["item"]["item_key"] == "issue:1"
        assert payload["item"]["pr_number"] == 12
        assert payload["item"]["head_sha"] == head


# ---------------------------------------------------------------------------
# Check, review and gate
# ---------------------------------------------------------------------------


def _feat_repo(tmp_path, files=None, policy_text=None):
    repo, base_sha = _setup_repo(tmp_path, policy_text)
    _git(repo, "checkout", "-b", "feat")
    for rel, content in (files or {"src/a.txt": "hello\n"}).items():
        _write(repo, rel, content)
    head_sha = _commit(repo, "feature change")
    return repo, base_sha, head_sha


def _pr_state(base_sha, head_sha, pr_number="12", author="michael-wojcik", **overrides):
    state = _state(base_sha)
    state["pr_view"] = {
        pr_number: {
            "headRefOid": head_sha,
            "baseRefOid": base_sha,
            "baseRefName": "main",
            "author": {"login": author},
            "state": "OPEN",
        }
    }
    state.update(overrides)
    return state


def _open_pr_entry(number, head_sha, base_sha, title="Feature PR", author="michael-wojcik"):
    return {
        "number": number,
        "title": title,
        "author": {"login": author},
        "labels": [],
        "headRefOid": head_sha,
        "baseRefOid": base_sha,
        "headRefName": "feat",
        "baseRefName": "main",
    }


class TestMergeReadyIssueSettlement:
    def test_issue_merge_ready_pr_open_merged_closed_and_unknown(self, tmp_path):
        policy = _policy_text(motions='["bugs"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        issue = {"number": 5, "title": "Bug", "labels": [{"name": "bug"}]}
        open_pr = {
            "number": 9,
            "title": "PR 9",
            "author": {"login": "michael-wojcik"},
            "labels": [],
            "headRefOid": "a" * 40,
            "baseRefOid": main_sha,
            "headRefName": "auto-mode/9",
            "baseRefName": "main",
        }
        at = "2026-12-26T00:00:00Z"
        rows = [
            {
                "v": 1,
                "event": "job",
                "at": at,
                "job_id": "j1",
                "run_id": "r1",
                "item_key": "issue:5",
                "motion": "bugs",
                "title": "Bug",
                "opens_pr": True,
                "stage": "reviewed",
                "branch": None,
                "worktree": None,
                "plan_path": None,
                "pr": 9,
                "head_sha": "a" * 40,
                "base_sha": "b" * 40,
                "review_doc": None,
            },
            {"v": 1, "event": "job-end", "at": at, "job_id": "j1", "outcome": "merge-ready"},
        ]
        h = Harness(
            tmp_path,
            repo,
            _state(
                main_sha,
                issue_list=[issue],
                pr_list=[open_pr],
                pr_view={"9": {"state": "OPEN"}},
            ),
        )
        h.state_dir.mkdir(parents=True, exist_ok=True)
        (h.state_dir / "ledger.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
        )
        proc, payload = h.run("select")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["action"] == "none"

        h.set_state(
            _state(
                main_sha,
                issue_list=[issue],
                pr_list=[],
                pr_view={"9": {"state": "MERGED"}},
            )
        )
        proc, payload = h.run("select")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["action"] == "none"

        h.set_state(
            _state(
                main_sha,
                issue_list=[issue],
                pr_list=[],
                pr_view={"9": {"state": "CLOSED"}},
            )
        )
        proc, payload = h.run("select")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["action"] == "start"
        assert payload["item"]["item_key"] == "issue:5"

        h.set_state(_state(main_sha, issue_list=[issue], pr_list=[], pr_view={}))
        proc, payload = h.run("select")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["action"] == "start"
        assert payload["item"]["item_key"] == "issue:5"

    def test_reended_job_latest_outcome_clears_merge_ready(self, tmp_path):
        policy = _policy_text(motions='["bugs"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        policy_sha = _git_out(
            repo, "rev-parse", "main:.pact/auto-mode.toml"
        )
        issue = {"number": 5, "title": "Bug", "labels": [{"name": "bug"}]}
        open_pr = {
            "number": 9,
            "title": "PR 9",
            "author": {"login": "michael-wojcik"},
            "labels": [],
            "headRefOid": "a" * 40,
            "baseRefOid": main_sha,
            "headRefName": "auto-mode/9",
            "baseRefName": "main",
        }
        at = "2026-12-26T00:00:00Z"
        rows = [
            {
                "v": 1,
                "event": "job",
                "at": at,
                "job_id": "j1",
                "run_id": "r1",
                "item_key": "issue:5",
                "motion": "bugs",
                "title": "Bug",
                "opens_pr": True,
                "stage": "reviewed",
                "branch": None,
                "worktree": None,
                "plan_path": None,
                "pr": 9,
                "head_sha": "a" * 40,
                "base_sha": "b" * 40,
                "review_doc": None,
            },
            {
                "v": 1,
                "event": "gate",
                "at": at,
                "pr": 9,
                "head_sha": "a" * 40,
                "base_sha": "b" * 40,
                "policy_sha": policy_sha,
                "decision": "allow",
                "reasons": [],
            },
        ]
        h = Harness(
            tmp_path,
            repo,
            _state(
                main_sha,
                issue_list=[issue],
                pr_list=[open_pr],
                pr_view={"9": {"state": "OPEN"}},
            ),
        )
        h.state_dir.mkdir(parents=True, exist_ok=True)
        (h.state_dir / "ledger.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
        )
        token, _ = _begin(h)
        proc, payload = h.run(
            "job-end", "--token", token, "--job", "j1", "--outcome", "merge-ready"
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run(
            "job-end", "--token", token, "--job", "j1", "--outcome", "parked"
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run("select")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["action"] == "start"
        assert payload["item"]["item_key"] == "issue:5"


class TestCheckReviewGate:
    def test_ae1_allow_then_moved_head_and_moved_base(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)

        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["subject"] == "pr:12"
        assert payload["head_sha"] == head_sha
        assert payload["base_sha"] == base_sha
        assert payload["checks"] == [
            {
                "name": "ok",
                "result": "pass",
                "exit_code": 0,
                "output_digest": payload["checks"][0]["output_digest"],
            }
        ]
        assert payload["reasons"] == []

        review_doc = tmp_path / "review.md"
        review_doc.write_text("# Review\nReady to merge.\n", encoding="utf-8")
        proc, payload = h.run(
            "review", "--token", token, "--pr", 12, "--head", head_sha,
            "--base", base_sha,
            "--verdict", "merge-ready", "--review-doc", str(review_doc),
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["receipt"]["head_sha"] == head_sha
        assert payload["receipt"]["base_sha"] == base_sha

        proc, payload = h.run("gate", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["decision"] == "allow"
        assert payload["reasons"] == []
        assert payload["merge_ready"] is True

        # AE1 part 1: moved head
        _write(repo, "src/a.txt", "hello again\n")
        new_head = _commit(repo, "advance head")
        h.set_state(_pr_state(base_sha, new_head))
        proc, payload = h.run("gate", "--token", token, "--pr", 12)
        assert proc.returncode == 1
        assert payload["decision"] == "deny"
        assert "moved_head" in payload["reasons"]
        assert "moved_base" not in payload["reasons"]
        assert payload["head_sha"] == new_head

        # AE1 part 2: base advances with merge-base unchanged. Re-record receipts
        # at the new head first so only the base move is in play.
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run(
            "review", "--token", token, "--pr", 12, "--head", new_head,
            "--base", base_sha,
            "--verdict", "merge-ready", "--review-doc", str(review_doc),
        )
        assert proc.returncode == 0
        old_merge_base = _git_out(repo, "merge-base", base_sha, new_head)
        _git(repo, "checkout", "main")
        _write(repo, "docs/base.txt", "base advance\n")
        new_base = _commit(repo, "advance main")
        _git(repo, "checkout", "feat")
        assert _git_out(repo, "merge-base", new_base, new_head) == old_merge_base
        h.set_state(_pr_state(new_base, new_head))
        proc, payload = h.run("gate", "--token", token, "--pr", 12)
        assert proc.returncode == 1
        assert payload["decision"] == "deny"
        assert payload["reasons"] == ["moved_base"]
        assert payload["base_sha"] == new_base

    def test_job_recorded_reviewed_base_enforced_by_check_review_gate(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        proc, payload = h.run(
            "job",
            "--token",
            token,
            "--item",
            "issue:1",
            "--motion",
            "bugs",
            "--title",
            "T",
            "--pr",
            12,
            "--stage",
            "reviewed",
            "--head",
            head_sha,
            "--base",
            base_sha,
            "--review-doc",
            str(review_doc),
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run(
            "review",
            "--token",
            token,
            "--pr",
            12,
            "--head",
            head_sha,
            "--base",
            base_sha,
            "--verdict",
            "merge-ready",
            "--review-doc",
            str(review_doc),
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run("gate", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["decision"] == "allow"

        _git(repo, "checkout", "main")
        _write(repo, "docs/base-advance.txt", "advance\n")
        new_base = _commit(repo, "advance main")
        _git(repo, "checkout", "feat")
        h.set_state(_pr_state(new_base, head_sha))

        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["moved_base"]
        proc, payload = h.run(
            "review",
            "--token",
            token,
            "--pr",
            12,
            "--head",
            head_sha,
            "--base",
            new_base,
            "--verdict",
            "merge-ready",
            "--review-doc",
            str(review_doc),
        )
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["moved_base"]
        proc, payload = h.run("gate", "--token", token, "--pr", 12)
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["moved_base"]

        proc, payload = h.run(
            "job",
            "--token",
            token,
            "--item",
            "issue:1",
            "--pr",
            12,
            "--stage",
            "reviewed",
            "--head",
            head_sha,
            "--base",
            new_base,
            "--review-doc",
            str(review_doc),
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run(
            "review",
            "--token",
            token,
            "--pr",
            12,
            "--head",
            head_sha,
            "--base",
            new_base,
            "--verdict",
            "merge-ready",
            "--review-doc",
            str(review_doc),
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run("gate", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["decision"] == "allow"

    def test_diff_facts_ignore_ambient_git_config_and_external_diff(self, tmp_path):
        noprefix_root = tmp_path / "noprefix"
        repo, base_sha, head_sha = _feat_repo(noprefix_root)
        _git(repo, "config", "diff.noprefix", "true")
        state = _pr_state(base_sha, head_sha)
        state["pr_list"] = [_open_pr_entry(12, head_sha, base_sha)]
        h = Harness(noprefix_root, repo, state)
        token, _ = _begin(h)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["checks"][0]["result"] == "pass"
        assert payload["reasons"] == []

        ext_root = tmp_path / "external"
        repo2, base2, head2 = _feat_repo(
            ext_root, files={"src/a.txt": 'api_key = "abcdefgh1234"\n'}
        )
        state2 = _pr_state(base2, head2)
        state2["pr_list"] = [_open_pr_entry(12, head2, base2)]
        h2 = Harness(ext_root, repo2, state2)
        h2.env["GIT_EXTERNAL_DIFF"] = "/bin/true"
        token2, _ = _begin(h2)
        proc, payload = h2.run("check", "--token", token2, "--pr", 12)
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["boundary:secrets"]

    def test_ae2_boundary_denies_with_passing_receipts(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path, files={"CHANGELOG.md": "# v9\n"})
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        # check refuses a boundary-crossing diff before running any policy check
        # and writes no receipt.
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 1
        assert payload["reasons"] == ["boundary:releases"]
        assert not any(row["event"] == "receipt" for row in h.ledger_rows())
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        proc, payload = h.run(
            "review", "--token", token, "--pr", 12, "--head", head_sha,
            "--base", base_sha,
            "--verdict", "merge-ready", "--review-doc", str(review_doc),
        )
        assert proc.returncode == 0
        proc, payload = h.run("gate", "--token", token, "--pr", 12)
        assert proc.returncode == 1
        assert payload["decision"] == "deny"
        assert "boundary:releases" in payload["reasons"]
        assert payload["merge_ready"] is False
        # a denied gate is not merge-ready in status/digest
        proc, status = h.run("status")
        assert status["merge_ready"] == []
        assert status["stale_merge_ready"] == []
        proc, digest = h.run("digest")
        assert digest["merge_ready"] == []
        assert digest["stale_merge_ready"] == []

    def test_check_refuses_boundary_diff_before_running_checks(self, tmp_path):
        marker = tmp_path / "check_ran"
        policy = _policy_text(
            checks=f'[[checks]]\nname = "marker"\nrun = "touch {marker}"\n'
        )
        repo, base_sha, head_sha = _feat_repo(
            tmp_path, files={"pytest.ini": "[pytest]\n"}, policy_text=policy
        )
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 1
        assert payload["reasons"] == ["boundary:ci_scripts_instructions"]
        assert not marker.exists()
        assert not any(row["event"] == "receipt" for row in h.ledger_rows())

    def test_gate_allow_then_head_move_reports_stale_not_merge_ready(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        state = _pr_state(base_sha, head_sha)
        state["pr_list"] = [_open_pr_entry(12, head_sha, base_sha)]
        h = Harness(tmp_path, repo, state)
        token, _ = _begin(h)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        proc, payload = h.run(
            "review", "--token", token, "--pr", 12, "--head", head_sha,
            "--base", base_sha,
            "--verdict", "merge-ready", "--review-doc", str(review_doc),
        )
        assert proc.returncode == 0
        proc, payload = h.run("gate", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["decision"] == "allow"

        proc, status = h.run("status")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert len(status["merge_ready"]) == 1
        assert status["merge_ready"][0]["pr"] == 12
        assert status["merge_ready"][0]["head_sha"] == head_sha
        assert status["merge_ready"][0]["base_sha"] == base_sha
        assert status["merge_ready"][0]["policy_sha"] == status["policy"]["policy_sha"]
        assert status["stale_merge_ready"] == []
        proc, digest = h.run("digest")
        assert digest["merge_ready"][0]["head_sha"] == head_sha
        assert digest["stale_merge_ready"] == []

        _write(repo, "src/a.txt", "moved head\n")
        new_head = _commit(repo, "move head")
        moved_state = _pr_state(base_sha, new_head)
        moved_state["pr_list"] = [_open_pr_entry(12, new_head, base_sha)]
        moved_state["api"]["repos/owner/repo/pulls/12/files?per_page=100&page=1"] = [
            {"filename": "src/a.txt"}
        ]
        h.set_state(moved_state)
        proc, status = h.run("status")
        assert proc.returncode == 0
        assert status["merge_ready"] == []
        assert len(status["stale_merge_ready"]) == 1
        stale = status["stale_merge_ready"][0]
        assert stale["pr"] == 12
        assert stale["reasons"] == ["moved_head"]
        assert stale["gated_head_sha"] == head_sha
        assert stale["live_head_sha"] == new_head
        proc, digest = h.run("digest")
        assert digest["merge_ready"] == []
        assert digest["stale_merge_ready"][0]["reasons"] == ["moved_head"]
        assert "STALE PR #12" in digest["text"]
        assert "re-gate needed" in digest["text"]
        assert head_sha in digest["text"]

    def test_non_ascii_manifest_path_detected_by_check_and_gate(self, tmp_path):
        repo, base_sha = _setup_repo(
            tmp_path, files={"päckage/pyproject.toml": 'widget = "1.9.0"\n'}
        )
        _git(repo, "checkout", "-b", "feat")
        _write(repo, "päckage/pyproject.toml", 'widget = "2.0.0"\n')
        head_sha = _commit(repo, "major bump in non-ascii dir")
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 1
        assert payload["reasons"] == ["boundary:major_updates"]
        assert not any(row["event"] == "receipt" for row in h.ledger_rows())
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        proc, payload = h.run(
            "review", "--token", token, "--pr", 12, "--head", head_sha,
            "--base", base_sha,
            "--verdict", "merge-ready", "--review-doc", str(review_doc),
        )
        assert proc.returncode == 0
        proc, payload = h.run("gate", "--token", token, "--pr", 12)
        assert proc.returncode == 1
        assert payload["reasons"] == ["boundary:major_updates"]

    def test_non_ascii_test_path_deletion_classifies_fewer_tests(self, tmp_path):
        repo, base_sha = _setup_repo(
            tmp_path,
            files={"pact-plugin/tests/tést_x.py": "def test_a():\n    assert True\n"},
        )
        _git(repo, "checkout", "-b", "feat")
        _git(repo, "rm", "-q", "pact-plugin/tests/tést_x.py")
        head_sha = _commit(repo, "drop non-ascii test")
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 1
        assert "boundary:fewer_tests" in payload["reasons"]
        assert "boundary:ci_scripts_instructions" in payload["reasons"]
        assert "boundary:unclassified" not in payload["reasons"]

    def test_check_failed_receipt_denies_gate(self, tmp_path):
        policy = _policy_text(checks='[[checks]]\nname = "fail"\nrun = "exit 3"\npaths = ["src/**"]\n')
        repo, base_sha, head_sha = _feat_repo(tmp_path, policy_text=policy)
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 1
        assert payload["reasons"] == ["check_failed"]
        assert payload["checks"][0]["result"] == "fail"
        assert payload["checks"][0]["exit_code"] == 3
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        h.run(
            "review", "--token", token, "--pr", 12, "--head", head_sha,
            "--base", base_sha,
            "--verdict", "merge-ready", "--review-doc", str(review_doc),
        )
        proc, payload = h.run("gate", "--token", token, "--pr", 12)
        assert proc.returncode == 1
        assert "check_failed" in payload["reasons"]

    def test_review_not_merge_ready_and_missing_doc(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        proc, payload = h.run(
            "review", "--token", token, "--pr", 12, "--head", head_sha,
            "--base", base_sha,
            "--verdict", "merge-ready", "--review-doc", str(tmp_path / "missing.md"),
        )
        assert proc.returncode == 3
        assert payload["error"] == "report_unreadable"
        empty_doc = tmp_path / "empty.md"
        empty_doc.write_text("   \n", encoding="utf-8")
        proc, payload = h.run(
            "review", "--token", token, "--pr", 12, "--head", head_sha,
            "--base", base_sha,
            "--verdict", "merge-ready", "--review-doc", str(empty_doc),
        )
        assert proc.returncode == 3 and payload["error"] == "report_unreadable"

        review_doc = tmp_path / "review.md"
        review_doc.write_text("Changes requested.\n", encoding="utf-8")
        proc, payload = h.run(
            "review", "--token", token, "--pr", 12, "--head", head_sha,
            "--base", base_sha,
            "--verdict", "changes-requested", "--review-doc", str(review_doc),
        )
        assert proc.returncode == 0
        h.run("check", "--token", token, "--pr", 12)
        proc, payload = h.run("gate", "--token", token, "--pr", 12)
        assert proc.returncode == 1
        assert payload["reasons"] == ["review_not_merge_ready"]

    def test_check_ignores_job_worktree_state_runs_in_fresh_worktree(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        _write(repo, "src/a.txt", "dirty\n")
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["subject"] == "pr:12"
        assert payload["reasons"] == []
        assert any(row["event"] == "receipt" for row in h.ledger_rows())

        # the job worktree may sit on another commit; check uses a fresh worktree
        # detached at the PR head
        _git(repo, "checkout", "--", "src/a.txt")
        _git(repo, "checkout", "main")
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["reasons"] == []

    def test_check_mode_misuse_is_exit_2(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        proc, payload = h.run("check", "--token", token, "--pr", 12, "--main")
        assert proc.returncode == 2 and payload["error"] == "usage"
        proc, payload = h.run("check", "--token", token, "--head", head_sha)
        assert proc.returncode == 2 and payload["error"] == "usage"
        proc, payload = h.run("check", "--pr", 12)
        assert proc.returncode == 2 and payload["error"] == "usage"
        # short SHAs are refused up front (never a false dirty_tree refusal)
        proc, payload = h.run(
            "check", "--token", token, "--head", head_sha[:7], "--base", base_sha[:7]
        )
        assert proc.returncode == 2 and payload["error"] == "usage"
        # shared positive --pr usage check on review and gate
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        proc, payload = h.run(
            "review", "--token", token, "--pr", 0, "--head", head_sha,
            "--base", base_sha,
            "--verdict", "merge-ready", "--review-doc", str(review_doc),
        )
        assert proc.returncode == 2 and payload["error"] == "usage"
        proc, payload = h.run("gate", "--token", token, "--pr", 0)
        assert proc.returncode == 2 and payload["error"] == "usage"
        # the removed 'gated' stage is rejected by the parser
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:1", "--motion", "bugs",
            "--title", "T", "--stage", "gated",
        )
        assert proc.returncode == 2 and payload["error"] == "usage"

    def test_check_explicit_head_base_mode(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(base_sha))
        token, _ = _begin(h)
        proc, payload = h.run(
            "check", "--token", token, "--head", head_sha, "--base", base_sha
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["subject"] == f"head:{head_sha}"
        receipts = [row for row in h.ledger_rows() if row["event"] == "receipt"]
        assert receipts[0]["pr"] == 0 and receipts[0]["head_sha"] == head_sha

    def test_gate_refuses_unfetchable_head(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        remote = tmp_path / "remote.git"
        subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
        _git(repo, "remote", "add", "origin", str(remote))
        _git(repo, "push", "origin", "main", "feat")
        missing_head = "b" * 40
        h = Harness(tmp_path, repo, _pr_state(base_sha, missing_head))
        token, _ = _begin(h)
        proc, payload = h.run("gate", "--token", token, "--pr", 12)
        assert proc.returncode == 3
        assert payload["error"] == "ref_unreadable"

    def test_gate_fetches_live_head_and_denies_moved_head(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        remote = tmp_path / "remote.git"
        subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
        _git(repo, "remote", "add", "origin", str(remote))
        _git(repo, "push", "origin", "main", "feat")
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        proc, payload = h.run(
            "review", "--token", token, "--pr", 12, "--head", head_sha,
            "--base", base_sha, "--verdict", "merge-ready",
            "--review-doc", str(review_doc),
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)

        other = tmp_path / "other"
        subprocess.run(["git", "clone", "-b", "feat", str(remote), str(other)], check=True, capture_output=True)
        _git(other, "config", "user.name", "Other")
        _git(other, "config", "user.email", "other@example.com")
        _write(other, "src/a.txt", "moved head\n")
        new_head = _commit(other, "advance head")
        _git(other, "push", "origin", "feat")
        assert _git(repo, "cat-file", "-e", f"{new_head}^{{commit}}", check=False).returncode != 0

        h.set_state(_pr_state(base_sha, new_head))
        proc, payload = h.run("gate", "--token", token, "--pr", 12)
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["decision"] == "deny"
        assert "moved_head" in payload["reasons"]
        assert payload["head_sha"] == new_head
        assert _git(repo, "cat-file", "-e", f"{new_head}^{{commit}}", check=False).returncode == 0

    def test_gate_denies_untrusted_author(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha, author="stranger"))
        token, _ = _begin(h)
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        h.run(
            "review", "--token", token, "--pr", 12, "--head", head_sha,
            "--base", base_sha,
            "--verdict", "merge-ready", "--review-doc", str(review_doc),
        )
        h.run("check", "--token", token, "--pr", 12)
        proc, payload = h.run("gate", "--token", token, "--pr", 12)
        assert proc.returncode == 1
        assert "untrusted_author" in payload["reasons"]

    def test_gate_fetches_base_tip_from_local_remote_when_absent(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        remote = tmp_path / "remote.git"
        subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
        _git(repo, "remote", "add", "origin", str(remote))
        _git(repo, "push", "origin", "main", "feat")

        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        h.run("check", "--token", token, "--pr", 12)
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        h.run(
            "review", "--token", token, "--pr", 12, "--head", head_sha,
            "--base", base_sha,
            "--verdict", "merge-ready", "--review-doc", str(review_doc),
        )

        other = tmp_path / "other"
        subprocess.run(["git", "clone", "-b", "main", str(remote), str(other)], check=True, capture_output=True)
        _git(other, "config", "user.name", "Other")
        _git(other, "config", "user.email", "other@example.com")
        _write(other, "docs/base.txt", "new base\n")
        new_base = _commit(other, "advance main")
        _git(other, "push", "origin", "main")
        assert _git(repo, "cat-file", "-e", f"{new_base}^{{commit}}", check=False).returncode != 0

        state = _pr_state(base_sha, head_sha)
        state["api"]["repos/owner/repo/git/ref/heads/main"] = {"object": {"sha": new_base}}
        h.set_state(state)
        proc, payload = h.run("gate", "--token", token, "--pr", 12)
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["decision"] == "deny"
        assert "moved_base" in payload["reasons"]
        assert _git(repo, "cat-file", "-e", f"{new_base}^{{commit}}", check=False).returncode == 0

    def test_check_main_runs_in_temp_worktree_with_venv_link_and_cleans_up(self, tmp_path):
        policy = _policy_text(
            checks='[[checks]]\nname = "venv"\nrun = "test -L .venv"\n',
            main_red_local_checks=True,
        )
        repo, main_sha = _setup_repo(tmp_path, policy)
        (repo / ".venv").mkdir()
        (repo / ".venv" / "marker").write_text("x\n", encoding="utf-8")
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        proc, payload = h.run("check", "--token", token, "--main")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["subject"] == f"main:{main_sha}"
        assert payload["checks"][0]["result"] == "pass"
        main_checks = [row for row in h.ledger_rows() if row["event"] == "main-check"]
        assert len(main_checks) == 1
        assert main_checks[0]["tip_sha"] == main_sha
        assert main_checks[0]["checks"][0]["result"] == "pass"
        worktrees = _git_out(repo, "worktree", "list", "--porcelain")
        assert worktrees.count("worktree ") == 1
        assert (repo / ".venv" / "marker").exists()

        # status now sees local_checks pass (but no completed check-runs -> unknown)
        proc, status = h.run("status")
        assert proc.returncode == 0
        assert status["main_health"]["state"] == "unknown"
        assert status["main_health"]["local_checks"] == "pass"
        assert status["main_health"]["check_runs"] == "unknown"
        proc, digest = h.run("digest")
        assert digest["main_health"]["local_checks"] == "pass"
        assert digest["main_health"]["check_runs"] == "unknown"

    def test_check_main_failure_records_failing_row(self, tmp_path):
        policy = _policy_text(
            checks='[[checks]]\nname = "always-fail"\nrun = "exit 7"\n',
            main_red_local_checks=True,
        )
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        proc, payload = h.run("check", "--token", token, "--main")
        assert proc.returncode == 1
        assert payload["reasons"] == ["check_failed"]
        assert payload["checks"][0]["exit_code"] == 7


class TestReviewedBaseEnforcementTightening:
    def test_job_reviewed_requires_valid_base_argument(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        base_args = [
            "job", "--token", token, "--item", "issue:1", "--motion", "bugs",
            "--title", "T", "--pr", 12, "--stage", "reviewed",
            "--head", head_sha, "--review-doc", str(review_doc),
        ]
        for extra in ((), ("--base", ""), ("--base", "not-a-sha")):
            proc, payload = h.run(*base_args, *extra)
            assert proc.returncode == 2, (extra, proc.stdout, proc.stderr)
            assert payload["error"] == "usage"
        assert not any(
            row.get("event") == "job" and row.get("item_key") == "issue:1"
            for row in h.ledger_rows()
        )
        proc, created = h.run(
            "job", "--token", token, "--item", "issue:1", "--motion", "bugs",
            "--title", "T", "--opens-pr", "--stage", "planned",
            "--base", base_sha,
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:1", "--stage", "reviewed",
            "--pr", 12, "--head", head_sha,
            "--review-doc", str(review_doc),
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload["error"] == "usage"
        proc, updated = h.run(
            "job", "--token", token, "--item", "issue:1", "--stage", "reviewed",
            "--pr", 12, "--head", head_sha, "--base", base_sha,
            "--review-doc", str(review_doc),
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert updated["stage"] == "reviewed"

    def test_blank_base_cannot_clear_recorded_base(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        proc, created = h.run(
            "job", "--token", token, "--item", "issue:1", "--motion", "bugs",
            "--title", "T", "--pr", 12, "--stage", "reviewed",
            "--head", head_sha, "--base", base_sha,
            "--review-doc", str(review_doc),
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        for bad in ("", "not-a-sha"):
            proc, payload = h.run(
                "job", "--token", token, "--item", "issue:1", "--base", bad
            )
            assert proc.returncode == 2, (bad, proc.stdout, proc.stderr)
            assert payload["error"] == "usage"
        latest = [
            row for row in h.ledger_rows()
            if row.get("event") == "job"
            and row.get("job_id") == created["job_id"]
        ][-1]
        assert latest["base_sha"] == base_sha
        _git(repo, "checkout", "main")
        _write(repo, "docs/base-advance.txt", "advance\n")
        new_base = _commit(repo, "advance main")
        _git(repo, "checkout", "feat")
        h.set_state(_pr_state(new_base, head_sha))
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["moved_base"]

    def test_pr_job_without_valid_base_denies_check_review_gate(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        proc, created = h.run(
            "job", "--token", token, "--item", "pr:12", "--motion", "stack",
            "--title", "PR 12", "--pr", 12, "--stage", "implemented",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["missing_recorded_base"]
        proc, payload = h.run(
            "review", "--token", token, "--pr", 12, "--head", head_sha,
            "--base", base_sha, "--verdict", "merge-ready",
            "--review-doc", str(review_doc),
        )
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["missing_recorded_base"]
        proc, payload = h.run("gate", "--token", token, "--pr", 12)
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert "missing_recorded_base" in payload["reasons"]

    def test_unbased_later_planned_job_does_not_shadow_reviewed_base(
        self, tmp_path
    ):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        proc, created = h.run(
            "job", "--token", token, "--item", "issue:1", "--motion", "bugs",
            "--title", "T", "--pr", 12, "--stage", "reviewed",
            "--head", head_sha, "--base", base_sha,
            "--review-doc", str(review_doc),
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, later = h.run(
            "job", "--token", token, "--item", "issue:2", "--motion", "bugs",
            "--title", "T2", "--pr", 12, "--stage", "planned",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        _git(repo, "checkout", "main")
        _write(repo, "docs/base-advance.txt", "advance\n")
        new_base = _commit(repo, "advance main")
        _git(repo, "checkout", "feat")
        h.set_state(_pr_state(new_base, head_sha))
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["moved_base"]

    def test_conflicting_planned_bases_deny_missing_recorded_base(
        self, tmp_path
    ):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        proc, _ = h.run(
            "job", "--token", token, "--item", "issue:1", "--motion", "bugs",
            "--title", "T1", "--pr", 12, "--stage", "planned",
            "--base", base_sha,
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, _ = h.run(
            "job", "--token", token, "--item", "issue:2", "--motion", "bugs",
            "--title", "T2", "--pr", 12, "--stage", "planned",
            "--base", "d" * 40,
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["missing_recorded_base"]

    def test_conflicting_reviewed_bases_deny_missing_recorded_base(
        self, tmp_path
    ):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        for item, base in (("issue:1", base_sha), ("issue:2", "e" * 40)):
            proc, _ = h.run(
                "job", "--token", token, "--item", item, "--motion", "bugs",
                "--title", "T", "--pr", 12, "--stage", "reviewed",
                "--head", head_sha, "--base", base,
                "--review-doc", str(review_doc),
            )
            assert proc.returncode == 0, (item, proc.stdout, proc.stderr)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["missing_recorded_base"]

    def test_base_moved_stale_regate_recovers_with_new_reviewed_job(
        self, tmp_path
    ):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        state = _pr_state(base_sha, head_sha)
        state["pr_list"] = [_open_pr_entry(12, head_sha, base_sha)]
        state["api"]["repos/owner/repo/pulls/12/files?per_page=100&page=1"] = [
            {"filename": "src/a.txt"}
        ]
        h = Harness(tmp_path, repo, state)
        token, _ = _begin(h)
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        proc, old = h.run(
            "job", "--token", token, "--item", "issue:1", "--motion", "bugs",
            "--title", "T", "--pr", 12, "--stage", "reviewed",
            "--head", head_sha, "--base", base_sha,
            "--review-doc", str(review_doc),
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run(
            "review", "--token", token, "--pr", 12, "--head", head_sha,
            "--base", base_sha, "--verdict", "merge-ready",
            "--review-doc", str(review_doc),
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run("gate", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["decision"] == "allow"
        proc, _ = h.run(
            "job-end", "--token", token, "--job", old["job_id"],
            "--outcome", "merge-ready",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        _git(repo, "checkout", "main")
        _write(repo, "docs/base-advance.txt", "advance\n")
        new_base = _commit(repo, "advance main")
        _git(repo, "checkout", "feat")
        moved = _pr_state(base_sha, head_sha)
        moved["pr_list"] = [_open_pr_entry(12, head_sha, base_sha)]
        moved["api"]["repos/owner/repo/git/ref/heads/main"] = {
            "object": {"sha": new_base}
        }
        moved["api"][
            f"repos/owner/repo/commits/{new_base}/check-runs?per_page=100&page=1"
        ] = {"total_count": 0, "check_runs": []}
        moved["api"]["repos/owner/repo/pulls/12/files?per_page=100&page=1"] = [
            {"filename": "src/a.txt"}
        ]
        h.set_state(moved)
        proc, selected = h.run("select")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert selected["action"] == "start"
        assert selected["item"]["item_key"] == "pr:12"
        proc, new_job = h.run(
            "job", "--token", token, "--item", "pr:12", "--motion", "backlog",
            "--title", "PR 12", "--pr", 12, "--stage", "reviewed",
            "--head", head_sha, "--base", new_base,
            "--review-doc", str(review_doc),
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run(
            "review", "--token", token, "--pr", 12, "--head", head_sha,
            "--base", new_base, "--verdict", "merge-ready",
            "--review-doc", str(review_doc),
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run("gate", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["decision"] == "allow"

    def test_job_reviewed_validates_head_pr_and_review_doc(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        argv = [
            "job", "--token", token, "--item", "issue:1", "--motion", "bugs",
            "--title", "T", "--pr", 12, "--stage", "reviewed",
            "--head", head_sha, "--base", base_sha,
            "--review-doc", str(review_doc),
        ]
        omit = object()

        def mutate(flag, value):
            out = list(argv)
            idx = out.index(flag)
            if value is omit:
                del out[idx : idx + 2]
            else:
                out[idx + 1] = str(value)
            return out

        for bad in (
            mutate("--head", omit),
            mutate("--head", "g" * 40),
            mutate("--head", "h" * 40),
            mutate("--head", ""),
            mutate("--pr", omit),
            mutate("--pr", 0),
            mutate("--review-doc", ""),
            mutate("--review-doc", "   "),
        ):
            proc, payload = h.run(*bad)
            assert proc.returncode == 2, (bad, proc.stdout, proc.stderr)
            assert payload["error"] == "usage"
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:2", "--motion", "bugs",
            "--title", "T", "--head", "not-a-sha",
        )
        assert proc.returncode == 2 and payload["error"] == "usage"
        assert not any(row.get("event") == "job" for row in h.ledger_rows())


# ---------------------------------------------------------------------------
# Structural pins
# ---------------------------------------------------------------------------


class TestStructuralPins:
    def test_script_never_merges(self):
        source = SCRIPT.read_text(encoding="utf-8")
        for token in (
            "gh pr merge",
            "gh pr close",
            "gh pr reopen",
            "gh pr edit",
            "git push",
            "enqueuePullRequest",
            "deleteBranchOnMerge",
            '"pr", "merge"',
            "'pr', 'merge'",
            "mergePullRequest",
            "pullRequestMerge",
            "git branch -D",
            "git branch -d",
            "gh api -X DELETE",
            "-XDELETE",
            '-X", "DELETE"',
            "'-X', 'DELETE'",
        ):
            assert token not in source, token

    def test_script_is_importable_with_expected_pure_functions(self):
        import auto_mode

        for name in (
            "load_policy_text",
            "validate_policy",
            "evaluate_main_health",
            "select_next",
            "classify_boundary",
            "classify_motion",
            "gate_decision",
            "lease_is_live",
            "parked_unanswered",
            "cap_counts",
            "apply_check_paths",
            "render_digest",
        ):
            assert callable(getattr(auto_mode, name))


# ---------------------------------------------------------------------------
# Test-phase coverage: stack per-PR files, stale pins, no-write, preflight
# ---------------------------------------------------------------------------


def _state_snapshot(state_dir):
    if not state_dir.exists():
        return None
    return {
        str(path.relative_to(state_dir)): path.read_bytes()
        for path in sorted(state_dir.rglob("*"))
        if path.is_file()
    }


class TestCheckFreshWorktree:
    def test_untracked_shadow_module_in_job_worktree_never_runs(self, tmp_path):
        policy = _policy_text(
            checks='[[checks]]\nname = "probe"\nrun = "test ! -e pact-plugin/pytest.py"\n'
        )
        repo, base_sha, head_sha = _feat_repo(tmp_path, policy_text=policy)
        _write(repo, "pact-plugin/pytest.py", "raise SystemExit('shadow')\n")
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["checks"][0]["name"] == "probe"
        assert payload["checks"][0]["result"] == "pass"
        receipts = [row for row in h.ledger_rows() if row["event"] == "receipt"]
        assert receipts and receipts[0]["result"] == "pass"
        assert (repo / "pact-plugin" / "pytest.py").exists()
        assert _git_out(repo, "worktree", "list", "--porcelain").count("worktree ") == 1

    def test_check_worktree_is_cleaned_up_after_a_failing_check(self, tmp_path):
        policy = _policy_text(
            checks='[[checks]]\nname = "always-fail"\nrun = "exit 7"\n'
        )
        repo, base_sha, head_sha = _feat_repo(tmp_path, policy_text=policy)
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 1
        assert payload["reasons"] == ["check_failed"]
        assert payload["checks"][0]["exit_code"] == 7
        assert _git_out(repo, "worktree", "list", "--porcelain").count("worktree ") == 1

    def test_check_pr_links_trusted_venv_into_fresh_worktree(self, tmp_path):
        policy = _policy_text(checks='[[checks]]\nname = "venv"\nrun = "test -L .venv"\n')
        repo, base_sha, head_sha = _feat_repo(tmp_path, policy_text=policy)
        (repo / ".venv").mkdir()
        (repo / ".venv" / "marker").write_text("x\n", encoding="utf-8")
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["checks"][0]["result"] == "pass"
        assert (repo / ".venv" / "marker").exists()


class TestCrissCrossMergeBase:
    def _criss_cross(self, tmp_path):
        repo, base_sha = _setup_repo(tmp_path, files={"a.txt": "base\n"})
        _git(repo, "checkout", "-b", "br-a", base_sha)
        _write(repo, "src/a1.txt", "a\n")
        a_sha = _commit(repo, "a1")
        _git(repo, "checkout", "-b", "br-b", base_sha)
        _write(repo, "src/b1.txt", "b\n")
        b_sha = _commit(repo, "b1")
        merge_opts = ("-c", "user.name=Test", "-c", "user.email=test@example.com")
        _git(repo, "checkout", "br-a")
        _git(repo, *merge_opts, "merge", "--no-ff", "-m", "m1", b_sha)
        m1 = _git_out(repo, "rev-parse", "HEAD")
        _git(repo, "checkout", "br-b")
        _git(repo, *merge_opts, "merge", "--no-ff", "-m", "m2", a_sha)
        m2 = _git_out(repo, "rev-parse", "HEAD")
        assert sorted(_git_out(repo, "merge-base", "--all", m1, m2).split()) == sorted(
            [a_sha, b_sha]
        )
        return repo, base_sha, m1, m2

    def test_check_fails_closed_unclassified_on_two_merge_bases(self, tmp_path):
        repo, base_sha, m1, m2 = self._criss_cross(tmp_path)
        h = Harness(tmp_path, repo, _state(base_sha))
        token, _ = _begin(h)
        proc, payload = h.run("check", "--token", token, "--head", m2, "--base", m1)
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["boundary:unclassified"]
        assert not any(row["event"] == "receipt" for row in h.ledger_rows())

    def test_gate_fails_closed_unclassified_on_two_merge_bases(self, tmp_path):
        repo, base_sha, m1, m2 = self._criss_cross(tmp_path)
        state = _pr_state(m1, m2)
        state["api"]["repos/owner/repo/git/ref/heads/main"] = {"object": {"sha": m1}}
        h = Harness(tmp_path, repo, state)
        token, _ = _begin(h)
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        h.run(
            "review", "--token", token, "--pr", 12, "--head", m2,
            "--base", m1,
            "--verdict", "merge-ready", "--review-doc", str(review_doc),
        )
        proc, payload = h.run("gate", "--token", token, "--pr", 12)
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["decision"] == "deny"
        assert "boundary:unclassified" in payload["reasons"]


class TestStackPrFilesObservation:
    def _pr_entry(self, number, author, head_sha, base_sha):
        return {
            "number": number,
            "title": f"PR {number}",
            "author": {"login": author},
            "labels": [],
            "headRefOid": head_sha,
            "baseRefOid": base_sha,
            "headRefName": f"branch-{number}",
            "baseRefName": "main",
        }

    def test_trusted_pr_files_rule_selects_stack_and_queries_files_api(self, tmp_path):
        policy = _policy_text(motions='["backlog", "stack"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        pr = self._pr_entry(8, "michael-wojcik", "a" * 40, main_sha)
        api = {
            "repos/owner/repo/pulls/8/files?per_page=100&page=1": [
                {"filename": "pyproject.toml"},
                {"filename": "constraints-ci.txt"},
            ]
        }
        h = Harness(tmp_path, repo, _state(main_sha, pr_list=[pr], api_extra=api))
        proc, payload = h.run("select")
        assert proc.returncode == 0, proc.stderr
        assert payload["action"] == "start"
        assert payload["item"]["motion"] == "stack"
        assert payload["item"]["item_key"] == "pr:8"
        assert payload["item"]["head_sha"] == "a" * 40
        file_calls = [
            entry
            for entry in h.gh_log()
            if any("/pulls/8/files" in token for token in entry)
        ]
        assert len(file_calls) == 1

    def test_trusted_pr_with_a_non_dependency_file_is_backlog(self, tmp_path):
        policy = _policy_text(motions='["backlog", "stack"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        pr = self._pr_entry(8, "michael-wojcik", "a" * 40, main_sha)
        api = {
            "repos/owner/repo/pulls/8/files?per_page=100&page=1": [
                {"filename": "pyproject.toml"},
                {"filename": "src/app.py"},
            ]
        }
        h = Harness(tmp_path, repo, _state(main_sha, pr_list=[pr], api_extra=api))
        proc, payload = h.run("select")
        assert proc.returncode == 0, proc.stderr
        assert payload["action"] == "start"
        assert payload["item"]["motion"] == "backlog"

    def test_untrusted_pr_files_never_queried_while_trusted_pr_is(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path, _policy_text())
        trusted = self._pr_entry(8, "michael-wojcik", "b" * 40, main_sha)
        untrusted = self._pr_entry(9, "stranger", "c" * 40, main_sha)
        api = {
            "repos/owner/repo/pulls/8/files?per_page=100&page=1": [
                {"filename": "src/app.py"}
            ]
        }
        h = Harness(
            tmp_path,
            repo,
            _state(main_sha, pr_list=[trusted, untrusted], api_extra=api),
        )
        proc, payload = h.run("select")
        assert proc.returncode == 0, proc.stderr
        assert payload["action"] == "start"
        assert payload["item"]["item_key"] == "pr:8"
        joined = [" ".join(entry) for entry in h.gh_log()]
        assert any("/pulls/8/files" in entry for entry in joined)
        assert not any("/pulls/9/" in entry for entry in joined)
        assert not any("fetch" in entry or "checkout" in entry for entry in joined)
        assert _git(repo, "cat-file", "-e", "c" * 40, check=False).returncode != 0

    def test_owned_pr_skips_the_files_query(self, tmp_path):
        policy = _policy_text(motions='["bugs", "stack"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        pr = self._pr_entry(8, "michael-wojcik", "a" * 40, main_sha)
        h = Harness(tmp_path, repo, _state(main_sha, pr_list=[pr]))
        token, _ = _begin(h)
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        proc, payload = h.run(
            "job",
            "--token",
            token,
            "--item",
            "pr:8",
            "--motion",
            "stack",
            "--title",
            "Owned",
            "--pr",
            8,
            "--stage",
            "reviewed",
            "--head",
            "a" * 40,
            "--base",
            main_sha,
            "--review-doc",
            str(review_doc),
        )
        assert proc.returncode == 0, proc.stderr
        _append_gate_allow(h, 8, "a" * 40, main_sha)
        h.run(
            "job-end",
            "--token",
            token,
            "--job",
            payload["job_id"],
            "--outcome",
            "merge-ready",
        )
        proc, payload = h.run("select")
        assert proc.returncode == 0, proc.stderr
        assert not any(
            "/pulls/8/files" in " ".join(entry) for entry in h.gh_log()
        )

    def test_stack_disabled_dependency_pr_is_not_routed_to_backlog(self, tmp_path):
        policy = _policy_text(motions='["backlog"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        pr = self._pr_entry(8, "michael-wojcik", "a" * 40, main_sha)
        api = {
            "repos/owner/repo/pulls/8/files?per_page=100&page=1": [
                {"filename": "requirements.txt"}
            ]
        }
        h = Harness(tmp_path, repo, _state(main_sha, pr_list=[pr], api_extra=api))
        proc, payload = h.run("select")
        assert proc.returncode == 0, proc.stderr
        assert payload["action"] == "none"
        assert payload["item"] is None
        joined = [" ".join(entry) for entry in h.gh_log()]
        assert any("/pulls/8/files" in entry for entry in joined)


class TestStaleMergeReadyMatrix:
    def _allow_gate(self, tmp_path, repo, state):
        h = Harness(tmp_path, repo, state)
        token, _ = _begin(h)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        proc, payload = h.run(
            "review",
            "--token",
            token,
            "--pr",
            12,
            "--head",
            state["pr_view"]["12"]["headRefOid"],
            "--base",
            state["api"]["repos/owner/repo/git/ref/heads/main"]["object"]["sha"],
            "--verdict",
            "merge-ready",
            "--review-doc",
            str(review_doc),
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run("gate", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["decision"] == "allow"
        h.token = token
        return h

    def test_moved_base_turns_merge_ready_stale(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        state = _pr_state(base_sha, head_sha)
        state["pr_list"] = [_open_pr_entry(12, head_sha, base_sha)]
        h = self._allow_gate(tmp_path, repo, state)
        assert len(h.run("status")[1]["merge_ready"]) == 1
        fresh_select = h.run("select")[1]
        assert fresh_select["action"] == "none"

        _git(repo, "checkout", "main")
        _write(repo, "docs/base-advance.txt", "advance\n")
        new_base = _commit(repo, "advance main")
        _git(repo, "checkout", "feat")
        moved = _pr_state(base_sha, head_sha)
        moved["pr_list"] = [_open_pr_entry(12, head_sha, base_sha)]
        moved["api"]["repos/owner/repo/git/ref/heads/main"] = {
            "object": {"sha": new_base}
        }
        moved["api"][
            f"repos/owner/repo/commits/{new_base}/check-runs?per_page=100&page=1"
        ] = {"total_count": 0, "check_runs": []}
        moved["api"]["repos/owner/repo/pulls/12/files?per_page=100&page=1"] = [
            {"filename": "src/a.txt"}
        ]
        h.set_state(moved)

        proc, status = h.run("status")
        assert proc.returncode == 0, proc.stderr
        assert status["merge_ready"] == []
        assert len(status["stale_merge_ready"]) == 1
        stale = status["stale_merge_ready"][0]
        assert stale["reasons"] == ["moved_base"]
        assert stale["gated_base_sha"] == base_sha
        assert stale["live_base_sha"] == new_base
        proc, digest = h.run("digest")
        assert digest["merge_ready"] == []
        assert digest["stale_merge_ready"][0]["reasons"] == ["moved_base"]
        assert "STALE PR #12" in digest["text"]
        proc, selected = h.run("select")
        assert proc.returncode == 0, proc.stderr
        assert selected["action"] == "start"
        assert selected["item"]["item_key"] == "pr:12"
        assert selected["item"]["head_sha"] == head_sha

    def test_policy_change_turns_merge_ready_stale(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        state = _pr_state(base_sha, head_sha)
        state["pr_list"] = [_open_pr_entry(12, head_sha, base_sha)]
        state["api"]["repos/owner/repo/pulls/12/files?per_page=100&page=1"] = [
            {"filename": "src/a.txt"}
        ]
        h = self._allow_gate(tmp_path, repo, state)
        gate_policy_sha = h.run("status")[1]["merge_ready"][0]["policy_sha"]

        _git(repo, "checkout", "-b", "alt", "main")
        _write(
            repo,
            ".pact/auto-mode.toml",
            _policy_text(extra="# changed policy comment\n"),
        )
        _commit(repo, "change policy")
        _git(repo, "checkout", "feat")

        proc, status = h.run("status", policy_ref="alt")
        assert proc.returncode == 0, proc.stderr
        assert status["merge_ready"] == []
        assert len(status["stale_merge_ready"]) == 1
        stale = status["stale_merge_ready"][0]
        assert stale["reasons"] == ["policy_changed"]
        assert stale["gated_policy_sha"] == gate_policy_sha
        assert stale["current_policy_sha"] != gate_policy_sha
        proc, digest = h.run("digest", policy_ref="alt")
        assert digest["merge_ready"] == []
        assert digest["stale_merge_ready"][0]["reasons"] == ["policy_changed"]

    def test_allow_then_deny_reports_stale_and_is_reselectable(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        state = _pr_state(base_sha, head_sha)
        state["pr_list"] = [_open_pr_entry(12, head_sha, base_sha)]
        h = Harness(tmp_path, repo, state)
        token, _ = _begin(h)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        proc, payload = h.run(
            "review", "--token", token, "--pr", 12, "--head", head_sha,
            "--base", base_sha,
            "--verdict", "merge-ready", "--review-doc", str(review_doc),
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run("gate", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)

        _write(repo, "src/a.txt", "moved\n")
        new_head = _commit(repo, "move head")
        denied_state = _pr_state(base_sha, new_head)
        denied_state["pr_list"] = [_open_pr_entry(12, new_head, base_sha)]
        denied_state["api"]["repos/owner/repo/pulls/12/files?per_page=100&page=1"] = [
            {"filename": "src/a.txt"}
        ]
        h.set_state(denied_state)
        proc, payload = h.run("gate", "--token", token, "--pr", 12)
        assert proc.returncode == 1
        assert payload["decision"] == "deny"

        proc, status = h.run("status")
        assert proc.returncode == 0, proc.stderr
        assert status["merge_ready"] == []
        assert len(status["stale_merge_ready"]) == 1
        stale = status["stale_merge_ready"][0]
        assert stale["reasons"] == ["gate_denied"]
        assert stale["live_head_sha"] == new_head
        assert stale["live_base_sha"] == base_sha
        proc, digest = h.run("digest")
        assert digest["merge_ready"] == []
        assert digest["stale_merge_ready"][0]["reasons"] == ["gate_denied"]
        assert "STALE PR #12" in digest["text"]
        proc, selected = h.run("select")
        assert proc.returncode == 0, proc.stderr
        assert selected["action"] == "start"
        assert selected["item"]["item_key"] == "pr:12"
        assert selected["item"]["head_sha"] == new_head

    def test_fresh_gate_with_lagging_base_ref_oid_is_merge_ready(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        state = _pr_state(base_sha, head_sha)
        state["pr_list"] = [_open_pr_entry(12, head_sha, "0" * 40)]
        h = self._allow_gate(tmp_path, repo, state)
        proc, status = h.run("status")
        assert proc.returncode == 0, proc.stderr
        assert len(status["merge_ready"]) == 1
        assert status["stale_merge_ready"] == []

    def test_retargeted_non_default_base_gate_denied(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        _git(repo, "checkout", "-b", "release/x", "main")
        _write(repo, "docs/release.txt", "release\n")
        release_sha = _commit(repo, "release branch")
        _git(repo, "checkout", "feat")
        state = _pr_state(base_sha, head_sha)
        state["pr_view"]["12"]["baseRefName"] = "release/x"
        state["pr_list"] = [_open_pr_entry(12, head_sha, release_sha)]
        state["pr_list"][0]["baseRefName"] = "release/x"
        state["api"]["repos/owner/repo/git/ref/heads/release/x"] = {
            "object": {"sha": release_sha}
        }
        h = Harness(tmp_path, repo, state)
        token, _ = _begin(h)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["base_sha"] == release_sha
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        proc, payload = h.run(
            "review", "--token", token, "--pr", 12, "--head", head_sha,
            "--base", release_sha,
            "--verdict", "merge-ready", "--review-doc", str(review_doc),
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run("gate", "--token", token, "--pr", 12)
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["non_default_base"]
        assert not any(row["event"] == "gate" for row in h.ledger_rows())

    def test_retargeted_pr_legacy_allow_is_stale_never_merge_ready(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        _git(repo, "checkout", "-b", "release/x", "main")
        _write(repo, "docs/release.txt", "release\n")
        release_sha = _commit(repo, "release branch")
        _git(repo, "checkout", "feat")
        state = _pr_state(base_sha, head_sha)
        state["pr_list"] = [_open_pr_entry(12, head_sha, release_sha)]
        state["pr_list"][0]["baseRefName"] = "release/x"
        state["api"]["repos/owner/repo/git/ref/heads/release/x"] = {
            "object": {"sha": release_sha}
        }
        h = Harness(tmp_path, repo, state)
        _begin(h)
        proc, policy_payload = h.run("policy")
        assert proc.returncode == 0, proc.stderr
        at = "2026-12-26T00:00:00Z"
        h.state_dir.mkdir(parents=True, exist_ok=True)
        (h.state_dir / "ledger.jsonl").write_text(
            json.dumps(
                {
                    "v": 1,
                    "event": "gate",
                    "at": at,
                    "pr": 12,
                    "head_sha": head_sha,
                    "base_sha": release_sha,
                    "policy_sha": policy_payload["policy_sha"],
                    "decision": "allow",
                    "reasons": [],
                }
            )
            + "\n",
            encoding="utf-8",
        )
        proc, status = h.run("status")
        assert proc.returncode == 0, proc.stderr
        assert status["merge_ready"] == []
        assert len(status["stale_merge_ready"]) == 1
        stale = status["stale_merge_ready"][0]
        assert "non_default_base" in stale["reasons"]
        assert "moved_base" in stale["reasons"]
        proc, digest = h.run("digest")
        assert digest["merge_ready"] == []
        assert "non_default_base" in digest["stale_merge_ready"][0]["reasons"]

    def test_stale_owned_pr_regate_is_not_blocked_by_cap(self, tmp_path):
        policy = _policy_text(open_pr_cap=1)
        repo, base_sha, head_sha = _feat_repo(tmp_path, policy_text=policy)
        state = _pr_state(base_sha, head_sha)
        state["pr_list"] = [_open_pr_entry(12, head_sha, base_sha)]
        h = self._allow_gate(tmp_path, repo, state)
        _git(repo, "checkout", "main")
        _write(repo, "docs/base-advance.txt", "advance\n")
        new_base = _commit(repo, "advance main")
        _git(repo, "checkout", "feat")
        moved = _pr_state(base_sha, head_sha)
        moved["pr_list"] = [_open_pr_entry(12, head_sha, base_sha)]
        moved["api"]["repos/owner/repo/git/ref/heads/main"] = {
            "object": {"sha": new_base}
        }
        moved["api"][
            f"repos/owner/repo/commits/{new_base}/check-runs?per_page=100&page=1"
        ] = {"total_count": 0, "check_runs": []}
        moved["api"]["repos/owner/repo/pulls/12/files?per_page=100&page=1"] = [
            {"filename": "src/a.txt"}
        ]
        h.set_state(moved)
        proc, status = h.run("status")
        assert proc.returncode == 0, proc.stderr
        assert len(status["stale_merge_ready"]) == 1
        proc, selected = h.run("select")
        assert proc.returncode == 0, proc.stderr
        assert selected["action"] == "start"
        assert selected["item"]["item_key"] == "pr:12"

    def test_stale_owned_pr_regate_job_allowed_when_cap_below_owned(
        self, tmp_path
    ):
        policy = _policy_text(open_pr_cap=0)
        repo, base_sha, head_sha = _feat_repo(tmp_path, policy_text=policy)
        state = _pr_state(base_sha, head_sha)
        state["pr_list"] = [_open_pr_entry(12, head_sha, base_sha)]
        h = self._allow_gate(tmp_path, repo, state)
        _git(repo, "checkout", "main")
        _write(repo, "docs/base-advance.txt", "advance\n")
        new_base = _commit(repo, "advance main")
        _git(repo, "checkout", "feat")
        moved = _pr_state(base_sha, head_sha)
        moved["pr_list"] = [_open_pr_entry(12, head_sha, base_sha)]
        moved["api"]["repos/owner/repo/git/ref/heads/main"] = {
            "object": {"sha": new_base}
        }
        moved["api"][
            f"repos/owner/repo/commits/{new_base}/check-runs?per_page=100&page=1"
        ] = {"total_count": 0, "check_runs": []}
        moved["api"]["repos/owner/repo/pulls/12/files?per_page=100&page=1"] = [
            {"filename": "src/a.txt"}
        ]
        h.set_state(moved)
        proc, status = h.run("status")
        assert proc.returncode == 0, proc.stderr
        assert len(status["stale_merge_ready"]) == 1
        proc, selected = h.run("select")
        assert proc.returncode == 0, proc.stderr
        assert selected["action"] == "start"
        assert selected["item"]["item_key"] == "pr:12"
        proc, job = h.run(
            "job", "--token", h.token, "--item", "pr:12", "--motion", "backlog",
            "--title", "PR 12", "--pr", 12, "--stage", "implemented",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert job["item_key"] == "pr:12"
        assert job["stage"] == "implemented"
        proc, payload = h.run(
            "job", "--token", h.token, "--item", "issue:2", "--motion", "bugs",
            "--title", "New PR", "--opens-pr",
        )
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["cap_reached"]

    def test_digest_url_uses_repo_remote_host(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        _git(repo, "remote", "add", "origin", "https://ghe.example.com/owner/repo.git")
        state = _pr_state(base_sha, head_sha)
        state["pr_list"] = [_open_pr_entry(12, head_sha, base_sha)]
        h = self._allow_gate(tmp_path, repo, state)
        proc, digest = h.run("digest")
        assert proc.returncode == 0, proc.stderr
        assert digest["merge_ready"][0]["url"] == (
            "https://ghe.example.com/owner/repo/pull/12"
        )


class TestVenvPythonDriver:
    def test_instruction_driver_uses_venv_python_in_fresh_worktree_and_main(self, tmp_path):
        checks = (
            "[[checks]]\n"
            'name = "venv-driver"\n'
            "run = '''\n"
            ".venv/bin/python -P - <<'PY'\n"
            "import sys\n"
            "assert sys.argv == ['-']\n"
            "print('venv-driver-ok')\n"
            "PY\n"
            "'''\n"
        )
        policy = _policy_text(checks=checks)
        repo, base_sha, head_sha = _feat_repo(tmp_path, policy_text=policy)
        venv_bin = repo / ".venv" / "bin"
        venv_bin.mkdir(parents=True)
        os.symlink(PYTHON, venv_bin / "python")
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["checks"][0]["result"] == "pass"
        proc, payload = h.run("check", "--token", token, "--main")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["checks"][0]["result"] == "pass"


class TestLeadingDashArguments:
    def _harness(self, tmp_path):
        policy = _policy_text(motions='["bugs", "backlog", "create"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        return Harness(tmp_path, repo, _state(main_sha))

    def test_equals_forms_accept_leading_dash_values(self, tmp_path):
        h = self._harness(tmp_path)
        token, _ = _begin(h)
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:1", "--motion", "bugs",
            "--title=-x",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        jobs = [row for row in h.ledger_rows() if row["event"] == "job"]
        assert jobs[-1]["title"] == "-x"
        proc, payload = h.run("answer", "--item", "issue:1", "--text=-x")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        answers = [row for row in h.ledger_rows() if row["event"] == "answer"]
        assert answers[-1]["text"] == "-x"
        proc, payload = h.run(
            "park", "--token", token, "--item", "issue:1", "--needs", "owner",
            "--tried=-x", "--recommendation=-y", "--reason=-z",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        parks = [row for row in h.ledger_rows() if row["event"] == "park"]
        assert parks[-1]["tried"] == "-x"
        assert parks[-1]["recommendation"] == "-y"
        assert parks[-1]["reason"] == "-z"
        proc, payload = h.run(
            "job-end", "--token", token, "--job", jobs[-1]["job_id"],
            "--outcome", "parked", "--why=-w",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        ends = [row for row in h.ledger_rows() if row["event"] == "job-end"]
        assert ends[-1]["why"] == "-w"
        proc, payload = h.run("select", "--proposal=-x")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["action"] == "start"
        assert payload["item"]["title"] == "-x"

    def test_missing_value_still_usage_error(self, tmp_path):
        h = self._harness(tmp_path)
        token, _ = _begin(h)
        proc, payload = h.run("answer", "--item", "issue:1", "--text")
        assert proc.returncode == 2 and payload["error"] == "usage"
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:1", "--motion", "bugs",
            "--title",
        )
        assert proc.returncode == 2 and payload["error"] == "usage"
        proc, payload = h.run("select", "--proposal")
        assert proc.returncode == 2 and payload["error"] == "usage"

    def test_job_pr_must_be_positive(self, tmp_path):
        h = self._harness(tmp_path)
        token, _ = _begin(h)
        for bad in ("0", "-3"):
            proc, payload = h.run(
                "job", "--token", token, "--item", "issue:1", "--motion", "bugs",
                "--title", "T", f"--pr={bad}",
            )
            assert proc.returncode == 2 and payload["error"] == "usage", bad


class TestLazyPrFilesObservation:
    def test_status_and_digest_do_not_fetch_pr_files(self, tmp_path):
        policy = _policy_text(motions='["backlog"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        pr = _open_pr_entry(8, "a" * 40, main_sha)
        h = Harness(tmp_path, repo, _state(main_sha, pr_list=[pr]))
        proc, payload = h.run("status")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run("digest")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert not any(
            "/pulls/8/files" in " ".join(entry) for entry in h.gh_log()
        )
        h.set_state(
            _state(
                main_sha,
                pr_list=[pr],
                api_extra={
                    "repos/owner/repo/pulls/8/files?per_page=100&page=1": [
                        {"filename": "src/a.py"}
                    ]
                },
            )
        )
        proc, payload = h.run("select")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        joined = [" ".join(entry) for entry in h.gh_log()]
        assert any("/pulls/8/files" in entry for entry in joined)


class TestReadOnlyNoWriteMatrix:
    def test_digest_creates_no_state_directory_or_git_change(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        before = _git_out(repo, "status", "--porcelain")
        proc, payload = h.run("digest")
        assert proc.returncode == 0, proc.stderr
        assert payload["merge_ready"] == []
        assert payload["parked_for_other"] == []
        assert payload["in_flight"] == []
        assert not h.state_dir.exists()
        assert _git_out(repo, "status", "--porcelain") == before
        for entry in h.gh_log():
            assert entry[0] in {"repo", "api", "issue", "pr"}, entry

    def test_digest_dry_run_and_status_leave_populated_state_byte_identical(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        proc, payload = h.run(
            "job",
            "--token",
            token,
            "--item",
            "issue:2",
            "--motion",
            "bugs",
            "--title",
            "T",
            "--opens-pr",
        )
        job_id = payload["job_id"]
        h.run(
            "park",
            "--token",
            token,
            "--item",
            "issue:2",
            "--needs",
            "owner",
            "--tried",
            "tried",
            "--recommendation",
            "rec",
            "--reason",
            "wait",
        )
        h.run("job-end", "--token", token, "--job", job_id, "--outcome", "parked")
        before = _state_snapshot(h.state_dir)
        git_before = _git_out(repo, "status", "--porcelain")
        for subcommand in ("digest", "dry-run", "status"):
            proc, payload = h.run(subcommand)
            assert proc.returncode == 0, (subcommand, proc.stderr)
            assert _state_snapshot(h.state_dir) == before, subcommand
            assert _git_out(repo, "status", "--porcelain") == git_before

    def test_dry_run_reports_resume_without_writing(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        proc, payload = h.run(
            "job",
            "--token",
            token,
            "--item",
            "issue:4",
            "--motion",
            "bugs",
            "--title",
            "T",
            "--opens-pr",
            "--stage",
            "implemented",
        )
        job_id = payload["job_id"]
        h.run("end", "--token", token)
        before = _state_snapshot(h.state_dir)
        proc, payload = h.run("dry-run")
        assert proc.returncode == 0, proc.stderr
        assert payload["action"] == "would_run"
        assert payload["job"]["job_id"] == job_id
        assert payload["item"] is None
        assert _state_snapshot(h.state_dir) == before


class TestLeaseExpiryCli:
    def test_expired_lease_token_is_lease_lost_and_status_reports_unheld(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        h.state_dir.mkdir(parents=True, exist_ok=True)
        expired_token = "e" * 32
        expired = {
            "schema_version": 1,
            "lease": {
                "token": expired_token,
                "run_id": "r" * 12,
                "holder": "old",
                "started_at": "2026-12-26T00:00:00Z",
                "updated_at": "2026-12-26T00:00:00Z",
                "expires_at": "2026-12-26T00:00:01Z",
            },
        }
        (h.state_dir / "state.json").write_text(json.dumps(expired), encoding="utf-8")
        proc, payload = h.run("status")
        assert proc.returncode == 0, proc.stderr
        assert payload["lease"]["held"] is False
        for argv in (
            ("heartbeat", "--token", expired_token),
            ("end", "--token", expired_token),
            (
                "park",
                "--token",
                expired_token,
                "--item",
                "issue:1",
                "--needs",
                "owner",
                "--tried",
                "t",
                "--recommendation",
                "r",
            ),
        ):
            proc, payload = h.run(*argv)
            assert proc.returncode == 1, argv
            assert payload["reasons"] == ["lease_lost"], argv


class TestCorruptStateMatrix:
    def test_corrupt_state_json_is_exit_3_state_unwritable(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        h.state_dir.mkdir(parents=True, exist_ok=True)
        (h.state_dir / "state.json").write_text("{broken", encoding="utf-8")
        for subcommand in ("status", "dry-run"):
            proc, payload = h.run(subcommand)
            assert proc.returncode == 3, subcommand
            assert payload["error"] == "state_unwritable", subcommand
        # digest derives from the ledger + live state only; it never reads the
        # lease record, so a corrupt state.json does not stop it.
        proc, payload = h.run("digest")
        assert proc.returncode == 0, proc.stderr
        assert "text" in payload

    def test_corrupt_ledger_fails_read_only_subcommands(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        h.state_dir.mkdir(parents=True, exist_ok=True)
        (h.state_dir / "ledger.jsonl").write_text("{not json}\n", encoding="utf-8")
        for subcommand in ("status", "dry-run", "digest"):
            proc, payload = h.run(subcommand)
            assert proc.returncode == 3, subcommand
            assert payload["error"] == "ledger_corrupt", subcommand

    def test_invalid_utf8_state_and_ledger_map_to_documented_error_codes(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        h.state_dir.mkdir(parents=True, exist_ok=True)
        (h.state_dir / "ledger.jsonl").write_bytes(b"\xff\xfe bad bytes\n")
        proc, payload = h.run("status")
        assert proc.returncode == 3
        assert payload["error"] == "ledger_corrupt"
        (h.state_dir / "ledger.jsonl").write_text("", encoding="utf-8")
        (h.state_dir / "state.json").write_bytes(b"\xff\xfe bad bytes\n")
        proc, payload = h.run("status")
        assert proc.returncode == 3
        assert payload["error"] == "state_unwritable"

    def test_json_null_state_is_state_unwritable(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        h.state_dir.mkdir(parents=True, exist_ok=True)
        (h.state_dir / "state.json").write_text("null\n", encoding="utf-8")
        for subcommand in ("status", "dry-run"):
            proc, payload = h.run(subcommand)
            assert proc.returncode == 3, subcommand
            assert payload["error"] == "state_unwritable", subcommand


class TestCheckPreflightMatrix:
    def test_explicit_head_base_mode_refuses_boundary_before_checks(self, tmp_path):
        marker = tmp_path / "check_ran"
        policy = _policy_text(
            checks=f'[[checks]]\nname = "marker"\nrun = "touch {marker}"\n'
        )
        repo, base_sha, head_sha = _feat_repo(
            tmp_path, files={"CHANGELOG.md": "# v\n"}, policy_text=policy
        )
        h = Harness(tmp_path, repo, _state(base_sha))
        token, _ = _begin(h)
        proc, payload = h.run(
            "check", "--token", token, "--head", head_sha, "--base", base_sha
        )
        assert proc.returncode == 1
        assert payload["reasons"] == ["boundary:releases"]
        assert not marker.exists()
        assert not any(row["event"] == "receipt" for row in h.ledger_rows())

    def test_no_applicable_checks_writes_no_receipt_and_gate_allows(self, tmp_path):
        policy = _policy_text(
            checks='[[checks]]\nname = "src"\nrun = "true"\npaths = ["src/**"]\n'
        )
        repo, base_sha, head_sha = _feat_repo(
            tmp_path, files={"docs/notes.txt": "note\n"}, policy_text=policy
        )
        state = _pr_state(base_sha, head_sha)
        state["pr_list"] = [_open_pr_entry(12, head_sha, base_sha)]
        h = Harness(tmp_path, repo, state)
        token, _ = _begin(h)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["checks"] == []
        assert not any(row["event"] == "receipt" for row in h.ledger_rows())
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        proc, payload = h.run(
            "review",
            "--token",
            token,
            "--pr",
            12,
            "--head",
            head_sha,
            "--base",
            base_sha,
            "--verdict",
            "merge-ready",
            "--review-doc",
            str(review_doc),
        )
        assert proc.returncode == 0, proc.stderr
        proc, payload = h.run("gate", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["decision"] == "allow"

    def test_round29_check_entry_refreshes_lease_before_first_write(self, tmp_path):
        policy = _policy_text(
            checks='[[checks]]\nname = "src"\nrun = "true"\npaths = ["src/**"]\n'
        )
        repo, base_sha, head_sha = _feat_repo(
            tmp_path,
            files={"docs/notes.txt": "note\n"},
            policy_text=policy,
        )
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        state_path = h.state_dir / "state.json"
        saved = json.loads(state_path.read_text(encoding="utf-8"))
        old_updated_at = "2026-01-01T00:00:00Z"
        old_expires_at = "2099-01-01T00:00:00Z"
        saved["lease"]["updated_at"] = old_updated_at
        saved["lease"]["expires_at"] = old_expires_at
        state_path.write_text(json.dumps(saved), encoding="utf-8")
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["checks"] == []
        refreshed = json.loads(
            state_path.read_text(encoding="utf-8")
        )["lease"]
        assert refreshed["token"] == token
        assert refreshed["updated_at"] != old_updated_at
        assert refreshed["expires_at"] != old_expires_at

    def test_check_main_cleans_up_worktree_after_failure(self, tmp_path):
        policy = _policy_text(
            checks='[[checks]]\nname = "always-fail"\nrun = "exit 7"\n',
            main_red_local_checks=True,
        )
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        proc, payload = h.run("check", "--token", token, "--main")
        assert proc.returncode == 1
        assert payload["reasons"] == ["check_failed"]
        assert _git_out(repo, "worktree", "list", "--porcelain").count("worktree ") == 1

    def test_round37_f_check_usage_errors_precede_policy_and_lease(
        self, tmp_path
    ):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        h.state_dir.mkdir(parents=True, exist_ok=True)
        expired_token = "e" * 32
        expired = {
            "schema_version": 1,
            "lease": {
                "token": expired_token,
                "run_id": "r" * 12,
                "holder": "old",
                "started_at": "2026-12-26T00:00:00Z",
                "updated_at": "2026-12-26T00:00:00Z",
                "expires_at": "2026-12-26T00:00:01Z",
            },
        }
        (h.state_dir / "state.json").write_text(
            json.dumps(expired), encoding="utf-8"
        )
        before = _state_snapshot(h.state_dir)
        for argv in (
            ("check", "--token", expired_token, "--pr", "0"),
            (
                "check",
                "--token",
                expired_token,
                "--head",
                "not-a-sha",
                "--base",
                "b" * 40,
            ),
            (
                "check",
                "--token",
                expired_token,
                "--head",
                "a" * 40,
                "--base",
                "short",
            ),
        ):
            proc, payload = h.run(*argv)
            assert proc.returncode == 2, (argv, proc.stdout, proc.stderr)
            assert payload["error"] == "usage", (argv, payload)
            assert _state_snapshot(h.state_dir) == before, argv


class TestReviewPinning:
    def test_check_and_review_pin_live_base_tip_not_stale_base_ref_oid(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        _git(repo, "checkout", "main")
        _write(repo, "docs/base-advance.txt", "advance\n")
        new_base = _commit(repo, "advance main")
        _git(repo, "checkout", "feat")
        state = _pr_state(base_sha, head_sha)
        state["pr_view"]["12"]["baseRefOid"] = base_sha
        state["api"]["repos/owner/repo/git/ref/heads/main"] = {
            "object": {"sha": new_base}
        }
        h = Harness(tmp_path, repo, state)
        token, _ = _begin(h)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["head_sha"] == head_sha
        assert payload["base_sha"] == new_base
        assert payload["base_sha"] != base_sha
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        proc, payload = h.run(
            "review",
            "--token",
            token,
            "--pr",
            12,
            "--head",
            head_sha,
            "--base",
            new_base,
            "--verdict",
            "merge-ready",
            "--review-doc",
            str(review_doc),
        )
        assert proc.returncode == 0, proc.stderr
        assert payload["receipt"]["base_sha"] == new_base
        proc, payload = h.run("gate", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["base_sha"] == new_base
        assert payload["decision"] == "allow"


class TestJobStageUpdateAndParkedRefusal:
    def test_job_update_keeps_job_id_and_latest_stage(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        proc, created = h.run(
            "job",
            "--token",
            token,
            "--item",
            "issue:3",
            "--motion",
            "bugs",
            "--title",
            "T",
            "--opens-pr",
            "--stage",
            "planned",
            "--branch",
            "auto-mode/bugs-3",
            "--worktree",
            "/tmp/wt",
        )
        assert proc.returncode == 0, proc.stderr
        job_id = created["job_id"]
        proc, updated = h.run(
            "job",
            "--token",
            token,
            "--item",
            "issue:3",
            "--stage",
            "reviewed",
            "--pr",
            12,
            "--head",
            "a" * 40,
            "--base",
            "b" * 40,
            "--review-doc",
            "/tmp/review-issue-3.md",
        )
        assert proc.returncode == 0, proc.stderr
        assert updated["job_id"] == job_id
        assert updated["stage"] == "reviewed"
        proc, payload = h.run("select")
        assert proc.returncode == 0, proc.stderr
        assert payload["action"] == "resume"
        assert payload["job"]["job_id"] == job_id
        assert payload["job"]["stage"] == "reviewed"
        assert payload["job"]["pr"] == 12
        assert payload["job"]["review_doc"] == "/tmp/review-issue-3.md"

    def test_job_refuses_parked_unanswered_item_until_answered(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:5", "--motion", "bugs", "--title", "T"
        )
        assert proc.returncode == 0, proc.stderr
        job_id = payload["job_id"]
        proc, _ = h.run(
            "park",
            "--token",
            token,
            "--item",
            "issue:5",
            "--needs",
            "owner",
            "--tried",
            "t",
            "--recommendation",
            "r",
        )
        assert proc.returncode == 0, proc.stderr
        h.run("job-end", "--token", token, "--job", job_id, "--outcome", "parked")
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:5", "--motion", "bugs", "--title", "T"
        )
        assert proc.returncode == 1
        assert payload["reasons"] == ["parked_skip"]
        proc, _ = h.run("answer", "--item", "issue:5", "--text", "go ahead")
        assert proc.returncode == 0, proc.stderr
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:5", "--motion", "bugs", "--title", "T"
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)

    def test_open_job_stage_update_after_park_and_resume_succeeds(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:5", "--motion", "bugs",
            "--title", "T",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, _ = h.run(
            "park", "--token", token, "--item", "issue:5", "--needs", "owner",
            "--tried", "t", "--recommendation", "r",
        )
        assert proc.returncode == 0, proc.stderr
        proc, payload = h.run("select")
        assert proc.returncode == 0, proc.stderr
        assert payload["action"] == "none", payload
        assert payload["reason"] == "parked_skip", payload
        assert any(
            entry["item_key"] == "issue:5" and entry["reason"] == "parked_skip"
            for entry in payload["skipped"]
        ), payload
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:5", "--stage", "implemented"
        )
        assert proc.returncode == 1
        assert payload["reasons"] == ["parked_skip"]
        proc, _ = h.run("answer", "--item", "issue:5", "--text", "go ahead")
        assert proc.returncode == 0, proc.stderr
        proc, payload = h.run("select")
        assert proc.returncode == 0, proc.stderr
        assert payload["action"] == "resume"
        assert payload["job"]["item_key"] == "issue:5"
        assert payload["job"]["stage"] == "planned"
        assert payload["job"]["owner_answer"]["text"] == "go ahead"
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:5", "--stage", "implemented"
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["stage"] == "implemented"

    def test_round37_g_reviewed_stage_requires_review_doc(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        before = h.ledger_rows()
        base_args = (
            "job",
            "--token",
            token,
            "--item",
            "issue:6",
            "--motion",
            "bugs",
            "--title",
            "T",
            "--stage",
            "reviewed",
            "--pr",
            12,
            "--head",
            "a" * 40,
            "--base",
            "b" * 40,
        )
        for extra in ((), ("--review-doc", ""), ("--review-doc", "   ")):
            proc, payload = h.run(*base_args, *extra)
            assert proc.returncode == 2, (extra, proc.stdout, proc.stderr)
            assert payload["error"] == "usage", (extra, payload)
            assert h.ledger_rows() == before, extra
        proc, payload = h.run(
            *base_args,
            "--review-doc",
            "/tmp/review-issue-6.md",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["stage"] == "reviewed"
        job_rows = [
            row for row in h.ledger_rows() if row.get("event") == "job"
        ]
        assert job_rows[-1]["review_doc"] == "/tmp/review-issue-6.md"


class TestAlertsSecuritySourceCli:
    def _policy_alerts(self):
        return _policy_text(motions='["security"]', extra='security_source = "alerts"\n')

    def test_alerts_observation_selects_alert_from_both_endpoints(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path, self._policy_alerts())
        api = {
            "repos/owner/repo/dependabot/alerts?state=open&per_page=100&page=1": [
                {"id": 11, "number": 4, "security_advisory": {"summary": "Bump x"}}
            ],
            "repos/owner/repo/code-scanning/alerts?state=open&per_page=100&page=1": [
                {"id": 12, "number": 5, "rule": {"description": "SQL injection"}}
            ],
        }
        h = Harness(tmp_path, repo, _state(main_sha, api_extra=api))
        proc, payload = h.run("select")
        assert proc.returncode == 0, proc.stderr
        assert payload["action"] == "start"
        # alerts sort by source, then valid numeric number else id: code-scanning precedes dependabot
        assert payload["item"]["item_key"] == "security:alert:code-scanning:5"
        assert payload["item"]["motion"] == "security"
        assert payload["item"]["title"] == "SQL injection"
        joined = [" ".join(entry) for entry in h.gh_log()]
        assert any("dependabot/alerts" in entry for entry in joined)
        assert any("code-scanning/alerts" in entry for entry in joined)

    def test_second_alert_endpoint_failure_names_its_endpoint(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path, self._policy_alerts())
        api = {
            "repos/owner/repo/dependabot/alerts?state=open&per_page=100&page=1": [],
            "repos/owner/repo/code-scanning/alerts?state=open&per_page=100&page=1": {
                "__status__": 404
            },
        }
        h = Harness(tmp_path, repo, _state(main_sha, api_extra=api))
        proc, payload = h.run("select")
        assert proc.returncode == 3
        assert payload["error"] == "security_source_unreadable"
        assert "code-scanning" in payload["detail"]


class TestPaginationBounds:
    def test_issue_list_at_1000_limit_refuses_truncation(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        issues = [
            {"number": number, "title": "t", "labels": []}
            for number in range(1, 1001)
        ]
        h = Harness(tmp_path, repo, _state(main_sha, issue_list=issues))
        proc, payload = h.run("select")
        assert proc.returncode == 3
        assert payload["error"] == "gh_unreadable"
        assert "1000" in payload["detail"]

    def test_pr_list_at_1000_limit_refuses_truncation(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        first_page = [
            {
                "number": number,
                "title": "t",
                "author": {"login": "michael-wojcik"},
                "labels": [],
            }
            for number in range(1, 201)
        ]
        second_page = [
            {
                "number": number,
                "title": "t",
                "author": {"login": "michael-wojcik"},
                "labels": [],
            }
            for number in range(1, 1001)
        ]
        h = Harness(
            tmp_path,
            repo,
            _state(main_sha, pr_list=first_page, pr_list_1000=second_page),
        )
        proc, payload = h.run("select")
        assert proc.returncode == 3
        assert payload["error"] == "gh_unreadable"
        assert "1000" in payload["detail"]


class TestLivePolicyReadFailures:
    def test_live_policy_negative_shapes_fail_closed(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        good_text = _policy_text()
        cases = [
            {},
            {"sha": "z" * 40, "content": base64.b64encode(good_text.encode()).decode()},
            {"sha": "a" * 40, "content": 123},
            {"sha": "a" * 40, "content": "!!not-base64!!"},
            "not-a-dict",
        ]
        for contents in cases:
            state = _state(
                main_sha,
                api_extra={
                    f"repos/owner/repo/contents/.pact/auto-mode.toml?ref={main_sha}": contents
                },
            )
            h = Harness(tmp_path, repo, state)
            proc, payload = h.run("policy", policy_ref=False)
            assert proc.returncode == 3, (contents, proc.stdout, proc.stderr)
            assert payload["error"] == "policy_unreadable", contents

    def test_live_policy_encoding_none_is_policy_unreadable(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        contents = {"sha": "a" * 40, "encoding": "none", "content": ""}
        state = _state(
            main_sha,
            api_extra={
                f"repos/owner/repo/contents/.pact/auto-mode.toml?ref={main_sha}": contents
            },
        )
        h = Harness(tmp_path, repo, state)
        proc, payload = h.run("policy", policy_ref=False)
        assert proc.returncode == 3, (proc.stdout, proc.stderr)
        assert payload["error"] == "policy_unreadable"
        assert "encoding" in payload["detail"]
        assert "none" in payload["detail"]

    def test_live_policy_empty_base64_content_is_policy_malformed(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        contents = {"sha": "a" * 40, "encoding": "base64", "content": ""}
        state = _state(
            main_sha,
            api_extra={
                f"repos/owner/repo/contents/.pact/auto-mode.toml?ref={main_sha}": contents
            },
        )
        h = Harness(tmp_path, repo, state)
        proc, payload = h.run("policy", policy_ref=False)
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["policy_malformed"]


class TestDefaultStateRoot:
    def test_home_pinned_repo_key_shared_across_worktrees(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        home = tmp_path / "home"
        home.mkdir()
        expected = (
            home / ".claude" / "pact-auto-mode" / "github.com" / "owner" / "repo"
        )
        h = Harness(
            tmp_path, repo, _state(main_sha, api_extra=_live_policy_api(repo))
        )
        h.env["HOME"] = str(home)
        proc, payload = h.run("status", state_dir=False, policy_ref=False)
        assert proc.returncode == 0, proc.stderr
        assert payload["state_dir"] == str(expected)
        assert not expected.exists()
        proc, payload = h.run("begin", state_dir=False, policy_ref=False)
        assert proc.returncode == 0, proc.stderr
        assert (expected / "state.json").exists()
        wt = tmp_path / "wt"
        _git(repo, "worktree", "add", "-b", "wt", str(wt))
        h2 = Harness(
            tmp_path, wt, _state(main_sha, api_extra=_live_policy_api(repo))
        )
        h2.env["HOME"] = str(home)
        proc, payload = h2.run(
            "status", state_dir=False, policy_ref=False
        )
        assert proc.returncode == 0, proc.stderr
        assert payload["state_dir"] == str(expected)
        assert payload["lease"]["held"] is True


class TestCheckTimeout:
    def test_policy_check_timeout_records_fail_with_124(self, tmp_path):
        policy = _policy_text(
            checks='[[checks]]\nname = "slow"\nrun = "sleep 5"\ntimeout_seconds = 1\n'
        )
        repo, base_sha, head_sha = _feat_repo(tmp_path, policy_text=policy)
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 1
        assert payload["reasons"] == ["check_failed"]
        assert payload["checks"][0]["result"] == "fail"
        assert payload["checks"][0]["exit_code"] == 124
        receipts = [row for row in h.ledger_rows() if row["event"] == "receipt"]
        assert receipts and receipts[0]["result"] == "fail"

    def test_policy_check_timeout_kills_process_group_grandchildren(self, tmp_path):
        marker = tmp_path / "grandchild-ran"
        checks = (
            "[[checks]]\n"
            'name = "slow"\n'
            "run = '''\n"
            f"(sleep 2; touch '{marker}') & wait\n"
            "'''\n"
            "timeout_seconds = 1\n"
        )
        policy = _policy_text(checks=checks)
        repo, base_sha, head_sha = _feat_repo(tmp_path, policy_text=policy)
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 1
        assert payload["checks"][0]["result"] == "fail"
        assert payload["checks"][0]["exit_code"] == 124
        time.sleep(2.5)
        assert not marker.exists()

    def test_policy_check_timeout_bounded_with_setsid_escaped_grandchild(self, tmp_path):
        pid_file = tmp_path / "grandchild.pid"
        checks = (
            "[[checks]]\n"
            'name = "slow"\n'
            "run = '''\n"
            f"setsid sleep 20 & echo $! > '{pid_file}'; wait\n"
            "'''\n"
            "timeout_seconds = 1\n"
        )
        policy = _policy_text(checks=checks)
        repo, base_sha, head_sha = _feat_repo(tmp_path, policy_text=policy)
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        started = time.monotonic()
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        elapsed = time.monotonic() - started
        pid = int(pid_file.read_text(encoding="utf-8").strip())
        try:
            assert proc.returncode == 1
            assert payload["checks"][0]["result"] == "fail"
            assert payload["checks"][0]["exit_code"] == 124
            assert elapsed < 10.0, elapsed
        finally:
            try:
                os.kill(pid, 9)
            except ProcessLookupError:
                pass


class TestLedgerRowValidation:
    def test_empty_and_malformed_rows_are_ledger_corrupt(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        bad_lines = [
            '{"v":1,"event":"run","at":"2026-12-26T00:00:00Z"}\n\n',
            '{"v":1,"event":"run"}\n',
            "[1,2,3]\n",
            '{"v":2,"event":"run","at":"2026-12-26T00:00:00Z"}\n',
        ]
        for text in bad_lines:
            h = Harness(tmp_path, repo, _state(main_sha))
            h.state_dir.mkdir(parents=True, exist_ok=True)
            (h.state_dir / "ledger.jsonl").write_text(text, encoding="utf-8")
            proc, payload = h.run("status")
            assert proc.returncode == 3, text
            assert payload["error"] == "ledger_corrupt", text

    def test_unicode_line_separators_in_job_title_and_answer_round_trip(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path, _policy_text(motions='["bugs"]'))
        title = "fix bug\u2028second line"
        issue = {"number": 1, "title": title, "labels": [{"name": "bug"}]}
        h = Harness(tmp_path, repo, _state(main_sha, issue_list=[issue]))
        token, _ = _begin(h)
        proc, payload = h.run("select")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["item"]["title"] == title
        proc, payload = h.run(
            "job",
            "--token",
            token,
            "--item",
            "issue:1",
            "--motion",
            "bugs",
            "--title",
            title,
            "--opens-pr",
            "--stage",
            "planned",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run(
            "answer", "--item", "issue:1", "--text", "line one\u0085line two"
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        for subcommand in ("status", "select"):
            proc, payload = h.run(subcommand)
            assert proc.returncode == 0, (subcommand, proc.stdout, proc.stderr)
        ledger_text = (h.state_dir / "ledger.jsonl").read_text(encoding="utf-8")
        assert "\u2028" in ledger_text, ledger_text
        assert "\u0085" in ledger_text, ledger_text


class TestEncodingContract:
    def test_select_emits_ascii_json_for_lone_surrogate_title(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path, _policy_text(motions='["bugs"]'))
        title = "bad\ud800title"
        issue = {"number": 1, "title": title, "labels": [{"name": "bug"}]}
        h = Harness(tmp_path, repo, _state(main_sha, issue_list=[issue]))
        _begin(h)
        proc, payload = h.run("select")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload is not None
        assert payload["action"] == "start"
        assert payload["item"]["title"] == title
        assert proc.stdout.isascii()

    def test_answer_invalid_utf8_text_reports_state_unwritable(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path, _policy_text(motions='["bugs"]'))
        h = Harness(tmp_path, repo, _state(main_sha))
        h.state_dir.mkdir(parents=True, exist_ok=True)
        (h.state_dir / "ledger.jsonl").write_text(
            '{"v":1,"event":"park","at":"2026-12-26T12:00:00Z","item_key":"issue:1"}\n',
            encoding="utf-8",
        )
        proc, payload = h.run("answer", "--item", "issue:1", "--text", "bad\udcff")
        assert proc.returncode == 3, (proc.stdout, proc.stderr)
        assert payload is not None and payload["error"] == "state_unwritable"
        assert "encod" in payload["detail"]
        rows = h.ledger_rows()
        assert len(rows) == 1 and rows[0]["event"] == "park"


class TestReviewHeadPin:
    def _review_args(self, token, review_doc, *extra):
        return (
            "review",
            "--token",
            token,
            "--pr",
            12,
            "--verdict",
            "merge-ready",
            "--review-doc",
            str(review_doc),
            *extra,
        )

    def test_matching_head_and_base_records_receipt(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        proc, payload = h.run(
            *self._review_args(token, review_doc, "--head", head_sha, "--base", base_sha)
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["receipt"]["head_sha"] == head_sha
        assert payload["receipt"]["base_sha"] == base_sha
        receipts = [row for row in h.ledger_rows() if row["event"] == "receipt"]
        assert len(receipts) == 1
        assert receipts[0]["head_sha"] == head_sha
        assert receipts[0]["base_sha"] == base_sha

    def test_missing_base_is_usage_error(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        proc, payload = h.run(*self._review_args(token, review_doc, "--head", head_sha))
        assert proc.returncode == 2 and payload["error"] == "usage"
        assert not any(row["event"] == "receipt" for row in h.ledger_rows())

    def test_moved_head_is_denied_without_receipt(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        proc, payload = h.run(
            *self._review_args(
                token, review_doc, "--head", base_sha, "--base", base_sha
            )
        )
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["moved_head"]
        assert not any(row["event"] == "receipt" for row in h.ledger_rows())

    def test_moved_base_is_denied_without_receipt(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        _git(repo, "checkout", "main")
        _write(repo, "docs/base-advance.txt", "advance\n")
        new_base = _commit(repo, "advance main")
        _git(repo, "checkout", "feat")
        state = _pr_state(base_sha, head_sha)
        state["api"]["repos/owner/repo/git/ref/heads/main"] = {
            "object": {"sha": new_base}
        }
        h = Harness(tmp_path, repo, state)
        token, _ = _begin(h)
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        proc, payload = h.run(
            *self._review_args(token, review_doc, "--head", head_sha, "--base", base_sha)
        )
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["moved_base"]
        assert not any(row["event"] == "receipt" for row in h.ledger_rows())
        proc, payload = h.run(
            *self._review_args(token, review_doc, "--head", head_sha, "--base", new_base)
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["receipt"]["base_sha"] == new_base
        assert payload["receipt"]["head_sha"] == head_sha

    def test_head_is_required_and_must_be_full_sha(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        proc, payload = h.run(
            *self._review_args(token, review_doc, "--base", base_sha)
        )
        assert proc.returncode == 2 and payload["error"] == "usage"
        proc, payload = h.run(
            *self._review_args(
                token, review_doc, "--head", head_sha[:7], "--base", base_sha
            )
        )
        assert proc.returncode == 2 and payload["error"] == "usage"
        proc, payload = h.run(
            *self._review_args(
                token, review_doc, "--head", head_sha, "--base", base_sha[:7]
            )
        )
        assert proc.returncode == 2 and payload["error"] == "usage"
        assert not any(row["event"] == "receipt" for row in h.ledger_rows())


class TestSelectCarriesPlanAndAnswer:
    def test_started_item_exposes_previous_plan_path(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path, _policy_text(motions='["bugs"]'))
        issue = {"number": 1, "title": "Bug one", "labels": [{"name": "bug"}]}
        h = Harness(tmp_path, repo, _state(main_sha, issue_list=[issue]))
        token, _ = _begin(h)
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:1", "--motion", "bugs",
            "--title", "Bug one", "--plan-path", "/plans/first.md",
        )
        assert proc.returncode == 0, proc.stderr
        job_id = payload["job_id"]
        proc, payload = h.run(
            "job-end", "--token", token, "--job", job_id, "--outcome", "abandoned"
        )
        assert proc.returncode == 0
        proc, payload = h.run("select")
        assert proc.returncode == 0, proc.stderr
        assert payload["action"] == "start"
        assert payload["item"]["item_key"] == "issue:1"
        assert payload["item"]["plan_path"] == "/plans/first.md"

    def test_resume_job_view_carries_owner_answer(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path, _policy_text(motions='["bugs"]'))
        issue = {"number": 1, "title": "Bug one", "labels": [{"name": "bug"}]}
        h = Harness(tmp_path, repo, _state(main_sha, issue_list=[issue]))
        token, _ = _begin(h)
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:1", "--motion", "bugs",
            "--title", "Bug one",
        )
        assert proc.returncode == 0, proc.stderr
        proc, payload = h.run("select")
        assert payload["action"] == "resume"
        assert "owner_answer" not in payload["job"]
        proc, payload = h.run("answer", "--item", "issue:1", "--text", "go ahead")
        assert proc.returncode == 0
        proc, payload = h.run("select")
        assert payload["action"] == "resume"
        assert payload["job"]["owner_answer"]["text"] == "go ahead"
        assert payload["job"]["owner_answer"]["at"]


class TestNonDefaultBaseExclusion:
    def test_pr_with_non_default_base_is_skipped(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path, _policy_text(motions='["backlog"]'))
        pr = _open_pr_entry(8, "a" * 40, main_sha)
        pr["baseRefName"] = "release"
        h = Harness(tmp_path, repo, _state(main_sha, pr_list=[pr]))
        proc, payload = h.run("select")
        assert proc.returncode == 0, proc.stderr
        assert payload["action"] == "none"
        assert payload["item"] is None
        assert {"item_key": "pr:8", "motion": "backlog", "reason": "non_default_base"} in payload["skipped"]
        joined = [" ".join(entry) for entry in h.gh_log()]
        assert not any("/pulls/8/files" in entry for entry in joined)

    def test_pr_with_default_base_remains_selectable(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path, _policy_text(motions='["backlog"]'))
        pr = _open_pr_entry(8, "a" * 40, main_sha)
        api = {
            "repos/owner/repo/pulls/8/files?per_page=100&page=1": [
                {"filename": "src/a.txt"}
            ]
        }
        h = Harness(tmp_path, repo, _state(main_sha, pr_list=[pr], api_extra=api))
        proc, payload = h.run("select")
        assert proc.returncode == 0, proc.stderr
        assert payload["action"] == "start"
        assert payload["item"]["item_key"] == "pr:8"

    def test_stack_pr_with_non_default_base_is_skipped(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path, _policy_text(motions='["stack"]'))
        pr = _open_pr_entry(9, "b" * 40, main_sha)
        pr["baseRefName"] = "release"
        api = {
            "repos/owner/repo/pulls/9/files?per_page=100&page=1": [
                {"filename": "requirements.txt"}
            ]
        }
        h = Harness(tmp_path, repo, _state(main_sha, pr_list=[pr], api_extra=api))
        proc, payload = h.run("select")
        assert proc.returncode == 0, proc.stderr
        assert payload["action"] == "none"
        assert payload["item"] is None
        assert {
            "item_key": "pr:9",
            "motion": "stack",
            "reason": "non_default_base",
        } in payload["skipped"]


class TestCheckEnvironmentPins:
    def _env_policy(self, env_out):
        checks = (
            "[[checks]]\n"
            'name = "env"\n'
            "run = '''\n"
            f"printf '%s\\n' \"$PACT_AUTO_MODE_BASE_SHA\" \"$PACT_AUTO_MODE_HEAD_SHA\" > '{env_out}'\n"
            "'''\n"
        )
        return _policy_text(checks=checks)

    def _env_lines(self, env_out):
        return env_out.read_text(encoding="utf-8").splitlines()

    def test_pr_check_receives_live_base_tip_and_head(self, tmp_path):
        env_out = tmp_path / "check_env.txt"
        repo, base_sha, head_sha = _feat_repo(
            tmp_path, policy_text=self._env_policy(env_out)
        )
        _git(repo, "checkout", "main")
        _write(repo, "docs/base-advance.txt", "advance\n")
        new_base = _commit(repo, "advance main")
        _git(repo, "checkout", "feat")
        state = _pr_state(base_sha, head_sha)
        state["api"]["repos/owner/repo/git/ref/heads/main"] = {
            "object": {"sha": new_base}
        }
        h = Harness(tmp_path, repo, state)
        token, _ = _begin(h)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert self._env_lines(env_out) == [new_base, head_sha]

    def test_explicit_head_base_check_receives_both(self, tmp_path):
        env_out = tmp_path / "check_env.txt"
        repo, base_sha, head_sha = _feat_repo(
            tmp_path, policy_text=self._env_policy(env_out)
        )
        h = Harness(tmp_path, repo, _state(base_sha))
        token, _ = _begin(h)
        proc, payload = h.run(
            "check", "--token", token, "--head", head_sha, "--base", base_sha
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert self._env_lines(env_out) == [base_sha, head_sha]

    def test_main_check_receives_default_tip_for_both(self, tmp_path):
        env_out = tmp_path / "check_env.txt"
        repo, main_sha = _setup_repo(tmp_path, self._env_policy(env_out))
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        proc, payload = h.run("check", "--token", token, "--main")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert self._env_lines(env_out) == [main_sha, main_sha]


class TestJobCapTransitions:
    def _pr(self, number, main_sha):
        return {
            "number": number,
            "title": f"PR {number}",
            "author": {"login": "michael-wojcik"},
            "labels": [],
            "headRefOid": "a" * 40,
            "baseRefOid": main_sha,
            "headRefName": f"auto-mode/{number}",
            "baseRefName": "main",
        }

    def _seed_merged_pr(self, h, number=5):
        at = "2026-12-26T00:00:00Z"
        h.state_dir.mkdir(parents=True, exist_ok=True)
        rows = [
            {"v": 1, "event": "job", "at": at, "job_id": "j1", "item_key": f"pr:{number}",
             "motion": "backlog", "title": "T", "opens_pr": True, "stage": "reviewed", "pr": number},
            {"v": 1, "event": "job-end", "at": at, "job_id": "j1", "outcome": "merge-ready"},
        ]
        (h.state_dir / "ledger.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
        )

    def test_flipping_opens_pr_on_update_hits_cap(self, tmp_path):
        policy = _policy_text(open_pr_cap=1, motions='["bugs"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha, pr_list=[self._pr(5, main_sha)]))
        self._seed_merged_pr(h, 5)
        token, _ = _begin(h)
        proc, created = h.run(
            "job", "--token", token, "--item", "issue:2", "--motion", "bugs",
            "--title", "T2",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        job_id = created["job_id"]
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:2", "--stage", "implemented"
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:2", "--opens-pr"
        )
        assert proc.returncode == 1
        assert payload["reasons"] == ["cap_reached"]
        latest = [
            row for row in h.ledger_rows()
            if row.get("event") == "job" and row.get("job_id") == job_id
        ][-1]
        assert latest["opens_pr"] is False

    def test_attaching_pr_to_job_without_pr_checks_cap(self, tmp_path):
        policy = _policy_text(open_pr_cap=1, motions='["bugs"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        self._seed_merged_pr(h, 5)
        token, _ = _begin(h)
        proc, created = h.run(
            "job", "--token", token, "--item", "issue:2", "--motion", "bugs",
            "--title", "T2", "--opens-pr",
        )
        assert proc.returncode == 0, proc.stderr
        # Expose PR 5 only after creation so --opens-pr creation fits cap 1.
        h.set_state(_state(main_sha, pr_list=[self._pr(5, main_sha)]))
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:2", "--pr", 7
        )
        assert proc.returncode == 1
        assert payload["reasons"] == ["cap_reached"]

    def test_unchanged_opens_pr_and_pr_resume_update_allowed_at_cap(self, tmp_path):
        policy = _policy_text(open_pr_cap=2, motions='["bugs"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        pr5, pr7 = self._pr(5, main_sha), self._pr(7, main_sha)
        h = Harness(tmp_path, repo, _state(main_sha, pr_list=[pr5, pr7]))
        at = "2026-12-26T00:00:00Z"
        h.state_dir.mkdir(parents=True, exist_ok=True)
        rows = [
            {"v": 1, "event": "job", "at": at, "job_id": "j1", "item_key": "pr:5",
             "motion": "backlog", "title": "T", "opens_pr": True, "stage": "reviewed", "pr": 5},
            {"v": 1, "event": "job-end", "at": at, "job_id": "j1", "outcome": "merge-ready"},
            {"v": 1, "event": "job", "at": at, "job_id": "j2", "item_key": "issue:2",
             "motion": "bugs", "title": "T2", "opens_pr": True, "stage": "planned", "pr": 7},
        ]
        (h.state_dir / "ledger.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
        )
        token, _ = _begin(h)
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:2", "--stage", "implemented"
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["stage"] == "implemented"
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:2", "--pr", 7
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:2", "--pr", 9
        )
        assert proc.returncode == 1
        assert payload["reasons"] == ["cap_reached"]

    def test_pr_sourced_job_create_at_cap_is_denied(self, tmp_path):
        policy = _policy_text(open_pr_cap=1, motions='["backlog"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        prs = [self._pr(5, main_sha), self._pr(7, main_sha)]
        h = Harness(tmp_path, repo, _state(main_sha, pr_list=prs))
        self._seed_merged_pr(h, 5)
        token, _ = _begin(h)
        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:7", "--motion", "backlog",
            "--title", "PR 7", "--pr", 7, "--stage", "implemented",
        )
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["cap_reached"]
        assert not any(
            row.get("event") == "job" and row.get("item_key") == "pr:7"
            for row in h.ledger_rows()
        )

    def test_pr_sourced_job_create_below_cap_succeeds(self, tmp_path):
        policy = _policy_text(open_pr_cap=2, motions='["backlog"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        prs = [self._pr(5, main_sha), self._pr(7, main_sha)]
        h = Harness(tmp_path, repo, _state(main_sha, pr_list=prs))
        self._seed_merged_pr(h, 5)
        token, _ = _begin(h)
        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:7", "--motion", "backlog",
            "--title", "PR 7", "--pr", 7, "--stage", "implemented",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["job_id"]

    def test_reattaching_already_owned_pr_at_cap_is_allowed(self, tmp_path):
        policy = _policy_text(open_pr_cap=1, motions='["bugs"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha, pr_list=[self._pr(7, main_sha)]))
        at = "2026-12-26T00:00:00Z"
        h.state_dir.mkdir(parents=True, exist_ok=True)
        rows = [
            {"v": 1, "event": "job", "at": at, "job_id": "j1", "item_key": "issue:1",
             "motion": "bugs", "title": "T", "opens_pr": True, "stage": "reviewed", "pr": 7},
            {"v": 1, "event": "job-end", "at": at, "job_id": "j1", "outcome": "merge-ready"},
        ]
        (h.state_dir / "ledger.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
        )
        token, _ = _begin(h)
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:2", "--motion", "bugs",
            "--title", "T2", "--pr", 7,
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["job_id"]

    def test_job_opens_pr_with_pr_is_usage_error(self, tmp_path):
        policy = _policy_text(open_pr_cap=0, motions='["bugs"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:1", "--motion", "bugs",
            "--title", "T", "--opens-pr", "--pr", 5,
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload["error"] == "usage"
        assert "--opens-pr" in payload["detail"]
        assert "--pr" in payload["detail"]
        assert not any(
            row.get("event") == "job" for row in h.ledger_rows()
        )

    def test_job_pr_sourced_without_opens_pr_and_new_pr_without_pr_allowed(
        self, tmp_path
    ):
        policy = _policy_text(open_pr_cap=2, motions='["bugs", "backlog"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(
            tmp_path, repo, _state(main_sha, pr_list=[self._pr(7, main_sha)])
        )
        token, _ = _begin(h)
        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:7", "--motion", "backlog",
            "--title", "PR 7", "--pr", 7, "--stage", "implemented",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["opens_pr"] is False
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:1", "--motion", "bugs",
            "--title", "New PR", "--opens-pr",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["opens_pr"] is True


# ---------------------------------------------------------------------------
# Round-2 test pins: job updates, fetcher pagination/malformed responses,
# fail-closed fallbacks, fresh-worktree errors and missing-head refusals.
# ---------------------------------------------------------------------------


REAL_GIT = shutil.which("git")


def _install_git_wrapper(h, body):
    """Install a Python git shim first on the CLI's PATH; body may exit early."""
    script = (
        f"#!{PYTHON}\n"
        "import json, os, sys\n"
        f"REAL_GIT = {REAL_GIT!r}\n"
        f"LOG = {str(h.bin_dir / 'git_calls.jsonl')!r}\n"
        "args = sys.argv[1:]\n"
        "with open(LOG, 'a', encoding='utf-8') as fh:\n"
        "    fh.write(json.dumps(args) + '\\n')\n"
        + body
        + "os.execv(REAL_GIT, [REAL_GIT, *args])\n"
    )
    path = h.bin_dir / "git"
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)
    return path


def _git_wrapper_calls(h):
    log = h.bin_dir / "git_calls.jsonl"
    if not log.exists():
        return []
    return [
        json.loads(line)
        for line in log.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


class TestJobUpdateBranches:
    def test_update_persists_motion_title_opens_pr_branch_worktree_plan_path(
        self, tmp_path
    ):
        policy = _policy_text(motions='["bugs", "backlog"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        proc, created = h.run(
            "job", "--token", token, "--item", "issue:3", "--motion", "bugs",
            "--title", "First title", "--stage", "planned",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        job_id = created["job_id"]
        proc, updated = h.run(
            "job", "--token", token, "--item", "issue:3",
            "--motion", "backlog", "--title", "Second title",
            "--opens-pr", "--branch", "auto-mode/backlog-3",
            "--worktree", "/tmp/am-wt", "--plan-path", "/plans/issue-3.md",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert updated["job_id"] == job_id
        latest = [
            row for row in h.ledger_rows()
            if row.get("event") == "job" and row.get("job_id") == job_id
        ][-1]
        assert latest["motion"] == "backlog"
        assert latest["title"] == "Second title"
        assert latest["opens_pr"] is True
        assert latest["branch"] == "auto-mode/backlog-3"
        assert latest["worktree"] == "/tmp/am-wt"
        assert latest["plan_path"] == "/plans/issue-3.md"
        proc, payload = h.run("select")
        assert proc.returncode == 0, proc.stderr
        assert payload["action"] == "resume"
        job = payload["job"]
        assert job["plan_path"] == "/plans/issue-3.md"
        assert job["branch"] == "auto-mode/backlog-3"
        assert job["worktree"] == "/tmp/am-wt"
        assert job["motion"] == "backlog"
        assert job["title"] == "Second title"
        assert job["opens_pr"] is True

    def test_job_update_rejects_empty_fields_and_keeps_recorded_values(
        self, tmp_path
    ):
        policy = _policy_text(motions='["bugs"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        proc, created = h.run(
            "job", "--token", token, "--item", "issue:3", "--motion", "bugs",
            "--title", "First title", "--branch", "auto-mode/bugs-3",
            "--worktree", "/tmp/am-wt", "--plan-path", "/plans/issue-3.md",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        job_id = created["job_id"]
        before = h.ledger_rows()
        for option in ("--title", "--branch", "--worktree", "--plan-path"):
            for value in ("", "   "):
                proc, payload = h.run(
                    "job", "--token", token, "--item", "issue:3",
                    option, value,
                )
                assert proc.returncode == 2, (
                    option,
                    value,
                    proc.stdout,
                    proc.stderr,
                )
                assert payload["error"] == "usage"
                assert option in payload["detail"]
                assert h.ledger_rows() == before, (option, value)
        latest = [
            row for row in h.ledger_rows()
            if row.get("event") == "job" and row.get("job_id") == job_id
        ][-1]
        assert latest["title"] == "First title"
        assert latest["branch"] == "auto-mode/bugs-3"
        assert latest["worktree"] == "/tmp/am-wt"
        assert latest["plan_path"] == "/plans/issue-3.md"

    def test_job_create_rejects_empty_fields_and_writes_no_ledger_row(
        self, tmp_path
    ):
        policy = _policy_text(motions='["bugs"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        before = h.ledger_rows()
        for option in ("--title", "--branch", "--worktree", "--plan-path"):
            for value in ("", "   "):
                proc, payload = h.run(
                    "job", "--token", token, "--item", "issue:4",
                    "--motion", "bugs", "--title", "Title",
                    option, value,
                )
                assert proc.returncode == 2, (
                    option,
                    value,
                    proc.stdout,
                    proc.stderr,
                )
                assert payload["error"] == "usage"
                assert option in payload["detail"]
                assert h.ledger_rows() == before, (option, value)

    def test_empty_state_dir_and_policy_ref_are_usage_errors(self, tmp_path):
        policy = _policy_text()
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        for option in ("--state-dir", "--policy-ref"):
            for value in ("", "   "):
                argv = [
                    PYTHON,
                    str(SCRIPT),
                    "policy",
                    "--repo",
                    str(repo),
                    "--state-dir",
                    str(h.state_dir),
                    "--policy-ref",
                    "main",
                ]
                argv[argv.index(option) + 1] = value
                proc = subprocess.run(
                    argv,
                    capture_output=True,
                    text=True,
                    env=h.env,
                    timeout=90,
                    cwd=str(repo),
                )
                assert proc.returncode == 2, (
                    option,
                    value,
                    proc.stdout,
                    proc.stderr,
                )
                payload = json.loads(proc.stdout)
                assert payload["error"] == "usage"
                assert option in payload["detail"]


class TestFetcherPaginationAndMalformed:
    @staticmethod
    def _completed(name, conclusion, ident):
        return {
            "name": name,
            "status": "completed",
            "conclusion": conclusion,
            "completed_at": "2026-12-26T00:00:00Z",
            "id": ident,
        }

    def test_check_runs_pagination_reads_page_two(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        root = f"repos/owner/repo/commits/{main_sha}/check-runs?per_page=100"
        api = {
            f"{root}&page=1": {
                "total_count": 2,
                "check_runs": [self._completed("ci", "success", 1)],
            },
            f"{root}&page=2": {
                "total_count": 2,
                "check_runs": [self._completed("release", "failure", 2)],
            },
        }
        h = Harness(tmp_path, repo, _state(main_sha, api_extra=api))
        proc, payload = h.run("status")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["main_health"]["check_runs"] == "red"
        assert payload["main_health"]["failing_checks"] == ["release"]
        joined = [" ".join(entry) for entry in h.gh_log()]
        assert any("check-runs?per_page=100&page=2" in entry for entry in joined)

    def test_check_runs_malformed_responses_fail_closed(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        path = f"repos/owner/repo/commits/{main_sha}/check-runs?per_page=100&page=1"
        for shaped in ([], {"total_count": 3}):
            h = Harness(tmp_path, repo, _state(main_sha, api_extra={path: shaped}))
            proc, payload = h.run("status")
            assert proc.returncode == 3, (shaped, proc.stdout, proc.stderr)
            assert payload["error"] == "main_health_unreadable"

    def test_check_runs_pagination_overflow_fails_closed(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        root = f"repos/owner/repo/commits/{main_sha}/check-runs?per_page=100"
        api = {
            f"{root}&page={page}": {
                "total_count": 2000,
                "check_runs": [
                    self._completed(f"check-{page}-{i}", "success", page * 100 + i)
                    for i in range(100)
                ],
            }
            for page in range(1, 11)
        }
        h = Harness(tmp_path, repo, _state(main_sha, api_extra=api))
        proc, payload = h.run("status")
        assert proc.returncode == 3, (proc.stdout, proc.stderr)
        assert payload["error"] == "main_health_unreadable"
        assert "10 pages" in payload["detail"]

    def test_pr_files_pagination_reads_page_two(self, tmp_path):
        policy = _policy_text(motions='["stack"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        pr = _open_pr_entry(8, "a" * 40, main_sha)
        root = "repos/owner/repo/pulls/8/files?per_page=100"
        page1 = [{"filename": f"requirements-{i}.txt"} for i in range(100)]
        api = {
            f"{root}&page=1": page1,
            f"{root}&page=2": [{"filename": "src/a.txt"}],
        }
        h = Harness(tmp_path, repo, _state(main_sha, pr_list=[pr], api_extra=api))
        proc, payload = h.run("select")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["action"] == "none"
        assert payload["item"] is None
        joined = [" ".join(entry) for entry in h.gh_log()]
        assert any("pulls/8/files?per_page=100&page=2" in entry for entry in joined)

    def test_pr_files_malformed_response_fails_closed(self, tmp_path):
        policy = _policy_text(motions='["stack"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        pr = _open_pr_entry(8, "a" * 40, main_sha)
        api = {"repos/owner/repo/pulls/8/files?per_page=100&page=1": {"not": "a-list"}}
        h = Harness(tmp_path, repo, _state(main_sha, pr_list=[pr], api_extra=api))
        proc, payload = h.run("select")
        assert proc.returncode == 3, (proc.stdout, proc.stderr)
        assert payload["error"] == "gh_unreadable"
        assert "not a list" in payload["detail"]

    def test_pr_files_malformed_entries_fail_closed(self, tmp_path):
        policy = _policy_text(motions='["stack"]')
        cases = (
            ["bad-entry"],
            [{"filename": "requirements.txt"}, "bad-entry"],
            [{"not_filename": 1}],
            [{"filename": 7}],
        )
        for index, entries in enumerate(cases):
            case = tmp_path / f"case-{index}"
            repo, main_sha = _setup_repo(case, policy)
            pr = _open_pr_entry(8, "a" * 40, main_sha)
            api = {"repos/owner/repo/pulls/8/files?per_page=100&page=1": entries}
            h = Harness(case, repo, _state(main_sha, pr_list=[pr], api_extra=api))
            proc, payload = h.run("select")
            assert proc.returncode == 3, (entries, proc.stdout, proc.stderr)
            assert payload["error"] == "gh_unreadable"
            assert "malformed" in payload["detail"]

    def test_pr_files_pagination_overflow_fails_closed(self, tmp_path):
        policy = _policy_text(motions='["stack"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        pr = _open_pr_entry(8, "a" * 40, main_sha)
        root = "repos/owner/repo/pulls/8/files?per_page=100"
        api = {
            f"{root}&page={page}": [
                {"filename": f"requirements-{page}-{i}.txt"} for i in range(100)
            ]
            for page in range(1, 11)
        }
        h = Harness(tmp_path, repo, _state(main_sha, pr_list=[pr], api_extra=api))
        proc, payload = h.run("select")
        assert proc.returncode == 3, (proc.stdout, proc.stderr)
        assert payload["error"] == "gh_unreadable"
        assert "10 pages" in payload["detail"]

    def _alerts_policy(self):
        return _policy_text(
            motions='["security"]', extra='security_source = "alerts"\n'
        )

    @staticmethod
    def _dependabot(number, ident):
        return {
            "id": ident,
            "number": number,
            "security_advisory": {"summary": f"alert {number}"},
        }

    def test_alert_pagination_reads_page_two(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path, self._alerts_policy())
        dep = "repos/owner/repo/dependabot/alerts?state=open&per_page=100"
        api = {
            f"{dep}&page=1": [self._dependabot(100 + i, 100 + i) for i in range(100)],
            f"{dep}&page=2": [self._dependabot(1, 999)],
            "repos/owner/repo/code-scanning/alerts?state=open&per_page=100&page=1": [],
        }
        h = Harness(tmp_path, repo, _state(main_sha, api_extra=api))
        proc, payload = h.run("select")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["item"]["item_key"] == "security:alert:dependabot:1"
        assert payload["item"]["title"] == "alert 1"
        joined = [" ".join(entry) for entry in h.gh_log()]
        assert any(
            "dependabot/alerts?state=open&per_page=100&page=2" in entry
            for entry in joined
        )

    def test_alert_malformed_responses_fail_closed(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path, self._alerts_policy())
        dep = "repos/owner/repo/dependabot/alerts?state=open&per_page=100&page=1"
        for shaped in ({"not": "list"}, ["not-an-object"], [{"title": "no id"}]):
            h = Harness(
                tmp_path, repo, _state(main_sha, api_extra={dep: shaped})
            )
            proc, payload = h.run("select")
            assert proc.returncode == 3, (shaped, proc.stdout, proc.stderr)
            assert payload["error"] == "security_source_unreadable"
            assert "dependabot/alerts" in payload["detail"]

    def test_alert_pagination_overflow_fails_closed(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path, self._alerts_policy())
        dep = "repos/owner/repo/dependabot/alerts?state=open&per_page=100"
        api = {
            f"{dep}&page={page}": [
                self._dependabot(i, page * 100 + i) for i in range(100)
            ]
            for page in range(1, 11)
        }
        h = Harness(tmp_path, repo, _state(main_sha, api_extra=api))
        proc, payload = h.run("select")
        assert proc.returncode == 3, (proc.stdout, proc.stderr)
        assert payload["error"] == "security_source_unreadable"
        assert "10 pages" in payload["detail"]


class TestFailClosedFallbacks:
    def test_state_root_falls_back_to_origin_remote_when_gh_repo_view_fails(
        self, tmp_path
    ):
        repo, main_sha = _setup_repo(tmp_path)
        _git(repo, "remote", "add", "origin", "git@github.com:owner/repo.git")
        home = tmp_path / "home"
        home.mkdir()
        expected = home / ".claude" / "pact-auto-mode" / "github.com" / "owner" / "repo"
        h = Harness(tmp_path, repo, _state(main_sha, fail_substrings=["repo view"]))
        h.env["HOME"] = str(home)
        expected.mkdir(parents=True, exist_ok=True)
        (expected / "ledger.jsonl").write_text(
            json.dumps(
                {
                    "v": 1,
                    "event": "park",
                    "item_key": "issue:1",
                    "at": "2026-12-26T00:00:00Z",
                }
            )
            + "\n",
            encoding="utf-8",
        )
        proc, payload = h.run(
            "answer", "--item", "issue:1", "--text", "proceed",
            state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["item_key"] == "issue:1"
        rows = [
            json.loads(line)
            for line in (expected / "ledger.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert any(row.get("event") == "answer" for row in rows), rows

    def test_state_root_without_gh_and_without_origin_exits_3(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        home = tmp_path / "home"
        home.mkdir()
        h = Harness(tmp_path, repo, _state(main_sha, fail_substrings=["repo view"]))
        h.env["HOME"] = str(home)
        proc, payload = h.run(
            "answer", "--item", "issue:1", "--text", "proceed",
            state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 3, (proc.stdout, proc.stderr)
        assert payload["error"] == "gh_unreadable"
        assert "cannot determine repository identity" in payload["detail"]
        assert not home.joinpath(".claude").exists()

    def test_state_root_with_invalid_remote_host_exits_3(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        _git(repo, "remote", "add", "origin", "https://bad_host/owner/repo.git")
        home = tmp_path / "home"
        home.mkdir()
        h = Harness(tmp_path, repo, _state(main_sha, fail_substrings=["repo view"]))
        h.env["HOME"] = str(home)
        proc, payload = h.run(
            "answer", "--item", "issue:1", "--text", "proceed",
            state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 3, (proc.stdout, proc.stderr)
        assert payload["error"] == "gh_unreadable"
        assert "invalid repository host" in payload["detail"]

    def test_ensure_commit_ref_name_fetch_fallback_succeeds(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        remote = tmp_path / "remote.git"
        subprocess.run(
            ["git", "init", "--bare", str(remote)], check=True, capture_output=True
        )
        _git(repo, "remote", "add", "origin", str(remote))
        _git(repo, "push", "origin", "main", "feat")
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        proc, _ = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        proc, _ = h.run(
            "review", "--token", token, "--pr", 12, "--head", head_sha,
            "--base", base_sha,
            "--verdict", "merge-ready", "--review-doc", str(review_doc),
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)

        other = tmp_path / "other"
        subprocess.run(
            ["git", "clone", "-b", "main", str(remote), str(other)],
            check=True,
            capture_output=True,
        )
        _git(other, "config", "user.name", "Other")
        _git(other, "config", "user.email", "other@example.com")
        _write(other, "docs/base.txt", "new base\n")
        new_base = _commit(other, "advance main")
        _git(other, "push", "origin", "main")
        assert (
            _git(repo, "cat-file", "-e", f"{new_base}^{{commit}}", check=False).returncode
            != 0
        )

        _install_git_wrapper(
            h,
            "if 'fetch' in args and any(len(a) == 40 and "
            "all(c in '0123456789abcdef' for c in a) for a in args):\n"
            "    sys.stderr.write('injected sha fetch refusal\\n')\n"
            "    sys.exit(1)\n",
        )
        state = _pr_state(base_sha, head_sha)
        state["api"]["repos/owner/repo/git/ref/heads/main"] = {
            "object": {"sha": new_base}
        }
        h.set_state(state)
        proc, payload = h.run("gate", "--token", token, "--pr", 12)
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["decision"] == "deny"
        assert "moved_base" in payload["reasons"]
        assert (
            _git(repo, "cat-file", "-e", f"{new_base}^{{commit}}", check=False).returncode
            == 0
        )
        calls = _git_wrapper_calls(h)
        assert any("fetch" in call and new_base in call for call in calls)
        assert any("fetch" in call and "main" in call for call in calls)

    def test_begin_holder_falls_back_to_getpass_when_gh_user_fails(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha, fail_substrings=["api user"]))
        h.env["LOGNAME"] = "fallback-login"
        h.env["USER"] = "fallback-user"
        token, payload = _begin(h)
        assert payload["holder"] == "fallback-login"
        runs = [row for row in h.ledger_rows() if row["event"] == "run"]
        assert runs and runs[0]["holder"] == "fallback-login"

    def test_diff_command_failure_fails_closed_as_boundary_unclassified(
        self, tmp_path
    ):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        _install_git_wrapper(
            h,
            "if 'diff' in args and '--raw' in args:\n"
            "    sys.stderr.write('injected diff failure\\n')\n"
            "    sys.exit(1)\n",
        )
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["boundary:unclassified"]
        assert not any(row["event"] == "receipt" for row in h.ledger_rows())


class TestFreshWorktreeErrorsAndMissingHead:
    def test_worktree_add_failure_exits_3_ref_unreadable(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        _install_git_wrapper(
            h,
            "if 'worktree' in args and 'add' in args:\n"
            "    sys.stderr.write('injected worktree add failure\\n')\n"
            "    sys.exit(1)\n",
        )
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 3, (proc.stdout, proc.stderr)
        assert payload["error"] == "ref_unreadable"
        assert "git worktree add failed" in payload["detail"]
        assert not any(row["event"] == "receipt" for row in h.ledger_rows())
        assert _git_out(repo, "worktree", "list", "--porcelain").count("worktree ") == 1

    def test_venv_symlink_collision_in_fresh_worktree_exits_3(self, tmp_path):
        policy = _policy_text(
            checks='[[checks]]\nname = "ok"\nrun = "true"\npaths = ["src/**"]\n'
        )
        repo, _ = _setup_repo(tmp_path, policy)
        _write(repo, ".venv/keep", "x\n")
        base_sha = _commit(repo, "track venv dir")
        _git(repo, "checkout", "-b", "feat")
        _write(repo, "src/a.txt", "hello\n")
        head_sha = _commit(repo, "feature change")
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 3, (proc.stdout, proc.stderr)
        assert payload["error"] == "ref_unreadable"
        assert "cannot link .venv into check worktree" in payload["detail"]
        assert not any(row["event"] == "receipt" for row in h.ledger_rows())
        assert _git_out(repo, "worktree", "list", "--porcelain").count("worktree ") == 1

    def test_fresh_worktree_cleanup_errors_are_swallowed(self, tmp_path, monkeypatch):
        import auto_mode

        repo, main_sha = _setup_repo(tmp_path)
        real_git = auto_mode._git
        calls = []

        def fake_git(repo_path, args, **kwargs):
            calls.append(list(args))
            if "remove" in args or "prune" in args:
                raise auto_mode.FactError("ref_unreadable", "injected cleanup failure")
            return real_git(repo_path, args, **kwargs)

        monkeypatch.setattr(auto_mode, "_git", fake_git)
        monkeypatch.setattr(auto_mode, "_main_checkout_root", lambda p: None)

        class Ctx:
            pass

        ctx = Ctx()
        ctx.repo = repo
        results = auto_mode._run_checks_in_fresh_worktree(
            ctx,
            main_sha,
            [{"name": "ok", "run": "true", "timeout_seconds": 10}],
            main_sha,
        )
        assert [entry["result"] for entry in results] == ["pass"]
        assert any("remove" in args for args in calls)
        assert any("prune" in args for args in calls)
        _git(repo, "worktree", "prune")

    def test_check_refuses_missing_local_head_exit_3(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        missing = "c" * 40
        h = Harness(tmp_path, repo, _pr_state(base_sha, missing))
        token, _ = _begin(h)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 3, (proc.stdout, proc.stderr)
        assert payload["error"] == "ref_unreadable"
        assert "not available locally" in payload["detail"]
        proc, payload = h.run(
            "check", "--token", token, "--head", missing, "--base", base_sha
        )
        assert proc.returncode == 3, (proc.stdout, proc.stderr)
        assert payload["error"] == "ref_unreadable"
        assert "not available locally" in payload["detail"]
        assert not any(row["event"] == "receipt" for row in h.ledger_rows())

    def test_check_refuses_missing_base_commit_exit_3(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(base_sha))
        token, _ = _begin(h)
        proc, payload = h.run(
            "check", "--token", token, "--head", head_sha, "--base", "d" * 40
        )
        assert proc.returncode == 3, (proc.stdout, proc.stderr)
        assert payload["error"] == "ref_unreadable"
        assert not any(row["event"] == "receipt" for row in h.ledger_rows())


class TestRound38CRoundRemediationCli:
    def test_round38_c_job_creation_validation_before_state_refresh(
        self, tmp_path
    ):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        state_path = h.state_dir / "state.json"
        before_bytes = state_path.read_bytes()
        before_inode = state_path.stat().st_ino
        before_rows = h.ledger_rows()
        for extra in (("--title", "T"), ("--motion", "bugs")):
            proc, payload = h.run(
                "job", "--token", token, "--item", "issue:7", *extra
            )
            assert proc.returncode == 2, (
                extra,
                proc.stdout,
                proc.stderr,
            )
            assert payload["error"] == "usage", (extra, payload)
            assert state_path.read_bytes() == before_bytes, extra
            assert state_path.stat().st_ino == before_inode, extra
            assert h.ledger_rows() == before_rows, extra
        proc, payload = h.run(
            "job",
            "--token",
            token,
            "--item",
            "issue:7",
            "--motion",
            "bugs",
            "--title",
            "T",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["job_id"]
        assert payload["stage"] == "planned"

    def test_round38_c_review_doc_validation_before_side_effects(
        self, tmp_path
    ):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        state_path = h.state_dir / "state.json"
        before_bytes = state_path.read_bytes()
        before_inode = state_path.stat().st_ino
        before_rows = h.ledger_rows()
        before_gh_log = list(h.gh_log())
        base_review = (
            "review",
            "--token",
            token,
            "--pr",
            12,
            "--verdict",
            "merge-ready",
            "--head",
            "a" * 40,
            "--base",
            "b" * 40,
        )
        for review_doc in ("", "   "):
            proc, payload = h.run(
                *base_review,
                "--review-doc",
                review_doc,
                policy_ref="no-such-policy-ref",
            )
            assert proc.returncode == 2, (
                review_doc,
                proc.stdout,
                proc.stderr,
            )
            assert payload["error"] == "usage", (review_doc, payload)
            assert state_path.read_bytes() == before_bytes, review_doc
            assert state_path.stat().st_ino == before_inode, review_doc
            assert h.ledger_rows() == before_rows, review_doc
            assert h.gh_log() == before_gh_log, review_doc
        proc, payload = h.run(
            *base_review,
            policy_ref="no-such-policy-ref",
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload["error"] == "usage", payload
        assert state_path.read_bytes() == before_bytes
        assert state_path.stat().st_ino == before_inode
        assert h.ledger_rows() == before_rows
        assert h.gh_log() == before_gh_log


class TestRound40OpenPrUpdateGuard:
    def _seed_job(self, h, **fields):
        at = "2026-12-26T06:00:00Z"
        h.state_dir.mkdir(parents=True, exist_ok=True)
        row = {
            "v": 1,
            "event": "job",
            "at": at,
            "job_id": "j1",
            "item_key": "pr:5",
            "motion": "backlog",
            "title": "PR 5",
            "opens_pr": False,
            "stage": "implemented",
            "pr": 5,
        }
        row.update(fields)
        path = h.state_dir / "ledger.jsonl"
        existing = path.read_text(encoding="utf-8") if path.exists() else ""
        path.write_text(
            existing + json.dumps(row) + "\n", encoding="utf-8"
        )
        return row

    def test_job_update_rejects_opens_pr_on_pr_attached_job(self, tmp_path):
        policy = _policy_text(open_pr_cap=2, motions='["bugs", "backlog"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        self._seed_job(h, item_key="pr:5", pr=5, opens_pr=False)
        token, _ = _begin(h)
        before = h.ledger_rows()
        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:5", "--opens-pr"
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload["error"] == "usage", payload
        assert "--opens-pr" in payload["detail"]
        assert h.ledger_rows() == before

        # item_key pr: prefix is PR-attached evidence even without a pr value.
        h2_dir = tmp_path / "prefix"
        repo2, main_sha2 = _setup_repo(h2_dir, policy)
        h2 = Harness(h2_dir, repo2, _state(main_sha2))
        self._seed_job(
            h2,
            job_id="j2",
            item_key="pr:7",
            pr=None,
            opens_pr=False,
        )
        token2, _ = _begin(h2)
        before2 = h2.ledger_rows()
        proc, payload = h2.run(
            "job", "--token", token2, "--item", "pr:7", "--opens-pr"
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload["error"] == "usage", payload
        assert "--opens-pr" in payload["detail"]
        assert h2.ledger_rows() == before2

    def test_job_update_rejects_no_opens_pr_on_new_pr_job_without_pr(
        self, tmp_path
    ):
        policy = _policy_text(open_pr_cap=2, motions='["bugs"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        proc, created = h.run(
            "job", "--token", token, "--item", "issue:9", "--motion", "bugs",
            "--title", "New PR", "--opens-pr",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        job_id = created["job_id"]
        assert created["opens_pr"] is True
        before = h.ledger_rows()
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:9", "--no-opens-pr"
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload["error"] == "usage", payload
        assert "--no-opens-pr" in payload["detail"]
        assert h.ledger_rows() == before
        latest = [
            row
            for row in h.ledger_rows()
            if row.get("event") == "job" and row.get("job_id") == job_id
        ][-1]
        assert latest["opens_pr"] is True
        assert latest["pr"] is None

    def test_job_update_without_opens_pr_flags_changes_stage_only(
        self, tmp_path
    ):
        policy = _policy_text(open_pr_cap=2, motions='["bugs", "backlog"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        self._seed_job(h, item_key="pr:5", pr=5, opens_pr=False)
        token, _ = _begin(h)
        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:5",
            "--stage", "reviewed", "--pr", "5",
            "--head", "a" * 40, "--base", main_sha,
            "--review-doc", "docs/review.md",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["stage"] == "reviewed"
        assert payload["opens_pr"] is False

        proc, created = h.run(
            "job", "--token", token, "--item", "issue:9", "--motion", "bugs",
            "--title", "New PR", "--opens-pr",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert created["opens_pr"] is True
        proc, updated = h.run(
            "job", "--token", token, "--item", "issue:9",
            "--stage", "implemented",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert updated["stage"] == "implemented"
        assert updated["opens_pr"] is True
        latest = [
            row
            for row in h.ledger_rows()
            if row.get("event") == "job"
            and row.get("job_id") == created["job_id"]
        ][-1]
        assert latest["opens_pr"] is True
        assert latest["pr"] is None


class TestRound40DOpenPrUpdateGuardEdges:
    def _seed_job(self, h, **fields):
        at = "2026-12-26T06:00:00Z"
        h.state_dir.mkdir(parents=True, exist_ok=True)
        row = {
            "v": 1,
            "event": "job",
            "at": at,
            "job_id": "j1",
            "item_key": "pr:5",
            "motion": "backlog",
            "title": "PR 5",
            "opens_pr": False,
            "stage": "implemented",
            "pr": 5,
        }
        row.update(fields)
        path = h.state_dir / "ledger.jsonl"
        existing = path.read_text(encoding="utf-8") if path.exists() else ""
        path.write_text(
            existing + json.dumps(row) + "\n", encoding="utf-8"
        )
        return row

    def test_opens_pr_rejected_when_existing_job_has_recorded_pr(
        self, tmp_path
    ):
        policy = _policy_text(open_pr_cap=2, motions='["bugs", "backlog"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        self._seed_job(h, item_key="issue:3", pr=5, opens_pr=False)
        token, _ = _begin(h)
        before = h.ledger_rows()
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:3", "--opens-pr"
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload["error"] == "usage", payload
        assert "--opens-pr" in payload["detail"]
        assert h.ledger_rows() == before

    def test_valid_update_flows_preserve_opens_pr_invariant(self, tmp_path):
        policy = _policy_text(open_pr_cap=2, motions='["bugs", "backlog"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        self._seed_job(h, item_key="pr:5", pr=5, opens_pr=False)
        token, _ = _begin(h)
        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:5", "--no-opens-pr"
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["opens_pr"] is False
        latest = [
            row
            for row in h.ledger_rows()
            if row.get("event") == "job" and row.get("job_id") == "j1"
        ][-1]
        assert latest["pr"] == 5
        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:5",
            "--stage", "reviewed", "--pr", "5",
            "--head", "a" * 40, "--base", main_sha,
            "--review-doc", "docs/review.md",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["opens_pr"] is False
        proc, created = h.run(
            "job", "--token", token, "--item", "issue:9", "--motion", "bugs",
            "--title", "New PR", "--opens-pr",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert created["opens_pr"] is True
        created_row = [
            row
            for row in h.ledger_rows()
            if row.get("event") == "job"
            and row.get("job_id") == created["job_id"]
        ][-1]
        assert created_row["pr"] is None
        before_rejected = h.ledger_rows()
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:9", "--opens-pr"
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload["error"] == "usage", payload
        assert "--opens-pr" in payload["detail"], payload
        assert h.ledger_rows() == before_rejected
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:9", "--opens-pr",
            "--pr", "5",
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload["error"] == "usage", payload


class TestRound41BlankTitleOrdering:
    def test_blank_title_with_bad_policy_ref_checks_policy_first(
        self, tmp_path
    ):
        policy = _policy_text(open_pr_cap=2, motions='["bugs"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        proc, payload = h.run(
            "job", "--token", "dummy", "--item", "issue:1",
            "--motion", "bugs", "--title", "   ",
            policy_ref="no-such-ref",
        )
        assert proc.returncode == 3, (proc.stdout, proc.stderr)
        assert payload["error"] == "policy_unreadable", payload

    def test_blank_title_with_valid_policy_exits_usage(self, tmp_path):
        policy = _policy_text(open_pr_cap=2, motions='["bugs"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        before = h.ledger_rows()
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:1",
            "--motion", "bugs", "--title", "   ",
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload["error"] == "usage", payload
        assert "--title" in payload["detail"]
        assert h.ledger_rows() == before

    def test_missing_title_or_motion_ordering_unchanged(self, tmp_path):
        policy = _policy_text(open_pr_cap=2, motions='["bugs"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        for args in (
            [
                "job", "--token", "dummy", "--item", "issue:1",
                "--motion", "bugs",
            ],
            ["job", "--token", "dummy", "--item", "issue:1", "--title", "X"],
        ):
            proc, payload = h.run(*args, policy_ref="no-such-ref")
            assert proc.returncode == 3, (args, proc.stdout, proc.stderr)
            assert payload["error"] == "policy_unreadable", payload

    def test_existing_job_update_blank_title_still_usage(self, tmp_path):
        policy = _policy_text(open_pr_cap=2, motions='["bugs", "backlog"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        h.state_dir.mkdir(parents=True, exist_ok=True)
        row = {
            "v": 1,
            "event": "job",
            "at": "2026-12-26T06:00:00Z",
            "job_id": "j1",
            "item_key": "issue:5",
            "motion": "bugs",
            "title": "Existing",
            "opens_pr": True,
            "stage": "implemented",
            "pr": None,
        }
        (h.state_dir / "ledger.jsonl").write_text(
            json.dumps(row) + "\n", encoding="utf-8"
        )
        token, _ = _begin(h)
        before = h.ledger_rows()
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:5", "--title", "  "
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload["error"] == "usage", payload
        assert "--title" in payload["detail"]
        assert h.ledger_rows() == before


class TestRound41FBlankTitleOrderingEdges:
    def test_blank_title_after_lease_check_on_bad_token(self, tmp_path):
        policy = _policy_text(open_pr_cap=2, motions='["bugs"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        proc, payload = h.run(
            "job", "--token", "bad", "--item", "issue:1",
            "--motion", "bugs", "--title", "   ",
        )
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["lease_lost"]
        assert token

    def test_blank_title_bad_policy_ref_on_existing_job_checks_policy_first(
        self, tmp_path
    ):
        policy = _policy_text(open_pr_cap=2, motions='["bugs", "backlog"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        h.state_dir.mkdir(parents=True, exist_ok=True)
        row = {
            "v": 1,
            "event": "job",
            "at": "2026-12-26T06:00:00Z",
            "job_id": "j1",
            "item_key": "issue:5",
            "motion": "bugs",
            "title": "Existing",
            "opens_pr": True,
            "stage": "implemented",
            "pr": None,
        }
        (h.state_dir / "ledger.jsonl").write_text(
            json.dumps(row) + "\n", encoding="utf-8"
        )
        proc, payload = h.run(
            "job", "--token", "dummy", "--item", "issue:5",
            "--title", "   ", policy_ref="no-such-ref",
        )
        assert proc.returncode == 3, (proc.stdout, proc.stderr)
        assert payload["error"] == "policy_unreadable", payload

    def test_blank_title_valid_policy_usage_without_ledger_write(
        self, tmp_path
    ):
        policy = _policy_text(open_pr_cap=2, motions='["bugs"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        before = h.ledger_rows()
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:1",
            "--motion", "bugs", "--title", "  ",
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload["error"] == "usage", payload
        assert "--title" in payload["detail"]
        assert h.ledger_rows() == before


class TestRound42FBlankTitleStateSnapshot:
    def test_create_blank_title_refusal_keeps_state_bytes_unchanged(
        self, tmp_path
    ):
        policy = _policy_text(open_pr_cap=2, motions='["bugs"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        state_path = h.state_dir / "state.json"
        before = state_path.read_bytes()
        before_rows = h.ledger_rows()
        # Cross a wall-clock second so a lease refresh would change
        # updated_at/expires_at and therefore the state bytes.
        time.sleep(1.05 - (time.time() % 1.0))
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:1",
            "--motion", "bugs", "--title", "   ",
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload["error"] == "usage", payload
        assert "--title" in payload["detail"]
        assert state_path.read_bytes() == before
        assert h.ledger_rows() == before_rows


class TestRound47ReviewedStageOpenPrContract:
    def test_reviewed_stage_and_new_pr_update_reject_opens_pr(
        self, tmp_path
    ):
        policy = _policy_text(open_pr_cap=2, motions='["bugs"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        proc, created = h.run(
            "job", "--token", token, "--item", "issue:9", "--motion", "bugs",
            "--title", "New PR", "--opens-pr",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert created["opens_pr"] is True
        before = h.ledger_rows()
        for args in (
            (
                "--stage", "reviewed", "--opens-pr", "--pr", "5",
                "--head", "a" * 40, "--base", main_sha,
                "--review-doc", "docs/review.md",
            ),
            ("--opens-pr",),
            ("--stage", "reviewed", "--opens-pr"),
        ):
            proc, payload = h.run(
                "job", "--token", token, "--item", "issue:9", *args
            )
            assert proc.returncode == 2, (
                args,
                proc.stdout,
                proc.stderr,
            )
            assert payload["error"] == "usage", (args, payload)
            assert "--opens-pr" in payload["detail"], (args, payload)
            assert h.ledger_rows() == before, args
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:9",
            "--stage", "implemented",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["opens_pr"] is True


class TestRound47ReviewedStageOpenPrContractB:
    def test_reviewed_update_without_opens_pr_is_accepted(self, tmp_path):
        policy = _policy_text(open_pr_cap=2, motions='["bugs"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        proc, created = h.run(
            "job", "--token", token, "--item", "issue:9", "--motion", "bugs",
            "--title", "New PR", "--opens-pr",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        job_id = created["job_id"]
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:9",
            "--stage", "reviewed", "--pr", "5",
            "--head", "a" * 40, "--base", main_sha,
            "--review-doc", "docs/review.md",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["stage"] == "reviewed"
        assert payload["opens_pr"] is True
        latest = [
            row
            for row in h.ledger_rows()
            if row.get("event") == "job" and row.get("job_id") == job_id
        ][-1]
        assert latest["pr"] == 5
        assert latest["opens_pr"] is True


class TestRound49Remediation:
    def test_policy_ref_refused_on_default_state_root(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        home = tmp_path / "home"
        home.mkdir()
        h = Harness(tmp_path, repo, _state(main_sha))
        h.env["HOME"] = str(home)

        proc, payload = h.run("policy", state_dir=False)
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload["error"] == "usage", payload
        assert "--policy-ref" in payload["detail"], payload
        assert "state root" in payload["detail"], payload

        expected = (
            home
            / ".claude"
            / "pact-auto-mode"
            / "github.com"
            / "owner"
            / "repo"
        )
        argv = [
            PYTHON,
            str(SCRIPT),
            "policy",
            "--repo",
            str(repo),
            "--state-dir",
            str(expected),
            "--policy-ref",
            "main",
        ]
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            env=h.env,
            timeout=90,
            cwd=str(repo),
        )
        payload = json.loads(proc.stdout)
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload["error"] == "usage", payload
        assert "--policy-ref" in payload["detail"], payload

        proc, payload = h.run("policy")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)

    def test_check_pr_view_request_omits_base_ref_oid(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        h = Harness(tmp_path, repo, _pr_state(base_sha, head_sha))
        token, _ = _begin(h)
        proc, payload = h.run(
            "check", "--token", token, "--pr", 12
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        views = [
            entry
            for entry in h.gh_log()
            if entry[:2] == ["pr", "view"] and entry[2] == "12"
        ]
        assert views, h.gh_log()
        for entry in views:
            joined = " ".join(entry)
            assert "baseRefOid" not in joined, entry
            assert "headRefOid,baseRefName" in joined, entry


class TestRound49RemediationB:
    def test_policy_ref_guard_on_default_vs_test_state_root(
        self, tmp_path
    ):
        repo, main_sha = _setup_repo(tmp_path)
        home = tmp_path / "home"
        home.mkdir()
        expected = (
            home
            / ".claude"
            / "pact-auto-mode"
            / "github.com"
            / "owner"
            / "repo"
        )
        h = Harness(
            tmp_path, repo, _state(main_sha, api_extra=_live_policy_api(repo))
        )
        h.env["HOME"] = str(home)
        assert h.env["PACT_AUTO_MODE_ALLOW_POLICY_REF"] == "1"

        detail = (
            "--policy-ref requires a non-default state root; "
            "pass --state-dir outside the production state root"
        )
        for command in ("policy", "status"):
            proc, payload = h.run(command, state_dir=False)
            assert proc.returncode == 2, (
                command,
                proc.stdout,
                proc.stderr,
            )
            assert payload["error"] == "usage", payload
            assert payload["detail"] == detail, payload

        argv = [
            PYTHON,
            str(SCRIPT),
            "policy",
            "--repo",
            str(repo),
            "--state-dir",
            str(expected),
            "--policy-ref",
            "main",
        ]
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            env=h.env,
            timeout=90,
            cwd=str(repo),
        )
        payload = json.loads(proc.stdout)
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload["error"] == "usage", payload
        assert payload["detail"] == detail, payload

        proc, payload = h.run("status", state_dir=False, policy_ref=False)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["state_dir"] == str(expected)

        proc, payload = h.run("policy")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["source"] == "ref:main", payload
        assert payload["effective"]["open_pr_cap"] == 10, payload

        proc, payload = h.run("status")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["state_dir"] == str(h.state_dir), payload


class TestRound50Remediation:
    _DETAIL = (
        "--policy-ref requires a non-default state root; "
        "pass --state-dir outside the production state root"
    )

    def _run_raw(self, h, argv):
        return subprocess.run(
            [PYTHON, str(SCRIPT), *argv, "--repo", str(h.repo)],
            capture_output=True,
            text=True,
            env=h.env,
            timeout=90,
            cwd=str(h.repo),
        )

    def test_round50_a_policy_ref_refusal_has_no_gh_or_git_side_effects(
        self, tmp_path
    ):
        repo, main_sha = _setup_repo(tmp_path)
        home = tmp_path / "home"
        home.mkdir()
        h = Harness(tmp_path, repo, _state(main_sha))
        h.env["HOME"] = str(home)
        production_root = home / ".claude" / "pact-auto-mode"

        real_git = shutil.which("git")
        assert real_git
        spy_bin = tmp_path / "spybin"
        spy_bin.mkdir()
        spy_log = tmp_path / "git_spy.log"
        spy_git = spy_bin / "git"
        spy_git.write_text(
            "#!/bin/sh\n"
            'printf \'%s\\n\' "$*" >> "$GIT_SPY_LOG"\n'
            'exec "$REAL_GIT" "$@"\n',
            encoding="utf-8",
        )
        spy_git.chmod(0o755)
        h.env["PATH"] = str(spy_bin) + os.pathsep + h.env["PATH"]
        h.env["GIT_SPY_LOG"] = str(spy_log)
        h.env["REAL_GIT"] = real_git

        forms = (
            None,
            production_root,
            production_root / "github.com" / "owner" / "repo",
            production_root / "github.com" / "owner" / "otherrepo",
            production_root / "custom-state",
        )
        for state_dir in forms:
            if h.log_file.exists():
                h.log_file.unlink()
            if spy_log.exists():
                spy_log.unlink()
            argv = ["policy", "--policy-ref", "main"]
            if state_dir is not None:
                argv += ["--state-dir", str(state_dir)]
            proc = self._run_raw(h, argv)
            payload = json.loads(proc.stdout)
            assert proc.returncode == 2, (state_dir, proc.stdout, proc.stderr)
            assert payload["error"] == "usage", (state_dir, payload)
            assert payload["detail"] == self._DETAIL, (state_dir, payload)
            assert h.gh_log() == [], (state_dir, h.gh_log())
            git_calls = (
                spy_log.read_text(encoding="utf-8").splitlines()
                if spy_log.exists()
                else []
            )
            assert git_calls == [], (state_dir, git_calls)

    def test_round50_a_policy_ref_offline_default_refusal_and_outside_allowed(
        self, tmp_path
    ):
        repo, main_sha = _setup_repo(tmp_path)
        home = tmp_path / "home"
        home.mkdir()
        state = _state(main_sha, fail_substrings=["repo view"])
        h = Harness(tmp_path, repo, state)
        h.env["HOME"] = str(home)

        if h.log_file.exists():
            h.log_file.unlink()
        proc, payload = h.run("policy", state_dir=False)
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload["error"] == "usage", payload
        assert payload["detail"] == self._DETAIL, payload
        assert h.gh_log() == [], h.gh_log()

        h.set_state(_state(main_sha, fail_substrings=["repo view"]))
        if h.log_file.exists():
            h.log_file.unlink()
        proc, payload = h.run("policy")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["source"] == "ref:main", payload
        assert h.gh_log() == [], h.gh_log()

        production_root = home / ".claude" / "pact-auto-mode"
        if h.log_file.exists():
            h.log_file.unlink()
        proc = self._run_raw(
            h,
            [
                "policy",
                "--policy-ref",
                "main",
                "--state-dir",
                str(production_root),
            ],
        )
        payload = json.loads(proc.stdout)
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload["error"] == "usage", payload
        assert payload["detail"] == self._DETAIL, payload
        assert h.gh_log() == [], h.gh_log()


class TestRound50RemediationB:
    _DETAIL = (
        "--policy-ref requires a non-default state root; "
        "pass --state-dir outside the production state root"
    )

    def _raw(self, h, argv):
        return subprocess.run(
            [PYTHON, str(SCRIPT), *argv, "--repo", str(h.repo)],
            capture_output=True,
            text=True,
            env=h.env,
            timeout=90,
            cwd=str(h.repo),
        )

    def test_round50_b_guard_refuses_path_forms_with_zero_spawns(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        home = tmp_path / "home"
        home.mkdir()
        production_root = home / ".claude" / "pact-auto-mode"
        production_root.mkdir(parents=True)
        h = Harness(tmp_path, repo, _state(main_sha))
        h.env["HOME"] = str(home)

        real_git = shutil.which("git")
        assert real_git
        spy_bin = tmp_path / "spybin_b"
        spy_bin.mkdir()
        spy_log = tmp_path / "git_spy_b.log"
        spy_git = spy_bin / "git"
        spy_git.write_text(
            "#!/bin/sh\n"
            'printf \'%s\\n\' "$*" >> "$GIT_SPY_LOG"\n'
            'exec "$REAL_GIT" "$@"\n',
            encoding="utf-8",
        )
        spy_git.chmod(0o755)
        h.env["PATH"] = str(spy_bin) + os.pathsep + h.env["PATH"]
        h.env["GIT_SPY_LOG"] = str(spy_log)
        h.env["REAL_GIT"] = real_git

        symlink_root = tmp_path / "prod-link"
        symlink_root.symlink_to(production_root)
        forms = (
            str(production_root / "github.com" / "owner" / "repo" / ".." / "repo"),
            str(symlink_root),
            str(symlink_root / "subdir"),
            "../home/.claude/pact-auto-mode/github.com/owner/repo",
            "../home/.claude/pact-auto-mode/custom",
        )
        for state_dir in forms:
            if h.log_file.exists():
                h.log_file.unlink()
            if spy_log.exists():
                spy_log.unlink()
            proc = self._raw(
                h,
                [
                    "policy",
                    "--policy-ref",
                    "main",
                    "--state-dir",
                    state_dir,
                ],
            )
            payload = json.loads(proc.stdout)
            assert proc.returncode == 2, (state_dir, proc.stdout, proc.stderr)
            assert payload["error"] == "usage", (state_dir, payload)
            assert payload["detail"] == self._DETAIL, (state_dir, payload)
            assert h.gh_log() == [], (state_dir, h.gh_log())
            git_calls = (
                spy_log.read_text(encoding="utf-8").splitlines()
                if spy_log.exists()
                else []
            )
            assert git_calls == [], (state_dir, git_calls)

        h.set_state(_state(main_sha, fail_substrings=["repo view"]))
        outside = tmp_path / "outside-state"
        if h.log_file.exists():
            h.log_file.unlink()
        proc = self._raw(
            h,
            [
                "policy",
                "--policy-ref",
                "main",
                "--state-dir",
                str(outside),
            ],
        )
        payload = json.loads(proc.stdout)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["source"] == "ref:main", payload
        assert h.gh_log() == [], h.gh_log()


class TestRound51RemediationB:
    def _seed_ledger(self, h, rows):
        h.state_dir.mkdir(parents=True, exist_ok=True)
        (h.state_dir / "ledger.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
        )

    def _pr_entry(self, number, head_sha, base_sha):
        return {
            "number": number,
            "title": f"PR {number}",
            "author": {"login": "michael-wojcik"},
            "labels": [],
            "headRefOid": head_sha,
            "baseRefOid": base_sha,
            "headRefName": f"auto-mode/{number}",
            "baseRefName": "main",
        }

    def test_round51_b_select_cli_fetches_answered_ineligible_origin_files(
        self, tmp_path
    ):
        at = "2026-12-26T00:00:00Z"
        files_key = "repos/owner/repo/pulls/9/files?per_page=100&page=1"
        for index, motions in enumerate(('["stack"]', '["backlog", "stack"]')):
            case = tmp_path / f"case{index}"
            case.mkdir()
            repo, main_sha = _setup_repo(
                case, _policy_text(motions=motions)
            )
            pr = self._pr_entry(9, "a" * 40, main_sha)
            state = _state(
                main_sha,
                api_extra={files_key: [{"filename": "package.json"}]},
                pr_list=[pr],
            )
            h = Harness(case, repo, state)
            self._seed_ledger(
                h,
                [
                    {
                        "v": 1,
                        "event": "job",
                        "at": at,
                        "job_id": "j1",
                        "run_id": "r1",
                        "item_key": "climb:perf",
                        "motion": "climb",
                        "title": "Perf",
                        "opens_pr": True,
                        "stage": "planned",
                        "branch": None,
                        "worktree": None,
                        "plan_path": None,
                        "pr": 9,
                        "head_sha": None,
                        "base_sha": None,
                    },
                    {
                        "v": 1,
                        "event": "job-end",
                        "at": at,
                        "job_id": "j1",
                        "outcome": "parked",
                    },
                    {
                        "v": 1,
                        "event": "park",
                        "at": at,
                        "item_key": "climb:perf",
                        "needs": "owner",
                        "tried": "t",
                        "recommendation": "r",
                    },
                    {
                        "v": 1,
                        "event": "answer",
                        "at": at,
                        "item_key": "climb:perf",
                        "text": "proceed",
                    },
                ],
            )
            proc, payload = h.run("select")
            assert proc.returncode == 0, (proc.stdout, proc.stderr)
            assert payload["action"] == "start", payload
            assert payload["item"]["item_key"] == "pr:9", payload
            assert payload["item"]["motion"] == "stack", payload
            assert payload["item"]["pr_number"] == 9, payload
            assert payload.get("skipped", []) == [], payload
            assert any(
                entry[:2] == ["api", files_key] for entry in h.gh_log()
            ), h.gh_log()


class TestRound57Remediation:
    def _seed_job(self, h, **fields):
        at = "2026-12-26T06:00:00Z"
        h.state_dir.mkdir(parents=True, exist_ok=True)
        row = {
            "v": 1,
            "event": "job",
            "at": at,
            "job_id": "j1",
            "item_key": "issue:2",
            "motion": "bugs",
            "title": "T",
            "opens_pr": False,
            "stage": "implemented",
            "pr": None,
        }
        row.update(fields)
        path = h.state_dir / "ledger.jsonl"
        path.write_text(json.dumps(row) + "\n", encoding="utf-8")
        return row

    def test_round57_blank_item_usage_errors(self, tmp_path):
        repo, main_sha = _setup_repo(
            tmp_path, _policy_text(motions='["bugs"]')
        )
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        before = h.ledger_rows()
        for blank in ("", " ", "   ", "\t"):
            proc, payload = h.run(
                "job", "--token", token, "--item", blank,
                "--motion", "bugs", "--title", "T",
            )
            assert proc.returncode == 2, (blank, proc.stdout, proc.stderr)
            assert payload["error"] == "usage", payload
            assert "--item" in payload["detail"], payload
            proc, payload = h.run(
                "park", "--token", token, "--item", blank,
                "--needs", "owner", "--tried", "t",
                "--recommendation", "r",
            )
            assert proc.returncode == 2, (blank, proc.stdout, proc.stderr)
            assert payload["error"] == "usage", payload
            assert "--item" in payload["detail"], payload
            proc, payload = h.run("answer", "--item", blank, "--text", "x")
            assert proc.returncode == 2, (blank, proc.stdout, proc.stderr)
            assert payload["error"] == "usage", payload
            assert "--item" in payload["detail"], payload
        assert h.ledger_rows() == before

    def test_round57_unchanged_pr_update_skips_gh_fetch(self, tmp_path):
        cases = (
            (
                {"opens_pr": True, "pr": 7},
                ("--pr", "7", "--stage", "implemented"),
                True,
                7,
            ),
            (
                {"opens_pr": False, "pr": 7},
                (
                    "--pr", "7", "--no-opens-pr",
                    "--stage", "implemented",
                ),
                False,
                7,
            ),
            (
                {"opens_pr": True, "pr": 7},
                (
                    "--pr", "7", "--no-opens-pr",
                    "--stage", "implemented",
                ),
                False,
                7,
            ),
            (
                {"opens_pr": True, "pr": None},
                ("--stage", "implemented"),
                True,
                None,
            ),
        )
        for index, (fields, extra, exp_opens, exp_pr) in enumerate(cases):
            case_dir = tmp_path / f"case{index}"
            case_dir.mkdir()
            repo, main_sha = _setup_repo(
                case_dir,
                _policy_text(
                    open_pr_cap=2, motions='["bugs", "backlog"]'
                ),
            )
            h = Harness(case_dir, repo, _state(main_sha))
            self._seed_job(h, **fields)
            token, _ = _begin(h)
            h.set_state(
                _state(main_sha, fail_substrings=["pr list"])
            )
            before_rows = h.ledger_rows()
            before_log = h.gh_log()
            proc, payload = h.run(
                "job", "--token", token, "--item", "issue:2", *extra
            )
            assert proc.returncode == 0, (
                fields,
                proc.stdout,
                proc.stderr,
            )
            new_log = h.gh_log()[len(before_log):]
            assert not any(
                entry[:2] == ["pr", "list"] for entry in new_log
            ), (fields, new_log)
            rows = h.ledger_rows()
            assert len(rows) == len(before_rows) + 1
            latest = rows[-1]
            assert latest["event"] == "job"
            assert latest["stage"] == "implemented"
            assert latest["opens_pr"] is exp_opens
            assert latest["pr"] == exp_pr

    def test_round57_changed_pr_update_still_fetches(self, tmp_path):
        repo, main_sha = _setup_repo(
            tmp_path,
            _policy_text(open_pr_cap=2, motions='["bugs"]'),
        )
        h = Harness(tmp_path, repo, _state(main_sha))
        self._seed_job(h, opens_pr=False, pr=7)
        token, _ = _begin(h)
        h.set_state(_state(main_sha, fail_substrings=["pr list"]))
        before_rows = h.ledger_rows()
        before_log = h.gh_log()
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:2", "--pr", "9"
        )
        assert proc.returncode == 3, (proc.stdout, proc.stderr)
        assert payload["error"] == "gh_unreadable", payload
        new_log = h.gh_log()[len(before_log):]
        assert any(
            entry[:2] == ["pr", "list"] for entry in new_log
        ), new_log
        assert h.ledger_rows() == before_rows

    def test_round57_ledger_created_mode_0600(self, tmp_path):
        repo, main_sha = _setup_repo(
            tmp_path, _policy_text(motions='["bugs"]')
        )
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:1",
            "--motion", "bugs", "--title", "T",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        ledger = h.state_dir / "ledger.jsonl"
        assert (ledger.stat().st_mode & 0o777) == 0o600


class TestRound57RemediationCli:
    def test_round57_b_blank_item_rejected_in_job_park_answer(self, tmp_path):
        policy = _policy_text(motions='["bugs"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        before = h.ledger_rows()
        for value in ("", "   ", "\t"):
            proc, payload = h.run(
                "job", "--token", token, "--item", value, "--motion", "bugs",
                "--title", "T", "--opens-pr",
            )
            assert proc.returncode == 2, (value, proc.stdout, proc.stderr)
            assert payload["error"] == "usage", (value, payload)
            proc, payload = h.run(
                "park", "--token", token, "--item", value, "--needs", "boundary",
                "--tried", "t", "--recommendation", "r",
            )
            assert proc.returncode == 2, (value, proc.stdout, proc.stderr)
            assert payload["error"] == "usage", (value, payload)
            proc, payload = h.run(
                "answer", "--item", value, "--text", "proceed"
            )
            assert proc.returncode == 2, (value, proc.stdout, proc.stderr)
            assert payload["error"] == "usage", (value, payload)
        assert h.ledger_rows() == before

        proc, created = h.run(
            "job", "--token", token, "--item", "issue:1", "--motion", "bugs",
            "--title", "T",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, parked = h.run(
            "park", "--token", token, "--item", "issue:2", "--needs", "boundary",
            "--tried", "t", "--recommendation", "r",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert parked["parked"] is True
        proc, answered = h.run("answer", "--item", "issue:1", "--text", "proceed")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert answered is not None

    def test_round57_b_job_update_skips_pr_list_when_no_cap_check(self, tmp_path):
        policy = _policy_text(motions='["bugs"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        proc, created = h.run(
            "job", "--token", token, "--item", "issue:3", "--motion", "bugs",
            "--title", "T", "--pr", "12",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        h.set_state(_state(main_sha, fail_substrings=["pr list"]))
        if h.log_file.exists():
            h.log_file.unlink()
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:3", "--stage", "reviewed",
            "--pr", "12", "--head", "a" * 40, "--base", "b" * 40,
            "--review-doc", "/tmp/review.md",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert not any(entry[:2] == ["pr", "list"] for entry in h.gh_log()), h.gh_log()
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:3", "--title", "T2",
            "--pr", "12",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert not any(entry[:2] == ["pr", "list"] for entry in h.gh_log()), h.gh_log()

    def test_round57_b_ledger_file_mode_0600(self, tmp_path):
        old_umask = os.umask(0o022)
        try:
            for label, broaden in (("fresh", False), ("broad", True)):
                case = tmp_path / label
                case.mkdir()
                repo, main_sha = _setup_repo(case)
                h = Harness(case, repo, _state(main_sha))
                if broaden:
                    h.state_dir.mkdir(mode=0o755)
                    os.chmod(h.state_dir, 0o755)
                token, _ = _begin(h)
                proc, _ = h.run(
                    "job", "--token", token, "--item", "issue:1", "--motion",
                    "bugs", "--title", "T",
                )
                assert proc.returncode == 0, (label, proc.stdout, proc.stderr)
                ledger = h.state_dir / "ledger.jsonl"
                assert ledger.exists(), label
                assert (ledger.stat().st_mode & 0o777) == 0o600, (
                    label,
                    oct(ledger.stat().st_mode),
                )
        finally:
            os.umask(old_umask)


class TestRound58BaseCli:
    def _commands(self, token):
        return (
            ("end", "--token", token, "--why", "done"),
            ("heartbeat", "--token", token),
            (
                "job", "--token", token, "--item", "issue:1",
                "--motion", "bugs", "--title", "T",
            ),
            ("job-end", "--token", token, "--job", "j1", "--outcome", "parked"),
            ("check", "--token", token, "--main"),
            (
                "review", "--token", token, "--pr", "1", "--verdict",
                "merge-ready", "--review-doc", "/tmp/review.md",
                "--head", "a" * 40, "--base", "b" * 40,
            ),
            ("gate", "--token", token, "--pr", "1"),
            (
                "park", "--token", token, "--item", "issue:1",
                "--needs", "owner", "--tried", "t", "--recommendation", "r",
            ),
        )

    def test_round58_empty_token_is_usage_on_all_token_commands(self, tmp_path):
        policy = _policy_text(motions='["bugs"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        for blank in ("", " "):
            for argv in self._commands(blank):
                proc, payload = h.run(*argv)
                assert proc.returncode == 2, (argv, proc.stdout, proc.stderr)
                assert payload and payload.get("error") == "usage", (
                    argv,
                    payload,
                )
                assert payload.get("detail") == "--token must be non-empty", (
                    argv,
                    payload,
                )
        assert not (h.state_dir / "ledger.jsonl").exists()

    def test_round58_wrong_token_still_lease_lost(self, tmp_path):
        policy = _policy_text(motions='["bugs"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        for argv in self._commands("wrong-token"):
            proc, payload = h.run(*argv)
            assert proc.returncode == 1, (argv, proc.stdout, proc.stderr)
            assert "lease_lost" in (payload or {}).get("reasons", []), (
                argv,
                payload,
            )
        proc, _ = h.run("heartbeat", "--token", token)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, _ = h.run(
            "job", "--token", token, "--item", "issue:1",
            "--motion", "bugs", "--title", "T",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)


class TestRound58Remediation:
    def _token_calls(self, job_id):
        head = "a" * 40
        base = "b" * 40
        return (
            ("check", ("check", "--pr", "1")),
            (
                "review",
                (
                    "review",
                    "--pr",
                    "1",
                    "--verdict",
                    "merge-ready",
                    "--review-doc",
                    "/tmp/review.md",
                    "--head",
                    head,
                    "--base",
                    base,
                ),
            ),
            ("gate", ("gate", "--pr", "1")),
            ("heartbeat", ("heartbeat",)),
            (
                "job",
                ("job", "--item", "issue:2", "--motion", "bugs", "--title", "T"),
            ),
            (
                "park",
                (
                    "park",
                    "--item",
                    "issue:2",
                    "--needs",
                    "owner",
                    "--tried",
                    "t",
                    "--recommendation",
                    "r",
                ),
            ),
            (
                "job-end",
                ("job-end", "--job", job_id, "--outcome", "abandoned"),
            ),
            ("end", ("end",)),
        )

    def _fixture(self, tmp_path):
        repo, main_sha = _setup_repo(
            tmp_path, _policy_text(motions='["bugs"]')
        )
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:1", "--motion",
            "bugs", "--title", "T",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        return h, payload["job_id"]

    def test_round58_empty_token_usage_errors(self, tmp_path):
        h, job_id = self._fixture(tmp_path)
        before = h.ledger_rows()
        for name, args in self._token_calls(job_id):
            proc, payload = h.run(*args, "--token", "")
            assert proc.returncode == 2, (name, proc.stdout, proc.stderr)
            assert payload["error"] == "usage", (name, payload)
            assert "--token" in payload["detail"], (name, payload)
        assert h.ledger_rows() == before


class TestRound58RemediationCli:
    def _token_calls(self, job_id):
        return TestRound58Remediation()._token_calls(job_id)

    def _fixture(self, tmp_path):
        return TestRound58Remediation()._fixture(tmp_path)

    def test_round58_wrong_token_still_lease_lost(self, tmp_path):
        h, job_id = self._fixture(tmp_path)
        for name, args in self._token_calls(job_id):
            proc, payload = h.run(*args, "--token", "wrong-token")
            assert proc.returncode == 1, (name, proc.stdout, proc.stderr)
            assert payload["reasons"] == ["lease_lost"], (name, payload)

    def test_round58_empty_token_does_not_touch_state(self, tmp_path):
        h, job_id = self._fixture(tmp_path)
        state_before = {
            p.name: p.read_bytes()
            for p in sorted(h.state_dir.iterdir())
            if p.is_file()
        }
        for name, args in self._token_calls(job_id):
            proc, payload = h.run(*args, "--token", "")
            assert proc.returncode == 2, (name, proc.stdout, proc.stderr)
        state_after = {
            p.name: p.read_bytes()
            for p in sorted(h.state_dir.iterdir())
            if p.is_file()
        }
        assert state_after == state_before


class TestRound59BaseCli:
    def test_round59_n1_job_create_rejects_opens_pr_on_pr_item(self, tmp_path):
        policy = _policy_text(open_pr_cap=2, motions='["bugs", "backlog"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        before = h.ledger_rows()
        # Leading-space " pr:7 " is not a raw "pr:" item (all raw-prefix
        # consumers, including the update-side guard, treat it as non-PR).
        for item in ("pr:5", "pr:6", "pr:not-a-number"):
            proc, payload = h.run(
                "job", "--token", token, "--item", item, "--motion",
                "backlog", "--title", "PR item", "--opens-pr",
            )
            assert proc.returncode == 2, (item, proc.stdout, proc.stderr)
            assert payload["error"] == "usage", (item, payload)
            assert "--opens-pr" in payload["detail"], (item, payload)
            assert "pr:" in payload["detail"], (item, payload)
        assert h.ledger_rows() == before
        # clean controls: pr: item without --opens-pr, new-PR item with it
        proc, created = h.run(
            "job", "--token", token, "--item", "pr:8", "--motion",
            "backlog", "--title", "PR 8",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert created["opens_pr"] is False, created
        proc, created2 = h.run(
            "job", "--token", token, "--item", "issue:9", "--motion",
            "bugs", "--title", "Fix", "--opens-pr",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert created2["opens_pr"] is True, created2
        # update-path invariant for a pr:-keyed job is unchanged
        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:8", "--opens-pr"
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload["error"] == "usage", payload
        assert "--opens-pr" in payload["detail"], payload

    def test_round59_n3_rejected_token_creates_no_state(self, tmp_path):
        policy = _policy_text(open_pr_cap=2, motions='["bugs"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        calls = (
            ("end", ("end", "--token", "wrong-token-123", "--why", "done")),
            ("heartbeat", ("heartbeat", "--token", "wrong-token-123")),
            (
                "park",
                (
                    "park",
                    "--token",
                    "wrong-token-123",
                    "--item",
                    "issue:1",
                    "--needs",
                    "owner",
                    "--tried",
                    "t",
                    "--recommendation",
                    "r",
                ),
            ),
            (
                "job-end",
                (
                    "job-end",
                    "--token",
                    "wrong-token-123",
                    "--job",
                    "j1",
                    "--outcome",
                    "abandoned",
                ),
            ),
        )
        for name, argv in calls:
            proc, payload = h.run(*argv)
            assert proc.returncode == 1, (name, proc.stdout, proc.stderr)
            assert payload["reasons"] == ["lease_lost"], (name, payload)
            assert not h.state_dir.exists(), name
            assert not (h.state_dir / "lock").exists(), name
        for blank in ("", " "):
            for name, argv in calls:
                tokens = list(argv)
                tokens[tokens.index("--token") + 1] = blank
                proc, payload = h.run(*tokens)
                assert proc.returncode == 2, (blank, name, proc.stdout)
                assert payload["error"] == "usage", (blank, name, payload)
                assert not h.state_dir.exists(), (blank, name)
        proc, payload = h.run("answer", "--item", "issue:1", "--text", "ok")
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload["error"] == "usage", payload
        assert "unknown item" in payload["detail"], payload
        assert not h.state_dir.exists()
        # clean controls: begin, then heartbeat/park/answer/job-end/end work
        token, _ = _begin(h)
        job_proc, job = h.run(
            "job", "--token", token, "--item", "issue:1", "--motion",
            "bugs", "--title", "T",
        )
        assert job_proc.returncode == 0, (job_proc.stdout, job_proc.stderr)
        proc, _ = h.run("heartbeat", "--token", token)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, _ = h.run(
            "park", "--token", token, "--item", "issue:1", "--needs",
            "owner", "--tried", "t", "--recommendation", "r",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, answered = h.run("answer", "--item", "issue:1", "--text", "go")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert answered["answered"] is True
        proc, _ = h.run(
            "job-end", "--token", token, "--job", job["job_id"],
            "--outcome", "parked",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, _ = h.run("end", "--token", token, "--why", "done")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        # existing state: a wrong-token call leaves state bytes untouched
        token2, _ = _begin(h)
        before = {
            p.name: p.read_bytes()
            for p in sorted(h.state_dir.iterdir())
            if p.is_file()
        }
        proc, payload = h.run("heartbeat", "--token", "wrong-token-123")
        assert proc.returncode == 1 and payload["reasons"] == ["lease_lost"]
        proc, payload = h.run("end", "--token", "wrong-token-123", "--why", "x")
        assert proc.returncode == 1 and payload["reasons"] == ["lease_lost"]
        after = {
            p.name: p.read_bytes()
            for p in sorted(h.state_dir.iterdir())
            if p.is_file()
        }
        assert after == before
        proc, _ = h.run("heartbeat", "--token", token2)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)


class TestRound59RemediationCli:
    def _fixture(self, tmp_path, motions='["bugs", "backlog"]'):
        repo, main_sha = _setup_repo(tmp_path, _policy_text(motions=motions))
        h = Harness(tmp_path, repo, _state(main_sha))
        return h

    def test_round59_opens_pr_rejected_on_pr_keyed_create(self, tmp_path):
        h = self._fixture(tmp_path)
        token, _ = _begin(h)
        before_jobs = [
            row for row in h.ledger_rows() if row.get("event") == "job"
        ]
        proc, payload = h.run(
            "job",
            "--token",
            token,
            "--item",
            "pr:5",
            "--motion",
            "backlog",
            "--title",
            "X",
            "--opens-pr",
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload and payload.get("error") == "usage", payload
        assert "--opens-pr" in (payload.get("detail") or ""), payload
        after_jobs = [
            row for row in h.ledger_rows() if row.get("event") == "job"
        ]
        assert after_jobs == before_jobs

        proc, payload = h.run(
            "job",
            "--token",
            token,
            "--item",
            "issue:1",
            "--motion",
            "bugs",
            "--title",
            "T",
            "--opens-pr",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["opens_pr"] is True, payload
        proc, payload = h.run(
            "job",
            "--token",
            token,
            "--item",
            "pr:5",
            "--motion",
            "backlog",
            "--title",
            "X",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["opens_pr"] is False, payload

    def test_round59_rejected_token_creates_no_state_dir_or_lock(self, tmp_path):
        h = self._fixture(tmp_path, motions='["bugs"]')
        assert not h.state_dir.exists()
        token_calls = (
            ("end", ("end", "--token", "wrong-token-123", "--why", "done")),
            ("heartbeat", ("heartbeat", "--token", "wrong-token-123")),
            (
                "park",
                (
                    "park",
                    "--token",
                    "wrong-token-123",
                    "--item",
                    "issue:1",
                    "--needs",
                    "owner",
                    "--tried",
                    "t",
                    "--recommendation",
                    "r",
                ),
            ),
            (
                "job-end",
                (
                    "job-end",
                    "--token",
                    "wrong-token-123",
                    "--job",
                    "j1",
                    "--outcome",
                    "parked",
                ),
            ),
        )
        for name, argv in token_calls:
            proc, payload = h.run(*argv)
            assert proc.returncode == 1, (name, proc.stdout, proc.stderr)
            assert payload and "lease_lost" in payload.get("reasons", []), (
                name,
                payload,
            )
            assert not h.state_dir.exists(), name
        proc, payload = h.run("answer", "--item", "issue:1", "--text", "go")
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload and payload.get("error") == "usage", payload
        assert not h.state_dir.exists()

        token, _ = _begin(h)
        lock_file = h.state_dir / "lock"
        assert lock_file.exists()
        lock_file.unlink()
        state_files_before = sorted(p.name for p in h.state_dir.iterdir())
        proc, payload = h.run("heartbeat", "--token", "wrong-token-123")
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert "lease_lost" in payload.get("reasons", []), payload
        assert not lock_file.exists()
        assert sorted(p.name for p in h.state_dir.iterdir()) == state_files_before
        proc, payload = h.run("heartbeat", "--token", token)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert lock_file.exists()


class TestRound60BaseCli:
    def _fixture(self, tmp_path):
        repo, main_sha = _setup_repo(
            tmp_path,
            _policy_text(open_pr_cap=2, motions='["bugs", "backlog"]'),
        )
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        return h, token

    def test_round60_new60_1_pr_item_create_vs_update_ordering(self, tmp_path):
        h, token = self._fixture(tmp_path)
        create_detail = (
            "--opens-pr cannot be used with a pr: item; "
            "a PR-attached job opens no new PR"
        )
        update_detail = (
            "--opens-pr cannot be used when updating a PR-attached job; "
            "a PR-attached job opens no new PR"
        )
        before = h.ledger_rows()
        for argv, policy_ref, label in (
            (
                (
                    "job",
                    "--token",
                    token,
                    "--item",
                    "pr:5",
                    "--motion",
                    "backlog",
                    "--title",
                    "X",
                    "--opens-pr",
                ),
                "main",
                "valid",
            ),
            (
                (
                    "job",
                    "--token",
                    token,
                    "--item",
                    "pr:5",
                    "--motion",
                    "backlog",
                    "--title",
                    "X",
                    "--opens-pr",
                ),
                "no-such-ref",
                "bogus policy",
            ),
            (
                (
                    "job",
                    "--token",
                    "wrong-token-123",
                    "--item",
                    "pr:5",
                    "--motion",
                    "backlog",
                    "--title",
                    "X",
                    "--opens-pr",
                ),
                "main",
                "wrong token",
            ),
        ):
            proc, payload = h.run(*argv, policy_ref=policy_ref)
            assert proc.returncode == 2, (label, proc.stdout, proc.stderr)
            assert payload == {
                "error": "usage",
                "detail": create_detail,
            }, (label, payload)
        assert h.ledger_rows() == before

        proc, payload = h.run(
            "job",
            "--token",
            token,
            "--item",
            "pr:8",
            "--motion",
            "backlog",
            "--title",
            "PR 8",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)

        proc, payload = h.run(
            "job",
            "--token",
            "wrong-token-123",
            "--item",
            "pr:8",
            "--opens-pr",
        )
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["lease_lost"], payload

        proc, payload = h.run(
            "job",
            "--token",
            token,
            "--item",
            "pr:8",
            "--opens-pr",
            policy_ref="no-such-ref",
        )
        assert proc.returncode == 3, (proc.stdout, proc.stderr)
        assert payload["error"] == "policy_unreadable", payload

        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:8", "--opens-pr"
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload == {
            "error": "usage",
            "detail": update_detail,
        }, payload

        proc, payload = h.run(
            "job",
            "--token",
            token,
            "--item",
            "issue:5",
            "--motion",
            "backlog",
            "--title",
            "Rec",
            "--pr",
            "5",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:5", "--opens-pr"
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload == {
            "error": "usage",
            "detail": update_detail,
        }, payload

        proc, payload = h.run(
            "job",
            "--token",
            token,
            "--item",
            "issue:1",
            "--motion",
            "bugs",
            "--title",
            "Fix",
            "--opens-pr",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["opens_pr"] is True, payload


class TestRound60RemediationCli:
    def _fixture(self, tmp_path, motions='["bugs", "backlog"]'):
        policy = _policy_text(open_pr_cap=2, motions=motions)
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        return h

    def test_round60_new60_1_pr_keyed_update_ordering_and_detail(self, tmp_path):
        update_detail = (
            "--opens-pr cannot be used when updating a PR-attached job; "
            "a PR-attached job opens no new PR"
        )
        create_detail = (
            "--opens-pr cannot be used with a pr: item; "
            "a PR-attached job opens no new PR"
        )
        h = self._fixture(tmp_path)
        token, _ = _begin(h)
        proc, created = h.run(
            "job", "--token", token, "--item", "pr:5", "--motion",
            "backlog", "--title", "PR 5",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert created["opens_pr"] is False
        before = h.ledger_rows()

        # Wrong token on an existing pr:-keyed update reaches the lease check.
        proc, payload = h.run(
            "job", "--token", "wrong-token-123", "--item", "pr:5",
            "--opens-pr",
        )
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["lease_lost"], payload
        assert h.ledger_rows() == before

        # Bogus policy ref on an existing pr:-keyed update fails policy load.
        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:5", "--opens-pr",
            policy_ref="does-not-exist",
        )
        assert proc.returncode == 3, (proc.stdout, proc.stderr)
        assert payload["error"] == "policy_unreadable", payload
        assert h.ledger_rows() == before

        # Valid token reaches the update-path rejection detail.
        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:5", "--opens-pr"
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload["error"] == "usage", payload
        assert payload["detail"] == update_detail, payload
        assert h.ledger_rows() == before

        # Create path keeps exit 2 create detail before policy loading.
        h_create = self._fixture(tmp_path / "create")
        token_create, _ = _begin(h_create)
        proc, payload = h_create.run(
            "job", "--token", token_create, "--item", "pr:5", "--motion",
            "backlog", "--title", "X", "--opens-pr",
            policy_ref="does-not-exist",
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload["error"] == "usage", payload
        assert payload["detail"] == create_detail, payload
        assert not any(
            row.get("event") == "job" for row in h_create.ledger_rows()
        )
        proc, created = h_create.run(
            "job", "--token", token_create, "--item", "issue:1", "--motion",
            "bugs", "--title", "Okay", "--opens-pr",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert created["opens_pr"] is True, created

        # Recorded-pr update rejection is unchanged.
        h_recorded = self._fixture(tmp_path / "recorded")
        h_recorded.state_dir.mkdir(parents=True, exist_ok=True)
        row = {
            "v": 1,
            "event": "job",
            "at": "2026-12-26T06:00:00Z",
            "job_id": "j1",
            "item_key": "issue:1",
            "motion": "bugs",
            "title": "T",
            "opens_pr": False,
            "stage": "implemented",
            "pr": 5,
        }
        (h_recorded.state_dir / "ledger.jsonl").write_text(
            json.dumps(row) + "\n", encoding="utf-8"
        )
        token_recorded, _ = _begin(h_recorded)
        proc, payload = h_recorded.run(
            "job", "--token", token_recorded, "--item", "issue:1",
            "--opens-pr",
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload["error"] == "usage", payload
        assert payload["detail"] == update_detail, payload

class TestRound61BaseCli:
    CREATE_DETAIL = (
        "--opens-pr cannot be used with a pr: item; "
        "a PR-attached job opens no new PR"
    )
    UPDATE_DETAIL = (
        "--opens-pr cannot be used when updating a PR-attached job; "
        "a PR-attached job opens no new PR"
    )

    def _fixture(self, base, live_policy=False):
        base.mkdir(parents=True, exist_ok=True)
        policy = _policy_text(
            open_pr_cap=2, motions='["bugs", "backlog"]'
        )
        repo, main_sha = _setup_repo(base, policy)
        extra = _live_policy_api(repo) if live_policy else None
        h = Harness(base, repo, _state(main_sha, api_extra=extra))
        return h, repo, main_sha

    def test_round61_f61_3_create_pr_usage_without_state_dir_or_gh(
        self, tmp_path
    ):
        # No origin remote and no --state-dir: create usage, no gh repo view.
        h, repo, main_sha = self._fixture(tmp_path / "no_origin")
        proc, payload = h.run(
            "job", "--token", "tok", "--item", "pr:5", "--motion",
            "backlog", "--title", "X", "--opens-pr",
            state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload == {"error": "usage", "detail": self.CREATE_DETAIL}
        assert h.gh_log() == []

        # Same when gh repo view itself is failing.
        h, repo, main_sha = self._fixture(tmp_path / "gh_fails")
        h.set_state(_state(main_sha, fail_substrings=["repo view"]))
        proc, payload = h.run(
            "job", "--token", "tok", "--item", "pr:5", "--motion",
            "backlog", "--title", "X", "--opens-pr",
            state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload == {"error": "usage", "detail": self.CREATE_DETAIL}
        assert h.gh_log() == []

        # Origin remote present: derive the lookup from the remote, no gh call.
        h, repo, main_sha = self._fixture(tmp_path / "origin_remote")
        _git(repo, "remote", "add", "origin", "git@github.com:owner/repo.git")
        proc, payload = h.run(
            "job", "--token", "tok", "--item", "pr:5", "--motion",
            "backlog", "--title", "X", "--opens-pr",
            state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload == {"error": "usage", "detail": self.CREATE_DETAIL}
        assert h.gh_log() == []

        # Origin remote present and gh unavailable on PATH: still create usage.
        h, repo, main_sha = self._fixture(tmp_path / "gh_absent")
        _git(repo, "remote", "add", "origin", "git@github.com:owner/repo.git")
        bin_dir = tmp_path / "git_only_bin"
        bin_dir.mkdir()
        git_bin = shutil.which("git")
        assert git_bin is not None
        (bin_dir / "git").symlink_to(git_bin)
        h.env["PATH"] = str(bin_dir)
        proc, payload = h.run(
            "job", "--token", "tok", "--item", "pr:5", "--motion",
            "backlog", "--title", "X", "--opens-pr",
            state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload == {"error": "usage", "detail": self.CREATE_DETAIL}

    def test_round61_f61_3_no_state_dir_existing_job_via_remote(
        self, tmp_path
    ):
        base = tmp_path / "existing"
        base.mkdir()
        home = base / "home"
        home.mkdir()
        h, repo, main_sha = self._fixture(base, live_policy=True)
        _git(repo, "remote", "add", "origin", "git@github.com:owner/repo.git")
        h.env["HOME"] = str(home)
        expected = (
            home
            / ".claude"
            / "pact-auto-mode"
            / "github.com"
            / "owner"
            / "repo"
        )
        proc, payload = h.run("begin", state_dir=False, policy_ref=False)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        token = payload["token"]
        assert expected.exists()
        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:8", "--motion",
            "backlog", "--title", "PR 8",
            state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)

        # A create-side pr: argument error still makes no gh repo view call.
        before = len(h.gh_log())
        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:9", "--motion",
            "backlog", "--title", "PR 9", "--opens-pr",
            state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload == {"error": "usage", "detail": self.CREATE_DETAIL}
        assert h.gh_log()[before:] == []

        # The existing pr:8 job is found through the remote-derived root.
        proc, payload = h.run(
            "job", "--token", "wrong-token-123", "--item", "pr:8",
            "--opens-pr", state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["lease_lost"], payload
        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:8", "--opens-pr",
            state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload == {"error": "usage", "detail": self.UPDATE_DETAIL}

    def test_round61_f61_3_corrupt_ledger_falls_through_to_precedence(
        self, tmp_path
    ):
        h, repo, main_sha = self._fixture(tmp_path / "corrupt")
        token, _ = _begin(h)
        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:8", "--motion",
            "backlog", "--title", "PR 8",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        ledger_path = h.state_dir / "ledger.jsonl"
        state_path = h.state_dir / "state.json"
        ledger_path.write_text("{not-json\n", encoding="utf-8")
        ledger_bytes = ledger_path.read_bytes()
        state_bytes = state_path.read_bytes()

        for args, policy_ref, rc, error in (
            (
                ("job", "--token", token, "--item", "pr:5",
                 "--motion", "backlog", "--title", "X", "--opens-pr"),
                "does-not-exist",
                3,
                "policy_unreadable",
            ),
            (
                ("job", "--token", "wrong-token-123", "--item", "pr:5",
                 "--motion", "backlog", "--title", "X", "--opens-pr"),
                "main",
                1,
                "lease_lost",
            ),
            (
                ("job", "--token", token, "--item", "pr:5",
                 "--motion", "backlog", "--title", "X", "--opens-pr"),
                "main",
                3,
                "ledger_corrupt",
            ),
            (
                ("job", "--token", token, "--item", "pr:8", "--opens-pr"),
                "does-not-exist",
                3,
                "policy_unreadable",
            ),
            (
                ("job", "--token", "wrong-token-123", "--item", "pr:8",
                 "--opens-pr"),
                "main",
                1,
                "lease_lost",
            ),
            (
                ("job", "--token", token, "--item", "pr:8", "--opens-pr"),
                "main",
                3,
                "ledger_corrupt",
            ),
        ):
            proc, payload = h.run(*args, policy_ref=policy_ref)
            assert proc.returncode == rc, (args, policy_ref, proc.stdout)
            if rc == 1:
                assert payload["reasons"] == [error], payload
            else:
                assert payload["error"] == error, payload
            assert ledger_path.read_bytes() == ledger_bytes
            assert state_path.read_bytes() == state_bytes

    def test_round61_f61_3_unreadable_lock_falls_through_to_precedence(
        self, tmp_path
    ):
        h, repo, main_sha = self._fixture(tmp_path / "lock")
        token, _ = _begin(h)
        lock_path = h.state_dir / "lock"
        assert lock_path.exists()
        lock_path.chmod(0)
        try:
            proc, payload = h.run(
                "job", "--token", token, "--item", "pr:5", "--motion",
                "backlog", "--title", "X", "--opens-pr",
                policy_ref="does-not-exist",
            )
            assert proc.returncode == 3, (proc.stdout, proc.stderr)
            assert payload["error"] == "policy_unreadable", payload
            proc, payload = h.run(
                "job", "--token", "wrong-token-123", "--item", "pr:5",
                "--motion", "backlog", "--title", "X", "--opens-pr",
            )
            assert proc.returncode == 1, (proc.stdout, proc.stderr)
            assert payload["reasons"] == ["lease_lost"], payload
            proc, payload = h.run(
                "job", "--token", token, "--item", "pr:5", "--motion",
                "backlog", "--title", "X", "--opens-pr",
            )
            assert proc.returncode == 3, (proc.stdout, proc.stderr)
            assert payload["error"] == "state_unwritable", payload
        finally:
            lock_path.chmod(0o600)

    def test_round61_f61_3_pr_prefix_alignment_raw_startswith(self, tmp_path):
        h, repo, main_sha = self._fixture(tmp_path / "prefix")
        token, _ = _begin(h)
        proc, payload = h.run(
            "job", "--token", token, "--item", " pr:5 ", "--motion",
            "backlog", "--title", "X", "--opens-pr",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["item_key"] == " pr:5 ", payload
        assert payload["opens_pr"] is True, payload


class TestRound61RemediationCli:
    def _fixture(self, tmp_path, motions='["bugs", "backlog"]'):
        policy = _policy_text(open_pr_cap=2, motions=motions)
        repo, main_sha = _setup_repo(tmp_path, policy)
        return Harness(tmp_path, repo, _state(main_sha))

    def test_round61_f61_3_pr_item_without_state_dir_or_gh_raises_create_usage(
        self, tmp_path
    ):
        create_detail = (
            "--opens-pr cannot be used with a pr: item; "
            "a PR-attached job opens no new PR"
        )
        policy = _policy_text(open_pr_cap=2, motions='["bugs", "backlog"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        home = tmp_path / "home"
        home.mkdir()
        h = Harness(
            tmp_path, repo, _state(main_sha, fail_substrings=["repo view"])
        )
        h.env["HOME"] = str(home)
        proc, payload = h.run(
            "job", "--token", "tok", "--item", "pr:5", "--motion",
            "backlog", "--title", "X", "--opens-pr",
            state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload["error"] == "usage", payload
        assert payload["detail"] == create_detail, payload
        assert h.gh_log() == [], h.gh_log()
        assert not (home / ".claude").exists()

        # With an origin remote, the lookup resolves via remote-URL identity
        # and still makes no gh repo view call for this pure argument error.
        repo2, main_sha2 = _setup_repo(tmp_path / "r2", policy)
        _git(
            repo2, "remote", "add", "origin",
            "git@github.com:owner/repo.git",
        )
        h2 = Harness(
            tmp_path / "h2", repo2,
            _state(main_sha2, fail_substrings=["repo view"]),
        )
        h2.env["HOME"] = str(tmp_path / "home2")
        (tmp_path / "home2").mkdir()
        proc, payload = h2.run(
            "job", "--token", "tok", "--item", "pr:5", "--motion",
            "backlog", "--title", "X", "--opens-pr",
            state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload["error"] == "usage", payload
        assert payload["detail"] == create_detail, payload
        assert h2.gh_log() == [], h2.gh_log()

    def test_round61_f61_3_corrupt_state_error_precedence(self, tmp_path):
        h = self._fixture(tmp_path)
        token, _ = _begin(h)
        (h.state_dir / "ledger.jsonl").write_text(
            "{not json\n", encoding="utf-8"
        )
        # policy is checked before lease/ledger.
        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:5", "--opens-pr",
            policy_ref="does-not-exist",
        )
        assert proc.returncode == 3, (proc.stdout, proc.stderr)
        assert payload["error"] == "policy_unreadable", payload
        # lease is checked before the ledger read.
        proc, payload = h.run(
            "job", "--token", "wrong-token-123", "--item", "pr:5",
            "--opens-pr",
        )
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["lease_lost"], payload
        # the readable policy + valid lease reaches the corrupt ledger.
        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:5", "--opens-pr"
        )
        assert proc.returncode == 3, (proc.stdout, proc.stderr)
        assert payload["error"] == "ledger_corrupt", payload

    def test_round61_f61_3_unreadable_lock_error_precedence(self, tmp_path):
        h = self._fixture(tmp_path)
        token, _ = _begin(h)
        lock = h.state_dir / "lock"
        lock.unlink()
        lock.symlink_to("lock")
        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:5", "--opens-pr",
            policy_ref="does-not-exist",
        )
        assert proc.returncode == 3, (proc.stdout, proc.stderr)
        assert payload["error"] == "policy_unreadable", payload
        proc, payload = h.run(
            "job", "--token", "wrong-token-123", "--item", "pr:5",
            "--opens-pr",
        )
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["lease_lost"], payload
        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:5", "--opens-pr"
        )
        assert proc.returncode == 3, (proc.stdout, proc.stderr)
        assert payload["error"] == "state_unwritable", payload

    def test_round61_f61_3_readable_state_keeps_new60_ordering(self, tmp_path):
        update_detail = (
            "--opens-pr cannot be used when updating a PR-attached job; "
            "a PR-attached job opens no new PR"
        )
        create_detail = (
            "--opens-pr cannot be used with a pr: item; "
            "a PR-attached job opens no new PR"
        )
        h = self._fixture(tmp_path)
        token, _ = _begin(h)
        proc, created = h.run(
            "job", "--token", token, "--item", "pr:5", "--motion",
            "backlog", "--title", "PR 5",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert created["opens_pr"] is False
        proc, payload = h.run(
            "job", "--token", "wrong-token-123", "--item", "pr:5",
            "--opens-pr",
        )
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["lease_lost"], payload
        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:5", "--opens-pr",
            policy_ref="does-not-exist",
        )
        assert proc.returncode == 3, (proc.stdout, proc.stderr)
        assert payload["error"] == "policy_unreadable", payload
        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:5", "--opens-pr"
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload["detail"] == update_detail, payload

        h_create = self._fixture(tmp_path / "create")
        token_create, _ = _begin(h_create)
        proc, payload = h_create.run(
            "job", "--token", token_create, "--item", "pr:5", "--motion",
            "backlog", "--title", "X", "--opens-pr",
            policy_ref="does-not-exist",
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload["detail"] == create_detail, payload
        proc, created = h_create.run(
            "job", "--token", token_create, "--item", "issue:1", "--motion",
            "bugs", "--title", "Okay", "--opens-pr",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert created["opens_pr"] is True, created

    def test_round61_pr_prefix_consistency_with_raw_consumers(self, tmp_path):
        create_detail = (
            "--opens-pr cannot be used with a pr: item; "
            "a PR-attached job opens no new PR"
        )
        h = self._fixture(tmp_path)
        token, _ = _begin(h)
        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:5", "--motion",
            "backlog", "--title", "X", "--opens-pr",
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload["detail"] == create_detail, payload

        h_spaced = self._fixture(tmp_path / "spaced")
        token_s, _ = _begin(h_spaced)
        proc, created = h_spaced.run(
            "job", "--token", token_s, "--item", " pr:5 ", "--motion",
            "backlog", "--title", "spaced", "--opens-pr",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert created["item_key"] == " pr:5 ", created
        assert created["opens_pr"] is True, created

        h_update = self._fixture(tmp_path / "update")
        token_u, _ = _begin(h_update)
        proc, created = h_update.run(
            "job", "--token", token_u, "--item", " pr:5 ", "--motion",
            "backlog", "--title", "spaced",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert created["opens_pr"] is False, created
        proc, updated = h_update.run(
            "job", "--token", token_u, "--item", " pr:5 ", "--opens-pr"
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert updated["opens_pr"] is True, updated


class TestRound62BaseCli:
    CREATE_DETAIL = (
        "--opens-pr cannot be used with a pr: item; "
        "a PR-attached job opens no new PR"
    )
    UPDATE_DETAIL = (
        "--opens-pr cannot be used when updating a PR-attached job; "
        "a PR-attached job opens no new PR"
    )

    def _fixture(
        self,
        base,
        gh_slug="ghowner/ghrepo",
        origin="git@github.com:owner/repo.git",
    ):
        base.mkdir(parents=True, exist_ok=True)
        policy = _policy_text(open_pr_cap=2, motions='["bugs", "backlog"]')
        repo, main_sha = _setup_repo(base, policy)
        if origin:
            _git(repo, "remote", "add", "origin", origin)
        home = base / "home"
        home.mkdir()
        gh_owner, gh_name = gh_slug.split("/", 1)
        state = _state(
            main_sha,
            repo_view={
                "nameWithOwner": gh_slug,
                "defaultBranchRef": {"name": "main"},
            },
        )
        blob = _git_out(repo, "rev-parse", "main:.pact/auto-mode.toml")
        state["api"][f"repos/{gh_owner}/{gh_name}/git/ref/heads/main"] = {
            "object": {"sha": main_sha}
        }
        state["api"][
            f"repos/{gh_owner}/{gh_name}/contents/.pact/auto-mode.toml"
            f"?ref={main_sha}"
        ] = {
            "sha": blob,
            "content": base64.b64encode(policy.encode("utf-8")).decode(
                "ascii"
            ),
        }
        h = Harness(base, repo, state)
        h.env["HOME"] = str(home)
        return h, repo, main_sha, home

    def _root(self, home, owner, name):
        return (
            home
            / ".claude"
            / "pact-auto-mode"
            / "github.com"
            / owner
            / name
        )

    def test_round62_f62_1_origin_root_job_update_and_lease_ordering(
        self, tmp_path
    ):
        h, repo, main_sha, home = self._fixture(tmp_path / "divergent")
        root_a = self._root(home, "owner", "repo")
        root_b = self._root(home, "ghowner", "ghrepo")

        proc, begun = h.run("begin", state_dir=False, policy_ref=False)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        token = begun["token"]
        assert (root_a / "state.json").exists()
        assert not root_b.exists()

        proc, created = h.run(
            "job", "--token", token, "--item", "pr:5", "--motion",
            "backlog", "--title", "PR 5",
            state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert created["item_key"] == "pr:5"
        assert (root_a / "ledger.jsonl").exists()
        assert not root_b.exists()

        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:5", "--motion",
            "backlog", "--title", "X", "--opens-pr",
            state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload == {"error": "usage", "detail": self.UPDATE_DETAIL}

        proc, payload = h.run(
            "job", "--token", "wrong-token-123", "--item", "pr:5",
            "--opens-pr",
            state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["lease_lost"], payload
        assert not root_b.exists()

    def test_round62_f62_1_empty_origin_root_ignores_gh_root_job(
        self, tmp_path
    ):
        h, repo, main_sha, home = self._fixture(tmp_path / "split")
        root_a = self._root(home, "owner", "repo")
        root_b = self._root(home, "ghowner", "ghrepo")

        h.state_dir = root_b
        proc, begun = h.run("begin", state_dir=True, policy_ref=False)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        token_b = begun["token"]
        proc, created = h.run(
            "job", "--token", token_b, "--item", "pr:5", "--motion",
            "backlog", "--title", "PR 5",
            state_dir=True, policy_ref=False,
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert created["item_key"] == "pr:5"
        ledger_b = root_b / "ledger.jsonl"
        before_b = ledger_b.read_bytes()

        # Origin root A is empty; the gh-root job cannot satisfy the guard.
        proc, payload = h.run(
            "job", "--token", token_b, "--item", "pr:5", "--motion",
            "backlog", "--title", "X", "--opens-pr",
            state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload == {"error": "usage", "detail": self.CREATE_DETAIL}
        assert not root_a.exists()
        assert ledger_b.read_bytes() == before_b


class TestRound62RemediationCli:
    CREATE_DETAIL = (
        "--opens-pr cannot be used with a pr: item; "
        "a PR-attached job opens no new PR"
    )
    UPDATE_DETAIL = (
        "--opens-pr cannot be used when updating a PR-attached job; "
        "a PR-attached job opens no new PR"
    )

    def _fixture(self, base):
        base.mkdir(parents=True, exist_ok=True)
        policy = _policy_text(open_pr_cap=2, motions='["bugs", "backlog"]')
        repo, main_sha = _setup_repo(base, policy)
        _git(
            repo,
            "remote",
            "add",
            "origin",
            "git@github.com:owner/repo.git",
        )
        home = base / "home"
        home.mkdir()
        state = _state(
            main_sha,
            repo_view={
                "nameWithOwner": "owner/repo",
                "defaultBranchRef": {"name": "main"},
            },
        )
        blob = _git_out(repo, "rev-parse", "main:.pact/auto-mode.toml")
        state["api"][
            f"repos/owner/repo/contents/.pact/auto-mode.toml"
            f"?ref={main_sha}"
        ] = {
            "sha": blob,
            "content": base64.b64encode(policy.encode("utf-8")).decode(
                "ascii"
            ),
        }
        h = Harness(base, repo, state)
        h.env["HOME"] = str(home)
        return h, repo, main_sha, home

    def test_round62_f62_1_consistent_origin_root_ordering_unchanged(
        self, tmp_path
    ):
        h, repo, main_sha, home = self._fixture(tmp_path / "consistent")
        root = (
            home
            / ".claude"
            / "pact-auto-mode"
            / "github.com"
            / "owner"
            / "repo"
        )
        proc, begun = h.run("begin", state_dir=False, policy_ref=False)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        token = begun["token"]
        assert (root / "state.json").exists()

        proc, created = h.run(
            "job", "--token", token, "--item", "pr:5", "--motion",
            "backlog", "--title", "PR 5",
            state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert created["item_key"] == "pr:5"

        proc, payload = h.run(
            "job", "--token", "wrong-token-123", "--item", "pr:5",
            "--opens-pr",
            state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["lease_lost"], payload

        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:5", "--opens-pr",
            state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload == {"error": "usage", "detail": self.UPDATE_DETAIL}

        # Create-side pr: usage error fires before any gh policy/lease read.
        before = len(h.gh_log())
        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:9", "--motion",
            "backlog", "--title", "X", "--opens-pr",
            state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload == {"error": "usage", "detail": self.CREATE_DETAIL}
        assert h.gh_log()[before:] == []

        proc, created = h.run(
            "job", "--token", token, "--item", "issue:1", "--motion",
            "bugs", "--title", "Okay", "--opens-pr",
            state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert created["opens_pr"] is True, created


class TestRound62IndependentBaseCli:
    CREATE_DETAIL = (
        "--opens-pr cannot be used with a pr: item; "
        "a PR-attached job opens no new PR"
    )
    UPDATE_DETAIL = (
        "--opens-pr cannot be used when updating a PR-attached job; "
        "a PR-attached job opens no new PR"
    )
    ORIGIN_URL = "git@github.com:AltOwner/AltRepo.git"

    def _fixture(self, base, origin=None, origin_identity=None):
        base.mkdir(parents=True, exist_ok=True)
        home = base / "home"
        home.mkdir()
        policy = _policy_text(
            open_pr_cap=2, motions='["bugs", "backlog"]'
        )
        repo, main_sha = _setup_repo(base, policy)
        api_extra = _live_policy_api(repo, policy)
        h = Harness(base, repo, _state(main_sha, api_extra=api_extra))
        h.env["HOME"] = str(home)
        if origin is not None:
            _git(repo, "remote", "add", "origin", origin)
        host, owner, name = origin_identity or (
            "github.com",
            "altowner",
            "altrepo",
        )
        roots = {
            "gh": home / ".claude" / "pact-auto-mode" / "github.com"
            / "owner" / "repo",
            "origin": home / ".claude" / "pact-auto-mode" / host
            / owner / name,
        }
        return h, repo, main_sha, roots

    def test_round62_f62_1_origin_root_with_job_vs_empty_gh_root(
        self, tmp_path
    ):
        h, repo, main_sha, roots = self._fixture(
            tmp_path / "diverge_a", origin=self.ORIGIN_URL
        )
        proc, payload = h.run(
            "begin", state_dir=False, policy_ref=False
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        token = payload["token"]
        assert (roots["origin"] / "state.json").exists()
        assert not roots["gh"].exists()
        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:5", "--motion",
            "backlog", "--title", "PR 5",
            state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["item_key"] == "pr:5", payload
        assert payload["opens_pr"] is False, payload
        assert not roots["gh"].exists()

        # Existing job in the origin-derived root: update-path detail.
        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:5", "--motion",
            "backlog", "--title", "PR 5", "--opens-pr",
            state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload == {"error": "usage", "detail": self.UPDATE_DETAIL}

        # Wrong token still hits lease_lost on the same root.
        proc, payload = h.run(
            "job", "--token", "wrong-token-123", "--item", "pr:5",
            "--opens-pr", state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["lease_lost"], payload

        # A fresh pr: item still raises the create-side detail with no gh call.
        before = len(h.gh_log())
        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:9", "--motion",
            "backlog", "--title", "PR 9", "--opens-pr",
            state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload == {"error": "usage", "detail": self.CREATE_DETAIL}
        assert h.gh_log()[before:] == []
        assert not roots["gh"].exists()

    def test_round62_f62_1_gh_root_with_job_vs_empty_origin_root(
        self, tmp_path
    ):
        h, repo, main_sha, roots = self._fixture(tmp_path / "diverge_b")
        proc, payload = h.run(
            "begin", state_dir=False, policy_ref=False
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        token = payload["token"]
        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:5", "--motion",
            "backlog", "--title", "PR 5",
            state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert (roots["gh"] / "ledger.jsonl").exists()
        assert not roots["origin"].exists()

        # Origin remote added later: the origin-derived root is empty, so the
        # gh-derived root holding the job is not consulted for this create.
        _git(repo, "remote", "add", "origin", self.ORIGIN_URL)
        gh_before = _state_snapshot(roots["gh"])
        before = len(h.gh_log())
        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:5", "--motion",
            "backlog", "--title", "X", "--opens-pr",
            state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload == {"error": "usage", "detail": self.CREATE_DETAIL}
        assert _state_snapshot(roots["gh"]) == gh_before
        assert _state_snapshot(roots["origin"]) is None
        assert h.gh_log()[before:] == []

    def test_round62_f62_1_consistent_root_controls_unchanged(self, tmp_path):
        h, repo, main_sha, roots = self._fixture(
            tmp_path / "consistent",
            origin="git@github.com:owner/repo.git",
            origin_identity=("github.com", "owner", "repo"),
        )
        assert roots["origin"] == roots["gh"]
        proc, payload = h.run("begin", state_dir=False, policy_ref=False)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        token = payload["token"]
        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:5", "--motion",
            "backlog", "--title", "PR 5",
            state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)

        proc, payload = h.run(
            "job", "--token", "wrong-token-123", "--item", "pr:5",
            "--opens-pr", state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["lease_lost"], payload

        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:5", "--opens-pr",
            state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload == {"error": "usage", "detail": self.UPDATE_DETAIL}

        before = len(h.gh_log())
        proc, payload = h.run(
            "job", "--token", token, "--item", "pr:9", "--motion",
            "backlog", "--title", "PR 9", "--opens-pr",
            state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload == {"error": "usage", "detail": self.CREATE_DETAIL}
        assert h.gh_log()[before:] == []

    def test_round62_f62_1_no_gh_call_property_retained(self, tmp_path):
        # No origin remote and no --state-dir: create detail, zero gh calls.
        h, repo, main_sha, roots = self._fixture(tmp_path / "no_origin")
        h.set_state(_state(main_sha, fail_substrings=["repo view"]))
        proc, payload = h.run(
            "job", "--token", "tok", "--item", "pr:5", "--motion",
            "backlog", "--title", "X", "--opens-pr",
            state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload == {"error": "usage", "detail": self.CREATE_DETAIL}
        assert h.gh_log() == []

        # Parseable but divergent origin remote: the early check derives the
        # origin root and still raises without calling gh repo view.
        h, repo, main_sha, roots = self._fixture(
            tmp_path / "parseable_origin", origin=self.ORIGIN_URL
        )
        proc, payload = h.run(
            "job", "--token", "tok", "--item", "pr:5", "--motion",
            "backlog", "--title", "X", "--opens-pr",
            state_dir=False, policy_ref=False,
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload == {"error": "usage", "detail": self.CREATE_DETAIL}
        assert h.gh_log() == []
        assert not roots["origin"].exists()
        assert not roots["gh"].exists()

        # Invalid origin host and local-path origins are underivable roots.
        for label, origin in (
            ("bad_host", "https://bad_host/owner/repo.git"),
            ("local_path", None),
        ):
            h, repo, main_sha, roots = self._fixture(
                tmp_path / f"underivable_{label}"
            )
            if origin is None:
                _git(repo, "remote", "add", "origin", str(repo))
            else:
                _git(repo, "remote", "add", "origin", origin)
            proc, payload = h.run(
                "job", "--token", "tok", "--item", "pr:5", "--motion",
                "backlog", "--title", "X", "--opens-pr",
                state_dir=False, policy_ref=False,
            )
            assert proc.returncode == 2, (label, proc.stdout, proc.stderr)
            assert payload == {
                "error": "usage",
                "detail": self.CREATE_DETAIL,
            }, label
            assert h.gh_log() == [], label
            assert not roots["origin"].exists(), label
            assert not roots["gh"].exists(), label

    def test_round62_f62_1_lock_time_create_guard_under_root_divergence(
        self, tmp_path, monkeypatch, capsys
    ):
        import auto_mode

        policy = _policy_text(open_pr_cap=2, motions='["bugs", "backlog"]')
        repo, main_sha = _setup_repo(tmp_path / "repo_base", policy)
        root_early = tmp_path / "root_early"
        root_state = tmp_path / "root_state"
        root_early.mkdir()
        job_row = {
            "v": 1,
            "event": "job",
            "at": "2026-12-26T12:00:00Z",
            "job_id": "j1",
            "run_id": "r1",
            "item_key": "pr:5",
            "motion": "backlog",
            "title": "PR 5",
            "opens_pr": False,
            "stage": "planned",
            "branch": None,
            "worktree": None,
            "plan_path": None,
            "pr": None,
            "head_sha": None,
            "base_sha": None,
        }
        (root_early / "ledger.jsonl").write_text(
            json.dumps(job_row) + "\n", encoding="utf-8"
        )
        early_before = _state_snapshot(root_early)

        monkeypatch.setenv("PACT_AUTO_MODE_ALLOW_POLICY_REF", "1")
        rc = auto_mode.main(
            [
                "begin",
                "--repo",
                str(repo),
                "--state-dir",
                str(root_state),
                "--policy-ref",
                "main",
            ]
        )
        begin_out = json.loads(capsys.readouterr().out)
        assert rc == 0, begin_out
        token = begin_out["token"]

        ledger_path = root_state / "ledger.jsonl"
        ledger_before = (
            ledger_path.read_bytes() if ledger_path.exists() else None
        )
        monkeypatch.setattr(
            auto_mode, "_remote_state_root_for", lambda ctx: root_early
        )
        monkeypatch.setattr(auto_mode, "_fetch_open_prs", lambda repo: [])
        rc = auto_mode.main(
            [
                "job",
                "--repo",
                str(repo),
                "--state-dir",
                str(root_state),
                "--policy-ref",
                "main",
                "--token",
                token,
                "--item",
                "pr:5",
                "--motion",
                "backlog",
                "--title",
                "X",
                "--opens-pr",
            ]
        )
        payload = json.loads(capsys.readouterr().out)
        assert rc == 2, payload
        assert payload == {"error": "usage", "detail": self.CREATE_DETAIL}
        assert _state_snapshot(root_early) == early_before
        ledger_after = (
            ledger_path.read_bytes() if ledger_path.exists() else None
        )
        assert ledger_after == ledger_before
        if ledger_after is not None:
            rows = [
                json.loads(line)
                for line in ledger_after.decode("utf-8").splitlines()
                if line.strip()
            ]
            assert all(row.get("event") != "job" for row in rows), rows


class TestRound63RemediationCli:
    HEAD_UPPER = "ABCDEF0123456789ABCDEF0123456789ABCDEF01"
    HEAD_LOWER = HEAD_UPPER.lower()

    def _seed_ledger(self, h, rows):
        h.state_dir.mkdir(parents=True, exist_ok=True)
        (h.state_dir / "ledger.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows),
            encoding="utf-8",
        )

    def test_round63_select_owned_pr_item_has_lowercased_head_sha(
        self, tmp_path
    ):
        policy = _policy_text(
            motions='["climb"]',
            extra='[[climb_targets]]\nid = "perf"\ntitle = "Perf"\n',
        )
        repo, main_sha = _setup_repo(tmp_path, policy)
        pr = _open_pr_entry(7, self.HEAD_UPPER, main_sha)
        h = Harness(tmp_path, repo, _state(main_sha, pr_list=[pr]))
        at = "2026-12-26T00:00:00Z"
        self._seed_ledger(
            h,
            [
                {
                    "v": 1,
                    "event": "job",
                    "at": at,
                    "job_id": "j1",
                    "run_id": "r1",
                    "item_key": "climb:perf",
                    "motion": "climb",
                    "title": "Perf",
                    "opens_pr": True,
                    "stage": "planned",
                    "branch": None,
                    "worktree": None,
                    "plan_path": None,
                    "pr": 7,
                    "head_sha": None,
                    "base_sha": None,
                },
                {
                    "v": 1,
                    "event": "job-end",
                    "at": at,
                    "job_id": "j1",
                    "outcome": "abandoned",
                },
                {
                    "v": 1,
                    "event": "park",
                    "at": at,
                    "item_key": "climb:perf",
                    "needs": "owner",
                    "tried": "t",
                    "recommendation": "r",
                },
                {
                    "v": 1,
                    "event": "answer",
                    "at": at,
                    "item_key": "climb:perf",
                    "text": "proceed",
                },
            ],
        )
        proc, payload = h.run("select")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["action"] == "start", payload
        assert payload["item"]["item_key"] == "climb:perf", payload
        assert payload["item"]["pr_number"] == 7, payload
        assert payload["item"]["head_sha"] == self.HEAD_LOWER, payload

    def test_round63_select_rejects_invalid_head_ref_oid(self, tmp_path):
        missing = _open_pr_entry(7, "a" * 40, "b" * 40)
        missing.pop("headRefOid")
        cases = (
            ("missing", missing),
            ("non_string", _open_pr_entry(7, 123, "b" * 40)),
            ("non_hex", _open_pr_entry(7, "h" * 40, "b" * 40)),
            ("short", _open_pr_entry(7, "a" * 39, "b" * 40)),
        )
        for label, pr in cases:
            case = tmp_path / label
            case.mkdir()
            repo, main_sha = _setup_repo(
                case, _policy_text(motions='["bugs"]')
            )
            h = Harness(case, repo, _state(main_sha, pr_list=[pr]))
            proc, payload = h.run("select")
            assert proc.returncode == 3, (label, proc.stdout, proc.stderr)
            assert payload == {
                "error": "gh_unreadable",
                "detail": "gh pr list entry has no valid headRefOid",
            }, label

    def test_round63_digest_stale_merge_ready_includes_url(self, tmp_path):
        repo, base_sha, head_sha = _feat_repo(tmp_path)
        state = _pr_state(base_sha, head_sha)
        state["pr_list"] = [_open_pr_entry(12, head_sha, base_sha)]
        h = Harness(tmp_path, repo, state)
        token, _ = _begin(h)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        proc, payload = h.run(
            "review", "--token", token, "--pr", 12,
            "--head", head_sha, "--base", base_sha,
            "--verdict", "merge-ready", "--review-doc", str(review_doc),
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        proc, payload = h.run("gate", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["decision"] == "allow"

        _write(repo, "src/a.txt", "moved head\n")
        new_head = _commit(repo, "move head")
        moved_state = _pr_state(base_sha, new_head)
        moved_state["pr_list"] = [_open_pr_entry(12, new_head, base_sha)]
        moved_state["api"][
            "repos/owner/repo/pulls/12/files?per_page=100&page=1"
        ] = [{"filename": "src/a.txt"}]
        h.set_state(moved_state)
        proc, digest = h.run("digest")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        url = "https://github.com/owner/repo/pull/12"
        assert digest["stale_merge_ready"][0]["reasons"] == ["moved_head"]
        assert digest["stale_merge_ready"][0]["url"] == url
        stale_line = next(
            line
            for line in digest["text"].splitlines()
            if line.startswith("- STALE PR #12:")
        )
        assert stale_line == (
            f"- STALE PR #12: Feature PR — pr:12 {url} — re-gate needed "
            f"(gated head {head_sha}, base {base_sha}, "
            f"policy {digest['policy_sha']}; reasons: moved_head)"
        )


class TestRound63IndependentCli:
    HEAD_SHA = "AbCdEf0123" * 4

    def _pr(self, pr=7):
        return {
            "number": pr,
            "title": f"PR {pr}",
            "author": {"login": "michael-wojcik"},
            "labels": [],
            "headRefOid": self.HEAD_SHA,
            "headRefName": "feat",
            "baseRefName": "main",
        }

    def _seed_owned_parked_ledger(self, h, key, motion, pr=7):
        rows = [
            {
                "v": 1,
                "event": "job",
                "at": "2026-12-26T12:00:00Z",
                "job_id": "j1",
                "run_id": "r1",
                "item_key": key,
                "motion": motion,
                "title": "t",
                "opens_pr": True,
                "stage": "planned",
                "branch": None,
                "worktree": None,
                "plan_path": None,
                "pr": pr,
                "head_sha": None,
                "base_sha": None,
            },
            {
                "v": 1,
                "event": "job-end",
                "at": "2026-12-26T12:01:00Z",
                "job_id": "j1",
                "outcome": "parked",
            },
            {
                "v": 1,
                "event": "park",
                "at": "2026-12-26T12:02:00Z",
                "item_key": key,
                "needs": "owner",
                "tried": "t",
                "recommendation": "r",
            },
            {
                "v": 1,
                "event": "answer",
                "at": "2026-12-26T12:03:00Z",
                "item_key": key,
                "text": "proceed",
            },
        ]
        h.state_dir.mkdir(parents=True, exist_ok=True)
        (h.state_dir / "ledger.jsonl").write_text(
            "\n".join(json.dumps(row) for row in rows) + "\n",
            encoding="utf-8",
        )

    def test_round63_b1_cli_select_non_issue_owned_pr_returns_head_sha(
        self, tmp_path
    ):
        import auto_mode

        expected = self.HEAD_SHA.lower()
        failing = [
            {
                "name": "ci",
                "status": "completed",
                "conclusion": "failure",
                "completed_at": "2026-12-26T00:00:00Z",
                "id": 1,
            }
        ]
        alert = {
            "number": 11,
            "id": 11,
            "security_advisory": {"summary": "D"},
        }
        cases = [
            (
                "climb",
                _policy_text(
                    motions='["climb"]',
                    extra='[[climb_targets]]\nid = "perf"\ntitle = "Perf"\n',
                ),
                "climb",
                lambda main_sha: "climb:perf",
                None,
                None,
                None,
            ),
            (
                "create",
                _policy_text(motions='["create"]'),
                "create",
                lambda main_sha: auto_mode.create_item_key("Add widget"),
                "Add widget",
                None,
                None,
            ),
            (
                "main-red",
                _policy_text(motions='["main-red"]'),
                "main-red",
                lambda main_sha: f"main-red:{main_sha}",
                None,
                failing,
                None,
            ),
            (
                "security-alert",
                _policy_text(
                    motions='["security"]',
                    extra='security_source = "alerts"\n',
                ),
                "security",
                lambda main_sha: "security:alert:dependabot:11",
                None,
                None,
                [alert],
            ),
        ]
        for (
            label,
            policy,
            motion,
            key_for,
            proposal,
            check_runs,
            alerts,
        ) in cases:
            base = tmp_path / label
            base.mkdir(parents=True, exist_ok=True)
            repo, main_sha = _setup_repo(base, policy)
            api_extra = {}
            if check_runs is not None:
                api_extra[
                    f"repos/owner/repo/commits/{main_sha}"
                    "/check-runs?per_page=100&page=1"
                ] = {"total_count": len(check_runs), "check_runs": check_runs}
            if alerts is not None:
                api_extra[
                    "repos/owner/repo/dependabot/alerts"
                    "?state=open&per_page=100&page=1"
                ] = alerts
                api_extra[
                    "repos/owner/repo/code-scanning/alerts"
                    "?state=open&per_page=100&page=1"
                ] = []
            state = _state(
                main_sha, api_extra=api_extra, pr_list=[self._pr()]
            )
            h = Harness(base, repo, state)
            h.env["HOME"] = str(base / "home")
            (base / "home").mkdir(exist_ok=True)
            key = key_for(main_sha)
            self._seed_owned_parked_ledger(h, key, motion)
            args = ["select"]
            if proposal is not None:
                args += ["--proposal", proposal]
            proc, payload = h.run(*args, policy_ref="main", state_dir=True)
            assert proc.returncode == 0, (label, proc.stdout, proc.stderr)
            assert payload["action"] == "start", (label, payload)
            assert payload["item"]["item_key"] == key, (label, payload)
            assert payload["item"]["motion"] == motion, (label, payload)
            assert payload["item"]["pr_number"] == 7, (label, payload)
            assert payload["item"]["head_sha"] == expected, (label, payload)


class TestRound64RemediationCli:
    HEAD_UPPER = "ABCDEF0123456789ABCDEF0123456789ABCDEF01"
    HEAD_LOWER = HEAD_UPPER.lower()

    def _seed_ledger(self, h, rows):
        h.state_dir.mkdir(parents=True, exist_ok=True)
        (h.state_dir / "ledger.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows),
            encoding="utf-8",
        )

    def test_round64_nested_pytest_config_preflight_boundary(self, tmp_path):
        for label, path, content in (
            (
                "pytest_ini",
                "tests/pytest.ini",
                "[pytest]\naddopts = -k nothing_matches\n",
            ),
            (
                "pyproject",
                "tests/pyproject.toml",
                '[tool.pytest.ini_options]\naddopts = "-k nothing_matches"\n',
            ),
        ):
            case = tmp_path / label
            case.mkdir()
            repo, base_sha, head_sha = _feat_repo(
                case, files={path: content}
            )
            state = _pr_state(base_sha, head_sha)
            state["pr_list"] = [
                _open_pr_entry(12, head_sha, base_sha)
            ]
            h = Harness(case, repo, state)
            token, _ = _begin(h)
            proc, payload = h.run(
                "check", "--token", token, "--pr", 12
            )
            assert proc.returncode == 1, (label, proc.stdout, proc.stderr)
            assert payload["reasons"] == [
                "boundary:ci_scripts_instructions"
            ], label
            assert not any(
                row["event"] == "receipt" for row in h.ledger_rows()
            ), label

    def test_round64_select_untrusted_owned_pr_non_issue_item(
        self, tmp_path
    ):
        at = "2026-12-26T00:00:00Z"
        for label, author, expect_start in (
            ("untrusted", "stranger", False),
            ("trusted", "michael-wojcik", True),
        ):
            case = tmp_path / label
            case.mkdir()
            policy = _policy_text(
                motions='["climb"]',
                extra='[[climb_targets]]\nid = "perf"\ntitle = "Perf"\n',
            )
            repo, main_sha = _setup_repo(case, policy)
            pr = _open_pr_entry(
                7, self.HEAD_UPPER, main_sha,
                title="Perf", author=author,
            )
            h = Harness(
                case, repo, _state(main_sha, pr_list=[pr])
            )
            self._seed_ledger(
                h,
                [
                    {
                        "v": 1,
                        "event": "job",
                        "at": at,
                        "job_id": "j1",
                        "run_id": "r1",
                        "item_key": "climb:perf",
                        "motion": "climb",
                        "title": "Perf",
                        "opens_pr": True,
                        "stage": "planned",
                        "branch": None,
                        "worktree": None,
                        "plan_path": None,
                        "pr": 7,
                        "head_sha": None,
                        "base_sha": None,
                    },
                    {
                        "v": 1,
                        "event": "job-end",
                        "at": at,
                        "job_id": "j1",
                        "outcome": "abandoned",
                    },
                    {
                        "v": 1,
                        "event": "park",
                        "at": at,
                        "item_key": "climb:perf",
                        "needs": "owner",
                        "tried": "t",
                        "recommendation": "r",
                    },
                    {
                        "v": 1,
                        "event": "answer",
                        "at": at,
                        "item_key": "climb:perf",
                        "text": "proceed",
                    },
                ],
            )
            proc, payload = h.run("select")
            assert proc.returncode == 0, (label, proc.stdout, proc.stderr)
            if expect_start:
                assert payload["action"] == "start", (label, payload)
                assert payload["item"]["item_key"] == "climb:perf", (
                    label,
                    payload,
                )
                assert payload["item"]["pr_number"] == 7, (
                    label,
                    payload,
                )
                assert payload["item"]["head_sha"] == self.HEAD_LOWER, (
                    label,
                    payload,
                )
            else:
                assert payload["action"] == "none", (label, payload)
                assert payload["item"] is None, (label, payload)
                assert any(
                    entry["item_key"] == "climb:perf"
                    and entry["reason"] == "untrusted_author"
                    for entry in payload["skipped"]
                ), (label, payload)


class TestRound64IndependentCli:
    HEAD_SHA = "AbCdEf0123456789ABCDEF0123456789ABCDEF01"
    HEAD_LOWER = HEAD_SHA.lower()

    def test_round64_independent_cli_nested_pytest_config_preflight_boundary(
        self, tmp_path
    ):
        cases = (
            (
                "nested_pytest_ini",
                "tests/unit/pytest.ini",
                "[pytest]\naddopts = -k nothing\n",
            ),
            (
                "nested_setup_cfg",
                "services/api/tests/setup.cfg",
                "[tool:pytest]\naddopts = -k nothing\n",
            ),
            (
                "bench_tests_tox_ini",
                "bench/tests/tox.ini",
                "[pytest]\naddopts = -k nothing\n",
            ),
        )
        for label, path, content in cases:
            case = tmp_path / label
            case.mkdir()
            repo, base_sha, head_sha = _feat_repo(
                case, files={path: content}
            )
            state = _pr_state(base_sha, head_sha)
            state["pr_list"] = [_open_pr_entry(12, head_sha, base_sha)]
            h = Harness(case, repo, state)
            token, _ = _begin(h)
            proc, payload = h.run("check", "--token", token, "--pr", 12)
            assert proc.returncode == 1, (label, proc.stdout, proc.stderr)
            assert payload["reasons"] == [
                "boundary:ci_scripts_instructions"
            ], label
            assert not any(
                row["event"] == "receipt" for row in h.ledger_rows()
            ), label

    def test_round64_independent_cli_select_main_red_untrusted_owned_pr(
        self, tmp_path
    ):
        at = "2026-12-26T00:00:00Z"
        for label, author, expect_start in (
            ("untrusted", "Stranger", False),
            ("trusted", "michael-wojcik", True),
        ):
            case = tmp_path / label
            case.mkdir()
            repo, main_sha = _setup_repo(
                case, _policy_text(motions='["main-red"]')
            )
            failing = [
                {
                    "name": "ci",
                    "status": "completed",
                    "conclusion": "failure",
                    "completed_at": "2026-12-26T00:00:00Z",
                    "id": 1,
                }
            ]
            check_runs_key = (
                f"repos/owner/repo/commits/{main_sha}"
                "/check-runs?per_page=100&page=1"
            )
            pr = _open_pr_entry(
                7, self.HEAD_SHA, main_sha, title="ci", author=author
            )
            h = Harness(
                case,
                repo,
                _state(
                    main_sha,
                    api_extra={
                        check_runs_key: {
                            "total_count": 1,
                            "check_runs": failing,
                        }
                    },
                    pr_list=[pr],
                ),
            )
            h.state_dir.mkdir(parents=True, exist_ok=True)
            key = f"main-red:{main_sha}"
            rows = [
                {
                    "v": 1,
                    "event": "job",
                    "at": at,
                    "job_id": "j1",
                    "run_id": "r1",
                    "item_key": key,
                    "motion": "main-red",
                    "title": "t",
                    "opens_pr": True,
                    "stage": "planned",
                    "branch": None,
                    "worktree": None,
                    "plan_path": None,
                    "pr": 7,
                    "head_sha": None,
                    "base_sha": None,
                },
                {
                    "v": 1,
                    "event": "job-end",
                    "at": at,
                    "job_id": "j1",
                    "outcome": "abandoned",
                },
            ]
            (h.state_dir / "ledger.jsonl").write_text(
                "".join(json.dumps(row) + "\n" for row in rows),
                encoding="utf-8",
            )
            proc, payload = h.run("select")
            assert proc.returncode == 0, (label, proc.stdout, proc.stderr)
            if expect_start:
                assert payload["action"] == "start", (label, payload)
                assert payload["item"]["item_key"] == key, (label, payload)
                assert payload["item"]["motion"] == "main-red", (
                    label,
                    payload,
                )
                assert payload["item"]["pr_number"] == 7, (label, payload)
                assert payload["item"]["head_sha"] == self.HEAD_LOWER, (
                    label,
                    payload,
                )
            else:
                assert payload["action"] == "none", (label, payload)
                assert payload["item"] is None, (label, payload)
                assert any(
                    entry["item_key"] == key
                    and entry["motion"] == "main-red"
                    and entry["reason"] == "untrusted_author"
                    for entry in payload["skipped"]
                ), (label, payload)


class TestRound65RemediationCli:
    def _allow_gate(self, case, repo, base_sha, head_sha, state):
        h = Harness(case, repo, state)
        token, _ = _begin(h)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        review_doc = case / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        proc, payload = h.run(
            "review",
            "--token",
            token,
            "--pr",
            12,
            "--head",
            head_sha,
            "--base",
            base_sha,
            "--verdict",
            "merge-ready",
            "--review-doc",
            str(review_doc),
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        return h, token

    def test_round65_gate_open_allows_and_closed_merged_deny(self, tmp_path):
        for label, pr_state, expected_rc in (
            ("open", "OPEN", 0),
            ("closed", "CLOSED", 1),
            ("merged", "MERGED", 1),
        ):
            case = tmp_path / label
            case.mkdir()
            repo, base_sha, head_sha = _feat_repo(case)
            state = _pr_state(base_sha, head_sha)
            state["pr_view"]["12"]["state"] = pr_state
            state["pr_list"] = [_open_pr_entry(12, head_sha, base_sha)]
            h, token = self._allow_gate(
                case, repo, base_sha, head_sha, state
            )
            before = [
                row
                for row in h.ledger_rows()
                if row.get("event") == "gate"
            ]
            proc, payload = h.run("gate", "--token", token, "--pr", 12)
            assert proc.returncode == expected_rc, (
                label,
                proc.stdout,
                proc.stderr,
            )
            after = [
                row
                for row in h.ledger_rows()
                if row.get("event") == "gate"
            ]
            if pr_state == "OPEN":
                assert payload["decision"] == "allow", (label, payload)
                assert payload["reasons"] == [], (label, payload)
                assert payload["merge_ready"] is True, (label, payload)
                assert len(after) == len(before) + 1, label
            else:
                assert payload["decision"] == "deny", (label, payload)
                assert payload["reasons"] == ["pr_not_open"], (label, payload)
                assert pr_state in payload["detail"], (label, payload)
                assert after == before, label

    def test_round65_gate_missing_or_blank_state_is_gh_unreadable(self, tmp_path):
        for label, mutate in (
            ("missing", lambda view: view.pop("state", None)),
            ("empty", lambda view: view.__setitem__("state", "")),
            ("blank", lambda view: view.__setitem__("state", "   ")),
            ("null", lambda view: view.__setitem__("state", None)),
        ):
            case = tmp_path / label
            case.mkdir()
            repo, base_sha, head_sha = _feat_repo(case)
            state = _pr_state(base_sha, head_sha)
            mutate(state["pr_view"]["12"])
            h = Harness(case, repo, state)
            token, _ = _begin(h)
            proc, payload = h.run("gate", "--token", token, "--pr", 12)
            assert proc.returncode == 3, (label, proc.stdout, proc.stderr)
            assert payload["error"] == "gh_unreadable", (label, payload)
            assert not any(
                row.get("event") == "gate" for row in h.ledger_rows()
            ), label

    def test_round65_job_rejects_blank_motion_on_create_and_update(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path)
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)

        for motion in ("", "   "):
            proc, payload = h.run(
                "job",
                "--token",
                token,
                "--item",
                "issue:1",
                "--motion",
                motion,
                "--title",
                "Bug one",
            )
            assert proc.returncode == 2, (motion, proc.stdout, proc.stderr)
            assert payload["error"] == "usage", (motion, payload)

        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:1", "--title", "Bug one"
        )
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert payload["error"] == "usage", payload
        assert not any(row.get("event") == "job" for row in h.ledger_rows())

        proc, payload = h.run(
            "job",
            "--token",
            token,
            "--item",
            "issue:1",
            "--motion",
            "bugs",
            "--title",
            "Bug one",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["motion"] == "bugs", payload

        for motion in ("", "   "):
            proc, payload = h.run(
                "job",
                "--token",
                token,
                "--item",
                "issue:1",
                "--motion",
                motion,
            )
            assert proc.returncode == 2, (motion, proc.stdout, proc.stderr)
            assert payload["error"] == "usage", (motion, payload)

        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:1", "--motion", "backlog"
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["motion"] == "backlog", payload


class TestRound65IndependentCli:
    def _gate_case(self, tmp_path, label, pr_state_value):
        case = tmp_path / label
        case.mkdir()
        repo, base_sha, head_sha = _feat_repo(case)
        state = _pr_state(base_sha, head_sha)
        state["pr_view"]["12"]["state"] = pr_state_value
        h = Harness(case, repo, state)
        return case, repo, base_sha, head_sha, h

    def _record_receipts(self, h, case, base_sha, head_sha):
        token, _ = _begin(h)
        proc, payload = h.run("check", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        review_doc = case / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        proc, payload = h.run(
            "review",
            "--token",
            token,
            "--pr",
            12,
            "--head",
            head_sha,
            "--base",
            base_sha,
            "--verdict",
            "merge-ready",
            "--review-doc",
            str(review_doc),
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        return token

    def test_round65_independent_cli_gate_denies_closed_and_merged_prs(
        self, tmp_path
    ):
        for label, pr_state_value in (
            ("closed", "CLOSED"),
            ("merged", "MERGED"),
        ):
            case, repo, base_sha, head_sha, h = self._gate_case(
                tmp_path, label, pr_state_value
            )
            token = self._record_receipts(h, case, base_sha, head_sha)
            proc, payload = h.run("gate", "--token", token, "--pr", 12)
            assert proc.returncode == 1, (label, proc.stdout, proc.stderr)
            assert payload["reasons"] == ["pr_not_open"], (label, payload)
            assert payload["decision"] == "deny", (label, payload)
            assert payload.get("merge_ready", False) is False, (
                label,
                payload,
            )
            assert not any(
                row["event"] == "gate" for row in h.ledger_rows()
            ), label

        case = tmp_path / "open"
        case.mkdir()
        repo, base_sha, head_sha = _feat_repo(case)
        state = _pr_state(base_sha, head_sha)
        state["pr_view"]["12"]["state"] = "OPEN"
        h = Harness(case, repo, state)
        token = self._record_receipts(h, case, base_sha, head_sha)
        proc, payload = h.run("gate", "--token", token, "--pr", 12)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["decision"] == "allow", payload
        assert payload["merge_ready"] is True, payload
        assert payload["reasons"] == [], payload
        gate_rows = [
            row for row in h.ledger_rows() if row["event"] == "gate"
        ]
        assert gate_rows and gate_rows[-1]["decision"] == "allow", gate_rows
        views = [
            entry
            for entry in h.gh_log()
            if entry[:3] == ["pr", "view", "12"]
        ]
        assert views, h.gh_log()
        last = views[-1]
        fields = last[last.index("--json") + 1].split(",")
        assert "state" in fields, last
        assert "headRefOid" in fields and "baseRefName" in fields, last

    def test_round65_independent_cli_gate_unreadable_state(self, tmp_path):
        variants = (
            ("missing", None),
            ("empty", ""),
            ("blank", "   "),
            ("non_string", 123),
        )
        for label, value in variants:
            case = tmp_path / label
            case.mkdir()
            repo, base_sha, head_sha = _feat_repo(case)
            state = _pr_state(base_sha, head_sha)
            if value is None:
                state["pr_view"]["12"].pop("state", None)
            else:
                state["pr_view"]["12"]["state"] = value
            h = Harness(case, repo, state)
            token = self._record_receipts(h, case, base_sha, head_sha)
            proc, payload = h.run("gate", "--token", token, "--pr", 12)
            assert proc.returncode == 3, (label, proc.stdout, proc.stderr)
            assert payload["error"] == "gh_unreadable", (label, payload)
            assert not any(
                row["event"] == "gate" for row in h.ledger_rows()
            ), label

    def test_round65_independent_cli_job_blank_motion_is_usage(
        self, tmp_path
    ):
        repo, main_sha = _setup_repo(
            tmp_path, _policy_text(motions='["bugs", "backlog"]')
        )
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)

        for motion in ("   ", "\t\n"):
            proc, payload = h.run(
                "job",
                "--token",
                token,
                "--item",
                "issue:1",
                "--motion",
                motion,
                "--title",
                "T",
            )
            assert proc.returncode == 2, (
                motion,
                proc.stdout,
                proc.stderr,
            )
            assert payload["error"] == "usage", (motion, payload)
            assert "motion" in payload["detail"], (motion, payload)
        assert not any(
            row["event"] == "job" for row in h.ledger_rows()
        )

        proc, payload = h.run(
            "job", "--token", token, "--item", "issue:1", "--title", "T"
        )
        assert proc.returncode == 2 and payload["error"] == "usage"

        proc, payload = h.run(
            "job",
            "--token",
            token,
            "--item",
            "issue:1",
            "--motion",
            "bugs",
            "--title",
            "T",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["motion"] == "bugs", payload
        job_rows = [
            row for row in h.ledger_rows() if row["event"] == "job"
        ]
        assert len(job_rows) == 1 and job_rows[0]["motion"] == "bugs"

        for motion in ("", "   "):
            proc, payload = h.run(
                "job",
                "--token",
                token,
                "--item",
                "issue:1",
                "--motion",
                motion,
            )
            assert proc.returncode == 2, (
                motion,
                proc.stdout,
                proc.stderr,
            )
            assert payload["error"] == "usage", (motion, payload)
        job_rows = [
            row for row in h.ledger_rows() if row["event"] == "job"
        ]
        assert len(job_rows) == 1 and job_rows[0]["motion"] == "bugs"

        proc, payload = h.run(
            "job",
            "--token",
            token,
            "--item",
            "issue:1",
            "--motion",
            "backlog",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["motion"] == "backlog", payload
        job_rows = [
            row for row in h.ledger_rows() if row["event"] == "job"
        ]
        assert job_rows[-1]["motion"] == "backlog"


class TestRound66RemediationCli:
    def test_round66_cold_66_s3_job_end_merge_ready_requires_pr(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path, _policy_text(motions='["bugs"]'))
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        proc, payload = h.run(
            "job",
            "--token",
            token,
            "--item",
            "issue:1",
            "--motion",
            "bugs",
            "--title",
            "T",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        job_id = payload["job_id"]
        proc, payload = h.run(
            "job-end",
            "--token",
            token,
            "--job",
            job_id,
            "--outcome",
            "merge-ready",
        )
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["missing_recorded_pr"], payload
        assert payload["job_id"] == job_id, payload
        assert (
            payload["detail"]
            == "merge-ready requires a recorded PR on the job"
        ), payload
        assert not any(
            row["event"] == "job-end" for row in h.ledger_rows()
        )
        proc, payload = h.run(
            "job-end",
            "--token",
            token,
            "--job",
            job_id,
            "--outcome",
            "abandoned",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        rows = [row for row in h.ledger_rows() if row["event"] == "job-end"]
        assert len(rows) == 1 and rows[0]["outcome"] == "abandoned", rows

    def test_round66_cold_66_s3_job_end_merge_ready_with_pr_control(
        self, tmp_path
    ):
        repo, main_sha = _setup_repo(tmp_path, _policy_text(motions='["bugs"]'))
        pr = {
            "number": 5,
            "title": "Owned PR",
            "author": {"login": "michael-wojcik"},
            "labels": [],
            "headRefOid": "a" * 40,
            "baseRefOid": main_sha,
            "headRefName": "auto-mode/x",
            "baseRefName": "main",
        }
        h = Harness(tmp_path, repo, _state(main_sha, pr_list=[pr]))
        token, _ = _begin(h)
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        proc, payload = h.run(
            "job",
            "--token",
            token,
            "--item",
            "issue:1",
            "--motion",
            "bugs",
            "--title",
            "T",
            "--pr",
            5,
            "--stage",
            "reviewed",
            "--head",
            "a" * 40,
            "--base",
            main_sha,
            "--review-doc",
            str(review_doc),
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        job_id = payload["job_id"]
        _append_gate_allow(h, 5, "a" * 40, main_sha)
        proc, payload = h.run(
            "job-end",
            "--token",
            token,
            "--job",
            job_id,
            "--outcome",
            "merge-ready",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["outcome"] == "merge-ready", payload
        rows = [row for row in h.ledger_rows() if row["event"] == "job-end"]
        assert len(rows) == 1 and rows[0]["outcome"] == "merge-ready", rows


class TestRound66IndependentCli:
    def _issue(self, number, title):
        return {"number": number, "title": title, "labels": [{"name": "bug"}]}

    def _open_pr(self, number, main_sha):
        return {
            "number": number,
            "title": f"PR {number}",
            "author": {"login": "michael-wojcik"},
            "labels": [],
            "headRefOid": "a" * 40,
            "baseRefOid": main_sha,
            "headRefName": f"auto-mode/{number}",
            "baseRefName": "main",
        }

    def _seed_rows(self, h, rows):
        h.state_dir.mkdir(parents=True, exist_ok=True)
        (h.state_dir / "ledger.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
        )

    def _job_row(self, job_id, item_key, pr, stage="implemented"):
        return {
            "v": 1,
            "event": "job",
            "at": "2026-12-26T00:00:00Z",
            "job_id": job_id,
            "run_id": "r1",
            "item_key": item_key,
            "motion": "bugs",
            "title": "T",
            "opens_pr": True,
            "stage": stage,
            "branch": None,
            "worktree": None,
            "plan_path": None,
            "pr": pr,
            "head_sha": None,
            "base_sha": None,
        }

    def test_round66_independent_cli_job_end_merge_ready_requires_pr(self, tmp_path):
        repo, main_sha = _setup_repo(tmp_path, _policy_text(motions='["bugs"]'))
        h = Harness(tmp_path, repo, _state(main_sha))
        token, _ = _begin(h)
        proc, payload = h.run(
            "job",
            "--token",
            token,
            "--item",
            "issue:1",
            "--motion",
            "bugs",
            "--title",
            "T",
            "--opens-pr",
            "--stage",
            "planned",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        no_pr_job = payload["job_id"]
        assert payload.get("pr") is None, payload
        proc, payload = h.run(
            "job-end",
            "--token",
            token,
            "--job",
            no_pr_job,
            "--outcome",
            "merge-ready",
        )
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["missing_recorded_pr"], payload
        assert payload["job_id"] == no_pr_job, payload
        assert (
            payload["detail"] == "merge-ready requires a recorded PR on the job"
        ), payload
        assert not any(
            row["event"] == "job-end" and row.get("outcome") == "merge-ready"
            for row in h.ledger_rows()
        ), h.ledger_rows()
        proc, payload = h.run(
            "job-end",
            "--token",
            token,
            "--job",
            no_pr_job,
            "--outcome",
            "parked",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)

        pr = self._open_pr(5, main_sha)
        h.set_state(
            _state(
                main_sha,
                pr_list=[pr],
                pr_view={"5": {"state": "OPEN", "mergedAt": None}},
            )
        )
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        proc, payload = h.run(
            "job",
            "--token",
            token,
            "--item",
            "issue:1",
            "--motion",
            "bugs",
            "--title",
            "T",
            "--pr",
            5,
            "--stage",
            "reviewed",
            "--head",
            "a" * 40,
            "--base",
            main_sha,
            "--review-doc",
            str(review_doc),
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        pr_job = payload["job_id"]
        _append_gate_allow(h, 5, "a" * 40, main_sha)
        proc, payload = h.run(
            "job-end",
            "--token",
            token,
            "--job",
            pr_job,
            "--outcome",
            "merge-ready",
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        ends = [
            row
            for row in h.ledger_rows()
            if row["event"] == "job-end" and row.get("job_id") == pr_job
        ]
        assert ends and ends[-1]["outcome"] == "merge-ready", ends

    def test_round66_independent_cli_select_ignores_pr_none_merge_ready(
        self, tmp_path
    ):
        repo, main_sha = _setup_repo(tmp_path, _policy_text(motions='["bugs"]'))
        issue = self._issue(1, "Bug one")
        h = Harness(tmp_path, repo, _state(main_sha, issue_list=[issue]))
        self._seed_rows(
            h,
            [
                self._job_row("j1", "issue:1", None),
                {
                    "v": 1,
                    "event": "job-end",
                    "at": "2026-12-26T00:05:00Z",
                    "job_id": "j1",
                    "outcome": "merge-ready",
                },
            ],
        )
        proc, payload = h.run("select")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["action"] == "start", payload
        assert payload["item"]["item_key"] == "issue:1", payload

        pr = self._open_pr(9, main_sha)
        h.set_state(
            _state(
                main_sha,
                issue_list=[issue],
                pr_list=[pr],
                pr_view={"9": {"state": "OPEN", "mergedAt": None}},
            )
        )
        self._seed_rows(
            h,
            [
                self._job_row("j2", "issue:1", 9, stage="reviewed"),
                {
                    "v": 1,
                    "event": "job-end",
                    "at": "2026-12-26T00:05:00Z",
                    "job_id": "j2",
                    "outcome": "merge-ready",
                },
            ],
        )
        proc, payload = h.run("select")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["action"] == "none", payload


class TestRound67RemediationCli:
    def _seed_ledger(self, h, rows):
        h.state_dir.mkdir(parents=True, exist_ok=True)
        (h.state_dir / "ledger.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
        )

    def _job_row(self, item_key, motion, title, pr=None):
        return {
            "v": 1,
            "event": "job",
            "at": "2026-12-26T00:00:00Z",
            "job_id": "j1",
            "run_id": "r1",
            "item_key": item_key,
            "motion": motion,
            "title": title,
            "opens_pr": True,
            "stage": "planned",
            "pr": pr,
        }

    def test_round67_select_starts_climb_with_pr_none_merge_ready(self, tmp_path):
        policy = _policy_text(
            motions='["climb"]',
            extra='[[climb_targets]]\nid = "perf"\ntitle = "Perf"\n',
        )
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        self._seed_ledger(
            h,
            [
                self._job_row("climb:perf", "climb", "Perf", pr=None),
                {
                    "v": 1,
                    "event": "job-end",
                    "at": "2026-12-26T00:05:00Z",
                    "job_id": "j1",
                    "outcome": "merge-ready",
                },
            ],
        )
        proc, payload = h.run("select")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["action"] == "start", payload
        assert payload["item"]["item_key"] == "climb:perf", payload
        assert payload["item"]["motion"] == "climb", payload
        assert "skipped" not in payload, payload

    def test_round67_select_starts_create_with_pr_none_merge_ready(self, tmp_path):
        import auto_mode

        policy = _policy_text(motions='["create"]')
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        title = "Add widget"
        key = auto_mode.create_item_key(auto_mode.normalize_title(title))
        self._seed_ledger(
            h,
            [
                self._job_row(key, "create", title, pr=None),
                {
                    "v": 1,
                    "event": "job-end",
                    "at": "2026-12-26T00:05:00Z",
                    "job_id": "j1",
                    "outcome": "merge-ready",
                },
            ],
        )
        proc, payload = h.run("select", "--proposal", title)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["action"] == "start", payload
        assert payload["item"]["item_key"] == key, payload
        assert payload["item"]["motion"] == "create", payload
        assert "skipped" not in payload, payload


class TestRound67IndependentCli:
    def _seed(self, h, rows):
        h.state_dir.mkdir(parents=True, exist_ok=True)
        (h.state_dir / "ledger.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
        )

    def _rows(self, item_key, motion, title, pr):
        return [
            {
                "v": 1,
                "event": "job",
                "at": "2026-12-26T00:00:00Z",
                "job_id": "j1",
                "run_id": "r1",
                "item_key": item_key,
                "motion": motion,
                "title": title,
                "opens_pr": True,
                "stage": "planned",
                "pr": pr,
            },
            {
                "v": 1,
                "event": "job-end",
                "at": "2026-12-26T00:05:00Z",
                "job_id": "j1",
                "outcome": "merge-ready",
            },
        ]

    def test_round67_independent_cli_climb_pr_none_and_pr_control(self, tmp_path):
        policy = _policy_text(
            motions='["climb"]',
            extra='[[climb_targets]]\nid = "perf"\ntitle = "Perf"\n',
        )
        repo, main_sha = _setup_repo(tmp_path, policy)
        h = Harness(tmp_path, repo, _state(main_sha))
        self._seed(h, self._rows("climb:perf", "climb", "Perf", None))
        proc, payload = h.run("select")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["action"] == "start", payload
        assert payload["item"]["item_key"] == "climb:perf", payload
        assert payload["item"]["motion"] == "climb", payload
        assert "skipped" not in payload, payload

        self._seed(h, self._rows("climb:perf", "climb", "Perf", 7))
        proc, payload = h.run("select")
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["action"] == "none", payload

    def test_round67_independent_cli_create_pr_none_and_pr_control(self, tmp_path):
        import auto_mode

        repo, main_sha = _setup_repo(tmp_path, _policy_text(motions='["create"]'))
        h = Harness(tmp_path, repo, _state(main_sha))
        title = "Add widget"
        key = auto_mode.create_item_key(auto_mode.normalize_title(title))
        self._seed(h, self._rows(key, "create", title, None))
        proc, payload = h.run("select", "--proposal", title)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["action"] == "start", payload
        assert payload["item"]["item_key"] == key, payload
        assert payload["item"]["motion"] == "create", payload
        assert "skipped" not in payload, payload

        self._seed(h, self._rows(key, "create", title, 7))
        proc, payload = h.run("select", "--proposal", title)
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert payload["action"] == "none", payload


class TestRound79Cli:
    HEAD = "a" * 40

    def _reviewed_job(self, tmp_path):
        repo, main_sha = _setup_repo(
            tmp_path, _policy_text(motions='["bugs"]')
        )
        pr = {
            "number": 5,
            "title": "Owned PR",
            "author": {"login": "michael-wojcik"},
            "labels": [],
            "headRefOid": self.HEAD,
            "baseRefOid": main_sha,
            "headRefName": "auto-mode/x",
            "baseRefName": "main",
        }
        h = Harness(tmp_path, repo, _state(main_sha, pr_list=[pr]))
        token, _ = _begin(h)
        review_doc = tmp_path / "review.md"
        review_doc.write_text("Reviewed.\n", encoding="utf-8")
        proc, payload = h.run(
            "job",
            "--token",
            token,
            "--item",
            "issue:1",
            "--motion",
            "bugs",
            "--title",
            "T",
            "--pr",
            5,
            "--stage",
            "reviewed",
            "--head",
            self.HEAD,
            "--base",
            main_sha,
            "--review-doc",
            str(review_doc),
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        return h, token, main_sha, payload["job_id"]

    def test_round79_cli_job_end_merge_ready_no_gate_row_refused(
        self, tmp_path
    ):
        h, token, _main_sha, job_id = self._reviewed_job(tmp_path)
        proc, payload = h.run(
            "job-end",
            "--token",
            token,
            "--job",
            job_id,
            "--outcome",
            "merge-ready",
        )
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["missing_gate_allow"], payload
        assert payload["job_id"] == job_id
        assert payload["pr"] == 5
        assert payload["detail"] == (
            "merge-ready requires a latest allow gate row for the "
            "job's recorded PR at its recorded head and base"
        )
        assert not any(
            row["event"] == "job-end" and row.get("job_id") == job_id
            for row in h.ledger_rows()
        )

    def test_round79_cli_job_end_merge_ready_stale_policy_refused(
        self, tmp_path
    ):
        h, token, main_sha, job_id = self._reviewed_job(tmp_path)
        live = _git_out(
            h.repo, "rev-parse", "main:.pact/auto-mode.toml"
        )
        stale = "f" * 40 if live != "f" * 40 else "0" * 40
        assert stale.lower() != live.lower()
        _append_gate_allow(
            h, 5, self.HEAD, main_sha, policy_sha=stale
        )
        proc, payload = h.run(
            "job-end",
            "--token",
            token,
            "--job",
            job_id,
            "--outcome",
            "merge-ready",
        )
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert payload["reasons"] == ["stale_gate_allow"], payload
        assert payload["job_id"] == job_id
        assert payload["pr"] == 5
        assert payload["detail"] == (
            "merge-ready requires the latest gate allow to match the "
            "current policy"
        )
        assert not any(
            row["event"] == "job-end" and row.get("job_id") == job_id
            for row in h.ledger_rows()
        )
