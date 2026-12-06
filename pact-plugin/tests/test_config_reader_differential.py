"""
Location: pact-plugin/tests/test_config_reader_differential.py
Summary: A seeded randomized differential test of the git config file readers
         in scripts.database against git itself. Each generated file is read
         by `git config --file F --no-includes --list -z`, and
         `origin_url_in_config` must give git's first remote.origin.url or
         None (never another url, never a url from a file git refuses), and
         `core_bare_answer` must give git's `--type=bool` answer for core.bare
         (False when unset), and None for a file git refuses or a value git
         cannot read as a boolean.
Used by: pytest; real git, real files, no network.
"""

from __future__ import annotations

import os
import random
import subprocess

import pytest

from scripts.database import core_bare_answer, origin_url_in_config
from shared.git_helpers import git_config_bool

SEED = 1677
FILES = 2000

# Whole lines and fragments the files are built from: the grammar's pieces,
# the blanks git does and does not take, and the characters a reader can
# misread (quotes, backslashes, comment marks, brackets, NUL, BOM). The
# -2^31 spellings are what git 2.43 refuses and a newer git
# accepts; the file reader answers as git 2.43 does.
LINES = [
    '[remote "origin"]', '[core]', '[remote "upstream"]', '[remote.origin]', '[include]',
    '\turl = https://h/o/r', '\turl = https://h/o/push', '\tbare = true', '\tbare = false',
    '\tbare', '\tbare =', '\tbare = yes', '\tbare = 0', '\tbare = 2k', '\tbare = maybe',
    '[ "origin"]', '\tbare = -2147483648', '\tbare = -0x80000000', '\tbare = -2097152k',
    '\tbare = -2g', '\tbare = -2147483647', '\turl',
    # A quote adds no character before blanks, and a backslash before CRLF
    # or at the very end of the file continues the value.
    '\tbare = "" true', '\tbare = ""\t  yes', '\tbare = tr\\\r\nue', '\tbare = true\\',
    '\turl = https://h/o/r\\', '\tfetch = +refs/*:refs/*', '\tpath = x', '# c', '; c', '',
    '[core] [remote "origin"]', '[remote "origin"] url = https://h/o/r',
]
PIECES = [
    "\r", "\n", "\t", "\v", "\f", "\0", " ", '"', "\\", "#", ";", "[", "]", "=",
    "\ufeff", "remote", "origin", "url", "core", "bare", ".", "x", "https://h/o/r",
]


def _generate(rng: random.Random) -> str:
    lines = [rng.choice(LINES) for _ in range(rng.randint(1, 8))]
    text = "\n".join(lines) + rng.choice(["\n", "\r\n", ""])
    for _ in range(rng.randint(0, 4)):
        at = rng.randint(0, len(text))
        text = text[:at] + "".join(rng.choice(PIECES) for _ in range(rng.randint(1, 3))) + text[at:]
    # git skips one BOM at the start of the file and refuses a second.
    return rng.choice(["", "", "\ufeff", "\ufeff\ufeff"]) + text


def _git_env():
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
    return env


def _git_bare(config):
    """git's `--type=bool` core.bare for the one file: True or False, or
    None when git cannot read the value as a boolean."""
    result = subprocess.run(
        ["git", "config", "--file", str(config), "--no-includes", "--type=bool", "--get", "core.bare"],
        capture_output=True, env=_git_env(),
    )
    if result.returncode != 0:
        return None
    return {b"true\n": True, b"false\n": False}[result.stdout]


def _git_list(config):
    """git's entries for the one file as (name, value) pairs, or None when git
    refuses the file."""
    result = subprocess.run(
        ["git", "config", "--file", str(config), "--no-includes", "--list", "-z"],
        capture_output=True, env=_git_env(),
    )
    if result.returncode != 0:
        return None
    entries = []
    for item in result.stdout.split(b"\0")[:-1]:
        name, newline, value = item.partition(b"\n")
        entries.append((os.fsdecode(name), os.fsdecode(value) if newline else None))
    return entries


def _disagrees(common, text: str) -> bool:
    """Whether a reader gives, for this config text, an answer git does not.
    Each url the origin reader returns and git agrees with is added to
    `_URLS_READ`, so the run can show the reader answers at all."""
    common.mkdir()
    config = common / "config"
    config.write_bytes(text.encode("utf-8"))
    listed = _git_list(config)
    url = origin_url_in_config(config)
    if listed is None:
        return url is not None or core_bare_answer(str(common)) is not None
    urls = [value for name, value in listed if name == "remote.origin.url"]
    if url is not None and (not urls or url != urls[0]):
        return True
    if url is not None:
        _URLS_READ.append(url)
    bare_values = [value for name, value in listed if name == "core.bare"]
    answer = core_bare_answer(str(common))
    if answer is None and any(_git_versions_differ(value) for value in bare_values):
        # The file reader answers -2^31 as git 2.43 does (None); a newer git
        # accepts it. Either git's answer or that decline agrees.
        return False
    return answer != (_git_bare(config) if bare_values else False)


# Any value, not only the last: git checks every core.bare value, so
# 'bare = -2147483648' then 'bare = true' exits 128 on git 2.43 and is true on a newer git.
def _git_versions_differ(value) -> bool:
    """Whether git versions read this core.bare value differently: -2^31,
    which git 2.43 refuses and a newer git accepts."""
    return bool(value) and git_config_bool(value) is not None and git_config_bool(value, refuse_int_min=True) is None


_URLS_READ: list = []
# A floor under the urls the origin reader gives on the seeded files, well
# below the 69 measured with this seed, so a reader that answers None
# everywhere (which never disagrees) is caught.
URL_FLOOR = 50


def test_the_file_readers_never_give_what_git_does_not(tmp_path):
    """RED WHEN, for any generated file, the origin reader gives a url git
    does not give first, or a url from a file git refuses, or the core.bare
    reader's answer differs from git's (None for a refused file); or when
    the origin reader returns fewer than URL_FLOOR urls in the whole run."""
    _URLS_READ.clear()
    rng = random.Random(SEED)
    wrong = [text for index in range(FILES) if _disagrees(tmp_path / str(index), text := _generate(rng))]
    assert not wrong, [ascii(text) for text in wrong[:5]]
    assert len(_URLS_READ) >= URL_FLOOR, len(_URLS_READ)


# Files an earlier generator found at 10000 files under seeds 1, 99991 and
# 987654, each a backslash before CRLF or at the end of the file.
PINNED = [
    "\ufeff\tfetch = +refs/*:refs/*x\\\r\n",
    '\tbare = false\n[remote "\ufeff\torigin"]\n; \rc\n\tbare = 2k\x00url\\',
    '\ufeff[core] [remote "origin"]\n[core]\n\turl = \x0c\thttps://h=/o/r origin\\',
    # Not a found file: an earlier -2^31 the allowance must excuse on a newer git.
    "[core]\n\tbare = -2147483648\n\tbare = true\n",
]


@pytest.mark.parametrize("text", PINNED, ids=["seed-1", "seed-99991", "seed-987654", "earlier-int-min"])
def test_the_pinned_files_agree_with_git(tmp_path, text):
    """RED WHEN a file a seeded run once found the readers misreading is
    misread again."""
    assert not _disagrees(tmp_path / "pinned", text), ascii(text)


@pytest.mark.parametrize("blank", ["\t", "\r", " \t ", "\t\r"], ids=["tab", "carriage-return", "space-tab-space", "tab-carriage-return"])
def test_a_blank_inside_a_value_is_kept_as_written(tmp_path, blank):
    """RED WHEN the reader turns an unquoted tab or carriage return inside a
    value into a space. git 2.45 and later keeps each as written; an older
    git wrote a space for each, so either of those is accepted from the
    installed git, and the reader must give the newer answer."""
    from scripts.database import _git_config_entries

    kept = f"https://h/o/a{blank}b"
    text = f'[remote "origin"]\n\turl = \t{kept} \t\n'
    config = tmp_path / "config"
    config.write_bytes(text.encode("utf-8"))
    assert [(key, value) for _, key, value, _ in _git_config_entries(text)] == [("url", kept)]
    (name, git_value), = _git_list(config)
    assert name == "remote.origin.url"
    assert git_value in (kept, "https://h/o/a" + " " * len(blank) + "b"), git_value
