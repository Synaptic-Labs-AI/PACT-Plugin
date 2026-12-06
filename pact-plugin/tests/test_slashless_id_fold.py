"""
Location: pact-plugin/tests/test_slashless_id_fold.py
Summary: A supplied id with no '/' is a folder name, never a GitHub id, so the
         GitHub fold returns it unchanged even when it spells a GitHub host.
         A GitHub id holding a control character is refused, never cut at it,
         and one with a second ':' before its path, or a port that is not a
         number, is refused.
Used by: pytest; no files, no network.
"""

from __future__ import annotations

import pytest

from scripts.database import GITHUB_ID_RULE, folded_github_id


@pytest.mark.parametrize("value", [
    "github.com", "www.github.com", "ssh.github.com", "GitHub.com", "github.com:443",
])
def test_a_folder_named_like_a_github_host_is_kept(value):
    """RED WHEN a slash-less value is judged as a GitHub repository id."""
    assert folded_github_id(value, "project_id") == value


def test_control_a_github_id_with_a_path_is_still_folded_or_refused():
    assert folded_github_id("GitHub.com/Acme/Widget", "project_id") == "github.com/acme/widget"
    with pytest.raises(ValueError) as refused:
        folded_github_id("github.com/acme", "project_id")
    assert GITHUB_ID_RULE in str(refused.value)


@pytest.mark.parametrize("value", [
    "github.com/Acme/Widget\nx",
    "github.com/o/r\t",
    "github.com/o/r\r",
    "GitHub.com/o/r\x00x",
    "github.com/o/\udc80",
    "github.com:443/o/r\x7f",
], ids=["newline", "tab", "carriage-return", "nul", "lone-surrogate", "delete"])
def test_a_github_id_holding_a_control_character_is_refused_not_cut(value):
    """RED WHEN the fold reads the value as a pin file reads its first line
    and returns the part before the control character as the id."""
    with pytest.raises(ValueError) as refused:
        folded_github_id(value, "--to")
    message = str(refused.value)
    assert message.startswith("--to ") and "control character" in message, message
    assert value not in message


@pytest.mark.parametrize("value", [
    "github.com:22:22/a/b", "github.com:22:/a/b", "github.com::22/a/b", "github.com::/a/b",
    "www.github.com:443:443/a/b", "ssh.github.com:443:22/a/b", "GitHub.com:81:81/a/b", " github.com:22:22/a/b ",
])
def test_a_github_id_with_a_second_port_colon_is_refused(value):
    """A GitHub-host id takes one port. RED WHEN a value with a second `:`
    before its path is returned as an id, folded or as written."""
    with pytest.raises(ValueError) as refused:
        folded_github_id(value, "--to")
    message = str(refused.value)
    assert message.startswith("--to names no GitHub repository") and "second ':'" in message, message
    assert value.strip() not in message


@pytest.mark.parametrize("value", [
    "github.com:22a/a/b", "github.com:a/a/b", "github.com:Own/Repo", "GitHub.com:a/b",
    "www.github.com:x/a/b", "ssh.github.com:22a/a/b", "github.com: 22/a/b", "github.com:22 /a/b",
    "github.com:\uff12\uff12/a/b", "github.com:-1/a/b", " github.com:Own/Repo ",
])
def test_a_github_id_whose_port_is_not_a_number_is_refused(value):
    """A GitHub-host id's port is ASCII digits; `github.com:Own/Repo` is a
    userless scp-style remote typed as an id, and no session reads a bucket
    of that name. RED WHEN such a value is returned as an id, folded or as
    written."""
    with pytest.raises(ValueError) as refused:
        folded_github_id(value, "--to")
    message = str(refused.value)
    assert message.startswith("--to names no GitHub repository") and "not a port number" in message, message
    assert value.strip() not in message


@pytest.mark.parametrize("value, folded", [
    ("github.com:22/a/b", "github.com/a/b"),
    ("github.com:/a/b", "github.com/a/b"),
    ("github.com:81/a/b", "github.com:81/a/b"),
    ("github.com:81/", "github.com:81/"),
    ("gitlab.com:22a/a/b", "gitlab.com:22a/a/b"),
    ("gitlab.com:Own/Repo", "gitlab.com:Own/Repo"),
    ("github.com:22a", "github.com:22a"),
])
def test_control_a_numeric_port_or_another_host_is_answered_as_before(value, folded):
    """The neighbours of the refusal above: a numeric port (dropped when it
    is a default, kept otherwise, a value that is no canonical id on a kept
    port returned as written), a host that is not GitHub's, and a slash-less
    folder name."""
    assert folded_github_id(value, "--to") == folded


@pytest.mark.parametrize("value, folded", [
    ("github.com:22/a/b", "github.com/a/b"),
    ("github.com:/a/b", "github.com/a/b"),
    ("www.github.com:443/a/b", "github.com/a/b"),
    ("github.com:81/a/b", "github.com:81/a/b"),
    ("github.com/a/b:c", None),
    ("gitlab.com:22:22/a/b", "gitlab.com:22:22/a/b"),
    ("github.com.example:22:22/a/b", "github.com.example:22:22/a/b"),
    ("github.com:22:22", "github.com:22:22"),
])
def test_control_one_port_or_another_host_is_answered_as_before(value, folded):
    """The neighbours of the refusal above: one port (dropped when it is a
    default, kept otherwise), a `:` in the path (judged by the id rule, not
    as a port), a host that is not GitHub's, and a slash-less folder name."""
    if folded is None:
        with pytest.raises(ValueError) as refused:
            folded_github_id(value, "--to")
        assert GITHUB_ID_RULE in str(refused.value)
    else:
        assert folded_github_id(value, "--to") == folded


def test_a_folder_name_keeps_its_spaces():
    """A folder's sessions read the bucket spelled as the folder is, so a
    slash-less value is returned with its leading and trailing spaces. RED
    WHEN the fold strips a value before it knows the value holds a `/`."""
    for value in (" proj", "proj ", " my notes ", " github.com"):
        assert folded_github_id(value, "--to") == value
    # control: a value with a path is an id, and an id is stripped as a pin is
    assert folded_github_id(" GitHub.com/Acme/Widget ", "--to") == "github.com/acme/widget"
    assert folded_github_id(" h.example/o/r ", "--to") == "h.example/o/r"
    with pytest.raises(ValueError, match="only spaces"):
        folded_github_id("   ", "--to")


@pytest.mark.parametrize("value", [
    "https://github.com/o/r", "ssh://git@host/o/r.git", "file:///srv/r", "x://y",
    "git@example.com:own/repo.git", "git@github.com:Own/Repo", "u:secret@host:o/r", "@h:o/r",
])
def test_a_url_is_refused_as_a_project_id(tmp_path, value):
    """A url or an scp-style remote typed as a project id filed the row under
    that text, where no later read looks. RED WHEN a save or an update writes
    a project id holding `://`, or an `@` and then a `:` before its first
    `/`, or the refusal repeats the value (a remote can carry a credential)."""
    from scripts.database import create_memory, db_connection, get_memory, update_memory

    with db_connection(tmp_path / "store.db") as conn:
        kept = create_memory(conn, {"context": "kept", "project_id": "github.com/o/r"})
        with pytest.raises(ValueError) as on_save:
            create_memory(conn, {"context": "new", "project_id": value})
        with pytest.raises(ValueError) as on_update:
            update_memory(conn, kept, {"project_id": value})
        for refused in (on_save, on_update):
            assert "host/owner/repo" in str(refused.value) and value not in str(refused.value)
        assert get_memory(conn, kept)["project_id"] == "github.com/o/r"
        assert conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 1


@pytest.mark.parametrize("value", [
    "github.com/o/r", "widget", "a:b", "notes//2024", "h:8443/o/r",
    # Text that only resembles a remote: no rule separates these from an odd
    # folder name or an id with an odd path, so they are written.
    "git@host:repo.git", "https:/host/o/r", "//host/o/r", "https%3A%2F%2Fhost%2Fo%2Fr",
    "h:8443/o@r:x", "a@b/c:d", "h/o/git@x:y",
])
def test_control_an_id_that_is_no_url_is_still_written(tmp_path, value):
    from scripts.database import create_memory, db_connection, get_memory

    with db_connection(tmp_path / "store.db") as conn:
        saved = create_memory(conn, {"context": "new", "project_id": value})
        assert get_memory(conn, saved)["project_id"] == value
