"""What a read says about a bucket whose id differs only by letter case, and
what a save leaves unsaid.

Location: pact-plugin/tests/test_left_out_bucket_notices.py

- Only github.com paths are lower-cased in the id. On any other host two
  spellings of one remote that differ by letter case give two ids, so one
  clone's memories are not read from the other. A read names such a bucket:
  once on stderr, and in `case_variant_ids` on stdout for `list`, `search`
  and `sync`, with no rekey command. A pin joins the two.
- Only a bucket equal to this checkout's id when case is ignored is named
  so: another project on the same host is not. A bucket another notice of
  the same read already names is not named a second time, and one process
  prints the notice once however many reads it makes.
- The notice about an old folder-name bucket a read leaves out is printed by
  reads. A `save` prints none; its envelope carries the same record.

Every arm runs `skills/pact-memory/scripts/cli.py` as a child process in a
throwaway repository with its own home; the two-reads arm calls its `main`
twice in one child.
"""

from __future__ import annotations

import json
from helpers import CHILD_PYTHON
import os
import subprocess
from pathlib import Path

import pytest
from fixtures.hf_cache import assert_no_model_download, hf_cache_env
from fixtures.identity_git import assert_outside_repository, make_repo

# Every arm saves through the real CLI, which loads the embedding model.
pytestmark = pytest.mark.requires_embedding_backend

CLI = Path(__file__).resolve().parent.parent / "skills" / "pact-memory" / "scripts" / "cli.py"
UPPER, LOWER = "gitlab.com/Group/Proj", "gitlab.com/group/proj"
CASE_NOTICE = "only by letter case"
LEFT_OUT = "NOT in this read scope"
TWO_READS = (
    "import contextlib, io, json\n"
    "from scripts import cli\n"
    "seen = []\n"
    "for _ in range(2):\n"
    "    out = io.StringIO()\n"
    "    with contextlib.redirect_stdout(out):\n"
    "        try:\n"
    "            cli.main(['list'])\n"
    "        except SystemExit as exit_:\n"
    "            assert not exit_.code, exit_.code\n"
    "    seen.append(json.loads(out.getvalue()).get('case_variant_ids'))\n"
    "print(json.dumps(seen))\n"
)


def _child_env(home: Path) -> dict:
    return {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
        "PYTHONDONTWRITEBYTECODE": "1",
        # The child's embedding marker goes where this test's does, not /tmp.
        "PACT_TEST_MARKER_DIR": os.environ["PACT_TEST_MARKER_DIR"],
        # The home is new, so its model cache is empty: read the model from
        # the cache this run uses, and never from the network.
        **hf_cache_env(),
    }


@pytest.fixture
def run(tmp_path):
    """Run the CLI in a checkout, against one home shared by every checkout."""
    assert_outside_repository(tmp_path)
    home = tmp_path / "home"
    home.mkdir()

    def cli(repo: Path, *argv: str):
        result = subprocess.run(
            [CHILD_PYTHON, str(CLI), *argv],
            cwd=str(repo), env=_child_env(home), capture_output=True, text=True, timeout=180,
        )
        assert_no_model_download(home)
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


def test_another_project_on_the_same_host_is_no_case_variant(two_spellings, run, tmp_path):
    """RED WHEN every populated id of the host is listed, not only the one
    equal to this checkout's when case is ignored."""
    other = make_repo(tmp_path / "c" / "other", remote="https://gitlab.com/group/other")
    saved, _ = run(other, "save", "--no-sync", '{"context": "another project"}')
    assert saved["result"]["project_scope"]["project_id"] == "gitlab.com/group/other", saved
    envelope, err = run(two_spellings, "list")
    assert envelope["case_variant_ids"] == [{"id": UPPER, "memory_count": 1}], envelope
    assert "group/other" not in err, err


def test_a_bucket_another_notice_names_is_not_named_again(tmp_path, run):
    """A checkout whose origin spells the id one way and whose pin spells it
    the other: the origin's bucket is named by the notice that carries its
    rekey command. RED WHEN the same read names it a second time as a case
    variant."""
    repo = make_repo(tmp_path / "a" / "proj", remote="git@gitlab.com:Group/Proj.git")
    run(repo, "setup")
    run(repo, "save", "--no-sync", '{"context": "saved before the pin"}')
    common = subprocess.run(
        ["git", "rev-parse", "--git-common-dir"],
        cwd=repo, check=True, capture_output=True, text=True,
    ).stdout.strip()
    (repo / common / "pact-project-id").write_text(LOWER + "\n", encoding="utf-8")
    envelope, err = run(repo, "list")
    named = [row["id"] for row in envelope.get("earlier_ids", ())]
    hidden = (envelope.get("pin_hidden_origin") or {}).get("id")
    assert UPPER in named or hidden == UPPER, envelope  # control: it is named
    assert "case_variant_ids" not in envelope, envelope
    assert CASE_NOTICE not in err, err


def test_two_reads_in_one_process_print_the_notice_once(two_spellings, tmp_path):
    """RED WHEN each read of one process repeats the notice."""
    result = subprocess.run(
        [CHILD_PYTHON, "-c", TWO_READS],
        cwd=str(two_spellings),
        env={**_child_env(tmp_path / "home"), "PYTHONPATH": str(CLI.parent.parent)},
        capture_output=True, text=True, timeout=180,
    )
    assert result.returncode == 0, result.stderr
    assert_no_model_download(tmp_path / "home")
    expected = [{"id": UPPER, "memory_count": 1}]
    assert json.loads(result.stdout) == [expected, expected], result.stdout  # both reads found it
    assert result.stderr.count(CASE_NOTICE) == 1, result.stderr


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
