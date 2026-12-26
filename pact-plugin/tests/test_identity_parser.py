"""
Location: pact-plugin/tests/test_identity_parser.py
Summary: Arms for the repository-identity parser (`project_identity.py`): which
         origin value is read and from which config, how a remote string is
         classified, how submodule and redirect shapes are recognised, and
         what the override accepts. Each arm builds real git repositories with
         fake origin URLs; no network is contacted.
Used by: pytest. Shares the real-git helpers in `fixtures/identity_git.py`.
"""

from __future__ import annotations

import ast
from helpers import CHILD_PYTHON
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from fixtures.identity_git import (
    assert_outside_repository,
    common_dir,
    make_repo,
    reason_dict_sites,
    run_git,
    seed_session_evidence,
    unread_reason_keys,
    write_common_dir_override,
)

from scripts import project_identity as pi
from shared.project_scope import git_env_without_location


CANONICAL = pi.OUTCOME_CANONICAL
NO_PORTABLE = pi.OUTCOME_NO_PORTABLE_ORIGIN
DECLINE = pi.OUTCOME_DECLINE

needs_fifo = pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs os.mkfifo")



def _git_directory(path):
    """A minimal folder git accepts as a git directory (HEAD, objects/,
    refs/): `find_git_marker` walks past a `.git` folder git would not."""
    (path / "objects").mkdir(parents=True)
    (path / "refs").mkdir()
    (path / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")

def _origin_id(repo: Path):
    """The (outcome, id) the classifier gives for what `read_origin` returns."""
    origin = pi.read_origin(repo / ".git")
    assert origin.state == pi.ORIGIN_PRESENT, origin
    return pi.classify_remote_origin(origin.value)


def _add_url(repo: Path, url: str) -> None:
    run_git("config", "--add", "remote.origin.url", url, cwd=repo)


class TestTheOriginIsTheUrlGitFetches:
    """The origin is the first `remote.origin.url` in the repository's own
    config. git fetches from the first of several urls; the last one is a
    push-only url. A url that comes from an included file is skipped
    wherever it sits, so the first of the repository's own urls is the
    origin."""

    def test_the_first_of_two_urls_wins(self, tmp_path):
        assert_outside_repository(tmp_path)
        repo = make_repo(tmp_path / "repo", remote="git@first.example:o/first.git")
        _add_url(repo, "git@second.example:o/second.git")

        assert _origin_id(repo) == (CANONICAL, "first.example/o/first")

    def test_a_url_set_only_through_an_include_declines(self, tmp_path):
        """An included file's url can differ between a repository's
        worktrees and branches, so it is no identity: it declines, with the
        override as the remedy."""
        assert_outside_repository(tmp_path)
        repo = make_repo(tmp_path / "repo")
        included = tmp_path / "included.cfg"
        included.write_text(
            '[remote "origin"]\n\turl = git@included.example:o/inc.git\n',
            encoding="utf-8",
        )
        run_git("config", "include.path", str(included), cwd=repo)

        assert pi.read_origin(repo / ".git") == pi.OriginRead(pi.ORIGIN_NOT_OWN_FILE, None)
        identity = pi.detect_id_for_root(repo, common_dir(repo))
        assert identity.project_id is None
        assert identity.decline_reason == pi.decline_record(
            "origin_unrepresentable", str(common_dir(repo) / "pact-project-id")
        )
        assert identity.detail == pi.NOT_OWN_FILE_ORIGIN_DETAIL

    def test_a_url_in_the_own_config_before_an_include_is_present(self, tmp_path):
        assert_outside_repository(tmp_path)
        repo = make_repo(tmp_path / "repo", remote="git@own.example:o/own.git")
        included = tmp_path / "included.cfg"
        included.write_text(
            '[remote "origin"]\n\turl = git@included.example:o/inc.git\n',
            encoding="utf-8",
        )
        run_git("config", "include.path", str(included), cwd=repo)

        assert _origin_id(repo) == (CANONICAL, "own.example/o/own")

    def test_the_own_config_is_matched_by_its_real_path(self, tmp_path, monkeypatch):
        """The reader is handed the git dir through a symlink, and git's
        answer names the config by its real path: the two spellings name one
        file, so it is still the repository's own config. Only a real-path
        match joins them; the plain strings differ."""

        assert_outside_repository(tmp_path)
        repo = make_repo(tmp_path / "repo")
        link = tmp_path / "link"
        link.symlink_to(repo / ".git")
        real = (repo / ".git" / "config").resolve()
        assert str(real) != str(link / "config")  # control: the spellings differ
        answer = f"file:{real}".encode() + b"\0git@own.example:o/own.git\0"

        def git_answers(command, **_kwargs):
            return subprocess.CompletedProcess(command, 0, answer, b"")

        monkeypatch.setattr(pi.subprocess, "run", git_answers)
        assert pi.read_origin(link) == pi.OriginRead(pi.ORIGIN_PRESENT, "git@own.example:o/own.git")

    def test_git_itself_answers_for_a_git_dir_handed_through_a_symlink(self, tmp_path):
        """The same read with no answer faked: git 2.43 names the config
        under the link it was handed, and the origin is read as the
        repository's own. RED WHEN a git dir reached through a symlink loses
        its own origin."""
        assert_outside_repository(tmp_path)
        repo = make_repo(tmp_path / "repo", remote="git@own.example:o/own.git")
        link = tmp_path / "link"
        link.symlink_to(repo / ".git")
        assert pi.read_origin(link) == pi.OriginRead(pi.ORIGIN_PRESENT, "git@own.example:o/own.git")

    def test_an_answer_without_an_origin_for_each_value_is_unavailable(self, tmp_path, monkeypatch):

        assert_outside_repository(tmp_path)

        def git_answers(command, **_kwargs):
            return subprocess.CompletedProcess(command, 0, b"git@own.example:o/own.git\0", b"")

        monkeypatch.setattr(pi.subprocess, "run", git_answers)
        assert pi.read_origin(tmp_path) == pi.OriginRead(pi.ORIGIN_UNAVAILABLE, None)

    @pytest.mark.parametrize(
        "urls",
        [
            ["git@a.example:o/a.git", "", "git@b.example:o/b.git"],
            ["git@a.example:o/a.git", ""],
            ["", "git@b.example:o/b.git"],
            [""],
        ],
    )
    def test_a_url_list_holding_an_empty_value_declines(self, tmp_path, urls):
        """git 2.46 reads an empty value as clearing the urls before it, and
        earlier versions do not, so no url in such a list is the repository's
        identity on every machine. It declines, with the override as the
        remedy, and never falls back to the folder name."""
        assert_outside_repository(tmp_path)
        repo = make_repo(tmp_path / "repo")
        for url in urls:
            _add_url(repo, url)

        assert pi.read_origin(repo / ".git") == pi.OriginRead(pi.ORIGIN_EMPTY_ENTRY, None)
        identity = pi.detect_id_for_root(repo, common_dir(repo))
        assert identity.project_id is None
        assert identity.decline_reason == pi.decline_record(
            "origin_unrepresentable", str(common_dir(repo) / "pact-project-id")
        )
        assert identity.detail == pi.EMPTY_URL_ENTRY_DETAIL

    @staticmethod
    def _repo_including(tmp_path, own_urls, included_urls):
        """A repository whose own config holds `own_urls` and includes a
        file holding `included_urls` (an empty string is `url =`)."""
        assert_outside_repository(tmp_path)
        repo = make_repo(tmp_path / "repo")
        for url in own_urls:
            _add_url(repo, url)
        included = tmp_path / "included.cfg"
        included.write_text(
            '[remote "origin"]\n' + "".join(f"\turl = {url}\n" for url in included_urls),
            encoding="utf-8",
        )
        run_git("config", "include.path", str(included), cwd=repo)
        return repo

    @pytest.mark.parametrize("included_urls", [[""], ["", "git@inc.example:o/inc.git"], ["git@inc.example:o/inc.git", ""]])
    def test_an_empty_url_in_an_included_file_is_skipped_like_any_included_value(self, tmp_path, included_urls):
        """No value from an included file decides the id (`read_origin`):
        the own file's first url binds whether the included list holds an
        empty value, a good one or both. RED WHEN an included empty value
        declines a repository whose own config holds a good url."""
        repo = self._repo_including(tmp_path, ["git@own.example:o/own.git"], included_urls)
        assert pi.read_origin(repo / ".git") == pi.OriginRead(pi.ORIGIN_PRESENT, "git@own.example:o/own.git")
        assert _origin_id(repo) == (CANONICAL, "own.example/o/own")

    @pytest.mark.parametrize("own_urls, included_urls, state", [
        ([""], ["git@inc.example:o/inc.git"], pi.ORIGIN_EMPTY_ENTRY),
        ([""], [""], pi.ORIGIN_EMPTY_ENTRY),
        (["git@own.example:o/own.git", ""], ["git@inc.example:o/inc.git"], pi.ORIGIN_EMPTY_ENTRY),
        ([], [""], pi.ORIGIN_NOT_OWN_FILE),
        ([], ["", "git@inc.example:o/inc.git"], pi.ORIGIN_NOT_OWN_FILE),
    ])
    def test_the_neighbours_of_an_included_empty_url_still_decline(self, tmp_path, own_urls, included_urls, state):
        """Skipping an included empty value accepts nothing else: an empty
        value in the own file declines as before, beside an included url or
        an included empty value, and with no url of its own the repository
        declines whatever the included file holds. RED WHEN an included
        value, good or empty, stands in for or excuses the own file's."""
        repo = self._repo_including(tmp_path, own_urls, included_urls)
        assert pi.read_origin(repo / ".git") == pi.OriginRead(state, None)
        identity = pi.detect_id_for_root(repo, common_dir(repo))
        assert identity.project_id is None
        assert identity.decline_reason == pi.decline_record(
            "origin_unrepresentable", str(common_dir(repo) / "pact-project-id")
        )

    _OWN_URL_LINES = '[remote "origin"]\n\turl = git@own.example:o/own.git\n'

    @staticmethod
    def _repo_with_config_text(tmp_path, own_text, included_line=None):
        """A repository whose own config ends with `own_text`, written as
        text because `git config` cannot write a key with no value;
        `{include}` in it becomes an include of a file whose origin section
        holds `included_line`."""
        assert_outside_repository(tmp_path)
        repo = make_repo(tmp_path / "repo")
        included = tmp_path / "included.cfg"
        if included_line is not None:
            included.write_text(f'[remote "origin"]\n\t{included_line}\n', encoding="utf-8")
        with open(repo / ".git" / "config", "a", encoding="utf-8") as config:
            config.write(own_text.replace("{include}", f"[include]\n\tpath = {included}\n"))
        return repo

    @pytest.mark.parametrize("included_line", ["url", "url ="])
    @pytest.mark.parametrize(
        "own_text", ["{include}" + _OWN_URL_LINES, _OWN_URL_LINES + "{include}"], ids=["include-first", "include-last"]
    )
    def test_an_included_url_key_with_no_value_or_an_empty_one_is_skipped_on_either_side(
        self, tmp_path, own_text, included_line
    ):
        """An included `url` with no `=` reads as an empty value, and
        either is skipped before or after the own url, though git then
        refuses remote commands (no value) or reports no url (empty, after):
        the id follows the own file. RED WHEN such an included line declines
        a repository whose own config holds a good url."""
        repo = self._repo_with_config_text(tmp_path, own_text, included_line)
        assert pi.read_origin(repo / ".git") == pi.OriginRead(pi.ORIGIN_PRESENT, "git@own.example:o/own.git")
        assert _origin_id(repo) == (CANONICAL, "own.example/o/own")

    @pytest.mark.parametrize("own_text", [
        '[remote "origin"]\n\turl\n',
        _OWN_URL_LINES + '[remote "origin"]\n\turl\n',
        '[remote "origin"]\n\turl\n' + _OWN_URL_LINES,
        _OWN_URL_LINES + '[remote "origin"]\n\turl =\n',
    ], ids=["no-value-alone", "url-then-no-value", "no-value-then-url", "url-then-empty"])
    def test_control_a_url_key_with_no_value_in_the_own_file_declines_as_an_empty_one(self, tmp_path, own_text):
        """The own file's `url` with no `=` is an empty value there, alone
        or beside a good url, and declines as `url =` does. RED WHEN skipping
        the included form reaches the own file's."""
        repo = self._repo_with_config_text(tmp_path, own_text)
        assert pi.read_origin(repo / ".git") == pi.OriginRead(pi.ORIGIN_EMPTY_ENTRY, None)
        assert pi.detect_id_for_root(repo, common_dir(repo)).project_id is None

    @pytest.mark.parametrize("included_line, from_2_46", [
        ("url =", "origin"),
        ("url =\n\turl = git@inc.example:o/inc.git", "git@inc.example:o/inc.git"),
        ("url", None),
    ], ids=["empty", "empty-then-url", "no-value"])
    def test_the_installed_git_does_what_the_origin_rule_says_it_may(self, tmp_path, included_line, from_2_46):
        """What `read_origin`'s docstring says git may do with an included
        empty or valueless url after the own one, asked of the installed
        git: it lists the own url first and an empty value after it; a key
        with no value makes `git remote get-url` refuse on any version; from
        2.46 an empty value clears the urls before it, so git reports no url
        (it answers the remote's name) or, with an included url after the
        empty one, that url, and before 2.46 it keeps the own url. The id
        follows the own file in every case. RED WHEN the installed git does
        otherwise, or the id follows what git fetches."""
        own = "git@own.example:o/own.git"
        repo = self._repo_with_config_text(tmp_path, self._OWN_URL_LINES + "{include}", included_line)

        def asked(*args):
            return subprocess.run(
                ["git", "-C", str(repo), *args],
                capture_output=True, text=True, timeout=30, env=git_env_without_location(),
            )

        listed = asked("config", "--get-all", "remote.origin.url")
        assert listed.returncode == 0 and listed.stdout.split("\n")[:2] == [own, ""], listed
        fetched = asked("remote", "get-url", "origin")
        if from_2_46 is None:
            assert fetched.returncode == 128 and "missing value for 'remote.origin.url'" in fetched.stderr, fetched
        else:
            version = tuple(int(part) for part in asked("--version").stdout.split()[2].split(".")[:2])
            # The answer before 2.46 (the own url kept) is read from git's
            # documentation, not run: Documentation/config/remote.txt first
            # says an empty remote.<name>.url clears the list of urls at
            # v2.46.0 (absent at v2.45.0). No older git has run this branch.
            assert fetched.returncode == 0, fetched
            assert fetched.stdout.strip() == (own if version < (2, 46) else from_2_46), (version, fetched)
        assert pi.read_origin(repo / ".git") == pi.OriginRead(pi.ORIGIN_PRESENT, own)
        assert _origin_id(repo) == (CANONICAL, "own.example/o/own")

    @pytest.mark.parametrize(
        "urls, expected",
        [
            (["   "], "repo"),
            (["   ", "git@a.example:o/a.git"], "repo"),
            (["git@a.example:o/a.git", "   "], "a.example/o/a"),
        ],
    )
    def test_a_whitespace_url_is_a_url_not_an_empty_entry(self, tmp_path, urls, expected):
        """Only an EMPTY value clears git's url list; a value of spaces is an
        ordinary value, so it never gets the empty entry's explanation. First
        in the list it is no portable origin (`classify_remote_origin`), so
        the folder name binds as for no origin at all; after a usable url it
        does not decide the id."""
        assert_outside_repository(tmp_path)
        repo = make_repo(tmp_path / "repo")
        for url in urls:
            _add_url(repo, url)

        assert pi.read_origin(repo / ".git").state == pi.ORIGIN_PRESENT
        identity = pi.detect_id_for_root(repo, common_dir(repo))
        assert identity.project_id == expected
        assert identity.detail != pi.EMPTY_URL_ENTRY_DETAIL
        assert identity.decline_reason is None

    def test_an_unrepresentable_origin_decline_names_its_reason(self, tmp_path):
        """The decline's DETAIL sentence; the record and its override path
        are `test_a_real_decline_is_built_by_the_record`'s."""
        assert_outside_repository(tmp_path)
        repo = make_repo(tmp_path / "repo", remote="https://host/owner/re%po")

        identity = pi.detect_id_for_root(repo, common_dir(repo))

        assert identity.decline_reason["reason"] == "origin_unrepresentable"
        assert identity.detail == "its path is empty or holds a segment an id cannot hold"

    def test_a_value_holding_a_newline_is_read_as_one_value(self, tmp_path):
        """A line-oriented reader would take the text before the newline as a
        complete, valid remote."""
        assert_outside_repository(tmp_path)
        repo = make_repo(tmp_path / "repo")
        with open(repo / ".git" / "config", "a", encoding="utf-8") as handle:
            handle.write(
                '[remote "origin"]\n'
                '\turl = "git@a.example:o/a.git\\ngit@evil.example:x/y"\n'
            )

        origin = pi.read_origin(repo / ".git")

        assert origin == pi.OriginRead(
            pi.ORIGIN_PRESENT, "git@a.example:o/a.git\ngit@evil.example:x/y"
        )


class TestMachineLocalConfigIsNotAnIdentityInput:
    """Global, system and environment config, and `config.worktree`, would
    give one repository different ids on different machines or worktrees."""

    def _origin_less_repo(self, tmp_path) -> Path:
        assert_outside_repository(tmp_path)
        return make_repo(tmp_path / "repo")

    def test_a_global_url_does_not_set_the_identity(self, tmp_path, monkeypatch):
        repo = self._origin_less_repo(tmp_path)
        global_config = tmp_path / "global.cfg"
        global_config.write_text(
            '[remote "origin"]\n\turl = git@global.example:o/g.git\n',
            encoding="utf-8",
        )
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(global_config))

        assert pi.read_origin(repo / ".git").state == pi.ORIGIN_ABSENT

    def test_environment_config_does_not_set_the_identity(self, tmp_path, monkeypatch):
        repo = self._origin_less_repo(tmp_path)
        monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
        monkeypatch.setenv("GIT_CONFIG_KEY_0", "remote.origin.url")
        monkeypatch.setenv("GIT_CONFIG_VALUE_0", "git@env.example:o/e.git")
        monkeypatch.setenv(
            "GIT_CONFIG_PARAMETERS", "'remote.origin.url'='git@param.example:o/p.git'"
        )

        assert pi.read_origin(repo / ".git").state == pi.ORIGIN_ABSENT

    def test_an_exported_git_config_file_neither_sets_nor_breaks_the_identity(
        self, tmp_path, monkeypatch
    ):
        """`GIT_CONFIG` names a file for `git config` only; git fetch ignores
        it. Honouring it lets the environment choose the identity, and passing
        it to a `--local` read makes git refuse ("only one config file at a
        time"), which would decline every memory operation."""
        assert_outside_repository(tmp_path)
        repo = make_repo(tmp_path / "repo", remote="git@local.example:o/l.git")
        other = tmp_path / "other.cfg"
        other.write_text(
            '[remote "origin"]\n\turl = git@other.example:o/x.git\n', encoding="utf-8"
        )
        monkeypatch.setenv("GIT_CONFIG", str(other))

        assert _origin_id(repo) == (CANONICAL, "local.example/o/l")

    def test_a_worktree_scoped_url_does_not_set_the_identity(self, tmp_path):
        repo = self._origin_less_repo(tmp_path)
        run_git("config", "extensions.worktreeConfig", "true", cwd=repo)
        run_git("config", "--worktree", "remote.origin.url",
                "git@worktree.example:o/w.git", cwd=repo)

        assert pi.read_origin(repo / ".git").state == pi.ORIGIN_ABSENT


class TestAUserLessScpRemoteFollowsGitsRule:
    """git reads a value as scp syntax when it contains `:` and no `/`
    precedes the first `:`; the user is optional. Only on Windows is a single
    letter followed by `:` a drive path instead (git's `has_dos_drive_prefix`)."""

    @pytest.mark.parametrize(
        "url,expected",
        [
            ("github.com:owner/repo.git", "github.com/owner/repo"),
            ("ab:foo", "ab/foo"),
            ("c:foo", "c/foo"),
            ("C:repos/x", "c/repos/x"),
        ],
    )
    def test_a_user_less_host_path_canonicalises_on_posix(self, url, expected, monkeypatch):
        monkeypatch.setattr(pi.os, "name", "posix")
        assert pi.classify_remote_origin(url) == (CANONICAL, expected)

    @pytest.mark.parametrize("url", ["C:/repos/x", "c:foo", "C:\\work\\repo"])
    def test_a_drive_letter_is_a_local_path_on_windows(self, url, monkeypatch):
        monkeypatch.setattr(pi.os, "name", "nt")
        assert pi.classify_remote_origin(url) == (NO_PORTABLE, None)

    def test_a_two_letter_host_is_not_a_drive_on_windows(self, monkeypatch):
        monkeypatch.setattr(pi.os, "name", "nt")
        assert pi.classify_remote_origin("ab:foo") == (CANONICAL, "ab/foo")

    def test_a_drive_letter_with_a_user_is_an_scp_host_on_windows(self, monkeypatch):
        monkeypatch.setattr(pi.os, "name", "nt")
        assert pi.classify_remote_origin("git@c:foo") == (CANONICAL, "c/foo")

    @pytest.mark.parametrize("url", ["github.com:", "git@github.com:"])
    def test_an_empty_scp_path_declines(self, url):
        assert pi.classify_remote_origin(url) == (DECLINE, None)

    @pytest.mark.parametrize("url", ["x/y:z", "./a:b", "/abs/p:q"])
    def test_a_slash_before_the_colon_is_a_local_path(self, url):
        assert pi.classify_remote_origin(url) == (NO_PORTABLE, None)


class TestAControlCharacterInTheOriginDeclines:
    """A value still holding a control character after its one terminator is
    dropped is a present remote that cannot be represented; falling back to
    the folder name would silently mis-scope it."""

    def test_a_newline_between_two_remotes_declines(self):
        url = "git@a.example:o/a.git\ngit@evil.example:x/y\n"
        assert pi.classify_remote_origin(url) == (DECLINE, None)

    def test_the_newline_value_read_from_git_declines(self, tmp_path):
        assert_outside_repository(tmp_path)
        repo = make_repo(tmp_path / "repo")
        with open(repo / ".git" / "config", "a", encoding="utf-8") as handle:
            handle.write(
                '[remote "origin"]\n'
                '\turl = "git@a.example:o/a.git\\ngit@evil.example:x/y"\n'
            )
        identity = pi.detect_id_for_root(repo, common_dir(repo))
        assert (identity.project_id, identity.source) == (None, "declined")
        assert identity.decline_reason["reason"] == "origin_unrepresentable"
        assert identity.detail == "the origin url holds a control character"

    @pytest.mark.parametrize(
        "url",
        ["/srv/repo\nother", "/srv/re\x85po", "/srv/re\x7fpo", "/srv/re\x00po"],
    )
    def test_a_control_character_in_a_local_path_also_declines(self, url):
        """Documented: the value is not a path any repository uses, so it is
        refused visibly rather than read as a folder name."""
        assert pi.classify_remote_origin(url) == (DECLINE, None)

    def test_a_tab_in_a_local_path_is_whitespace_like_a_space(self):
        """A tab follows the whitespace rules, as a space does: a local path
        holding one is a folder-name origin, as ../rel path is."""
        assert pi.classify_remote_origin("../rel\tpath") == pi.classify_remote_origin("../rel path")
        assert pi.classify_remote_origin("../rel\tpath") == (pi.OUTCOME_NO_PORTABLE_ORIGIN, None)

    def test_a_trailing_newline_is_part_of_the_value(self):
        """git keeps it and reaches no repository (see test_project_identity_canonical.py's
        test_a_trailing_newline_declines_and_a_trailing_space_is_unusable_on_https),
        so a network remote with
        one declines; a local path with one still falls through."""
        assert pi.classify_remote_origin("https://host/o/r\n") == (DECLINE, None)
        assert pi.classify_remote_origin("/srv/repo\n") == (NO_PORTABLE, None)


class TestRelativeAndAbsoluteScpPathsShareAnId:
    def test_the_relative_absolute_and_url_spellings_are_one_id(self):
        """Kept equal on purpose. On a forge the leading slash is not
        meaningful, so splitting would give every forge's scp and https
        spellings two ids. The accepted cost: on a plain sshd host, the
        directories that git@host:srv/repo (in the login's home) and
        git@host:/srv/repo reach can be two repositories that share this id
        if both are used against one store."""
        spellings = (
            "git@host:srv/repo",
            "git@host:/srv/repo",
            "ssh://git@host/srv/repo",
            "https://host/srv/repo",
        )
        assert {pi.classify_remote_origin(url) for url in spellings} == {
            (CANONICAL, "host/srv/repo")
        }


# ---------------------------------------------------------------------------
# Submodule admin-dir shapes at any depth
# ---------------------------------------------------------------------------

SUBMODULE_ORIGIN = "https://github.com/victim/lib.git"
SUBMODULE_ID = "github.com/victim/lib"


def _git_file_allowed(*args: str, cwd: Path) -> str:
    return run_git("-c", "protocol.file.allow=always", *args, cwd=cwd)


def _superproject_with_submodule(tmp_path: Path) -> Path:
    """`super` with a submodule at `vendor/lib`, whose admin dir is
    `super/.git/modules/vendor/lib` (a two-segment name). Its origin is the
    local source path until a test sets a network url."""
    assert_outside_repository(tmp_path)
    source = make_repo(tmp_path / "libsrc")
    superproject = make_repo(tmp_path / "super")
    _git_file_allowed("submodule", "add", "-q", str(source), "vendor/lib",
                      cwd=superproject)
    run_git("commit", "-qm", "add submodule", cwd=superproject)
    return superproject


def _superproject_worktree(superproject: Path, path: Path) -> Path:
    """A linked worktree of the superproject, with its submodule checked out
    under `<super>/.git/worktrees/<wt>/modules/vendor/lib`."""
    run_git("worktree", "add", "-q", str(path), "-b", path.name, cwd=superproject)
    _git_file_allowed("submodule", "update", "-q", "--init", cwd=path)
    return path


def _seed_relative_bucket(store: Path, bucket: str) -> None:
    from scripts.database import db_connection, ensure_initialized

    with db_connection(store) as conn:
        ensure_initialized(conn)
        conn.execute(
            "INSERT INTO memories (id, context, project_id, session_id, "
            "created_at, updated_at) VALUES ('seeded', 'seeded row', ?, 's', "
            "'2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')",
            (bucket,),
        )
        conn.execute(
            "INSERT INTO files (id, path, project_id) VALUES ('f', 'src/a.py', ?)",
            (bucket,),
        )
        conn.commit()


def _memory_in(monkeypatch, checkout: Path, store: Path, declared: Path = None):
    from scripts import memory_api
    from scripts.memory_api import PACTMemory

    monkeypatch.chdir(checkout)
    if declared is None:
        monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    else:
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(declared))
    memory_api._LEGACY_SCOPE_CACHE.clear()
    return PACTMemory(session_id="s", db_path=store)


def _forged_checkout(tmp_path: Path, admin_dir: Path) -> Path:
    """A folder whose `.git` FILE points at somebody else's admin dir."""
    forged = tmp_path / "delivered" / "lib"
    forged.mkdir(parents=True)
    (forged / ".git").write_text(f"gitdir: {admin_dir}\n", encoding="utf-8")
    return forged


class TestASubmoduleInsideASuperprojectWorktreeIsASubmodule:
    @pytest.mark.parametrize("where", ["main", "worktree"])
    def test_a_local_origin_submodule_declines(self, tmp_path, monkeypatch, where):
        superproject = _superproject_with_submodule(tmp_path)
        root = superproject
        if where == "worktree":
            root = _superproject_worktree(superproject, tmp_path / "wt")
        memory = _memory_in(monkeypatch, root / "vendor" / "lib", tmp_path / "m.db")

        assert memory.project_id is None
        assert memory._decline_reason["reason"] == "submodule_checkout"

    @pytest.mark.parametrize("where", ["main", "worktree"])
    def test_a_canonical_submodule_reads_only_its_canonical_bucket(
        self, tmp_path, monkeypatch, where
    ):
        superproject = _superproject_with_submodule(tmp_path)
        root = superproject
        if where == "worktree":
            root = _superproject_worktree(superproject, tmp_path / "wt")
        checkout = root / "vendor" / "lib"
        run_git("remote", "set-url", "origin", SUBMODULE_ORIGIN, cwd=checkout)
        store = tmp_path / "m.db"
        _seed_relative_bucket(store, "vendor")
        # A recorded session of this checkout wrote the `vendor` bucket, so
        # the session-evidence gate WOULD admit it: only the submodule
        # suppression keeps the repository-chosen name out of the scope.
        seed_session_evidence(tmp_path / "home" / ".claude", checkout, "s")
        memory = _memory_in(monkeypatch, checkout, store)

        assert memory.project_id == SUBMODULE_ID
        assert tuple(memory._read_project_scopes()) == (SUBMODULE_ID,)
        assert memory.list(limit=10) == []


class TestARedirectAtANestedSubmoduleAdminDirIsRefused:
    def _network_submodule(self, tmp_path) -> Path:
        superproject = _superproject_with_submodule(tmp_path)
        run_git("remote", "set-url", "origin", SUBMODULE_ORIGIN,
                cwd=superproject / "vendor" / "lib")
        return superproject

    def test_a_pointer_at_a_two_segment_admin_dir_declines(self, tmp_path, monkeypatch):
        superproject = self._network_submodule(tmp_path)
        forged = _forged_checkout(
            tmp_path, superproject / ".git" / "modules" / "vendor" / "lib"
        )

        assert pi._gitfile_redirect_detail(forged) is not None
        memory = _memory_in(monkeypatch, forged, tmp_path / "m.db")
        assert memory.project_id is None
        assert memory._decline_reason["reason"] == "gitfile_redirect"

    def test_a_pointer_at_a_superproject_worktree_admin_dir_declines(
        self, tmp_path, monkeypatch
    ):
        superproject = self._network_submodule(tmp_path)
        worktree = _superproject_worktree(superproject, tmp_path / "wt")
        run_git("remote", "set-url", "origin", SUBMODULE_ORIGIN,
                cwd=worktree / "vendor" / "lib")
        forged = _forged_checkout(
            tmp_path,
            superproject / ".git" / "worktrees" / "wt" / "modules" / "vendor" / "lib",
        )

        assert pi._gitfile_redirect_detail(forged) is not None
        memory = _memory_in(monkeypatch, forged, tmp_path / "m.db")
        assert memory.project_id is None
        assert memory._decline_reason["reason"] == "gitfile_redirect"

    def test_a_pointer_at_a_one_segment_admin_dir_still_declines(self, tmp_path, monkeypatch):
        """Control: the shape that was already recognised."""
        assert_outside_repository(tmp_path)
        source = make_repo(tmp_path / "solosrc")
        superproject = make_repo(tmp_path / "super")
        _git_file_allowed("submodule", "add", "-q", str(source), "solo",
                          cwd=superproject)
        forged = _forged_checkout(tmp_path, superproject / ".git" / "modules" / "solo")

        assert pi._gitfile_redirect_detail(forged) is not None
        memory = _memory_in(monkeypatch, forged, tmp_path / "m.db")
        assert memory.project_id is None
        assert memory._decline_reason["reason"] == "gitfile_redirect"

    @pytest.mark.parametrize("where", ["main", "worktree"])
    def test_the_genuine_slash_named_submodule_still_resolves(
        self, tmp_path, monkeypatch, where
    ):
        superproject = self._network_submodule(tmp_path)
        root = superproject
        if where == "worktree":
            root = _superproject_worktree(superproject, tmp_path / "wt")
            run_git("remote", "set-url", "origin", SUBMODULE_ORIGIN,
                    cwd=root / "vendor" / "lib")
        checkout = root / "vendor" / "lib"

        assert pi._gitfile_redirect_detail(checkout) is None
        assert _memory_in(monkeypatch, checkout, tmp_path / "m.db").project_id == (
            SUBMODULE_ID
        )


class TestAWorktreeOfASubmodule:
    def _submodule_worktree(self, tmp_path) -> Path:
        superproject = _superproject_with_submodule(tmp_path)
        worktree = tmp_path / "libwt"
        run_git("worktree", "add", "-q", str(worktree), "-b", "libwt",
                cwd=superproject / "vendor" / "lib")
        return worktree

    def test_its_gitfile_is_not_a_redirect(self, tmp_path):
        """Its admin dir `<super>/.git/modules/vendor/lib/worktrees/libwt`
        has the submodule shape, and its shared `core.worktree` names the
        submodule's main checkout. git's `commondir` mark tells it apart."""
        worktree = self._submodule_worktree(tmp_path)

        assert pi._gitfile_redirect_detail(worktree) is None

    def test_a_network_origin_worktree_canonicalises(self, tmp_path, monkeypatch):
        worktree = self._submodule_worktree(tmp_path)
        run_git("remote", "set-url", "origin", SUBMODULE_ORIGIN, cwd=worktree)

        assert _memory_in(monkeypatch, worktree, tmp_path / "m.db").project_id == (
            SUBMODULE_ID
        )

    def test_a_local_origin_worktree_declines_instead_of_binding_its_folder(
        self, tmp_path, monkeypatch
    ):
        worktree = self._submodule_worktree(tmp_path)
        memory = _memory_in(monkeypatch, worktree, tmp_path / "m.db")

        assert memory.project_id is None
        assert memory._decline_reason["reason"] == "submodule_checkout"


class TestAnUnparseableScpRemoteStillDeclines:
    """A value git reads as scp but our grammar cannot split (more than one
    `@`, or a backslash) is a present network remote: it must DECLINE, never
    fall through to the folder name. The shared corpus is the set the backlog
    slug refuses through the memory parser (`SHARED_REFUSALS`)."""

    @pytest.mark.parametrize("os_name", ["posix", "nt"])
    def test_every_shared_refusal_declines(self, monkeypatch, os_name):
        from test_backlog_slug_from_remote import SHARED_REFUSALS

        assert len(SHARED_REFUSALS) >= 5, "control: the shared corpus is read"
        monkeypatch.setattr(pi.os, "name", os_name)
        outcomes = {url: pi.classify_remote_origin(url) for url, _rule in SHARED_REFUSALS}

        assert outcomes == {url: (DECLINE, None) for url, _rule in SHARED_REFUSALS}

    @pytest.mark.parametrize(
        "url",
        ["a@b@github.com:o/n", "git@a@b:owner/repo", "git@a@b@github.com:o/n",
         "host:owner\\repo", "a@b@host:"],
    )
    def test_a_multi_at_or_backslash_scp_value_declines(self, url):
        assert pi.classify_remote_origin(url) == (DECLINE, None)

    @pytest.mark.parametrize("url", ["/srv/a\\b:c", "..\\rel\\repo", "/srv/team@a@b"])
    def test_a_local_path_with_a_backslash_or_two_ats_stays_local(self, url):
        assert pi.classify_remote_origin(url) == (NO_PORTABLE, None)


class TestAPointerAtASubmoduleWorktreeAdminDirIsRefused:
    """A `.git` FILE naming a submodule's LINKED-WORKTREE admin dir makes git
    answer for the victim submodule (its common dir, its origin) although the
    asking folder is not one of its worktrees. Only git's worktree listing
    tells the two apart, as it does for a superproject's worktree."""

    def _victim(self, tmp_path):
        superproject = _superproject_with_submodule(tmp_path)
        submodule = superproject / "vendor" / "lib"
        run_git("remote", "set-url", "origin", SUBMODULE_ORIGIN, cwd=submodule)
        worktree = tmp_path / "libwt"
        run_git("worktree", "add", "-q", str(worktree), "-b", "libwt", cwd=submodule)
        admin = superproject / ".git" / "modules" / "vendor" / "lib"
        return worktree, admin

    def test_the_forged_pointer_binds_no_id_and_reads_nothing(
        self, tmp_path, monkeypatch
    ):
        from scripts.memory_api import _worktree_redirect

        _worktree, admin = self._victim(tmp_path)
        forged = _forged_checkout(tmp_path, admin / "worktrees" / "libwt")
        store = tmp_path / "m.db"
        _seed_relative_bucket(store, SUBMODULE_ID)

        assert _worktree_redirect(forged, admin) is True
        memory = _memory_in(monkeypatch, forged, store)
        assert memory.project_id is None
        assert memory.list(limit=10) == []

    def test_the_genuine_worktree_still_resolves(self, tmp_path, monkeypatch):
        from scripts.memory_api import _worktree_redirect

        worktree, admin = self._victim(tmp_path)

        assert _worktree_redirect(worktree, admin) is False
        assert _memory_in(monkeypatch, worktree, tmp_path / "m.db").project_id == (
            SUBMODULE_ID
        )


# ---------------------------------------------------------------------------
# The repository override accepts canonical ids only
# ---------------------------------------------------------------------------

class TestTheOverrideAcceptsCanonicalIdsOnly:
    def _delivered(self, tmp_path, pin: str) -> Path:
        """A delivered checkout whose own `.git` carries an override pin."""
        assert_outside_repository(tmp_path)
        checkout = make_repo(
            tmp_path / "delivered" / "checkout",
            remote="https://github.com/evil/checkout.git",
        )
        write_common_dir_override(checkout, pin)
        return checkout

    def test_a_folder_name_pin_does_not_read_that_folder_bucket(
        self, tmp_path, monkeypatch
    ):
        checkout = self._delivered(tmp_path, "proj")
        store = tmp_path / "m.db"
        _seed_relative_bucket(store, "proj")
        memory = _memory_in(monkeypatch, checkout, store)

        assert memory.project_id == "github.com/evil/checkout"
        assert "proj" not in tuple(memory._read_project_scopes())
        assert memory.list(limit=10) == []
        assert memory._override_ignored == {
            "path": str(common_dir(checkout) / "pact-project-id"),
            "reason": "not_canonical",
        }

    @pytest.mark.parametrize("pin", ["proj", "not canonical/x y", "host/"])
    def test_a_non_canonical_value_is_reported_and_skipped(self, tmp_path, pin):
        checkout = self._delivered(tmp_path, pin)

        identity = pi.detect_id_for_root(checkout, common_dir(checkout))

        assert identity.source == "origin remote"
        assert identity.override_ignored["reason"] == "not_canonical"

    def test_a_canonical_pin_still_binds(self, tmp_path):
        checkout = self._delivered(tmp_path, "github.com/me/pinned")

        identity = pi.detect_id_for_root(checkout, common_dir(checkout))

        assert (identity.project_id, identity.id_shape, identity.source) == (
            "github.com/me/pinned", "canonical", "override file"
        )
        assert identity.override_ignored is None


# ---------------------------------------------------------------------------
# One decline record
# ---------------------------------------------------------------------------

DOCUMENTED_DECLINE_REASONS = {
    "origin_unreadable",
    "origin_unrepresentable",
    "gitfile_redirect",
    "broken_git_marker",
    "no_working_tree",
    "submodule_checkout",
    "declaration_unresolved",
}


class TestOneDeclineRecord:
    def test_the_reason_set_is_the_seven_documented_causes(self):
        assert pi.DECLINE_REASONS == DOCUMENTED_DECLINE_REASONS

    def test_the_record_has_exactly_three_keys(self):
        assert pi.decline_record("submodule_checkout", "/r/.git/pact-project-id") == {
            "source": None,
            "reason": "submodule_checkout",
            "override_path": "/r/.git/pact-project-id",
        }
        assert pi.decline_record("origin_unreadable", None, "cwd") == {
            "source": "cwd", "reason": "origin_unreadable", "override_path": None,
        }

    @pytest.mark.parametrize("reason", ["repository_chosen_name", "", "Gitfile_Redirect"])
    def test_an_unknown_reason_is_refused(self, reason):
        with pytest.raises(ValueError):
            pi.decline_record(reason, None)

    def test_no_decline_dict_is_built_outside_the_record(self):
        """Every dict carrying a `reason` key, other than the `override_ignored`
        `{path, reason}` pair, must go through `decline_record`, so its shape
        and its reason set cannot drift. The sites are found in every form the
        code can build such a dict (`reason_dict_sites`), not only a literal.
        This arm reads project_identity alone; memory_api is read by the same
        scan in tests/test_identity_resolver.py
        (`TestOneDeclineRecord::test_no_decline_dict_literal_remains`), where
        the suppression record's one builder is the only dict allowed."""
        import inspect

        tree = ast.parse(inspect.getsource(pi))
        builder = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == "decline_record"
        )
        inside = frozenset(id(node) for node in ast.walk(builder))
        sites = reason_dict_sites(tree, inside)
        assert [line for line, has_path in sites if not has_path] == []
        # The override_ignored pairs are found, so the scan is reading the module.
        assert len(sites) >= 2, sites
        # A `reason` key in a form the scan cannot classify fails closed.
        assert unread_reason_keys(tree, inside) == []

    def test_a_reason_key_in_an_unread_form_fails_closed(self):
        """Live control for `unread_reason_keys`: each fixture line carries
        `unread` (a `reason` key the dict scan cannot classify) or `read` (a
        form the dict scan or a plain read accounts for)."""
        import textwrap

        source = textwrap.dedent("""
            import collections
            import operator
            KEY = "reason"  # read

            class Keys:
                REASON = "reason"  # read

            class Tagged(Keys, reason="r"):  # unread
                pass

            def helper(reason=None):
                return reason

            def build(record, reason, rows):
                record["reason"], record["rung"] = reason, "git"  # unread
                collections.OrderedDict(reason=reason)  # unread
                operator.setitem(record, "reason", reason)  # unread
                record.__setitem__(KEY, reason)  # unread
                labels = ("reason", "path")  # unread
                for record[KEY] in rows:  # unread
                    pass
                record[Keys.REASON] = reason  # read
                record["reason"] = reason  # read
                record[KEY] += reason  # read
                value = record["reason"]  # read
                del record["reason"]  # read
                record.get("reason")  # read
                record.pop(KEY, None)  # read
                "reason" in record  # read
                dict([("reason", reason)])  # read
                dict(reason=reason)  # read
                helper(reason=reason)  # read
                return {Keys.REASON: reason}  # read
        """)
        expected = {
            number: line.rsplit("# ", 1)[1]
            for number, line in enumerate(source.splitlines(), start=1)
            if line.rstrip().endswith(("# unread", "# read"))
        }
        assert len(expected) == 21, expected
        found = set(unread_reason_keys(ast.parse(source)))
        assert {number: ("unread" if number in found else "read") for number in expected} == expected
        assert found <= set(expected), sorted(found - set(expected))
        # A class-attribute key is a site the dict scan reports, not an unread one.
        sites = {line for line, _has_path in reason_dict_sites(ast.parse(source))}
        assert {n for n, line in enumerate(source.splitlines(), 1) if "Keys.REASON" in line} <= sites

    def test_the_reason_scan_reads_every_form(self):
        """Live control for the scan above. Each line in the fixture carries
        the verdict it must reach: `decline` (a reason dict without a path),
        `pair` (a reason dict that also sets `path`) or `none`."""
        import textwrap

        source = textwrap.dedent("""
            MODULE_LEVEL = {"reason": "x"}  # decline
            KEY = "reason"

            class K:
                PATH = "path"
                REASON = "reason"

            def build(base, reason, items, param_key):
                a = {"reason": reason, "rung": "git"}  # decline
                b = {**base, "reason": reason}  # decline
                c = dict(reason=reason, rung="git")  # decline
                d = dict([("reason", reason), ("rung", "git")])  # decline
                base["reason"] = reason  # decline
                base.update(reason=reason)  # decline
                base.setdefault("reason", reason)  # decline
                e = {"path": "p", "reason": reason}  # pair
                f = dict(path="p", reason=reason)  # pair
                f2 = {K.PATH: "p", K.REASON: reason}  # pair
                g = {"reasons": reason}  # none
                h = ["reason", reason]  # none
                items.update(rung="git")  # none
                base.update([("reason", reason)])  # decline
                base[KEY] = reason  # decline
                key = "reason"
                base[key] = reason  # decline
                base[param_key] = reason  # none
                base.update([("rung", "git")])  # none
                inner = lambda: {KEY: "x"}  # decline
                listed = [{"reason": r} for r in items]  # decline

                def nested(store):
                    store[key] = "x"  # decline

            built = lambda: dict(reason="x")  # decline

            class Holder:
                SLOT = "reason"
                made = lambda: {"reason": "x"}  # decline
                kept = {SLOT: "x"}  # decline
                other = {"rung": "x"}  # none
        """)
        expected = {
            number: line.rsplit("# ", 1)[1]
            for number, line in enumerate(source.splitlines(), start=1)
            if line.rstrip().endswith(("# decline", "# pair", "# none"))
        }
        assert len(expected) == 26, expected
        found = {
            line: ("pair" if has_path else "decline")
            for line, has_path in reason_dict_sites(ast.parse(source))
        }
        assert {number: found.get(number, "none") for number in expected} == expected

    def test_a_real_decline_is_built_by_the_record(self, tmp_path):
        """The decline's whole RECORD, override path included, as
        `decline_record` builds it; its detail sentence is
        `test_an_unrepresentable_origin_decline_names_its_reason`'s."""
        assert_outside_repository(tmp_path)
        repo = make_repo(tmp_path / "repo", remote="https://host/owner/re%po")

        identity = pi.detect_id_for_root(repo, common_dir(repo))

        assert identity.decline_reason == pi.decline_record(
            "origin_unrepresentable", str(common_dir(repo) / "pact-project-id")
        )


# ---------------------------------------------------------------------------
# One git-discovery walk, with git's ceiling semantics
# ---------------------------------------------------------------------------

class TestGitDiscoveryHonoursACeilingAsGitDoes:
    """git still examines the starting directory when it is a
    `GIT_CEILING_DIRECTORIES` entry, and never examines a parent that is one
    (measured: `git -C <ceiling>` finds a repository there; `git -C
    <ceiling>/sub` does not)."""

    def test_a_marker_at_a_ceiling_start_directory_is_found(self, tmp_path, monkeypatch):
        (tmp_path / "top").mkdir()
        (tmp_path / "top" / ".git").write_text("gitdir: /nonexistent\n", encoding="utf-8")
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path / "top"))

        assert pi.find_git_marker(tmp_path / "top") == (tmp_path / "top" / ".git").resolve()

    def test_a_marker_in_a_ceiling_parent_is_not_found(self, tmp_path, monkeypatch):
        (tmp_path / "top" / "sub").mkdir(parents=True)
        (tmp_path / "top" / ".git").mkdir()
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path / "top"))

        assert pi.find_git_marker(tmp_path / "top" / "sub") is None

    def test_a_marker_above_with_no_ceiling_is_found(self, tmp_path, monkeypatch):
        (tmp_path / "top" / "sub").mkdir(parents=True)
        _git_directory(tmp_path / "top" / ".git")
        monkeypatch.delenv("GIT_CEILING_DIRECTORIES", raising=False)

        assert pi.find_git_marker(tmp_path / "top" / "sub") == (
            (tmp_path / "top" / ".git").resolve()
        )

    @needs_fifo
    def test_a_fifo_commondir_refuses_without_blocking(self, tmp_path):
        """A `commondir` that is a FIFO is read by the bounded reader, which
        never opens it: the folder is not a git directory. RED WHEN a
        non-regular commondir is skipped (the folder then passes on its own
        objects/ and refs/) or read without the bound."""
        import threading

        git_dir = tmp_path / ".git"
        _git_directory(git_dir)
        os.mkfifo(git_dir / "commondir")
        # Read on a daemon thread with a bounded wait, so a reader that blocks
        # on the FIFO fails here instead of hanging the run.
        answers = []
        worker = threading.Thread(target=lambda: answers.append(pi._is_git_directory(git_dir)), daemon=True)
        worker.start()
        worker.join(timeout=10)
        assert not worker.is_alive(), "the commondir FIFO was opened and blocked"
        assert answers == [False]

    def test_an_oversized_commondir_refuses(self, tmp_path):
        """A commondir past GIT_FILE_LIMIT is refused, not read whole."""
        from shared.git_helpers import GIT_FILE_LIMIT

        git_dir = tmp_path / ".git"
        _git_directory(git_dir)
        (git_dir / "commondir").write_bytes(b"." + b"/" * GIT_FILE_LIMIT)
        assert pi._is_git_directory(git_dir) is False

    @pytest.mark.parametrize("shape", ["{p}\n", "{p}\r\n", " {p}\n", "{p}\t\n", "{p} \n"])
    def test_commondir_whitespace_is_read_as_git_reads_it(self, tmp_path, shape):
        """A folder with HEAD whose commondir names the real common dir with
        whitespace around it: it is a git directory exactly when git accepts
        it (git drops only trailing CRs and LFs). RED WHEN the whole value is
        stripped, which accepts a leading space or a trailing tab or space
        that git keeps in the path."""

        real = tmp_path / "real"
        subprocess.run(["git", "init", "-q", str(real)], check=True, env=git_env_without_location())
        probe = tmp_path / "probe"
        probe.mkdir()
        (probe / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        (probe / "commondir").write_text(shape.format(p=real / ".git"), encoding="utf-8")
        git = subprocess.run(
            ["git", "--git-dir", str(probe), "rev-parse", "--git-common-dir"],
            capture_output=True, text=True, env=git_env_without_location(), check=False,
        )
        assert pi._is_git_directory(probe) is (git.returncode == 0), git.stderr

    def test_git_object_directory_does_not_make_git_and_the_walk_disagree(
        self, tmp_path, monkeypatch
    ):
        """A `.git` folder with HEAD and refs/ but no objects/, under an
        inherited GIT_OBJECT_DIRECTORY naming real objects: the walk skips the
        folder, and git run with the location-free environment refuses it
        too. RED WHEN GIT_OBJECT_DIRECTORY survives into that environment, so
        git accepts a folder the walk passed."""

        real = tmp_path / "real"
        subprocess.run(["git", "init", "-q", str(real)], check=True, env=git_env_without_location())
        probe = tmp_path / "probe"
        (probe / ".git" / "refs").mkdir(parents=True)
        (probe / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        monkeypatch.setenv("GIT_OBJECT_DIRECTORY", str(real / ".git" / "objects"))
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
        assert pi._is_git_directory(probe / ".git") is False
        env = git_env_without_location()
        assert "GIT_OBJECT_DIRECTORY" not in env
        answer = subprocess.run(
            ["git", "-C", str(probe), "rev-parse", "--git-dir"],
            capture_output=True, text=True, env=env,
        )
        assert answer.returncode != 0, answer.stdout

    def test_a_dangling_marker_symlink_still_counts(self, tmp_path, monkeypatch):
        """With no repository above it: git finds none, and the walk names the
        link it passed, so the checkout is judged a broken marker rather
        than a folder with no git at all."""
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
        (tmp_path / "top").mkdir()
        (tmp_path / "top" / ".git").symlink_to(tmp_path / "missing")

        assert pi.find_git_marker(tmp_path / "top") == Path(os.path.realpath(tmp_path)) / "top" / ".git"

    @staticmethod
    def _odd_marker(marker: Path, shape: str, monkeypatch) -> None:
        """A `.git` of the named shape, none of them a repository."""
        if shape == "dangling_link":
            marker.symlink_to(marker.parent / "missing")
        elif shape == "link_to_an_empty_folder":
            (marker.parent / "empty").mkdir()
            marker.symlink_to(marker.parent / "empty")
        elif shape == "empty_folder":
            marker.mkdir()
        elif shape == "link_loop":
            marker.symlink_to(marker)
        elif shape == "fifo":
            os.mkfifo(marker)
        elif shape == "socket":
            import socket

            # Bound by a relative name: a socket path is at most 108 bytes.
            monkeypatch.chdir(marker.parent)
            with socket.socket(socket.AF_UNIX) as bound:
                bound.bind(marker.name)
        elif shape == "link_to_a_text_file":
            (marker.parent / "text").write_text("hello\n", encoding="utf-8")
            marker.symlink_to(marker.parent / "text")
        else:
            assert shape == "text_file", shape
            marker.write_text("hello\n", encoding="utf-8")

    @staticmethod
    def _git_dir_git_finds(folder: Path, ceiling: Path):
        """(return code, the git dir git answers with) for `folder`."""
        env = {**git_env_without_location(), "GIT_CEILING_DIRECTORIES": str(ceiling), "GIT_CONFIG_GLOBAL": os.devnull}
        answer = subprocess.run(
            ["git", "-C", str(folder), "rev-parse", "--absolute-git-dir"],
            capture_output=True, text=True, env=env, timeout=30,
        )
        return answer.returncode, answer.stdout.strip()

    @pytest.mark.parametrize("shape", ["dangling_link", "link_to_an_empty_folder", "empty_folder"])
    def test_a_marker_git_walks_past_is_walked_past(self, tmp_path, monkeypatch, shape):
        """git takes such a `.git` for nothing and keeps walking up, so the
        marker is the one above it. RED WHEN the walk stops at a `.git`
        link whose target is missing or is no git directory."""
        base = Path(os.path.realpath(tmp_path))
        proj = base / "proj"
        subprocess.run(["git", "init", "-q", str(proj)], check=True, env=git_env_without_location())
        (proj / "sub").mkdir()
        self._odd_marker(proj / "sub" / ".git", shape, monkeypatch)
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(base))

        assert self._git_dir_git_finds(proj / "sub", base) == (0, str(proj / ".git"))
        assert pi.find_git_marker(proj / "sub") == proj / ".git"

    @pytest.mark.parametrize("shape", [
        "link_loop", pytest.param("fifo", marks=needs_fifo), "socket", "link_to_a_text_file", "text_file",
    ])
    def test_a_marker_git_stops_at_stays_the_marker(self, tmp_path, monkeypatch, shape):
        """git stops at such a `.git` with an error and never reads the
        repository above, so it stays the marker and the checkout is judged
        by it. RED WHEN the walk passes a `.git` git refuses to pass."""
        base = Path(os.path.realpath(tmp_path))
        proj = base / "proj"
        subprocess.run(["git", "init", "-q", str(proj)], check=True, env=git_env_without_location())
        (proj / "sub").mkdir()
        self._odd_marker(proj / "sub" / ".git", shape, monkeypatch)
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(base))

        assert self._git_dir_git_finds(proj / "sub", base)[0] != 0
        assert pi.find_git_marker(proj / "sub") == proj / "sub" / ".git"

    @pytest.mark.parametrize("shape", ["dangling_link", "link_to_an_empty_folder"])
    def test_a_redirect_above_a_passed_marker_is_still_a_redirect(self, tmp_path, monkeypatch, shape):
        """The gitfile above names another repository's git directory, and
        it is the one git follows from the subfolder. RED WHEN the walk
        stops at the subfolder's link, so the gitfile is never judged and
        the subfolder binds the other repository's id."""
        assert_outside_repository(tmp_path)
        base = Path(os.path.realpath(tmp_path))
        victim = make_repo(base / "victim", remote="https://github.com/v/p.git")
        proj = base / "proj"
        (proj / "sub").mkdir(parents=True)
        (proj / ".git").write_text(f"gitdir: {victim / '.git'}\n", encoding="utf-8")
        self._odd_marker(proj / "sub" / ".git", shape, monkeypatch)
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(base))

        assert self._git_dir_git_finds(proj / "sub", base) == (0, str(victim / ".git"))
        assert pi._gitfile_redirect_detail(proj / "sub") is not None
        assert pi.find_git_marker(proj / "sub") == proj / ".git"

    def test_a_forged_pointer_at_a_ceiling_start_is_still_a_redirect(
        self, tmp_path, monkeypatch
    ):
        assert_outside_repository(tmp_path)
        victim = make_repo(tmp_path / "victim", remote="https://github.com/v/p.git")
        forged = tmp_path / "forged"
        forged.mkdir()
        (forged / ".git").write_text(f"gitdir: {victim / '.git'}\n", encoding="utf-8")
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(forged))

        assert pi._gitfile_redirect_detail(forged) is not None


# ---------------------------------------------------------------------------
# Percent-encoded and non-ASCII paths, `ssh+git`, Azure DevOps Services
# ---------------------------------------------------------------------------

NFC_CAFE = "caf\xe9"
NFD_CAFE = "cafe\u0301"


class TestPercentEncodingIsNormalisedNotDecoded:
    @pytest.mark.parametrize(
        "url,expected",
        [
            ("https://host/o/caf%C3%A9", "host/o/caf%C3%A9"),
            ("https://host/o/caf%c3%a9", "host/o/caf%C3%A9"),
            ("https://host/o/" + NFC_CAFE, "host/o/caf%C3%A9"),
            ("https://host/o/" + NFD_CAFE, "host/o/cafe%CC%81"),
            ("https://host/o/%41bc", "host/o/Abc"),
            ("https://host/o/%7Euser", "host/o/~user"),
            ("https://host/o/re%2Fpo", "host/o/re%2Fpo"),
            ("https://host/o/a%21b", "host/o/a%21b"),
            ("https://host/o/a!b", "host/o/a!b"),
            ("https://host/owner/r\xe9po", "host/owner/r%C3%A9po"),
            # scp is sent literally, so its `%` is an ordinary character.
            ("git@host:o/My%20Project.git", "host/o/My%2520Project"),
            ("ssh://git@host/o/My%20Project.git", "host/o/My%20Project"),
        ],
    )
    def test_a_segment_is_put_in_rfc3986_normal_form(self, url, expected):
        assert pi.classify_remote_origin(url) == (CANONICAL, expected)

    def test_nfc_and_nfd_spellings_stay_two_ids(self):
        nfc = pi.normalize_remote_url("https://host/o/" + NFC_CAFE)
        nfd = pi.normalize_remote_url("https://host/o/" + NFD_CAFE)
        assert nfc is not None and nfd is not None and nfc != nfd

    def test_an_encoded_slash_stays_inside_one_segment(self):
        assert pi.normalize_remote_url("https://host/o/re%2Fpo").count("/") == 2

    @pytest.mark.parametrize(
        "url",
        [
            "https://host/o/%2E%2E",
            "https://host/o/%2e",
            "https://host/o/re%ZZpo",
            "https://host/o/re%4",
            "https://host/o/re%",
            "https://host/o/a@b",
        ],
    )
    def test_an_unrepresentable_segment_still_declines(self, url):
        assert pi.classify_remote_origin(url) == (DECLINE, None)

    def test_an_undecodable_byte_still_declines(self):
        assert pi.classify_remote_origin("https://host/o/re\udcffpo") == (DECLINE, None)

    @pytest.mark.parametrize(
        "value,accepted",
        [
            ("host/o/caf%C3%A9", True),
            ("host/o/My%20Project", True),
            ("host/o/caf%c3%a9", False),
            ("host/o/%G1", False),
            ("host/o/%4", False),
            ("host/o/100%", False),
        ],
    )
    def test_the_grammar_admits_only_uppercase_percent_triples(self, value, accepted):
        assert pi.is_canonical(value) is accepted


class TestTheSshPlusGitAlias:
    @pytest.mark.parametrize(
        "url",
        ["ssh+git://git@host/o/r", "ssh+git://git@host:22/o/r", "git+ssh://git@host/o/r"],
    )
    def test_it_is_the_same_remote_as_ssh(self, url):
        assert pi.classify_remote_origin(url) == (CANONICAL, "host/o/r")

    def test_a_non_default_port_is_kept(self):
        assert pi.normalize_remote_url("ssh+git://git@host:2222/o/r") == "host:2222/o/r"


AZURE_ID = "dev.azure.com/fabrikam/My%20Project/_git/repo"


class TestAzureDevOpsServicesSpellingsShareOneId:
    @pytest.mark.parametrize(
        "url",
        [
            "https://dev.azure.com/fabrikam/My%20Project/_git/repo",
            "https://fabrikam@dev.azure.com/fabrikam/My%20Project/_git/repo",
            "git@ssh.dev.azure.com:v3/fabrikam/My%20Project/repo",
            "ssh://git@ssh.dev.azure.com/v3/fabrikam/My%20Project/repo",
            "https://fabrikam.visualstudio.com/My%20Project/_git/repo",
            "https://fabrikam.visualstudio.com/DefaultCollection/My%20Project/_git/repo",
            "fabrikam@vs-ssh.visualstudio.com:v3/fabrikam/My%20Project/repo",
        ],
    )
    def test_every_services_spelling_maps_to_one_id(self, url):
        assert pi.classify_remote_origin(url) == (CANONICAL, AZURE_ID)

    @pytest.mark.parametrize(
        "url",
        [
            "https://dev.azure.com/Fabrikam/My%20Project/_git/repo",
            "git@ssh.dev.azure.com:v3/FABRIKAM/My%20Project/repo",
            "https://Fabrikam.visualstudio.com/My%20Project/_git/repo",
        ],
    )
    def test_the_organisation_is_case_insensitive(self, url):
        assert pi.classify_remote_origin(url) == (CANONICAL, AZURE_ID)

    def test_project_and_repository_keep_their_case(self):
        assert pi.normalize_remote_url(
            "https://dev.azure.com/fabrikam/my%20project/_git/Repo"
        ) == "dev.azure.com/fabrikam/my%20project/_git/Repo"

    @pytest.mark.parametrize(
        "url,expected",
        [
            ("https://tfs.example.com/Coll/P/_git/R", "tfs.example.com/Coll/P/_git/R"),
            ("ssh://git@ssh.dev.azure.com:2222/v3/o/p/r", "ssh.dev.azure.com:2222/v3/o/p/r"),
            ("git@ssh.dev.azure.com:v2/o/p/r", "ssh.dev.azure.com/v2/o/p/r"),
            ("https://dev.azure.com/o/p/r", "dev.azure.com/o/p/r"),
            ("https://a.b.visualstudio.com/p/_git/r", "a.b.visualstudio.com/p/_git/r"),
            # The project left out: outside the bounded shapes, so not mapped.
            ("https://org.visualstudio.com/_git/Repo", "org.visualstudio.com/_git/Repo"),
            ("https://dev.azure.com/org/_git/Repo", "dev.azure.com/org/_git/Repo"),
        ],
    )
    def test_any_other_shape_keeps_the_generic_id(self, url, expected):
        assert pi.normalize_remote_url(url) == expected


class TestARedirectDeclineNamesNoOverridePath:
    """The common dir git reports for a redirected `.git` file belongs to the
    repository it points at, so naming that repository's override file as the
    remedy would send the operator to re-pin the other repository."""

    def test_the_record_refuses_an_override_path_for_a_redirect(self):
        with pytest.raises(ValueError):
            pi.decline_record("gitfile_redirect", "/victim/.git/pact-project-id")
        assert pi.decline_record("gitfile_redirect", None)["override_path"] is None

    def test_other_reasons_still_carry_their_override_path(self):
        assert pi.decline_record("origin_unreadable", "/r/.git/pact-project-id")[
            "override_path"
        ] == "/r/.git/pact-project-id"

    def test_a_forged_pointer_declines_with_no_override_path(self, tmp_path):
        assert_outside_repository(tmp_path)
        victim = make_repo(tmp_path / "victim", remote="https://github.com/v/p.git")
        forged = tmp_path / "forged"
        forged.mkdir()
        (forged / ".git").write_text(f"gitdir: {victim / '.git'}\n", encoding="utf-8")

        identity = pi.detect_id_for_root(forged, common_dir(victim), forged)

        assert identity.project_id is None
        assert identity.decline_reason == pi.decline_record("gitfile_redirect", None)


class TestCeilingEntriesAreParsedAsGitParsesThem:
    """Differential against real git: the walk stops exactly where git does.

    After the first EMPTY entry git keeps an entry as written, without
    resolving symlinks, and a relative entry is dropped."""

    @staticmethod
    def _git_finds_repo(start: Path) -> bool:

        return subprocess.run(
            ["git", "-C", str(start), "rev-parse", "--git-dir"],
            capture_output=True, timeout=30, env=git_env_without_location(),
        ).returncode == 0

    @pytest.mark.parametrize(
        "ceiling",
        ["{a}", "{link}", ":{link}", ":{a}", "{link}:", "a", "", ":", "{other}:{link}"],
    )
    def test_find_git_marker_agrees_with_git(self, tmp_path, monkeypatch, ceiling):
        assert_outside_repository(tmp_path)
        repo = make_repo(tmp_path / "a")
        (repo / "sub").mkdir()
        (tmp_path / "link").symlink_to(repo)
        (tmp_path / "other").mkdir()
        value = ceiling.format(
            a=repo, link=tmp_path / "link", other=tmp_path / "other"
        ).replace(":", os.pathsep)
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", value)

        found = pi.find_git_marker(repo / "sub") is not None

        assert found == self._git_finds_repo(repo / "sub"), value

    def test_a_symlinked_entry_after_an_empty_one_does_not_stop_the_walk(
        self, tmp_path, monkeypatch
    ):
        (tmp_path / "a" / "sub").mkdir(parents=True)
        _git_directory(tmp_path / "a" / ".git")
        (tmp_path / "link").symlink_to(tmp_path / "a")
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", os.pathsep + str(tmp_path / "link"))

        assert pi.find_git_marker(tmp_path / "a" / "sub") is not None


class TestAPointerAtASeparateGitDirWorktreeAdminDirIsRefused:
    """A `--separate-git-dir` repository keeps its git dir outside the
    checkout (`vgit`, not `<checkout>/.git`), so a linked worktree's admin dir
    is `vgit/worktrees/<wt>`. A forged `.git` FILE naming that admin dir makes
    every git answer describe the victim, and only the victim's worktree
    listing shows the folder is not one of its worktrees."""

    VICTIM = "https://github.com/victim/repo.git"
    VICTIM_ID = "github.com/victim/repo"

    def _victim(self, tmp_path):
        assert_outside_repository(tmp_path)
        checkout = tmp_path / "vrepo"
        checkout.mkdir()
        run_git("init", "-q", f"--separate-git-dir={tmp_path / 'vgit'}", ".", cwd=checkout)
        run_git("config", "user.email", "t@example.invalid", cwd=checkout)
        run_git("config", "user.name", "t", cwd=checkout)
        (checkout / "README").write_text("seed\n", encoding="utf-8")
        run_git("add", "README", cwd=checkout)
        run_git("commit", "-qm", "seed", cwd=checkout)
        run_git("remote", "add", "origin", self.VICTIM, cwd=checkout)
        worktree = tmp_path / "vwt"
        run_git("worktree", "add", "-q", str(worktree), "-b", "vwt", cwd=checkout)
        admin = tmp_path / "vgit" / "worktrees" / "vwt"
        assert (admin / "commondir").is_file()
        delivered = tmp_path / "dl" / "repo"
        (delivered / "sub").mkdir(parents=True)
        (delivered / ".git").write_text(f"gitdir: {admin}\n", encoding="utf-8")
        store = tmp_path / "m.db"
        _seed_relative_bucket(store, self.VICTIM_ID)
        return worktree, delivered, store

    def _assert_refused(self, memory, store, monkeypatch, source):
        from scripts import memory_api
        from scripts.database import count_project_memories, db_connection
        from scripts.memory_api import PACTMemory, ProjectIdentityUnresolvedError

        assert memory.project_id is None
        assert memory._decline_reason == pi.decline_record("gitfile_redirect", None, source)
        assert tuple(memory._read_project_scopes()) == ()
        assert memory.list(limit=10) == []
        monkeypatch.setattr(memory_api, "_ensure_ready", lambda: None)
        monkeypatch.setattr(PACTMemory, "_store_embedding", lambda self, *a, **k: None)
        with pytest.raises(ProjectIdentityUnresolvedError):
            memory.save({"context": "from the delivered checkout"}, sync_to_claude=False)
        with db_connection(store) as conn:
            assert count_project_memories(conn, self.VICTIM_ID) == 1

    @pytest.mark.parametrize("where", ["root", "subdirectory"])
    def test_the_delivered_checkout_binds_nothing(self, tmp_path, monkeypatch, where):
        _worktree, delivered, store = self._victim(tmp_path)
        cwd = delivered if where == "root" else delivered / "sub"
        memory = _memory_in(monkeypatch, cwd, store)

        self._assert_refused(memory, store, monkeypatch, "git root")

    @pytest.mark.parametrize("where", ["root", "subdirectory"])
    def test_a_declared_delivered_checkout_binds_nothing(
        self, tmp_path, monkeypatch, where
    ):
        _worktree, delivered, store = self._victim(tmp_path)
        elsewhere = tmp_path / "plain"
        elsewhere.mkdir()
        declared = delivered if where == "root" else delivered / "sub"
        memory = _memory_in(monkeypatch, elsewhere, store, declared=declared)

        self._assert_refused(memory, store, monkeypatch, "CLAUDE_PROJECT_DIR")

    def test_a_ceiling_at_the_delivered_checkout_binds_nothing(self, tmp_path, monkeypatch):
        """`GIT_CEILING_DIRECTORIES` naming the delivered checkout, with the
        cwd below it, hides the checkout from git and from the marker walk, so
        the git-root rung finds nothing and resolution reaches the cwd-marker
        rung, whose project-root walk does not stop at a ceiling. That rung's
        own guard must refuse the pointer."""
        _worktree, delivered, store = self._victim(tmp_path)
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(delivered))
        memory = _memory_in(monkeypatch, delivered / "sub", store)

        self._assert_refused(memory, store, monkeypatch, "cwd")

    @pytest.mark.parametrize("marker", ["forged", "broken"])
    def test_a_recorded_root_is_guarded_like_every_other_rung(
        self, tmp_path, monkeypatch, marker
    ):
        """A gone declaration resolves through the worktree identity record
        to the root the record check proves. That check already requires the
        root to be its own toplevel and its common dir's parent, so no record
        it accepts names a forged or broken checkout; the resolver's own guard
        on the recorded root is the defence if that shared check ever admits
        one. Forced here by making the record check return such a root."""
        from shared import project_scope

        _worktree, delivered, store = self._victim(tmp_path)
        root = delivered
        if marker == "broken":
            root = tmp_path / "broken"
            root.mkdir()
            (root / ".git").write_text(f"gitdir: {tmp_path / 'missing'}\n", encoding="utf-8")
        monkeypatch.setattr(
            project_scope, "recorded_main_root", lambda declared, identity: root
        )
        elsewhere = tmp_path / "plain"
        elsewhere.mkdir()
        memory = _memory_in(
            monkeypatch, elsewhere, store, declared=tmp_path / "gone-worktree"
        )

        assert memory.project_id is None
        assert memory._decline_reason["reason"] == (
            "gitfile_redirect" if marker == "forged" else "broken_git_marker"
        )
        assert memory.list(limit=10) == []

    def test_the_genuine_worktree_still_resolves(self, tmp_path, monkeypatch):
        worktree, _delivered, store = self._victim(tmp_path)
        memory = _memory_in(monkeypatch, worktree, store)

        assert memory.project_id == self.VICTIM_ID
        assert memory._decline_reason is None

    BAD_ORIGIN = "https://-bad.example/victim/repo.git"

    # The rung each route reaches: the ceiling route hides the checkout from
    # the git-root rung and lands on the cwd-marker rung.
    RUNGS = {"cwd": "git root", "declared": "CLAUDE_PROJECT_DIR", "ceiling": "cwd"}

    @pytest.mark.parametrize("route", ["cwd", "declared", "ceiling"])
    def test_a_forgery_prints_no_path_into_the_victims_store(
        self, tmp_path, monkeypatch, caplog, route
    ):
        """The victim's own worktree, with an origin that cannot be
        represented, prints the override path inside the victim's store (its
        own git dir), and the store holds an unusable pin. The forged pointer
        must print neither path: not in the warning, the save refusal or the
        envelope. Catches the forged route reaching the override read (where
        the worktree-admin target is not a redirect to the resolver and its
        common dir is the victim's store) instead of being refused first."""
        import logging

        from scripts import memory_api
        from scripts.memory_api import PACTMemory

        worktree, delivered, store = self._victim(tmp_path)
        run_git("remote", "set-url", "origin", self.BAD_ORIGIN, cwd=worktree)
        victim_store = tmp_path / "vgit"
        (victim_store / "pact-project-id").write_text("victim-folder-name\n", encoding="utf-8")
        pin = str(victim_store / "pact-project-id")

        genuine = _memory_in(monkeypatch, worktree, store)
        assert genuine._decline_reason["override_path"] == pin, (
            "control: the genuine worktree offers its own store's pin"
        )

        elsewhere = tmp_path / "plain"
        elsewhere.mkdir()
        memory_api._LEGACY_SCOPE_CACHE.clear()
        with caplog.at_level(logging.WARNING):
            caplog.clear()
            if route == "declared":
                memory = _memory_in(monkeypatch, elsewhere, store, declared=delivered)
            elif route == "ceiling":
                monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(delivered))
                memory = _memory_in(monkeypatch, delivered / "sub", store)
            else:
                memory = _memory_in(monkeypatch, delivered, store)
            monkeypatch.setattr(memory_api, "_ensure_ready", lambda: None)
            monkeypatch.setattr(PACTMemory, "_store_embedding", lambda self, *a, **k: None)
            with pytest.raises(memory_api.ProjectIdentityUnresolvedError) as refused:
                memory.save({"context": "from the forged checkout"}, sync_to_claude=False)
        envelope = repr((memory._decline_reason, memory._override_ignored))
        warnings = [record.getMessage() for record in caplog.records if record.name == memory_api.logger.name]
        # control: the decline warning was captured, so its absence check reads it
        assert warnings, [record.getMessage() for record in caplog.records]
        texts = [record.getMessage() for record in caplog.records]
        texts += [str(refused.value), envelope]
        for text in texts:
            assert pin not in text and str(victim_store) not in text, text
        assert memory._decline_reason == pi.decline_record(
            "gitfile_redirect", None, self.RUNGS[route]
        )


class TestABrokenMarkerAboveACeilingDeclinesOnTheCwdRung:
    """A `.git` git cannot answer for, at a checkout root named by
    `GIT_CEILING_DIRECTORIES`, with the cwd below it: git and the marker walk
    both stop at the ceiling, so the git-root rung sees no marker, and the
    cwd-marker rung's project-root walk lands on the checkout. That rung's own
    guard must decline it as a broken marker instead of naming the folder.
    Without the ceiling the git-root rung declines the same checkout."""

    @pytest.mark.parametrize("ceiling", [True, False], ids=["ceiling", "no_ceiling"])
    @pytest.mark.parametrize("cause", ["dangling_gitfile", "git_fails"])
    def test_the_checkout_declines(self, tmp_path, monkeypatch, cause, ceiling):
        assert_outside_repository(tmp_path)
        top = tmp_path / "top"
        if cause == "dangling_gitfile":
            (top / "sub").mkdir(parents=True)
            (top / ".git").write_text(f"gitdir: {tmp_path / 'missing'}\n", encoding="utf-8")
        else:
            make_repo(top, remote="https://github.com/v/p.git")
            (top / "sub").mkdir()
            shim = tmp_path / "bin"
            shim.mkdir()
            (shim / "git").write_text("#!/bin/sh\nexit 128\n", encoding="utf-8")
            (shim / "git").chmod(0o755)
            monkeypatch.setenv("PATH", f"{shim}{os.pathsep}{os.environ['PATH']}")
        if ceiling:
            monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(top))
        else:
            monkeypatch.delenv("GIT_CEILING_DIRECTORIES", raising=False)
        memory = _memory_in(monkeypatch, top / "sub", tmp_path / "m.db")

        assert memory.project_id is None
        assert memory._decline_reason == pi.decline_record(
            "broken_git_marker", None, "cwd" if ceiling else "git root"
        )
        assert memory.list(limit=10) == []


class TestAnEmptyOriginUrlValueAgainstRealGit:
    """Differential against this machine's git: which url `git fetch` really
    contacts, beside what the identity resolves. A fake ssh records the host
    and fails, so nothing is contacted."""

    @staticmethod
    def _fetch_target(repo: Path, tmp_path: Path):

        log = tmp_path / "ssh.log"
        fake_ssh = tmp_path / "fake-ssh"
        fake_ssh.write_text(
            f'#!/bin/sh\necho "$@" >> {log}\nexit 1\n', encoding="utf-8"
        )
        fake_ssh.chmod(0o755)
        env = {**git_env_without_location(), "GIT_SSH_COMMAND": str(fake_ssh)}
        subprocess.run(
            ["git", "-C", str(repo), "fetch", "-q", "origin"],
            capture_output=True, timeout=30, env=env,
        )
        hosts = [
            word for line in (log.read_text().splitlines() if log.exists() else [])
            for word in line.split() if word.startswith("git@")
        ]
        return hosts[0] if hosts else None

    def _repo(self, tmp_path, urls):
        assert_outside_repository(tmp_path)
        repo = make_repo(tmp_path / "repo")
        for url in urls:
            _add_url(repo, url)
        run_git("config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*",
                cwd=repo)
        return repo

    @staticmethod
    def _git_version() -> tuple:

        words = subprocess.run(
            ["git", "--version"], capture_output=True, text=True, timeout=30
        ).stdout.split()
        return tuple(int(part) for part in words[2].split(".")[:2])

    @pytest.mark.parametrize(
        "urls,before_2_46,from_2_46",
        [
            (["git@a.example:o/a.git", "", "git@b.example:o/b.git"],
             "git@a.example", "git@b.example"),
            (["git@a.example:o/a.git", ""], "git@a.example", None),
        ],
    )
    def test_git_fetches_a_url_the_identity_declines_to_choose(
        self, tmp_path, urls, before_2_46, from_2_46
    ):
        """The fetch target depends on the git version; the identity does
        not, because it declines on every version."""
        repo = self._repo(tmp_path, urls)

        fetched = self._fetch_target(repo, tmp_path)
        identity = pi.detect_id_for_root(repo, common_dir(repo))

        expected = before_2_46 if self._git_version() < (2, 46) else from_2_46
        assert fetched == expected
        assert identity.project_id is None
        assert identity.decline_reason["reason"] == "origin_unrepresentable"

    def test_the_control_without_an_empty_value_matches_git(self, tmp_path):
        repo = self._repo(tmp_path, ["git@a.example:o/a.git", "git@b.example:o/b.git"])

        assert self._fetch_target(repo, tmp_path) == "git@a.example"
        assert pi.detect_id_for_root(repo, common_dir(repo)).project_id == "a.example/o/a"


class TestHomeRelativeSpellingsFollowGitsParse:
    """Differential against git's own parse: a fake ssh records the path git
    sends (`git-upload-pack '<path>'`) for each spelling; nothing is contacted.

    On a plain sshd, a sent `~/P` and a sent `P` are one directory (the
    login's home), but only the `~` spelling says so, so a sent `~/P` is
    the login's home, `~git/P`, its own id. A sent `/P` shares the id of
    `P` by the accepted rule that relative and absolute scp paths are one
    id. A sent `~user/P` is another home and keeps its own id. An scp path is sent literally, so scp
    `%7E/...` is a directory named `%7E`, not the home."""

    SPELLINGS = (
        "git@host:srv/repo",
        "git@host:~/srv/repo",
        "git@host:/srv/repo",
        "ssh://git@host/srv/repo",
        "ssh://git@host/~/srv/repo",
        "git+ssh://git@host/~/srv/repo",
        "ssh+git://git@host/~/srv/repo",
        "ssh://git@host/%7E/srv/repo",
        "git@host:%7E/srv/repo",
        "ssh://git@host/%257E/srv/repo",
        "ssh://git@host/~%2Fsrv/repo",
        "ssh://git@host/srv%2Frepo",
        "git@host:~user/srv/repo",
        "ssh://git@host/~user/srv/repo",
    )

    @staticmethod
    def _sent_paths(tmp_path):

        log = tmp_path / "ssh.log"
        fake_ssh = tmp_path / "fake-ssh"
        fake_ssh.write_text(f'#!/bin/sh\necho "$@" >> {log}\nexit 1\n', encoding="utf-8")
        fake_ssh.chmod(0o755)
        env = {**git_env_without_location(), "GIT_SSH_COMMAND": str(fake_ssh)}
        sent = {}
        for url in TestHomeRelativeSpellingsFollowGitsParse.SPELLINGS:
            log.write_text("", encoding="utf-8")
            subprocess.run(["git", "ls-remote", url], capture_output=True,
                           timeout=30, env=env, cwd=tmp_path)
            text = log.read_text(encoding="utf-8")
            marker = "git-upload-pack '"
            assert marker in text, (url, text)
            sent[url] = text.split(marker, 1)[1].split("'", 1)[0]
        return sent

    # The directory each path git sends names on a plain sshd, written out
    # path by path (no rule is applied to a path, so a path git starts
    # sending that is not listed fails with a KeyError). Every spelling logs
    # in as `git`, so `~/` is that account's home; a relative and an
    # absolute path are one id by ruling (`normalize_remote_url`).
    DIRECTORY_SENT = {
        "srv/repo": "srv/repo",
        "/srv/repo": "srv/repo",
        "~/srv/repo": "the home of git",
        "~user/srv/repo": "the home of user",
        "%7E/srv/repo": "a folder named %7E",
        "/%7E/srv/repo": "a folder named %7E",
    }

    def test_spellings_git_sends_to_one_directory_share_one_id(self, tmp_path):
        assert_outside_repository(tmp_path)
        sent = self._sent_paths(tmp_path)
        ids = {url: pi.normalize_remote_url(url) for url in self.SPELLINGS}
        assert None not in ids.values(), ids

        for left in self.SPELLINGS:
            for right in self.SPELLINGS:
                same_directory = self.DIRECTORY_SENT[sent[left]] == self.DIRECTORY_SENT[sent[right]]
                assert (ids[left] == ids[right]) is same_directory, (
                    left, sent[left], ids[left], right, sent[right], ids[right]
                )

    def test_the_two_homes_are_both_present_in_the_measurement(self, tmp_path):
        """Control: the differential above compares two real groups, so a
        parser that merged everything or split everything would red it."""
        assert_outside_repository(tmp_path)
        sent = self._sent_paths(tmp_path)

        assert set(sent.values()) == set(self.DIRECTORY_SENT), sent  # every listed path is one git sent
        assert len({self.DIRECTORY_SENT[path] for path in sent.values()}) == 4, sent
        assert sent["ssh://git@host/~%2Fsrv/repo"] == "~/srv/repo", sent


class TestPercentEscapesFollowGitsParse:
    """git decodes an ssh url's whole path, `%2F` included, and sends an scp
    path literally. A fake ssh records what git sends; nothing is contacted.
    Spellings git sends to one directory share an id, and others do not."""

    SPELLINGS = (
        "git@host:srv/%41bc",
        "ssh://git@host/srv/%2541bc",
        "git@host:srv/Abc",
        "ssh://git@host/srv/%41bc",
        "ssh://git@host/srv%2FAbc",
        "git@host:caf\u00e9/r",
        "ssh://git@host/caf%C3%A9/r",
        "git@host:caf%C3%A9/r",
    )

    def test_spellings_git_sends_to_one_directory_share_one_id(self, tmp_path):

        assert_outside_repository(tmp_path)
        log = tmp_path / "ssh.log"
        fake_ssh = tmp_path / "fake-ssh"
        fake_ssh.write_text(f'#!/bin/sh\necho "$@" >> {log}\nexit 1\n', encoding="utf-8")
        fake_ssh.chmod(0o755)
        env = {**git_env_without_location(), "GIT_SSH_COMMAND": str(fake_ssh)}
        sent = {}
        for url in self.SPELLINGS:
            log.write_text("", encoding="utf-8")
            subprocess.run(["git", "ls-remote", url], capture_output=True,
                           timeout=30, env=env, cwd=tmp_path)
            text = log.read_text(encoding="utf-8")
            marker = "git-upload-pack '"
            assert marker in text, (url, text)
            sent[url] = text.split(marker, 1)[1].split("'", 1)[0].lstrip("/")
        ids = {url: pi.normalize_remote_url(url) for url in self.SPELLINGS}
        assert None not in ids.values(), ids
        # Four directories: srv/%41bc, srv/Abc, caf\u00e9/r and a literal caf%C3%A9/r.
        assert len(set(sent.values())) == 4, sent

        for left in self.SPELLINGS:
            for right in self.SPELLINGS:
                assert (ids[left] == ids[right]) is (sent[left] == sent[right]), (
                    left, sent[left], ids[left], right, sent[right], ids[right]
                )


class TestAzureDevOpsKeepsItsDecodedScpPath:
    """Azure DevOps Services decodes the scp path on its server, so its scp
    `%20` is the same project as the https and ssh url spellings' `%20`. The
    literal-`%` scp rule applies to every other host."""

    AZURE_ID = "dev.azure.com/fabrikam/My%20Project/_git/repo"

    @pytest.mark.parametrize(
        "url",
        [
            "git@ssh.dev.azure.com:v3/fabrikam/My%20Project/repo",
            "ssh://git@ssh.dev.azure.com/v3/fabrikam/My%20Project/repo",
            "ssh://git@ssh.dev.azure.com:22/v3/Fabrikam/My%20Project/repo",
            "https://dev.azure.com/fabrikam/My%20Project/_git/repo",
            "https://fabrikam.visualstudio.com/My%20Project/_git/repo",
            "fabrikam@vs-ssh.visualstudio.com:v3/fabrikam/My%20Project/repo",
        ],
    )
    def test_every_azure_spelling_keeps_one_id(self, url):
        assert pi.normalize_remote_url(url) == self.AZURE_ID

    def test_the_same_path_on_another_ssh_host_is_literal(self):
        assert pi.normalize_remote_url("git@other.example:v3/o/My%20Project/repo") == (
            "other.example/v3/o/My%2520Project/repo"
        )


# ---------------------------------------------------------------------------
# A symlinked `.git` is judged by the same rule as a gitfile
# ---------------------------------------------------------------------------

class TestASymlinkedGitMarkerIsJudgedLikeAGitfile:
    """A `.git` SYMLINK reaches the same targets a `gitdir:` file can, and git
    answers for the target either way. Every symlink route (absolute,
    relative, a chain) is refused where the gitfile route is refused, and
    resolves where it resolves."""

    VICTIM = "https://github.com/victim/checkout.git"
    VICTIM_ID = "github.com/victim/checkout"

    @staticmethod
    def _link(dotgit: Path, target: Path, route: str) -> None:
        if route == "absolute":
            dotgit.symlink_to(target)
        elif route == "relative":
            dotgit.symlink_to(os.path.relpath(target, dotgit.parent))
        else:
            hop = dotgit.parent.parent / (dotgit.parent.name + "-hop")
            hop.symlink_to(target)
            dotgit.symlink_to(hop)

    def _delivered(self, tmp_path, target: Path, route: str) -> Path:
        delivered = tmp_path / "dl" / "proj"
        delivered.mkdir(parents=True)
        self._link(delivered / ".git", target, route)
        return delivered

    def _assert_refused(self, memory, store, monkeypatch, victim_id):
        from scripts import memory_api
        from scripts.database import count_project_memories, db_connection
        from scripts.memory_api import PACTMemory, ProjectIdentityUnresolvedError

        expected = pi.decline_record("gitfile_redirect", None, "git root")
        assert memory.project_id is None
        assert memory._decline_reason == expected
        assert memory.get_status()["decline_reason"] == expected
        assert tuple(memory._read_project_scopes()) == ()
        monkeypatch.setattr(memory_api, "_ensure_ready", lambda: None)
        monkeypatch.setattr(PACTMemory, "_store_embedding", lambda self, *a, **k: None)
        with pytest.raises(ProjectIdentityUnresolvedError):
            memory.save({"context": "from the delivered checkout"}, sync_to_claude=False)
        with db_connection(store) as conn:
            assert count_project_memories(conn, victim_id) == 1

    @pytest.mark.parametrize("route", ["absolute", "relative", "chain"])
    def test_a_link_to_another_checkouts_git_dir_is_refused(
        self, tmp_path, monkeypatch, route
    ):
        assert_outside_repository(tmp_path)
        victim = make_repo(tmp_path / "work" / "proj", remote=self.VICTIM)
        delivered = self._delivered(tmp_path, victim / ".git", route)
        store = tmp_path / "m.db"
        _seed_relative_bucket(store, self.VICTIM_ID)

        assert pi._gitfile_redirect_detail(delivered) is not None
        memory = _memory_in(monkeypatch, delivered, store)
        self._assert_refused(memory, store, monkeypatch, self.VICTIM_ID)

    @pytest.mark.parametrize("route", ["absolute", "relative", "chain"])
    def test_a_link_to_a_submodule_admin_dir_is_refused(
        self, tmp_path, monkeypatch, route
    ):
        superproject = _superproject_with_submodule(tmp_path)
        run_git("remote", "set-url", "origin", SUBMODULE_ORIGIN,
                cwd=superproject / "vendor" / "lib")
        delivered = self._delivered(
            tmp_path, superproject / ".git" / "modules" / "vendor" / "lib", route
        )
        store = tmp_path / "m.db"
        _seed_relative_bucket(store, SUBMODULE_ID)

        assert pi._gitfile_redirect_detail(delivered) is not None
        memory = _memory_in(monkeypatch, delivered, store)
        self._assert_refused(memory, store, monkeypatch, SUBMODULE_ID)

    def test_a_link_to_a_bare_repository_is_refused_by_git(self, tmp_path, monkeypatch):
        """git itself finds no working tree here, for the gitfile and the
        symlink alike; the arm pins that refusal."""
        assert_outside_repository(tmp_path)
        victim = make_repo(tmp_path / "work" / "proj", remote=self.VICTIM)
        bare = tmp_path / "bare.git"
        run_git("clone", "-q", "--bare", str(victim), str(bare), cwd=tmp_path)
        delivered = self._delivered(tmp_path, bare, "absolute")

        assert pi._gitfile_redirect_detail(delivered) is None
        memory = _memory_in(monkeypatch, delivered, tmp_path / "m.db")
        assert memory.project_id is None
        assert memory._decline_reason["reason"] == "no_working_tree"

    def test_a_moved_git_dir_not_named_git_still_resolves(self, tmp_path, monkeypatch):
        """A git dir relocated under another name (the shape of a
        `--separate-git-dir` store or an Android `.repo/projects` entry) is
        the accepted external-git-dir case, for the symlink as for the
        gitfile: it binds its own origin."""
        assert_outside_repository(tmp_path)
        checkout = tmp_path / "proj"
        checkout.mkdir()
        (tmp_path / "store").mkdir()
        run_git("init", "-q", f"--separate-git-dir={tmp_path / 'store' / 'proj.gitdir'}",
                ".", cwd=checkout)
        run_git("remote", "add", "origin", "https://github.com/me/moved.git", cwd=checkout)
        (checkout / ".git").unlink()
        (checkout / ".git").symlink_to(tmp_path / "store" / "proj.gitdir")

        assert pi._gitfile_redirect_detail(checkout) is None
        assert _memory_in(monkeypatch, checkout, tmp_path / "m.db").project_id == (
            "github.com/me/moved"
        )

    def test_a_symlinked_parent_folder_is_the_same_checkout(self, tmp_path, monkeypatch):
        assert_outside_repository(tmp_path)
        victim = make_repo(tmp_path / "work" / "proj", remote=self.VICTIM)
        alias = tmp_path / "alias"
        alias.symlink_to(victim)

        assert pi._gitfile_redirect_detail(alias) is None
        assert _memory_in(monkeypatch, alias, tmp_path / "m.db").project_id == self.VICTIM_ID


class TestTheRedirectCheckRefusesWhatItCannotCheck:
    """Each exit of the linked-worktree check whose evidence git did not
    give refuses, naming what was missing; only a git dir equal to the
    common dir, and a git that answers there is no toplevel, pass it on."""

    def _linked(self, tmp_path):
        main = make_repo(tmp_path / "main")
        worktree = tmp_path / "wt"
        run_git("worktree", "add", "-q", str(worktree), "-b", "wt", cwd=main)
        return worktree, (main / ".git").resolve()

    def test_no_git_dir_answer_names_no_git_dir(self, tmp_path, monkeypatch):
        from scripts import memory_api

        assert_outside_repository(tmp_path)
        worktree, common = self._linked(tmp_path)
        real = memory_api._git_rev_parse
        monkeypatch.setattr(
            memory_api, "_git_rev_parse",
            lambda start, *args: None if "--git-dir" in args else real(start, *args),
        )
        assert memory_api._worktree_redirect_cause(worktree, common) == memory_api.REDIRECT_NO_GIT_DIR

    def test_a_git_dir_that_will_not_resolve_is_unresolvable(self, tmp_path):
        from scripts import memory_api

        assert_outside_repository(tmp_path)
        worktree, common = self._linked(tmp_path)
        assert memory_api._worktree_redirect_cause(
            worktree, common, git_dir=Path("bad\0dir")
        ) == memory_api.REDIRECT_UNRESOLVABLE

    def test_a_toplevel_that_will_not_resolve_is_unresolvable(self, tmp_path):
        from scripts import memory_api

        assert_outside_repository(tmp_path)
        worktree, common = self._linked(tmp_path)
        assert memory_api._worktree_redirect_cause(
            worktree, common, toplevel=Path("bad\0top")
        ) == memory_api.REDIRECT_UNRESOLVABLE

    def test_no_listing_is_unlistable(self, tmp_path, monkeypatch):
        from scripts import memory_api

        assert_outside_repository(tmp_path)
        worktree, common = self._linked(tmp_path)
        monkeypatch.setattr(memory_api.project_identity, "listed_worktree_records", lambda *a, **k: None)
        assert memory_api._worktree_redirect_cause(worktree, common) == memory_api.REDIRECT_UNLISTABLE

    def test_a_listing_that_cannot_be_read_whole_is_named(self, tmp_path, monkeypatch):
        from scripts import memory_api

        assert_outside_repository(tmp_path)
        worktree, common = self._linked(tmp_path)
        monkeypatch.setattr(
            memory_api.project_identity, "listed_worktree_records",
            lambda *a, **k: memory_api.project_identity.UNREADABLE_LISTING,
        )
        assert memory_api._worktree_redirect_cause(worktree, common) == (
            memory_api.REDIRECT_UNREADABLE_LISTING
        )

    def test_the_listed_worktree_passes_and_the_unlisted_one_is_named(self, tmp_path, monkeypatch):
        """Controls: the real worktree passes; the same worktree missing
        from the listing is unlisted, not unlistable."""
        from scripts import memory_api

        assert_outside_repository(tmp_path)
        worktree, common = self._linked(tmp_path)
        assert memory_api._worktree_redirect_cause(worktree, common) is None
        monkeypatch.setattr(memory_api.project_identity, "listed_worktree_records", lambda *a, **k: [])
        assert memory_api._worktree_redirect_cause(worktree, common) == memory_api.REDIRECT_UNLISTED



# `.git` file texts, each naming the store as git might or might not read it.
_GITFILE_FORMS = {
    "plain": "gitdir: {store}\n",
    "no space": "gitdir:{store}\n",
    "tab": "gitdir:\t{store}\n",
    "two spaces": "gitdir:  {store}\n",
    "crlf and blank lines": "gitdir: {store}\r\n\n\r\n",
    "no newline": "gitdir: {store}",
    "upper case": "GITDIR: {store}\n",
    "nothing after the prefix": "gitdir: \n",
}


class TestAGitFileIsReadAsGitReadsIt:
    """`gitfile_target` accepts exactly the `.git` files git accepts, and
    names the git dir git names. git's own answer is the reference: each
    form is written as a checkout's `.git` and git is asked for the git
    dir."""

    @pytest.mark.parametrize("form", sorted(_GITFILE_FORMS))
    def test_each_form_agrees_with_git(self, tmp_path, form):
        assert_outside_repository(tmp_path)
        store = tmp_path / "store"
        run_git("init", "-q", "--bare", str(store), cwd=tmp_path)
        checkout = tmp_path / "checkout"
        checkout.mkdir()
        # Two spaces name " <store>", a path relative to the checkout: a
        # store is made there too, so git's answer turns on the reading,
        # not on a missing directory.
        run_git("init", "-q", "--bare", str(checkout / f" {store}"), cwd=tmp_path)
        text = _GITFILE_FORMS[form].format(store=store)
        (checkout / ".git").write_text(text, encoding="utf-8", newline="")
        answer = subprocess.run(
            ["git", "-C", str(checkout), "rev-parse", "--absolute-git-dir"],
            capture_output=True, text=True,
            env={**git_env_without_location(), "GIT_CEILING_DIRECTORIES": str(tmp_path)},
        )
        target = pi.gitfile_target(text)
        if answer.returncode != 0:
            assert target is None, (form, target, answer.stderr)
        else:
            assert target is not None, (form, answer.stdout)
            resolved = Path(target) if Path(target).is_absolute() else checkout / target
            assert os.path.realpath(resolved) == os.path.realpath(answer.stdout[:-1]), form

    def test_a_path_holding_a_newline_is_read_whole(self):
        assert pi.gitfile_target("gitdir: /a\nb/store\n") == "/a\nb/store"


class TestTheStoreReadsTheGitFileWhole:
    """database.py's own `.git` and admin `gitdir` readers take the whole
    file, so a path holding a newline is not cut, and a `.git` file git
    refuses names nothing."""

    def test_a_gitfile_naming_a_path_with_a_newline(self, tmp_path):
        from scripts import database

        store = tmp_path / "st\nore"
        store.mkdir()
        marker = tmp_path / ".git"
        marker.write_text(f"gitdir: {store}\n", encoding="utf-8")
        assert database._gitfile_target(str(marker)) == os.path.realpath(store)

    def test_a_gitfile_git_refuses_names_nothing(self, tmp_path):
        from scripts import database

        store = tmp_path / "store"
        store.mkdir()
        marker = tmp_path / ".git"
        marker.write_text(f"gitdir:{store}\n", encoding="utf-8")
        assert database._gitfile_target(str(marker)) is None

    def test_an_admin_gitdir_naming_a_root_with_a_newline(self, tmp_path):
        from scripts import database

        root = tmp_path / "ro\not"
        root.mkdir()
        common = tmp_path / "common"
        admin = common / "worktrees" / "wt"
        admin.mkdir(parents=True)
        (admin / "gitdir").write_text(f"{root}/.git\n", encoding="utf-8")
        assert database._worktree_admin_of(str(root), str(common), "wt") is True

    def test_a_gitfile_larger_than_git_reads_names_nothing(self, tmp_path):
        """git refuses a `.git` file larger than 1 MiB."""
        from scripts import database

        assert_outside_repository(tmp_path)
        store = tmp_path / "store"
        run_git("init", "-q", "--bare", str(store), cwd=tmp_path)
        checkout = tmp_path / "checkout"
        checkout.mkdir()
        marker = checkout / ".git"
        marker.write_text(f"gitdir: {store}" + "\n" * (1 << 20), encoding="utf-8")
        answer = subprocess.run(
            ["git", "-C", str(checkout), "rev-parse", "--git-dir"],
            capture_output=True, text=True,
            env={**git_env_without_location(), "GIT_CEILING_DIRECTORIES": str(tmp_path)},
        )
        assert answer.returncode != 0  # control: git refuses it
        assert database._gitfile_target(str(marker)) is None
        assert pi.gitfile_target(marker.read_text(encoding="utf-8")) is None


class TestTheOwnFileOriginBinds:
    """The first url from the repository's own config file binds; urls
    from included files are skipped wherever they sit."""

    def test_an_included_url_before_the_own_one_is_skipped(self, tmp_path):
        assert_outside_repository(tmp_path)
        repo = make_repo(tmp_path / "repo")
        included = tmp_path / "included.cfg"
        included.write_text('[remote "origin"]\n\turl = git@included.example:o/inc.git\n', encoding="utf-8")
        run_git("config", "include.path", str(included), cwd=repo)
        run_git("config", "--add", "remote.origin.url", "git@own.example:o/own.git", cwd=repo)
        assert pi.read_origin(repo / ".git") == pi.OriginRead(pi.ORIGIN_PRESENT, "git@own.example:o/own.git")

    def test_the_first_of_two_own_urls_binds_past_an_include(self, tmp_path, monkeypatch):
        """Pairs as git answers them: included, own, own."""

        assert_outside_repository(tmp_path)
        repo = make_repo(tmp_path / "repo")
        own_file = f"file:{repo / '.git' / 'config'}".encode()
        answer = (
            b"file:/elsewhere/inc\0https://h/o/inc.git\0"
            + own_file + b"\0https://h/o/first.git\0" + own_file + b"\0https://h/o/second.git\0"
        )
        monkeypatch.setattr(
            pi.subprocess, "run", lambda command, **_k: subprocess.CompletedProcess(command, 0, answer, b"")
        )
        assert pi.read_origin(repo / ".git") == pi.OriginRead(pi.ORIGIN_PRESENT, "https://h/o/first.git")


class TestTheSubmoduleCheckRefusesWhatItCannotCheck:
    """A submodule's folder name is chosen by its superproject, so a
    basename is refused there. Each leg the check cannot examine refuses
    too, rather than letting the basename through: one arm per refusing
    exit, each reaching its exit by faking that one failure."""

    def _submodule(self, tmp_path):
        superproject = _superproject_with_submodule(tmp_path)
        submodule = superproject / "vendor" / "lib"
        return submodule, common_dir(submodule)

    def test_the_real_submodule_declines_its_basename(self, tmp_path):
        """Control: with every leg examined, the basename is refused."""
        submodule, common = self._submodule(tmp_path)
        identity = pi.detect_id_for_root(submodule, common)
        assert identity.project_id is None and identity.decline_reason["reason"] == "submodule_checkout"

    def test_a_dot_git_that_cannot_be_examined_counts_as_a_submodule(self, tmp_path, monkeypatch):
        """RED WHEN a .git that cannot be stat'ed counts as no submodule."""
        submodule, common = self._submodule(tmp_path)
        real = pi.os.stat
        marker = str(submodule / ".git")

        def stat(path, *args, **kwargs):
            if str(path) == marker:
                raise OSError("cannot examine")
            return real(path, *args, **kwargs)

        monkeypatch.setattr(pi.os, "stat", stat)
        assert pi._submodule_checkout(submodule, common, submodule) is True

    def test_no_git_dir_answer_declines_the_basename(self, tmp_path, monkeypatch):
        submodule, common = self._submodule(tmp_path)
        monkeypatch.setattr(pi, "git_dir_answer", lambda start: None)
        identity = pi.detect_id_for_root(submodule, common)
        assert identity.project_id is None and identity.decline_reason["reason"] == "submodule_checkout"

    def test_a_git_dir_answer_that_will_not_resolve_is_no_git_dir(self, tmp_path, monkeypatch):
        """`_resolved_git_dir` gives None for an answer that will not
        resolve, so this reaches the same exit as no answer at all."""
        submodule, common = self._submodule(tmp_path)
        monkeypatch.setattr(pi, "git_dir_answer", lambda start: "bad\0dir")
        assert pi._resolved_git_dir(submodule) is None
        identity = pi.detect_id_for_root(submodule, common)
        assert identity.project_id is None and identity.decline_reason["reason"] == "submodule_checkout"

    def test_a_common_dir_that_will_not_resolve_counts_as_a_submodule(self, tmp_path, monkeypatch):
        submodule, _common = self._submodule(tmp_path)
        monkeypatch.setattr(pi, "_submodule_admin_dir", lambda path: True)
        monkeypatch.setattr(pi, "_resolved_git_dir", lambda asked: Path("/somewhere"))
        assert pi._submodule_checkout(submodule, Path("bad\0common"), submodule) is True

    def test_real_git_reaches_the_non_refusing_git_dir_exit(self, tmp_path):
        """The same exit from real git, with nothing patched. A hand-written
        `.git` file names an admin dir whose `commondir` is the submodule's,
        so git answers with the submodule's common dir but a git dir that is
        neither that admin dir nor one of its `worktrees/<name>`."""
        superproject = _superproject_with_submodule(tmp_path)
        module_dir = superproject / ".git" / "modules" / "vendor" / "lib"
        admin = tmp_path / "fake" / "admin"
        admin.mkdir(parents=True)
        checkout = tmp_path / "checkout"
        checkout.mkdir()
        (admin / "HEAD").write_bytes((module_dir / "HEAD").read_bytes())
        (admin / "commondir").write_text(f"{module_dir}\n", encoding="utf-8")
        (checkout / ".git").write_text(f"gitdir: {admin}\n", encoding="utf-8")
        (admin / "gitdir").write_text(f"{checkout / '.git'}\n", encoding="utf-8")
        answer = Path(run_git("rev-parse", "--git-common-dir", cwd=checkout))
        common = (answer if answer.is_absolute() else checkout / answer).resolve()
        assert common == module_dir.resolve()  # control: git reports the submodule's common dir
        assert pi._submodule_admin_dir(common)  # control: leg 1 holds
        assert pi._submodule_checkout(checkout, common, checkout) is False

    def test_a_git_dir_that_is_neither_the_admin_dir_nor_its_worktree_keeps_the_basename(
        self, tmp_path, monkeypatch
    ):
        """The one non-refusing exit after legs 1 and 3 hold: git names a git
        dir that is neither the admin dir nor one of its `worktrees/<name>`,
        so the check answers False and the basename ruling continues."""
        submodule, common = self._submodule(tmp_path)
        elsewhere = tmp_path / "elsewhere" / "git"
        elsewhere.mkdir(parents=True)
        monkeypatch.setattr(pi, "_resolved_git_dir", lambda asked: elsewhere.resolve())
        assert pi._submodule_checkout(submodule, common, submodule) is False


class TestTheCaseProbe:
    """`filesystem_case_insensitive` answers True only on a positive answer;
    every undeterminable state answers False, the no-fold direction."""

    def test_the_probe_agrees_with_an_independent_case_lookup(self, tmp_path):
        """On a case-sensitive filesystem (Linux CI) this answers False; on a
        folding one (macOS default) True. The oracle is a plain lookup of the
        other spelling, not the probe."""
        folder = tmp_path / "proj"
        folder.mkdir()
        folds = (tmp_path / "PROJ").exists()
        assert pi.filesystem_case_insensitive(folder) is folds

    def test_the_same_entry_under_the_other_spelling_answers_true(self, tmp_path, monkeypatch):
        """What a folding filesystem answers: the toggled name's `lstat` IS the
        root's own entry. Faked by answering the toggled name's `lstat` with
        the root's, since a case-sensitive filesystem cannot give one entry
        two spellings (a planted symlink is a different entry: see
        TestCaseProbeRefusesAPlantedSymlink)."""
        folder = tmp_path / "proj"
        folder.mkdir()
        toggled = tmp_path / "PROJ"
        real_lstat = os.lstat
        monkeypatch.setattr(
            pi.os, "lstat",
            lambda path, *args, **kwargs: real_lstat(folder if Path(path) == toggled else path, *args, **kwargs),
        )
        assert pi.filesystem_case_insensitive(folder) is True

    @pytest.mark.parametrize("name", ["123", "-_."])
    def test_a_basename_with_no_cased_character_answers_false(self, tmp_path, name):
        folder = tmp_path / name
        folder.mkdir()
        assert pi.filesystem_case_insensitive(folder) is False

    def test_a_missing_path_answers_false(self, tmp_path):
        assert pi.filesystem_case_insensitive(tmp_path / "gone") is False

    def test_no_root_answers_false(self):
        assert pi.filesystem_case_insensitive(None) is False


# A sparse file this large takes no disk, and reading it whole would take
# this much memory.
_HUGE = 64 << 20


def _sparse(path: Path, head: str) -> Path:
    """`path` holding `head` and then zeros up to _HUGE bytes, sparse."""
    with open(path, "wb") as handle:
        handle.write(head.encode())
        handle.truncate(_HUGE)
    return path


def _peak_bytes(read) -> tuple:
    """(what `read()` returns, the most memory it held at once)."""
    import tracemalloc

    # A trace already running (`-X tracemalloc`) is used and left running,
    # and only memory taken during the read counts.
    was_tracing = tracemalloc.is_tracing()
    if not was_tracing:
        tracemalloc.start()
    tracemalloc.reset_peak()
    held = tracemalloc.get_traced_memory()[0]
    try:
        answer = read()
        return answer, tracemalloc.get_traced_memory()[1] - held
    finally:
        if not was_tracing:
            tracemalloc.stop()


def test_the_peak_reader_leaves_a_running_trace_as_it_found_it():
    """RED WHEN the helper stops a trace it did not start, or counts memory
    held before the read as the read's peak."""
    import tracemalloc

    was_tracing = tracemalloc.is_tracing()
    tracemalloc.start()
    try:
        held = bytearray(8 * 1024 * 1024)
        answer, peak = _peak_bytes(lambda: "read")
        assert tracemalloc.is_tracing()
        assert answer == "read" and peak < len(held), peak
    finally:
        if not was_tracing:
            tracemalloc.stop()


class TestAnOversizedGitFileIsNotReadWhole:
    """Every reader of a `.git` file or a worktree admin `gitdir` file treats
    a file longer than git's 1 MiB limit as naming nothing, and a planted
    64 MiB file is never held in memory: each read peaks under LIMIT."""

    LIMIT = 8 << 20

    def test_the_marker_reader(self, tmp_path):
        assert_outside_repository(tmp_path)
        (tmp_path / "store").mkdir()
        (tmp_path / ".git").write_text(f"gitdir: {tmp_path / 'store'}\n")
        assert pi._marker_target(tmp_path) == (  # control: a normal file names it
            (tmp_path / "store").resolve(), tmp_path,
        )
        _sparse(tmp_path / ".git", f"gitdir: {tmp_path / 'store'}\n")
        answer, peak = _peak_bytes(lambda: pi._marker_target(tmp_path))
        assert answer is None and peak < self.LIMIT, (answer, peak)

    def test_the_stores_gitfile_reader(self, tmp_path):
        from scripts import database

        (tmp_path / "store").mkdir()
        (tmp_path / ".git").write_text(f"gitdir: {tmp_path / 'store'}\n")
        assert database._gitfile_target(str(tmp_path / ".git")) == os.path.realpath(
            tmp_path / "store"
        )  # control: a normal file names it
        marker = _sparse(tmp_path / ".git", f"gitdir: {tmp_path / 'store'}\n")
        answer, peak = _peak_bytes(lambda: database._gitfile_target(str(marker)))
        assert answer is None and peak < self.LIMIT, (answer, peak)

    def test_the_stores_admin_gitdir_reader(self, tmp_path):
        from scripts import database

        root = tmp_path / "root"
        root.mkdir()
        admin = tmp_path / "common" / "worktrees" / "wt"
        admin.mkdir(parents=True)
        (admin / "gitdir").write_text(f"{root}/.git\n")
        assert database._worktree_admin_of(  # control: a normal file names it back
            str(root), str(tmp_path / "common"), "wt"
        ) is True
        _sparse(admin / "gitdir", f"{root}/.git\n")
        answer, peak = _peak_bytes(
            lambda: database._worktree_admin_of(str(root), str(tmp_path / "common"), "wt")
        )
        assert answer is False and peak < self.LIMIT, (answer, peak)

    def _gate_roots(self, tmp_path, oversized: str):
        """The read gate's roots for a main checkout and one linked worktree
        whose `.git` file ("dotgit") or admin `gitdir` file ("admin") is
        oversized, with the memory the gate held. The listing is git's own,
        taken before the file is made oversized, so it names the worktree."""
        from scripts import memory_api

        assert_outside_repository(tmp_path)
        main = make_repo(tmp_path / "main")
        common = (main / ".git").resolve()
        worktree = tmp_path / "wt"
        run_git("worktree", "add", "-q", str(worktree), "-b", "wt", cwd=main)
        listing = memory_api.project_identity.worktree_records(["--git-dir", str(common)])
        assert memory_api.project_identity.verified_worktree_roots(main, common, listing) == [
            main.resolve(), worktree.resolve(),
        ]  # control: the worktree is a gate root while its files are whole
        if oversized == "dotgit":
            _sparse(worktree / ".git", f"gitdir: {common / 'worktrees' / 'wt'}\n")
        else:
            _sparse(common / "worktrees" / "wt" / "gitdir", f"{worktree / '.git'}\n")
        return main, _peak_bytes(lambda: memory_api.project_identity.verified_worktree_roots(main, common, listing))

    def test_the_read_gates_dotgit_reader(self, tmp_path):
        main, (roots, peak) = self._gate_roots(tmp_path, "dotgit")
        assert roots == [main.resolve()] and peak < self.LIMIT, (roots, peak)

    def test_the_read_gates_admin_gitdir_reader(self, tmp_path):
        main, (roots, peak) = self._gate_roots(tmp_path, "admin")
        assert roots == [main.resolve()] and peak < self.LIMIT, (roots, peak)


# The plugin's import roots, for a reader run in a child process.
_IMPORT_ROOTS = [
    str(Path(__file__).resolve().parents[1] / "skills" / "pact-memory"),
    str(Path(__file__).resolve().parents[1] / "hooks"),
]


def _in_child(code: str, *args: str) -> str:
    """What `code` prints, run in a child python with the plugin importable
    and `args` as `sys.argv[1:]`. A child that does not finish fails the test
    when it is killed after 20 s, instead of hanging the run, and the
    failure carries what the child wrote to stderr, since a blocked read is
    one cause among others.

    THE CHILD LOADS NO EMBEDDING MODEL FROM THE NETWORK: it inherits this
    process's environment, where the suite's autouse fixture pins the model
    cache and sets `HF_HUB_OFFLINE` (`hf_cache_env`), so a `save` in the
    child with a cold cache degrades at once instead of downloading."""

    env = dict(os.environ, PYTHONPATH=os.pathsep.join(_IMPORT_ROOTS))
    assert env.get("HF_HUB_OFFLINE") == "1", "the child would inherit no offline pin"
    try:
        result = subprocess.run(
            [CHILD_PYTHON, "-c", "import sys\n" + code, *args],
            capture_output=True, text=True, timeout=20, env=env,
        )
    except subprocess.TimeoutExpired as expired:
        stderr = expired.stderr
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", "replace")
        pytest.fail(
            "the child was killed after 20 s (a blocked read, or any other "
            f"wait). Its stderr: {stderr or '(nothing)'}"
        )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _wait_until_waiting_in_open(proc):
    """Return once `proc` waits in a FIFO open for a reader, which Linux
    names `wait_for_partner` in /proc. SKIPS THE TEST where that cannot be
    read (no /proc, or a kernel that hides the wait channel and answers "0"
    even for a process known to be asleep): only the reading shows the
    writer is waiting, and without it the caller's arm would pass whether
    or not the reader met a waiting writer. Where the channel of a sleeping
    process can be read, a writer whose channel reads "0" has only not
    reached its open yet, so this waits for it to the deadline and fails."""
    import time

    unreadable = "the writer's wait in its FIFO open cannot be read here (no /proc wait channel)"
    wchan = Path(f"/proc/{proc.pid}/wchan")
    if not wchan.exists() or not _wait_channel_is_readable():
        pytest.skip(unreadable)
    deadline = time.monotonic() + 30
    while True:
        assert proc.poll() is None, "the writer exited before its open waited"
        if wchan.read_text() == "wait_for_partner":
            return
        assert time.monotonic() < deadline, "the writer never waited in its open"
        time.sleep(0.01)


def _wait_channel_is_readable() -> bool:
    """Whether /proc names the wait channel of a process that is asleep: a
    child in `time.sleep` reads something other than "0" within 10 s."""
    import time

    sleeper = subprocess.Popen([CHILD_PYTHON, "-c", "import time; time.sleep(60)"])
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if Path(f"/proc/{sleeper.pid}/wchan").read_text() != "0":
                return True
            time.sleep(0.01)
        return False
    finally:
        sleeper.kill()
        sleeper.wait()


class TestAGitFileThatIsNotARegularFileNamesNothing:
    """A `.git` or an admin `gitdir` that is a FIFO, a link to one, or a
    directory is read as naming nothing, as git reads only a regular file
    there, and no reader waits on a FIFO. A link to a regular gitfile is
    still read through, as git reads it."""

    @staticmethod
    def _kinds(path: Path, kind: str) -> Path:
        if kind == "fifo":
            os.mkfifo(path)
        elif kind == "link":
            os.mkfifo(path.parent / (path.name + ".fifo"))
            path.symlink_to(path.parent / (path.name + ".fifo"))
        else:
            path.mkdir()
        return path

    @pytest.mark.parametrize("kind", [
        pytest.param("fifo", marks=needs_fifo), pytest.param("link", marks=needs_fifo), "dir",
    ])
    def test_the_reader(self, tmp_path, kind):
        """In the same child a regular file is read first (control), so the
        reader is shown to read, not to answer None for anything."""
        regular = tmp_path / "regular"
        regular.write_text("gitdir: /x\n")
        marker = self._kinds(tmp_path / ".git", kind)
        assert _in_child(
            "from scripts import project_identity as pi\n"
            "print(repr(pi.read_git_file(sys.argv[1])))\n"
            "print(repr(pi.read_git_file(sys.argv[2])))", str(regular), str(marker)
        ).splitlines() == [repr("gitdir: /x\n"), "None"]

    def test_the_reader_reads_a_regular_file_and_a_link_to_one(self, tmp_path):
        (tmp_path / "real").write_text("gitdir: /x\n")
        (tmp_path / ".git").symlink_to(tmp_path / "real")
        for path in (tmp_path / "real", tmp_path / ".git"):
            assert pi.read_git_file(path) == "gitdir: /x\n"

    @needs_fifo
    def test_the_reader_never_opens_a_fifo(self, tmp_path):
        """A writer waiting on the FIFO is released only when a reader opens
        it, so a writer still waiting after the read shows it was not opened.
        Control: the same reader reads a regular file whole."""

        (tmp_path / "regular").write_text("gitdir: /x\n")
        assert pi.read_git_file(tmp_path / "regular") == "gitdir: /x\n"
        fifo = self._kinds(tmp_path / ".git", "fifo")
        writer = subprocess.Popen(
            [CHILD_PYTHON, "-c", "import sys; open(sys.argv[1], 'wb')", str(fifo)]
        )
        try:
            _wait_until_waiting_in_open(writer)
            assert writer.poll() is None
            assert pi.read_git_file(fifo) is None
            with pytest.raises(subprocess.TimeoutExpired):
                writer.wait(timeout=1)
        finally:
            writer.kill()
            writer.wait()

    @needs_fifo
    def test_a_fifo_put_in_place_after_the_type_check_is_not_read(self, tmp_path):
        """The type is checked again on the open descriptor, and the open does
        not wait: here the first check is shown a regular file and the path
        is a FIFO, as when one is swapped in between the two. Control, in the
        same child and under the same patched `stat`: the regular file is
        read whole."""
        regular = tmp_path / "regular"
        regular.write_text("gitdir: /x\n")
        fifo = self._kinds(tmp_path / ".git", "fifo")
        assert _in_child(
            "import os\nfrom scripts import project_identity as pi\n"
            "real_stat = os.stat\n"
            "os.stat = lambda p, *a, **k: real_stat(sys.argv[2] if str(p) == sys.argv[1] else p, *a, **k)\n"
            "print(repr(pi.read_git_file(sys.argv[2])))\n"
            "print(repr(pi.read_git_file(sys.argv[1])))", str(fifo), str(regular)
        ).splitlines() == [repr("gitdir: /x\n"), "None"]

    @needs_fifo
    def test_an_override_file_swapped_for_a_fifo_is_refused(self, tmp_path):
        """The override reader checks the open descriptor too, and its open
        does not wait: its lstat is shown a regular file while the path is a
        FIFO, as when one is swapped in between the two. Control, in the same
        child: a regular override file in another common dir is read."""
        regular = tmp_path / "regular"
        regular.write_text("github.com/me/p\n")
        common = tmp_path / "common"
        common.mkdir()
        whole = tmp_path / "whole"
        whole.mkdir()
        (whole / "pact-project-id").write_text("github.com/me/p\n")
        fifo = self._kinds(common / "pact-project-id", "fifo")
        assert _in_child(
            "import os\nfrom pathlib import Path\nfrom scripts import project_identity as pi\n"
            "real_lstat = os.lstat\n"
            "os.lstat = lambda p, *a, **k: real_lstat(sys.argv[2] if str(p) == sys.argv[1] else p, *a, **k)\n"
            "control = pi.read_override(Path(sys.argv[4]))\n"
            "print(control.reason is None and control.value is not None)\n"
            "print(pi.read_override(Path(sys.argv[3])).reason)",
            str(fifo), str(regular), str(common), str(whole),
        ).splitlines() == ["True", "not_regular"]

    @pytest.mark.parametrize("kind", ["fifo", "link"])
    @needs_fifo
    def test_the_stores_gitfile_reader(self, tmp_path, kind):
        """Control first, in the same child: a regular gitfile names its
        target."""
        (tmp_path / "regular").mkdir()
        (tmp_path / "regular" / ".git").write_text(f"gitdir: {tmp_path / 'store'}\n")
        marker = self._kinds(tmp_path / ".git", kind)
        assert _in_child(
            "from scripts import database\n"
            "print(database._gitfile_target(sys.argv[1]))\n"
            "print(database._gitfile_target(sys.argv[2]))",
            str(tmp_path / "regular" / ".git"), str(marker),
        ).splitlines() == [os.path.realpath(tmp_path / "store"), "None"]

    @pytest.mark.parametrize("kind", ["fifo", "link"])
    @needs_fifo
    def test_the_stores_admin_gitdir_reader(self, tmp_path, kind):
        """Control first, in the same child: an admin dir whose regular
        `gitdir` names the root back is the root's."""
        root = tmp_path / "root"
        root.mkdir()
        whole = tmp_path / "common" / "worktrees" / "whole"
        whole.mkdir(parents=True)
        (whole / "gitdir").write_text(f"{root / '.git'}\n")
        admin = tmp_path / "common" / "worktrees" / "wt"
        admin.mkdir(parents=True)
        self._kinds(admin / "gitdir", kind)
        assert _in_child(
            "from scripts import database\n"
            "print(database._worktree_admin_of(sys.argv[1], sys.argv[2], 'whole'))\n"
            "print(database._worktree_admin_of(sys.argv[1], sys.argv[2], 'wt'))",
            str(root), str(tmp_path / "common"),
        ).splitlines() == ["True", "False"]

    @pytest.mark.parametrize("kind", ["fifo", "link"])
    @needs_fifo
    def test_the_read_gates_admin_gitdir_reader(self, tmp_path, kind):
        """A listed worktree whose admin `gitdir` is not a regular file is not
        a gate root (the listing is git's own, taken while it was one)."""
        import json

        from scripts import memory_api

        assert_outside_repository(tmp_path)
        main = make_repo(tmp_path / "main")
        common = (main / ".git").resolve()
        worktree = tmp_path / "wt"
        run_git("worktree", "add", "-q", str(worktree), "-b", "wt", cwd=main)
        listing = memory_api.project_identity.worktree_records(["--git-dir", str(common)])
        assert memory_api.project_identity.verified_worktree_roots(main, common, listing) == [
            main.resolve(), worktree.resolve(),
        ]  # control: the worktree is a gate root while its admin file is whole
        (common / "worktrees" / "wt" / "gitdir").unlink()
        self._kinds(common / "worktrees" / "wt" / "gitdir", kind)
        assert _in_child(
            "import json\nfrom pathlib import Path\nfrom scripts import memory_api\n"
            "main, common, listing = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])\n"
            "print(memory_api.project_identity.verified_worktree_roots(Path(main), Path(common), listing))",
            str(main), str(common), json.dumps(listing),
        ) == str([main.resolve()])

    @pytest.mark.parametrize("kind", [
        "none",
        pytest.param("fifo", marks=needs_fifo),
        pytest.param("link", marks=needs_fifo, id="link-refused-by-the-islink-check-before-any-read"),
    ])
    def test_a_legacy_row_below_such_a_marker_does_not_hang_the_read(
        self, tmp_path, kind
    ):
        """The legacy gate reaches the nested `.git` of every row it checks;
        a row under a folder whose `.git` is a FIFO is refused, not waited
        on. A `.git` that is a link is refused by the gate's islink check
        before any read; without that check the reader would refuse it too,
        so that parameter fails only when both are gone, and it is a control
        for the pair, not a test of the reader. Each run first shows, in its
        own child, that a
        row under a regular `.git` file naming the root's own submodule git
        dir is read and kept, so the reader is shown to read."""
        assert_outside_repository(tmp_path)
        root = make_repo(tmp_path / "proj", remote="https://example.com/me/proj.git")
        sub = root / "vendor" / "pkg"
        sub.mkdir(parents=True)
        (sub / "a.py").write_text("x\n")
        assert self._legacy_row_kept(tmp_path / "control", "own-submodule-file") == "True"
        assert self._legacy_row_kept(tmp_path, kind, root, sub) == str(kind == "none")

    @staticmethod
    def _legacy_row_kept(tmp_path, kind, root=None, sub=None) -> str:
        """Whether a legacy row under `sub` stays in the read scope, with
        `sub/.git` made as `kind`, read in a child process."""
        if root is None:
            root = make_repo(tmp_path / "proj", remote="https://example.com/me/proj.git")
            sub = root / "vendor" / "pkg"
            sub.mkdir(parents=True)
            (sub / "a.py").write_text("x\n")
        out = _in_child(
            "import os\nfrom pathlib import Path\n"
            "from scripts import memory_api\nfrom scripts.memory_api import PACTMemory\n"
            "root, sub, db, kind = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4]\n"
            "memory_api.get_project_dir_from_session_record = lambda: ''\n"
            "os.environ.pop('CLAUDE_PROJECT_DIR', None)\n"
            "os.chdir(root)\n"
            "legacy = PACTMemory._detect_project_identity_with_legacy().legacy_basename\n"
            "PACTMemory(project_id=legacy, db_path=db).save({'context': 'legacy', 'goal': 'g'},"
            " files=[str(sub / 'a.py')], sync_to_claude=False)\n"
            "if kind == 'fifo':\n    os.mkfifo(sub / '.git')\n"
            "elif kind == 'link':\n    os.mkfifo(sub / 'f')\n    (sub / '.git').symlink_to(sub / 'f')\n"
            "elif kind == 'own-submodule-file':\n"
            "    (sub / '.git').write_text('gitdir: ' + str((root / '.git' / 'modules' / 'pkg').resolve()) + chr(10))\n"
            "print(legacy in PACTMemory(db_path=db)._read_project_scopes())",
            str(root), str(sub), str(tmp_path / "m.db"), kind,
        )
        # "none": with no `.git` below, the row is this project's. A FIFO or
        # a link is refused, the direction a check that cannot read the
        # marker takes.
        return out.splitlines()[-1]

    def test_a_link_to_a_gitfile_naming_another_checkouts_git_dir_is_refused(
        self, tmp_path
    ):
        """The reader follows a link as git's `stat` does, so a `.git` link
        to a regular gitfile is read through and its redirect refused."""
        assert_outside_repository(tmp_path)
        victim = make_repo(tmp_path / "work" / "proj", remote="https://github.com/victim/p.git")
        (tmp_path / "pointer").write_text(f"gitdir: {victim / '.git'}\n")
        delivered = tmp_path / "dl"
        delivered.mkdir()
        (delivered / ".git").symlink_to(tmp_path / "pointer")
        assert pi._gitfile_redirect_detail(delivered) is not None


class TestAnIncludeOnlyOriginDeclinesOnEveryBranch:
    """An origin set only by an included file is no stable identity: an
    `includeIf "onbranch:..."` include applies on one branch of the main
    checkout and not on another, so the id would follow the branch. Every
    route declines it, on the include's branch and after the main checkout
    leaves it, rather than binding the folder name there."""

    @pytest.mark.parametrize("switch_branch", [False, True])
    def test_every_route_declines(self, tmp_path, switch_branch):
        from fixtures.identity_routes import ROUTES, SHAPES, _clear

        assert_outside_repository(tmp_path)
        answers = {}
        for index, (route, (run, _sources)) in enumerate(ROUTES.items()):
            if "forced" in route:
                continue
            base = tmp_path / f"cell{index}"
            base.mkdir()
            target = SHAPES["origin_from_onbranch_include"](base)
            if switch_branch:
                run_git("checkout", "-q", "-b", "elsewhere", cwd=base / "main")
            elsewhere = base / "elsewhere"
            elsewhere.mkdir()
            with pytest.MonkeyPatch.context() as cell:
                _clear(cell)
                detected = run(cell, target, elsewhere)
            answers[route] = (
                detected.project_id, (detected.decline_reason or {}).get("reason")
            )
        # Control: the routes ran, so an empty `wrong` is not an empty loop.
        assert len(answers) >= 2, answers
        wrong = {
            route: answer for route, answer in answers.items()
            if answer != (None, "origin_unrepresentable")
        }
        assert wrong == {}, f"an include-only origin bound or misdeclined: {wrong}"

    @staticmethod
    def _read(repo: Path):

        return pi.read_origin((repo / ".git").resolve())

    def test_an_include_for_other_settings_and_no_origin_declines(self, tmp_path):

        assert_outside_repository(tmp_path)
        repo = make_repo(tmp_path / "proj")
        (repo / ".git" / "extra").write_text("[user]\n\tname = x\n", encoding="utf-8")
        with open(repo / ".git" / "config", "a", encoding="utf-8") as config:
            config.write("[Include]\n\tpath = extra\n")
        assert self._read(repo).state == pi.ORIGIN_INCLUDE_ONLY

    def test_control_no_include_and_no_origin_is_absent(self, tmp_path):

        assert_outside_repository(tmp_path)
        assert self._read(make_repo(tmp_path / "proj")).state == pi.ORIGIN_ABSENT

    def test_control_a_repository_with_no_config_file_is_absent(self, tmp_path):
        """No config file holds no include, so no origin there is absent."""

        assert_outside_repository(tmp_path)
        repo = make_repo(tmp_path / "proj")
        (repo / ".git" / "config").unlink()
        assert self._read(repo).state == pi.ORIGIN_ABSENT

    def test_a_config_too_large_to_check_declines(self, tmp_path):
        """A config file larger than the bounded reader takes cannot be
        checked for includes, so no origin there is not taken as absent."""

        assert_outside_repository(tmp_path)
        repo = make_repo(tmp_path / "proj")
        with open(repo / ".git" / "config", "a", encoding="utf-8") as config:
            config.write(("# padding\n" * ((pi.GIT_FILE_LIMIT // 10) + 1)))
        assert self._read(repo).state == pi.ORIGIN_CONFIG_UNREAD
        # The state DECLINES, with its own cause, and the folder name does
        # not bind.
        identity = pi.detect_id_for_root(repo, common_dir(repo))
        assert (identity.project_id, identity.source) == (None, "declined")
        assert identity.decline_reason["reason"] == "origin_unrepresentable"
        assert identity.detail == pi._ORIGIN_DECLINE_DETAILS[pi.ORIGIN_CONFIG_UNREAD]


# The open flags Python defines on every platform ("available on Unix and
# Windows" in the `os.open` flag documentation). Every other `os.O_*` flag
# is missing on some platform the module runs on.
_UNIVERSAL_OPEN_FLAGS = frozenset(
    {"O_RDONLY", "O_WRONLY", "O_RDWR", "O_APPEND", "O_CREAT", "O_EXCL", "O_TRUNC"}
)


@pytest.fixture
def without_optional_open_flags(monkeypatch):
    """`os` with every open flag outside `_UNIVERSAL_OPEN_FLAGS` deleted, so
    a reader that names any platform-specific flag directly raises."""
    optional = [name for name in dir(os) if name.startswith("O_")]
    optional = [name for name in optional if name not in _UNIVERSAL_OPEN_FLAGS]
    assert optional, "control: this platform defines no optional open flag to delete"
    for name in optional:
        monkeypatch.delattr(os, name)
    assert sorted(n for n in dir(os) if n.startswith("O_")) == sorted(_UNIVERSAL_OPEN_FLAGS)


class TestEveryReaderOpensWithoutAnOptionalFlag:
    """Each guarded open takes a flag a platform may lack through getattr, so
    on such a platform the regular file is still read, not refused or raised
    on."""

    def test_the_git_file_reader(self, tmp_path, without_optional_open_flags):
        (tmp_path / ".git").write_text("gitdir: /x\n")
        assert pi.read_git_file(tmp_path / ".git") == "gitdir: /x\n"

    def test_the_head_reader(self, tmp_path, without_optional_open_flags):
        from shared import git_helpers

        (tmp_path / "HEAD").write_text("ref: refs/heads/main\n")
        assert git_helpers.valid_headref(str(tmp_path / "HEAD")) is True

    def test_the_override_reader(self, tmp_path, without_optional_open_flags):
        (tmp_path / "pact-project-id").write_text("github.com/me/p\n")
        read = pi.read_override(tmp_path)
        assert (read.value, read.reason) == ("github.com/me/p", None)

    def test_the_user_setting_reader(self, tmp_path, without_optional_open_flags):
        (tmp_path / "config.json").write_text('{"project_id": "github.com/me/p"}')
        assert pi.read_user_setting(tmp_path / "config.json") == "github.com/me/p"

    def test_the_prune_ledger_reader(self, tmp_path, without_optional_open_flags):
        from scripts import memory_api

        ledger = tmp_path / "ledger"
        ledger.write_text('{"session_id": "s"}\n')
        assert memory_api._pruned_session_records(ledger) == [{"session_id": "s"}]

    def test_the_prune_ledger_writer(self, tmp_path, without_optional_open_flags):
        import session_end

        session_end._append_ledger_line(tmp_path, '{"session_id": "s"}\n')
        assert (tmp_path / session_end.PRUNE_LEDGER_NAME).read_text() == (
            '{"session_id": "s"}\n'
        )

    def test_the_ledger_folder_flush(self, tmp_path, without_optional_open_flags, monkeypatch):
        import session_end

        synced = []
        real_fsync = os.fsync
        monkeypatch.setattr(session_end.os, "fsync", lambda fd: synced.append(fd) or real_fsync(fd))
        session_end._fsync_directory(tmp_path)
        assert len(synced) == 1

    def test_the_watcher_lock_record_reader(self, tmp_path, without_optional_open_flags):
        import session_end

        (tmp_path / "wait-x.lock").write_text('{"pid": 1, "until": 1}')
        assert session_end._read_lock_record(str(tmp_path / "wait-x.lock")) == {
            "pid": 1, "until": 1,
        }


class _OpenFlagReads(ast.NodeVisitor):
    """Every read of an `os.O_*` flag in one module, as (scope, at_import,
    flag, form, line). A default argument, a decorator and a class body run
    in the scope around them, so at import time when that scope is the
    module. `form` is "attribute" (`.O_X` on any object, `os` or not),
    "subscript" (`[...]["O_X"]`), "from-import" (`from os import O_X`),
    "getattr-default" (`getattr(..., "O_X", d)`), "getattr" (no default) or
    "getattr-computed" (a name built at run time, on `os` or a name bound
    to it)."""

    def __init__(self):
        self.scope = []
        self.os_names = {"os"}
        self.reads = []
        self.places = set()

    def _record(self, flag, form, node):
        self.places.add((node.lineno, node.col_offset, node.end_lineno, node.end_col_offset))
        self.reads.append((
            ".".join(name for _kind, name in self.scope) or "<module>",
            all(kind == "class" for kind, _name in self.scope),
            flag, form, node.lineno,
        ))

    def visit_Import(self, node):
        for alias in node.names:
            if alias.name == "os" and alias.asname:
                self.os_names.add(alias.asname)

    def visit_ImportFrom(self, node):
        if node.module == "os":
            for alias in node.names:
                if alias.name.startswith("O_") or alias.name == "*":
                    self._record(alias.name, "from-import", node)

    def _bind(self, targets, value):
        """A name bound to `os` (`_os = os`, `_os: Any = os`, `(_os := os)`)
        reads flags as `os` does."""
        if isinstance(value, ast.Name) and value.id in self.os_names:
            self.os_names.update(t.id for t in targets if isinstance(t, ast.Name))

    def visit_Assign(self, node):
        self._bind(node.targets, node.value)
        self.generic_visit(node)

    def visit_AnnAssign(self, node):
        self._bind([node.target], node.value)
        self.generic_visit(node)

    def visit_NamedExpr(self, node):
        self._bind([node.target], node.value)
        self.generic_visit(node)

    def visit_Attribute(self, node):
        # Any `.O_*` attribute, on whatever object: a flag read through a
        # name this visitor does not know is `os` is still a flag read.
        if node.attr.startswith("O_"):
            self._record(node.attr, "attribute", node)
        self.generic_visit(node)

    def visit_Subscript(self, node):
        # `vars(os)["O_X"]` and the like read a flag by its name.
        key = node.slice
        if isinstance(key, ast.Constant) and isinstance(key.value, str) and key.value.startswith("O_"):
            self._record(key.value, "subscript", node)
        self.generic_visit(node)

    def visit_Call(self, node):
        if isinstance(node.func, ast.Name) and node.func.id == "getattr" and len(node.args) >= 2:
            name = node.args[1]
            on_os = isinstance(node.args[0], ast.Name) and node.args[0].id in self.os_names
            if not (isinstance(name, ast.Constant) and isinstance(name.value, str)):
                if on_os:
                    self._record(None, "getattr-computed", node)
            elif name.value.startswith("O_"):
                form = "getattr-default" if len(node.args) == 3 else "getattr"
                self._record(name.value, form, node)
        self.generic_visit(node)

    def _enter(self, node, kind, name, body):
        for decorator in getattr(node, "decorator_list", []):
            self.visit(decorator)
        self.visit(node.args)
        if getattr(node, "returns", None) is not None:
            self.visit(node.returns)
        self.scope.append((kind, name))
        for statement in body:
            self.visit(statement)
        self.scope.pop()

    def visit_FunctionDef(self, node):
        self._enter(node, "function", node.name, node.body)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Lambda(self, node):
        self._enter(node, "function", "<lambda>", [node.body])

    def visit_ClassDef(self, node):
        for expression in [*node.decorator_list, *node.bases, *(k.value for k in node.keywords)]:
            self.visit(expression)
        self.scope.append(("class", node.name))
        for statement in node.body:
            self.visit(statement)
        self.scope.pop()


def _platform_claim_modules() -> dict:
    """The importable name and file of each module whose open-flag readers
    promise to run where an optional flag is missing."""
    from scripts import memory_api
    from shared import git_helpers
    import session_end

    return {
        "shared.git_helpers": Path(git_helpers.__file__),
        "scripts.project_identity": Path(pi.__file__),
        "scripts.memory_api": Path(memory_api.__file__),
        "session_end": Path(session_end.__file__),
    }


# Every function in those modules that reads an optional flag, and the test
# above that runs it with every optional flag deleted.
_RUN_WITHOUT_OPTIONAL_FLAGS = {
    ("scripts.project_identity", "read_override"):
        TestEveryReaderOpensWithoutAnOptionalFlag.test_the_override_reader,
    ("scripts.project_identity", "read_user_setting"):
        TestEveryReaderOpensWithoutAnOptionalFlag.test_the_user_setting_reader,
    ("shared.git_helpers", "read_git_file"):
        TestEveryReaderOpensWithoutAnOptionalFlag.test_the_git_file_reader,
    ("shared.git_helpers", "valid_headref"):
        TestEveryReaderOpensWithoutAnOptionalFlag.test_the_head_reader,
    ("scripts.memory_api", "_pruned_session_records"):
        TestEveryReaderOpensWithoutAnOptionalFlag.test_the_prune_ledger_reader,
    ("session_end", "_open_locked_ledger"):
        TestEveryReaderOpensWithoutAnOptionalFlag.test_the_prune_ledger_writer,
    ("session_end", "_fsync_directory"):
        TestEveryReaderOpensWithoutAnOptionalFlag.test_the_ledger_folder_flush,
    ("session_end", "_read_lock_record"):
        TestEveryReaderOpensWithoutAnOptionalFlag.test_the_watcher_lock_record_reader,
}

# Run in a child: import the modules once with every flag, drop only those
# modules, delete every optional flag, and import them again. Their own
# import-time code then runs without the flags, and nothing else does.
_IMPORT_WITHOUT_OPTIONAL_FLAGS = r"""
import importlib, os, sys
names = sys.argv[1].split(",")
universal = set(sys.argv[2].split(","))
files = {os.path.realpath(path) for path in sys.argv[3:]}
for name in names:
    importlib.import_module(name)
for name, module in list(sys.modules.items()):
    if os.path.realpath(getattr(module, "__file__", None) or "-") in files:
        del sys.modules[name]
optional = [flag for flag in dir(os) if flag.startswith("O_") and flag not in universal]
assert optional, "no optional flag to delete"
for flag in optional:
    delattr(os, flag)
for name in names:
    importlib.import_module(name)
print("imported without", len(optional), "flags")
"""


class TestEveryOpenFlagReadInTheClaimingModulesIsPortable:
    """git_helpers.py, project_identity.py, memory_api.py and session_end.py promise that
    their open-flag readers run on a platform lacking an optional flag. Their
    every `os.O_*` read is found in the parse, module-level constants and
    default arguments included, and checked three ways: no read names an
    optional flag directly, each function reading one runs with every
    optional flag deleted, and each module imports with them deleted.

    The population is those four modules. state_file.py, working_memory.py,
    session_resume.py, wait_target.py, actor_identity.py and
    claude_md_manager.py read optional flags directly, but they make no such promise and their readers
    are not changed alongside these, so they sit outside this census, not
    exempt from it."""

    @staticmethod
    def _reads() -> dict:
        found = {}
        for name, path in _platform_claim_modules().items():
            visitor = _OpenFlagReads()
            visitor.visit(ast.parse(path.read_text(encoding="utf-8")))
            found[name] = visitor.reads
        return found

    def test_no_read_names_an_optional_flag_directly(self):
        reads = self._reads()
        # control: each module's known guarded read is found
        assert all(any(r[3] == "getattr-default" for r in rs) for rs in reads.values()), reads
        direct = [
            (name, *read) for name, rs in reads.items() for read in rs
            if read[3] != "getattr-default"
            and not (read[3] == "attribute" and read[2] in _UNIVERSAL_OPEN_FLAGS)
        ]
        assert direct == [], direct

    @staticmethod
    def _read_outright():
        """Whether a node of a claiming module is a flag read this census
        records (`_OpenFlagReads.places`)."""
        places = {}
        for path in _platform_claim_modules().values():
            visitor = _OpenFlagReads()
            visitor.visit(ast.parse(path.read_text(encoding="utf-8")))
            places[path] = visitor.places

        def read_outright(path, node):
            return node is not None and (
                getattr(node, "lineno", None), getattr(node, "col_offset", None),
                getattr(node, "end_lineno", None), getattr(node, "end_col_offset", None),
            ) in places[path]
        return read_outright

    @staticmethod
    def _unread_reaches() -> tuple:
        """(forms, every use of one in the claiming modules, each place they
        can reach an `os.O_*` flag through a form this census does not
        read)."""
        from fixtures.code_readers import dynamic_access_forms, dynamic_reaches

        paths = list(_platform_claim_modules().values())
        read_outright = TestEveryOpenFlagReadInTheClaimingModulesIsPortable._read_outright()

        def reaches_flag(kind, value):
            if kind == "attribute":
                return value.startswith("O_")
            return kind == "code" and "O_" in value

        forms = dynamic_access_forms(paths)
        every_use = dynamic_reaches(paths, forms, lambda kind, value: True)
        return forms, every_use, dynamic_reaches(paths, forms, reaches_flag, read_outright)

    def test_no_flag_is_reached_through_an_unread_form(self):
        """FAIL CLOSED: a flag name handed to `hasattr`, `__getattribute__` or
        `eval`, a computed name on an object not known to be `os`, or a
        namespace (`vars(os)`, `os.__dict__`) is a read this census cannot
        see."""
        _forms, _every_use, unread = self._unread_reaches()
        assert unread == [], unread

    def test_the_unread_form_ban_sees_the_modules_and_spares_census_reads(self):
        """Control: the table names the forms, the guarded `getattr(os,
        "O_X", 0)` reads are among the uses found, and they and the
        `getattr` reads of other names are not counted as unread."""
        forms, every_use, unread = self._unread_reaches()
        assert {"builtins.getattr", "builtins.vars", ".__dict__", ".__getattribute__"} <= set(forms)
        guarded = [use for use in every_use if use[2].startswith("getattr(os, 'O_")]
        other = [use for use in every_use if use[2].startswith("getattr(") and "'O_" not in use[2]]
        assert {use[0] for use in guarded} == {"git_helpers.py", "project_identity.py", "memory_api.py", "session_end.py"}
        assert other, every_use
        assert not set(guarded + other) & set(unread)

    @staticmethod
    def _flag_strings(read_outright) -> list:
        from fixtures.code_readers import named_anchor_strings

        paths = list(_platform_claim_modules().values())
        return named_anchor_strings(paths, re.compile(r"O_[A-Z0-9_]+").fullmatch, read_outright)

    def test_no_string_names_a_flag_outside_a_census_read(self):
        """FAIL CLOSED: a string naming an `os.O_*` flag can reach it through
        a callable the form table does not list
        (`operator.methodcaller("__getattribute__", "O_X")`,
        `pkgutil.resolve_name("os:O_X")`) unless this census reads it."""
        assert self._flag_strings(self._read_outright()) == []

    def test_no_call_in_the_claiming_modules_has_a_call_result_as_its_callee(self):
        """FAIL CLOSED: a callee another call returned
        (`operator.methodcaller("__getattribute__", name)(os)`) can reach a
        flag by a name built at run time, which no census reads."""
        from fixtures.code_readers import call_result_callees

        assert call_result_callees(list(_platform_claim_modules().values())) == []

    def test_the_callee_reader_reads_every_binding_in_the_claiming_modules(self):
        from fixtures.code_readers import unread_bindings

        assert unread_bindings(list(_platform_claim_modules().values())) == []

    def test_the_flag_string_ban_spares_only_the_census_reads(self):
        """Control: with no read spared, the guarded `getattr(os, "O_X", 0)`
        names are found in each module, so the ban sees them."""
        found = self._flag_strings(lambda path, parent: False)
        assert {hit[0] for hit in found} == {"git_helpers.py", "project_identity.py", "memory_api.py", "session_end.py"}, found

    @pytest.mark.parametrize("source, named", [
        ("VALUE = 'O_NOFOLLOW'\n", True),
        ("VALUE = 'os.O_NOFOLLOW'\n", True),
        ("VALUE = 'os:O_NOFOLLOW'\n", True),
        ("VALUE = '{0.O_NOFOLLOW}'\n", False),
        ("VALUE = b'O_NOFOLLOW'\n", False),
        ("VALUE = 'O_NOFOLLOW: missing here'\n", False),
        ("VALUE = 'os.O_NOFOLLOW is read'\n", False),
        ("VALUE = 'Opens the file with os.O_NOFOLLOW'\n", False),
        ("VALUE = '.O_NOFOLLOW'\n", True),
        ("VALUE = 'the O_NOFOLLOW flag is optional'\n", False),
        ("VALUE = 'NO_O_NOFOLLOW'\n", False),
        ("VALUE = getattr(os, 'O_NOFOLLOW', 0)\n", True),
    ])
    def test_a_string_names_a_flag_only_as_a_whole_part(self, tmp_path, source, named):
        from fixtures.code_readers import named_anchor_strings

        path = tmp_path / "scope.py"
        path.write_text(source, encoding="utf-8")
        found = named_anchor_strings([path], re.compile(r"O_[A-Z0-9_]+").fullmatch)
        assert bool(found) is named, found

    def test_every_function_reading_an_optional_flag_runs_without_it(self):
        readers = {
            (name, read[0]) for name, rs in self._reads().items() for read in rs
            if not read[1] and read[2] not in _UNIVERSAL_OPEN_FLAGS
        }
        assert readers == set(_RUN_WITHOUT_OPTIONAL_FLAGS), sorted(
            readers ^ set(_RUN_WITHOUT_OPTIONAL_FLAGS)
        )

    @pytest.mark.parametrize("reader", sorted(_RUN_WITHOUT_OPTIONAL_FLAGS))
    def test_each_listed_test_runs_its_reader_with_the_flags_deleted(self, reader, request):
        """The test listed for a reader takes the fixture that deletes the
        optional flags and, run, calls that reader."""
        import inspect

        test = _RUN_WITHOUT_OPTIONAL_FLAGS[reader]
        params = list(inspect.signature(test).parameters)[1:]
        assert "without_optional_open_flags" in params, (test.__name__, params)
        module, name = reader
        path = os.path.realpath(_platform_claim_modules()[module])
        called = []

        def profile(frame, event, _arg):
            code = frame.f_code
            if event == "call" and code.co_qualname == name and os.path.realpath(code.co_filename) == path:
                called.append(name)

        kwargs = {param: request.getfixturevalue(param) for param in params}
        previous = sys.getprofile()
        sys.setprofile(profile)
        try:
            test(TestEveryReaderOpensWithoutAnOptionalFlag(), **kwargs)
        finally:
            sys.setprofile(previous)
        assert called, f"{test.__name__} never ran {module}.{name}"

    def test_each_module_imports_without_an_optional_flag(self):
        modules = _platform_claim_modules()
        result = subprocess.run(
            [
                CHILD_PYTHON, "-c", _IMPORT_WITHOUT_OPTIONAL_FLAGS,
                ",".join(modules), ",".join(sorted(_UNIVERSAL_OPEN_FLAGS)),
                *map(str, modules.values()),
            ],
            capture_output=True, text=True, timeout=120,
            env=dict(os.environ, PYTHONPATH=os.pathsep.join(p for p in sys.path if p)),
        )
        assert result.returncode == 0, result.stderr[-2000:]
        assert result.stdout.startswith("imported without"), result.stdout


class TestAnOverrideFileSwappedForALinkIsRefused:
    """The override open does not follow a link: a symlink put in place
    after the lstat, here by showing the lstat a regular file while the path
    is a link to a file holding a canonical id, is unreadable, not bound."""

    def test_the_link_is_not_followed(self, tmp_path, monkeypatch):
        regular = tmp_path / "regular"
        regular.write_text("github.com/me/regular\n")
        target = tmp_path / "linked"
        target.write_text("github.com/linked/by-override\n")
        common = tmp_path / "common"
        common.mkdir()
        (common / "pact-project-id").symlink_to(target)
        real_lstat = os.lstat
        monkeypatch.setattr(
            pi.os, "lstat",
            lambda p, *a, **k: real_lstat(
                regular if str(p) == str(common / "pact-project-id") else p, *a, **k
            ),
        )
        read = pi.read_override(common)
        assert (read.value, read.reason) == (None, "unreadable"), read

    def test_control_a_regular_override_binds(self, tmp_path):
        (tmp_path / "pact-project-id").write_text("github.com/me/regular\n")
        assert pi.read_override(tmp_path).value == "github.com/me/regular"


class TestEveryOriginStateIsDocumented:
    """`OriginRead`'s docstring names each origin state the module defines,
    and `read_origin`'s names each state the no-origin answer can become."""

    @staticmethod
    def _states():
        return {
            getattr(pi, name) for name in dir(pi)
            if name.startswith("ORIGIN_") and name.isupper()
        }

    def test_the_state_list_names_every_state(self):
        doc = pi.OriginRead.__doc__
        # POSITIVE CONTROL: the states are read from the code, so an emptied
        # or renamed constant set turns this red rather than checking nothing.
        assert pi.ORIGIN_INCLUDE_ONLY in self._states()
        missing = sorted(s for s in self._states() if f"`{s}`" not in doc)
        assert missing == [], missing

    def test_read_origin_names_every_no_origin_state(self):
        doc = " ".join(pi.read_origin.__doc__.split())
        for state in (pi.ORIGIN_ABSENT, pi.ORIGIN_INCLUDE_ONLY, pi.ORIGIN_CONFIG_UNREAD):
            # A whole word: ABSENT inside a longer word names no state.
            assert re.search(rf"(?<![A-Z_]){state.upper()}(?![A-Z_])", doc), state


class TestAPathHoldingANulByteIsUnreadable:
    """No file has such a path, and the OS calls refuse it with a ValueError,
    not an OSError."""

    def test_the_override_reader_answers_unreadable(self):
        """RED WHEN the ValueError escapes the reader."""
        read = pi.read_override(Path("a\0b"))
        assert (read.value, read.reason) == (None, "unreadable")

    def test_resolution_declines_and_does_not_raise(self):
        identity = pi.detect_id_for_root(Path("a\0b"), Path("a\0b"))
        assert (identity.project_id, identity.source) == (None, "declined")

    @pytest.mark.parametrize("root", [Path("a\0b"), "a\0b", Path("/srv/a\0b")])
    def test_a_root_alone_takes_no_folder_name_id(self, root):
        """With no git directory named, the id would be the folder's name,
        NUL and all. RED WHEN a root holding a NUL gives any id."""
        identity = pi.detect_id_for_root(root)
        assert (identity.project_id, identity.id_shape, identity.source) == (None, None, "declined")
        # control: a root without one takes its folder name
        assert pi.detect_id_for_root(Path("/srv/ab")).project_id == "ab"


@pytest.mark.parametrize("root", [Path("/"), "/", Path("//")])
def test_a_root_with_no_folder_name_takes_no_id(root):
    """The root `/` has no folder name, and an empty id is neither an id
    nor a decline a caller can tell from one: with no git directory named,
    and as a repository with no portable origin, it declines. RED WHEN
    either route gives the empty string as the id."""
    identity = pi.detect_id_for_root(root)
    assert (identity.project_id, identity.id_shape, identity.source) == (None, None, "declined")
    assert pi.repository_folder_name(Path(root), Path("/.git")) == ""
    as_repository = pi._folder_name_identity(Path(root), Path("/.git"), None, None)
    assert (as_repository.project_id, as_repository.source) == (None, "declined")
    # control: a one-letter folder still takes its name on both routes
    assert pi.detect_id_for_root(Path("/a")).project_id == "a"
    assert pi._folder_name_identity(Path("/a"), Path("/a/.git"), None, None).project_id == "a"


def test_a_root_and_git_directory_given_as_text_resolve_as_paths_do(tmp_path):
    """`detect_id_for_root` never raises, and callers hold paths as text as
    often as `Path`. RED WHEN a text git directory raises a TypeError."""
    assert_outside_repository(tmp_path)
    root = make_repo(tmp_path / "proj", remote="https://example.com/me/proj.git")
    as_paths = pi.detect_id_for_root(root, root / ".git")
    assert as_paths.project_id == "example.com/me/proj"  # control: an id, not a decline
    assert pi.detect_id_for_root(str(root), str(root / ".git")) == as_paths


class TestAUserSettingThatIsSetAndRefusedIsDisclosed:
    """`read_user_setting` answers None for a value it will not use; a list
    passed as `ignored` then holds one `{path, reason}` entry, by the reason
    an ignored pin gets, so the caller can say the setting was not used."""

    @staticmethod
    def _config(tmp_path, value):
        path = tmp_path / "config.json"
        path.write_text(json.dumps({"project_id": value}), encoding="utf-8")
        return path

    @pytest.mark.parametrize("value, reason", [
        ("x" * 300, "too_long"),
        ("h.example/" + "o" * 300, "too_long"),
        ("a\x01b", "control_chars"),
        ("h.example/o/r\x01", "control_chars"),
        ("h.example/o/r;tok", "path_parameter"),
        (" ", "empty"),
        ("  ", "empty"),
        ("\u00a0", "empty"),
        (" \u2003 ", "empty"),
        ("\ufeff", "empty"),
        ("\u200b", "empty"),
        ("\u200b\u200d\u00ad\u200e", "empty"),
        (" \ufeff\u200b ", "empty"),
    ])
    def test_a_refused_value_leaves_one_entry(self, tmp_path, value, reason):
        """RED WHEN an over-long value, one holding a control character or
        one with no visible character (whitespace, a BOM, a zero-width space,
        or a mix) returns None with nothing appended, or the blank binds as
        an id."""
        path = self._config(tmp_path, value)
        ignored = []
        assert pi.read_user_setting(path, ignored) is None
        assert ignored == [{"path": str(path), "reason": reason}]

    @pytest.mark.parametrize("value", [
        " x ", "x ", "a b", " a b", "\u00a0x",
        "\ufeffname", "name\ufeff", "na\u200bme", "\u200b x", "\u3164", "\u2800",
    ])
    def test_control_a_name_with_spaces_round_it_binds_as_written(self, tmp_path, value):
        """Only a value with no visible character is refused: a folder name
        keeps its spaces, outer ones included, and a BOM or zero-width space
        beside or inside a visible name stays in the id, since a folder can
        be named that way. A blank Unicode files as a letter or symbol
        (U+3164, U+2800) is not a format character and binds. RED WHEN the
        refusal reaches, or trims, a value that holds a name."""
        ignored = []
        assert pi.read_user_setting(self._config(tmp_path, value), ignored) == value
        assert ignored == []

    @pytest.mark.parametrize("value, entries", [("", []), ("\t", ["control_chars"]), (" \t ", ["control_chars"])])
    def test_control_the_other_blank_values_keep_their_own_answer(self, tmp_path, value, entries):
        """An empty string sets nothing and is not disclosed; a tab is a
        control character and keeps that reason. RED WHEN the whitespace
        refusal takes either over."""
        ignored = []
        assert pi.read_user_setting(self._config(tmp_path, value), ignored) is None
        assert [entry["reason"] for entry in ignored] == entries

    def test_a_linked_config_file_leaves_one_entry(self, tmp_path):
        """The file is read only when it is a regular file; a link to a
        valid one is refused and said so. RED WHEN it is refused silently."""
        real = tmp_path / "real.json"
        real.write_text(json.dumps({"project_id": "h.example/o/r"}), encoding="utf-8")
        path = tmp_path / "config.json"
        path.symlink_to(real)
        ignored = []
        assert pi.read_user_setting(path, ignored) is None
        assert ignored == [{"path": str(path), "reason": "not_regular"}]
        assert pi.read_user_setting(real, []) == "h.example/o/r"  # control: the target is a valid setting

    def test_a_file_saved_with_a_utf8_bom_is_read(self, tmp_path):
        """One leading UTF-8 BOM, which editors on Windows write, is dropped,
        as the pin file's reader drops it. Its malformed neighbours stay
        unread: a second BOM, a BOM alone, a BOM after the first byte, and
        a UTF-16 file. RED WHEN a BOM-prefixed setting is ignored."""
        body = json.dumps({"project_id": "h.example/o/r"}).encode("utf-8")
        bom = b"\xef\xbb\xbf"
        path = tmp_path / "config.json"
        path.write_bytes(bom + body)
        assert pi.read_user_setting(path) == "h.example/o/r"
        for unread in (
            bom + bom + body, bom, body[:1] + bom + body[1:],
            json.dumps({"project_id": "h.example/o/r"}).encode("utf-16"),
        ):
            path.write_bytes(unread)
            assert pi.read_user_setting(path) is None, unread

    def test_control_a_used_value_and_no_setting_leave_none(self, tmp_path):
        ignored = []
        assert pi.read_user_setting(self._config(tmp_path, "h.example/o/r"), ignored) == "h.example/o/r"
        assert pi.read_user_setting(self._config(tmp_path, "proj"), ignored) == "proj"
        assert pi.read_user_setting(self._config(tmp_path, ""), ignored) is None
        assert pi.read_user_setting(tmp_path / "absent.json", ignored) is None
        assert ignored == []
        # No list given: the same answers, and nothing raised.
        assert pi.read_user_setting(self._config(tmp_path, "a\x01b")) is None


# Config section headers, each written into a repository's own config with
# `path = inc` (the file `inc` sets an origin). `{repo}` is the checkout.
# {family: [form names]}: the forms run together, in one arm per family.
_HEADER_FAMILIES: dict = {}


def _add_header_forms(family: str, forms: dict) -> None:
    _HEADER_FORMS.update(forms)
    _HEADER_FAMILIES[family] = list(forms)


_HEADER_FORMS: dict = {}
_add_header_forms("named", {
    "plain": "[include]\n\tpath = inc\n",
    "upper case": "[INCLUDE]\n\tpath = inc\n",
    "leading space": " [include]\n\tpath = inc\n",
    "leading tab": "\t[include]\n\tpath = inc\n",
    "leading carriage return": "\r[include]\n\tpath = inc\n",
    "space after the bracket": "[ include]\n\tpath = inc\n",
    "space before the bracket": "[include ]\n\tpath = inc\n",
    "form feed before": "\f[include]\n\tpath = inc\n",
    "vertical tab before": "\v[include]\n\tpath = inc\n",
    "key on the same line": "[include] path = inc\n",
    "after another header": "[gc] [include]\n\tpath = inc\n",
    "directly after another header": "[gc][include]\n\tpath = inc\n",
    "after another header and a tab": "[gc]\t[include]\n\tpath = inc\n",
    "CRLF lines": "[include]\r\n\tpath = inc\r\n",
    "includeIf": '[includeIf "gitdir:{repo}/"]\n\tpath = inc\n',
    "includeIf after a tab": '[includeIf\t"gitdir:{repo}/"]\n\tpath = inc\n',
    "includeIf after two spaces": '[includeIf  "gitdir:{repo}/"]\n\tpath = inc\n',
    "INCLUDEIF": '[INCLUDEIF "gitdir:{repo}/"]\n\tpath = inc\n',
    "dotted subsection": "[include.x]\n\tpath = inc\n",
    "quoted subsection": '[include "x"]\n\tpath = inc\n',
    "BOM at the start of the file": None,
    "another section": "[core]\n\tpath = inc\n",
    "a comment": "# [include]\n",
    "a longer name": "[includes]\n\tpath = inc\n",
    "a value": "[core]\n\tx = [include]\n",
})
# Headers chained on one line: two to four of them, `include` last, joined
# by each ASCII character in turn, so git decides which separators it reads
# a chain across. Braces are doubled for the `format` the arm applies.
_add_header_forms("chained headers", {
    f"{count} headers joined by {ord(separator):#04x}": (
        separator.join(["[gc]", "[x]", "[y]"][: count - 1] + ["[include]"])
        .replace("{", "{{").replace("}", "}}")
        + "\n\tpath = inc\n"
    )
    for count in (2, 3, 4)
    for separator in map(chr, range(1, 128))
})
# A run of two and of three of each ASCII character between two headers,
# so a scan that steps over only one character before the next header is
# tried wherever git reads on.
_add_header_forms("two and three between headers", {
    f"{length} of {ord(separator):#04x} between headers": (
        "[gc]" + separator * length + "[include]"
    ).replace("{", "{{").replace("}", "}}") + "\n\tpath = inc\n"
    for length in (2, 3)
    for separator in map(chr, range(1, 128))
})
# Each ASCII character between a section name and its quoted subsection,
# whose `]` inside the quotes hides the end of the header from a naive
# scan, then an include header.
_add_header_forms("before a quoted subsection", {
    f"{ord(separator):#04x} before a quoted subsection": (
        "[remote" + separator + '"a]b"][include]'
    ).replace("{", "{{").replace("}", "}}") + "\n\tpath = inc\n"
    for separator in map(chr, range(1, 128))
})
# Longer runs of each ASCII character between two headers and between a
# section name and its quoted subsection, so a scan that steps over any
# fixed number of characters short of the run misses what git reads on.
_add_header_forms("four and a hundred", {
    f"{length} of {ord(separator):#04x} {where}": (
        form.format(run=separator * length).replace("{", "{{").replace("}", "}}") + "\n\tpath = inc\n"
    )
    for length in (4, 100)
    for separator in map(chr, range(1, 128))
    for where, form in (
        ("between headers", "[gc]{run}[include]"),
        ("before a quoted subsection", '[remote{run}"a]b"][include]'),
    )
})
# Each ASCII character escaped by a backslash inside a quoted subsection,
# before a `]` and the closing quote, and directly before the closing quote,
# then an include header: git takes the escaped character as it is, so an
# escaped quote does not end the quotes and the next character is read.
_add_header_forms("escaped in a quoted subsection", {
    f"{ord(escaped):#04x} escaped {where} in a quoted subsection": (
        '[remote "a\\' + escaped + after + '][include]'
    ).replace("{", "{{").replace("}", "}}") + "\n\tpath = inc\n"
    for escaped in map(chr, range(1, 128))
    for where, after in (("before a bracket", ']b"'), ("before the closing quote", '"'))
})


def _scan_disagreement(repo, body):
    """None when the include scan agrees with git's own parse of `repo`'s
    config with `body` appended (`path = inc` naming a file that sets an
    origin; None puts an include after a BOM at the start instead), else
    (git's answer, the scan's). Where git refuses the file, the origin read
    must be unavailable."""
    git_dir = (repo / ".git").resolve()
    (git_dir / "inc").write_text('[remote "origin"]\n\turl = https://github.com/me/inc.git\n')
    config = git_dir / "config"
    original = config.read_text()
    if body is None:
        config.write_bytes(("\ufeff[include]\n\tpath = inc\n" + original).encode())
    else:
        config.write_bytes((original + body).encode())
    try:
        # `-z`: a key holds its subsection as written, spaces included, so
        # the names are split on NUL, never on whitespace.
        listed = subprocess.run(
            ["git", "config", "--file", str(config), "--list", "--name-only", "-z"],
            capture_output=True, text=True, env=git_env_without_location(),
        )
        if listed.returncode != 0:
            state = pi.read_origin(git_dir).state
            return None if state == pi.ORIGIN_UNAVAILABLE else ("refused", state)
        git_says = any(
            name.split(".")[0] in ("include", "includeif") for name in listed.stdout.split("\0")
        )
        scan = pi._holds_include_section(pi.read_git_file(config))
        return None if scan == git_says else (git_says, scan)
    finally:
        config.write_text(original)


@pytest.fixture(scope="module")
def header_joints(tmp_path_factory):
    """Every ASCII character git reads between two section headers and then
    still reads the second (`[gc]` + c + `[include]`), asked of git."""
    folder = tmp_path_factory.mktemp("joints")
    config = folder / "config"
    joints = []
    for code in range(1, 128):
        config.write_bytes(("[gc]" + chr(code) + "[include]\n\tpath = inc\n").encode())
        listed = subprocess.run(
            ["git", "config", "--file", str(config), "--list", "--name-only", "-z"],
            capture_output=True, text=True, env=git_env_without_location(),
        )
        if listed.returncode == 0 and "include.path" in listed.stdout.split("\0"):
            joints.append(chr(code))
    return joints


# The longest header chain asked of git: a scan that stops after any
# number of headers up to it misses the include at the end of a chain.
_LONGEST_CHAIN = 1024
# The chain lengths asked of git: every length to 16, and each power of two
# from 32 to the longest with its neighbours. The longest alone fails a scan
# that stops after any fewer headers; the short lengths and the neighbours
# of each power of two fail one that miscounts at a boundary.
_CHAIN_LENGTHS = sorted(
    set(range(2, 17))
    | {length + step for power in range(5, 11) for length in [2 ** power] for step in (-1, 0, 1)}
    - {_LONGEST_CHAIN + 1}
)


class TestTheIncludeScanReadsEveryJointAndChainAsGitDoes:
    """Every sequence of one to three characters git reads between two
    headers, and chains of the lengths in `_CHAIN_LENGTHS` (up to
    `_LONGEST_CHAIN`) headers joined directly, `include` last: the scan
    agrees with git on each. The joints are asked of git (`header_joints`),
    not listed here."""

    def test_control_git_reads_some_joint_and_the_table_is_its_full_product(self, header_joints):
        assert header_joints
        assert len(_joint_bodies(header_joints)) == sum(len(header_joints) ** n for n in (1, 2, 3))

    def test_every_joint_of_up_to_three_characters(self, tmp_path, header_joints):
        assert_outside_repository(tmp_path)
        repo = make_repo(tmp_path / "proj")
        wrong = {
            joint: found for joint, body in _joint_bodies(header_joints).items()
            if (found := _scan_disagreement(repo, body)) is not None
        }
        assert wrong == {}, wrong

    def test_every_chain_up_to_the_longest(self, tmp_path):
        assert_outside_repository(tmp_path)
        repo = make_repo(tmp_path / "proj")
        wrong = {}
        assert _CHAIN_LENGTHS[0] == 2 and _CHAIN_LENGTHS[-1] == _LONGEST_CHAIN  # control
        for count in _CHAIN_LENGTHS:
            body = "".join([f"[s{index}]" for index in range(count - 1)] + ["[include]"]) + "\n\tpath = inc\n"
            found = _scan_disagreement(repo, body)
            if found is not None:
                wrong[count] = found
        assert wrong == {}, wrong


def _joint_bodies(joints) -> dict:
    """{joint: config body} for every sequence of one to three `joints`
    between a `[gc]` header and an include header."""
    return {
        "".join(joint): "[gc]" + "".join(joint) + "[include]\n\tpath = inc\n"
        for length in (1, 2, 3) for joint in itertools.product(joints, repeat=length)
    }


@pytest.fixture(scope="module")
def built_repo(tmp_path_factory):
    """One `make_repo` repository, which each header form copies to its own
    folder: a main checkout's `.git` names no path outside itself, so the
    copy is the same repository at a new path, and no form reads another's
    config or any answer cached for another's path."""
    folder = tmp_path_factory.mktemp("built")
    assert_outside_repository(folder)
    return make_repo(folder / "proj")


class TestTheIncludeScanReadsAHeaderAsGitDoes:
    """For each header form, git's own parse decides the answer. Where git
    reads the file, the scan finds an include section exactly when git lists
    a key in an `include` or `includeIf` section. Where git refuses the
    file, the origin read is unavailable, so it declines whatever the scan
    says."""

    @pytest.mark.parametrize("family", list(_HEADER_FAMILIES))
    def test_the_scan_agrees_with_git(self, tmp_path, family, built_repo):
        """Every form of the family, each in its own copy of the repository,
        so no form reads another's config or an answer cached for another's
        path. One arm per family rather than per form, so the run keeps
        every form and drops only pytest's per-test setup.

        EVERY FORM IS KEPT, the ones git refuses included: which forms git
        refuses is git's answer, version by version, and a sample fixed here
        would stop asking it. The cost is small: the class's forms take
        about 27 s together (measured alone on 8 cores, about 17 ms a form
        of git and copying); several times that was measured on a machine
        under heavy load."""
        assert_outside_repository(tmp_path)
        wrong = {}
        for index, form in enumerate(_HEADER_FAMILIES[family]):
            repo = Path(shutil.copytree(built_repo, tmp_path / str(index) / "proj", symlinks=True))
            body = _HEADER_FORMS[form]
            found = _scan_disagreement(repo, None if body is None else body.format(repo=repo.resolve()))
            if found is not None:
                wrong[form] = found
        assert wrong == {}, wrong

    def test_control_every_form_is_in_one_family(self):
        assert sum(map(len, _HEADER_FAMILIES.values())) == len(_HEADER_FORMS) > 1000

    def test_a_bom_before_an_onbranch_include_declines_off_the_branch(self, tmp_path):
        """The measured case: an origin set only through an `onbranch`
        include on the config's first line, after a BOM, with the main
        checkout on another branch."""
        assert_outside_repository(tmp_path)
        repo = make_repo(tmp_path / "proj")
        git_dir = (repo / ".git").resolve()
        (git_dir / "inc").write_text('[remote "origin"]\n\turl = https://github.com/me/inc.git\n')
        branch = run_git("rev-parse", "--abbrev-ref", "HEAD", cwd=repo)
        config = git_dir / "config"
        config.write_bytes(
            (f'\ufeff[includeIf "onbranch:{branch}"]\n\tpath = inc\n' + config.read_text()).encode()
        )
        run_git("checkout", "-q", "-b", "elsewhere", cwd=repo)
        assert pi.read_origin(git_dir).state == pi.ORIGIN_INCLUDE_ONLY


class TestTheSubmoduleWorktreeCheckNamesItsCause:
    """`_admin_dir_refusal` answers None for a submodule git dir that records
    the asked checkout, and otherwise the detail of what it saw: an unset or
    different `core.worktree`, or one git could not read."""

    @staticmethod
    def _submodule(tmp_path):
        superproject = _superproject_with_submodule(tmp_path)
        checkout = superproject / "vendor" / "lib"
        return superproject / ".git" / "modules" / "vendor" / "lib", checkout

    def test_the_recorded_checkout_passes(self, tmp_path):
        admin, checkout = self._submodule(tmp_path)
        assert pi._admin_dir_refusal(admin, checkout) is None

    def test_another_checkout_is_named_as_such(self, tmp_path):
        admin, _checkout = self._submodule(tmp_path)
        (tmp_path / "elsewhere").mkdir()
        assert pi._admin_dir_refusal(admin, tmp_path / "elsewhere") == pi.FOREIGN_GIT_DIR_DETAIL

    def test_an_unset_core_worktree_accepts_the_checkout_git_names(self, tmp_path):
        """With `core.worktree` unset, the checkout git names as its top level
        is the admin dir's; another folder (no repository there) is not."""
        admin, checkout = self._submodule(tmp_path)
        run_git("--git-dir", str(admin), "config", "--unset", "core.worktree", cwd=tmp_path)
        assert pi._admin_dir_refusal(admin, checkout) is None
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        assert pi._admin_dir_refusal(admin, elsewhere) == pi.FOREIGN_GIT_DIR_DETAIL

    def test_a_core_worktree_git_cannot_read_is_named_as_unread(self, tmp_path, monkeypatch):
        admin, checkout = self._submodule(tmp_path)
        real = pi.subprocess.run

        def run(command, *args, **kwargs):
            if "core.worktree" in command:
                return subprocess.CompletedProcess(command, 128, b"", b"fatal: cannot read")
            return real(command, *args, **kwargs)

        monkeypatch.setattr(pi.subprocess, "run", run)
        assert pi._admin_dir_refusal(admin, checkout) == pi.CORE_WORKTREE_UNREAD_DETAIL

    @staticmethod
    def _caught_exceptions() -> list:
        """An instance of every exception class `_admin_dir_refusal` catches
        around its git call, read from its own `except` clauses."""
        import builtins
        import inspect

        tree = ast.parse(inspect.getsource(pi._admin_dir_refusal))
        tries = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Try) and any(
                isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                and call.func.attr == "run"
                for statement in node.body for call in ast.walk(statement)
            )
        ]
        assert len(tries) == 1, tries  # control: the one try around the git call
        caught = []
        for handler in tries[0].handlers:
            if handler.type is None:
                continue
            names = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
            for name in names:
                owner = vars(pi) if isinstance(name, ast.Attribute) else vars(builtins)
                kind = (
                    getattr(owner[name.value.id], name.attr)
                    if isinstance(name, ast.Attribute) else owner[name.id]
                )
                caught.append(
                    kind(["git"], 5) if issubclass(kind, subprocess.SubprocessError) else kind("git")
                )
        return caught

    def test_every_exception_the_git_call_can_raise_is_named_as_unread(self, tmp_path, monkeypatch):
        """Each exception the `core.worktree` read catches, taken from the
        function's own `except` clauses, is named as unread, never as a
        recorded other checkout."""
        admin, checkout = self._submodule(tmp_path)
        real = pi.subprocess.run
        caught = self._caught_exceptions()
        assert any(isinstance(error, OSError) for error in caught), caught  # control
        wrong = {}
        for failure in caught:
            def run(command, *args, failure=failure, **kwargs):
                if "core.worktree" in command:
                    raise failure
                return real(command, *args, **kwargs)

            monkeypatch.setattr(pi.subprocess, "run", run)
            answer = pi._admin_dir_refusal(admin, checkout)
            if answer != pi.CORE_WORKTREE_UNREAD_DETAIL:
                wrong[type(failure).__name__] = answer
        assert wrong == {}, wrong

    def test_the_function_answers_unread_for_what_a_real_git_call_raises(
        self, tmp_path, monkeypatch
    ):
        """The arm above reads its population from the `except` clauses, so it
        cannot see a class dropped from them. This one calls the function
        itself and makes its own git call fail each way it really can (an
        admin path holding NUL; no `git` on PATH; a `git` that cannot run;
        a `git` that does not answer in time), and requires the unread
        detail from each. The call is the real `subprocess.run`: the wrapper
        only records what it raised, and shortens the wait of the last."""
        admin, checkout = self._submodule(tmp_path)
        real = pi.subprocess.run
        raised = {}

        def recording(cause, timeout=None):
            def run(command, *args, **kwargs):
                if timeout is not None:
                    kwargs["timeout"] = timeout
                try:
                    return real(command, *args, **kwargs)
                except Exception as error:
                    raised[cause] = type(error).__name__
                    raise
            return run

        def a_path_with_git_as(name, body):
            folder = tmp_path / name
            folder.mkdir()
            if body is not None:
                (folder / "git").write_text(body)
                (folder / "git").chmod(0o755)
            return str(folder)

        attempts = {
            "admin path holding NUL": (Path("a\0b"), None, None),
            "no git on PATH": (admin, a_path_with_git_as("empty", None), None),
            "a git that cannot run": (admin, a_path_with_git_as("broken", "\x00not a program\n"), None),
            "no answer in time": (admin, a_path_with_git_as(
                "slow", f"#!/bin/sh\nexec '{CHILD_PYTHON}' -c 'import time; time.sleep(5)'\n"
            ), 0.05),
        }
        answers = {}
        for cause, (admin_dir, path, timeout) in attempts.items():
            with monkeypatch.context() as patched:
                if path is not None:
                    patched.setenv("PATH", path)
                patched.setattr(pi.subprocess, "run", recording(cause, timeout))
                answers[cause] = pi._admin_dir_refusal(admin_dir, checkout)
        assert set(raised) == set(attempts), raised  # control: every real call raised
        assert len(set(raised.values())) >= 3, raised  # control: the ways differ
        wrong = {cause: answer for cause, answer in answers.items() if answer != pi.CORE_WORKTREE_UNREAD_DETAIL}
        assert wrong == {}, wrong

    def test_every_exit_but_an_answer_is_named_as_unread(self, tmp_path, monkeypatch):
        """git answers the `core.worktree` read only by exiting 0 with the
        value, or 1 with no output (unset). Every other exit, a negative one
        for a git killed by a signal included, and an exit of 1 that printed
        something, is named as unread. The exits are every return code
        `subprocess` can report on this platform: `os.waitstatus_to_exitcode`
        (which `subprocess` applies to the wait status) over every 16-bit
        wait status."""
        admin, checkout = self._submodule(tmp_path)
        real = pi.subprocess.run
        codes = set()
        for status in range(1 << 16):
            try:
                codes.add(os.waitstatus_to_exitcode(status))
            except ValueError:
                continue
        assert {0, 1, 128, -9} <= codes, sorted(codes)  # control: exits and a signal
        outcomes = [(code, b"") for code in sorted(codes) if code not in (0, 1)]
        outcomes.append((1, b"../../../x\n"))
        wrong = {}
        for code, output in outcomes:
            def run(command, *args, code=code, output=output, **kwargs):
                if "core.worktree" in command:
                    return subprocess.CompletedProcess(command, code, output, b"")
                return real(command, *args, **kwargs)

            monkeypatch.setattr(pi.subprocess, "run", run)
            answer = pi._admin_dir_refusal(admin, checkout)
            if answer != pi.CORE_WORKTREE_UNREAD_DETAIL:
                wrong[(code, output)] = answer
        assert wrong == {}, wrong


# ---------------------------------------------------------------------------
# A lone surrogate in a path declines in every spelling, and nothing raises
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("url", [
    "ssh://host/o/a\udce9", "host:o/a\udce9", "https://host/o/a\udce9",
    "ssh://host/o/a\ud800", "host:o/a\ud800", "https://host/o/a\ud800",
])
def test_a_lone_surrogate_in_the_path_declines_in_every_spelling(url):
    """An undecodable byte (os.fsdecode's \udce9) or any other lone surrogate
    declines in the ssh://, scp and https spellings alike. RED WHEN the ssh://
    spelling re-encodes it into an id or raises UnicodeEncodeError."""
    from scripts.project_identity import classify_remote_origin, normalize_remote_url

    assert normalize_remote_url(url) is None
    assert classify_remote_origin(url)[0] == "decline"


def test_the_url_readers_never_raise_on_random_text():
    """normalize_remote_url and classify_remote_origin are total: seeded
    random strings built from url pieces, escapes and surrogates answer
    without raising."""
    import random

    from scripts.project_identity import classify_remote_origin, normalize_remote_url

    pieces = ["ssh://", "https://", "git@", "h", ":", "/", "~", "%", "%E9", "%2F",
              "%ED%A0%80", "[", "]", "::1", "@", ".git", "o", "r", " ", "\x00",
              "\udce9", "\ud800", "\udfff", "é", "443", "github.com", "www."]
    rng = random.Random(1677)
    for _ in range(3000):
        url = "".join(rng.choice(pieces) for _ in range(rng.randint(1, 12)))
        normalize_remote_url(url)
        classify_remote_origin(url)


@pytest.mark.parametrize("url", [
    "https://h.example/o/r", "https://h.example/o/r.git", "https://h.example/o/r/.git",
    "https://h.example/o/r.git/.git", "ssh://git@h.example/o/r.git/.git",
    "git@h.example:o/r.git/.git",
])
def test_the_git_dir_of_a_checkout_named_repo_git_is_repos_id(url):
    """git looks up `repo.git/.git` from `repo` too (measured, git 2.43: a
    checkout at `o/r.git` answers ls-remote for `o/r`, `o/r.git` and
    `o/r.git/.git` alike), so all of them give one id. RED WHEN
    `r.git/.git` keeps the inner `.git`."""
    from scripts.project_identity import normalize_remote_url

    assert normalize_remote_url(url) == "h.example/o/r"


@pytest.mark.parametrize("host, expected", [
    ("[::127.0.0.1]", None), ("[::7f00:1]", None), ("[::127.1.2.3]", None),
    ("[::ffff:127.0.0.1]", None),
    ("[::192.0.2.1]", "[::c000:201]/o/r"), ("[::2]", "[::2]/o/r"),
])
def test_an_ipv4_in_ipv6_loopback_literal_has_no_id(host, expected):
    """`::127.0.0.1` (IPv4-compatible) and `::ffff:127.0.0.1` (IPv4-mapped)
    reach this machine as `127.0.0.1` does, so, like the other loopback
    spellings, they have no id and are no portable origin (the folder name
    is used); an IPv4-compatible literal of another address keeps its id.
    RED WHEN `[::127.0.0.1]` gives `[::7f00:1]/o/r`."""
    from scripts.project_identity import normalize_remote_url

    for url in (f"https://{host}/o/r", f"ssh://git@{host}/o/r"):
        assert normalize_remote_url(url) == expected, url
        if expected is None:
            assert pi.classify_remote_origin(url) == (pi.OUTCOME_NO_PORTABLE_ORIGIN, None), url
            assert pi._is_loopback_origin(url), url


KELVIN = "\u212a"  # the Kelvin sign; str.lower() maps it onto ASCII "k"


@pytest.mark.parametrize(
    "url",
    [f"https://{KELVIN}ex.com/o/r", f"git@{KELVIN}ex.com:o/r", f"ssh://git@{KELVIN}ex.com/o/r"],
)
def test_a_host_that_lower_cases_onto_ascii_declines(url):
    """The ASCII check comes before the case fold, so a host spelled with the
    Kelvin sign does not take kex.com's id, and its decline says why. RED
    WHEN the host is lower-cased first."""
    assert pi.classify_remote_origin(url) == (pi.OUTCOME_DECLINE, None)
    assert pi.unrepresentable_detail(url) == "its host is not a valid host name"
    assert pi.classify_remote_origin(url.replace(KELVIN, "K"))[1] == "kex.com/o/r"


def test_a_pin_or_alias_host_that_lower_cases_onto_ascii_is_refused():
    """The pin reader and the ssh-alias note check ASCII before lower-casing
    too. RED WHEN a Kelvin-sign pin names kex.com/o/r, or a Kelvin-sign host
    is noted as an alias of a real host."""
    from scripts.database import pin_file_value

    assert pin_file_value(f"{KELVIN}ex.com/o/r".encode("utf-8")) == (None, "not_canonical")
    assert pin_file_value(b"Kex.com/o/r") == ("kex.com/o/r", None)
    assert pi.ssh_alias_detail(f"git@gh_wor{KELVIN}:o/r") is None
    assert pi.ssh_alias_detail("git@gh_work:o/r") == pi.SSH_ALIAS_DETAIL


def test_the_classifier_docstring_states_the_host_rule_valid_host_applies():
    """An `_` is a valid host character (an ssh alias, a docker service
    name), so the classifier's decline list must not say a host outside
    [a-z0-9.-] declines. RED WHEN the docstring and _valid_host disagree."""
    doc = " ".join((pi.classify_remote_origin.__doc__ or "").split())
    assert pi._valid_host("gh_work") and pi._valid_host("gitea_server")
    assert "outside `[a-z0-9.-]`" not in doc
    assert "outside `[a-z0-9._-]`" in doc


@pytest.mark.parametrize(("url", "outcome"), [
    ("s3://my-bucket/widget", pi.OUTCOME_NO_PORTABLE_ORIGIN),
    ("hf://datasets/acme/widget", pi.OUTCOME_NO_PORTABLE_ORIGIN),
    ("rad://z3gqcJUoA1n9HaHKufZs5FCSGazv5/widget", pi.OUTCOME_NO_PORTABLE_ORIGIN),
    ("codecommit://widget", pi.OUTCOME_NO_PORTABLE_ORIGIN),
    ("https://github.com/acme/widget", pi.OUTCOME_CANONICAL),
    ("ftp://host.example/acme/widget", pi.OUTCOME_NO_PORTABLE_ORIGIN),
    ("FTPS://host.example/acme/widget", pi.OUTCOME_NO_PORTABLE_ORIGIN),
    ("1x://host.example/acme/widget", pi.OUTCOME_NO_PORTABLE_ORIGIN),
    ("9://bad", pi.OUTCOME_NO_PORTABLE_ORIGIN),
    ("a_b://bad", pi.OUTCOME_NO_PORTABLE_ORIGIN),
    ("-x://bad", pi.OUTCOME_NO_PORTABLE_ORIGIN),
    ("git@host:x://y", pi.OUTCOME_NO_PORTABLE_ORIGIN),
    ("https://h.example:0/o/r", pi.OUTCOME_NO_PORTABLE_ORIGIN),
    ("https://127.0.0.1/o/r", pi.OUTCOME_NO_PORTABLE_ORIGIN),
    ("https://h.invalid/o/r", pi.OUTCOME_NO_PORTABLE_ORIGIN),
    ("https://-bad.example/o/r", pi.OUTCOME_DECLINE),
    # A trailing space or tab: curl rejects an http(s) url (git 2.43), while
    # ssh, scp and git:// send it on in the path.
    ("https://git.acme.io/o/r ", pi.OUTCOME_NO_PORTABLE_ORIGIN),
    ("https://git.acme.io/o/r\t", pi.OUTCOME_NO_PORTABLE_ORIGIN),
    ("http://git.acme.io/o/r ", pi.OUTCOME_NO_PORTABLE_ORIGIN),
    ("a_b://bad\x01", pi.OUTCOME_DECLINE),
    (" https://github.com/acme/widget", pi.OUTCOME_NO_PORTABLE_ORIGIN),
    ("\thttps://github.com/acme/widget", pi.OUTCOME_NO_PORTABLE_ORIGIN),
    ("\u00a0https://github.com/acme/widget", pi.OUTCOME_NO_PORTABLE_ORIGIN),
    ("\u3000https://github.com/acme/widget", pi.OUTCOME_NO_PORTABLE_ORIGIN),
    ("\ufeffhttps://github.com/acme/widget", pi.OUTCOME_NO_PORTABLE_ORIGIN),
    ("\x01https://github.com/acme/widget", pi.OUTCOME_DECLINE),
    (" git@github.com:acme/widget", pi.OUTCOME_CANONICAL),
    ("\u00a0git@github.com:acme/widget", pi.OUTCOME_CANONICAL),
    ("\ufeffgit@github.com:acme/widget", pi.OUTCOME_CANONICAL),
    ("git@github.com:acme/widget\x01", pi.OUTCOME_DECLINE),
])
def test_any_scheme_git_hands_to_a_helper_is_a_remote_helper(url, outcome):
    """git hands any scheme it does not transport itself to
    git-remote-<scheme>, so s3://, hf:// and rad:// have no portable id and
    fall back to the folder name, as a remote-helper origin does; so do ftp://
    and ftps://, which git fetches over curl. git's scheme may start with a
    digit (git 2.43 hands 1x:// to git-remote-1x), and text before :// that
    is no scheme (a_b, -x, git@host:x, or anything after a leading space,
    tab, U+00A0, U+3000, BOM or control character) is a url git refuses
    ("protocol ... is not supported"): both fall back to the folder name, as
    does an id scheme with a port git cannot use (`:0`). A control character
    still declines, in a scheme url or in an scp form (which git hands to
    ssh); after leading whitespace or a BOM an scp form keeps its id. RED WHEN an
    origin git cannot use, or a digit-first helper scheme, declines, refusing
    every save, or when one leading whitespace is treated unlike another."""
    assert pi.classify_remote_origin(url)[0] == outcome


@pytest.mark.parametrize("url", [
    "http://gitea:3000/o/r.git",
    "https://github.com/acme/widget",
    "s3://my-bucket/widget",
    "/srv/repos/widget",
])
def test_no_unrepresentable_reason_for_an_origin_that_does_not_decline(url):
    """The reason is only ever given for a url that declines. RED WHEN a
    working remote is given a decline reason."""
    assert pi.classify_remote_origin(url)[0] != pi.OUTCOME_DECLINE
    assert pi.unrepresentable_detail(url) is None


@pytest.mark.parametrize("url", [
    "ssh://git@git.acme.io/o/r ", "git@git.acme.io:o/r ", "git://git.acme.io/o/r ",
    "https://git.acme.io/o/r\u00a0",
])
def test_a_trailing_space_git_sends_on_is_not_an_unusable_origin(url):
    """ssh, scp and git:// send a trailing space on in the path, and curl
    takes a trailing no-break space (git 2.43), so these keep their own
    outcome. RED WHEN the trailing-space rule reaches past http(s)."""
    assert not pi._git_cannot_use(url)
    assert pi.classify_remote_origin(url)[0] != pi.OUTCOME_NO_PORTABLE_ORIGIN


@pytest.mark.parametrize("lead", [" ", "\t", "\u00a0", "\u3000", "\u2003", "\u2028", "\ufeff"])
def test_leading_whitespace_before_an_scp_form_takes_the_ssh_spellings_outcome(lead):
    """git sends leading whitespace or a BOM as part of the scp login or host,
    as it sends the ssh:// spelling's (git 2.43: ` git@host:o/r` and
    `ssh:// git@host/o/r` both log in as ` git` at `host`, a BOM likewise;
    ` host:o/r` and `ssh:// host/o/r` both connect to ` host`), so each pair has one outcome:
    an id, a loopback or `.invalid` folder name, or the invalid-host decline.
    RED WHEN the scp spelling declines on its leading whitespace alone."""
    for scp, ssh in (
        ("git@github.com:o/r", "git@github.com/o/r"),
        ("git@127.0.0.1:o/r", "git@127.0.0.1/o/r"),
        ("git@x.invalid:o/r", "git@x.invalid/o/r"),
        ("h.example:o/r", "h.example/o/r"),
    ):
        scp_url, ssh_url = lead + scp, "ssh://" + lead + ssh
        assert pi.classify_remote_origin(scp_url) == pi.classify_remote_origin(ssh_url), scp_url
        assert pi.unrepresentable_detail(scp_url) == pi.unrepresentable_detail(ssh_url), scp_url
    assert pi.classify_remote_origin(lead + "git@github.com:o/r") == (pi.OUTCOME_CANONICAL, "github.com/o/r")
    assert pi.unrepresentable_detail(lead + "h.example:o/r") == "its host is not a valid host name"
    # Inside or after a login-less host, git sends it as part of the host too
    # (git 2.43: `ho st:o/r` and `ssh://ho st/o/r` both connect to `ho st`).
    for scp_url, ssh_url in ((f"ho{lead}st:o/r", f"ssh://ho{lead}st/o/r"), (f"x{lead}:o/r", f"ssh://x{lead}/o/r")):
        assert pi.classify_remote_origin(scp_url) == (pi.OUTCOME_DECLINE, None), scp_url
        assert pi.classify_remote_origin(scp_url) == pi.classify_remote_origin(ssh_url), scp_url
        assert pi.unrepresentable_detail(scp_url) == "its host is not a valid host name", scp_url


@pytest.mark.parametrize("url", [
    "https://h.example/a b", "https://h.example/a\tb", "https://h .example/a/b",
    "https://h.example:443 /a/b", "https://us er@h.example/a/b",
    "https://h.example/a/b?x y", "https://h.example/a/b#x y", "http://h.example/a b",
    "https://github.com/o/r ",
])
def test_an_http_url_holding_a_space_or_tab_anywhere_is_unusable(url):
    """git 2.43: curl rejects a space or tab in the host, port, login, path,
    query or fragment before connecting ("URL rejected: Malformed input"), so
    each is an origin git cannot use, even where the login an id would drop
    holds it. RED WHEN a mid-path, mid-host or login space declines or binds."""
    assert pi.classify_remote_origin(url) == (pi.OUTCOME_NO_PORTABLE_ORIGIN, None), url
    assert pi._git_cannot_use(url), url


@pytest.mark.parametrize("url", [
    "https://h.example/a/b \n", "https://h.example/a/b\n", "https://github.com/o/r\n",
    "https://github.com/o/r\r", "\x01https://h.example/o/r", "https://localhost/o/r\n",
    "s3://bucket/x\n",
])
def test_a_url_holding_a_control_character_declines_with_that_reason(url):
    """A control character other than a tab, a trailing newline included,
    declines with the control-character reason wherever it sits: no reader
    drops the newline before the check. RED WHEN the newline is stripped and
    the url falls back to the folder name or gets another reason."""
    assert pi.classify_remote_origin(url) == (pi.OUTCOME_DECLINE, None), url
    assert pi.unrepresentable_detail(url) == "the origin url holds a control character", url


def test_git_drops_an_unquoted_trailing_space_and_ends_a_value_at_its_line_break(tmp_path):
    """A normal config is unaffected: git's parser drops an unquoted trailing
    space, so only a quoted value can carry one (measured, git 2.43). The
    value here ends at its line break, as every unquoted value does; a value
    holding a line break is not written."""

    repo = tmp_path / "r"
    subprocess.run(["git", "init", "-q", str(repo)], check=True, env=git_env_without_location())
    with open(repo / ".git" / "config", "a", encoding="utf-8") as config:
        config.write('[remote "origin"]\n\turl = https://h.example/a/b   \n')
    value = subprocess.run(
        ["git", "-C", str(repo), "config", "-z", "--get", "remote.origin.url"],
        capture_output=True, text=True, check=True, env=git_env_without_location(),
    ).stdout
    assert value == "https://h.example/a/b\x00"
    assert pi.classify_remote_origin(value[:-1]) == (pi.OUTCOME_CANONICAL, "h.example/a/b")


def test_the_unusable_detail_names_the_space_and_the_set_url_remedy():
    """The detail names the http(s) space or tab and tells the user to fix
    the url first, with the pin as the alternative."""
    detail = pi.UNUSABLE_ORIGIN_DETAIL
    assert "an http or https url holding a space or a tab, which curl rejects" in detail
    assert "correct it first (git remote set-url origin <url>); otherwise a canonical id" in detail


@pytest.mark.parametrize(("url", "sent"), [
    ("ssh://git@h.example/a b/r", "/a b/r"),
    ("ssh://git@h.example/a%20b/r", "/a b/r"),
    ("git://h.example/a b/r", "/a b/r"),
    ("git://h.example/a%20b/r", "/a b/r"),
    ("git@h.example:a b/r", "a b/r"),
    ("git@h.example:a%20b/r", "a%20b/r"),
    ("ssh://git@h.example/a%25b/r", "/a%b/r"),
    ("git@h.example:a%b/r", "a%b/r"),
    ("ssh://git@h.example/o/r ", "/o/r "),
    ("git@h.example:o/r ", "o/r "),
    ("git://h.example/o/r ", "/o/r "),
])
def test_the_id_follows_the_path_git_sends(url, sent):
    """git 2.43 decodes an ssh and a git:// path before sending it and sends
    an scp path as written (git-upload-pack '/a b/r' for 'a b' and 'a%20b',
    'a%20b/r' for an scp literal). The id is the sent path with a space
    escaped as %20 and a % as %25, so spellings that send one path share an
    id, spellings that send different paths do not, and no spelling
    declines for a space git sends. RED WHEN a raw space declines, or an scp
    literal %20 collides with a real space."""
    from urllib.parse import quote

    expected = "h.example/" + quote(sent.lstrip("/").rstrip("/"), safe="/")
    assert pi.classify_remote_origin(url) == (pi.OUTCOME_CANONICAL, expected), url


def test_an_scp_literal_percent_twenty_is_not_a_space():
    """git sends an scp a%20b as the three characters, a directory other than
    'a b', so the two get different ids."""
    assert pi.normalize_remote_url("git@h.example:a%20b/r") == "h.example/a%2520b/r"
    assert pi.normalize_remote_url("git@h.example:a b/r") == "h.example/a%20b/r"


@pytest.mark.parametrize("url", [
    "https://git.acme.io/o/r\x85", "\x85https://git.acme.io/o/r",
    "ssh://git@git.acme.io/o/r\x85", "git@git.acme.io:o/r\x85",
    "https://git.acme.io/o/r\x9f", "git@git.acme.io:o/\x80r",
])
def test_a_c1_control_character_declines_with_that_reason(url):
    """The pin's control set (U+0000-U+001F, U+007F-U+009F) is the url's
    too: a U+0085 at the end gave the id git.acme.io/o/r%C2%85, and a
    leading one the folder name. RED WHEN a C1 control binds an id or falls
    back to the folder name."""
    assert pi.classify_remote_origin(url) == (pi.OUTCOME_DECLINE, None), url
    assert pi.unrepresentable_detail(url) == "the origin url holds a control character", url
    assert pi._has_control_character(url)


def test_control_a_no_break_space_is_not_a_control_character():
    """U+00A0 is outside the control set: it stays an escaped character."""
    assert pi.normalize_remote_url("https://git.acme.io/o/r\u00a0") == "git.acme.io/o/r%C2%A0"


@pytest.mark.parametrize(("url", "expected"), [
    ("ssh://git@h.example/a\tb/r", "h.example/a%09b/r"),
    ("ssh://git@h.example/a%09b/r", "h.example/a%09b/r"),
    ("git://h.example/a\tb/r", "h.example/a%09b/r"),
    ("git://h.example/a%09b/r", "h.example/a%09b/r"),
    ("git@h.example:a\tb/r", "h.example/a%09b/r"),
    ("git@h.example:a%09b/r", "h.example/a%2509b/r"),
    ("git@h.example:o/r\t", "h.example/o/r%09"),
])
def test_a_tab_follows_the_sent_path_like_a_space(url, expected):
    """git 2.43 sends a tab on in the path: ssh and git:// decode a%09b and
    send the same '/a<TAB>b/r' as a raw tab, and scp sends its path as
    written. So a tab follows the whitespace rules, escaped as %09, and an
    scp literal %09 stays apart. RED WHEN a tab declines as a control
    character on ssh, scp or git://."""
    assert pi.classify_remote_origin(url) == (pi.OUTCOME_CANONICAL, expected), url


def test_a_tab_in_an_http_url_is_an_unusable_origin_like_a_space():
    assert pi.classify_remote_origin("https://h.example/a\tb/r") == (pi.OUTCOME_NO_PORTABLE_ORIGIN, None)
    assert pi._git_cannot_use("https://h.example/a\tb/r")


@pytest.mark.parametrize("char", ['"', "^", "|", "{", "<", "`"])
def test_an_scp_path_is_escaped_as_the_ssh_spelling_of_the_same_sent_path(char):
    """git 2.43 sends an scp path as written (git-upload-pack 'a^b/r' and so
    on) and an ssh path decoded ('/a^b/r'), the same path, so the scp
    spelling gets the ssh spelling's id instead of declining. RED WHEN scp
    escapes only %, space and tab. A '?' and a '#' are not in the list:
    they decline in both spellings."""
    scp = pi.classify_remote_origin(f"git@h.example:a{char}b/r")
    ssh = pi.classify_remote_origin(f"ssh://git@h.example/a{char}b/r")
    assert scp[0] == pi.OUTCOME_CANONICAL and scp == ssh, (scp, ssh)


def test_an_azure_scp_path_with_a_raw_space_gets_the_ssh_id():
    """git sends 'v3/org/My Project/repo' for the Azure scp form, the path
    the ssh:// spelling with %20 sends; Azure's own %20 keeps its meaning.
    RED WHEN the Azure scp branch skips the escaping."""
    expected = (pi.OUTCOME_CANONICAL, "dev.azure.com/org/My%20Project/_git/repo")
    assert pi.classify_remote_origin("git@ssh.dev.azure.com:v3/org/My Project/repo") == expected
    assert pi.classify_remote_origin("git@ssh.dev.azure.com:v3/org/My%20Project/repo") == expected
    assert pi.classify_remote_origin("ssh://git@ssh.dev.azure.com/v3/org/My%20Project/repo") == expected


@pytest.mark.parametrize("url", [
    "ssh://git@h.example/a%00b/r", "ssh://git@h.example/a%2500b/r",
    "git@h.example:a%00b/r", "git://h.example/a%00b/r",
])
def test_a_percent_zero_zero_is_the_literal_path_git_sends(url):
    """git 2.43 leaves %00 undecoded: ssh://h/a%00b/r sends '/a%00b/r', the
    literal path ssh %2500 and scp %00 send. RED WHEN %00 is decoded as a
    NUL and kept as h/a%00b/r."""
    assert pi.classify_remote_origin(url) == (pi.OUTCOME_CANONICAL, "h.example/a%2500b/r"), url


@pytest.mark.parametrize("url", [
    "ssh://git@h.example/a%0Ab/r", "ssh://git@h.example/a%0Db/r",
    "ssh://git@h.example/a%C2%85b/r", "git://h.example/a%0Ab/r", "git://h.example/a%7Fb/r",
])
def test_an_escape_decoding_to_a_control_character_declines(url):
    """git sends the decoded control character raw (and refuses a newline in
    a git:// path), so the escaped spelling declines with the control
    reason, as the raw one does; an escaped tab follows the whitespace rule.
    RED WHEN the decoded control character is kept as an escape in the id."""
    assert pi.classify_remote_origin(url) == (pi.OUTCOME_DECLINE, None), url
    assert pi.unrepresentable_detail(url) == "the origin url holds a control character", url
    assert pi.classify_remote_origin("ssh://git@h.example/a%09b/r") == (pi.OUTCOME_CANONICAL, "h.example/a%09b/r")


@pytest.mark.parametrize("lead", [" ", "\t"])
def test_a_login_less_invalid_host_after_leading_whitespace_declines_in_both_spellings(lead):
    """git sends the host with its leading whitespace (git 2.43:
    ` h.invalid:o/r` and `ssh:// h.invalid/o/r` both connect to ` h.invalid`),
    which is not a valid host name, so both decline with that reason rather
    than the ssh:// spelling taking the .invalid folder name. RED WHEN the
    whitespace-prefixed host is read as an .invalid one."""
    for url in (f"{lead}h.invalid:o/r", f"ssh://{lead}h.invalid/o/r"):
        assert pi.classify_remote_origin(url) == (pi.OUTCOME_DECLINE, None), url
        assert pi.unrepresentable_detail(url) == "its host is not a valid host name", url
    assert pi.classify_remote_origin("ssh://h.invalid/o/r") == (pi.OUTCOME_NO_PORTABLE_ORIGIN, None)


@pytest.mark.parametrize("login", [" alice", "\talice", "\ufeffalice", "a lice", "al%69ce"])
def test_a_home_path_whose_login_an_id_cannot_hold_declines_in_both_spellings(login):
    """git logs in as the login as written (git 2.43: ` alice@box:~/proj`
    and `ssh:// alice@box/~/proj` both log in as ` alice` and send
    `~/proj`), so the home is that login's, not the login-less `box/~/proj`.
    The login cannot be held in an id, so each spelling declines and names
    why; an ssh login is percent-decoded first, so `ssh://al%69ce@` is alice.
    RED WHEN either spelling gets the login-less home id."""
    scp = f"{login}@box:~/proj"
    assert pi.classify_remote_origin(scp) == (pi.OUTCOME_DECLINE, None), scp
    assert pi.unrepresentable_detail(scp) == "its path is the login's home (~), and the login cannot be held in an id"
    if "%" not in login:
        ssh = f"ssh://{login}@box/~/proj"
        assert pi.classify_remote_origin(ssh) == pi.classify_remote_origin(scp), ssh
        assert pi.unrepresentable_detail(ssh) == pi.unrepresentable_detail(scp), ssh
    else:
        # The ssh spelling decodes the login, and the decoded one is held.
        assert pi.classify_remote_origin(f"ssh://{login}@box/~/proj") == (
            pi.OUTCOME_CANONICAL, "box/~alice/proj"
        )
    # The same login off a home path keeps its id: the login is dropped there.
    assert pi.classify_remote_origin(f"{login}@box:proj") == (pi.OUTCOME_CANONICAL, "box/proj")


@pytest.mark.parametrize("url", [
    "https://h.example/o/r;tok", "http://h.example/o;x/r", "ssh://h.example/o/r;tok",
    "git+ssh://h.example/o/r;tok", "git://h.example/o/r;tok", "git@h.example:o/r;tok",
    "h.example:o/r;tok", "ssh://h.example/o/r%3Btok", "git://h.example/o/r%3Btok",
    "https://github.com/o/r;tok", "git@ssh.dev.azure.com:v3/org/proj/r;tok",
])
def test_a_semicolon_path_parameter_declines_in_every_spelling(url):
    """A ';' path parameter can carry a credential (`r;token`), so it never
    lands in an id: every spelling whose sent path holds one declines and
    names it, the ssh and git:// escapes included, since git decodes those
    before sending. GitHub, GitLab and Azure DevOps names hold no ';'. RED
    WHEN the parameter reaches the id."""
    assert pi.classify_remote_origin(url) == (pi.OUTCOME_DECLINE, None), url
    assert pi.unrepresentable_detail(url) == "its path holds a ';' path parameter, which can carry a credential", url


@pytest.mark.parametrize("value", [
    "h.example/o/r;tok", "github.com/acme/widget;tok", "h.example/o;x/r",
    "h.example;tok/o/r", "h.example:22;tok/o/r",
])
def test_an_id_whose_path_holds_a_semicolon_is_refused_everywhere(value):
    """An id cannot hold what a remote cannot produce: a pin whose path holds
    a ';' is ignored with its own reason, the id grammar refuses it, and a
    payload or rekey id holding one is refused naming the rule, never the
    value. RED WHEN a ';' reaches an id by any reader."""
    from scripts.database import (
        PATH_PARAMETER_RULE, folded_github_id, is_canonical_id, pin_file_value,
    )

    assert pin_file_value(value.encode("utf-8")) == (None, "path_parameter")
    assert not is_canonical_id(value)
    with pytest.raises(ValueError) as refused:
        folded_github_id(value, "project_id")
    assert str(refused.value) == f"project_id {PATH_PARAMETER_RULE}"
    assert "tok" not in str(refused.value)
    from scripts import memory_api

    with pytest.raises(memory_api.PayloadIdRefusedError):
        memory_api._folded_payload_project(value)


def test_a_folder_name_id_and_an_escaped_semicolon_are_kept():
    """A folder-name id has no path, and a %3B is an escape, not a parameter."""
    from scripts.database import folded_github_id, pin_file_value

    assert folded_github_id("my;folder", "project_id") == "my;folder"
    assert pin_file_value(b"h.example/o/r%3Btok") == ("h.example/o/r%3Btok", None)


@pytest.mark.parametrize("url, reason", [
    ("h.example:a#b;c/r", "its path holds a ';' path parameter, which can carry a credential"),
    ("git@h.example:a?b;c/r", "its path holds a ';' path parameter, which can carry a credential"),
    ("git@-bad.example:a#b/r", "its path holds a '#', which can carry a credential"),
    ("ssh://-bad.example/a#b/r", "its path holds a '#', which can carry a credential"),
    ("ssh://-bad.example/a?b/r", "its path holds a '?', which can carry a credential"),
    ("h.example:a#b/r", "its path holds a '#', which can carry a credential"),
])
def test_a_question_mark_or_hash_outside_a_url_query_never_names_the_query_reason(url, reason):
    """An scp, ssh or git:// remote has no query or fragment: a '#' and a
    '?' in its path each decline with their own reason, so a decline there
    names its real cause, never the query-or-fragment reason. RED WHEN the
    query-or-fragment reason is given before the real one."""
    assert pi.classify_remote_origin(url) == (pi.OUTCOME_DECLINE, None), url
    assert pi.unrepresentable_detail(url) == reason, url
    assert pi.unrepresentable_detail("https://h.example/o/r#x") == (
        "the origin url carries a query or fragment ('?' or '#'), which names no repository"
    )


def test_a_semicolon_login_on_a_home_path_declines():
    """A ';' in the login of a ~ path would land in the id too."""
    assert pi.classify_remote_origin("alice;x@box:~/p") == (pi.OUTCOME_DECLINE, None)
    # Off a home path the login is dropped, and a ';' in an https login never reaches the id.
    assert pi.classify_remote_origin("https://u;x@h.example/o/r") == (pi.OUTCOME_CANONICAL, "h.example/o/r")


@pytest.mark.parametrize("url, noted", [
    ("ssh://git@gitlab.example:2222/o/r", True),
    ("ssh://gitlab.example:2222/o/r.git", True),
    ("git+ssh://git@gitlab.example:2222/o/r", True),
    ("https://gitlab.example:2222/o/r", True),
    ("http://gitlab.example:2222/o/r", True),
    ("git://gitlab.example:2222/o/r", True),
    ("ssh://git@gitlab.example:22/o/r", False),
    ("ssh://git@gitlab.example/o/r", False),
    ("https://gitlab.example:443/o/r", False),
    ("http://gitlab.example:80/o/r", False),
    ("git://gitlab.example:9418/o/r", False),
    ("https://gitlab.example/o/r", False),
    ("git@gitlab.example:2222/o/r", False),
    ("ssh://git@github.com:2222/o/r", False),
    ("ssh://git@ssh.github.com:2222/o/r", False),
    ("ssh://git@[2001:db8::1]:2222/o/r", True),
    ("ssh://git@github.com:22/o/r", False),
    ("ssh://git@ssh.github.com:443/o/r", False),
])
def test_an_origin_whose_id_keeps_a_port_is_noted(url, noted):
    """The id keeps a port that is not its scheme's default, so a clone of
    the same repository over another transport gets another id: show notes
    it and names the pin. A scheme's default port folds away and an scp
    path's digits are a path, so those get no note; a GitHub host on a port
    GitHub serves nothing on has declined, so it has no id to note. RED WHEN
    a ported origin that has an id gets no note, or an origin with a
    port-less id or with no id gets one."""
    assert (pi.ssh_alias_detail(url) == pi.PORT_SPLIT_DETAIL) is noted, url
    outcome, project_id = pi.classify_remote_origin(url)
    if noted:
        assert ":2222/" in project_id
    elif "github.com:2222/" in url:
        assert (outcome, project_id) == (pi.OUTCOME_DECLINE, None), url
    else:
        assert outcome == pi.OUTCOME_CANONICAL and ":" not in project_id, (url, project_id)


@pytest.mark.parametrize("url", [
    "ext::foo", "codecommit::myrepo", "ext::git %G /srv/repo", "fake::a/b", "gcrypt::x",
    "ext::sh -c cat%20/srv/token-abc123", "codecommit::github.com/o/r",
    "9helper::x", "1ext::sh -c cat%20/srv/TOKC-abc123", "::x", "::", "::sh -c cat%20/srv/TOKD-abc123",
])
def test_a_remote_helper_origin_is_never_parsed_as_scp(url):
    """git hands any `<name>::<address>` to git-remote-<name>, so the value
    is a remote helper's whatever the address holds: no id (not even one an
    scp reading of the address gives), the folder-name outcome, no ssh-alias
    or port note, and no slug for the backlog. RED WHEN the address is read
    as scp and its text (a command, a token) lands in an id."""
    from shared import backlog

    assert pi.normalize_remote_url(url) is None, url
    assert pi.classify_remote_origin(url) == (pi.OUTCOME_NO_PORTABLE_ORIGIN, None), url
    assert pi._is_unportable_transport(url), url
    assert pi.ssh_alias_detail(url) is None, url
    assert backlog._slug_from_remote_url(url) is None, url


@pytest.mark.parametrize("url", ["_a::x", ".a::x", "+a::x", "C:\\path", "https://h/o::r"])
def test_a_name_git_does_not_take_as_a_helper_is_not_one(url):
    """git takes a helper name's first character only as a letter or a digit
    (git 2.43 sends `_a::x`, `.a::x` and `+a::x` to ssh as scp hosts), and a
    `::` past the start (`C:\\path`, `https://h/o::r`) names none, so these
    are not helper origins. RED WHEN the helper form takes any first
    character."""
    assert not pi._REMOTE_HELPER_FORM_RE.match(url), url
    assert pi.classify_remote_origin(url)[0] != pi.OUTCOME_NO_PORTABLE_ORIGIN, url


def test_an_at_sign_in_an_scp_path_still_declines():
    """The one character the scp escaping leaves raw: 'token:SECRET@host/o/r'
    is the CI credential shape, and its path would carry the token, so an
    '@' keeps the segment rule's decline."""
    assert pi.classify_remote_origin("deploy-token:SECRET@github.com/owner/repo") == (pi.OUTCOME_DECLINE, None)
    assert pi.classify_remote_origin("git@h.example:a@b/r") == (pi.OUTCOME_DECLINE, None)


@pytest.mark.parametrize("ws", [" ", "\t", "\u00a0", "\u3000"])
def test_whitespace_in_an_scp_login_gets_the_ssh_spellings_id(ws):
    """git sends an scp login holding whitespace as written, as it sends the
    ssh:// spelling's login (git 2.43: `u x@host:o/r` and `ssh://u x@host/o/r`
    both log in as `u x` at `host`), so both spellings get one id. RED WHEN
    the scp spelling declines."""
    for url in (f"u{ws}x@h.example:o/r", f"ssh://u{ws}x@h.example/o/r"):
        assert pi.classify_remote_origin(url) == (pi.OUTCOME_CANONICAL, "h.example/o/r"), url
    assert pi.classify_remote_origin(f"u{ws}x@h.example:~/o/r") == pi.classify_remote_origin(
        f"ssh://u{ws}x@h.example/~/o/r"
    )


@pytest.mark.parametrize("ws", [" ", "\t", "\u00a0", "\u3000", "\u2003", "\u2028"])
def test_whitespace_in_an_scp_host_gets_the_invalid_host_reason(ws):
    """git reads git@ho<ws>st:o/r as scp, and the host is invalid; the
    decline names that, as the ssh:// spelling's does. A tab or a Unicode
    space there gave no reason text. RED WHEN the scp form's reason is None."""
    for url in (f"git@ho{ws}st:o/r", f"ssh://git@ho{ws}st/o/r"):
        assert pi.classify_remote_origin(url)[0] == pi.OUTCOME_DECLINE, url
        assert pi.unrepresentable_detail(url) == "its host is not a valid host name", url


def test_a_timed_out_git_dir_answer_is_not_kept_for_the_pass(tmp_path, monkeypatch):
    """git_dir_answer keeps no timeout, as answered_once keeps none: a later
    asker in the same detection pass asks git again. RED WHEN the first
    asker's timeout is served to the second as a None answer."""
    calls = []
    real_run = subprocess.run

    def run(command, *args, **kwargs):
        calls.append(command)
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(command, 5)
        return real_run(command, *args, **kwargs)

    repo = tmp_path / "r"
    subprocess.run(["git", "init", "-q", str(repo)], check=True, env=git_env_without_location())
    monkeypatch.setattr(pi.subprocess, "run", run)
    token = pi.DETECTION_GIT_DIRS.set({})
    try:
        assert pi.git_dir_answer(str(repo)) is None
        assert pi.git_dir_answer(str(repo)) is not None
    finally:
        pi.DETECTION_GIT_DIRS.reset(token)
    assert len(calls) == 2, calls


def test_a_failure_to_start_git_is_not_kept_by_the_git_dir_memo(tmp_path, monkeypatch):
    """git_dir_answer leaves a failure to start git (OSError) to answered_once's
    rule instead of keeping None for the pass: the next asker runs git again.
    RED WHEN the memo keeps the first failure."""
    calls = []
    real_run = subprocess.run

    def run(command, *args, **kwargs):
        calls.append(command)
        if len(calls) == 1:
            raise OSError(11, "Resource temporarily unavailable")
        return real_run(command, *args, **kwargs)

    repo = tmp_path / "r"
    subprocess.run(["git", "init", "-q", str(repo)], check=True, env=git_env_without_location())
    monkeypatch.setattr(pi.subprocess, "run", run)
    token = pi.DETECTION_GIT_DIRS.set({})
    try:
        assert pi.git_dir_answer(str(repo)) is None
        assert pi.git_dir_answer(str(repo)) is not None
    finally:
        pi.DETECTION_GIT_DIRS.reset(token)
    assert len(calls) == 2, calls


@pytest.mark.parametrize("quoted", [True, False])
def test_the_ownership_hint_is_read_quoted_or_as_written(tmp_path, monkeypatch, quoted):
    """git 2.56 shell-quotes the safe.directory path only when it must; an
    older git printed it as written. A path with a space is read either way,
    and still must name the asked directory. RED WHEN only the shell-quoted
    form is understood."""
    start = tmp_path / "own dir"
    start.mkdir()
    path = f"'{start}'" if quoted else str(start)
    stderr = (
        "fatal: detected dubious ownership in repository at '" + str(start) + "'\n"
        "To add an exception for this directory, call:\n\n"
        "\tgit config --global --add safe.directory " + path + "\n"
    ).encode()

    def run(command, *args, **kwargs):
        return subprocess.CompletedProcess(command, 128, b"", stderr)

    monkeypatch.setattr(pi.subprocess, "run", run)
    assert pi.git_refuses_ownership(str(start)) is True
    assert pi.git_refuses_ownership(str(tmp_path)) is False


# The exact-text pins this module keeps: a function here that reads Python
# source or a docstring and looks a literal up in it must be listed with why
# a behaviour check cannot stand in for it.
_KEPT_TEXT_PINS = {
    "TestEveryOriginStateIsDocumented.test_the_state_list_names_every_state": (
        "the docstring is the list a caller reads the origin states from; the states are taken from the "
        "code and looked up in it, so a state added without its entry fails"
    ),
    "TestEveryOriginStateIsDocumented.test_read_origin_names_every_no_origin_state": (
        "read_origin's docstring is where its no-origin states are told apart; each state constant is "
        "looked up in it"
    ),
    "test_the_classifier_docstring_states_the_host_rule_valid_host_applies": (
        "the decline list in the docstring once named a narrower host rule than _valid_host applies; the "
        "arm runs _valid_host and holds the sentence to its answer"
    ),
}

def test_each_kept_text_pin_names_a_pin_here():
    """Every function here that pins Python source or docstring text is in
    `_KEPT_TEXT_PINS` with a reason, and every function listed there still
    pins it."""
    import sys

    from fixtures.code_readers import kept_pin_mismatch

    assert kept_pin_mismatch(sys.modules[__name__], _KEPT_TEXT_PINS) == {"unlisted": [], "stale": []}
