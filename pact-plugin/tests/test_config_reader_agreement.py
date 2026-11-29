"""
Location: pact-plugin/tests/test_config_reader_agreement.py
Summary: The two readers of a repository's origin url agree with each other and
         with git. `database.origin_url_in_config` parses the config FILE with
         no git; `project_identity.read_origin` asks git for the first url in
         the repository's own config file. Over a corpus of config files, each
         reader either gives the url `git config --get-all remote.origin.url`
         gives first (read from that one file, includes off) or refuses, and
         every refusal is listed below, so a new refusal or a different url
         turns its case red.
Used by: pytest; real git, real files, no network.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from scripts import project_identity as pi
from scripts.database import origin_url_in_config

# name -> the config file's text.
CASES = {

    "plain": '[remote "origin"]\n\turl = https://h/o/r\n',
    "no_spaces": '[remote "origin"]\nurl=https://h/o/r\n',
    "header_line_key": '[remote "origin"] url = https://h/o/r\n',
    "header_line_key_no_space": '[remote "origin"]url=https://h/o/r\n',
    "header_line_comment_then_key": '[remote "origin"] # c\n\turl = https://h/o/r\n',
    "header_line_hash_comment": '[remote "origin"] url = https://h/o/r # trailing\n',
    "header_line_semicolon_comment": '[remote "origin"] url = https://h/o/r;trailing\n',
    "hash_comment_spaced": '[remote "origin"]\n\turl = https://h/o/r # note\n',
    "hash_comment_tight": '[remote "origin"]\n\turl = https://h/o/r#frag\n',
    "semicolon_comment_spaced": '[remote "origin"]\n\turl = https://h/o/r ; note\n',
    "semicolon_comment_tight": '[remote "origin"]\n\turl = https://h/o/r;note\n',
    "comment_lines_around": '# a\n; b\n[remote "origin"]\n\t# c\n\t; d\n\turl = https://h/o/r\n',
    "comment_only_value": '[remote "origin"]\n\turl = # nothing\n',
    "quoted": '[remote "origin"]\n\turl = "https://h/o/r"\n',
    "quoted_hash": '[remote "origin"]\n\turl = "https://h/o/r#frag"\n',
    "quoted_semicolon": '[remote "origin"]\n\turl = https://h/o/"r;x"\n',
    "escaped_quote": '[remote "origin"]\n\turl = https://h/o/r\\"x\n',
    "escaped_backslash": '[remote "origin"]\n\turl = https://h/o/r\\\\x\n',
    "escaped_tab": '[remote "origin"]\n\turl = https://h/o/r\\tx\n',
    "continuation": '[remote "origin"]\n\turl = https://h/o/\\\nr\n',
    "bad_escape": '[remote "origin"]\n\turl = https://h/o/r\\q\n',
    "unterminated_quote": '[remote "origin"]\n\turl = "https://h/o/r\n',
    "empty": '[remote "origin"]\n\turl =\n',
    "empty_quoted": '[remote "origin"]\n\turl = ""\n',
    "valueless": '[remote "origin"]\n\turl\n',
    "empty_after_value": '[remote "origin"]\n\turl = https://h/o/r\n\turl =\n',
    "include_before": '[include]\n\tpath = absent-file\n[remote "origin"]\n\turl = https://h/o/r\n',
    "include_after": '[remote "origin"]\n\turl = https://h/o/r\n[include]\n\tpath = absent-file\n',
    "include_if": '[includeIf "gitdir:/nowhere/"]\n\tpath = absent-file\n[remote "origin"]\n\turl = https://h/o/r\n',
    "dotted_header": '[remote.origin]\n\turl = https://h/o/r\n',
    "dotted_then_quoted_header": '[remote.origin]\n\turl = https://h/e/v\n[remote "origin"]\n\turl = https://h/o/r\n',
    "two_urls": '[remote "origin"]\n\turl = https://h/o/r\n\turl = https://h/o/push\n',
    "split_sections": '[remote "origin"]\n\turl = https://h/o/r\n[remote "other"]\n\turl = https://h/x/y\n[remote "origin"]\n\turl = https://h/o/push\n',
    "other_remote_only": '[remote "upstream"]\n\turl = https://h/o/r\n',
    "other_remote_first": '[remote "upstream"]\n\turl = https://h/x/y\n[remote "origin"]\n\turl = https://h/o/r\n',
    "crlf": '[remote "origin"]\r\n\turl = https://h/o/r\r\n',
    "crlf_comment": '[remote "origin"]\r\n\turl = https://h/o/r # note\r\n',
    "tabs": '[remote\t"origin"]\n\turl\t=\thttps://h/o/r\t\n',
    "inner_spaces": '[remote "origin"]\n\turl = https://h/o/r  x\n',
    "upper_section_and_key": '[REMOTE "origin"]\n\tURL = https://h/o/r\n',
    "upper_subsection": '[remote "ORIGIN"]\n\turl = https://h/o/r\n',
    "leading_blank_before_header": '  [remote "origin"]\n\turl = https://h/o/r\n',
    "escaped_subsection_elsewhere": '[remote "o\\\\x"]\n\turl = https://h/x/y\n[remote "origin"]\n\turl = https://h/o/r\n',
    "bom": '\ufeff[remote "origin"]\n\turl = https://h/o/r\n',
    "broken_header": '[remote "origin"\n\turl = https://h/o/r\n',
    "no_equals_junk": '[remote "origin"]\n\turl https://h/o/r\n',
    "empty_file": '',
    "include_before_with_file": '[include]\n\tpath = included\n[remote "origin"]\n\turl = https://h/o/r\n',
    # A continuation in another key's value swallows the next line.
    "continuation_in_other_key": '[remote "origin"]\n\tfetch = +refs/*:refs/* \\\n\turl = https://h/x/y\n',
    "continuation_in_prior_section": '[core]\n\tfoo = bar \\\n[remote "origin"]\n\turl = https://h/o/r\n',
    "continuation_after_origin_url": '[remote "origin"]\n\turl = https://h/o/r\n\tfetch = x \\\n\turl = https://h/o/second\n',
    "backslash_ending_comment": '[remote "origin"]\n\turl = https://h/o/r # c \\\n',
    "tab_in_url": '[remote "origin"]\n\turl = https://h/o/r\tx\n',
    "cr_in_url": '[remote "origin"]\n\turl = https://h/o/r\rx\n',
    "vtab_in_header": '[remote\v"origin"]\n\turl = https://h/o/r\n',
    "vtab_before_key": '[remote "origin"]\n\v\turl = https://h/o/r\n',
    "formfeed_line_elsewhere": '[core]\n\f\n[remote "origin"]\n\turl = https://h/o/r\n',
    "unterminated_quote_elsewhere": '[core]\n\tfoo = "bar\n[remote "origin"]\n\turl = https://h/o/r\n',
    # Several headers may share a line, and a key may follow the last one.
    "two_headers_one_line": '[core] [remote "origin"]\n\turl = https://h/o/r\n[remote "origin"]\n\turl = https://h/o/push\n',
    "three_headers_one_line": '[core][remote "upstream"] [remote "origin"]\n\turl = https://h/o/r\n',
    "key_after_second_header": '[core] [remote "origin"] url = https://h/o/r\n',
    "origin_header_then_other_header": '[remote "origin"] [core]\n\turl = https://h/x/y\n[remote "origin"]\n\turl = https://h/o/r\n',
    # git cuts a value at a NUL, as its C string is.
    "nul_in_url": '[remote "origin"]\n\turl = https://h/o/r\x00x\n',
    "key_before_any_header": 'url = https://h/x/y\n[remote "origin"]\n\turl = https://h/o/r\n',
}

# Files written beside the config, per case: an include that sets an origin
# url of its own, which neither reader may take.
EXTRA_FILES = {
    "include_before_with_file": {"included": '[remote "origin"]\n\turl = https://h/i/n\n'},
}

DB = "origin_url_in_config"
GIT = "read_origin"

# Where git gives a url and a reader gives none: the documented safe
# direction. Every one is listed, so a new refusal fails its case.
EXPECTED_REFUSALS = {
    # An empty or valueless url anywhere in the list: read_origin declines it
    # as empty_entry, and the file reader refuses it.
    "comment_only_value": {DB, GIT},
    "empty": {DB, GIT},
    "empty_quoted": {DB, GIT},
    "valueless": {DB, GIT},
    "empty_after_value": {DB, GIT},
    # The file reader does not follow quotes or backslashes.
    "quoted": {DB},
    "quoted_hash": {DB},
    "quoted_semicolon": {DB},
    "escaped_quote": {DB},
    "escaped_backslash": {DB},
    "escaped_tab": {DB},
    "continuation": {DB},
    # An include section anywhere refuses the file.
    "include_before": {DB},
    "include_after": {DB},
    "include_if": {DB},
    "include_before_with_file": {DB},
    # A header the file reader cannot read refuses the file: a dotted one or
    # an escaped subsection.
    "dotted_header": {DB},
    "dotted_then_quoted_header": {DB},
    "escaped_subsection_elsewhere": {DB},
    # A line ending in an unescaped backslash anywhere refuses the file, even
    # where git does not join it (a comment) or the url came first.
    "backslash_ending_comment": {DB},
    "continuation_after_origin_url": {DB},
    # git turns a tab or a carriage return inside a url into a space.
    "tab_in_url": {DB},
    "cr_in_url": {DB},
}


def _git_first_url(config: Path):
    """The first remote.origin.url git reads from this one file, or None when
    git sets none or refuses the file."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
    result = subprocess.run(
        ["git", "config", "--file", str(config), "--no-includes", "-z", "--get-all", "remote.origin.url"],
        capture_output=True, env=env,
    )
    if result.returncode != 0:
        assert result.returncode in (1, 128), result
        return None
    return os.fsdecode(result.stdout.split(b"\0")[0])


@pytest.mark.parametrize("name", sorted(CASES))
def test_the_config_readers_agree_with_git(tmp_path, name):
    """RED WHEN a reader gives a url git does not give first, or refuses a
    case not listed in EXPECTED_REFUSALS, or stops refusing a listed one."""
    git_dir = tmp_path / "repo.git"
    subprocess.run(["git", "init", "-q", "--bare", str(git_dir)], check=True, capture_output=True)
    config = git_dir / "config"
    with open(config, "w", encoding="utf-8", newline="") as handle:
        handle.write(CASES[name])
    for extra, text in EXTRA_FILES.get(name, {}).items():
        (git_dir / extra).write_text(text, encoding="utf-8")
    expected = _git_first_url(config)
    origin = pi.read_origin(git_dir)
    readers = {
        DB: origin_url_in_config(config),
        GIT: origin.value if origin.state == pi.ORIGIN_PRESENT else None,
    }
    if expected is None:
        assert readers == {DB: None, GIT: None}, (name, readers)
        assert name not in EXPECTED_REFUSALS, name
        return
    given = {reader: url for reader, url in readers.items() if url is not None}
    assert all(url == expected for url in given.values()), (name, expected, readers)
    assert set(readers) - set(given) == EXPECTED_REFUSALS.get(name, set()), (name, expected, readers)


def test_every_listed_refusal_names_a_case():
    assert set(EXPECTED_REFUSALS) <= set(CASES)
    assert set(EXTRA_FILES) <= set(CASES)
    assert all(refused <= {DB, GIT} and refused for refused in EXPECTED_REFUSALS.values())
