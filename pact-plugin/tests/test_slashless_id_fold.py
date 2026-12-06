"""
Location: pact-plugin/tests/test_slashless_id_fold.py
Summary: A supplied id with no '/' is a folder name, never a GitHub id, so the
         GitHub fold returns it unchanged even when it spells a GitHub host.
         A GitHub id holding a control character is refused, never cut at it,
         and one with a second ':' before its path, or a port that is not a
         number from 1 to 65535, is refused. A numeric port is judged by its
         number on every host, a bracketed host's after its ']:': leading
         zeros are dropped (before a GitHub default port folds away), and 0
         or a number over 65535 is refused. An scp-shaped value's port is not
         judged, so a save or update refuses it as a remote.
Used by: pytest; no files, no network.
"""

from __future__ import annotations

import pytest

from scripts.database import GITHUB_ID_RULE, folded_github_id, pin_file_value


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


_GITHUB_HOSTS = ("github.com", "www.github.com", "ssh.github.com", "GitHub.com")


@pytest.mark.parametrize("host", _GITHUB_HOSTS)
@pytest.mark.parametrize("port", ["022", "00022", "0443", "000443"])
def test_a_default_port_written_with_leading_zeros_folds_away(host, port):
    """A remote on port 022 is a remote on port 22, and its id has no port.
    RED WHEN the fold compares the port as text and keeps `:022` in the id."""
    assert folded_github_id(f"{host}:{port}/Own/Repo", "--to") == "github.com/own/repo"


@pytest.mark.parametrize("value, folded", [
    ("github.com:081/Own/Repo", "github.com:81/own/repo"),
    ("github.com:00081/own/repo", "github.com:81/own/repo"),
    ("GitHub.com:065535/own/repo", "github.com:65535/own/repo"),
    ("www.github.com:08443/own/repo", "www.github.com:8443/own/repo"),
    ("github.com:081/", "github.com:81/"),
])
def test_two_spellings_of_one_port_number_end_as_one_id(value, folded):
    """RED WHEN a port that is no default keeps its leading zeros, so `:81`
    and `:081` name two buckets."""
    assert folded_github_id(value, "--to") == folded
    assert folded_github_id(folded, "--to") == folded


@pytest.mark.parametrize("host", _GITHUB_HOSTS)
@pytest.mark.parametrize("port", ["0", "00", "65536", "065536", "99999999999999999999"])
def test_a_github_id_whose_port_is_no_port_number_is_refused(host, port):
    """No remote names port 0 or a port above 65535. RED WHEN such a value is
    returned as an id, with its port as written or with its zeros dropped."""
    value = f"{host}:{port}/own/repo"
    with pytest.raises(ValueError) as refused:
        folded_github_id(value, "--to")
    message = str(refused.value)
    assert message.startswith("--to names no repository") and "from 1 to 65535" in message, message
    assert value not in message


@pytest.mark.parametrize("value, folded", [
    ("h.example:081/o/r", "h.example:81/o/r"),
    ("h.example:00081/o/r", "h.example:81/o/r"),
    ("h.example:00022/Own/Repo", "h.example:22/Own/Repo"),
    ("gitlab.com:0443/a/b", "gitlab.com:443/a/b"),
    ("github.com.example:022/own/repo", "github.com.example:22/own/repo"),
    ("H.Example:065535/o/r", "H.Example:65535/o/r"),
    (" h.example:081/o/r ", "h.example:81/o/r"),
    ("h.example:081/", "h.example:81/"),
    ("h.example:081/o@r", "h.example:81/o@r"),
])
def test_another_hosts_port_is_judged_by_its_number_too(value, folded):
    """A remote on `h.example:081` gives the id `h.example:81/o/r`, so a
    supplied id does. Only the zeros go: the host's case and a scheme's
    default port stay. RED WHEN a host that is not GitHub's keeps a port's
    leading zeros, so one repository has two ids."""
    assert folded_github_id(value, "--to") == folded
    assert folded_github_id(folded, "--to") == folded


@pytest.mark.parametrize("host", ["h.example", "gitlab.com", "github.com.example"])
@pytest.mark.parametrize("port", ["0", "00", "65536", "065536", "99999999999999999999"])
def test_another_hosts_id_whose_port_is_no_port_number_is_refused(host, port):
    """RED WHEN port 0 or a port above 65535 is returned as an id on a host
    that is not GitHub's."""
    value = f"{host}:{port}/own/repo"
    with pytest.raises(ValueError) as refused:
        folded_github_id(value, "--to")
    message = str(refused.value)
    assert message.startswith("--to names no repository") and "from 1 to 65535" in message, message
    assert value not in message


@pytest.mark.parametrize("value", [
    "github.com:65535/own/repo", "github.com:1/own/repo", "github.com:10/own/repo",
    "h.example/own/repo", "h.example:/own/repo", "h.example:22/own/repo", "h.example:443/own/repo",
    "h.example:1/own/repo", "h.example:10/own/repo", "h.example:65535/own/repo",
    "h.example:022a/own/repo", "h.example:Own/Repo", "h.example:022:022/own/repo",
    "h.example:0\uff18\uff11/own/repo", ":081/own/repo", ":0/own/repo",
    "github.com:022", "github.com:0", "github.com:65536", "h.example:081", "h.example:0",
])
def test_control_the_neighbours_of_the_port_number_rule_are_kept_as_written(value):
    """The largest and smallest port and one ending in zero on any host; on a
    host that is not GitHub's, no port, an empty port, a scheme's default
    port, a port that is not ASCII digits and a second `:`; a value with
    nothing before its `:`; and a slash-less folder name are returned as
    written. A default port stays on such a host because a supplied id
    carries no scheme, so it cannot say which scheme's default applies."""
    assert folded_github_id(value, "--to") == value


def test_a_pin_keeps_a_port_that_is_no_default_and_refuses_leading_zeros():
    """A pin file holds a canonical id: one on a port that is no default is
    read as written, and one whose port has leading zeros is refused, so the
    id the fold gives for `:081` is one a pin can hold. RED WHEN the fold's
    answer for a zero-padded port is a value the pin reader refuses."""
    assert pin_file_value(b"github.com:81/own/repo") == ("github.com:81/own/repo", None)
    assert pin_file_value(b"github.com:081/own/repo") == (None, "not_canonical")
    folded = folded_github_id("github.com:081/own/repo", "--to")
    assert pin_file_value(folded.encode()) == (folded, None)


def test_a_pin_on_another_host_follows_the_same_port_rule():
    """A pin on a host that is not GitHub's is read as written on a port
    without leading zeros and refused with them or with port 0, so the fold's
    answer for `h.example:081` is one a pin can hold. RED WHEN the fold
    returns a value for such a host that the pin reader refuses."""
    assert pin_file_value(b"h.example:81/own/repo") == ("h.example:81/own/repo", None)
    assert pin_file_value(b"h.example:081/own/repo") == (None, "not_canonical")
    assert pin_file_value(b"h.example:0/own/repo") == (None, "not_canonical")
    folded = folded_github_id("h.example:081/own/repo", "--to")
    assert pin_file_value(folded.encode()) == (folded, None)


@pytest.mark.parametrize("value, folded", [
    ("www.github.com:443/a/b", "github.com/a/b"),
    ("github.com/a/b:c", None),
    ("gitlab.com:22:22/a/b", "gitlab.com:22:22/a/b"),
    ("github.com.example:22:22/a/b", "github.com.example:22:22/a/b"),
    ("github.com:22:22", "github.com:22:22"),
])
def test_control_one_port_or_another_host_is_answered_as_before(value, folded):
    """The neighbours of the refusal above: one port on another GitHub host
    (dropped as a default;
    test_control_a_numeric_port_or_another_host_is_answered_as_before holds
    the other one-port rows),
    a `:` in the path (judged by the id rule, not as a port), a host that is
    not GitHub's, and a slash-less folder name."""
    if folded is None:
        with pytest.raises(ValueError) as refused:
            folded_github_id(value, "--to")
        assert GITHUB_ID_RULE in str(refused.value)
    else:
        assert folded_github_id(value, "--to") == folded


@pytest.mark.parametrize("value, folded", [
    ("[2001:db8::1]:081/o/r", "[2001:db8::1]:81/o/r"),
    ("[2001:db8::1]:00081/o/r", "[2001:db8::1]:81/o/r"),
    ("[2001:db8::1]:065535/o/r", "[2001:db8::1]:65535/o/r"),
    (" [2001:db8::1]:081/o/r ", "[2001:db8::1]:81/o/r"),
])
def test_a_bracketed_hosts_port_is_judged_by_its_number(value, folded):
    """A remote on `[2001:db8::1]:081` gives the id `[2001:db8::1]:81/o/r`,
    so a supplied id does. RED WHEN the port is read at the first `:` inside
    the brackets, so the padded spelling is returned as written and one
    repository has two ids."""
    from scripts.project_identity import normalize_remote_url

    assert folded_github_id(value, "--to") == folded
    assert folded_github_id(folded, "--to") == folded
    assert normalize_remote_url("https://" + value.strip()) == folded


@pytest.mark.parametrize("port", ["0", "00", "65536", "065536"])
def test_a_bracketed_hosts_id_whose_port_is_no_port_number_is_refused(port):
    """RED WHEN port 0 or a port above 65535 after a bracketed host is
    returned as an id."""
    value = f"[2001:db8::1]:{port}/o/r"
    with pytest.raises(ValueError) as refused:
        folded_github_id(value, "--to")
    message = str(refused.value)
    assert message.startswith("--to names no repository") and "from 1 to 65535" in message, message
    assert value not in message


@pytest.mark.parametrize("value", [
    "[2001:db8::1]/o/r", "[2001:db8::1]:/o/r", "[2001:db8::1]:81/o/r",
    "[2001:db8::1:081/o/r", "[2001:db8::1]x:081/o/r", "[2001:db8::1]:081:1/o/r",
    "[2001:db8::1]:08a/o/r", "[2001:db8::1]",
    "[[2001:db8::1]]:081/o/r", "[2001:db8::1]x]:0/o/r", "[2001:db8::1]]:081/o/r",
    "[::1]:22]:081/o/r",
])
def test_control_a_bracketed_host_with_no_port_number_is_kept_as_written(value):
    """No port, an empty port, a port without zeros, an unclosed bracket
    whose text after its first `:` is no port number, text after the first
    `]` that does not start with `:` (a stray `]` later in the host
    included), a second `:`, a port that is not digits and a slash-less
    folder name are returned as written."""
    assert folded_github_id(value, "--to") == value


@pytest.mark.parametrize("value", [
    "git@h.example:0/o/r", "git@h.example:65536/o/r", "git@h.example:081/o/r",
    "git@github.com:0/o/r", "u@[2001:db8::1]:0/o/r",
])
def test_an_scp_shaped_id_is_refused_as_a_remote_whatever_its_port(value):
    """An scp-style remote typed as an id is refused as a remote, also when
    its port is 0 or above 65535. RED WHEN the port is judged first, so the
    refusal speaks of a port and never says that a project id is not a
    remote."""
    from scripts.memory_api import PayloadIdRefusedError, _folded_payload_project

    assert folded_github_id(value, "--to") == value
    with pytest.raises(PayloadIdRefusedError) as refused:
        _folded_payload_project(value)
    message = str(refused.value)
    assert message.startswith("a project id is not a remote") and "port" not in message, message
    assert value not in message


@pytest.mark.parametrize("value", ["h.example:0/o/r", "h.example:65536/o/r"])
def test_control_an_id_with_no_at_is_refused_for_its_port(value):
    """The other order: with no `@` the port is judged, and the refusal
    names the port."""
    from scripts.memory_api import PayloadIdRefusedError, _folded_payload_project

    with pytest.raises(PayloadIdRefusedError) as refused:
        _folded_payload_project(value)
    assert str(refused.value).startswith("project_id names no repository: its port"), refused.value


@pytest.mark.parametrize("value, folded", [
    ("[x]]:081/o/r", "[x]]:81/o/r"),
    ("[]]:081/o/r", "[]]:81/o/r"),
    ("[x][y]:081/o/r", "[x][y]:81/o/r"),
])
def test_a_bracket_with_no_colon_inside_is_split_at_its_first_colon(value, folded):
    """A host that starts with `[` but holds no `:` before its first `]` is
    no IPv6 literal, so its port follows the first `:` as any host's does.
    RED WHEN such a host is read as bracketed and returned as written."""
    assert folded_github_id(value, "--to") == folded


@pytest.mark.parametrize("value", ["[x:0/o/r", "[x:65536/o/r", "[]]:0/o/r", "[x]]:0/o/r", "[x]y:0/o/r"])
def test_an_unclosed_or_colonless_bracket_is_refused_for_its_port(value):
    """An unclosed bracket, or one with no `:` inside, takes its port from
    the first `:`, so port 0 or above 65535 is refused there too. RED WHEN
    such a value is returned as written."""
    with pytest.raises(ValueError) as refused:
        folded_github_id(value, "--to")
    assert "from 1 to 65535" in str(refused.value)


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
