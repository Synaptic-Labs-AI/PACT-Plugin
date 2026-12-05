"""What a read says about a bucket whose id differs only by letter case, and
what a save leaves unsaid.

Location: pact-plugin/tests/test_left_out_bucket_notices.py

- Only github.com paths are lower-cased in the id. On any other host two
  spellings of one remote that differ by letter case give two ids, so one
  clone's memories are not read from the other. A read names such a bucket:
  once on stderr, and in `case_variant_ids` on stdout for `list`, `search`
  and `sync`, with no rekey command. A pin joins the two.
- The notice about an old folder-name bucket a read leaves out is printed by
  reads. A `save` prints none; its envelope carries the same record.

Every arm runs `skills/pact-memory/scripts/cli.py` as a child process in a
throwaway repository with its own home.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fixtures.identity_git import assert_outside_repository, make_repo

CLI = Path(__file__).resolve().parent.parent / "skills" / "pact-memory" / "scripts" / "cli.py"
UPPER, LOWER = "gitlab.com/Group/Proj", "gitlab.com/group/proj"
CASE_NOTICE = "only by letter case"
LEFT_OUT = "NOT in this read scope"


@pytest.fixture
def run(tmp_path):
    """Run the CLI in a checkout, against one home shared by every checkout."""
    assert_outside_repository(tmp_path)
    home = tmp_path / "home"
    home.mkdir()

    def cli(repo: Path, *argv: str):
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(home),
            "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        result = subprocess.run(
            [sys.executable, str(CLI), *argv],
            cwd=str(repo), env=env, capture_output=True, text=True, timeout=180,
        )
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout), result.stderr

    return cli


@pytest.fixture
def two_spellings(tmp_path, run):
    """Two clones whose origins differ only by letter case; the first holds
    one memory. Returns the second clone."""
    upper = make_repo(tmp_path / "a" / "proj", remote="git@gitlab.com:Group/Proj.git")
    lower = make_repo(tmp_path / "b" / "proj", remote="https://gitlab.com/group/proj")
    run(upper, "setup")
    saved, _ = run(upper, "save", "--no-sync", '{"context": "from the first clone"}')
    assert saved["result"]["project_scope"]["project_id"] == UPPER, saved
    return lower


@pytest.mark.parametrize("argv", [("list",), ("search", "clone")], ids=["list", "search"])
def test_a_read_names_a_bucket_that_differs_only_by_case(two_spellings, run, argv):
    """RED WHEN the read returns nothing and says nothing, names the bucket
    twice, or offers a command."""
    envelope, err = run(two_spellings, *argv)
    assert envelope["result"] == [], envelope
    assert envelope["case_variant_ids"] == [{"id": UPPER, "memory_count": 1}], envelope
    notices = [line for line in err.splitlines() if CASE_NOTICE in line]
    assert len(notices) == 1, err
    assert repr(UPPER) in notices[0] and repr(LOWER) in notices[0], notices
    assert "pact-project-id" in notices[0] and "No rekey command is offered" in notices[0]
    assert "cli.py" not in notices[0], notices


def test_a_sync_names_it_too(two_spellings, run, tmp_path):
    root = tmp_path / "claude-md-root"
    root.mkdir()
    envelope, _err = run(two_spellings, "sync", "--claude-md-root", str(root))
    assert envelope["case_variant_ids"] == [{"id": UPPER, "memory_count": 1}], envelope


def test_a_pin_joins_the_two_spellings(two_spellings, run):
    """The remedy the notice names: with the first clone's id pinned, the
    second reads its memory, and the pinned id is no case variant of itself."""
    common = subprocess.run(
        ["git", "rev-parse", "--git-common-dir"],
        cwd=two_spellings, check=True, capture_output=True, text=True,
    ).stdout.strip()
    (two_spellings / common / "pact-project-id").write_text(UPPER + "\n", encoding="utf-8")
    envelope, err = run(two_spellings, "list")
    assert [row["context"] for row in envelope["result"]] == ["from the first clone"], envelope
    assert "case_variant_ids" not in envelope and CASE_NOTICE not in err, (envelope, err)


def test_a_github_id_has_no_case_variant(tmp_path, run):
    """A github.com path is lower-cased in the id, so both spellings share
    one bucket. RED WHEN the two clones stop sharing it or a read adds the key."""
    upper = make_repo(tmp_path / "a" / "proj", remote="git@github.com:Group/Proj.git")
    lower = make_repo(tmp_path / "b" / "proj", remote="https://github.com/group/proj")
    run(upper, "setup")
    run(upper, "save", "--no-sync", '{"context": "from the first clone"}')
    envelope, err = run(lower, "list")
    assert len(envelope["result"]) == 1 and "case_variant_ids" not in envelope, envelope
    assert CASE_NOTICE not in err, err


def test_a_save_prints_no_left_out_bucket_notice(tmp_path, run):
    """A checkout whose old folder-name bucket nothing places here: a read
    prints the notice once; a save prints none and carries the record. RED
    WHEN every save repeats the notice, or the save's record is lost."""
    other = make_repo(tmp_path / "x" / "proj")
    repo = make_repo(tmp_path / "y" / "proj", remote="https://example.com/o/proj.git")
    run(other, "setup")
    run(other, "save", "--no-sync", '{"context": "a folder-name row"}')
    saved, save_err = run(repo, "save", "--no-sync", '{"context": "new"}')
    record = saved["result"]["project_scope"]["legacy_scope"]
    assert (record["candidate"], record["unproven"]) == ("proj", True), record
    assert LEFT_OUT not in save_err, save_err
    _listed, list_err = run(repo, "list")  # control: the read still says it
    assert list_err.count(LEFT_OUT) == 1, list_err
