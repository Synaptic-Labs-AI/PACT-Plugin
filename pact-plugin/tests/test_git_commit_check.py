"""
Tests for git_commit_check.py — PreToolUse hook that validates git commits
for PACT protocol compliance (SECURITY hook).

Tests cover:
1. check_security: .env file detection, risky logging patterns
2. check_frontend_credentials: VITE_, REACT_APP_, NEXT_PUBLIC_ credential exposure
3. check_direct_api_calls: direct external API call detection in frontend code
4. check_env_file_in_gitignore: .gitignore validation for .env entries
5. check_hardcoded_secrets: API key patterns, Stripe keys, GitHub tokens, etc.
6. main: stdin JSON parsing, exit codes, error/warning routing
7. a staged file `git show` gives nothing for, by not answering or by an
   error exit: named by each scan that reads it, blocking, one line per
   file (TestUnreadableStagedFile)
8. a staged-file list git does not answer for, or answers with an error
   exit: blocked before any scan, with git's own reason when it wrote one
   (TestUnreadableStagedList)
9. a git that cannot be launched: the launch's OSError answers None, and the
   commit is blocked at the list (TestUnreadableStagedList)
10. the command taken for a commit, and the repository it runs in: options
    before `commit`, the `cd` before it, the variables set before it
    (TestWhereTheCommitRuns)
11. what the command shows beyond that: the commit among the words of any
    command and in a string handed to a shell, the directory a variable, an
    `export` or a wrapper's own option names, what the commit reads from the
    work tree, and a commit that is not placed (TestWhatTheCommandShows)
12. what three Bugbot threads found in that reader and the shapes of the
    same family the review added: the environment names that place a
    commit, what a commit naming paths reads (a brace in a path expanded
    as the shell expands it), a `git` among the words of another command
    reading its option values, a command substitution in a placing
    option, and a git command held in a variable or named by `echo` in a
    substitution (TestWhatBugbotFound)
13. what a later review lane found in that reader: a `<<` in shell
    arithmetic taken for a here-document, a here-document that never
    ends, an unchanged tracked key under the paths, a wrapper's directory
    option read only right after the wrapper, the fallback of one command
    without an arm, an echo redirected to a file, and an unset variable
    for `cd` (TestWhatTheLaneAdded)
14. what the next review found in that reader: a program word and a
    subcommand the command does not show, a string handed to a shell with
    escaped spaces or held in a variable, strings nested eight deep, a
    command read inside a substitution, a here-document a shell reads, a
    file an echo wrote, where an echo's words run, a string a child shell
    expands and a backquote after an option's value
    (TestWhatTheNextLaneFound)
"""
import io
import json
import os
import shutil
import subprocess
from unittest.mock import patch, MagicMock, call

import pytest


# ---------------------------------------------------------------------------
# check_security
# ---------------------------------------------------------------------------

class TestCheckSecurity:
    """Tests for check_security() — .env file detection and risky log patterns."""

    def test_detects_env_file(self):
        from git_commit_check import check_security
        errors = check_security([".env"])
        assert len(errors) == 1
        assert "environment file" in errors[0].lower()

    def test_detects_nested_env_file(self):
        from git_commit_check import check_security
        errors = check_security(["config/.env"])
        assert len(errors) == 1

    def test_detects_env_prefixed_file(self):
        from git_commit_check import check_security
        errors = check_security([".env.local"])
        assert len(errors) == 1

    def test_allows_non_env_files(self):
        from git_commit_check import check_security
        with patch("git_commit_check.get_staged_file_content", return_value="x = 1\n"):
            errors = check_security(["src/app.py", "README.md"])
        assert errors == []

    def test_detects_console_log_process_env(self):
        from git_commit_check import check_security
        with patch(
            "git_commit_check.get_staged_file_content",
            return_value=(
                "console.log("
                "process.env.SECRET)"
            ),
        ):
            errors = check_security(["src/app.js"])
        assert len(errors) >= 1
        assert any("pattern" in e.lower() for e in errors)

    def test_detects_print_os_environ(self):
        from git_commit_check import check_security
        with patch(
            "git_commit_check.get_staged_file_content",
            return_value=(
                "print(os."
                "environ['PASSWORD'])"
            ),
        ):
            errors = check_security(["main.py"])
        assert len(errors) >= 1

    def test_detects_console_log_password(self):
        from git_commit_check import check_security
        with patch(
            "git_commit_check.get_staged_file_content",
            return_value=(
                "console.log("
                "password)"
            ),
        ):
            errors = check_security(["src/login.ts"])
        assert len(errors) >= 1

    def test_detects_print_api_key(self):
        from git_commit_check import check_security
        with patch(
            "git_commit_check.get_staged_file_content",
            return_value=(
                "print("
                "api_key)"
            ),
        ):
            errors = check_security(["util.py"])
        assert len(errors) >= 1

    def test_detects_console_log_token(self):
        from git_commit_check import check_security
        with patch(
            "git_commit_check.get_staged_file_content",
            return_value=(
                "console.log("
                "token)"
            ),
        ):
            errors = check_security(["src/auth.js"])
        assert len(errors) >= 1

    def test_skips_non_code_files(self):
        from git_commit_check import check_security
        with patch("git_commit_check.get_staged_file_content") as mock_get:
            errors = check_security(["image.png", "data.csv"])
        mock_get.assert_not_called()
        assert errors == []

    def test_case_insensitive_matching(self):
        from git_commit_check import check_security
        with patch(
            "git_commit_check.get_staged_file_content",
            return_value=(
                "Console.Log("
                "PASSWORD)"
            ),
        ):
            errors = check_security(["src/app.js"])
        assert len(errors) >= 1

    def test_multiple_env_files(self):
        from git_commit_check import check_security
        errors = check_security([".env", "config/.env", ".env.production"])
        assert len(errors) == 3


# ---------------------------------------------------------------------------
# check_frontend_credentials
# ---------------------------------------------------------------------------

class TestCheckFrontendCredentials:
    """Tests for check_frontend_credentials() — frontend env var exposure."""

    def test_detects_vite_secret_key(self):
        from git_commit_check import check_frontend_credentials
        with patch("git_commit_check.get_staged_file_content",
                   return_value='const key = import.meta.env.VITE_API_SECRET'):
            errors = check_frontend_credentials(["src/App.tsx"])
        assert len(errors) >= 1
        assert "frontend credential" in errors[0].lower()

    def test_detects_react_app_token(self):
        from git_commit_check import check_frontend_credentials
        with patch("git_commit_check.get_staged_file_content",
                   return_value='process.env.REACT_APP_AUTH_TOKEN'):
            errors = check_frontend_credentials(["src/api.jsx"])
        assert len(errors) >= 1

    def test_detects_next_public_password(self):
        from git_commit_check import check_frontend_credentials
        with patch("git_commit_check.get_staged_file_content",
                   return_value='NEXT_PUBLIC_DB_PASSWORD = "abc"'):
            errors = check_frontend_credentials(["components/db.tsx"])
        assert len(errors) >= 1

    def test_detects_nuxt_public_credential(self):
        from git_commit_check import check_frontend_credentials
        with patch("git_commit_check.get_staged_file_content",
                   return_value='NUXT_PUBLIC_API_CREDENTIAL = "abc"'):
            errors = check_frontend_credentials(["pages/index.vue"])
        assert len(errors) >= 1

    def test_allows_non_credential_env_vars(self):
        from git_commit_check import check_frontend_credentials
        with patch("git_commit_check.get_staged_file_content",
                   return_value='const url = import.meta.env.VITE_API_URL'):
            errors = check_frontend_credentials(["src/App.tsx"])
        assert errors == []

    def test_skips_backend_files(self):
        """Non-frontend files should be skipped."""
        from git_commit_check import check_frontend_credentials
        with patch("git_commit_check.get_staged_file_content") as mock_get:
            errors = check_frontend_credentials(["server/api.py"])
        mock_get.assert_not_called()
        assert errors == []

    def test_checks_js_in_frontend_dir(self):
        """JS/TS files in frontend dirs should be checked."""
        from git_commit_check import check_frontend_credentials
        with patch("git_commit_check.get_staged_file_content",
                   return_value='VITE_API_KEY = "secret"'):
            errors = check_frontend_credentials(["src/config.js"])
        assert len(errors) >= 1

    def test_skips_js_in_non_frontend_dir(self):
        """JS/TS files NOT in frontend dirs should be skipped."""
        from git_commit_check import check_frontend_credentials
        with patch("git_commit_check.get_staged_file_content") as mock_get:
            errors = check_frontend_credentials(["scripts/build.js"])
        mock_get.assert_not_called()
        assert errors == []

    def test_svelte_file_detected(self):
        from git_commit_check import check_frontend_credentials
        with patch("git_commit_check.get_staged_file_content",
                   return_value='VITE_SECRET_KEY = "abc"'):
            errors = check_frontend_credentials(["src/App.svelte"])
        assert len(errors) >= 1


# ---------------------------------------------------------------------------
# check_direct_api_calls
# ---------------------------------------------------------------------------

class TestCheckDirectApiCalls:
    """Tests for check_direct_api_calls() — direct external API call warnings."""

    def test_detects_fetch_to_external_api(self):
        from git_commit_check import check_direct_api_calls
        with patch("git_commit_check.get_staged_file_content",
                   return_value='fetch("https://api.example.com/data")'):
            warnings = check_direct_api_calls(["src/service.tsx"])
        assert len(warnings) == 1
        assert "external API" in warnings[0]

    def test_detects_axios_to_external_api(self):
        from git_commit_check import check_direct_api_calls
        with patch("git_commit_check.get_staged_file_content",
                   return_value='axios.get("https://api.example.com/data")'):
            warnings = check_direct_api_calls(["src/service.jsx"])
        assert len(warnings) == 1

    def test_detects_stripe_api_call(self):
        from git_commit_check import check_direct_api_calls
        with patch("git_commit_check.get_staged_file_content",
                   return_value='fetch("https://api.stripe.com/v1/charges")'):
            warnings = check_direct_api_calls(["src/payment.tsx"])
        assert len(warnings) == 1
        assert "API" in warnings[0]

    def test_detects_openai_api_call(self):
        from git_commit_check import check_direct_api_calls
        with patch("git_commit_check.get_staged_file_content",
                   return_value='fetch("https://api.openai.com/v1/chat")'):
            warnings = check_direct_api_calls(["src/ai.jsx"])
        assert len(warnings) == 1

    def test_skips_backend_dirs(self):
        """Backend directories should be excluded even with frontend extensions."""
        from git_commit_check import check_direct_api_calls
        with patch("git_commit_check.get_staged_file_content") as mock_get:
            warnings = check_direct_api_calls(["server/api.ts"])
        mock_get.assert_not_called()
        assert warnings == []

    def test_one_warning_per_file(self):
        """Multiple patterns in one file should produce only one warning."""
        from git_commit_check import check_direct_api_calls
        content = (
            'fetch("https://api.stripe.com/v1/charges")\n'
            'fetch("https://api.openai.com/v1/chat")\n'
        )
        with patch("git_commit_check.get_staged_file_content",
                   return_value=content):
            warnings = check_direct_api_calls(["src/service.tsx"])
        assert len(warnings) == 1

    def test_allows_relative_api_calls(self):
        """Relative API calls (to own backend) should not trigger warnings."""
        from git_commit_check import check_direct_api_calls
        with patch("git_commit_check.get_staged_file_content",
                   return_value='fetch("/api/data")'):
            warnings = check_direct_api_calls(["src/service.tsx"])
        assert warnings == []

    def test_requires_frontend_dir_and_ext(self):
        """File must be in frontend dir AND have frontend extension."""
        from git_commit_check import check_direct_api_calls
        with patch("git_commit_check.get_staged_file_content") as mock_get:
            # Non-frontend ext in frontend dir
            warnings = check_direct_api_calls(["src/config.json"])
        mock_get.assert_not_called()
        assert warnings == []


# ---------------------------------------------------------------------------
# check_env_file_in_gitignore
# ---------------------------------------------------------------------------

IGNORE_CHANNELS = ["repo_gitignore", "parent_gitignore", "per_repo_exclude", "global_excludesfile"]


def _isolated_git_env(tmp_path, monkeypatch):
    """Apply the HOME/XDG/GIT_CONFIG_* overrides that isolate user-level git config.

    Prevents the developer's real `~/.config/git/ignore` or `core.excludesFile`
    from affecting test outcomes (false positives) and prevents tests from
    writing into real config (side-effect leakage). Critical for the
    `global_excludesfile` channel; cheap defense-in-depth for the others.

    Returns the `fake_home` path so the caller can place a global ignore file
    under `$fake_home/.config/git/ignore` when needed.
    """
    fake_home = tmp_path / "fake_home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(fake_home / ".config"))
    monkeypatch.delenv("GIT_CONFIG_GLOBAL", raising=False)
    monkeypatch.delenv("GIT_CONFIG_SYSTEM", raising=False)
    return fake_home


# The committer each real repository `_git_init` makes names in its own
# configuration. With the home directory isolated, git would look for one in
# the machine's: it finds none on a hosted runner and refuses to commit.
_COMMITTER = (("user.name", "t"), ("user.email", "t@example.invalid"))


def _git_init(path):
    """A real repository in `path` whose own configuration names its
    committer, so that a commit made in it needs nothing from the machine:
    not the commit a helper makes, not one an arm makes, not one made by a
    shell the arm starts (`bash -c "git commit ..."`). Every helper that
    makes a repository an arm may commit in starts it here. Returns
    `path`."""
    subprocess.run(["git", "init", "-q", "."], cwd=path, check=True, capture_output=True,
                   timeout=30)
    for name, value in _COMMITTER:
        subprocess.run(["git", "config", name, value], cwd=path, check=True,
                       capture_output=True, timeout=30)
    return path


@pytest.fixture
def git_repo_with_env_ignored(tmp_path, monkeypatch, request):
    """
    Create a tmp_path git repo where `.env` is ignored via ONE of four channels.
    Parametrize with `IGNORE_CHANNELS` to cover all four.

    Isolates user-level git config via HOME / XDG_CONFIG_HOME / GIT_CONFIG_GLOBAL /
    GIT_CONFIG_SYSTEM overrides so tests neither read from nor write to the
    developer's real global git config. chdirs into the appropriate subdirectory
    for each channel. Returns the cwd path.
    """
    if shutil.which("git") is None:
        pytest.skip("git not available on PATH")

    channel = request.param

    fake_home = _isolated_git_env(tmp_path, monkeypatch)

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "--quiet"], cwd=repo, check=True)

    if channel == "repo_gitignore":
        (repo / ".gitignore").write_text(".env\n")
        cwd = repo
    elif channel == "parent_gitignore":
        # .env ignored by PARENT's .gitignore; commit happens in subdir.
        (repo / ".gitignore").write_text(".env\n")
        subdir = repo / "subpkg"
        subdir.mkdir()
        cwd = subdir
    elif channel == "per_repo_exclude":
        (repo / ".git" / "info" / "exclude").write_text(".env\n")
        cwd = repo
    elif channel == "global_excludesfile":
        global_ignore = fake_home / ".config" / "git" / "ignore"
        global_ignore.parent.mkdir(parents=True)
        global_ignore.write_text(".env\n")
        # XDG default location; git check-ignore picks it up automatically
        # when XDG_CONFIG_HOME is set.
        cwd = repo
    else:
        raise ValueError(f"unknown channel: {channel}")

    monkeypatch.chdir(cwd)
    return cwd


class TestCheckEnvFileInGitignore:
    """Tests for check_env_file_in_gitignore() — delegates to `git check-ignore`.

    Shape per docs/architecture/fix-511-git-check-ignore.md §1:
      - 4 E2E positive (parametrized across ignore channels) — real git repo,
        `.env` ignored via each channel, assert `(True, None)`.
      - 1 E2E negative — real git repo, no ignore anywhere, assert VIOLATION
        with all three destinations named.
      - 5 mocked — branch matrix (exit 128, other non-zero, TimeoutExpired,
        FileNotFoundError, wrapper-args invariant).
      - 2 adversarial — `!.env` negation pattern (the false-positive the fix
        closes per arch §309) and Unicode-path cwd (cheap regression insurance
        for a SACROSANCT-surface hook).

    Assertion token contract (arch §0): the `VIOLATION` / `WARNING` substrings
    are the block/allow signal that `main()` triages on. Tests assert on these
    tokens, not on exit codes or blocking behavior at the function level.
    """

    # -------- E2E positive: parametrized per-channel --------

    @pytest.mark.parametrize(
        "git_repo_with_env_ignored", IGNORE_CHANNELS, indirect=True
    )
    def test_detects_env_ignored_across_all_channels(self, git_repo_with_env_ignored):
        from git_commit_check import check_env_file_in_gitignore
        is_protected, error = check_env_file_in_gitignore()
        assert is_protected is True
        assert error is None

    # -------- E2E negative --------

    def test_returns_violation_when_env_not_ignored_anywhere(
        self, tmp_path, monkeypatch
    ):
        if shutil.which("git") is None:
            pytest.skip("git not available on PATH")
        from git_commit_check import check_env_file_in_gitignore

        _isolated_git_env(tmp_path, monkeypatch)

        repo = tmp_path / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "--quiet"], cwd=repo, check=True)
        monkeypatch.chdir(repo)

        is_protected, error = check_env_file_in_gitignore()
        assert is_protected is False
        assert error is not None
        assert "VIOLATION" in error
        # All three destinations named per arch §5.
        assert ".gitignore" in error
        assert "~/.config/git/ignore" in error
        assert ".git/info/exclude" in error

    # -------- Mocked branch matrix --------

    def test_returns_warning_on_exit_128(self):
        from git_commit_check import check_env_file_in_gitignore
        mock_result = MagicMock()
        mock_result.returncode = 128
        with patch("shared.git_helpers.subprocess.run", return_value=mock_result):
            is_protected, error = check_env_file_in_gitignore()
        assert is_protected is False
        assert error is not None
        assert "WARNING" in error
        assert "VIOLATION" not in error
        assert "exit 128" in error
        # Shared log-grep invariant across every WARNING string (arch §5).
        assert "cannot verify .env protection" in error

    def test_returns_warning_on_unexpected_exit(self):
        from git_commit_check import check_env_file_in_gitignore
        mock_result = MagicMock()
        mock_result.returncode = 2
        with patch("shared.git_helpers.subprocess.run", return_value=mock_result):
            is_protected, error = check_env_file_in_gitignore()
        assert is_protected is False
        assert error is not None
        assert "WARNING" in error
        assert "VIOLATION" not in error
        assert "exited 2" in error
        # Shared log-grep invariant across every WARNING string (arch §5).
        assert "cannot verify .env protection" in error

    def test_handles_run_git_failure(self):
        """Merged: TimeoutExpired and FileNotFoundError collapse into one
        "could not be invoked" WARNING after run_git extraction (arch §8)."""
        from git_commit_check import check_env_file_in_gitignore
        # TimeoutExpired path
        with patch(
            "shared.git_helpers.subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd=["git"], timeout=5),
        ):
            is_protected, error = check_env_file_in_gitignore()
        assert is_protected is False
        assert error is not None
        assert "WARNING" in error
        assert "VIOLATION" not in error
        assert "could not be invoked" in error
        assert "cannot verify .env protection" in error

        # FileNotFoundError path
        with patch(
            "shared.git_helpers.subprocess.run",
            side_effect=FileNotFoundError("git"),
        ):
            is_protected, error = check_env_file_in_gitignore()
        assert is_protected is False
        assert error is not None
        assert "WARNING" in error
        assert "VIOLATION" not in error
        assert "could not be invoked" in error
        assert "cannot verify .env protection" in error

    def test_invokes_git_check_ignore_with_correct_args(self):
        """Wrapper-shape invariant: argv + capture_output + timeout are frozen.

        After F4 extraction, the subprocess.run call lives in shared.git_helpers.run_git;
        the caller's intent (no check=True, since exit 1 is the VIOLATION branch) is
        preserved structurally by run_git's signature (it does not pass check=True).
        """
        from git_commit_check import check_env_file_in_gitignore
        mock_result = MagicMock()
        mock_result.returncode = 0
        with patch(
            "shared.git_helpers.subprocess.run", return_value=mock_result
        ) as mock_run:
            check_env_file_in_gitignore()
        mock_run.assert_called_once()
        args, kwargs = mock_run.call_args
        assert args[0] == ["git", "check-ignore", "-q", ".env"]
        assert kwargs.get("capture_output") is True
        assert kwargs.get("timeout") == 5
        # check=True would raise on exit 1, swallowing the VIOLATION return.
        assert kwargs.get("check", False) is False

    # -------- Adversarial --------

    def test_negation_pattern_unignores_env_and_returns_violation(
        self, tmp_path, monkeypatch
    ):
        """`!.env` in a higher-priority source unignores `.env` from a lower one.

        Arch §309 names this as one of the false-positives the fix closes: the
        old substring read would see `.env` in some ignore file and approve
        the commit, missing a later `!.env` re-inclusion. Per gitignore(5),
        priority order is: command-line patterns > per-directory `.gitignore`
        (nearest wins) > `.git/info/exclude` > `core.excludesFile` (global).
        So `.env` in global ignore + `!.env` in repo `.gitignore` = not ignored.

        `git check-ignore -q` returns exit 1 when the final resolution is
        "not ignored," even via a negation pattern — the hook must surface
        that as a VIOLATION.
        """
        if shutil.which("git") is None:
            pytest.skip("git not available on PATH")
        from git_commit_check import check_env_file_in_gitignore

        fake_home = _isolated_git_env(tmp_path, monkeypatch)

        repo = tmp_path / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "--quiet"], cwd=repo, check=True)
        # Global ignore says "ignore .env"; repo-local .gitignore overrides.
        global_ignore = fake_home / ".config" / "git" / "ignore"
        global_ignore.parent.mkdir(parents=True)
        global_ignore.write_text(".env\n")
        (repo / ".gitignore").write_text("!.env\n")
        monkeypatch.chdir(repo)

        is_protected, error = check_env_file_in_gitignore()
        assert is_protected is False
        assert error is not None
        assert "VIOLATION" in error

    def test_unicode_and_space_in_cwd_path_does_not_break_invocation(
        self, tmp_path, monkeypatch
    ):
        """cwd containing Unicode/space characters must not break subprocess call.

        The subprocess argv passes `.env` literally (no path interpolation), so
        this test is currently a no-op regression guard. If a future refactor
        adds a path argument, this catches the breakage for a SACROSANCT-surface
        hook where subtle invocation bugs are silent-failure-prone.
        """
        if shutil.which("git") is None:
            pytest.skip("git not available on PATH")
        from git_commit_check import check_env_file_in_gitignore

        _isolated_git_env(tmp_path, monkeypatch)

        # Unicode + space in directory name — the ancestor cwd that
        # git check-ignore resolves `.env` relative to.
        repo = tmp_path / "rép o"
        repo.mkdir()
        subprocess.run(["git", "init", "--quiet"], cwd=repo, check=True)
        (repo / ".gitignore").write_text(".env\n")
        monkeypatch.chdir(repo)

        is_protected, error = check_env_file_in_gitignore()
        assert is_protected is True
        assert error is None


# ---------------------------------------------------------------------------
# Security residual E2E (arch §8 — git rm --cached .env must not block)
# ---------------------------------------------------------------------------


class TestSecurityResidualE2E:
    """End-to-end verification that untracking a previously-tracked .env is
    not flagged as a violation.

    The argv-level pin `test_get_staged_files_excludes_deletions` asserts the
    `--diff-filter=d` flag is on the argv; this class closes the semantic
    loop by driving `main()` end-to-end through a real git repo in the
    remediation state a user would be in (`.env` historically tracked, then
    `git rm --cached .env` staged alongside `.gitignore` updates). Asserts
    exit 0 with no VIOLATION on stderr.
    """

    def test_git_rm_cached_env_does_not_block_commit(
        self, tmp_path, monkeypatch, capsys
    ):
        if shutil.which("git") is None:
            pytest.skip("git not available on PATH")
        from git_commit_check import main

        _isolated_git_env(tmp_path, monkeypatch)

        repo = tmp_path / "repo"
        repo.mkdir()
        # Set a committer identity so the initial commit succeeds under our
        # isolated HOME (no user.name/user.email in the fake global config).
        env_cmd_args = {"cwd": repo, "check": True}
        subprocess.run(["git", "init", "--quiet"], **env_cmd_args)
        subprocess.run(["git", "config", "user.email", "test@example.invalid"], **env_cmd_args)
        subprocess.run(["git", "config", "user.name", "Test"], **env_cmd_args)

        # Stage 1: track .env historically (pre-remediation state).
        (repo / ".env").write_text("SECRET=sentinel\n")
        subprocess.run(["git", "add", ".env"], **env_cmd_args)
        subprocess.run(["git", "commit", "-m", "initial", "--quiet"], **env_cmd_args)

        # Stage 2: the user's remediation — ignore + untrack .env.
        (repo / ".gitignore").write_text(".env\n")
        subprocess.run(["git", "add", ".gitignore"], **env_cmd_args)
        subprocess.run(["git", "rm", "--cached", ".env", "--quiet"], **env_cmd_args)

        monkeypatch.chdir(repo)

        # Drive main() with a plausible `git commit` stdin payload.
        input_data = {"tool_input": {"command": "git commit -m 'remove .env'"}}
        with patch("sys.stdin", io.StringIO(json.dumps(input_data))):
            with pytest.raises(SystemExit) as exc:
                main()

        # Exit 0 = commit allowed. Exit 2 would mean VIOLATION fired.
        assert exc.value.code == 0, (
            "git rm --cached .env staged alongside a new .gitignore must not "
            "block the commit — the deletion has no staged content and .env is "
            "now ignored."
        )
        # Defense in depth: even if exit 0, confirm no VIOLATION string surfaced.
        captured = capsys.readouterr()
        assert "VIOLATION" not in captured.err
        # Belt-and-suspenders: guard the false-pass where main()'s outer
        # try/except swallows an unexpected error and exits 0 with
        # "Hook Error" on stderr. Without this, a regression that broke
        # main() would silently pass this test on exit-code alone.
        assert "Hook Error" not in captured.err


# ---------------------------------------------------------------------------
# check_hardcoded_secrets
# ---------------------------------------------------------------------------

class TestCheckHardcodedSecrets:
    """Tests for check_hardcoded_secrets() — API key and secret detection."""

    def test_detects_openai_key(self):
        from git_commit_check import check_hardcoded_secrets
        content = ('api_key = "sk-' 'FAKE00000000000000000000000000"')
        with patch("git_commit_check.get_staged_file_content",
                   return_value=content):
            errors = check_hardcoded_secrets(["config.py"])
        assert len(errors) >= 1

    def test_detects_stripe_live_key(self):
        from git_commit_check import check_hardcoded_secrets
        content = ('key = "sk_live_' 'FAKE0000000000000000"')
        with patch("git_commit_check.get_staged_file_content",
                   return_value=content):
            errors = check_hardcoded_secrets(["payment.py"])
        assert len(errors) >= 1
        assert any("stripe" in e.lower() for e in errors)

    def test_detects_stripe_test_key(self):
        from git_commit_check import check_hardcoded_secrets
        content = ('key = "sk_test_' 'FAKE0000000000000000"')
        with patch("git_commit_check.get_staged_file_content",
                   return_value=content):
            errors = check_hardcoded_secrets(["payment.py"])
        assert len(errors) >= 1

    def test_detects_github_pat(self):
        from git_commit_check import check_hardcoded_secrets
        content = ('token = "ghp_' 'FAKE00000000000000000000000000000000"')
        with patch("git_commit_check.get_staged_file_content",
                   return_value=content):
            errors = check_hardcoded_secrets(["deploy.py"])
        assert len(errors) >= 1
        assert any("github" in e.lower() for e in errors)

    def test_detects_github_oauth_token(self):
        from git_commit_check import check_hardcoded_secrets
        content = ('token = "gho_' 'FAKE00000000000000000000000000000000"')
        with patch("git_commit_check.get_staged_file_content",
                   return_value=content):
            errors = check_hardcoded_secrets(["auth.py"])
        assert len(errors) >= 1

    def test_detects_slack_token(self):
        from git_commit_check import check_hardcoded_secrets
        content = ('token = "xoxb-' '1234567890-abcdefgh"')
        with patch("git_commit_check.get_staged_file_content",
                   return_value=content):
            errors = check_hardcoded_secrets(["slack.py"])
        assert len(errors) >= 1
        assert any("slack" in e.lower() for e in errors)

    def test_detects_generic_api_key_assignment(self):
        from git_commit_check import check_hardcoded_secrets
        content = ('api_key = "' 'abcdefghijklmnopqrstuvwxyz1234"')
        with patch("git_commit_check.get_staged_file_content",
                   return_value=content):
            errors = check_hardcoded_secrets(["config.py"])
        assert len(errors) >= 1

    def test_detects_hardcoded_password(self):
        from git_commit_check import check_hardcoded_secrets
        content = ('password = "' 'my_super_secret_' 'password"')
        with patch("git_commit_check.get_staged_file_content",
                   return_value=content):
            errors = check_hardcoded_secrets(["db.py"])
        assert len(errors) >= 1

    def test_detects_aws_access_key_id(self):
        from git_commit_check import check_hardcoded_secrets
        content = ('aws_key = "AKIA' 'IOSFODNN7EXAMPLE"')
        with patch("git_commit_check.get_staged_file_content",
                   return_value=content):
            errors = check_hardcoded_secrets(["config.py"])
        assert len(errors) >= 1
        assert any("aws" in e.lower() for e in errors)

    def test_ignores_non_akia_aws_prefix(self):
        """Only AKIA prefix indicates long-term AWS keys; ASIA is temporary."""
        from git_commit_check import check_hardcoded_secrets
        content = 'key = "NOTAKIA0000000000000"'
        with patch("git_commit_check.get_staged_file_content",
                   return_value=content):
            errors = check_hardcoded_secrets(["config.py"])
        assert not any("aws" in e.lower() for e in errors)

    def test_detects_rsa_private_key(self):
        from git_commit_check import check_hardcoded_secrets
        content = ('-----BEGIN ' 'RSA PRIVATE KEY-----' '\nMIIE...')
        with patch("git_commit_check.get_staged_file_content",
                   return_value=content):
            errors = check_hardcoded_secrets(["deploy.py"])
        assert len(errors) >= 1
        assert any("private key" in e.lower() for e in errors)

    def test_detects_generic_private_key(self):
        from git_commit_check import check_hardcoded_secrets
        content = ('-----BEGIN '
                   'PRIVATE KEY-----'
                   '\nMIIE...')
        with patch("git_commit_check.get_staged_file_content",
                   return_value=content):
            errors = check_hardcoded_secrets(["certs.py"])
        assert len(errors) >= 1
        assert any("private key" in e.lower() for e in errors)

    def test_detects_ec_private_key(self):
        from git_commit_check import check_hardcoded_secrets
        content = ('-----BEGIN EC '
                   'PRIVATE KEY-----'
                   '\nMHQC...')
        with patch("git_commit_check.get_staged_file_content",
                   return_value=content):
            errors = check_hardcoded_secrets(["crypto.py"])
        assert len(errors) >= 1
        assert any("private key" in e.lower() for e in errors)

    def test_detects_openssh_private_key(self):
        from git_commit_check import check_hardcoded_secrets
        content = ('-----BEGIN OPENSSH '
                   'PRIVATE KEY-----'
                   '\nb3Blbn...')
        with patch("git_commit_check.get_staged_file_content",
                   return_value=content):
            errors = check_hardcoded_secrets(["ssh.py"])
        assert len(errors) >= 1
        assert any("private key" in e.lower() for e in errors)

    def test_ignores_public_key_header(self):
        """Public keys are not secrets and should not trigger."""
        from git_commit_check import check_hardcoded_secrets
        content = '-----BEGIN PUBLIC KEY-----\nMIIB...'
        with patch("git_commit_check.get_staged_file_content",
                   return_value=content):
            errors = check_hardcoded_secrets(["keys.py"])
        assert not any("private key" in e.lower() for e in errors)

    def test_detects_jwt_token(self):
        from git_commit_check import check_hardcoded_secrets
        # Realistic JWT structure: header.payload.signature
        content = ('token = "eyJ'
                   'hbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abc123def456_signature"')
        with patch("git_commit_check.get_staged_file_content",
                   return_value=content):
            errors = check_hardcoded_secrets(["auth.py"])
        assert len(errors) >= 1
        assert any("jwt" in e.lower() for e in errors)

    def test_ignores_short_eyj_string(self):
        """Short 'eyJ' strings that aren't full JWTs should not trigger."""
        from git_commit_check import check_hardcoded_secrets
        content = 'x = "eyJhbGci"'  # Too short, missing dot-separated segments
        with patch("git_commit_check.get_staged_file_content",
                   return_value=content):
            errors = check_hardcoded_secrets(["config.py"])
        assert not any("jwt" in e.lower() for e in errors)

    def test_allows_short_values(self):
        """Short values (< 8 chars for password, < 20 for keys) should not trigger."""
        from git_commit_check import check_hardcoded_secrets
        content = 'password = "short"'
        with patch("git_commit_check.get_staged_file_content",
                   return_value=content):
            errors = check_hardcoded_secrets(["config.py"])
        assert errors == []

    def test_skips_non_code_files(self):
        from git_commit_check import check_hardcoded_secrets
        with patch("git_commit_check.get_staged_file_content") as mock_get:
            errors = check_hardcoded_secrets(["image.png", "data.csv"])
        mock_get.assert_not_called()
        assert errors == []

    def test_truncates_long_match_preview(self):
        """Match preview should be truncated at 30 chars."""
        from git_commit_check import check_hardcoded_secrets
        long_key = "a" * 50
        content = f'api_key = "{long_key}"'
        with patch("git_commit_check.get_staged_file_content",
                   return_value=content):
            errors = check_hardcoded_secrets(["config.py"])
        assert len(errors) >= 1
        assert "..." in errors[0]


# ---------------------------------------------------------------------------
# get_staged_files / get_staged_file_content
# ---------------------------------------------------------------------------

class TestGitHelpers:
    """Tests for git subprocess helper functions."""

    def test_get_staged_files_success(self):
        from git_commit_check import get_staged_files
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = b"file1.py\0file2.js\0"
        with patch("shared.git_helpers.subprocess.run", return_value=mock_result):
            files = get_staged_files()
        assert files == ["file1.py", "file2.js"]

    def test_get_staged_files_empty(self):
        from git_commit_check import get_staged_files
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = ""
        with patch("shared.git_helpers.subprocess.run", return_value=mock_result):
            files = get_staged_files()
        assert files == []

    def test_get_staged_files_non_zero_returncode(self):
        """A non-zero exit is git's error, not an empty list: the status is
        answered so `main()` can name it. No CalledProcessError is raised."""
        from git_commit_check import get_staged_files
        mock_result = MagicMock()
        mock_result.returncode = 1
        with patch("shared.git_helpers.subprocess.run", return_value=mock_result):
            files = get_staged_files()
        assert files == 1

    def test_get_staged_files_timeout(self):
        """A timeout is None, not an empty list: `main()` blocks on it."""
        from git_commit_check import get_staged_files
        import subprocess
        with patch("shared.git_helpers.subprocess.run",
                   side_effect=subprocess.TimeoutExpired(cmd=["git"], timeout=5)):
            files = get_staged_files()
        assert files is None

    def test_get_staged_files_git_not_installed(self):
        """A missing git is None too: the launch failed, so no list arrived."""
        from git_commit_check import get_staged_files
        with patch("shared.git_helpers.subprocess.run", side_effect=FileNotFoundError("git")):
            files = get_staged_files()
        assert files is None

    @pytest.mark.parametrize("refusal", [
        PermissionError(13, "Permission denied", "git"),
        BlockingIOError(11, "Resource temporarily unavailable"),
    ], ids=["not-executable", "launch-refused"])
    def test_a_git_that_cannot_be_launched_answers_none(self, refusal):
        """The launch fails for another reason than a missing binary: git is
        on PATH without the exec bit, or the launch is refused. Before, that
        OSError left `run_git` and the hook's catch-all allowed the commit
        with nothing scanned. Now any OSError of the launch answers None, and
        neither reader takes None for an answer."""
        from git_commit_check import get_staged_file_content, get_staged_files

        with patch("shared.git_helpers.subprocess.run", side_effect=refusal):
            assert get_staged_files() is None
            assert get_staged_file_content("a.py") is None

    def _undecodable_name_repo(self, tmp_path, monkeypatch):
        """A real repo with an isolated git config, cwd inside it."""
        if shutil.which("git") is None:
            pytest.skip("git not available on PATH")
        _isolated_git_env(tmp_path, monkeypatch)
        repo = tmp_path / "repo"
        repo.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
        subprocess.run(
            ["git", "init", "-q", "."], cwd=repo, env=env, check=True,
            capture_output=True, timeout=30,
        )
        monkeypatch.chdir(repo)
        return repo, env

    @staticmethod
    def _stage(repo, env, *names):
        for name in names:
            (repo / name).write_text("SECRET=1\n", encoding="utf-8")
        subprocess.run(
            ["git", "add", "-A"], cwd=repo, env=env, check=True,
            capture_output=True, timeout=30,
        )

    def test_the_staged_name_survives_gits_quoting(self, tmp_path, monkeypatch):
        """D-1 LAYER 1, the defect under the DEFAULT config: git prints 0xff
        as the ASCII text `\\377` and quotes the path, so the name arrives
        mangled. The arm fails on the name itself, before any scan runs."""
        from git_commit_check import get_staged_files

        repo, env = self._undecodable_name_repo(tmp_path, monkeypatch)
        name = os.fsdecode(b"lead-\xff.txt")
        self._stage(repo, env, name)

        staged = get_staged_files()

        assert [os.fsencode(n) for n in staged] == [os.fsencode(name)], (
            f"git's C-quoting was decoded instead of removed: {staged}"
        )

    def test_the_staged_name_survives_a_locale_decode(self, tmp_path, monkeypatch):
        """D-1 LAYER 2, the narrower case: with `core.quotePath=false` git
        prints the raw bytes, and HEAD raised UnicodeDecodeError inside the
        hook. A separate arm because layer 1's fix does not make it raise."""
        from git_commit_check import get_staged_files

        repo, env = self._undecodable_name_repo(tmp_path, monkeypatch)
        subprocess.run(
            ["git", "config", "core.quotePath", "false"], cwd=repo, env=env,
            check=True, capture_output=True, timeout=30,
        )
        name = os.fsdecode(b"lead-\xff.txt")
        self._stage(repo, env, name)

        staged = get_staged_files()

        assert [os.fsencode(n) for n in staged] == [os.fsencode(name)]

    def test_an_undecodable_env_name_is_still_flagged(
        self, tmp_path, monkeypatch
    ):
        """D-1'S SECURITY CONSEQUENCE, with its OWN assertion: under the
        default config HEAD saw `"evil-\\377.env"`, which ends in a quote, so
        `.endswith('.env')` missed it. This arm asserts the scan's verdict,
        not the name, so it fails independently of the two above."""
        from git_commit_check import check_security, get_staged_files

        repo, env = self._undecodable_name_repo(tmp_path, monkeypatch)
        name = os.fsdecode(b"evil-\xff.env")
        self._stage(repo, env, name)

        staged = get_staged_files()

        assert any(
            "SACROSANCT VIOLATION" in error for error in check_security(staged)
        ), f"the .env suffix test missed an undecodable name: {staged}"

    def test_get_staged_file_content_decodes_binary_instead_of_raising(
        self, tmp_path, monkeypatch
    ):
        """The adjacent content case: a staged BINARY file used to raise
        UnicodeDecodeError, and the hook's catch-all then allowed the commit
        with every scan skipped. The ASCII runs still reach the regexes."""
        from git_commit_check import get_staged_file_content

        if shutil.which("git") is None:
            pytest.skip("git not available on PATH")
        _isolated_git_env(tmp_path, monkeypatch)
        repo = tmp_path / "repo"
        repo.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
        subprocess.run(
            ["git", "init", "-q", "."], cwd=repo, env=env, check=True,
            capture_output=True, timeout=30,
        )
        monkeypatch.chdir(repo)
        (repo / "blob.bin").write_bytes(b"\x00\xff\xfe password='hunter2'\x80\n")
        subprocess.run(
            ["git", "add", "-A"], cwd=repo, env=env, check=True,
            capture_output=True, timeout=30,
        )

        content = get_staged_file_content("blob.bin")

        assert isinstance(content, str)
        assert "password" in content

    def test_get_staged_files_invokes_with_timeout(self):
        """Wrapper-args invariant: timeout=5 must be passed to subprocess.run."""
        from git_commit_check import get_staged_files
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = ""
        with patch("shared.git_helpers.subprocess.run", return_value=mock_result) as mock_run:
            get_staged_files()
        assert mock_run.called
        _, kwargs = mock_run.call_args
        assert kwargs.get("timeout") == 5

    def test_get_staged_files_excludes_deletions(self):
        """Security residual: `git rm --cached .env` deletion must not be
        scanned as an added file. Argv passed to git MUST include
        `--diff-filter=d` so deletion-only stagings are filtered out before
        the downstream security checks run."""
        from git_commit_check import get_staged_files
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = ""
        with patch("shared.git_helpers.subprocess.run", return_value=mock_result) as mock_run:
            get_staged_files()
        args, _ = mock_run.call_args
        assert args[0] == [
            "git", "diff", "--name-only", "--cached", "--diff-filter=d", "-z"
        ]

    def test_get_staged_file_content_success(self):
        from git_commit_check import get_staged_file_content
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = b"file content here"
        with patch("shared.git_helpers.subprocess.run", return_value=mock_result):
            content = get_staged_file_content("test.py")
        assert content == "file content here"

    def test_get_staged_file_content_non_zero_returncode(self):
        """A non-zero exit of `show` is an error, not an empty file: the exit
        status is answered, as the list's is (no CalledProcessError), and the
        scans name the file with it (TestUnreadableStagedFile)."""
        from git_commit_check import get_staged_file_content
        mock_result = MagicMock()
        mock_result.returncode = 128
        mock_result.stderr = b"fatal: bad object :missing.py\n"
        with patch("shared.git_helpers.subprocess.run", return_value=mock_result):
            content = get_staged_file_content("missing.py")
        assert content == 128

    def test_get_staged_file_content_timeout(self):
        """A timeout is not an empty read: git did not answer, so no scan
        read the file. The scans that ask name it and the commit is blocked
        (TestUnreadableStagedFile)."""
        from git_commit_check import get_staged_file_content
        import subprocess
        with patch("shared.git_helpers.subprocess.run",
                   side_effect=subprocess.TimeoutExpired(cmd=["git"], timeout=5)):
            content = get_staged_file_content("missing.py")
        assert content is None

    def test_get_staged_file_content_git_not_installed(self):
        """A missing git did not answer either: None, not an empty read."""
        from git_commit_check import get_staged_file_content
        with patch("shared.git_helpers.subprocess.run", side_effect=FileNotFoundError("git")):
            content = get_staged_file_content("missing.py")
        assert content is None

    def test_get_staged_file_content_invokes_with_timeout(self):
        """Wrapper-args invariant: timeout=5 must be passed to subprocess.run."""
        from git_commit_check import get_staged_file_content
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = ""
        with patch("shared.git_helpers.subprocess.run", return_value=mock_result) as mock_run:
            get_staged_file_content("any.py")
        assert mock_run.called
        _, kwargs = mock_run.call_args
        assert kwargs.get("timeout") == 5

    def test_get_staged_file_content_waits_as_long_as_the_message_says(self):
        """The wait the block message names is the wait the read uses: the
        `show` call carries `_READ_SECONDS` itself. `run_git`'s default wait is
        the same number, so a call that fell back to it would still satisfy
        `test_get_staged_file_content_invokes_with_timeout` while the message
        named a wait of its own."""
        import git_commit_check
        from git_commit_check import get_staged_file_content

        answered = MagicMock(returncode=0, stdout=b"")
        with patch("git_commit_check.run_git", return_value=answered) as asked:
            assert get_staged_file_content("any.py") == ""

        _, options = asked.call_args
        assert options.get("timeout") == git_commit_check._READ_SECONDS


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

class TestMain:
    """Tests for main() entry point — stdin parsing, exit codes, integration."""

    def test_allows_non_commit_command(self, capsys):
        from git_commit_check import main
        input_data = {"tool_input": {"command": "git status"}}
        with patch("sys.stdin", io.StringIO(json.dumps(input_data))):
            with pytest.raises(SystemExit) as exc:
                main()
        assert exc.value.code == 0
        captured = capsys.readouterr()
        assert json.loads(captured.out) == {"suppressOutput": True}

    def test_allows_commit_with_no_staged_files(self):
        from git_commit_check import main
        input_data = {"tool_input": {"command": "git commit -m 'test'"}}
        with patch("sys.stdin", io.StringIO(json.dumps(input_data))):
            with patch("git_commit_check.get_staged_files", return_value=[]):
                with pytest.raises(SystemExit) as exc:
                    main()
        assert exc.value.code == 0

    def test_blocks_commit_with_security_errors(self):
        from git_commit_check import main
        input_data = {"tool_input": {"command": "git commit -m 'test'"}}
        with patch("sys.stdin", io.StringIO(json.dumps(input_data))):
            with patch("git_commit_check.get_staged_files",
                       return_value=[".env"]):
                with patch("git_commit_check.check_env_file_in_gitignore",
                           return_value=(True, None)):
                    with pytest.raises(SystemExit) as exc:
                        main()
        assert exc.value.code == 2

    def test_allows_clean_commit(self):
        from git_commit_check import main
        input_data = {"tool_input": {"command": "git commit -m 'test'"}}
        with patch("sys.stdin", io.StringIO(json.dumps(input_data))):
            with patch("git_commit_check.get_staged_files",
                       return_value=["src/app.py"]):
                with patch("git_commit_check.get_staged_file_content",
                           return_value="print('hello')"):
                    with patch("git_commit_check.check_env_file_in_gitignore",
                               return_value=(True, None)):
                        with pytest.raises(SystemExit) as exc:
                            main()
        assert exc.value.code == 0

    def test_handles_invalid_json_stdin(self):
        from git_commit_check import main
        with patch("sys.stdin", io.StringIO("not json")):
            with pytest.raises(SystemExit) as exc:
                main()
        assert exc.value.code == 0  # Errors don't block

    def test_handles_missing_tool_input(self):
        from git_commit_check import main
        input_data = {}
        with patch("sys.stdin", io.StringIO(json.dumps(input_data))):
            with pytest.raises(SystemExit) as exc:
                main()
        assert exc.value.code == 0

    def test_warnings_dont_block(self):
        """Direct API call warnings should not block commits."""
        from git_commit_check import main
        input_data = {"tool_input": {"command": "git commit -m 'test'"}}
        with (
            patch("sys.stdin", io.StringIO(json.dumps(input_data))),
            patch("git_commit_check.get_staged_files",
                  return_value=["src/api.tsx"]),
            patch("git_commit_check.check_security", return_value=[]),
            patch("git_commit_check.check_hardcoded_secrets", return_value=[]),
            patch("git_commit_check.check_frontend_credentials",
                  return_value=[]),
            patch("git_commit_check.check_direct_api_calls",
                  return_value=["Warning: direct API call"]),
            patch("git_commit_check.check_env_file_in_gitignore",
                  return_value=(True, None)),
        ):
            with pytest.raises(SystemExit) as exc:
                main()
        assert exc.value.code == 0


# ---------------------------------------------------------------------------
# The commit-time scan must not block its own maintenance
# ---------------------------------------------------------------------------

class TestTheScanDoesNotBlockItself:
    """This hook carries the detection patterns and its test file carries the
    credentials those patterns are tested with. No path is exempt from the
    scan: the literals are split (or built from fragments) so the SOURCE never
    contains a contiguous match, while the compiled patterns are unchanged.
    """

    _HOOK_SOURCE = os.path.join(
        os.path.dirname(__file__), os.pardir, "hooks", "git_commit_check.py"
    )

    def test_the_hook_and_its_tests_carry_no_match_of_their_own(self):
        """Every file is scanned, including these two, so their own text must
        produce zero findings or the hook denies its own maintenance. A
        fixture added as one contiguous literal turns this RED."""
        from git_commit_check import check_hardcoded_secrets, check_security

        sources = {
            "hooks/git_commit_check.py": self._HOOK_SOURCE,
            "tests/test_git_commit_check.py": __file__,
        }

        def read_from_disk(name, where=None):
            with open(sources[name], "rb") as handle:
                return handle.read().decode("utf-8", "surrogateescape")

        with patch(
            "git_commit_check.get_staged_file_content",
            side_effect=read_from_disk,
        ):
            findings = check_security(list(sources)) + check_hardcoded_secrets(
                list(sources)
            )

        assert findings == [], findings

    def test_a_consumer_file_at_the_hooks_own_paths_is_scanned(self):
        """A consumer repository may hold its own file at either path. A real
        secret there must be denied; a path exemption would let it through."""
        from git_commit_check import check_hardcoded_secrets

        secret = 'key = "AKIA' + "Z" * 16 + '"'
        with patch(
            "git_commit_check.get_staged_file_content", return_value=secret
        ):
            for path in (
                "hooks/git_commit_check.py",
                "tests/test_git_commit_check.py",
                "pact-plugin/hooks/git_commit_check.py",
                "pact-plugin/tests/test_git_commit_check.py",
            ):
                errors = check_hardcoded_secrets([path])
                assert any("AWS access key ID" in e for e in errors), (
                    path, errors
                )

    def test_the_split_azure_pattern_still_matches_a_genuine_string(self):
        """The adjacent literals join at compile time, so a real connection
        string still produces the Azure SQL violation."""
        from git_commit_check import check_hardcoded_secrets

        sample = (
            "Server=tcp:"
            "srv.database.windows.net,1433;"
            "Password"
            "="
            "hunter2"
        )
        with patch(
            "git_commit_check.get_staged_file_content", return_value=sample
        ):
            errors = check_hardcoded_secrets(["src/config.py"])

        assert any("Azure SQL" in error for error in errors), errors

    def test_a_foreign_file_with_the_same_basename_is_still_scanned(self):
        """A directory that merely carries the hook's filename is scanned like
        any other file, and a secret inside it is caught."""
        from git_commit_check import check_hardcoded_secrets

        secret = (
            'key = "sk_live_'
            'FAKE0123456789abcdefghij"'
        )
        with patch(
            "git_commit_check.get_staged_file_content", return_value=secret
        ):
            foreign_hook = check_hardcoded_secrets(
                ["vendor/hooks/git_commit_check.py"]
            )
            foreign_test = check_hardcoded_secrets(
                ["some/other/tests/test_git_commit_check.py"]
            )

        assert any("Stripe live" in error for error in foreign_hook), (
            foreign_hook
        )
        assert any("Stripe live" in error for error in foreign_test), (
            foreign_test
        )


# ---------------------------------------------------------------------------
# A staged file `git show` does not answer for
# ---------------------------------------------------------------------------

# Built by pieces, as the seam module's arm builds it: this file is staged
# too, and the hook scans its own source.
_UNSCANNED_KEY = 'key = "' + "sk-" + "x" * 24 + '"\n'
# The same reason: one line that matches exactly one log-secret pattern.
_LOGGED_ENV = "console." + "log(process.env.UR" + "L)"
# What a block prints above its lines and below them: a head that says what
# the block holds, and a pointer that fits it.
_VIOLATION_BLOCK = ("Error: PACT Security Violation",
                    "See SACROSANCT rules in CLAUDE.md for guidance.")
_INCOMPLETE_BLOCK = ("Error: PACT commit check failed",
                     "No violation was found: each file named above could not be read, "
                     "so its scans did not run.")


class TestUnreadableStagedFile:
    """What each scan does with a staged file `git show` gave nothing for:
    None (git did not answer), or the exit status of a `show` that exited
    non-zero. Neither is an empty file. No scan read it, so each blocking
    scan that reads the file names it, with the wait or the exit code as the
    cause, and goes on to the next; the warning-only scan skips it, the file
    is read once in one run, and the commit is blocked.

    The arms here inject None by patching `get_staged_file_content`, so they
    do not show that a `show` git does not answer for comes out of that
    function as None. That link is pinned elsewhere: in TestGitHelpers, by
    the timeout and missing-git arms of `get_staged_file_content`, and in
    tests/test_session_hooks_git_stall.py, by the arm that runs the real
    `git_commit_check.py` behind a `show` that never answers. One arm below
    starts one step higher, at `run_git`. The block these messages make is
    headed as an incomplete check when no violation is in it; an arm pins
    the head and the closing pointer for each of the three kinds of block."""

    @pytest.mark.parametrize("scan, files, next_content, found_in_next", [
        ("check_security", ["a.py", "b.py"], _LOGGED_ENV,
         "SECURITY: Potential secret exposure in log in b.py"),
        ("check_hardcoded_secrets", ["a.py", "b.py"], _UNSCANNED_KEY,
         "Potential OpenAI API key in b.py"),
        ("check_frontend_credentials", ["a.jsx", "b.jsx"], "const key = VITE_API_KEY",
         "SACROSANCT VIOLATION: Frontend credential exposure in b.jsx"),
    ], ids=["security", "hardcoded-secrets", "frontend-credentials"])
    def test_each_blocking_scan_names_the_file_and_reads_the_next_one(
            self, scan, files, next_content, found_in_next):
        import git_commit_check

        with patch("git_commit_check.get_staged_file_content",
                   side_effect=[None, next_content]):
            errors = getattr(git_commit_check, scan)(files)

        assert errors[0] == git_commit_check._could_not_read(files[0]), errors
        assert len(errors) == 2 and found_in_next in errors[1], errors

    def test_the_message_names_the_file_the_wait_and_the_next_step(self):
        """A user whose `show` is merely slow needs to know it was a wait and
        what to do: unstage the file to commit the other changes. The file
        itself has no way round the block."""
        import git_commit_check

        message = git_commit_check._could_not_read("big.py")

        assert message == (
            "COMMIT CHECK INCOMPLETE: staged file big.py could not be read "
            "(git did not answer within 5 s); "
            "its scans did not run. To commit the other changes, unstage this "
            "file: a file git cannot read in time cannot be scanned here"
        )
        assert str(git_commit_check._READ_SECONDS) + " s" in message

    def test_a_file_found_unreadable_is_read_once_in_one_run(self):
        """Four scans read a staged file; a file git did not answer for is
        asked for once. Every scan after the first gets None for it without
        a read, and the blocking ones still name it."""
        import git_commit_check

        unreadable = {}
        read = MagicMock(return_value=None)
        with patch("git_commit_check.get_staged_file_content", read):
            logged = git_commit_check.check_security(["a.py", "Card.jsx"], unreadable)
            secrets = git_commit_check.check_hardcoded_secrets(["a.py", "Card.jsx"], unreadable)
            credentials = git_commit_check.check_frontend_credentials(["a.py", "Card.jsx"], unreadable)
            direct = git_commit_check.check_direct_api_calls(["a.py", "Card.jsx"], unreadable)

        # The first scan reads both; the three after it read neither.
        assert read.call_count == 2, read.call_args_list
        # Each file is kept with the reason git gave nothing for it.
        assert unreadable == {"a.py": None, "Card.jsx": None}
        both = [git_commit_check._could_not_read(name) for name in ("a.py", "Card.jsx")]
        assert logged == secrets == both, (logged, secrets)
        assert credentials == both[1:], credentials
        assert direct == []  # a warning-only scan

    def test_a_show_run_git_does_not_answer_for_reaches_the_block(self, capsys):
        """One step above the other arms: `run_git` answers None for `show`
        and the staged list for `diff`. The read is the real one, so this arm
        goes red if that None ever comes out of it as an empty file."""
        import git_commit_check

        def run_git(argv, **options):
            return None if argv[0] == "show" else MagicMock(returncode=0, stdout=b"a.py\0")

        input_data = {"tool_input": {"command": "git commit -m 'test'"}}
        with (
            patch("sys.stdin", io.StringIO(json.dumps(input_data))),
            patch("git_commit_check.run_git", side_effect=run_git),
            patch("git_commit_check.check_env_file_in_gitignore",
                  return_value=(True, None)),
            pytest.raises(SystemExit) as exc,
        ):
            git_commit_check.main()

        assert exc.value.code == 2
        assert git_commit_check._could_not_read("a.py") in capsys.readouterr().err

    def test_the_warning_only_scan_skips_a_file_the_credential_scan_names(self):
        """The direct-API scan only warns, so it skips a file the credential
        scan read before it and names, with the two scans sharing the set of
        files git did not answer for, as in `main()`. It reads no file the
        credential scan does not read: for every kind of file the warning scan
        reads, here with git not answering for it."""
        import git_commit_check

        for name in ("src/api.js", "pages/home.tsx", "ui/button.vue",
                     "Card.svelte", "lib/a.jsx"):
            unreadable = {}
            with patch("git_commit_check.get_staged_file_content", return_value=None):
                named = git_commit_check.check_frontend_credentials([name], unreadable)
                assert git_commit_check.check_direct_api_calls([name], unreadable) == [], name
            assert named == [git_commit_check._could_not_read(name)], (name, named)

    @pytest.mark.parametrize("reason, cause", [
        (None, "git did not answer"), (128, "git exited 128")],
        ids=["no-answer", "error-exit"])
    def test_the_warning_only_scan_names_a_file_only_its_own_read_could_not_get(
            self, capsys, reason, cause):
        """The three blocking scans read the file; the warning-only scan's own
        read gives nothing, by not answering or by an error exit. Nothing
        blocks, and the file is still named, in a warning that says which
        scan did not run and why."""
        import git_commit_check

        content = "export const answer = 42;\n"
        input_data = {"tool_input": {"command": "git commit -m 'test'"}}
        with (
            patch("sys.stdin", io.StringIO(json.dumps(input_data))),
            patch("git_commit_check.get_staged_files", return_value=["src/app.js"]),
            patch("git_commit_check.get_staged_file_content",
                  side_effect=[content, content, content, reason]) as read,
            patch("git_commit_check.check_env_file_in_gitignore",
                  return_value=(True, None)),
            pytest.raises(SystemExit) as exc,
        ):
            git_commit_check.main()

        assert exc.value.code == 0
        assert read.call_count == 4
        captured = capsys.readouterr()
        assert json.loads(captured.out) == {"suppressOutput": True}
        assert captured.err.splitlines() == [
            "PACT Security Warnings:", "-" * 30,
            "  * SACROSANCT WARNING: staged file src/app.js could not be read by "
            f"the direct-API scan ({cause}); that scan did not run",
            "-" * 30, "Review these warnings before deployment.", ""], captured.err

    def test_main_blocks_and_names_each_file_once(self, capsys):
        import git_commit_check

        input_data = {"tool_input": {"command": "git commit -m 'test'"}}
        with (
            patch("sys.stdin", io.StringIO(json.dumps(input_data))),
            patch("git_commit_check.get_staged_files", return_value=["a.py", "b.py"]),
            patch("git_commit_check.get_staged_file_content", return_value=None),
            patch("git_commit_check.check_env_file_in_gitignore",
                  return_value=(True, None)),
            pytest.raises(SystemExit) as exc,
        ):
            git_commit_check.main()

        assert exc.value.code == 2
        err = capsys.readouterr().err
        for name in ("a.py", "b.py"):
            # Two scans name a .py file: one line each, not two.
            assert err.count(git_commit_check._could_not_read(name)) == 1, err
        assert "Hook Error" not in err, err
        # The closing line fits an incomplete check as well as a violation.
        assert "Please fix the issues above before committing." in err, err
        assert "security issues" not in err, err

    @pytest.mark.parametrize("answers, head, pointer", [
        ({"a.py": _LOGGED_ENV}, *_VIOLATION_BLOCK),
        ({"a.py": None}, *_INCOMPLETE_BLOCK),
        ({"a.py": _LOGGED_ENV, "b.py": None}, *_VIOLATION_BLOCK),
    ], ids=["violations-only", "incomplete-only", "both"])
    def test_the_block_is_headed_by_what_it_holds(self, capsys, answers, head, pointer):
        """A block that holds a violation is headed as one and closes with
        the SACROSANCT pointer. One that only names files git did not answer
        for is headed as a failed commit check and closes by saying that no
        violation was found: nothing was read, so nothing could be. The user
        of a slow `show` has no violation to hunt for."""
        import git_commit_check

        input_data = {"tool_input": {"command": "git commit -m 'test'"}}
        with (
            patch("sys.stdin", io.StringIO(json.dumps(input_data))),
            patch("git_commit_check.get_staged_files", return_value=list(answers)),
            patch("git_commit_check.get_staged_file_content",
                  side_effect=lambda name, where=None: answers[name]),
            patch("git_commit_check.check_env_file_in_gitignore",
                  return_value=(True, None)),
            pytest.raises(SystemExit) as exc,
        ):
            git_commit_check.main()

        assert exc.value.code == 2
        lines = capsys.readouterr().err.splitlines()
        assert lines[0] == head, lines
        assert lines[-2:] == ["Please fix the issues above before committing.", pointer], lines
        named = [line for line in _VIOLATION_BLOCK + _INCOMPLETE_BLOCK if line in lines]
        assert named == [head, pointer], lines

    def test_a_show_that_exited_non_zero_is_named_by_each_scan_that_reads_the_file(
            self):
        """The list named the path, so a non-zero `show` exit is an error (an
        object git cannot read), not "the path is not in the index". Nothing
        was scanned: each blocking scan that reads the file names it with
        the exit code, under the text that tells the user what to do."""
        import git_commit_check

        with patch("git_commit_check.get_staged_file_content", return_value=128):
            assert git_commit_check.check_security(["a.py"]) == [
                "COMMIT CHECK INCOMPLETE: staged file a.py could not be read "
                "(git exited 128); its scans did not run. To commit the other "
                "changes, unstage this file: a file git cannot read cannot be "
                "scanned here"]
            assert git_commit_check.check_hardcoded_secrets(["a.py"]) == [
                git_commit_check._could_not_read("a.py", 128)]
            assert git_commit_check.check_frontend_credentials(["a.jsx"]) == [
                git_commit_check._could_not_read("a.jsx", 128)]

    def test_a_show_that_exits_non_zero_for_a_listed_file_blocks_and_names_it_once(
            self, capsys):
        """`git show` exits 128 for a.py, a path the list just named: an
        object git cannot read. Read as an empty file, that passed a.py
        unscanned and printed nothing. Now the commit is blocked, a.py is
        named once with the exit code and read once, and the other file is
        still read by every scan that reads it."""
        import git_commit_check

        def run_git(argv, **options):
            if argv[0] == "diff":
                return subprocess.CompletedProcess(argv, 0, stdout=b"a.py\0b.py\0")
            if argv == ["show", ":a.py"]:
                return subprocess.CompletedProcess(
                    argv, 128, stdout=b"", stderr=b"fatal: bad object :a.py\n")
            return subprocess.CompletedProcess(argv, 0, stdout=b"b = 2\n")

        input_data = {"tool_input": {"command": "git commit -m 'test'"}}
        with (
            patch("sys.stdin", io.StringIO(json.dumps(input_data))),
            patch("git_commit_check.run_git", side_effect=run_git) as asked,
            patch("git_commit_check.check_env_file_in_gitignore",
                  return_value=(True, None)),
            pytest.raises(SystemExit) as exc,
        ):
            git_commit_check.main()

        assert exc.value.code == 2
        shown = [call.args[0] for call in asked.call_args_list
                 if call.args[0][0] == "show"]
        # Two scans read a .py file: a.py once, then remembered; b.py twice.
        assert shown == [["show", ":a.py"], ["show", ":b.py"], ["show", ":b.py"]], shown
        lines = capsys.readouterr().err.splitlines()
        assert lines[0] == "Error: PACT commit check failed", lines
        assert lines[2] == ("* COMMIT CHECK INCOMPLETE: staged file a.py could not be "
                            "read (git exited 128); its scans did not run. To commit the "
                            "other changes, unstage this file: a file git cannot read "
                            "cannot be scanned here"), lines
        assert lines[-1] == _INCOMPLETE_BLOCK[1], lines
        assert sum("staged file a.py" in line for line in lines) == 1, lines


# ---------------------------------------------------------------------------
# A staged-file list git does not answer for
# ---------------------------------------------------------------------------

class TestUnreadableStagedList:
    """`git diff --name-only` did not answer. Before, that read as "no files
    are staged" and the commit passed with nothing scanned. Now the check is
    incomplete and blocks before any scan runs."""

    def _block_lines(self, message):
        """What stderr holds: the commit-check head, the message between two
        rules, the fix line and the closer of this case, and nothing else."""
        return ["Error: PACT commit check failed", "=" * 40, f"* {message}", "=" * 40,
                "Please fix the issues above before committing.",
                "No violation was found: the staged file list could not be read, so "
                "no file was scanned."]

    def test_a_staged_list_git_did_not_answer_blocks_before_any_scan(self, capsys):
        """`run_git` answers None for the list. The commit is blocked with the
        message, the list is the only question asked of git, and no scan
        runs."""
        import git_commit_check

        def run_git(argv, **options):
            return None if argv[0] == "diff" else MagicMock(returncode=0, stdout=b"")

        input_data = {"tool_input": {"command": "git commit -m 'test'"}}
        with (
            patch("sys.stdin", io.StringIO(json.dumps(input_data))),
            patch("git_commit_check.run_git", side_effect=run_git) as asked,
            patch("git_commit_check.check_security") as scan,
            pytest.raises(SystemExit) as exc,
        ):
            git_commit_check.main()

        assert exc.value.code == 2
        assert [call.args[0] for call in asked.call_args_list] == [
            ["diff", "--name-only", "--cached", "--diff-filter=d", "-z"]]
        scan.assert_not_called()
        assert capsys.readouterr().err.splitlines() == self._block_lines(
            git_commit_check._list_unreadable())

    @pytest.mark.parametrize("refusal", [
        FileNotFoundError("git"),
        PermissionError(13, "Permission denied", "git"),
        BlockingIOError(11, "Resource temporarily unavailable"),
    ], ids=["absent", "not-executable", "launch-refused"])
    def test_a_git_that_cannot_be_started_blocks_at_the_list(self, capsys, refusal):
        """git is absent, is on PATH without the exec bit, or its launch is
        refused: the launch fails, `run_git` answers None, and the commit is
        blocked the same way after that one launch. For the two latter the
        OSError used to leave `run_git`, and the hook let the commit through
        with nothing scanned."""
        import git_commit_check

        input_data = {"tool_input": {"command": "git commit -m 'test'"}}
        with (
            patch("sys.stdin", io.StringIO(json.dumps(input_data))),
            patch("shared.git_helpers.subprocess.run",
                  side_effect=refusal) as launched,
            pytest.raises(SystemExit) as exc,
        ):
            git_commit_check.main()

        assert exc.value.code == 2
        assert launched.call_count == 1
        err = capsys.readouterr().err
        assert err.splitlines() == self._block_lines(
            git_commit_check._list_unreadable())
        # The cause names a git that could not be started, not only a slow one.
        assert ("* COMMIT CHECK INCOMPLETE: the staged file list could not be read "
                "(git did not answer within 5 s or could not be started); no file was "
                "scanned") in err.splitlines(), err

    @pytest.mark.parametrize("stderr, line", [
        (b"fatal: detected dubious ownership in repository at '/srv/app'\n",
         "fatal: detected dubious ownership in repository at '/srv/app'"),
        (b"\nwarning: a first line\n"
         b"usage: git diff --no-index [<options>] <path> <path>\n", "warning: a first line"),
    ], ids=["one-line", "blank-line-then-several"])
    def test_gits_own_reason_for_its_error_exit_is_in_the_block(
            self, capsys, stderr, line):
        """git answered the list with an error exit and wrote why. The block
        carries git's first stderr line after the code, so the user reads
        git's reason and not the code alone. One line of it, whatever else
        git wrote: outside a repository git follows its error with a usage
        text."""
        import git_commit_check

        def run_git(argv, **options):
            if argv[0] == "diff":
                return subprocess.CompletedProcess(argv, 128, stdout=b"", stderr=stderr)
            return subprocess.CompletedProcess(argv, 0, stdout=b"")

        input_data = {"tool_input": {"command": "git commit -m 'test'"}}
        with (
            patch("sys.stdin", io.StringIO(json.dumps(input_data))),
            patch("git_commit_check.run_git", side_effect=run_git) as asked,
            patch("git_commit_check.check_security") as scan,
            pytest.raises(SystemExit) as exc,
        ):
            git_commit_check.main()

        assert exc.value.code == 2
        assert [call.args[0] for call in asked.call_args_list] == [
            ["diff", "--name-only", "--cached", "--diff-filter=d", "-z"]]
        scan.assert_not_called()
        assert capsys.readouterr().err.splitlines() == self._block_lines(
            "COMMIT CHECK INCOMPLETE: the staged file list could not be read "
            f"(git exited 128: {line}); no file was scanned")

    def test_the_staged_list_waits_as_long_as_its_message_says(self, monkeypatch):
        """The list is asked with the wait the message names. The constant is
        moved to a value `run_git`'s default wait does not have, so the arm
        cannot pass on that default."""
        import git_commit_check

        monkeypatch.setattr(git_commit_check, "_READ_SECONDS", 7)
        answer = MagicMock(returncode=0, stdout=b"a.py\0")
        with patch("shared.git_helpers.subprocess.run", return_value=answer) as run:
            assert git_commit_check.get_staged_files() == ["a.py"]
        assert run.call_args.kwargs["timeout"] == 7
        assert "within 7 s" in git_commit_check._list_unreadable()

    def test_a_staged_list_git_exited_non_zero_for_blocks_before_any_scan(self, capsys):
        """git answered with an error exit (128 outside a repository, for
        one). No list arrived, so the commit is blocked with the exit code
        named, and the list is the only question asked of git."""
        import git_commit_check

        def run_git(argv, **options):
            if argv[0] == "diff":
                return subprocess.CompletedProcess(argv, 128, stdout=b"", stderr=b"")
            return subprocess.CompletedProcess(argv, 0, stdout=b"")

        input_data = {"tool_input": {"command": "git commit -m 'test'"}}
        with (
            patch("sys.stdin", io.StringIO(json.dumps(input_data))),
            patch("git_commit_check.run_git", side_effect=run_git) as asked,
            patch("git_commit_check.check_security") as scan,
            pytest.raises(SystemExit) as exc,
        ):
            git_commit_check.main()

        assert exc.value.code == 2
        assert [call.args[0] for call in asked.call_args_list] == [
            ["diff", "--name-only", "--cached", "--diff-filter=d", "-z"]]
        scan.assert_not_called()
        assert capsys.readouterr().err.splitlines() == self._block_lines(
            "COMMIT CHECK INCOMPLETE: the staged file list could not be read "
            "(git exited 128); no file was scanned")


# ---------------------------------------------------------------------------
# The command taken for a commit, and the repository it runs in
# ---------------------------------------------------------------------------

_LIST_QUESTION = ["diff", "--name-only", "--cached", "--diff-filter=d", "-z"]


class TestWhereTheCommitRuns:
    """What the check takes for a commit, and where it asks its questions.
    `_commits_in` reads the command and answers, for each commit invocation,
    the words put before every question (the `-C` of each `cd`, then the
    invocation's own option words) and the variables set before `git`. A
    plain `git commit` has neither: its questions are asked as before, in the
    hook's own directory and environment."""

    @pytest.mark.parametrize("command, lead", [
        ("git commit -m x", []),
        ("git -C /other commit -m x", ["-C", "/other"]),
        ("git -C/other commit -m x", ["-C/other"]),
        ("git -c user.name=x commit -m x", ["-c", "user.name=x"]),
        ("git --git-dir=/r/.git commit -m x", ["--git-dir=/r/.git"]),
        ("git --work-tree=/r commit -m x", ["--work-tree=/r"]),
        ("git --git-dir /r/.git commit -m x", ["--git-dir", "/r/.git"]),
        ("git --namespace n --config-env a.b=C commit -m x",
         ["--namespace", "n", "--config-env", "a.b=C"]),
        ("git --no-pager commit -m x", ["--no-pager"]),
        ("git -P commit -m x", ["-P"]),
        ("git --no-optional-locks commit -m x", ["--no-optional-locks"]),
        ("git --no-verify commit -m x", ["--no-verify"]),
        ("git -c user.name=x --no-pager -C /o commit -m x",
         ["-c", "user.name=x", "--no-pager", "-C", "/o"]),
    ], ids=["plain", "dash-c", "dash-c-attached", "dash-c-config", "git-dir",
            "work-tree", "git-dir-separated", "namespace-and-config-env", "no-pager",
            "no-pager-short", "no-optional-locks", "no-verify", "several"])
    def test_options_before_the_subcommand_belong_to_the_commit(self, command, lead):
        """A `git` with options before `commit` is a commit. Before, only the
        bare `git commit` was read, and every other shape went through with
        nothing scanned. Each option word, and the value of the six global
        options that take one, is put before the questions, so they are asked
        of the repository, the index and the work tree the commit will use.
        `--no-verify` before the subcommand is refused by git; it is still
        read as an option."""
        import git_commit_check

        assert git_commit_check._commits_in(command) == [(lead, {})]

    @pytest.mark.parametrize("command", [
        "git log --grep commit", "git status", "git help commit", "git commitish",
        "git -c commit", "git --git-dir commit",
        "echo git commit", "echo 'please git commit now'", 'echo "git -C /other commit"',
        "printf 'git commit\\n'", "sudo echo git commit", "ls", "",
    ])
    def test_what_is_not_a_commit_subcommand_is_not_read(self, command):
        """`commit` as an argument of another subcommand, as the value of an
        option, or as words an echo or a printf prints, is not a commit. The
        echo shapes matched the older rule and were scanned, so a staged
        secret blocked an echo."""
        import git_commit_check

        assert git_commit_check._commits_in(command) == []

    @pytest.mark.parametrize("command", [
        "sh -c 'git commit -m x'", "# git commit -m x", 'cat "a file named git commit.txt"',
        "ssh host git commit -m x",
    ], ids=["string", "comment", "spelled-in-a-name", "another-machine"])
    def test_words_that_only_spell_a_commit_are_taken_as_before(self, command):
        """Text the older rule took for a commit is taken still, and scanned
        in the hook's own directory: a comment, a file name that spells the
        words, a commit another machine would run. None of them commits
        here, so the block is a false one; it is kept, because telling these
        from a wrapper that runs the words needs a list no reader closes. The
        one commit among them, the string's, is read where it runs: here."""
        import git_commit_check

        assert git_commit_check._commits_in(command) == [([], {})]

    @pytest.mark.parametrize("command, lead", [
        ("cd /other && git commit -m x", ["-C", "/other"]),
        ("cd /other; git commit -m x", ["-C", "/other"]),
        ("cd /other\ngit commit -m x", ["-C", "/other"]),
        ("cd a && cd b && git commit -m x", ["-C", "a", "-C", "b"]),
        ("cd a && git -C sub commit -m x", ["-C", "a", "-C", "sub"]),
        ("cd /other 2>/dev/null && git commit -m x", ["-C", "/other"]),
        ("if true; then cd /other; git commit -m x; fi", ["-C", "/other"]),
        ("cd -P /other && git commit -m x", ["-C", "/other"]),
        ("pushd /other && git commit -m x", ["-C", "/other"]),
    ], ids=["and", "semicolon", "newline", "two-cds", "cd-then-dash-c", "redirect",
            "then", "cd-option", "pushd"])
    def test_the_directories_of_the_cd_words_lead_the_questions(self, command, lead):
        """The commit runs where the `cd` words before it went, whichever
        separator follows them. Each directory becomes a `-C` before the
        questions, in order, so a relative one is taken from the one before
        it, and the invocation's own `-C` follows. Before, the questions were
        asked in the hook's directory whatever the command said."""
        import git_commit_check

        assert git_commit_check._commits_in(command) == [(lead, {})]

    @pytest.mark.parametrize("command, leads", [
        ("(cd /o && git commit -m x) && git commit -m y", [["-C", "/o"], []]),
        ("cd /o && (cd q && git commit -m x) && git commit -m y",
         [["-C", "/o", "-C", "q"], ["-C", "/o"]]),
        ("cd /o && `cd q && git commit -m x` && git commit -m y",
         [["-C", "/o", "-C", "q"], ["-C", "/o"]]),
    ], ids=["bracket", "bracket-in-a-cd", "backticks-in-a-cd"])
    def test_a_cd_inside_a_bracket_or_backticks_ends_with_it(self, command, leads):
        """A bracket or a backtick pair runs its commands in a subshell: a
        `cd` inside changes the directory for the commits inside only."""
        import git_commit_check

        assert git_commit_check._commits_in(command) == [
            (lead, {}) for lead in leads]

    @pytest.mark.parametrize("command, lead", [
        ("time git commit -m x", []),
        ("sudo git commit -m x", []),
        ("sudo git -C /o commit -m x", ["-C", "/o"]),
        ("sudo -u user git -C /o commit -m x", ["-C", "/o"]),
        ("env -i git -C /o commit -m x", ["-C", "/o"]),
        ("nohup nice -n 5 git commit -m x", []),
        ("command git -C /o commit -m x", ["-C", "/o"]),
    ], ids=["time", "sudo", "sudo-dash-c", "sudo-option-value", "env", "nice",
            "command"])
    def test_a_git_after_a_wrapper_is_still_the_command(self, command, lead):
        """A word that runs the command written after it, with options and
        assignments of its own in between, is skipped; the `git` after it is
        the command, and its options and directory are read as if it stood
        first. An option of the wrapper that takes a value (`sudo -u user`)
        does not hide it."""
        import git_commit_check

        assert git_commit_check._commits_in(command) == [(lead, {})]

    def test_the_variables_set_before_git_are_set_for_its_questions(self):
        """`GIT_DIR` and `GIT_WORK_TREE` before `git` name the index and the
        work tree the commit uses. They are kept for the check's questions,
        with the invocation's own lead; given to a wrapper, they reach the
        command the same way."""
        import git_commit_check

        assert git_commit_check._commits_in(
            "GIT_DIR=/o/.git GIT_WORK_TREE=/o git -C /p commit -m x"
        ) == [(["-C", "/p"], {"GIT_DIR": "/o/.git", "GIT_WORK_TREE": "/o"})]
        assert git_commit_check._commits_in(
            "env GIT_DIR=/o/.git git commit -m x") == [([], {"GIT_DIR": "/o/.git"})]

    def test_variables_and_a_home_directory_are_expanded(self, monkeypatch, tmp_path):
        """A directory is expanded as the shell expands it before git sees
        it: the variables, and a `~` that began the word unquoted."""
        import git_commit_check

        monkeypatch.setenv("REPO", "/set/o")
        monkeypatch.setenv("HOME", str(tmp_path))
        for command, lead, variables in [
                ("cd $REPO && git commit -m x", ["-C", "/set/o"], {}),
                ('cd "$REPO" && git commit -m x', ["-C", "/set/o"], {}),
                ("cd ~/x && git commit -m x", ["-C", str(tmp_path / "x")], {}),
                ("cd && git commit -m x", ["-C", str(tmp_path)], {}),
                ("git -C $REPO commit -m x", ["-C", "/set/o"], {}),
                ("git --git-dir=$REPO/.git commit -m x", ["--git-dir=/set/o/.git"], {}),
                ("GIT_DIR=$REPO/.git git commit -m x", [],
                 {"GIT_DIR": "/set/o/.git"}),
        ]:
            assert git_commit_check._commits_in(command) == [(lead, variables)], command

    def test_a_single_quoted_word_is_left_for_git_to_refuse(self, monkeypatch):
        """A word in single quotes, which the shell leaves as written, is a
        literal directory: it is handed to git as it stands, and git's
        refusal is the block (the real-git arm below names it). The variable
        is set, so that a word left as written can be told from one that
        could not be expanded. A variable that is not set and the shell's own
        directory memory (`cd -`, `popd`) are not handed to git any more:
        that commit is not placed (TestWhatTheCommandShows)."""
        import git_commit_check

        monkeypatch.setenv("REPO", "/set/o")
        assert git_commit_check._commits_in("cd '$REPO' && git commit -m x") == [
            (["-C", "$REPO"], {})]

    def test_every_question_carries_the_lead(self, capsys):
        """Through `main()`: the list, each staged file and the `.env` check
        are all asked of the repository the command names."""
        import git_commit_check

        def run_git(argv, **options):
            content = b"a.py\0" if argv[-5:] == _LIST_QUESTION else b"a = 1\n"
            return subprocess.CompletedProcess(argv, 0, stdout=content)

        input_data = {"tool_input": {
            "command": "cd /o && git -c user.name=x commit -m 't'"}}
        with (
            patch("sys.stdin", io.StringIO(json.dumps(input_data))),
            patch("git_commit_check.run_git", side_effect=run_git) as asked,
            pytest.raises(SystemExit) as exc,
        ):
            git_commit_check.main()

        assert exc.value.code == 0
        lead = ["-C", "/o", "-c", "user.name=x"]
        # Two scans read a .py file: the list, two reads, then the `.env` check.
        assert [call.args[0] for call in asked.call_args_list] == [
            lead + _LIST_QUESTION, lead + ["show", ":a.py"], lead + ["show", ":a.py"],
            lead + ["check-ignore", "-q", ".env"]]

    def test_the_variables_reach_the_environment_of_the_questions(self, capsys):
        """The variables set before `git` are the environment of every
        question, the hook's own environment with them added. A command that
        sets none passes no environment, as before."""
        import git_commit_check

        def run_git(argv, **options):
            return subprocess.CompletedProcess(argv, 0, stdout=b"")

        for command, environment in (
                ("GIT_DIR=/r/.git git commit -m x", {**os.environ, "GIT_DIR": "/r/.git"}),
                ("git commit -m x", None)):
            input_data = {"tool_input": {"command": command}}
            with (
                patch("sys.stdin", io.StringIO(json.dumps(input_data))),
                patch("git_commit_check.run_git", side_effect=run_git) as asked,
                pytest.raises(SystemExit) as exc,
            ):
                git_commit_check.main()

            assert exc.value.code == 0
            assert asked.call_args_list
            assert [call.kwargs.get("env") for call in asked.call_args_list] == [
                environment] * asked.call_count, command

    def test_two_commits_in_two_repositories_are_both_scanned(self, capsys):
        """One command line, two commits, two repositories: each is asked
        for its staged files."""
        import git_commit_check

        input_data = {"tool_input": {"command": "git commit -m x && git -C /o commit -m y"}}
        with (
            patch("sys.stdin", io.StringIO(json.dumps(input_data))),
            patch("git_commit_check.get_staged_files", return_value=[]) as listed,
            pytest.raises(SystemExit) as exc,
        ):
            git_commit_check.main()

        assert exc.value.code == 0
        assert listed.call_args_list == [call(([], {})), call((["-C", "/o"], {}))]

    def test_a_command_that_cannot_be_read_gets_the_older_rule(self, capsys):
        """A quote left open: the shell would not run it as written. The
        reader gives up, and the older rule decides whether to scan, in the
        hook's own directory, as before."""
        import git_commit_check

        command = "git commit -m 'unbalanced"
        with pytest.raises(ValueError):
            git_commit_check._commits_in(command)
        input_data = {"tool_input": {"command": command}}
        with (
            patch("sys.stdin", io.StringIO(json.dumps(input_data))),
            patch("git_commit_check.get_staged_files", return_value=[]) as listed,
            pytest.raises(SystemExit) as exc,
        ):
            git_commit_check.main()

        assert exc.value.code == 0
        # The hook's own directory, and its own environment: nothing is named.
        listed.assert_called_once_with(([], {}))

    @pytest.mark.parametrize("command", [
        "echo git commit", "echo 'run git commit now'", "printf 'git commit\\n'",
    ])
    def test_an_echo_of_a_commit_is_not_scanned(self, capsys, command):
        """An echo commits nothing. The older rule took it for a commit and
        scanned the hook's directory, so a staged secret blocked it."""
        import git_commit_check

        input_data = {"tool_input": {"command": command}}
        with (
            patch("sys.stdin", io.StringIO(json.dumps(input_data))),
            patch("git_commit_check.get_staged_files") as listed,
            pytest.raises(SystemExit) as exc,
        ):
            git_commit_check.main()

        assert exc.value.code == 0
        listed.assert_not_called()

    @pytest.mark.parametrize("command", [
        'git commit -m "say \\"hi\\""',
        'git commit -m "two\\\nlines"',
        "git commit -m a\\ b",
        "git commit \\\n -m x",
        "git commit > out.txt",
        "git commit -m x 2>&1 | cat",
    ], ids=["escaped-quote", "escaped-newline", "escaped-space", "continued-line",
            "redirect", "duplicated-descriptor"])
    def test_quotes_escapes_and_redirections_do_not_hide_a_commit(self, command):
        """The command is read as the shell reads it. An escaped character
        inside double quotes, a line a backslash joins and an escaped space
        are part of a word; the file a redirection names and a duplicated
        descriptor are not arguments. The commit is found in each, and
        nothing of them is kept for its questions."""
        import git_commit_check

        assert git_commit_check._commits_in(command) == [([], {})]

    def test_a_backslash_that_ends_the_command_cannot_be_read(self):
        """A backslash with nothing after it: the shell waits for more. The
        reader gives up, and `main()` falls back to the older rule."""
        import git_commit_check

        with pytest.raises(ValueError):
            git_commit_check._commits_in("git commit -m x \\")

    def test_a_cd_with_two_directories_does_not_change_it(self):
        """`cd` with two directories is an error in the shell, so no
        directory changes: the commit is taken for one, and scanned where
        the session sits."""
        import git_commit_check

        assert git_commit_check._commits_in("cd a b && git commit -m x") == [([], {})]

    def test_a_home_directory_that_cannot_be_found_is_left_for_git_to_refuse(self,
                                                                            monkeypatch):
        """A leading `~` with no home directory behind it is not expanded:
        the word is handed to git as it stands, and git's refusal is the
        block. A directory must not be guessed in its place."""
        import git_commit_check

        monkeypatch.delenv("HOME")
        with patch("pwd.getpwuid", side_effect=KeyError("no such user")):
            assert git_commit_check._commits_in("cd ~/x && git commit") == [
                (["-C", "~/x"], {})]

    def test_a_warning_of_the_env_check_is_printed_once_for_the_line(self, capsys):
        """The `.env` check warns, without blocking, where it cannot verify.
        Two commits on one line ask it twice; the warning is printed once,
        as an error would be."""
        import git_commit_check

        def run_git(argv, **options):
            if argv[-5:] == _LIST_QUESTION:
                return subprocess.CompletedProcess(argv, 0, stdout=b"a.py\0")
            if argv[-3:] == ["check-ignore", "-q", ".env"]:
                return subprocess.CompletedProcess(argv, 128, stdout=b"")
            return subprocess.CompletedProcess(argv, 0, stdout=b"a = 1\n")

        input_data = {"tool_input": {"command": "git commit -m x && git -C /o commit -m y"}}
        with (
            patch("sys.stdin", io.StringIO(json.dumps(input_data))),
            patch("git_commit_check.run_git", side_effect=run_git) as asked,
            pytest.raises(SystemExit) as exc,
        ):
            git_commit_check.main()

        assert exc.value.code == 0
        # Both commits asked it: once each.
        assert [call.args[0][-3:] for call in asked.call_args_list].count(
            ["check-ignore", "-q", ".env"]) == 2
        assert capsys.readouterr().err.splitlines() == [
            "PACT Security Warnings:", "-" * 30,
            "  * SACROSANCT WARNING: 'git check-ignore' reports not in a git repo "
            "(exit 128); cannot verify .env protection.",
            "-" * 30, "Review these warnings before deployment.", ""]

    @staticmethod
    def _repo_with_a_staged_key(path, monkeypatch, key=True):
        """A real repository with one staged file, a key or a plain line."""
        if shutil.which("git") is None:
            pytest.skip("git not available on PATH")
        _isolated_git_env(path.parent, monkeypatch)
        path.mkdir()
        _git_init(path)
        (path / ".gitignore").write_text(".env\n", encoding="utf-8")
        (path / "k.py").write_text(_UNSCANNED_KEY if key else "k = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=path, check=True,
                       capture_output=True, timeout=30)
        return path

    @staticmethod
    def _run(command, capsys):
        """`main()` on `command`, with the real git: its exit code and stderr."""
        import git_commit_check

        input_data = {"tool_input": {"command": command}}
        with (
            patch("sys.stdin", io.StringIO(json.dumps(input_data))),
            pytest.raises(SystemExit) as exc,
        ):
            git_commit_check.main()
        return exc.value.code, capsys.readouterr().err

    @pytest.mark.parametrize("shape", ["git -C {other} commit -m x",
                                       "cd {other} && git commit -m x",
                                       "GIT_DIR={other}/.git git commit -m x"],
                             ids=["dash-c", "cd", "git-dir"])
    def test_a_commit_in_another_repository_is_scanned_there(
            self, tmp_path, monkeypatch, capsys, shape):
        """The hook sits in a directory with nothing staged; the key is staged
        in another repository, which the command names with `-C`, reaches
        with a `cd`, or names with `GIT_DIR`. The real git is asked there,
        and the key blocks the commit."""
        other = self._repo_with_a_staged_key(tmp_path / "other", monkeypatch)
        here = tmp_path / "here"
        here.mkdir()
        monkeypatch.chdir(here)

        code, err = self._run(shape.format(other=other), capsys)

        assert code == 2, err
        assert "SACROSANCT VIOLATION: Potential OpenAI API key in k.py" in err, err

    def test_a_healthy_commit_in_another_repository_is_allowed(
            self, tmp_path, monkeypatch, capsys):
        """The same command with a clean file staged there: nothing is
        found, and the commit is left to git."""
        other = self._repo_with_a_staged_key(tmp_path / "other", monkeypatch, key=False)
        here = tmp_path / "here"
        here.mkdir()
        monkeypatch.chdir(here)

        code, err = self._run(f"git -C {other} commit -m x", capsys)

        assert code == 0, err
        assert "VIOLATION" not in err, err

    @pytest.mark.parametrize("directory", ["/no/such/directory"], ids=["missing"])
    def test_a_commit_after_a_cd_nowhere_blocks_and_names_the_directory(
            self, tmp_path, monkeypatch, capsys, directory):
        """The `cd` names a directory that is not there. The questions are
        asked there all the same; git refuses to change into it, and its
        refusal is the block: no file was scanned, and the block names the
        directory. A variable that is not set is not handed to git any more:
        that commit is not placed (TestWhatTheCommandShows)."""
        import git_commit_check

        monkeypatch.chdir(tmp_path)

        code, err = self._run(f"cd {directory} && git commit -m x", capsys)

        assert code == 2, err
        lines = err.splitlines()
        assert lines[0] == "Error: PACT commit check failed", err
        # git's own reason, with the directory in it.
        assert any(line.startswith(
            "* COMMIT CHECK INCOMPLETE: the staged file list could not be read "
            f"(git exited 128: fatal: cannot change to '{directory}'")
            for line in lines), err
        assert lines[-1] == git_commit_check._LIST_CLOSER, err


class TestWhatTheCommandShows:
    """What the reader reads beyond a `git` after `cd` words and the wrappers
    it knows: the commit among the words of any command, in a string handed
    to a shell, and behind a redirection; the directory a variable, an
    `export` or a wrapper's own option names; what the commit reads from the
    work tree. What the command does not show is not guessed: the commit is
    not placed (a None lead), and the check blocks before it asks git
    anything. Every shape here was run with the real hook and with bash
    before the reader read it: the hook let the key through, and bash
    committed it."""

    # ---- the ten shapes the test lane measured, and the architect's N1 to N3

    @pytest.mark.parametrize("command", [
        "cd /other && timeout 5 git commit -m x",
        "cd /other && timeout 5 git -C sub commit -m x",
        "cd /other && echo x | xargs git commit -m x",
        "cd /other && stdbuf -oL git commit -m x",
        "cd /other && flock /other/lock git commit -m x",
        "cd /other && setsid git commit -m x",
        'cd /other && eval "git commit -m x"',
        "cd /other && find . -exec git commit -m x \\;",
        "cd /other && 2>/dev/null git commit -m x",
        "cd /other && > out.txt git commit -m x",
    ], ids=["timeout", "timeout-with-an-option", "xargs", "stdbuf", "flock", "setsid",
            "eval", "find-exec", "redirect-inside", "redirect-before"])
    def test_the_git_commit_among_the_words_of_a_command_is_that_commit(self, command):
        """A command the reader does not know may run the `git commit` written
        in it, with the options of its own. It is read as that commit, where
        the line is. Before, nine wrappers of a list were skipped and every
        other command fell to the older rule, which asks in the hook's own
        directory: the commit ran in /other, and the key staged there was
        never scanned."""
        import git_commit_check

        lead = ["-C", "/other"] + (["-C", "sub"] if "sub" in command else [])
        assert git_commit_check._commits_in(command) == [(lead, {})]

    def test_builtin_cd_and_export_are_read(self):
        """`builtin cd` changes the directory as `cd` does, and an `export`
        sets its variables for the commits after it. Neither was read: the
        commit was taken for one in the hook's own directory."""
        import git_commit_check

        assert git_commit_check._commits_in("builtin cd /other && git commit -m x") == [
            (["-C", "/other"], {})]
        assert git_commit_check._commits_in(
            "export GIT_DIR=/other/.git GIT_WORK_TREE=/other; git commit -m x"
        ) == [([], {"GIT_DIR": "/other/.git", "GIT_WORK_TREE": "/other"})]

    @pytest.mark.parametrize("command, lead", [
        ("echo git commit -m x | sh", []),
        ("printf 'git commit -m x\\n' | bash", []),
        ("echo git commit -m x > s.sh && sh s.sh", []),
        ("echo git commit -m x > s.sh; sh s.sh", []),
        ('echo "git -C /other commit -m x" | sh', ["-C", "/other"]),
    ], ids=["echo-to-sh", "printf-to-bash", "script-then-sh", "script-semicolon-sh",
            "echo-with-options"])
    def test_an_echo_that_something_on_its_line_takes_is_read_as_commands(
            self, command, lead):
        """An echo or a printf is exempt only when nothing on its line takes
        its output. A shell that reads it, a script it is written to and that
        is then run: its words run, and the commit among them is read where
        they run. Before, the echo was exempt whatever followed it."""
        import git_commit_check

        assert git_commit_check._commits_in(command) == [(lead, {})]

    def test_an_echo_piped_to_a_shell_asks_for_the_staged_files(self, capsys):
        """Through `main()`: the words an echo hands to a shell are a commit,
        and the staged files are asked for. Before, nothing was asked."""
        import git_commit_check

        input_data = {"tool_input": {"command": "echo git commit -m x | sh"}}
        with (
            patch("sys.stdin", io.StringIO(json.dumps(input_data))),
            patch("git_commit_check.get_staged_files", return_value=[]) as listed,
            pytest.raises(SystemExit) as exc,
        ):
            git_commit_check.main()

        assert exc.value.code == 0
        listed.assert_called_once_with(([], {}))

    @pytest.mark.parametrize("command, lead", [
        ("git 2>/dev/null commit -m x", []),
        ("git -C /other &>/dev/null commit -m x", ["-C", "/other"]),
        ("2>/dev/null git -C /other commit -m x", ["-C", "/other"]),
    ], ids=["after-git", "after-an-option", "before-git"])
    def test_a_redirection_inside_a_command_does_not_end_it(self, command, lead):
        """A redirection among a command's words, and the file it names, are
        passed over; the command goes on to its end. Before, the redirection
        ended the command, so no commit was read."""
        import git_commit_check

        assert git_commit_check._commits_in(command) == [(lead, {})]

    @pytest.mark.parametrize("command, leads", [
        ("cd /o && git commit -m x & git commit -m y", [["-C", "/o"], []]),
        ("cd /o | git commit -m y", [[]]),
        ("cd /a; cd /b && git commit -m x & git commit -m y",
         [["-C", "/a", "-C", "/b"], ["-C", "/a"]]),
    ], ids=["async-list", "pipeline", "two-lists"])
    def test_a_cd_in_an_asynchronous_list_or_a_pipeline_ends_with_it(
            self, command, leads):
        """An asynchronous list and a segment of a pipeline run in a subshell:
        the `cd` inside them changes nothing for the commands after. The
        commit after is read in the directory the shell is still in. Before,
        it was read in the directory the list had gone to."""
        import git_commit_check

        assert git_commit_check._commits_in(command) == [
            (lead, {}) for lead in leads]

    def test_a_brace_group_does_not_end_the_cd_chain(self):
        """A brace group runs in the shell itself: a `cd` inside it holds for
        the commands after the group. Both commits run in /o, so both are
        asked of /o. Scoping the `cd` to the group would ask the second
        commit of the hook's directory while it runs in /o."""
        import git_commit_check

        assert git_commit_check._commits_in(
            "{ cd /o && git commit -m x; } && git commit -m y"
        ) == [(["-C", "/o"], {}), (["-C", "/o"], {})]

    # ---- what the command does not show

    @pytest.mark.parametrize("command, detail", [
        ("cd $REPO && git commit -m x", "`$REPO`"),
        ('cd "$REPO" && git commit -m x', "`$REPO`"),
        ("git -C $REPO commit -m x", "`$REPO`"),
        ("GIT_DIR=$REPO/.git git commit -m x", "`GIT_DIR`"),
        ("cd - && git commit -m x", "the shell's own memory"),
        ("popd && git commit -m x", "the shell's own memory"),
        ("pushd && git commit -m x", "the shell's own memory"),
        ("cd $(pwd) && git commit -m x", "by the command substitution the `cd` names"),
        ("cd `pwd` && git commit -m x", "by the command substitution the `cd` names"),
        ('read D && cd "$D" && git commit -m x', "`$D`"),
        ('cd "${REPO:-/default}" && git commit -m x', "`${REPO:-/default}`"),
    ], ids=["bare-variable", "quoted-variable", "option-value", "git-dir",
            "cd-dash", "popd", "pushd", "substitution-bracket", "substitution-backtick",
            "read", "default-value"])
    def test_a_directory_the_command_does_not_show_is_not_placed(
            self, monkeypatch, command, detail):
        """A variable that is set nowhere, a value computed when the command
        runs, and the shell's own directory memory name a repository the
        command line does not show. The commit is not placed, and the second
        word says what was missing. Before, `$REPO` and `-` were handed to
        git as a directory, and its refusal was the block: a directory named
        like the word would have been scanned instead."""
        import git_commit_check

        monkeypatch.delenv("REPO", raising=False)
        answer = git_commit_check._commits_in(command)
        assert len(answer) == 1, answer
        assert answer[0][0] is None, answer
        assert detail in answer[0][1], answer

    def test_a_commit_that_is_not_placed_blocks_before_any_question(self, capsys):
        """Through `main()`: a commit the command does not place is blocked
        as an incomplete check that names what the command left out. Nothing
        is asked of git, and the commit is not left to git either."""
        import git_commit_check

        input_data = {"tool_input": {"command": 'cd "$REPO" && git commit -m x'}}
        with (
            patch("sys.stdin", io.StringIO(json.dumps(input_data))),
            patch.dict(os.environ, {}, clear=True),
            patch("git_commit_check.run_git") as asked,
            pytest.raises(SystemExit) as exc,
        ):
            git_commit_check.main()

        assert exc.value.code == 2
        asked.assert_not_called()
        lines = capsys.readouterr().err.splitlines()
        assert lines[0] == "Error: PACT commit check failed", lines
        assert lines[2] == (
            "* COMMIT CHECK INCOMPLETE: a commit command in this line could not be "
            "read (its repository is unknown: `$REPO` stands for a directory the "
            "command does not show: a variable that is set nowhere, or a value "
            "computed when the command runs); no file was scanned"), lines
        assert lines[-1] == git_commit_check._COMMAND_CLOSER, lines
        assert not any("VIOLATION" in line for line in lines), lines

    def test_a_reader_that_fails_is_taken_as_the_text_reads(self, capsys):
        """The reader raising anything is a command it could not read: the
        line gets the reading of its text, and the staged files are asked for
        where that reading places the commit. It is not an error the hook
        recovers from by letting the commit through."""
        import git_commit_check

        input_data = {"tool_input": {"command": "cd /o && git commit -m x"}}
        with (
            patch("sys.stdin", io.StringIO(json.dumps(input_data))),
            patch("git_commit_check._commits_in", side_effect=RuntimeError("boom")),
            patch("git_commit_check.get_staged_files", return_value=[]) as listed,
            pytest.raises(SystemExit) as exc,
        ):
            git_commit_check.main()

        assert exc.value.code == 0
        listed.assert_called_once_with((["-C", "/o"], {}))

    @pytest.mark.parametrize("command, answer", [
        ("git commit -m x &", [([], {})]),
        ("echo git commit -m x &", []),
        ("case $x in a) git commit -m x;; esac", [([], {})]),
        ("git commit -m x 2>", [([], {})]),
        ("git commit -m x <<", [([], {})]),
        ("git commit -F - << 'EOF'\nbody\nEOF", [([], {})]),
        ("git commit -m x)", [([], {})]),
        (")", []),
        ("(", []),
        ("`", []),
        ("{}", []),
        ("git commit -m x \\ ", [([], {})]),
        ("git commit -- -", [([], {})]),
        ('bash -c "cd \'x && git commit -m y"', [([], {})]),
        ("git commit -m x && sudo -n", [([], {})]),
    ], ids=["trailing-ampersand", "echo-ampersand", "case-pattern", "open-redirect",
            "open-heredoc", "quoted-delimiter", "stray-bracket", "bracket", "open-bracket",
            "backtick", "braces", "escaped-space", "dash-after-separator",
            "string-unreadable", "wrapper-alone"])
    def test_what_is_left_over_does_not_stop_the_reader(self, command, answer):
        """A command that ends in an operator, a bracket the shell uses as a
        case pattern, a here-document whose body is not there, a string with
        a quote left open inside it, a wrapper with no command after it: the
        reader answers, and its answer is the one bash's reading gives. A
        reader that failed on such a line would let the commit through, and
        one that never ends would hold the tool call until the host gave up
        on the hook."""
        import git_commit_check

        assert git_commit_check._commits_in(command) == answer


    def test_the_body_of_a_here_document_is_not_read(self):
        """What a here-document holds is text for a command, not commands: the
        `git commit` in the body is not read, the one after the body is, and
        an apostrophe in the body is not an open quote."""
        import git_commit_check

        assert git_commit_check._commits_in(
            "cat <<EOF\ngit commit -m x\nEOF\ngit commit -m y") == [([], {})]
        assert git_commit_check._commits_in(
            "git commit -F - <<EOF\nIt's done\nEOF") == [([], {})]
        assert git_commit_check._commits_in(
            "cat << 'EOF'\nIt's done\nEOF\ncat notes.txt") == []

    def test_a_commit_that_is_an_argument_of_another_subcommand_is_not_scanned(
            self, capsys):
        """`git log --grep 'git commit'` commits nothing. The older rule
        matched the words and scanned the hook's directory; the reader knows
        the subcommand, and asks for nothing."""
        import git_commit_check

        assert git_commit_check._commits_in("git log --grep 'git commit'") == []
        input_data = {"tool_input": {"command": "git log --grep 'git commit'"}}
        with (
            patch("sys.stdin", io.StringIO(json.dumps(input_data))),
            patch("git_commit_check.get_staged_files") as listed,
            pytest.raises(SystemExit) as exc,
        ):
            git_commit_check.main()

        assert exc.value.code == 0
        listed.assert_not_called()

    def test_a_line_with_a_cd_and_an_unread_command_is_asked_of_that_cd_once(self, capsys):
        """`cd /other && VAR="git commit"`: an assignment alone, whose value
        spells a commit. No command of the line is read as a commit, so the
        line is taken as the older rule took it, and asked of the directory
        the `cd` named: once. (The `cd` the reader read and the last `cd` of
        the text are the same word, and were asked of twice.)"""
        import git_commit_check

        input_data = {"tool_input": {"command": 'cd /other && VAR="git commit"'}}
        with (
            patch("sys.stdin", io.StringIO(json.dumps(input_data))),
            patch("git_commit_check.get_staged_files", return_value=[]) as listed,
            pytest.raises(SystemExit) as exc,
        ):
            git_commit_check.main()

        assert exc.value.code == 0
        listed.assert_called_once_with((["-C", "/other"], {}))

    def test_the_words_of_find_around_a_commit_are_not_its_paths(self):
        """`find -exec git commit -m x \\;`: the `;` is the wrapper's word,
        around the commit it runs, not a path the commit names. Taken for
        one, it cost a question that matched nothing."""
        import git_commit_check

        assert git_commit_check._commits_in(
            "find . -exec git commit -m x \\;", selection=True) == [([], {}, (False, [], False))]

    # ---- variables (single quotes stay as written; the line's assignments
    # are read before the environment; a prefix assignment is for the
    # environment; a child shell sees the exported ones)

    def test_a_single_quoted_variable_and_a_quoted_tilde_stay_as_written(
            self, monkeypatch, tmp_path):
        """Single quotes expand nothing: `$REPO` and `~` stay as written, and
        git refuses them (the real-git arm below names the directory). The
        same words in double quotes, or unquoted, are expanded."""
        import git_commit_check

        monkeypatch.setenv("REPO", "/set/o")
        monkeypatch.setenv("HOME", str(tmp_path))
        for command, directory in [
                ("cd '$REPO' && git commit -m x", "$REPO"),
                ("cd '~' && git commit -m x", "~"),
                ('cd "$REPO" && git commit -m x', "/set/o"),
                ('cd "~" && git commit -m x', "~"),
                ("cd ~ && git commit -m x", str(tmp_path)),
        ]:
            assert git_commit_check._commits_in(command) == [(
                ["-C", directory], {})], command

    def test_a_variable_is_read_as_the_line_assigns_it_before_the_environment(
            self, monkeypatch):
        """A variable is expanded as the command line assigns it before the
        word, and only then as the hook's own environment holds it. Before,
        the environment alone was read: `REPO=/line; cd "$REPO"` was scanned
        wherever the environment pointed, and the commit ran in /line."""
        import git_commit_check

        monkeypatch.setenv("REPO", "/environment")
        for command in [
                'REPO=/line; cd "$REPO" && git commit -m x',
                "REPO=/line; cd ${REPO} && git commit -m x",
                'REPO=/a; REPO=/b; cd "$REPO" && git commit -m x',
                'BASE=/v; REPO=$BASE/x; cd "$REPO" && git commit -m x',
                'REPO=/line; (cd "$REPO" && git commit -m x)',
        ]:
            lead = ["/b"] if "REPO=/b" in command else (
                ["/v/x"] if "BASE" in command else ["/line"])
            assert git_commit_check._commits_in(command) == [(["-C", *lead], {})], command
        assert git_commit_check._commits_in(
            'export REPO=/line; cd "$REPO" && git commit -m x'
        ) == [(["-C", "/line"], {"REPO": "/line"})]

    def test_an_assignment_before_a_command_is_for_its_environment_not_its_words(
            self, monkeypatch):
        """`VAR=x cmd "$VAR"`: the shell expands the command's words before
        the assignment holds, so `$VAR` is what the environment holds; the
        assignment is the command's environment, and what a shell it hands a
        string to starts with. Reading the line's assignment into the words
        would scan /line while the commit runs in /environment."""
        import git_commit_check

        monkeypatch.setenv("REPO", "/environment")
        assert git_commit_check._commits_in('REPO=/line git -C "$REPO" commit -m x') == [
            (["-C", "/environment"], {"REPO": "/line"})]
        assert git_commit_check._commits_in("REPO=/line GIT_DIR=/line/.git git commit -m x") == [
            ([], {"REPO": "/line", "GIT_DIR": "/line/.git"})]
        assert git_commit_check._commits_in(
            'REPO=/line sh -c \'cd "$REPO" && git commit -m x\''
        ) == [(["-C", "/line"], {"REPO": "/line"})]

    def test_a_shell_a_string_is_handed_to_sees_the_exported_variables_only(
            self, monkeypatch):
        """`VAR=/line` before a semicolon is a variable of this shell, which a
        child shell does not see: the commit in the string is not placed. An
        `export` makes it one the child sees, and `eval` reads in this
        shell."""
        import git_commit_check

        monkeypatch.delenv("VAR", raising=False)
        answer = git_commit_check._commits_in('VAR=/line; sh -c \'cd "$VAR" && git commit\'')
        assert answer[0][0] is None and "`$VAR`" in answer[0][1], answer
        assert git_commit_check._commits_in(
            'export VAR=/line; sh -c \'cd "$VAR" && git commit\''
        ) == [(["-C", "/line"], {"VAR": "/line"})]
        assert git_commit_check._commits_in('VAR=/line; eval \'cd "$VAR" && git commit\'') == [
            (["-C", "/line"], {})]

    def test_an_unset_variable_is_empty_from_there_on(self, monkeypatch):
        """N6 (an unset variable for `cd`): `unset` ends what the line
        assigned and what the environment held. A name the shell did not set
        expands to nothing, and `cd ""` keeps the directory, so the commit is
        scanned where the session sits; `git -C ""` is asked of an empty
        directory, which git refuses. Before, the commit was left unplaced.
        A name set nowhere on the line still is."""
        import git_commit_check

        monkeypatch.delenv("PACT_UNSET_REPOSITORY", raising=False)
        monkeypatch.setenv("REPO", "/environment")
        assert git_commit_check._commits_in(
            'REPO=/line; unset REPO; cd "$REPO" && git commit') == [([], {})]
        assert git_commit_check._commits_in('unset REPO; git -C "$REPO" commit') == [(["-C", ""], {})]
        answer = git_commit_check._commits_in('cd "$PACT_UNSET_REPOSITORY" && git commit')
        assert answer[0][0] is None and "`$PACT_UNSET_REPOSITORY`" in answer[0][1], answer

    # ---- braces, quoted strings, a wrapper's own directory

    @pytest.mark.parametrize("command, lead", [
        ("REPO=/other; git -C ${REPO} commit -m x", ["-C", "/other"]),
        ("cd /other && REPO=/other; git --work-tree ${REPO} commit -m x",
         ["-C", "/other", "--work-tree", "/other"]),
        ("cd /other && REPO=/other/.git; git --git-dir ${REPO} commit -m x",
         ["-C", "/other", "--git-dir", "/other/.git"]),
        ("cd /other && REPO=user.name=x; git -c ${REPO} commit -m x",
         ["-C", "/other", "-c", "user.name=x"]),
        ("REPO=/other; cd ${REPO} && git commit -m x", ["-C", "/other"]),
        ("cd /other && xargs -I{} git commit -m x", ["-C", "/other"]),
    ], ids=["dash-c", "work-tree", "git-dir", "config", "cd", "xargs-replacement"])
    def test_a_brace_that_touches_a_word_is_part_of_the_word(self, command, lead):
        """`${REPO}` and `-I{}` are one word. Before, `{` and `}` were
        brackets wherever they stood: the option's value was cut to `$`, and
        the commit was asked of nothing (or refused)."""
        import git_commit_check

        assert git_commit_check._commits_in(command) == [(lead, {})]

    @pytest.mark.parametrize("command", [
        'bash -c "git -C /other commit -m x"', 'sh -c "git -C /other commit -m x"',
        'eval "git -C /other commit -m x"', "bash -lc 'git -C /other commit -m x'",
    ], ids=["bash-c", "sh-c", "eval", "bash-lc"])
    def test_a_commit_with_options_inside_a_quoted_string_is_read(self, command):
        """The string a shell is handed, or `eval` reads, is a command line of
        its own. Before, only the bare words `git commit` in it were taken,
        by the older rule, for a commit in the hook's directory: with options
        the commit was not seen at all."""
        import git_commit_check

        assert git_commit_check._commits_in(command) == [(["-C", "/other"], {})]

    @pytest.mark.parametrize("command, lead", [
        ("env -C /other git commit -m x", ["-C", "/other"]),
        ("sudo --chdir /other git commit -m x", ["-C", "/other"]),
        ("sudo --chdir=/other git commit -m x", ["-C", "/other"]),
        ("sudo -D /other git -C sub commit -m x", ["-C", "/other", "-C", "sub"]),
        ("env -C /other sh -c 'git commit -m x'", ["-C", "/other"]),
        ("env -CX git commit -m x", ["-C", "X"]),
        ("sudo -DX git commit -m x", ["-C", "X"]),
    ], ids=["env", "sudo-chdir", "sudo-chdir-attached", "sudo-dash-d", "env-then-shell",
            "env-attached", "sudo-dash-d-attached"])
    def test_a_wrappers_own_directory_is_read(self, command, lead):
        """`env -C` and `sudo --chdir` change the directory before the command
        runs: the commit is asked of that directory. (Read here only: a real
        `sudo` is never run by this suite.)"""
        import git_commit_check

        assert git_commit_check._commits_in(command) == [(lead, {})]

    # ---- what a commit reads besides the index

    @pytest.mark.parametrize("command, reads", [
        ("git commit -m x", (False, [], False)),
        ("git commit -a -m x", (True, [], False)),
        ("git commit -am x", (True, [], False)),
        ("git commit -sam x", (True, [], False)),
        ("git commit --all --no-verify -m x", (True, [], False)),
        ("git commit -p -m x", (True, [], False)),
        ("git commit --interactive", (True, [], False)),
        ("git commit --no-all -m x", (False, [], False)),
        ("git commit -m x k.py", (False, ["k.py"], False)),
        ("git commit -m x -- k.py", (False, ["k.py"], False)),
        ("git commit -m x -- -weird.py", (False, ["-weird.py"], False)),
        ("git commit -i -m x k.py", (False, ["k.py"], True)),
        ("git commit -o -m x k.py", (False, ["k.py"], False)),
        ("git commit --author a -m x k.py", (False, ["k.py"], False)),
        ("git commit --no-message k.py", (False, ["k.py"], False)),
        ("git commit -m x -u k.py", (False, ["k.py"], False)),
        ("git commit -m x -S k.py", (False, ["k.py"], False)),
        ("git commit -m x --gpg-sign k.py", (False, ["k.py"], False)),
        ("git commit -m x --trailer t k.py", (False, ["k.py"], False)),
        ("git commit -m x --cleanup x k.py", (False, ["k.py"], False)),
        ("git commit -m x -U 3 k.py", (False, ["k.py"], False)),
        ("git commit -m x --unknown k.py", (False, ["k.py"], False)),
        ("git commit -F - -m x", (False, [], False)),
        ("git commit -m -a", (False, [], False)),
        ("git commit -m x -", (False, [], False)),
        ("git commit -m x $FILE", (True, [], False)),
        ("git commit --pathspec-from-file=list -m x", (True, [], False)),
        ("git commit --pathspec-from-file list -m x", (True, [], False)),
        ("timeout 5 git commit -a -m x", (True, [], False)),
        ('sh -c "git commit -m x k.py"', (False, ["k.py"], False)),
    ], ids=["plain", "dash-a", "bundled", "bundled-signoff", "all", "patch", "interactive",
            "no-all", "path", "separator", "separator-dash", "include", "only", "author",
            "no-message", "untracked-optional", "sign-optional", "gpg-sign-optional",
            "trailer", "cleanup", "unified", "unknown", "file-stdin", "message-dash-a",
            "lone-dash", "unset-path", "pathspec-file-attached", "pathspec-file",
            "wrapper", "string"])
    def test_what_a_commit_reads_from_the_work_tree_is_read_from_its_words(
            self, monkeypatch, command, reads):
        """The words after `commit` say what it reads besides the index:
        `-a` (and `-p`, `--interactive`) every tracked file it finds changed;
        the paths it names, each read from the work tree. The value of an
        option is never taken for a path, and a word after an option the
        table does not know, or after `--no-`, is a path, as git reads it.
        A path the command does not show, and `--pathspec-from-file`, read
        like `-a`."""
        import git_commit_check

        monkeypatch.delenv("FILE", raising=False)
        assert git_commit_check._commits_in(command, selection=True) == [([], {}, reads)]

    @staticmethod
    def _isolated(tmp_path, monkeypatch):
        """git on PATH, and a home directory of this test's own, once."""
        if shutil.which("git") is None:
            pytest.skip("git not available on PATH")
        _isolated_git_env(tmp_path, monkeypatch)

    @staticmethod
    def _repo_with_a_staged_file(path, key=True):
        """A real repository with one staged file: a key, or a plain line."""
        path.mkdir()
        _git_init(path)
        (path / ".gitignore").write_text(".env\n", encoding="utf-8")
        (path / "k.py").write_text(_UNSCANNED_KEY if key else "k = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=path, check=True, capture_output=True,
                       timeout=30)
        return path

    @staticmethod
    def _repo_with_a_committed_file(path, work_tree="k = 2\n", staged=None):
        """A real repository with two committed files, `k.py` and `other.py`;
        the work-tree copy of `k.py` then holds `work_tree`. With `staged`,
        that line is staged first: the index and the work tree then hold two
        different copies of `k.py`."""
        path.mkdir()
        _git_init(path)
        (path / ".gitignore").write_text(".env\n", encoding="utf-8")
        (path / "k.py").write_text("k = 1\n", encoding="utf-8")
        (path / "other.py").write_text("o = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=path, check=True, capture_output=True,
                       timeout=30)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=path,
                       check=True, capture_output=True, timeout=30)
        if staged is not None:
            (path / "k.py").write_text(staged, encoding="utf-8")
            subprocess.run(["git", "add", "k.py"], cwd=path, check=True,
                           capture_output=True, timeout=30)
        (path / "k.py").write_text(work_tree, encoding="utf-8")
        return path

    @pytest.mark.parametrize("command", [
        "git commit -a -m x", "git commit -am x", "git commit -m x k.py",
        "git commit -m x -- k.py", "git commit -i -m x k.py",
        "git commit --pathspec-from-file=list -m x",
    ], ids=["dash-a", "bundled", "path", "separator", "include", "pathspec-file"])
    def test_a_commit_that_reads_the_work_tree_scans_the_work_tree_copy(
            self, tmp_path, monkeypatch, capsys, command):
        """The key is in the work-tree copy of a committed file and nowhere
        in the index. `git commit -a`, and a commit naming the path, commit
        that copy: it is scanned, through the same scans and with the same
        message, and the key blocks the commit. Before, only the index was
        read: nothing was staged, and the key went through."""
        self._isolated(tmp_path, monkeypatch)
        repo = self._repo_with_a_committed_file(tmp_path / "repo", work_tree=_UNSCANNED_KEY)
        monkeypatch.chdir(repo)

        code, err = TestWhereTheCommitRuns._run(command, capsys)

        assert code == 2, err
        lines = err.splitlines()
        assert (lines[0], lines[-1]) == _VIOLATION_BLOCK, err
        assert "SACROSANCT VIOLATION: Potential OpenAI API key in k.py" in err, err

    def test_a_plain_commit_does_not_read_the_work_tree(self, tmp_path, monkeypatch, capsys):
        """The key only in the work tree, nothing staged: `git commit -m x`
        commits nothing of it, and nothing is read: the commit is left to
        git, as before."""
        self._isolated(tmp_path, monkeypatch)
        repo = self._repo_with_a_committed_file(tmp_path / "repo", work_tree=_UNSCANNED_KEY)
        monkeypatch.chdir(repo)

        code, err = TestWhereTheCommitRuns._run("git commit -m x", capsys)

        assert code == 0, err
        assert "VIOLATION" not in err, err

    def test_a_commit_naming_one_path_reads_that_path_only(self, tmp_path, monkeypatch, capsys):
        """The key is in the work-tree copy of k.py; the commit names
        other.py. Only other.py is committed, so only other.py is read from
        the work tree, and the commit is left to git."""
        self._isolated(tmp_path, monkeypatch)
        repo = self._repo_with_a_committed_file(tmp_path / "repo", work_tree=_UNSCANNED_KEY)
        monkeypatch.chdir(repo)

        code, err = TestWhereTheCommitRuns._run("git commit -m x other.py", capsys)

        assert code == 0, err
        assert "VIOLATION" not in err, err

    def test_a_pathspec_that_matches_nothing_is_ignored(self, tmp_path, monkeypatch, capsys):
        """A path that is not tracked is not committed by a commit naming it
        (git refuses it): nothing is read for it."""
        self._isolated(tmp_path, monkeypatch)
        repo = self._repo_with_a_committed_file(tmp_path / "repo", work_tree=_UNSCANNED_KEY)
        monkeypatch.chdir(repo)

        code, err = TestWhereTheCommitRuns._run("git commit -m x new.py", capsys)

        assert code == 0, err
        assert "VIOLATION" not in err, err

    def test_a_deleted_file_a_commit_names_is_a_deletion(self, tmp_path, monkeypatch, capsys):
        """The commit names a tracked file whose work-tree copy is gone: git
        commits the deletion. There is nothing to read, and the file gone is
        not an unreadable one."""
        self._isolated(tmp_path, monkeypatch)
        repo = self._repo_with_a_committed_file(tmp_path / "repo")
        (repo / "other.py").unlink()
        monkeypatch.chdir(repo)

        code, err = TestWhereTheCommitRuns._run("git commit -m x other.py", capsys)

        assert code == 0, err
        assert "COMMIT CHECK INCOMPLETE" not in err, err

    def test_the_staged_copy_is_not_read_when_the_commit_reads_the_work_tree(
            self, tmp_path, monkeypatch, capsys):
        """A file both staged and named by the commit: the commit takes the
        work-tree copy, so that is the one read; the staged copy is not."""
        import git_commit_check

        self._isolated(tmp_path, monkeypatch)
        repo = self._repo_with_a_committed_file(tmp_path / "repo", work_tree=_UNSCANNED_KEY,
                                                staged="k = 3\n")
        monkeypatch.chdir(repo)
        with patch("git_commit_check.get_staged_file_content",
                   wraps=git_commit_check.get_staged_file_content) as shown:
            code, err = TestWhereTheCommitRuns._run("git commit -m x k.py", capsys)

        assert code == 2, err
        assert "SACROSANCT VIOLATION: Potential OpenAI API key in k.py" in err, err
        shown.assert_not_called()

    def test_a_symbolic_link_is_read_as_its_text(self, tmp_path, monkeypatch, capsys):
        """A staged symbolic link whose target holds a key and whose own text
        does not: git commits the text of the link, so that is what is read,
        and nothing is found."""
        self._isolated(tmp_path, monkeypatch)
        repo = self._repo_with_a_committed_file(tmp_path / "repo")
        secret = tmp_path / "secret.py"
        secret.write_text(_UNSCANNED_KEY, encoding="utf-8")
        os.symlink(os.path.relpath(secret, repo), repo / "link.py")
        subprocess.run(["git", "add", "link.py"], cwd=repo, check=True,
                       capture_output=True, timeout=30)
        monkeypatch.chdir(repo)

        code, err = TestWhereTheCommitRuns._run("git commit -m x link.py", capsys)

        assert code == 0, err
        assert "VIOLATION" not in err, err

    def test_a_work_tree_file_that_cannot_be_read_blocks_and_names_it(
            self, tmp_path, monkeypatch, capsys):
        """The commit names a file the hook cannot read from the work tree.
        No scan read it: the commit is blocked, the file is named once, and
        the system's reason is given."""
        self._isolated(tmp_path, monkeypatch)
        repo = self._repo_with_a_committed_file(tmp_path / "repo", work_tree=_UNSCANNED_KEY)
        monkeypatch.chdir(repo)

        def refused(*args, **options):
            raise PermissionError(13, "Permission denied", "k.py")

        with patch("builtins.open", refused):
            code, err = TestWhereTheCommitRuns._run("git commit -m x k.py", capsys)

        assert code == 2, err
        lines = err.splitlines()
        assert (lines[0], lines[-1]) == _INCOMPLETE_BLOCK, err
        assert lines.count("* COMMIT CHECK INCOMPLETE: work-tree file k.py could not be "
                           "read (Permission denied); its scans did not run.") == 1, err
        assert "SACROSANCT" not in err, err

    def test_a_work_tree_list_git_does_not_answer_for_blocks_the_commit(
            self, tmp_path, monkeypatch, capsys):
        """The question that lists what the commit reads from the work tree
        is not answered: the commit is blocked before any file is read, and
        the block says which list it was."""
        import git_commit_check

        self._isolated(tmp_path, monkeypatch)
        self._repo_with_a_committed_file(tmp_path / "repo")
        monkeypatch.chdir(tmp_path / "repo")

        def unanswered(argv, **options):
            if argv[-4:] == ["diff", "--name-only", "--diff-filter=d", "-z"]:
                return None
            return subprocess.CompletedProcess(argv, 0, stdout=b"k.py\0")

        input_data = {"tool_input": {"command": "git commit -a -m x"}}
        with (
            patch("sys.stdin", io.StringIO(json.dumps(input_data))),
            patch("git_commit_check.run_git", side_effect=unanswered) as asked,
            pytest.raises(SystemExit) as exc,
        ):
            git_commit_check.main()

        assert exc.value.code == 2
        # The staged list first, then the question that was not answered.
        assert asked.call_count == 2, asked.call_args_list
        lines = capsys.readouterr().err.splitlines()
        assert lines[0] == _INCOMPLETE_BLOCK[0], lines
        assert lines[2] == (
            "* COMMIT CHECK INCOMPLETE: the list of files the commit reads from the work "
            "tree could not be read (git did not answer within 5 s or could not be "
            "started); no file was scanned"), lines
        assert lines[-1] == git_commit_check._WORK_TREE_CLOSER, lines

    def test_a_commit_in_another_repository_reads_that_work_tree(
            self, tmp_path, monkeypatch, capsys):
        """`cd <other> && git commit -a -m x`: the files are read from the
        other repository's work tree, and the key there blocks the commit."""
        self._isolated(tmp_path, monkeypatch)
        other = self._repo_with_a_committed_file(tmp_path / "other", work_tree=_UNSCANNED_KEY)
        here = tmp_path / "here"
        here.mkdir()
        monkeypatch.chdir(here)

        code, err = TestWhereTheCommitRuns._run(f"cd {other} && git commit -a -m x", capsys)

        assert code == 2, err
        assert "SACROSANCT VIOLATION: Potential OpenAI API key in k.py" in err, err

    # ---- the same shapes with the real git: where the commit runs, and the
    # key staged there

    @pytest.mark.parametrize("shape", [
        "REPO={other}; git -C $REPO commit -m x",
        "REPO={other}; git -C ${REPO} commit -m x",
        "cd {other} && REPO={other}; git --work-tree ${REPO} commit -m x",
        "cd {other} && REPO={other}/.git; git --git-dir ${REPO} commit -m x",
        "cd {other} && REPO=user.name=x; git -c ${REPO} commit -m x",
        'bash -c "git -C {other} commit -m x"',
        'sh -c "git -C {other} commit -m x"',
        'eval "git -C {other} commit -m x"',
        "env -C {other} git commit -m x",
        "builtin cd {other} && git commit -m x",
    ], ids=["brace-variable", "brace-attached", "work-tree", "git-dir", "config",
            "bash-c", "sh-c", "eval", "env-directory", "builtin-cd"])
    def test_a_commit_the_command_shows_is_scanned_where_it_runs(
            self, tmp_path, monkeypatch, capsys, shape):
        """The key is staged in another repository and nothing in the
        session's. Each command names that repository in a way the reader
        did not read: with a variable in braces, inside a quoted string, by a
        wrapper's own option, after `builtin cd`. The real git is asked
        there, and the key blocks the commit."""
        self._isolated(tmp_path, monkeypatch)
        other = self._repo_with_a_staged_file(tmp_path / "other")
        here = tmp_path / "here"
        here.mkdir()
        monkeypatch.chdir(here)

        code, err = TestWhereTheCommitRuns._run(shape.replace("{other}", str(other)), capsys)

        assert code == 2, err
        assert "SACROSANCT VIOLATION: Potential OpenAI API key in k.py" in err, err

    @pytest.mark.parametrize("shape", [
        'REPO={key}; cd "$REPO" && git commit -m x',
        "REPO={key}; cd ${REPO} && git commit -m x",
        'export REPO={key}; cd "$REPO" && git commit -m x',
        'REPO={key} sh -c \'cd "$REPO" && git commit -m x\'',
    ], ids=["assignment-then-cd", "braces", "export", "prefix-then-shell"])
    def test_a_variable_is_expanded_as_the_line_assigns_it_with_the_real_git(
            self, tmp_path, monkeypatch, capsys, shape):
        """The hook's environment holds REPO for a repository with nothing to
        find, and the line assigns it another repository, where the key is
        staged and where bash commits. The real git is asked there."""
        self._isolated(tmp_path, monkeypatch)
        key = self._repo_with_a_staged_file(tmp_path / "key")
        plain = self._repo_with_a_staged_file(tmp_path / "plain", key=False)
        here = tmp_path / "here"
        here.mkdir()
        monkeypatch.chdir(here)
        monkeypatch.setenv("REPO", str(plain))

        code, err = TestWhereTheCommitRuns._run(shape.replace("{key}", str(key)), capsys)

        assert code == 2, err
        assert "SACROSANCT VIOLATION: Potential OpenAI API key in k.py" in err, err

    def test_an_assignment_before_a_command_scans_where_the_environment_points(
            self, tmp_path, monkeypatch, capsys):
        """`REPO=<line> git -C "$REPO" commit`: bash expands `$REPO` before
        the assignment holds, so the commit runs where the environment
        points. The key staged there blocks; staged in the line's repository
        only, it is not what the commit takes, and the commit is left to
        git."""
        self._isolated(tmp_path, monkeypatch)
        key = self._repo_with_a_staged_file(tmp_path / "key")
        plain = self._repo_with_a_staged_file(tmp_path / "plain", key=False)
        here = tmp_path / "here"
        here.mkdir()
        monkeypatch.chdir(here)
        for environment, line, expected in ((key, plain, 2), (plain, key, 0)):
            monkeypatch.setenv("REPO", str(environment))

            code, err = TestWhereTheCommitRuns._run(
                f'REPO={line} git -C "$REPO" commit -m x', capsys)

            assert code == expected, (environment, err)
            assert ("Potential OpenAI API key in k.py" in err) == (expected == 2), err

    def test_a_commit_after_a_cd_to_an_unset_variable_blocks_without_asking_git(
            self, tmp_path, monkeypatch, capsys):
        """The `cd` names a variable that is not set. The commit is not
        placed: nothing is asked of git (a directory named like the word
        would have been scanned instead), and the block names the word."""
        import git_commit_check

        monkeypatch.delenv("PACT_UNSET_VARIABLE", raising=False)
        monkeypatch.chdir(tmp_path)
        with patch("git_commit_check.run_git") as asked:
            code, err = TestWhereTheCommitRuns._run(
                "cd $PACT_UNSET_VARIABLE && git commit -m x", capsys)

        asked.assert_not_called()
        assert code == 2, err
        lines = err.splitlines()
        assert lines[0] == "Error: PACT commit check failed", err
        assert lines[2] == (
            "* COMMIT CHECK INCOMPLETE: a commit command in this line could not be read "
            "(its repository is unknown: `$PACT_UNSET_VARIABLE` stands for a directory the "
            "command does not show: a variable that is set nowhere, or a value computed "
            "when the command runs); no file was scanned"), err
        assert lines[-1] == git_commit_check._COMMAND_CLOSER, err

    def test_a_directory_named_like_a_variable_is_not_taken_for_one(
            self, tmp_path, monkeypatch, capsys):
        """A repository with nothing staged is literally named `$REPO` in the
        session's directory, a key is staged in the session's directory
        itself, and the line says `cd $REPO` with REPO set nowhere. The
        commit does not run in the directory named like the word: it is not
        scanned there, and the commit is blocked."""
        import git_commit_check

        monkeypatch.delenv("REPO", raising=False)
        self._isolated(tmp_path, monkeypatch)
        here = self._repo_with_a_staged_file(tmp_path / "here")
        self._repo_with_a_staged_file(here / "$REPO", key=False)
        monkeypatch.chdir(here)

        with patch("git_commit_check.run_git", wraps=git_commit_check.run_git) as asked:
            code, err = TestWhereTheCommitRuns._run("cd $REPO && git commit -m x", capsys)

        asked.assert_not_called()
        assert code == 2, err
        assert "COMMIT CHECK INCOMPLETE: a commit command in this line could not be read" in err

    def test_a_single_quoted_variable_blocks_naming_the_literal_directory(
            self, tmp_path, monkeypatch, capsys):
        """`cd '$REPO'`: the directory is the literal word, and git refuses
        it; the refusal is the block, and it names the word."""
        import git_commit_check

        monkeypatch.setenv("REPO", "/set/o")
        monkeypatch.chdir(tmp_path)

        code, err = TestWhereTheCommitRuns._run("cd '$REPO' && git commit -m x", capsys)

        assert code == 2, err
        assert any(line.startswith(
            "* COMMIT CHECK INCOMPLETE: the staged file list could not be read "
            "(git exited 128: fatal: cannot change to '$REPO'") for line in err.splitlines()
        ), err
        assert err.splitlines()[-1] == git_commit_check._LIST_CLOSER, err


    # ---- the rest of what this cycle reads, each as far as its refusal

    def test_a_here_document_indented_with_tabs_is_not_read_either(self):
        """The same with `<<-`, whose body may begin with tabs. The words of a
        body are not read, and do not make the line a commit the older rule
        took. N1: a here-document that never ends has no body to skip; its
        lines are read as commands, so a commit spelled there is scanned.
        Before, they were skipped to the end of the command."""
        import git_commit_check

        assert git_commit_check._commits_in("cat <<-EOF\n\tgit commit -m x\n\tEOF") == []
        assert git_commit_check._commits_in(
            "git commit -F - <<-EOF\n\tIt's done\n\tEOF") == [([], {})]
        assert git_commit_check._commits_in("cat <<EOF\ngit commit -m x\ncd /o") == [([], {})]
        assert git_commit_check._commits_in(
            "cat <<-EOF\n\tgit commit -m x") == [([], {})]

    @pytest.mark.parametrize("command, answer", [
        ('cd /x | cat; VAR="git commit"', (["-C", "/x"], {"VAR": "git commit"})),
        ('REPO=/r; cd "$REPO" | cat; VAR="git commit"',
         (["-C", "/r"], {"REPO": "/r", "VAR": "git commit"})),
        ('cd $REPO && VAR="git commit"', None),
        ('cd $REPO | cat; VAR="git commit"', None),
    ], ids=["cd-in-text", "assignment-in-text", "cd-not-shown", "cd-in-text-not-shown"])
    def test_a_line_no_command_of_which_is_read_is_read_as_its_text(
            self, monkeypatch, command, answer):
        """The `cd` runs in a pipeline, so it changes nothing, and the only
        commit is the value of an assignment alone: no command of the line
        is read as a commit. The line is taken as the older rule took it, as
        its text reads: its last `cd` places it, and its assignments are set
        for its questions. A `cd` the command does not show leaves the commit
        unplaced, whether the reader read that `cd` or only the text names
        it."""
        import git_commit_check

        monkeypatch.delenv("REPO", raising=False)
        found = git_commit_check._commits_in(command)
        if answer is None:
            assert len(found) == 1 and found[0][0] is None, found
        else:
            assert found == [answer], found

    def test_a_command_that_cannot_be_read_and_commits_nothing_is_left_alone(self, capsys):
        """A quote left open in a line that does not spell a commit: the
        shell would not run it, and the check asks for nothing."""
        import git_commit_check

        input_data = {"tool_input": {"command": 'cat "a file'}}
        with (
            patch("sys.stdin", io.StringIO(json.dumps(input_data))),
            patch("git_commit_check.get_staged_files") as listed,
            pytest.raises(SystemExit) as exc,
        ):
            git_commit_check.main()

        assert exc.value.code == 0
        listed.assert_not_called()

    def test_an_unreadable_line_is_read_from_its_text(self, capsys):
        """A quote left open in a line that spells a commit after a `cd` and
        an assignment: the `cd` and the assignment are read from the text,
        and the staged files are asked for there, with the variable set.
        Before, the hook's own directory was asked, with nothing set."""
        import git_commit_check

        input_data = {"tool_input": {
            "command": "cd /o && GIT_DIR=/r/.git git commit -m 'unbalanced"}}
        with (
            patch("sys.stdin", io.StringIO(json.dumps(input_data))),
            patch("git_commit_check.get_staged_files", return_value=[]) as listed,
            pytest.raises(SystemExit) as exc,
        ):
            git_commit_check.main()

        assert exc.value.code == 0
        listed.assert_called_once_with((["-C", "/o"], {"GIT_DIR": "/r/.git"}))

    def test_an_empty_directory_and_a_name_exported_without_a_value_set_nothing(
            self, monkeypatch):
        """`cd ''` changes nothing in bash, so the commit is read where the
        line is; `export VAR` exports a name without giving it one, so no
        variable is set for the questions."""
        import git_commit_check

        monkeypatch.delenv("VAR", raising=False)
        assert git_commit_check._commits_in("cd '' && git commit -m x") == [([], {})]
        assert git_commit_check._commits_in('cd "" && git commit -m x') == [([], {})]
        assert git_commit_check._commits_in("export VAR; git commit -m x") == [([], {})]

    @pytest.mark.parametrize("command, question, answer, reason", [
        ("git commit -a -m x", "unstaged", 128, "git exited 128: fatal: not a git repository"),
        ("git commit -m x k.py", "listed", 128, "git exited 128: fatal: not a git repository"),
        ("git commit -m x k.py", "root", 128, "git exited 128: fatal: not a git repository"),
        ("git commit -m x k.py", "listed", None,
         "git did not answer within 5 s or could not be started"),
        ("git commit -m x k.py", "root", None,
         "git did not answer within 5 s or could not be started"),
    ], ids=["unstaged-error", "listed-error", "root-error", "listed-unanswered",
            "root-unanswered"])
    def test_each_question_about_the_work_tree_blocks_when_it_fails(
            self, tmp_path, monkeypatch, capsys, command, question, answer, reason):
        """A commit that reads the work tree asks three questions of git
        after its staged list: the changed files, the named paths and the top
        of the work tree. When one does not answer, or exits with an error,
        the commit is blocked before any file is read, and the block carries
        git's reason when it wrote one."""
        import git_commit_check

        self._isolated(tmp_path, monkeypatch)
        repo = self._repo_with_a_committed_file(tmp_path / "repo", work_tree=_UNSCANNED_KEY)
        monkeypatch.chdir(repo)
        spelled = {"unstaged": ["diff", "--name-only", "--diff-filter=d", "-z"],
                   "listed": ["diff", "--name-only", "--diff-filter=d", "-z", "HEAD", "--", "k.py"],
                   "root": ["rev-parse", "--show-toplevel"]}

        def run_git(argv, **options):
            if argv[-len(spelled[question]):] == spelled[question]:
                return None if answer is None else subprocess.CompletedProcess(
                    argv, answer, stdout=b"", stderr=b"fatal: not a git repository\n")
            if question == "root" and argv[-7:] == spelled["listed"]:
                return subprocess.CompletedProcess(argv, 0, stdout=b"k.py\0")
            return subprocess.CompletedProcess(argv, 0, stdout=b"")

        input_data = {"tool_input": {"command": command}}
        with (
            patch("sys.stdin", io.StringIO(json.dumps(input_data))),
            patch("git_commit_check.run_git", side_effect=run_git) as asked,
            pytest.raises(SystemExit) as exc,
        ):
            git_commit_check.main()

        assert exc.value.code == 2
        # A commit naming paths asks for the staged list not at all; a diff
        # that fails costs one more question, to see whether a HEAD is there.
        calls = {"unstaged-error": 2, "unstaged-unanswered": 2, "listed-error": 2,
                 "listed-unanswered": 1, "root-error": 2, "root-unanswered": 2}
        scenario = f"{question}-{'error' if answer else 'unanswered'}"
        assert asked.call_count == calls[scenario], asked.call_args_list
        if question == "listed" and answer:
            # HEAD is there, so the refusal of the diff itself is the cause named.
            assert asked.call_args_list[1].args[0][-4:] == ["rev-parse", "--verify", "--quiet",
                                                           "HEAD"]
        lines = capsys.readouterr().err.splitlines()
        assert lines[2] == (
            "* COMMIT CHECK INCOMPLETE: the list of files the commit reads from the work "
            f"tree could not be read ({reason}); no file was scanned"), lines
        assert lines[-1] == git_commit_check._WORK_TREE_CLOSER, lines


# A key in a file that is in HEAD before the commit a line names.
_KEY_IN_HEAD = 'old = "' + "sk-" + "y" * 24 + '"\n'
# The environment names that place a commit (B1), and `GIT_` names that do not.
_PLACING_NAMES = ["GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
                  "GIT_OBJECT_DIRECTORY", "GIT_NAMESPACE", "GIT_DISCOVERY_ACROSS_FILESYSTEM",
                  "GIT_CEILING_DIRECTORIES", "GIT_LITERAL_PATHSPECS", "GIT_GLOB_PATHSPECS",
                  "GIT_NOGLOB_PATHSPECS", "GIT_ICASE_PATHSPECS"]
_OTHER_GIT_NAMES = ["GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_AUTHOR_DATE",
                    "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "GIT_COMMITTER_DATE",
                    "GIT_EDITOR", "GIT_SEQUENCE_EDITOR", "GIT_PAGER", "GIT_TERMINAL_PROMPT",
                    "GIT_ASKPASS", "GIT_SSH_COMMAND", "GIT_TRACE", "GIT_REFLOG_ACTION",
                    "GIT_DEFAULT_HASH", "GIT_OPTIONAL_LOCKS", "GIT_ATTR_SOURCE", "GIT_INDEX_VERSION",
                    "GIT_NO_REPLACE_OBJECTS", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
                    "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM",
                    "GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0"]
_TRACKED = {"k.py": "k = 1\n", "src/a.py": "a = 1\n", "src/sub/b.py": "b = 1\n",
            "src/old.py": _KEY_IN_HEAD}


class TestWhatBugbotFound:
    """What three Bugbot threads found in the command reader at d659273d, and
    the shapes of the same family the lead added to the cycle. B1: any
    `GIT_` value the command did not show left the commit unplaced. B2: a
    commit naming paths read every tracked file under the paths and the
    whole staged list. B3: a `git` among the words of another command read
    its option values from the exported and prefix variables only. E: a
    command substitution in an option's value passed unread, and a `git`
    named by a variable or by a substitution was no command. B2, found
    while it was fixed: the shell expands a brace in an unquoted path
    before git sees the word, and the reader handed git the word as it
    stood. Each arm's
    docstring names its item. A shape with a wrapper word is read in-process
    only: the hook's `main()` runs here against the real git, and nothing
    runs the wrapper."""

    # git on PATH and a home directory of the test's own, as the class before.
    _isolated = staticmethod(TestWhatTheCommandShows._isolated)

    @staticmethod
    def _committed(path, tracked_env=False):
        """A real repository with `.gitignore`, a clean `k.py`, `src/a.py`,
        `src/sub/b.py` and `src/old.py` committed; `src/old.py` holds a key,
        in HEAD since before. With `tracked_env`, a `.env` that is tracked
        although the ignore file lists it."""
        path.mkdir()
        _git_init(path)

        def git(*args):
            subprocess.run(["git", *args], cwd=path, check=True, capture_output=True,
                           timeout=30)

        (path / ".gitignore").write_text(".env\n", encoding="utf-8")
        git("add", ".gitignore")
        if tracked_env:
            (path / ".env").write_text("TOKEN=x\n", encoding="utf-8")
            git("add", "-f", ".env")
        for name, text in _TRACKED.items():
            (path / name).parent.mkdir(parents=True, exist_ok=True)
            (path / name).write_text(text, encoding="utf-8")
        git("add", "-A")
        git("commit", "-q", "-m", "init")
        return path

    @staticmethod
    def _stage(path, name, text):
        """A file written and staged in `path`."""
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(text, encoding="utf-8")
        subprocess.run(["git", "add", name], cwd=path, check=True, capture_output=True,
                       timeout=30)

    # ---- B1: which environment names place a commit

    @pytest.mark.parametrize("name", _PLACING_NAMES)
    def test_b1_a_placing_name_the_command_does_not_show_leaves_the_commit_unplaced(
            self, tmp_path, monkeypatch, capsys, name):
        """B1 (any `GIT_` value unplaces the commit): a name that moves the
        repository, the work tree, the index, the object store, the way a
        repository is found or the way a pathspec is matched, set to a value
        the command does not show, leaves the commit unplaced: exit 2 as an
        incomplete check that names the variable, and no key is claimed,
        since nothing is scanned."""
        self._isolated(tmp_path, monkeypatch)
        here = TestWhatTheCommandShows._repo_with_a_staged_file(tmp_path / "here")
        monkeypatch.chdir(here)
        monkeypatch.delenv("PACT_UNSET", raising=False)
        monkeypatch.delenv(name, raising=False)

        code, err = TestWhereTheCommitRuns._run(f'{name}="$PACT_UNSET" git commit -m x', capsys)

        assert code == 2, err
        assert (f"COMMIT CHECK INCOMPLETE: a commit command in this line could not be read "
                f"(its repository is unknown: `{name}` is set to `$PACT_UNSET`, which the "
                "command does not show); no file was scanned") in err, err
        assert "Potential OpenAI API key" not in err, err

    @pytest.mark.parametrize("name", _OTHER_GIT_NAMES)
    def test_b1_any_other_git_name_does_not_unplace_the_commit(
            self, tmp_path, monkeypatch, capsys, name):
        """B1: a `GIT_` name that moves nothing (who commits, the editor, the
        pager, a trace, a configuration source) does not leave the commit
        unplaced, whatever value the command does not show: the commit is
        scanned where it runs, so a key staged there is named. Before, every
        `GIT_` name did, and the commit was blocked as an unknown repository
        without a scan."""
        self._isolated(tmp_path, monkeypatch)
        here = TestWhatTheCommandShows._repo_with_a_staged_file(tmp_path / "here")
        monkeypatch.chdir(here)
        monkeypatch.delenv("PACT_UNSET", raising=False)
        monkeypatch.delenv(name, raising=False)

        code, err = TestWhereTheCommitRuns._run(f'{name}="$PACT_UNSET" git commit -m x', capsys)

        assert code == 2, err
        assert "SACROSANCT VIOLATION: Potential OpenAI API key in k.py" in err, err
        assert "COMMIT CHECK INCOMPLETE" not in err, err

    def test_b1_an_excluded_name_with_a_clean_tree_is_left_to_git(
            self, tmp_path, monkeypatch, capsys):
        """B1: the same names with nothing to find: the commit is left to
        git, which commits in the current directory."""
        self._isolated(tmp_path, monkeypatch)
        here = TestWhatTheCommandShows._repo_with_a_staged_file(tmp_path / "here", key=False)
        monkeypatch.chdir(here)
        monkeypatch.delenv("PACT_UNSET", raising=False)

        code, err = TestWhereTheCommitRuns._run(
            'GIT_AUTHOR_NAME="$PACT_UNSET" GIT_CONFIG_COUNT="$PACT_UNSET" git commit -m x',
            capsys)

        assert code == 0, err
        assert "VIOLATION" not in err, err

    def test_b1_a_value_the_command_does_not_show_is_left_out_of_the_questions(
            self, capsys):
        """B1: a variable the command does not show is left out of the
        environment of the questions (git itself refuses GIT_CONFIG_COUNT set
        to such a text); a value the command shows still reaches git. Before,
        every variable was passed as written."""
        import git_commit_check

        asked = []

        def run_git(argv, **options):
            asked.append(options.get("env"))
            return subprocess.CompletedProcess(argv, 0, stdout=b"")

        for command, present, absent in (
                ('GIT_PAGER="$PACT_UNSET" git commit -m x', {}, ["GIT_PAGER"]),
                ('GIT_AUTHOR_NAME="Probe Name" git commit -m x',
                 {"GIT_AUTHOR_NAME": "Probe Name"}, [])):
            asked.clear()
            input_data = {"tool_input": {"command": command}}
            with (
                patch("sys.stdin", io.StringIO(json.dumps(input_data))),
                patch("git_commit_check.run_git", side_effect=run_git),
                pytest.raises(SystemExit) as exc,
            ):
                git_commit_check.main()

            assert exc.value.code == 0 and asked, command
            # No environment is given when nothing readable is left to give.
            for given in asked:
                for name, value in present.items():
                    assert (given or {}).get(name) == value, command
                for name in absent:
                    assert name not in (given or {}), command
            assert bool(present) == any(given is not None for given in asked), command

    # ---- B2: a commit naming paths reads what git writes

    def test_b2_a_commit_naming_paths_reads_only_what_git_writes(
            self, tmp_path, monkeypatch, capsys):
        """B2 (pathspecs scan every tracked file): `git commit -m x .` writes
        src/a.py alone; src/old.py holds a key that is in HEAD, unchanged.
        The hook reads src/a.py from the work tree and nothing else, and
        leaves the commit to git. Before, every tracked file under the paths
        was read, so the old key blocked the commit."""
        import git_commit_check

        self._isolated(tmp_path, monkeypatch)
        here = self._committed(tmp_path / "here")
        (here / "src" / "a.py").write_text("a = 2\n", encoding="utf-8")
        monkeypatch.chdir(here)
        with patch("git_commit_check.get_work_tree_file_content",
                   wraps=git_commit_check.get_work_tree_file_content) as read:
            code, err = TestWhereTheCommitRuns._run("git commit -m x .", capsys)

        assert code == 0, err
        # Each scan that reads a .py file reads it once: two scans, two reads.
        assert [call.args[0] for call in read.call_args_list] == [str(here / "src" / "a.py")] * 2

    def test_b2_a_staged_key_outside_the_paths_does_not_block(
            self, tmp_path, monkeypatch, capsys):
        """B2: `git commit -m x src/` writes the paths it names and nothing
        staged outside them. A key staged in k.py, outside the paths, is not
        written, is not read, and does not block. Before, the whole staged
        list was scanned for a commit naming paths."""
        self._isolated(tmp_path, monkeypatch)
        here = self._committed(tmp_path / "here")
        self._stage(here, "k.py", _UNSCANNED_KEY)
        (here / "src" / "a.py").write_text("a = 2\n", encoding="utf-8")
        monkeypatch.chdir(here)

        code, err = TestWhereTheCommitRuns._run("git commit -m x src/", capsys)

        assert code == 0, err
        assert "k.py" not in err, err

    def test_b2_a_key_under_the_paths_blocks(self, tmp_path, monkeypatch, capsys):
        """B2: a key staged under the paths is written by the commit and
        is named."""
        self._isolated(tmp_path, monkeypatch)
        here = self._committed(tmp_path / "here")
        self._stage(here, "src/sub/k.py", _UNSCANNED_KEY)
        monkeypatch.chdir(here)

        code, err = TestWhereTheCommitRuns._run("git commit -m x src/", capsys)

        assert code == 2, err
        assert "SACROSANCT VIOLATION: Potential OpenAI API key in src/sub/k.py" in err, err

    def test_b2_the_staged_list_is_not_asked_for_a_commit_naming_paths(self, capsys):
        """B2: for a commit naming paths, with no `--include`, the staged
        list is neither asked for nor scanned: git writes the named paths
        only. The paths the commit writes are still asked for."""
        import git_commit_check

        asked = []

        def run_git(argv, **options):
            asked.append(list(argv))
            return subprocess.CompletedProcess(argv, 0, stdout=b"")

        input_data = {"tool_input": {"command": "git commit -m x src/a.py"}}
        with (
            patch("sys.stdin", io.StringIO(json.dumps(input_data))),
            patch("git_commit_check.run_git", side_effect=run_git),
            pytest.raises(SystemExit) as exc,
        ):
            git_commit_check.main()

        assert exc.value.code == 0
        assert not any("cached" in argv for argv in asked), asked
        assert asked[0][-3:] == ["HEAD", "--", "src/a.py"], asked

    @pytest.mark.parametrize("pathspecs, written", [
        (["'src/*.py'"], ["src/a.py", "src/sub/b.py"]),
        ([".", ":!src/sub"], ["src/a.py"]),
        (["src/a.py", "src/sub"], ["src/a.py", "src/sub/b.py"]),
        (["src/old.py"], []),
    ], ids=["glob", "negated", "two-paths", "unchanged"])
    def test_b2_the_files_read_are_the_files_git_writes_for_a_pathspec(
            self, tmp_path, monkeypatch, capsys, pathspecs, written):
        """B2: for a glob and for a negated pathspec, the files the hook
        reads from the work tree are the paths `git diff --name-only HEAD --
        <pathspec>` names, and a second world shows git writes exactly those
        paths and no others. The glob is quoted, as a pathspec written for
        git is: unquoted, the shell would expand it before git sees it. A
        path whose file is unchanged is written by no commit and read by
        none, whatever it holds."""
        import git_commit_check

        self._isolated(tmp_path, monkeypatch)
        here = self._committed(tmp_path / "here")
        there = self._committed(tmp_path / "there")
        for repo in (here, there):
            for name, text in (("src/a.py", "a = 2\n"), ("src/sub/b.py", "b = 2\n")):
                (repo / name).write_text(text, encoding="utf-8")
        spelled = " ".join(pathspecs)
        bare = [pathspec.strip("'") for pathspec in pathspecs]
        named = subprocess.run(["git", "diff", "--name-only", "HEAD", "--", *bare],
                              cwd=here, capture_output=True, text=True, check=True).stdout.split()
        assert sorted(named) == sorted(written), named
        monkeypatch.chdir(here)
        with patch("git_commit_check.get_work_tree_file_content",
                   wraps=git_commit_check.get_work_tree_file_content) as read:
            code, err = TestWhereTheCommitRuns._run(f"git commit -m x -- {spelled}", capsys)
        assert code == 0, err
        # Each scan that reads a .py file reads it once: two scans, two reads.
        assert sorted(os.path.relpath(call.args[0], here) for call in read.call_args_list) == \
            sorted(written * 2)

        def count():
            return subprocess.run(["git", "rev-list", "--count", "--all"], cwd=there,
                                  capture_output=True, text=True).stdout.strip()

        before = count()
        subprocess.run(["bash", "-c", f"git commit -m x -- {spelled}"], cwd=there,
                       capture_output=True)
        if written:
            changed = subprocess.run(["git", "diff-tree", "--no-commit-id", "--name-only", "-r",
                                      "HEAD"], cwd=there, capture_output=True, text=True).stdout.split()
            assert count() != before and sorted(changed) == sorted(written), changed
        else:
            assert count() == before

    @staticmethod
    def _commit_more(path, files):
        """Files written in `path`, staged and committed there."""
        for name, text in files.items():
            TestWhatBugbotFound._stage(path, name, text)
        subprocess.run(["git", "commit", "-qm", "more"], cwd=path, check=True,
                       capture_output=True, timeout=30)

    @pytest.mark.parametrize("word, written", [
        ("src/{a,sub/b}.py", ["src/a.py", "src/sub/b.py"]),
        ("src/{1..3}.py", ["src/1.py", "src/2.py", "src/3.py"]),
        ("src/{a,{sub/b,1},old}.py", ["src/a.py", "src/sub/b.py", "src/1.py", "src/old.py"]),
        ("src/{a,$PACT_B}.py", ["src/a.py", "src/sub/b.py"]),
    ], ids=["list", "sequence", "nested", "variable"])
    def test_b2_a_brace_in_a_path_is_expanded_as_the_shell_expands_it(
            self, tmp_path, monkeypatch, capsys, word, written):
        """B2 (pathspecs scan every tracked file), found while it was fixed:
        the shell expands a brace in an unquoted path before git sees the
        word, so `src/{a,b}.py` commits two files. For a list, a sequence, a
        nested list and an alternative that is a variable, the files the hook
        reads from the work tree are the paths the commit writes, and a
        second world shows bash and git write exactly those. A brace with
        one item and no sequence is not expanded, by the shell or by the
        reader. Before, the hook handed git the one word with the braces,
        which names nothing, and read no file."""
        import git_commit_check

        self._isolated(tmp_path, monkeypatch)
        monkeypatch.setenv("PACT_B", "sub/b")
        here = self._committed(tmp_path / "here")
        there = self._committed(tmp_path / "there")
        numbers = {f"src/{number}.py": f"{number} = 1\n" for number in (1, 2, 3)}
        changed = {"src/a.py": "a = 2\n", "src/sub/b.py": "b = 2\n", "src/old.py": "old = 1\n",
                   **{name: text.replace(" = 1", " = 2") for name, text in numbers.items()}}
        for repo in (here, there):
            self._commit_more(repo, numbers)
            for name, text in changed.items():
                (repo / name).write_text(text, encoding="utf-8")
        monkeypatch.chdir(here)
        with patch("git_commit_check.get_work_tree_file_content",
                   wraps=git_commit_check.get_work_tree_file_content) as read:
            code, err = TestWhereTheCommitRuns._run(f"git commit -m x -- {word}", capsys)
        assert code == 0, err
        # Each scan that reads a .py file reads it once: two scans, two reads.
        assert sorted(os.path.relpath(call.args[0], here) for call in read.call_args_list) == \
            sorted(written * 2)

        def count():
            return subprocess.run(["git", "rev-list", "--count", "--all"], cwd=there,
                                  capture_output=True, text=True).stdout.strip()

        before = count()
        subprocess.run(["bash", "-c", f"git commit -m x -- {word}"], cwd=there,
                       capture_output=True)
        changed_by_git = subprocess.run(
            ["git", "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD"], cwd=there,
            capture_output=True, text=True).stdout.split()
        assert count() != before and sorted(changed_by_git) == sorted(written), changed_by_git

    @pytest.mark.parametrize("spelled", ["'src/{a,b}.py'", '"src/{a,b}.py"',
                                          "src/'{a,b}'.py", "src/\\{a,b\\}.py"],
                             ids=["single", "double", "part-single", "escaped"])
    def test_b2_a_brace_inside_quotes_is_left_as_written(
            self, tmp_path, monkeypatch, capsys, spelled):
        """B2: a brace inside quotes, or one a backslash quotes, is not
        expanded by the shell. The word is one path as written, which names
        no file here; git is asked for it, reads nothing, and the commit is
        left to git, which refuses the path."""
        import git_commit_check

        self._isolated(tmp_path, monkeypatch)
        here = self._committed(tmp_path / "here")
        for name in ("src/a.py", "src/sub/b.py"):
            (here / name).write_text("x = 2\n", encoding="utf-8")
        monkeypatch.chdir(here)
        with patch("git_commit_check.get_work_tree_file_content",
                   wraps=git_commit_check.get_work_tree_file_content) as read:
            code, err = TestWhereTheCommitRuns._run(f"git commit -m x -- {spelled}", capsys)
        assert code == 0, err
        assert read.call_args_list == []

    @pytest.mark.parametrize("spelled", ['src/"{a"x,b}.py', 'src/{sub/,}"b".py', "src/{1..600}.py",
                                          "{a,b}" * 10],
                             ids=["quoted-inside", "quoted-after", "over-limit", "too-many"])
    def test_b2_a_brace_beside_a_quote_reads_every_changed_file(
            self, tmp_path, monkeypatch, capsys, spelled):
        """B2: a path word with a brace outside quotes in a word that has a
        quoted part, and one whose brace makes more words than the reader
        reads (`_BRACE_LIMIT`, 512). The reader cannot expand the first as
        the shell does, and does not read the second; it reads every tracked
        file git finds changed, which holds whatever such a commit writes."""
        import git_commit_check

        self._isolated(tmp_path, monkeypatch)
        here = self._committed(tmp_path / "here")
        changed = ["src/a.py", "src/sub/b.py"]
        for name in changed:
            (here / name).write_text("x = 2\n", encoding="utf-8")
        monkeypatch.chdir(here)
        with patch("git_commit_check.get_work_tree_file_content",
                   wraps=git_commit_check.get_work_tree_file_content) as read:
            code, err = TestWhereTheCommitRuns._run(f"git commit -m x -- {spelled}", capsys)
        assert code == 0, err
        assert sorted(os.path.relpath(call.args[0], here) for call in read.call_args_list) == \
            sorted(changed * 2)

    @pytest.mark.parametrize("option, written", [("-m {a,b}.py", ["b.py"]),
                                                 ("--message {a,b}.py", ["b.py"]),
                                                 ("-m '{a,b}.py'", []),
                                                 ('-m "fix {a,b}"', [])],
                             ids=["short", "long", "quoted", "quoted-message"])
    def test_b2_a_brace_in_an_options_value_reads_every_changed_file(
            self, tmp_path, monkeypatch, capsys, option, written):
        """B2: the shell cuts an unquoted brace in an option's value into
        several words, and the words after the first are the commit's paths,
        so `git commit -m {a,b}.py` commits the path `b.py`. Such a commit is
        read as one that takes every changed file, and a key in the
        work-tree copy of `b.py` blocks it. A value in quotes is one word, the
        message, and nothing is read. A second world shows what bash and git
        write."""
        import git_commit_check

        self._isolated(tmp_path, monkeypatch)
        here = self._committed(tmp_path / "here")
        there = self._committed(tmp_path / "there")
        for repo in (here, there):
            self._commit_more(repo, {"b.py": "b = 1\n"})
        (here / "b.py").write_text(_UNSCANNED_KEY, encoding="utf-8")
        (there / "b.py").write_text("b = 2\n", encoding="utf-8")
        monkeypatch.chdir(here)
        with patch("git_commit_check.get_work_tree_file_content",
                   wraps=git_commit_check.get_work_tree_file_content) as read:
            code, err = TestWhereTheCommitRuns._run(f"git commit {option}", capsys)

        def count():
            return subprocess.run(["git", "rev-list", "--count", "--all"], cwd=there,
                                  capture_output=True, text=True).stdout.strip()

        before = count()
        subprocess.run(["bash", "-c", f"git commit {option}"], cwd=there, capture_output=True)
        if not written:
            assert count() == before
            assert code == 0, err
            assert read.call_args_list == []
            return
        changed_by_git = subprocess.run(
            ["git", "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD"], cwd=there,
            capture_output=True, text=True).stdout.split()
        assert count() != before and changed_by_git == written, changed_by_git
        assert code == 2, err
        assert "SACROSANCT VIOLATION: Potential OpenAI API key in b.py" in err, err

    def test_b2_include_adds_the_staged_list(self, tmp_path, monkeypatch, capsys):
        """B2: with `-i`, git stages the named paths and commits the index
        too, so a key staged outside the paths is written and is named."""
        self._isolated(tmp_path, monkeypatch)
        here = self._committed(tmp_path / "here")
        self._stage(here, "k.py", _UNSCANNED_KEY)
        (here / "src" / "a.py").write_text("a = 2\n", encoding="utf-8")
        monkeypatch.chdir(here)

        code, err = TestWhereTheCommitRuns._run("git commit -i -m x src/", capsys)

        assert code == 2, err
        assert "SACROSANCT VIOLATION: Potential OpenAI API key in k.py" in err, err

    def test_b2_untracked_files_under_the_paths_are_not_read(
            self, tmp_path, monkeypatch, capsys):
        """B2: a commit naming paths writes tracked files only; an untracked
        file under the paths, with a key in it, is neither written nor read."""
        self._isolated(tmp_path, monkeypatch)
        here = self._committed(tmp_path / "here")
        (here / "src" / "new.py").write_text(_UNSCANNED_KEY, encoding="utf-8")
        (here / "src" / "a.py").write_text("a = 2\n", encoding="utf-8")
        monkeypatch.chdir(here)

        code, err = TestWhereTheCommitRuns._run("git commit -m x src/", capsys)

        assert code == 0, err

    def test_b2_a_branch_with_no_commit_has_the_empty_tree_as_its_base(
            self, tmp_path, monkeypatch, capsys):
        """B2: git lets a commit name paths on a branch that has no commit
        yet, and writes those paths alone. The paths are measured from the
        empty tree there: the named clean path is left to git, and the key
        staged beside it does not block; naming the key's path blocks."""
        self._isolated(tmp_path, monkeypatch)
        here = tmp_path / "here"
        here.mkdir()
        subprocess.run(["git", "init", "-q", "."], cwd=here, check=True, capture_output=True,
                       timeout=30)
        for name, text in ((".gitignore", ".env\n"), ("a.py", "a = 1\n"),
                           ("k.py", _UNSCANNED_KEY)):
            (here / name).write_text(text, encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=here, check=True, capture_output=True,
                       timeout=30)
        monkeypatch.chdir(here)

        code, err = TestWhereTheCommitRuns._run("git commit -m x -- a.py", capsys)
        assert code == 0, err
        code, err = TestWhereTheCommitRuns._run("git commit -m x -- k.py", capsys)
        assert code == 2, err
        assert "SACROSANCT VIOLATION: Potential OpenAI API key in k.py" in err, err

    def test_b2_a_tracked_env_blocks_by_the_ignore_rule_alone(
            self, tmp_path, monkeypatch, capsys):
        """B2, the standing rule: in a repository that tracks `.env`, a
        commit naming paths is blocked by `.env is not ignored by git`, the
        rule as it is on main (git's check-ignore consults the index). The
        scan itself names no file: `.env` is outside the paths."""
        self._isolated(tmp_path, monkeypatch)
        here = self._committed(tmp_path / "here", tracked_env=True)
        (here / "src" / "a.py").write_text("a = 2\n", encoding="utf-8")
        monkeypatch.chdir(here)

        code, err = TestWhereTheCommitRuns._run("git commit -m x src/", capsys)

        assert code == 2, err
        assert "SACROSANCT VIOLATION: .env is not ignored by git." in err, err
        assert "Attempting to commit environment file" not in err, err
        assert "Potential OpenAI API key" not in err, err

    def test_b2_a_modified_tracked_env_under_the_paths_blocks(
            self, tmp_path, monkeypatch, capsys):
        """B2: the same `.env`, modified and named by the commit: git writes
        it, the hook reads it from the work tree, and it is named."""
        self._isolated(tmp_path, monkeypatch)
        here = self._committed(tmp_path / "here", tracked_env=True)
        (here / ".env").write_text("TOKEN=y\n", encoding="utf-8")
        monkeypatch.chdir(here)

        code, err = TestWhereTheCommitRuns._run("git commit -m x .", capsys)

        assert code == 2, err
        assert "SACROSANCT VIOLATION: Attempting to commit environment file: .env" in err, err

    # ---- B3: a wrapped git reads its option values as a direct git does

    @staticmethod
    def _two_repositories(tmp_path):
        """A session checkout with nothing staged, a repository with a key
        staged and one with a clean file staged."""
        key = TestWhatTheCommandShows._repo_with_a_staged_file(tmp_path / "key")
        clean = TestWhatTheCommandShows._repo_with_a_staged_file(tmp_path / "clean", key=False)
        here = tmp_path / "here"
        here.mkdir()
        return here, key, clean

    @pytest.mark.parametrize("shape", [
        'REPO={key}; timeout 5 git -C "$REPO" commit -m x',
        'REPO={key}; xargs -I{} git -C "$REPO" commit -m x',
        'REPO={key}; stdbuf -oL git --git-dir "$REPO/.git" commit -m x',
        'REPO={key}; find . -maxdepth 0 -exec git -C "$REPO" commit -m x \\;',
    ], ids=["timeout", "xargs", "stdbuf-git-dir", "find-exec"])
    def test_b3_a_wrapped_git_reads_its_options_as_a_direct_git_does(
            self, tmp_path, monkeypatch, capsys, shape):
        """B3 (wrapped git ignores shell variables): the hook's environment
        holds REPO for a clean repository; the line assigns REPO the
        repository where the key is staged, before a wrapper. The wrapped
        git's `-C` and `--git-dir` are read with the line's variable, as a
        direct git's are, and the key is named. Before, they were read from
        the exported and prefix variables only: the clean repository was
        scanned and the hook exited 0."""
        self._isolated(tmp_path, monkeypatch)
        here, key, clean = self._two_repositories(tmp_path)
        monkeypatch.chdir(here)
        monkeypatch.setenv("REPO", str(clean))

        code, err = TestWhereTheCommitRuns._run(shape.replace("{key}", str(key)), capsys)

        assert code == 2, err
        assert "SACROSANCT VIOLATION: Potential OpenAI API key in k.py" in err, err

    def test_b3_the_same_line_without_the_variable_in_the_environment(
            self, tmp_path, monkeypatch, capsys):
        """B3: with REPO in no environment, the line still shows the
        repository, and the key staged there is named. Before, the commit
        was left unplaced as an unknown repository."""
        self._isolated(tmp_path, monkeypatch)
        here, key, clean = self._two_repositories(tmp_path)
        monkeypatch.chdir(here)
        monkeypatch.delenv("REPO", raising=False)

        code, err = TestWhereTheCommitRuns._run(
            f'REPO={key}; timeout 5 git -C "$REPO" commit -m x', capsys)

        assert code == 2, err
        assert "SACROSANCT VIOLATION: Potential OpenAI API key in k.py" in err, err

    def test_b3_a_variable_set_nowhere_leaves_a_wrapped_commit_unplaced(
            self, tmp_path, monkeypatch, capsys):
        """B3: the shape that already failed closed at d659273d. With the
        variable in no environment and not on the line, the commit is not
        placed: exit 2 as an incomplete check that names the variable, and
        nothing is scanned."""
        self._isolated(tmp_path, monkeypatch)
        here, key, clean = self._two_repositories(tmp_path)
        monkeypatch.chdir(here)
        monkeypatch.delenv("REPO", raising=False)

        code, err = TestWhereTheCommitRuns._run('timeout 5 git -C "$REPO" commit -m x', capsys)

        assert code == 2, err
        assert ("COMMIT CHECK INCOMPLETE: a commit command in this line could not be read "
                "(its repository is unknown: `$REPO` stands for a directory the command "
                "does not show") in err, err
        assert "Potential OpenAI API key" not in err, err

    @pytest.mark.parametrize("in_environment, expected", [(False, 2), (True, 0)],
                             ids=["variable-nowhere", "environment-holds-clean"])
    def test_b3_an_assignment_before_the_wrapper_is_for_the_environment_only(
            self, tmp_path, monkeypatch, capsys, in_environment, expected):
        """B3: bash expands a wrapper's arguments before an assignment
        written in front of it holds. `REPO=<key repository> timeout 5 git -C
        "$REPO" commit -m x` reads `$REPO` as the shell does: set nowhere,
        the commit is not placed (incomplete, naming `$REPO`); with the
        hook's environment holding a clean repository, that repository is
        scanned and the commit is left to git, as bash commits there. Before,
        the assignment fed the words and the key of the line's repository
        was named for a commit that does not run there."""
        self._isolated(tmp_path, monkeypatch)
        here, key, clean = self._two_repositories(tmp_path)
        monkeypatch.chdir(here)
        if in_environment:
            monkeypatch.setenv("REPO", str(clean))
        else:
            monkeypatch.delenv("REPO", raising=False)

        code, err = TestWhereTheCommitRuns._run(
            f'REPO={key} timeout 5 git -C "$REPO" commit -m x', capsys)

        assert code == expected, err
        assert "Potential OpenAI API key" not in err, err
        if expected == 2:
            assert "COMMIT CHECK INCOMPLETE" in err and "`$REPO`" in err, err

    def test_b3_a_string_handed_to_a_shell_sees_the_exported_variables_only(
            self, tmp_path, monkeypatch, capsys):
        """B3: the rule of the cycle before stands. A child shell does not
        see a variable the line assigned without an export, so the `$REPO`
        in the string is the environment's: the clean repository is scanned
        and the commit is left to git, as bash commits there."""
        self._isolated(tmp_path, monkeypatch)
        here, key, clean = self._two_repositories(tmp_path)
        monkeypatch.chdir(here)
        monkeypatch.setenv("REPO", str(clean))

        code, err = TestWhereTheCommitRuns._run(
            f'REPO={key}; sh -c \'git -C "$REPO" commit -m x\'', capsys)

        assert code == 0, err
        assert "VIOLATION" not in err, err

    # ---- E: the lead's extension, five shapes of the same family

    @pytest.mark.parametrize("shape", [
        "git -C $(pwd) commit -m x",
        "git -C `pwd` commit -m x",
        "git --git-dir `pwd`/.git commit -m x",
        "git -C $(pwd)/sub commit -m x",
        "git -C $(pwd)/ commit -m x",
        "git -C x`pwd` commit -m x",
        "git -C `pwd`/ commit -m x",
        "timeout 5 git -C `pwd` commit -m x",
    ], ids=["substitution", "backquotes", "git-dir", "glued-suffix", "glued-slash",
            "glued-prefix", "backquotes-then-slash", "wrapped"])
    def test_e1_a_command_substitution_in_a_placing_option_leaves_the_commit_unplaced(
            self, tmp_path, monkeypatch, capsys, shape):
        """E1 (the lead's extension; the test lane's `git -C $(pwd) commit`
        and backquoted `pwd`): the value of `-C`, `--git-dir` or `--work-tree`
        is computed when the command runs, so the repository is not shown:
        exit 2 as an incomplete check, and no key is claimed. Before, the
        subcommand lay past the substitution and no commit was read: exit 0
        and nothing asked, while bash committed in the current directory."""
        self._isolated(tmp_path, monkeypatch)
        here = TestWhatTheCommandShows._repo_with_a_staged_file(tmp_path / "here")
        monkeypatch.chdir(here)

        code, err = TestWhereTheCommitRuns._run(shape, capsys)

        assert code == 2, err
        assert "COMMIT CHECK INCOMPLETE: a commit command in this line could not be read" in err, err
        assert "stands for a directory the command does not show" in err, err
        assert "Potential OpenAI API key" not in err, err

    @pytest.mark.parametrize("shape, expected", [
        ("git -C $(pwd) status", 0), ("git commit -m `pwd`", 2),
        ('git commit -m "$(cat notes.txt)"', 2), ("git -C `pwd` log", 0),
    ], ids=["status", "backquoted-message", "message", "log"])
    def test_e1_a_substitution_that_places_nothing_does_not_unplace_a_commit(
            self, tmp_path, monkeypatch, capsys, shape, expected):
        """E1: a git command that is not a commit is not blocked by a
        substitution in its option values; a commit whose message is a
        command substitution is scanned as before, and a key staged in the
        current directory is named."""
        self._isolated(tmp_path, monkeypatch)
        here = TestWhatTheCommandShows._repo_with_a_staged_file(tmp_path / "here")
        monkeypatch.chdir(here)

        code, err = TestWhereTheCommitRuns._run(shape, capsys)

        assert code == expected, err
        assert ("Potential OpenAI API key in k.py" in err) is (expected == 2), err

    @pytest.mark.parametrize("shape", [
        'G="git -C {key} commit"; $G -m x',
        'export G="git -C {key} commit"; $G -m x',
        'G="git"; $G -C {key} commit -m x',
    ], ids=["assignment", "export", "name-only"])
    def test_e2_a_git_command_held_in_a_variable_is_read_as_bash_reads_it(
            self, tmp_path, monkeypatch, capsys, shape):
        """E2 (the extension; the test lane's `G="git commit"; $G -m x`): a
        bare `$G` is split into words as the shell splits its value, so a
        git command the line keeps in a variable is read: the repository its
        words name, where the key is staged, is scanned. Before, `$G` was no
        command word and no commit was read: exit 0 and nothing asked."""
        self._isolated(tmp_path, monkeypatch)
        here, key, clean = self._two_repositories(tmp_path)
        monkeypatch.chdir(here)
        monkeypatch.delenv("G", raising=False)

        code, err = TestWhereTheCommitRuns._run(shape.replace("{key}", str(key)), capsys)

        assert code == 2, err
        assert "SACROSANCT VIOLATION: Potential OpenAI API key in k.py" in err, err

    def test_e2_a_variable_the_hook_holds_is_read_as_well(self, tmp_path, monkeypatch, capsys):
        """E2: a variable the hook's environment holds is read like one the
        line assigns."""
        self._isolated(tmp_path, monkeypatch)
        here, key, clean = self._two_repositories(tmp_path)
        monkeypatch.chdir(here)
        monkeypatch.setenv("G", f"git -C {key} commit")

        code, err = TestWhereTheCommitRuns._run("$G -m x", capsys)

        assert code == 2, err
        assert "SACROSANCT VIOLATION: Potential OpenAI API key in k.py" in err, err

    @pytest.mark.parametrize("shape", [
        '$(echo git) -C {key} commit -m x',
        '`echo git` -C {key} commit -m x',
        '$(echo "git -C {key} commit") -m x',
    ], ids=["substitution", "backquotes", "several-words"])
    def test_e3_a_git_name_from_an_echo_substitution_is_read(
            self, tmp_path, monkeypatch, capsys, shape):
        """E3 (the extension; the test lane's `$(echo git) commit -m x`): a
        command name that `echo` produces, in a command substitution or in
        backquotes, is the output of the echo, as it is for the shell. The
        git command it names is read, and the key in the repository its
        words name is named. Before, the name was not read: exit 0 and
        nothing asked."""
        self._isolated(tmp_path, monkeypatch)
        here, key, clean = self._two_repositories(tmp_path)
        monkeypatch.chdir(here)

        code, err = TestWhereTheCommitRuns._run(shape.replace("{key}", str(key)), capsys)

        assert code == 2, err
        assert "SACROSANCT VIOLATION: Potential OpenAI API key in k.py" in err, err

    def test_e3_an_echo_substitution_in_a_placing_option_still_leaves_the_commit_unplaced(
            self, tmp_path, monkeypatch, capsys):
        """E3: the echo is read where it names the command, not where it
        gives an option its value: a command substitution in a placing option
        is a value the reader cannot resolve, and the commit is left
        unplaced."""
        self._isolated(tmp_path, monkeypatch)
        here = TestWhatTheCommandShows._repo_with_a_staged_file(tmp_path / "here")
        monkeypatch.chdir(here)

        code, err = TestWhereTheCommitRuns._run("git -C $(echo x) commit -m x", capsys)

        assert code == 2, err
        assert "COMMIT CHECK INCOMPLETE" in err and "Potential OpenAI API key" not in err, err
        assert "stands for a directory the command does not show" in err, err

    @pytest.mark.parametrize("shape", [
        '"git" commit -m x', 'G="git commit"; $G -m x', "$(echo git) commit -m x",
    ], ids=["quoted-name", "variable", "echo"])
    def test_e4_the_shapes_that_blocked_at_d659273d_still_block(
            self, tmp_path, monkeypatch, capsys, shape):
        """E4: the three of the test lane's five shapes that did not let the
        key through at d659273d: a quoted `git` is the command, and the
        variable and the echo forms matched the older rule. Each still names
        the key staged in the current directory."""
        self._isolated(tmp_path, monkeypatch)
        here = TestWhatTheCommandShows._repo_with_a_staged_file(tmp_path / "here")
        monkeypatch.chdir(here)

        code, err = TestWhereTheCommitRuns._run(shape, capsys)

        assert code == 2, err
        assert "SACROSANCT VIOLATION: Potential OpenAI API key in k.py" in err, err


class TestWhatTheLaneAdded:
    """What the r17 backend lane found in the cycle-18 reader at d659273d, with
    the lead's rulings. N1: a `<<` in shell arithmetic was taken for a
    here-document, and a here-document that never ends skipped the rest of
    the command. N2: a commit naming paths listed every tracked file under
    them. N3: a wrapper's directory option was read only right after the
    wrapper, and only env's short form was known. N4: the per-command
    fallback had no arm. N5: an echo redirected to a file blocked the commit,
    and the catch-all of `main()` was named nowhere. N6: an unset variable
    for `cd` left the commit unplaced. Each arm's docstring names its item.
    A shape with a wrapper word is read in-process or by the hook only:
    nothing runs the wrapper, and `sudo` is never run."""

    # git on PATH and a home directory of the test's own, as the classes before.
    _isolated = staticmethod(TestWhatTheCommandShows._isolated)
    _committed = staticmethod(TestWhatBugbotFound._committed)
    _two_repositories = staticmethod(TestWhatBugbotFound._two_repositories)
    _run = staticmethod(TestWhereTheCommitRuns._run)
    _key = "SACROSANCT VIOLATION: Potential OpenAI API key in k.py"

    # ---- N1: a shift in arithmetic is no here-document

    @pytest.mark.parametrize("line", [
        'x=$(( 1 << 2 )); echo $x\ngit commit -m msg',
        '(( 1 << 2 ))\ngit commit -m x',
        'z=$(( (1 << 2) + 1 )); echo $z\ngit commit -m msg',
        'w=$(( $(echo 1) << 2 )); echo $w\ngit commit -m msg',
        'echo "1 << 2"\ngit commit -m x',
        'cat <<EOF\ngit commit -m x\nEOF\ngit commit -m y',
        'x=$(( 1 << EOF ))\ngit commit -m msg\nEOF',
    ], ids=["shift", "arithmetic-command", "nested", "substitution", "quoted", "here-document",
            "a-later-line-equals-the-word"])
    def test_n1_a_shift_in_arithmetic_is_no_here_document(
            self, tmp_path, monkeypatch, capsys, line):
        """N1 (a `<<` in shell arithmetic taken for a here-document): with a
        key staged, the commit on the line after a shift in `$(( ... ))`,
        after an arithmetic command, with the shift in quotes, and after a
        true here-document's end line, exits 2 and names the key. The last
        row has a later line equal to the word after the shift: were the
        shift a here-document, that line would end its body and the commit
        before it would be skipped. Before, the rest of the command was
        skipped as the body of a here-document, and the hook exited 0."""
        self._isolated(tmp_path, monkeypatch)
        here = TestWhatTheCommandShows._repo_with_a_staged_file(tmp_path / "here")
        monkeypatch.chdir(here)

        code, err = self._run(line, capsys)

        assert code == 2, err
        assert self._key in err, err

    @pytest.mark.parametrize("body", [
        "cat <<EOF\ngit commit -m x\nEOF", "cat <<'END'\ngit commit -m x\nEND",
        "cat <<-EOF\n\tgit commit -m x\n\tEOF",
    ], ids=["plain", "quoted", "tabbed"])
    def test_n1_the_body_of_a_here_document_with_an_end_line_is_not_read(
            self, tmp_path, monkeypatch, capsys, body):
        """N1: a here-document whose end line is there is still text for its
        command. A commit spelled in its body is not read: with a clean
        index the hook asks nothing and exits 0."""
        self._isolated(tmp_path, monkeypatch)
        monkeypatch.chdir(self._committed(tmp_path / "here"))

        with patch("git_commit_check.get_staged_files") as listed:
            code, err = self._run(body, capsys)

        assert code == 0, err
        listed.assert_not_called()

    def test_n1_a_here_document_that_never_ends_is_read_as_commands(
            self, tmp_path, monkeypatch, capsys):
        """N1: a here-document without an end line has no body to skip, so
        its lines are read as commands. `cat <<EOF` and `git commit -m x` on
        the next line exits 2 with the key named. Before, the rest of the
        command was skipped. The shell would not run that commit either:
        the block is the fail-safe one."""
        self._isolated(tmp_path, monkeypatch)
        here = TestWhatTheCommandShows._repo_with_a_staged_file(tmp_path / "here")
        monkeypatch.chdir(here)

        code, err = self._run("cat <<EOF\ngit commit -m x", capsys)

        assert code == 2, err
        assert self._key in err, err

    # ---- N2: an unchanged tracked file under the paths

    def test_n2_an_unchanged_tracked_key_under_the_paths_does_not_block(
            self, tmp_path, monkeypatch, capsys):
        """N2 (every tracked file under the paths was read): `src/old.py`
        holds a key, in HEAD since before, and nothing under the paths
        writes a key: `git commit -m x .` exits 0 and asks git for the
        changed paths only. Before, `src/old.py` was read and the commit
        was blocked."""
        import git_commit_check

        self._isolated(tmp_path, monkeypatch)
        here = self._committed(tmp_path / "here")
        (here / "src" / "a.py").write_text("a = 2\n", encoding="utf-8")
        monkeypatch.chdir(here)
        with patch("git_commit_check.get_work_tree_file_content",
                   wraps=git_commit_check.get_work_tree_file_content) as read:
            code, err = self._run("git commit -m x .", capsys)

        assert code == 0, err
        assert [os.path.relpath(call.args[0], here) for call in read.call_args_list] == [
            "src/a.py", "src/a.py"], read.call_args_list

    # ---- N3: a wrapper's directory option, wherever it stands

    @pytest.mark.parametrize("command, answer", [
        ("sudo -u user --chdir=/x git commit -m y", (["-C", "/x"], {})),
        ("env --chdir=/x git commit -m y", (["-C", "/x"], {})),
        ("timeout 5 sudo --chdir=/x git commit -m y", (["-C", "/x"], {})),
        ("env -u NAME --chdir /x git commit -m y", (["-C", "/x"], {})),
        ("sudo -nD /x git commit -m y", (["-C", "/x"], {})),
        ("sudo -R /r --chdir=/x git commit -m y", (["-C", "/x"], {})),
        ("env -S A=1 -C /x git commit -m y", (["-C", "/x"], {"A": "1"})),
        ("nice -n 5 env --chdir=/x git commit -m y", (["-C", "/x"], {})),
        ("flock -w 5 /l sudo --chdir=/x git commit -m y", (["-C", "/x"], {})),
        ("sudo --chdir=a env -C b git commit -m y", (["-C", "a", "-C", "b"], {})),
        ("sudo --chroot /r --chdir=/x git commit -m y", (["-C", "/x"], {})),
        ("env --unset NAME --chdir=/x git commit -m y", (["-C", "/x"], {})),
        ("cd /o; sudo -u user --chdir=/x git commit -m y", (["-C", "/o", "-C", "/x"], {})),
        ("sudo -- --chdir=/x git commit -m y", ([], {})),
        ("sudo -C 3 git commit -m y", ([], {})),
        ("flock /l -c 'git commit -m y'", ([], {})),
        ("sudo -u user git commit -m y", ([], {})),
        ("timeout 5 git commit -m x", ([], {})),
        ("nice -n 3 echo git commit", None),
    ], ids=["sudo-after-user", "env-long", "timeout-sudo", "env-after-unset", "sudo-bundled",
            "sudo-after-chroot", "env-split-string", "nice-env", "flock-sudo", "relative-then-relative",
            "sudo-after-long-chroot", "env-after-long-unset", "after-a-cd", "after-double-dash",
            "sudo-close-from", "flock-command", "no-directory", "timeout", "nice-echo"])
    def test_n3_the_reader_on_each_wrapper_shape(self, command, answer):
        """N3 (a wrapper's directory option read only right after it): the
        reader's answer for each shape. After an option that takes a value,
        in the long spelling, bundled, and through nested wrappers, the
        commit is placed in the directory the wrapper names. After `--` the
        word is the command sudo runs; sudo's `-C` closes file descriptors
        and names none. An echo behind a wrapper prints, and is not read."""
        import git_commit_check

        assert git_commit_check._commits_in(command) == ([] if answer is None else [answer])

    @pytest.mark.parametrize("shape", [
        "sudo -u user --chdir={x} git commit -m y",
        "env --chdir={x} git commit -m y",
        "timeout 5 sudo --chdir={x} git commit -m y",
        "env -u NAME --chdir {x} git commit -m y",
        "sudo -nD {x} git commit -m y",
        "sudo -R /r --chdir={x} git commit -m y",
        "sudo --chroot /r --chdir={x} git commit -m y",
        "env --unset NAME --chdir={x} git commit -m y",
        "env -S A=1 -C {x} git commit -m y",
        "nice -n 5 env --chdir={x} git commit -m y",
        "flock -w 5 /tmp/lock sudo --chdir={x} git commit -m y",
        "stdbuf -o L sudo --chdir={x} git commit -m y",
        "setsid sudo --chdir={x} git commit -m y",
        "xargs -I{} sudo --chdir={x} git commit -m y",
        "sudo --chdir={x} -u user git commit -m y",
        "nohup sudo --chdir={x} git commit -m y",
        "time sudo --chdir={x} git commit -m y",
    ], ids=["sudo-after-user", "env-long", "timeout-sudo", "env-after-unset", "sudo-bundled",
            "sudo-after-chroot", "sudo-after-long-chroot", "env-after-long-unset", "env-split-string",
            "nice-env", "flock-sudo", "stdbuf-sudo", "setsid-sudo", "xargs-sudo", "sudo-before-user",
            "nohup-sudo", "time-sudo"])
    def test_n3_a_wrappers_directory_option_is_read_wherever_it_stands(
            self, tmp_path, monkeypatch, capsys, shape):
        """N3: the key is staged in the directory the wrapper names, and a
        clean file where the session sits. After an option that takes a
        value, in the long spelling, bundled, and through nested wrappers,
        the commit is asked of that directory and the key is named. Before,
        it was scanned in the session's directory and the hook exited 0.
        (The hook reads the line; nothing runs the wrapper.)"""
        self._isolated(tmp_path, monkeypatch)
        here, key, clean = self._two_repositories(tmp_path)
        monkeypatch.chdir(here)

        code, err = self._run(shape.replace("{x}", str(key)), capsys)

        assert code == 2, err
        assert self._key in err, err

    @pytest.mark.parametrize("shape", [
        "sudo -u user --chdir={x} git commit -m y",
        "env --chdir={x} git commit -m y",
        "timeout 5 sudo --chdir={x} git commit -m y",
    ], ids=["sudo", "env", "timeout-sudo"])
    def test_n3_the_mirror_names_no_key_of_the_session_directory(
            self, tmp_path, monkeypatch, capsys, shape):
        """N3, the mirror: the key is staged where the session sits, and a
        clean file in the directory the wrapper names. The commit runs there,
        so the hook exits 0 and names no key. Before, the session's directory
        was scanned and its key named: a block of a commit of another
        directory."""
        self._isolated(tmp_path, monkeypatch)
        key = TestWhatTheCommandShows._repo_with_a_staged_file(tmp_path / "key")
        clean = TestWhatTheCommandShows._repo_with_a_staged_file(tmp_path / "clean", key=False)
        monkeypatch.chdir(key)

        code, err = self._run(shape.replace("{x}", str(clean)), capsys)

        assert code == 0, err
        assert "Potential OpenAI API key" not in err, err

    def test_n3_a_directory_option_the_command_does_not_show_leaves_the_commit_unplaced(
            self, tmp_path, monkeypatch, capsys):
        """N3: `env --chdir="$PACT_UNSET" git commit -m y`, with a key staged
        where the session sits. The directory is a value the command does
        not show: the commit is not placed, nothing is scanned, and the block
        names the variable. Before, the option was not known and the key in
        the session's directory was named for a commit that runs elsewhere."""
        self._isolated(tmp_path, monkeypatch)
        monkeypatch.delenv("PACT_UNSET", raising=False)
        here = TestWhatTheCommandShows._repo_with_a_staged_file(tmp_path / "here")
        monkeypatch.chdir(here)

        code, err = self._run('env --chdir="$PACT_UNSET" git commit -m y', capsys)

        assert code == 2, err
        assert "COMMIT CHECK INCOMPLETE" in err and "`$PACT_UNSET`" in err, err
        assert "Potential OpenAI API key" not in err, err

    def test_a_here_string_glued_to_its_operator_keeps_its_word(
            self, tmp_path, monkeypatch, capsys):
        """Found while N5 was read: a redirection operator glued to the word
        after it swallowed that word's first character, so `sh <<<$C` reached
        the reader as `sh C`. The hook's environment holds the line the shell
        is handed, `git commit`: the word is read whole now, and the key is
        named. Before, nothing was read and the hook exited 0."""
        self._isolated(tmp_path, monkeypatch)
        monkeypatch.setenv("C", "git commit")
        here = TestWhatTheCommandShows._repo_with_a_staged_file(tmp_path / "here")
        monkeypatch.chdir(here)

        code, err = self._run("sh <<<$C", capsys)

        assert code == 2, err
        assert self._key in err, err

    # ---- N4: the fallback of one command

    def test_n4_the_fallback_of_one_command_answers_what_the_line_no_longer_does(
            self, tmp_path, monkeypatch, capsys):
        """N4 (the per-command fallback had no arm): `git status` is read as
        a git command, so the line is no longer read by the older rule. The
        command after it holds a string that spells the commit across a
        newline, which the reader cannot read as commands. The fallback of
        that command takes it as the older rule did, and the key staged where
        the session sits is named. Without that layer nothing is read and the
        hook exits 0."""
        import git_commit_check

        line = 'git status; cat "git\ncommit -m x"'
        assert git_commit_check._commits_in(line) == [([], {})]
        self._isolated(tmp_path, monkeypatch)
        here = TestWhatTheCommandShows._repo_with_a_staged_file(tmp_path / "here")
        monkeypatch.chdir(here)

        code, err = self._run(line, capsys)

        assert code == 2, err
        assert self._key in err, err

    # ---- N5: what an echo prints is read only when it is executed

    @pytest.mark.parametrize("command", [
        "echo git commit > notes.txt", "echo git commit >> notes.txt",
        "echo 'git commit' > notes.txt 2>&1", "printf '%s\\n' 'git commit -m x' > notes.txt",
        "echo git commit > notes.txt; ls", "echo git commit > notes.txt && ls",
    ], ids=["write", "append", "with-descriptor", "printf", "then-ls", "and-ls"])
    def test_n5_an_echo_written_to_a_file_commits_nothing(
            self, tmp_path, monkeypatch, capsys, command):
        """N5 (an echo redirected to a file blocked the commit): the echo's
        output goes to a file that nothing on the line names again. With a
        key staged, the hook exits 0 and asks nothing. Before, an echo behind
        a redirection was read as commands and the key was named."""
        self._isolated(tmp_path, monkeypatch)
        here = TestWhatTheCommandShows._repo_with_a_staged_file(tmp_path / "here")
        monkeypatch.chdir(here)

        with patch("git_commit_check.get_staged_files") as listed:
            code, err = self._run(command, capsys)

        assert code == 0, err
        listed.assert_not_called()

    @pytest.mark.parametrize("command, lead", [
        ("echo git commit | sh", []),
        ("printf 'git commit -m x\\n' | bash", []),
        ("echo git commit > s.sh; bash s.sh", []),
        ("echo git commit > s.sh\nbash s.sh", []),
        ("echo git commit > s.sh; cat s.sh | sh", []),
        ("echo git commit > s.sh; sh < s.sh", []),
        ("echo git commit >(sh)", []),
        ("cd /o; echo git commit > s.sh; bash s.sh", ["-C", "/o"]),
        ("cd /o; echo git commit > s.sh; ls", None),
    ], ids=["pipe-sh", "pipe-bash", "script-then-bash", "script-then-bash-next-line", "cat-into-sh",
            "sh-reads-it", "process-substitution", "after-a-cd", "after-a-cd-not-run"])
    def test_n5_an_echo_whose_output_is_executed_is_read_where_it_runs(
            self, command, lead):
        """N5: piped into a shell, written into a process substitution, or
        written to a file that a later command names again: its words run,
        and the commit among them is read where they run, the directory of
        the `cd` before them included. The last row writes the file and
        names it nowhere again: nothing is read."""
        import git_commit_check

        assert git_commit_check._commits_in(command) == ([] if lead is None else [(lead, {})])

    @pytest.mark.parametrize("command", [
        "echo git commit | sh", "echo git commit > s.sh; bash s.sh", "echo git commit > s.sh\nbash s.sh",
    ], ids=["pipe", "script", "script-next-line"])
    def test_n5_an_echo_whose_output_is_executed_names_the_key(
            self, tmp_path, monkeypatch, capsys, command):
        """N5, with the real git: the echo's output is executed, and the key
        staged where the session sits is named: exit 2."""
        self._isolated(tmp_path, monkeypatch)
        here = TestWhatTheCommandShows._repo_with_a_staged_file(tmp_path / "here")
        monkeypatch.chdir(here)

        code, err = self._run(command, capsys)

        assert code == 2, err
        assert self._key in err, err

    # ---- N6: an unset variable for `cd`

    @pytest.mark.parametrize("staged, code", [("here", 2), ("elsewhere", 0)])
    def test_n6_an_unset_variable_for_cd_keeps_the_directory(
            self, tmp_path, monkeypatch, capsys, staged, code):
        """N6 (an unset variable for `cd` left the commit unplaced): `unset V;
        cd "$V" && git commit -m x`. A name the shell did not set expands to
        nothing, and `cd ""` keeps the directory, as bash reads it: the
        commit is scanned where the session sits. The key staged there is
        named; with a clean file there and the key staged in another
        directory, the hook exits 0. Before, the commit was not placed and
        the block named the variable."""
        self._isolated(tmp_path, monkeypatch)
        monkeypatch.delenv("V", raising=False)
        key = TestWhatTheCommandShows._repo_with_a_staged_file(tmp_path / "key")
        clean = TestWhatTheCommandShows._repo_with_a_staged_file(tmp_path / "clean", key=False)
        monkeypatch.chdir(key if staged == "here" else clean)

        found, err = self._run('unset V; cd "$V" && git commit -m x', capsys)

        assert found == code, err
        assert (self._key in err) == (code == 2), err


class TestWhatTheNextLaneFound:
    """What the next review found in the reader, with its arms. A program
    word the command does not show, and a subcommand a command substitution
    stands for, are read or leave the commit unplaced. A string handed to a
    shell is read however it was written, with its spaces escaped or held in
    a variable the line or the hook's environment shows. Strings are read
    nested eight deep, and past that a commit is left unplaced. What a
    command read inside a command substitution stays read. A here-document a
    shell reads as commands is read too, and `<<` inside `${ }` is no
    here-document. A file an echo wrote is read only when a later command
    hands it to a shell. An echo's words run where the command that takes
    its output runs, not in a directory a wrapper names for the echo. A
    string in single quotes is read with the variables the shell that reads
    it has, and a backquote after an option's value is the subcommand, or
    part of the value. Each arm's docstring says what it shows. A shape with
    a wrapper word is read in-process or by the hook only: nothing runs the
    wrapper, and `sudo` is never run."""

    # git on PATH and a home directory of the test's own, as the classes before.
    _isolated = staticmethod(TestWhatTheCommandShows._isolated)
    _two_repositories = staticmethod(TestWhatBugbotFound._two_repositories)
    _run = staticmethod(TestWhereTheCommitRuns._run)
    _key = "SACROSANCT VIOLATION: Potential OpenAI API key in k.py"
    _unreadable = "COMMIT CHECK INCOMPLETE: a commit command in this line could not be read"

    def _key_in_the_session(self, tmp_path, monkeypatch):
        """The session's checkout, with a key staged in it."""
        self._isolated(tmp_path, monkeypatch)
        here = TestWhatTheCommandShows._repo_with_a_staged_file(tmp_path / "here")
        monkeypatch.chdir(here)
        return here

    def _nothing_elsewhere(self, tmp_path, monkeypatch):
        """The session's checkout, a repository with a plain file staged and
        no key; a repository `../key` with a key staged; and a repository
        `../clean` with a plain file."""
        self._isolated(tmp_path, monkeypatch)
        staged = TestWhatTheCommandShows._repo_with_a_staged_file
        key = staged(tmp_path / "key")
        clean = staged(tmp_path / "clean", key=False)
        here = staged(tmp_path / "here", key=False)
        monkeypatch.chdir(here)
        return here, key, clean

    def _left_alone(self, command, capsys):
        """`main()` on `command` with the staged-file list patched out: the
        exit code, stderr, and whether the list was asked for."""
        with patch("git_commit_check.get_staged_files") as listed:
            code, err = self._run(command, capsys)
        return code, err, listed.call_count

    @staticmethod
    def _nested(command, times):
        """`command` inside `times` shells, each `bash -c` and a quoted
        string: the first in single quotes, the rest in double quotes with
        the quotes inside them escaped. It doubles in size per level."""
        text = command
        for _ in range(times - 1):
            text = 'bash -c "' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'
        return "bash -c '" + text + "'"

    # ---- a program word the command does not show

    @pytest.mark.parametrize("shape, word", [
        ('GIT=$(command -v git); "$GIT" commit -m x', "`$GIT`"),
        ('GIT=$(command -v git)\n"$GIT" commit -m x', "`$GIT`"),
        ('"$(command -v git)" commit -m x', "`$(command -v git)`"),
        ("$(which git) commit -m x", "`$(...)`"),
        ('"${GIT}" commit -m x', "`${GIT}`"),
        ('$GIT commit -m x', "`$GIT`"),
        ('timeout 5 "$GIT" commit -m x', "`$GIT`"),
        ('sudo -u user "$GIT" commit -m x', "`$GIT`"),
    ], ids=["assigned-then-quoted", "assigned-the-line-before", "quoted-substitution",
            "substitution", "braced", "bare", "behind-timeout", "behind-sudo"])
    def test_a_program_word_the_command_does_not_show_blocks_and_names_it(
            self, tmp_path, monkeypatch, capsys, shape, word):
        """A key is staged in the checkout. The program that would run
        `commit` is a variable the command computes or sets nowhere, or a
        command substitution: it may be git, so the commit is left unplaced,
        and the block names the word. Before, no commit was read: the hook
        exited 0 and asked nothing, while bash committed the key."""
        self._key_in_the_session(tmp_path, monkeypatch)
        monkeypatch.delenv("GIT", raising=False)

        code, err = self._run(shape, capsys)

        assert code == 2, err
        assert self._unreadable in err and word in err, err
        assert self._key not in err, err

    def test_a_program_word_that_is_not_shown_blocks_a_commit_in_another_repository(
            self, tmp_path, monkeypatch, capsys):
        """`$G -C <dir> commit`: the program word is set nowhere and the
        commit is placed in another directory. It is left unplaced all the
        same, naming the word; the key staged there is not claimed. Before,
        the hook exited 0."""
        here, key, clean = self._nothing_elsewhere(tmp_path, monkeypatch)
        monkeypatch.delenv("G", raising=False)

        code, err = self._run("$G -C ../key commit", capsys)

        assert code == 2, err
        assert self._unreadable in err and "`$G`" in err, err
        assert self._key not in err, err

    @pytest.mark.parametrize("shape", [
        '"$EDITOR" file.txt', "$PY -m pytest", "$MAKE build",
        'G="git -C /other"; "$G" commit -m x', "$(which git) status", "$(ls)",
    ], ids=["editor", "python", "make", "several-words-as-one", "status", "listing"])
    def test_a_program_word_that_shows_no_commit_is_left_alone(
            self, tmp_path, monkeypatch, capsys, shape):
        """A key is staged in the checkout. The program word is not shown,
        and what follows it is not `commit` read as a subcommand: the line
        commits nothing, git is asked for nothing, and the hook exits 0.
        `"$G"` with several words in it is one word to the shell, the name
        of a program that does not exist."""
        self._key_in_the_session(tmp_path, monkeypatch)
        for name in ("EDITOR", "PY", "MAKE", "G"):
            monkeypatch.delenv(name, raising=False)

        code, err, asked = self._left_alone(shape, capsys)

        assert (code, asked) == (0, 0), err

    @pytest.mark.parametrize("shape, where", [
        ('GIT=git; "$GIT" commit -m x', "here"), ("G=git; $G commit -m x", "here"),
        ('BIN=/usr/bin; $BIN/git commit -m x', "here"),
    ], ids=["quoted", "bare", "with-a-directory"])
    def test_a_program_word_a_variable_shows_is_the_program(
            self, tmp_path, monkeypatch, capsys, shape, where):
        """The variable's value is on the line: the program word is what it
        names, and the commit is read where it runs. The key staged in the
        checkout is named. Before, a quoted variable was no program word and
        the hook exited 0."""
        self._key_in_the_session(tmp_path, monkeypatch)

        code, err = self._run(shape, capsys)

        assert code == 2, err
        assert self._key in err, err

    def test_a_program_word_the_hook_environment_shows_is_the_program(
            self, tmp_path, monkeypatch, capsys):
        """The hook's environment holds the variable: `"$GIT"` is the
        program, with the options after it, and the commit is read in the
        repository they name."""
        here, key, clean = self._nothing_elsewhere(tmp_path, monkeypatch)
        monkeypatch.setenv("GIT", shutil.which("git"))

        code, err = self._run('"$GIT" -C ../key commit -m x', capsys)

        assert code == 2, err
        assert self._key in err, err

    # ---- a substitution where the subcommand stands

    @pytest.mark.parametrize("shape", [
        "git $(echo commit) -m x", 'git "$(echo commit)" -m x', "git `echo commit` -m x",
        'git "`echo commit`" -m x',
    ], ids=["substitution", "quoted", "backquotes", "backquotes-quoted"])
    def test_a_subcommand_a_literal_echo_prints_is_read(
            self, tmp_path, monkeypatch, capsys, shape):
        """What a literal `echo` prints in a command substitution is known:
        `commit` stands there, and the commit is read in the checkout, where
        the key is staged. Before, the subcommand lay past the substitution:
        no commit was read and the hook exited 0, while bash committed."""
        self._key_in_the_session(tmp_path, monkeypatch)

        code, err = self._run(shape, capsys)

        assert code == 2, err
        assert self._key in err, err

    @pytest.mark.parametrize("shape", [
        'git $(cat sub.txt) -m x', 'git "$(cat sub.txt)" -m x', "git `cat sub.txt` -m x",
    ], ids=["substitution", "quoted", "backquotes"])
    def test_a_subcommand_a_substitution_computes_blocks_and_names_it(
            self, tmp_path, monkeypatch, capsys, shape):
        """The subcommand is read from a file when the command runs: it may
        be `commit`, so the git command is left unplaced and the block names
        the subcommand. Before, the hook exited 0 and asked nothing, while
        the file held `commit` and bash committed the key."""
        here = self._key_in_the_session(tmp_path, monkeypatch)
        (here / "sub.txt").write_text("commit\n", encoding="utf-8")

        code, err = self._run(shape, capsys)

        assert code == 2, err
        assert self._unreadable in err, err
        assert "the subcommand of this `git` is computed when the command runs" in err, err
        assert self._key not in err, err

    def test_a_substitution_glued_to_a_placing_option_leaves_the_commit_unplaced(
            self, tmp_path, monkeypatch, capsys):
        """`git --git-dir=$(pwd)/.git commit -m x`: the substitution is
        glued to the option, and the commit came after it. The option's
        value is not shown, so the commit is left unplaced, naming it.
        Before, the option word was replaced by the substitution and the
        commit was never read: the hook exited 0, while bash committed."""
        self._key_in_the_session(tmp_path, monkeypatch)

        code, err = self._run("git --git-dir=$(pwd)/.git commit -m x", capsys)

        assert code == 2, err
        assert self._unreadable in err and "`--git-dir=$(...)`" in err, err
        assert self._key not in err, err

    @pytest.mark.parametrize("shape", [
        "git $(echo status)", 'git "$(echo log)" -1', "git '$(cat sub.txt)' -m x", "git \"a b\" -m x",
    ], ids=["status", "log", "quoted-text", "two-words"])
    def test_a_substitution_that_is_no_subcommand_is_no_incomplete_check(
            self, tmp_path, monkeypatch, capsys, shape):
        """A key is staged in the checkout. What the substitution prints is
        not `commit`, or the word is text in single quotes and no
        substitution: no commit is read, git is asked for nothing, and the
        hook exits 0."""
        self._key_in_the_session(tmp_path, monkeypatch)

        code, err, asked = self._left_alone(shape, capsys)

        assert (code, asked) == (0, 0), err

    # ---- a string handed to a shell in anything but a quoted literal

    @pytest.mark.parametrize("shape", [
        r"sh -c git\ -C\ ../key\ commit\ -m\ y", r"eval git\ -C\ ../key\ commit\ -m\ y",
        r"sh <<< git\ -C\ ../key\ commit\ -m\ y",
    ], ids=["sh-c", "eval", "here-string"])
    def test_a_string_written_with_escaped_spaces_is_read_as_commands(
            self, tmp_path, monkeypatch, capsys, shape):
        """The string is one word with its spaces escaped. The shell reads
        it as commands, so the reader does: the commit is read in the
        repository the string names, and the key staged there is named.
        Before, only a quoted string was read: the hook exited 0, while bash
        committed the key."""
        here, key, clean = self._nothing_elsewhere(tmp_path, monkeypatch)

        code, err = self._run(shape, capsys)

        assert code == 2, err
        assert self._key in err, err

    def test_the_reader_reads_a_string_with_escaped_spaces_where_its_cd_places_it(self):
        """The reader's own answers for a string written with its spaces
        escaped: the options and the `cd` inside it place the commit."""
        import git_commit_check

        assert git_commit_check._commits_in(r"sh -c git\ -C\ /o\ commit\ -m\ y") == [
            (["-C", "/o"], {})]
        assert git_commit_check._commits_in(r"eval cd\ /o\ \&\&\ git\ commit") == [
            (["-C", "/o"], {})]
        assert git_commit_check._commits_in(r"sh <<< git\ commit") == [([], {})]

    @pytest.mark.parametrize("shape", [
        "CMD='cd ../key && git commit -m x'; eval \"$CMD\"",
        "CMD='cd ../key && git commit -m x'; sh -c \"$CMD\"",
        "CMD='cd ../key && git commit -m x'; bash -c \"$CMD\"",
        "CMD='cd ../key && git commit -m x'; sh <<< \"$CMD\"",
        "CMD='cd ../key && git commit -m x'\nsh -c \"$CMD\"",
        "CMD='cd ../key && git commit -m x'; eval $CMD",
    ], ids=["eval", "sh-c", "bash-c", "here-string", "assigned-the-line-before", "unquoted"])
    def test_a_string_a_variable_holds_is_read_where_its_cd_places_it(
            self, tmp_path, monkeypatch, capsys, shape):
        """The line assigns the string to a variable, and a shell or `eval`
        reads the variable. Its `cd` places the commit in another
        repository, and the key staged there is named. Before, the commit
        was asked of the session's directory only: the hook exited 0, while
        bash committed the key."""
        here, key, clean = self._nothing_elsewhere(tmp_path, monkeypatch)
        monkeypatch.delenv("CMD", raising=False)

        code, err = self._run(shape, capsys)

        assert code == 2, err
        assert self._key in err, err

    def test_a_string_the_hook_environment_holds_is_read_too(
            self, tmp_path, monkeypatch, capsys):
        """The hook's environment holds the variable a shell reads: its
        value is the string, and the commit it spells is read where that
        string places it."""
        here, key, clean = self._nothing_elsewhere(tmp_path, monkeypatch)
        monkeypatch.setenv("CMD", "cd ../key && git commit -m x")

        code, err = self._run('sh -c "$CMD"', capsys)

        assert code == 2, err
        assert self._key in err, err

    @pytest.mark.parametrize("shape", [
        'sh -c "$NOT_SET_ANYWHERE"', 'eval "$NOT_SET_ANYWHERE"',
        "CMD='cd ../key && git commit -m x' sh -c \"$CMD\"", "CMD='cd ../key && git commit -m x'; sh -c $CMD",
    ], ids=["sh-c", "eval", "prefix-assignment", "unquoted"])
    def test_a_string_expanded_to_nothing_or_run_in_this_shell_is_not_read_there(
            self, tmp_path, monkeypatch, capsys, shape):
        """Nothing is staged in the checkout and the key is in another
        repository. A variable set nowhere is empty, and a variable assigned
        before a command is not yet set where that command's own words are
        expanded: the shell hands the string on empty, and nothing runs in
        the other repository. Unquoted, the variable is split into words of
        this line, so `&&` is no operator and the commit, if any, is this
        line's. The hook exits 0: the key in the other repository is not
        claimed."""
        here, key, clean = self._nothing_elsewhere(tmp_path, monkeypatch)
        monkeypatch.delenv("NOT_SET_ANYWHERE", raising=False)
        monkeypatch.delenv("CMD", raising=False)

        code, err = self._run(shape, capsys)

        assert code == 0, err

    def test_a_variable_given_to_a_command_that_is_no_shell_is_text_not_commands(
            self, tmp_path, monkeypatch, capsys):
        """`grep "$X"` is handed the variable's text, not commands: a value
        that spells a commit with its options is not read as one. The key
        staged in the other repository is not claimed."""
        here, key, clean = self._nothing_elsewhere(tmp_path, monkeypatch)
        (here / "notes.txt").write_text("nothing\n", encoding="utf-8")

        code, err, asked = self._left_alone("X='git -C ../key commit'; grep \"$X\" notes.txt", capsys)

        assert (code, asked) == (0, 0), err

    def test_an_echo_of_a_variable_commits_nothing(self, tmp_path, monkeypatch, capsys):
        """A key is staged in the checkout. `echo "$X"` prints the value of
        a variable that spells a commit: nothing runs, git is asked for
        nothing, and the hook exits 0. Before, the assignment's value was
        taken for a commit and the key was named."""
        self._key_in_the_session(tmp_path, monkeypatch)

        code, err, asked = self._left_alone('X="git commit"; echo "$X"', capsys)

        assert (code, asked) == (0, 0), err

    # ---- strings nested one inside another

    @pytest.mark.parametrize("times", [1, 2, 3, 8], ids=lambda times: f"{times}-deep")
    def test_a_string_nested_to_the_eighth_is_read(self, times):
        """The reader's own answer: a string nested eight deep at most is
        read, and the `cd` inside it places the commit."""
        import git_commit_check

        assert git_commit_check._commits_in(self._nested("cd /o && git commit -m x", times)) == [
            (["-C", "/o"], {})]

    @pytest.mark.parametrize("times", [9, 12], ids=lambda times: f"{times}-deep")
    def test_past_the_eighth_a_commit_is_left_unplaced(self, times):
        """The reader's own answer: past the eighth string nothing is read.
        A commit the string spells is left unplaced, never taken in the
        session's directory."""
        import git_commit_check

        answer = git_commit_check._commits_in(self._nested("cd /o && git commit -m x", times),
                                              selection=True)

        assert len(answer) == 1 and answer[0][0] is None, answer
        assert "a string nested deeper than the reader reads" in answer[0][1], answer

    def test_past_the_eighth_a_string_that_spells_no_commit_is_nothing(self):
        """The reader's own answer: a string past the eighth that spells no
        commit leaves nothing to ask."""
        import git_commit_check

        assert git_commit_check._commits_in(self._nested("ls -l", 12)) == []

    @pytest.mark.parametrize("times", [3, 8], ids=lambda times: f"{times}-deep")
    def test_a_commit_in_a_string_nested_to_the_eighth_is_scanned_where_it_runs(
            self, tmp_path, monkeypatch, capsys, times):
        """A shell inside a shell inside a shell commits in another
        repository: the key staged there is named. Before, only two strings
        were read and the commit was asked of the session's directory: the
        hook exited 0."""
        here, key, clean = self._nothing_elsewhere(tmp_path, monkeypatch)
        command = self._nested("cd ../key && git commit -m x", times)

        code, err = self._run(command, capsys)

        assert code == 2, err
        assert self._key in err, err

    @pytest.mark.parametrize("times", [9], ids=lambda times: f"{times}-deep")
    def test_a_commit_in_a_string_past_the_eighth_blocks_as_an_incomplete_check(
            self, tmp_path, monkeypatch, capsys, times):
        """Nine shells deep, the string is not read. The commit it spells is
        not taken in the session's directory either: the hook exits 2 as an
        incomplete check, names the depth, and claims no key."""
        here, key, clean = self._nothing_elsewhere(tmp_path, monkeypatch)
        command = self._nested("cd ../key && git commit -m x", times)

        code, err = self._run(command, capsys)

        assert code == 2, err
        assert self._unreadable in err and "nested deeper than the reader reads" in err, err
        assert self._key not in err, err

    # ---- what a command read inside a substitution

    @pytest.mark.parametrize("shape", [
        "x=$(git log --grep 'git commit' -1); echo $x",
        "x=`git log --grep 'git commit' -1`; echo $x",
        "echo $(git log --grep git commit)",
    ], ids=["substitution", "backquotes", "echoed"])
    def test_what_a_command_read_inside_a_substitution_stays_read(
            self, tmp_path, monkeypatch, capsys, shape):
        """A key is staged in the checkout. The only `git commit` on the
        line is an argument of a git command, or the output of an echo,
        inside a command substitution: nothing commits. git is asked for
        nothing and the hook exits 0. Before, the read mark was dropped with
        the substitution's scope, the older rule took the line, and the key
        was named."""
        self._key_in_the_session(tmp_path, monkeypatch)

        code, err, asked = self._left_alone(shape, capsys)

        assert (code, asked) == (0, 0), err

    def test_a_commit_after_a_command_read_inside_a_substitution_is_still_read(
            self, tmp_path, monkeypatch, capsys):
        """The git command inside the substitution is read, and the commit
        after it is read as well: the key staged in the checkout is
        named."""
        self._key_in_the_session(tmp_path, monkeypatch)

        code, err = self._run("x=$(git log --grep 'git commit' -1); git commit -m x", capsys)

        assert code == 2, err
        assert self._key in err, err

    # ---- what a commit that stages every change scans

    def test_a_commit_that_stages_every_change_also_scans_what_is_staged(
            self, tmp_path, monkeypatch, capsys):
        """`git commit -a -m x` with a key staged and unchanged in the work
        tree, beside a tracked file changed and not staged. git adds only
        the changed file to the index; the key is committed from the index
        as it was staged. It is scanned there, and it blocks the commit."""
        self._isolated(tmp_path, monkeypatch)
        repo = TestWhatTheCommandShows._repo_with_a_committed_file(
            tmp_path / "repo", work_tree=_UNSCANNED_KEY, staged=_UNSCANNED_KEY)
        (repo / "other.py").write_text("o = 2\n", encoding="utf-8")
        unstaged = subprocess.run(["git", "diff", "--name-only"], cwd=repo, check=True,
                                  capture_output=True, text=True, timeout=30).stdout.split()
        monkeypatch.chdir(repo)

        code, err = self._run("git commit -a -m x", capsys)

        assert unstaged == ["other.py"], unstaged
        assert code == 2, err
        assert self._key in err, err

    # ---- every cd taken, an echo's directory, and the tilde

    def test_every_cd_is_read_as_taken(self):
        """The reader's own answer: `cd <dir> || cd <other>; git commit` is
        asked of both directories, the first one the shell may not reach."""
        import git_commit_check

        assert git_commit_check._commits_in("cd /missing || cd /x; git commit -m x") == [
            (["-C", "/missing", "-C", "/x"], {})]

    def test_a_cd_into_a_directory_that_is_not_there_blocks_and_names_it(
            self, tmp_path, monkeypatch, capsys):
        """A key is staged in the checkout. The first directory is not
        there: git refuses it, and the commit is blocked as an incomplete
        check that names the directory, although the shell would have gone
        on to the second."""
        self._key_in_the_session(tmp_path, monkeypatch)

        code, err = self._run("cd /missing || cd /x; git commit -m x", capsys)

        assert code == 2, err
        assert "COMMIT CHECK INCOMPLETE" in err and "'/missing'" in err, err
        assert self._key not in err, err

    def test_an_echo_runs_where_the_command_taking_its_output_runs(self):
        """The reader's own answers. An echo behind a wrapper whose option
        names a directory only prints there; piped into a shell, its words
        run where that shell runs: in the directory of the line's `cd`, not
        in the wrapper's. Before, the wrapper's directory placed the commit,
        and an echo that printed in that directory was read as a commit
        there."""
        import git_commit_check

        assert git_commit_check._commits_in("env -C /x echo git commit") == []
        assert git_commit_check._commits_in('env -C /x echo "git commit -m y" | sh') == [([], {})]
        assert git_commit_check._commits_in('cd /o; env -C /x echo "git commit -m y" | sh') == [
            (["-C", "/o"], {})]

    def test_an_echo_behind_a_wrapper_with_a_directory_prints_only(
            self, tmp_path, monkeypatch, capsys):
        """A key is staged in another repository. `env -C <dir> echo git
        commit` prints in that repository and commits nothing: git is asked
        for nothing and the hook exits 0. Before, the echo was read as a
        commit in that repository and the key was named."""
        here, key, clean = self._nothing_elsewhere(tmp_path, monkeypatch)

        code, err, asked = self._left_alone("env -C ../key echo git commit", capsys)

        assert (code, asked) == (0, 0), err

    def test_an_echo_piped_to_a_shell_is_read_where_the_shell_runs(
            self, tmp_path, monkeypatch, capsys):
        """A key is staged in the checkout. The echo behind the wrapper
        prints in another directory; the shell it is piped into runs in the
        checkout, and commits the key there. It is named. Before, the commit
        was asked of the wrapper's directory only and the hook exited 0."""
        self._key_in_the_session(tmp_path, monkeypatch)
        TestWhatTheCommandShows._repo_with_a_staged_file(tmp_path / "clean", key=False)

        code, err = self._run('env -C ../clean echo "git commit -m y" | sh', capsys)

        assert code == 2, err
        assert self._key in err, err

    def test_a_bare_tilde_is_expanded_and_a_quoted_one_stays(self, tmp_path):
        """The reader's own answers: a tilde at the start of an unquoted
        word is the home directory; in quotes it is a character."""
        import git_commit_check

        home = tmp_path / "home"
        home.mkdir()
        with patch.dict(os.environ, {"HOME": str(home)}):
            assert git_commit_check._commits_in("cd ~/x && git commit -m x") == [
                (["-C", str(home / "x")], {})]
            assert git_commit_check._commits_in('cd "~" && git commit -m x') == [(["-C", "~"], {})]

    # ---- a here-document a shell reads as commands

    @pytest.mark.parametrize("opener", [
        "bash <<'EOF'", "sh -s <<EOF", "sh <<EOF", "bash -x <<EOF", "zsh <<'EOF'",
        "sudo -u user bash <<'EOF'", "timeout 5 bash <<'EOF'", "env FOO=1 bash <<'EOF'",
        "source /dev/stdin <<EOF", "cat <<EOF | sh", "cat <<EOF | grep x | bash",
        "bash < <(cat <<EOF)", "bash <<-EOF",
    ], ids=["bash", "sh-s", "sh", "bash-x", "zsh", "sudo-bash", "timeout-bash", "env-bash",
            "source-stdin", "cat-into-sh", "cat-through-grep", "process-substitution", "tabs"])
    def test_a_here_document_a_shell_reads_is_read_as_commands(
            self, tmp_path, monkeypatch, capsys, opener):
        """A key is staged in the checkout. The here-document's body holds
        `git commit -m x`, and a shell reads it, behind a wrapper, through a
        pipe, or through a process substitution. The commit is read in the
        checkout and the key is named. Before, the body was skipped as text
        for a command: the hook exited 0, while bash committed the key."""
        self._key_in_the_session(tmp_path, monkeypatch)
        body = "\n\tgit commit -m x\n\tEOF" if opener.endswith("<<-EOF") else "\ngit commit -m x\nEOF"

        code, err = self._run(opener + body, capsys)

        assert code == 2, err
        assert self._key in err, err

    @pytest.mark.parametrize("shape", [
        "v=${x<<EOF}\ngit commit -m msg\nEOF",
        "cat <<EOF > s.sh\ngit commit -m x\nEOF\nbash s.sh",
        "bash <<'EOF'\ncat <<X\nfoo\nX\ngit commit -m x\nEOF",
        "bash <<'EOF'\necho git commit -m y | sh\nEOF",
        "cat <<EOF | sh\ngit commit -m x\nEOF\ngit commit -m y",
        "bash <<'EOF'\ngit commit -m x",
        "sort <<EOF > s.sh\ngit commit -m x\nEOF\nbash s.sh",
    ], ids=["shift-inside-parameter", "through-a-file", "nested-document", "echo-piped-inside",
            "two-commits", "never-ends", "written-by-another-command"])
    def test_the_body_of_a_here_document_is_read_as_the_shell_reads_it(
            self, tmp_path, monkeypatch, capsys, shape):
        """A key is staged in the checkout. A `<<` inside `${ }` is no
        here-document, so the commit on the next line is a command of the
        line. A body written into a file is read as that file's text, when a
        shell runs the file, whatever command wrote it there. Inside a body,
        another here-document is data for its command, and an echo piped
        into a shell is read. The key is named for each."""
        self._key_in_the_session(tmp_path, monkeypatch)

        code, err = self._run(shape, capsys)

        assert code == 2, err
        assert self._key in err, err

    @pytest.mark.parametrize("opener", ["cd {key}; bash <<'EOF'", "env -C {key} bash <<'EOF'"],
                             ids=["cd", "wrapper-directory"])
    def test_a_body_is_read_where_the_command_that_reads_it_runs(
            self, tmp_path, monkeypatch, capsys, opener):
        """The key is staged in another repository, the one the line's `cd`
        or the wrapper's option names for the shell that reads the body.
        The commit in the body is asked there and the key is named."""
        here, key, clean = self._nothing_elsewhere(tmp_path, monkeypatch)

        code, err = self._run(opener.format(key=key) + "\ngit commit -m x\nEOF", capsys)

        assert code == 2, err
        assert self._key in err, err

    def test_a_cd_inside_a_body_ends_with_the_body(self, tmp_path, monkeypatch, capsys):
        """A key is staged in another repository and in the checkout. The
        body's `cd` places the commit inside the body, and nothing after it:
        the commit after the body is asked of the checkout. Each commit is
        asked of its own repository."""
        import git_commit_check

        self._key_in_the_session(tmp_path, monkeypatch)
        TestWhatTheCommandShows._repo_with_a_staged_file(tmp_path / "other")
        command = "bash <<'EOF'\ncd ../other\ngit commit -m x\nEOF\ngit commit -m y"

        with patch("git_commit_check._ask", wraps=git_commit_check._ask) as asked:
            code, err = self._run(command, capsys)

        leads = [call.args[1][0] for call in asked.call_args_list]
        assert code == 2, err
        assert ["-C", "../other"] in leads and [] in leads, leads

    def test_a_name_the_shell_that_reads_a_body_would_not_see_is_empty(
            self, tmp_path, monkeypatch, capsys):
        """A key is staged in the checkout. A variable assigned on the line
        without `export` is empty for the shell that reads the body:
        `cd "$REPO"` keeps the directory, and the commit in the body is
        asked of the checkout. The key is named."""
        self._key_in_the_session(tmp_path, monkeypatch)
        clean = TestWhatTheCommandShows._repo_with_a_staged_file(tmp_path / "clean", key=False)
        monkeypatch.delenv("REPO", raising=False)

        code, err = self._run(f'REPO={clean}; bash <<\'EOF\'\ncd "$REPO"\ngit commit -m x\nEOF',
                              capsys)

        assert code == 2, err
        assert self._key in err, err

    def test_a_name_exported_on_the_line_is_the_shell_that_reads_a_bodys(
            self, tmp_path, monkeypatch, capsys):
        """The same with `export`: the shell changes into the directory the
        variable names, and commits there, where nothing is staged. The key
        in the checkout is not named."""
        self._key_in_the_session(tmp_path, monkeypatch)
        clean = TestWhatTheCommandShows._repo_with_a_staged_file(tmp_path / "clean", key=False)
        monkeypatch.delenv("REPO", raising=False)

        code, err = self._run(f'export REPO={clean}; bash <<\'EOF\'\ncd "$REPO"\ngit commit -m x\nEOF',
                              capsys)

        assert code == 0, err
        assert self._key not in err, err

    def test_an_assignment_before_the_shell_that_reads_a_body_is_its_environment(
            self, tmp_path, monkeypatch, capsys):
        """`GIT_DIR=<other>/.git bash <<EOF`: the assignment stands before
        the shell, so it is in its environment, and the commit in the body
        is asked of the other repository. The key staged there is named."""
        here, key, clean = self._nothing_elsewhere(tmp_path, monkeypatch)

        code, err = self._run("GIT_DIR=../key/.git bash <<'EOF'\ngit commit -m x\nEOF", capsys)

        assert code == 2, err
        assert self._key in err, err

    @pytest.mark.parametrize("shape", [
        "cat <<EOF\ngit commit -m x\nEOF", "python3 <<EOF\ngit commit -m x\nEOF",
        "cat <<EOF | grep -c git\ngit commit -m x\nEOF", "eval <<EOF\ngit commit -m x\nEOF",
        "printf 'cat\\n' > s.sh\nbash s.sh <<EOF\ngit commit -m x\nEOF",
        "bash -c cat <<EOF\ngit commit -m x\nEOF",
        "bash -c <<EOF\ngit commit -m x\nEOF",
        "cat <<EOF\nIt's done\nEOF",
        "cat <<EOF > notes.txt\ngit commit -m x\nEOF\nls notes.txt",
    ], ids=["cat", "python", "cat-into-grep", "eval", "bash-with-a-script", "bash-c",
            "bash-c-with-no-string", "apostrophe", "written-and-not-run"])
    def test_a_body_no_shell_reads_is_not_read(self, tmp_path, monkeypatch, capsys, shape):
        """A key is staged in the checkout. The body is data for `cat`,
        `python3` or `grep`; `eval` takes its arguments and reads none of its
        input, so its body is data too; a shell with a script or a string
        runs that and reads none, and `-c` without a string runs nothing;
        a body written to a file no shell runs stays a file. Nothing commits:
        git is asked for nothing and the hook exits 0."""
        self._key_in_the_session(tmp_path, monkeypatch)

        code, err, asked = self._left_alone(shape, capsys)

        assert (code, asked) == (0, 0), err

    @pytest.mark.parametrize("body", [
        "git log --grep 'git commit' -1", "echo git commit -m x", "git status",
    ], ids=["git-log", "echo", "status"])
    def test_what_a_shell_reads_in_a_body_stays_read(self, tmp_path, monkeypatch, capsys, body):
        """A key is staged in the checkout. A shell reads the body, and the
        only `git commit` in it is an argument of a git command, or the
        output of an echo: both commit nothing. They are read as what they
        are, git is asked for nothing and the hook exits 0. What the body's
        scope read stays read when it closes, or the older rule would take
        the line."""
        self._key_in_the_session(tmp_path, monkeypatch)

        code, err, asked = self._left_alone(f"bash <<'EOF'\n{body}\nEOF", capsys)

        assert (code, asked) == (0, 0), err

    def test_a_commit_after_a_body_is_read_in_the_directory_of_the_line(
            self, tmp_path, monkeypatch, capsys):
        """A key is staged in the checkout. The body's `cd` names a
        directory that is not there and ends with the body; the commit after
        the body is asked of the checkout and the key is named."""
        self._key_in_the_session(tmp_path, monkeypatch)

        code, err = self._run("bash <<'EOF'\ncd /elsewhere\nEOF\ngit commit -m x", capsys)

        assert code == 2, err
        assert self._key in err, err

    # ---- a file an echo wrote

    @pytest.mark.parametrize("shape", [
        "echo 'git commit' > notes.txt; grep -c git notes.txt", "echo 'git commit' > s.sh; cat s.sh",
        "echo 'git commit' > s.sh; python3 s.sh", "echo 'git commit' > s.sh; ./s.sh",
        "echo git commit > notes.txt; ls", "echo git commit > notes.txt && ls",
        "echo 'git commit' > s.sh; cat s.sh; bash other.sh",
    ], ids=["grep", "cat", "python", "run", "then-ls", "and-ls", "named-then-another-script"])
    def test_a_file_an_echo_wrote_is_left_alone_unless_a_shell_gets_it(
            self, tmp_path, monkeypatch, capsys, shape):
        """A key is staged in the checkout. A command after the echo names
        the file it wrote and is no shell: nothing of the file runs, git is
        asked for nothing and the hook exits 0. A script run as a file, or
        by another program, is not seen. A file a command only named is not
        left waiting for a shell that then runs another script. Before, each
        was read as commands and the key was named."""
        self._key_in_the_session(tmp_path, monkeypatch)

        code, err, asked = self._left_alone(shape, capsys)

        assert (code, asked) == (0, 0), err

    @pytest.mark.parametrize("shape", [
        "echo 'git commit' > s.sh; cat s.sh | sh", "echo 'git commit' > s.sh; sh < s.sh",
        "echo 'git commit' > s.sh; source s.sh", "echo 'git commit' > s.sh; zsh s.sh",
        "echo 'git commit' > s.sh; exec bash s.sh", "echo 'git commit' > s.sh; cat s.sh | grep x | sh",
        "echo 'git commit' > s.sh; . s.sh",
    ], ids=["cat-into-sh", "sh-reads-it", "source", "zsh", "exec-bash", "through-grep", "dot"])
    def test_a_file_an_echo_wrote_is_read_when_a_shell_gets_it(
            self, tmp_path, monkeypatch, capsys, shape):
        """A key is staged in the checkout. A shell runs the file the echo
        wrote: as its input through a pipe or a redirection, or by name.
        The commit it spells is read, and the key is named."""
        self._key_in_the_session(tmp_path, monkeypatch)

        code, err = self._run(shape, capsys)

        assert code == 2, err
        assert self._key in err, err

    def test_a_file_an_echo_wrote_is_read_where_the_shell_gets_it(self):
        """The reader's own answers: the shell that runs the file is where
        the commit is read, the directory of the line's `cd` included; a
        command that only names the file leaves it alone."""
        import git_commit_check

        assert git_commit_check._commits_in("echo git commit > s.sh; cat s.sh") == []
        assert git_commit_check._commits_in("echo git commit > s.sh; grep x s.sh | wc -l") == []
        assert git_commit_check._commits_in("echo git commit > s.sh; cat s.sh | grep x | sh") == [
            ([], {})]
        assert git_commit_check._commits_in("cd /o; echo git commit > s.sh; sh < s.sh") == [
            (["-C", "/o"], {})]

    # ---- a string a child shell expands, and a backquote after an option's value

    def test_a_string_a_child_shell_expands_is_read_from_the_command_assignment(self):
        """The reader's own answers. The string stands in single quotes, so
        the shell that reads it expands the variable, from the assignment
        written before its command, or one the line exported. An assignment
        the line made without exporting it is not seen by that shell: the
        variable is empty, and nothing is read."""
        import git_commit_check

        held = "git -C /o commit -m x"
        assert git_commit_check._commits_in("CMD='git commit -m x' sh -c '$CMD'") == [
            ([], {"CMD": "git commit -m x"})]
        assert git_commit_check._commits_in(f"CMD='{held}' sh -c '$CMD'") == [
            (["-C", "/o"], {"CMD": held})]
        assert git_commit_check._commits_in(f"export CMD='{held}'; sh -c '$CMD'") == [
            (["-C", "/o"], {"CMD": held})]
        assert git_commit_check._commits_in(f"CMD='{held}'; sh -c '$CMD'") == []

    @pytest.mark.parametrize("shape, asked", [
        ("CMD='git -C ../key commit -m x' sh -c '$CMD'", ["-C", "../key"]),
        ("export CMD='git -C ../key commit -m x'; sh -c '$CMD'", ["-C", "../key"]),
    ], ids=["assignment-before-the-command", "exported"])
    def test_a_string_a_child_shell_expands_is_asked_of_the_repository_its_value_names(
            self, tmp_path, monkeypatch, capsys, shape, asked):
        """The hook's own checkout has nothing staged; a key is staged in
        another repository. The shell that reads the single-quoted string
        expands the variable and commits there. The commit is asked of that
        repository, and the key blocks it."""
        here, key, clean = self._nothing_elsewhere(tmp_path, monkeypatch)
        monkeypatch.delenv("CMD", raising=False)

        import git_commit_check
        with patch("git_commit_check._ask", wraps=git_commit_check._ask) as calls:
            code, err = self._run(shape, capsys)

        assert code == 2, err
        assert self._key in err, err
        assert asked in [call.args[1][0] for call in calls.call_args_list], err

    @pytest.mark.parametrize("shape", [
        "CMD='git -C ../key commit -m x'; sh -c '$CMD'",
        "CMD='git -C ../key commit -m x' sh -c '$NOPE'",
    ], ids=["not-exported", "variable-set-nowhere"])
    def test_a_string_a_child_shell_cannot_expand_commits_nothing(
            self, tmp_path, monkeypatch, capsys, shape):
        """The key is staged in the checkout and in another repository. The
        variable was assigned on the line without `export`, or is set
        nowhere: the shell that reads the string sees nothing in it, and
        nothing runs. git is asked for nothing and the hook exits 0."""
        self._key_in_the_session(tmp_path, monkeypatch)
        TestWhatTheCommandShows._repo_with_a_staged_file(tmp_path / "key")
        for name in ("CMD", "NOPE"):
            monkeypatch.delenv(name, raising=False)

        code, err, calls = self._left_alone(shape, capsys)

        assert (code, calls) == (0, 0), err

    def test_a_backquote_after_an_options_value_is_the_subcommand_or_part_of_the_value(self):
        """The reader's own answers. A backquote leaves no mark on the word
        before it. After the option value of a git command it stands where
        the subcommand stands when none follows it: a literal `echo` there is
        the words it prints, and any other substitution is left unread. When
        a subcommand follows it, its output is part of that option's value,
        which the command then does not show."""
        import git_commit_check

        assert git_commit_check._commits_in("git -C /o `echo commit` -m x") == [(["-C", "/o"], {})]
        assert git_commit_check._commits_in("git -C /o `echo commit`") == [(["-C", "/o"], {})]
        assert git_commit_check._commits_in("git -C /o `echo status`") == []
        for shape in ("git -C /o`pwd` commit -m x", "git -C /o `pwd` commit -m x",
                      "git -C /o`echo p` commit -m x", "git -C /o `echo p` commit -m x",
                      "git -C /o `cat sub.txt` -m x", "git -C /o `cat sub.txt`"):
            answer = git_commit_check._commits_in(shape, selection=True)
            assert len(answer) == 1 and answer[0][0] is None, (shape, answer)

    @pytest.mark.parametrize("shape, verdict", [
        ("git -C ../key `echo commit` -m x", "key"),
        ("git -C ../key `cat sub.txt` -m x", "subcommand"),
        ("git -C ../ke`echo y` commit -m x", "directory"),
    ], ids=["literal-echo", "substitution", "glued-to-the-value"])
    def test_a_backquote_after_an_options_value_is_read_or_blocks(
            self, tmp_path, monkeypatch, capsys, shape, verdict):
        """The hook's own checkout has nothing staged; a key is staged in
        another repository. A literal `echo` prints the subcommand after the
        option that names that repository: the commit is read there and the
        key blocks it. Any other substitution there may print it: the commit
        is left unplaced, the hook exits 2 as an incomplete check naming the
        subcommand, and git is launched not once. A backquote glued to the
        value, with the subcommand after it, leaves the directory unshown:
        the block names it. Before, the first two were read as nothing: the
        hook exited 0, while bash committed the key."""
        here, key, clean = self._nothing_elsewhere(tmp_path, monkeypatch)
        (here / "sub.txt").write_text("commit\n", encoding="utf-8")

        if verdict == "key":
            code, err = self._run(shape, capsys)
            assert code == 2, err
            assert self._key in err, err
            return
        code, err, calls = self._left_alone(shape, capsys)

        assert code == 2, err
        assert self._unreadable in err and self._key not in err, err
        assert calls == 0, err
        named = ("the subcommand of this `git` is computed when the command runs"
                 if verdict == "subcommand"
                 else "stands for a directory the command does not show")
        assert named in err, err
