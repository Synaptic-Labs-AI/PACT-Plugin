"""
Location: pact-plugin/tests/test_remote_url_edges.py
Summary: Remote url edge spellings, each read as git and the host read it:
escapes and a `.git` suffix per transport; hosts (IPv6 and IPv4 literals,
a bracketed scp host name and port, an underscore, an empty label, a
loopback name); ports (empty, default, padded, one GitHub serves nothing
on); GitHub's other hosts and the paths it does not serve; a `?` in a path
git sends; remote-helper transports; where curl ends an authority; the
case of a scheme; and a config text whose `[include]` line continues a
value. Several arms hold the backlog's remote parser and the pin rule to
the same answer.
Used by: the test suite; no production code imports it.
"""

import pytest

from scripts import project_identity as pi
from shared.project_scope import git_env_without_location


@pytest.mark.parametrize(
    "url, expected",
    [
        # On GitHub an escaped suffix declines:
        # `test_a_github_path_github_does_not_serve_declines`.
        ("https://h.example/o/R%2E%67%69%74", "h.example/o/R"),
        ("https://h.example/o/%2Egit", "h.example/o"),
        # scp syntax sends `%2E` to the server as written, so it names a
        # repository called `r%2Egit`, not `r.git`, and keeps its suffix.
        ("git@h.example:o/r%2Egit", "h.example/o/r%252Egit"),
    ],
)
def test_an_encoded_git_suffix_is_read_as_its_transport_sends_it(url, expected):
    assert pi.normalize_remote_url(url) == expected


@pytest.mark.parametrize("collection", ["DefaultCollection", "defaultcollection", "DEFAULTCOLLECTION"])
def test_the_azure_collection_name_matches_in_any_case(collection):
    url = f"https://acme.visualstudio.com/{collection}/P/_git/R"
    assert pi.normalize_remote_url(url) == "dev.azure.com/acme/P/_git/R"


@pytest.mark.parametrize(
    "text, expected",
    [
        ('[core]\n\tk = a \\\n[include]\n\tpath = x\n', False),
        ('[core]\n\tk = a ; note \\\n[include]\n\tpath = x\n', True),
        ('[core]\n\tk = a \\\\\n[include]\n\tpath = x\n', True),
        ('[core] k = a \\\n[include]\n\tpath = x\n', False),
        ('[core]\n; comment \\\n[include]\n\tpath = x\n', True),
    ],
)
def test_a_line_that_continues_a_value_is_no_section_header(text, expected):
    """Each expected answer is git's own (`git config --file --list`, git
    2.43): a value ending in an unescaped backslash takes the next line, so
    an `[include]` there is part of the value, not a header."""
    assert pi._holds_include_section(text) is expected


@pytest.mark.parametrize(
    ("ssh_url", "scp_url"),
    [
        ("ssh://git@h.example/srv/a%2Bb", "git@h.example:srv/a+b"),
        ("ssh://h.example/srv/a%21%24%26%27%28%29%2A%2C%3D", "h.example:srv/a!$&'()*,="),
        ("git+ssh://h.example/o/r%2Bs", "h.example:o/r+s"),
        ("ssh+git://h.example/o/r%2Bs", "h.example:o/r+s"),
        ("ssh://h.example/o/%C3%A9", "h.example:o/é"),
        ("ssh://h.example/o/a%2525b", "h.example:o/a%25b"),
    ],
)
def test_an_ssh_url_path_is_decoded_as_git_decodes_it(ssh_url, scp_url):
    """git decodes an ssh url's whole path before it sends it (measured with
    a logging GIT_SSH: `ssh://h/srv/a%2Bb` sends `/srv/a+b`), and sends an
    scp path as written. RED WHEN only `%2F` is decoded: the two spellings
    of one repository get two ids."""
    assert pi.normalize_remote_url(ssh_url) == pi.normalize_remote_url(scp_url) is not None


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("ssh://h.example/o/My%20Project", "h.example/o/My%20Project"),
        ("ssh://h.example/o/%41b%25c", "h.example/o/Ab%25c"),
        ("https://h.example/o/r%2Bs", "h.example/o/r%2Bs"),
    ],
)
def test_an_escape_a_segment_needs_survives_the_decode(url, expected):
    """A decoded character a segment may not hold raw is escaped again, and
    a scheme other than ssh keeps its escapes."""
    assert pi.normalize_remote_url(url) == expected


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://github.com/O/R%2Dx", "github.com/o/r-x"),
        ("https://h.example/O/Caf%c3%a9", "h.example/O/Caf%C3%A9"),
        # On GitHub a `.GIT` spelling declines:
        # `test_the_backlog_strips_a_git_suffix_as_the_id_does`.
        ("https://h.example/o/r.GIT", "h.example/o/r.GIT"),
        ("https://h.example/o/r.git", "h.example/o/r"),
    ],
)
def test_github_case_folding_keeps_escapes_and_only_dot_git_is_a_suffix(url, expected):
    """GitHub's path is lower-cased (an escaped name character is decoded
    first, and a name needing any other escape declines); elsewhere escapes
    stay upper-case as the id grammar requires, and only a lower-case
    `.git` is dropped on every host, because git looks up exactly
    `<path>.git`. RED WHEN an escape is lower-cased or a `.GIT` is dropped."""
    assert pi.normalize_remote_url(url) == expected


def test_the_backlog_parser_reads_an_ssh_plus_git_remote():
    """The backlog reads the slug from the id, so every scheme the id takes
    is the backlog's too."""
    from shared import backlog

    assert backlog._slug_from_remote_url("ssh+git://git@github.com/o/r.git") == ("o", "r")


@pytest.mark.parametrize(
    "url, expected",
    [
        ("ssh://git@[2001:db8::1]/o/r.git", "[2001:db8::1]/o/r"),
        ("ssh://git@[2001:DB8:0::1]:22/o/r.git", "[2001:db8::1]/o/r"),
        ("ssh://git@[2001:db8::1]:2222/o/r.git", "[2001:db8::1]:2222/o/r"),
        ("https://[2001:db8::1]/o/r", "[2001:db8::1]/o/r"),
        ("https://[2001:db8::1]:8443/o/r", "[2001:db8::1]:8443/o/r"),
        ("git@[2001:db8::1]:o/r.git", "[2001:db8::1]/o/r"),
    ],
)
def test_a_bracketed_ipv6_host_is_one_canonical_id(url, expected):
    """An IPv6 literal keeps its brackets and takes its one compressed
    spelling, so every spelling of one address names one id; a default port
    is dropped as for a name."""
    assert pi.normalize_remote_url(url) == expected
    assert pi.classify_remote_origin(url)[0] == pi.OUTCOME_CANONICAL
    assert pi.is_canonical(expected)


@pytest.mark.parametrize(
    "url",
    [
        "ssh://git@[2001:db8::1/o/r",
        "ssh://git@[zz::1]/o/r",
        "ssh://git@[fe80::1%eth0]/o/r",
        "https://[2001:db8::1]x/o/r",
    ],
)
def test_a_malformed_bracketed_host_declines(url):
    assert pi.normalize_remote_url(url) is None
    assert pi.classify_remote_origin(url)[0] == pi.OUTCOME_DECLINE


def test_a_trailing_dot_on_another_host_still_declines():
    """Control: the trailing-dot rule is for this machine's names only; any
    other host with a trailing dot keeps its decline, and a `.invalid` name
    with one is no portable origin, as it is without the dot."""
    assert pi.classify_remote_origin("https://host./o/r")[0] == pi.OUTCOME_DECLINE
    assert not pi._is_loopback_origin("https://host./o/r")
    assert pi.classify_remote_origin("https://h.invalid./o/r")[0] == pi.OUTCOME_NO_PORTABLE_ORIGIN


def test_a_bad_port_after_an_ipv6_literal_is_an_unusable_origin():
    """The port after an IPv6 literal's `]` is read like any other: port 0
    is one git cannot connect to, so the url takes the disclosed folder
    name. RED WHEN the bracket hides the port."""
    url = "https://[2001:db8::1]:0/o/r"
    assert pi.classify_remote_origin(url)[0] == pi.OUTCOME_NO_PORTABLE_ORIGIN
    assert pi._git_cannot_use(url)
    assert pi.classify_remote_origin("https://[2001:db8::1]:0443/o/r") == (
        pi.OUTCOME_CANONICAL, "[2001:db8::1]/o/r",
    )


@pytest.mark.parametrize("value", ["[2001:DB8::1]/o/r", "[2001:db8:0::1]/o/r", "[zz::1]/o/r"])
def test_only_the_compressed_spelling_is_a_canonical_id(value):
    assert not pi.is_canonical(value)


@pytest.mark.parametrize(
    "url",
    [
        "ssh://git@[::ffff:192.0.2.1]/o/r.git",
        "https://[::ffff:c000:201]:8443/o/r",
        "git@[::ffff:192.0.2.1]:o/r.git",
    ],
)
def test_an_ipv4_mapped_literal_declines(url):
    """An IPv4-mapped literal names an IPv4 host that also has a plain
    spelling, so it would give one server two ids: it declines."""
    assert pi.normalize_remote_url(url) is None
    assert pi.classify_remote_origin(url)[0] == pi.OUTCOME_DECLINE


@pytest.mark.parametrize("value", ["[::ffff:c000:201]/o/r", "[::ffff:192.0.2.1]/o/r"])
def test_an_ipv4_mapped_id_is_not_canonical(value):
    """Neither spelling, including the compressed one `ipaddress` prints."""
    assert not pi.is_canonical(value)


@pytest.mark.parametrize(
    "url, expected",
    [
        ("ssh://git@example.com:/o/r.git", "example.com/o/r"),
        ("https://example.com:/o/r", "example.com/o/r"),
        ("ssh://git@[2001:db8::1]:/o/r", "[2001:db8::1]/o/r"),
    ],
)
def test_an_empty_port_is_the_default_port(url, expected):
    """git passes no port for `ssh://h:/o/r`, the same as `ssh://h/o/r`, so
    an empty port names the same server and the same id."""
    assert pi.normalize_remote_url(url) == expected
    assert pi.classify_remote_origin(url)[0] == pi.OUTCOME_CANONICAL


@pytest.mark.parametrize(
    "url", ["https://a..b/o/r", "ssh://git@a..b/o/r", "git@a..b:o/r", "https://a.b..c:8443/o/r"]
)
def test_a_host_with_an_empty_label_declines(url):
    """The host check refuses it on its own, before the id grammar does."""
    assert pi._valid_host(url.split("//")[-1].split("@")[-1].split(":")[0].split("/")[0]) is False
    assert pi.normalize_remote_url(url) is None
    assert pi.classify_remote_origin(url)[0] == pi.OUTCOME_DECLINE


@pytest.mark.parametrize("value", ["a..b/o/r", "a.b..c:8443/o/r", "a...b/o/r"])
def test_an_id_with_an_empty_host_label_is_not_canonical(value):
    assert not pi.is_canonical(value)


@pytest.mark.parametrize("value", ["a.b/o/r", "a-.b/o/r", "a.b.c:8443/o/r", "a/o/r"])
def test_control_a_host_with_no_empty_label_is_canonical(value):
    assert pi.is_canonical(value)


@pytest.mark.parametrize("url", [
    "ssh://git@ssh.github.com:443/Acme/Widget.git",
    "ssh://git@ssh.github.com/Acme/Widget.git",
    "git@ssh.github.com:Acme/Widget.git",
])
def test_githubs_ssh_over_443_host_is_github(url):
    """GitHub's SSH-over-443 endpoint is github.com, as the backlog's remote
    parser already reads it: both name the same repository."""
    from shared import backlog

    assert pi.normalize_remote_url(url) == "github.com/acme/widget"
    owner, name = backlog._slug_from_remote_url(url)
    assert f"github.com/{owner}/{name}".lower() == pi.normalize_remote_url(url)


@pytest.mark.parametrize("url", [
    "https://ssh.github.com/Acme/Widget",
    "http://ssh.github.com/acme/widget",
    "http://ssh.github.com:443/Acme/Widget",
    "https://github.com:22/Acme/Widget",
    "https://github.com:9418/Acme/Widget",
    "http://github.com:443/Acme/Widget",
    "ssh://git@github.com:443/Acme/Widget",
    "ssh://git@www.github.com:443/Acme/Widget",
    "git://github.com/Acme/Widget",
    "git://github.com:9418/Acme/Widget",
    # A port no scheme takes as its default, which stays in an id unfolded.
    "https://github.com:81/Acme/Widget",
    "https://github.com:081/Acme/Widget",
    "https://GitHub.com:8443/Acme/Widget",
    "http://www.github.com:8080/Acme/Widget",
    "https://ssh.github.com:8443/Acme/Widget",
    "git://github.com:1234/Acme/Widget",
    "ssh://git@github.com:2222/Acme/Widget",
    "ssh://git@www.github.com:2222/Acme/Widget",
    "ssh://git@ssh.github.com:2222/Acme/Widget",
    "git+ssh://git@ssh.github.com:2222/Acme/Widget",
    "git@[github.com:2222]:Acme/Widget",
    "git@[ssh.github.com:2222]:Acme/Widget",
])
def test_a_github_endpoint_that_serves_nothing_declines(url):
    """GitHub serves https and http on github.com and www.github.com at their
    default port, ssh on 22 on all three hosts and on 443 on ssh.github.com,
    and git:// nowhere (measured). A remote naming another transport and port
    reaches nothing, so it declines, as a .git.git path does, and gives no
    backlog slug. RED WHEN it folds onto github.com's id, or keeps its port
    and binds an id of its own (`github.com:81/acme/widget`)."""
    # HOW THE SSH AND GIT PORTS WERE MEASURED, since the suite cannot ask the
    # network: on 2026-12-06 a TCP connection (python3
    # socket.create_connection((host, port), timeout=5), then the first bytes
    # read) to github.com, www.github.com and ssh.github.com answered with an
    # `SSH-2.0-` banner on port 22 of all three and on port 443 of
    # ssh.github.com only (443 on the other two opened with no ssh banner),
    # and did not connect on 2222, 9418 or 81 of any of them. The https and
    # http rows were not re-measured that day.
    from shared import backlog

    assert pi.normalize_remote_url(url) is None
    assert pi.classify_remote_origin(url)[0] == pi.OUTCOME_DECLINE
    assert "serves nothing on that transport and port" in pi.unrepresentable_detail(url)
    assert backlog._slug_from_remote_url(url) is None


@pytest.mark.parametrize("url", [
    "https://www.github.com/Acme/Widget.git",
    "http://www.github.com/acme/widget",
    "ssh://git@www.github.com/Acme/Widget",
    "git@www.github.com:Acme/Widget",
])
def test_githubs_www_host_is_github(url):
    """GitHub redirects www.github.com to github.com, and ssh to it on port
    22 is served (`_github_endpoint_unserved`): one repository, one id, in
    the https, ssh and scp spellings,
    as the backlog's remote parser reads it. RED WHEN www.github.com keeps
    an id of its own in any spelling."""
    from shared import backlog

    assert pi.normalize_remote_url(url) == "github.com/acme/widget"
    owner, name = backlog._slug_from_remote_url(url)
    assert f"github.com/{owner}/{name}".lower() == pi.normalize_remote_url(url)


@pytest.mark.parametrize("url", [
    "https://github.com/owner/.git",
    "https://github.com/owner",
    "git@github.com:owner.git",
    "https://www.github.com/owner",
])
def test_a_one_segment_github_path_declines(url):
    """A github.com id is always owner/repo; a one-segment path names none."""
    assert pi.normalize_remote_url(url) is None
    assert pi.classify_remote_origin(url)[0] == pi.OUTCOME_DECLINE


@pytest.mark.parametrize("url, expected", [
    ("git@gh_work:o/r.git", "gh_work/o/r"),
    ("ssh://git@gh_work/o/r", "gh_work/o/r"),
    ("gh_work:o/r", "gh_work/o/r"),
])
def test_an_ssh_alias_with_an_underscore_is_a_host(url, expected):
    """ssh resolves an ssh_config alias such as `gh_work`, as it resolves a
    hyphenated one, so an ssh or scp remote naming it has an id."""
    assert pi.normalize_remote_url(url) == expected
    assert pi.classify_remote_origin(url)[0] == pi.OUTCOME_CANONICAL
    assert pi.is_canonical(expected)


@pytest.mark.parametrize("url", ["https://_gh/o/r", "git@_gh:o/r", "git@gh_:o/r"])
def test_an_underscore_host_declines_at_an_end(url):
    assert pi.normalize_remote_url(url) is None


@pytest.mark.parametrize("url, expected", [
    ("http://gitea_server:3000/o/r.git", "gitea_server:3000/o/r"),
    ("https://gitea_server/o/r", "gitea_server/o/r"),
    ("git://gitea_server/o/r", "gitea_server/o/r"),
])
def test_an_http_or_git_host_with_an_underscore_is_a_host(url, expected):
    """git over http(s) and git:// hands the host to the resolver (measured,
    git 2.43: `http://gitea_server.invalid:3000/o/r.git` fails with "Could
    not resolve host", not a url error), so a docker-compose service name is
    a host. RED WHEN such a remote declines and its saves fail."""
    assert pi.normalize_remote_url(url) == expected
    assert pi.classify_remote_origin(url)[0] == pi.OUTCOME_CANONICAL


def test_a_repository_on_an_underscore_http_host_saves_under_its_id(tmp_path, monkeypatch):
    """Parity with the merge base, which saved such a repository under its
    folder name: a save succeeds and files under the remote's id. RED WHEN
    the save fails with PROJECT_IDENTITY_UNRESOLVED."""
    from scripts.database import sqlite3

    from fixtures.identity_git import assert_outside_repository, make_repo
    from scripts.memory_api import PACTMemory

    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "r", remote="http://gitea_server:3000/o/r.git")
    monkeypatch.chdir(repo)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    store = tmp_path / "store.db"
    memory = PACTMemory(session_id="s", db_path=store)
    assert memory.project_id == "gitea_server:3000/o/r"
    from scripts import memory_api

    # No embedding work and no CLAUDE.md sync: the save's id is the subject.
    monkeypatch.setattr(memory_api, "_ensure_ready", lambda: None)
    monkeypatch.setattr(PACTMemory, "_store_embedding", lambda self, *a, **k: None)
    memory.save({"context": "c"}, sync_to_claude=False)
    with sqlite3.connect(str(store)) as conn:
        assert [row[0] for row in conn.execute("SELECT project_id FROM memories")] == ["gitea_server:3000/o/r"]


@pytest.mark.parametrize("url", ["ssh://git@ssh.github.com:22/Acme/Widget", "ssh://git@ssh.github.com:443/Acme/Widget"])
def test_control_the_served_ports_keep_the_github_slug(url):
    from shared import backlog

    assert pi.normalize_remote_url(url) == "github.com/acme/widget"
    assert backlog._slug_from_remote_url(url) == ("acme", "widget")


@pytest.mark.parametrize("url, written, expected", [
    ("https://github.com:8443/O/N", "github.com:8443/O/N", "github.com:8443/o/n"),
    ("ssh://git@github.com:2222/O/N", "github.com:2222/O/N", "github.com:2222/o/n"),
    ("https://www.github.com:8443/O/N", "www.github.com:8443/O/N", "www.github.com:8443/O/N"),
    ("ssh://git@www.github.com:2222/O/N", "www.github.com:2222/O/N", "www.github.com:2222/O/N"),
])
def test_a_ported_github_remote_declines_and_its_pin_keeps_the_port(url, written, expected):
    """GitHub serves nothing on a port no scheme takes as its default, so a
    remote naming one takes no id and gives no backlog slug. A PIN OF THE
    SAME TEXT KEEPS THE PORT, by its own rule: it names no scheme, so it is
    read as a host of its own. The case rule is keyed on the host name, so
    `github.com:8443` lower-cases its path and `www.github.com:8443` keeps
    it as written. RED WHEN the remote takes an id, with or without the
    port, or the pin loses its port."""
    from scripts.database import pin_file_value
    from shared import backlog

    assert pi.classify_remote_origin(url) == (pi.OUTCOME_DECLINE, None)
    assert pin_file_value(written.encode()) == (expected, None)
    assert backlog._slug_from_remote_url(url) is None


@pytest.mark.parametrize("url, expected", [
    ("https://github.com:443/O/N", "github.com/o/n"),
    ("https://github.com:0443/O/N", "github.com/o/n"),
    ("ssh://git@github.com:22/O/N", "github.com/o/n"),
    ("ssh://git@ssh.github.com:443/O/N", "github.com/o/n"),
    ("git@[github.com:22]:O/N", "github.com/o/n"),
    ("https://xgithub.com:81/O/N", "xgithub.com:81/O/N"),
    ("https://api.github.com:81/O/N", "api.github.com:81/O/N"),
    ("https://github.com.example:81/O/N", "github.com.example:81/O/N"),
    ("https://example.com:81/O/N", "example.com:81/O/N"),
    ("ssh://git@example.com:2222/O/N", "example.com:2222/O/N"),
    ("git://example.com:1234/O/N", "example.com:1234/O/N"),
])
def test_control_a_served_github_endpoint_and_a_port_on_another_host_keep_their_id(url, expected):
    """The unserved-port decline is for the three GitHub hosts alone: an
    endpoint GitHub serves keeps github.com's id, and a host that only
    resembles one keeps its port in an id of its own. RED WHEN the decline
    reaches a served endpoint or another host."""
    assert pi.classify_remote_origin(url) == (pi.OUTCOME_CANONICAL, expected)


@pytest.mark.parametrize("url, written", [
    ("https://github.com:22/O/N", "github.com:22/O/N"),
    ("https://github.com:9418/O/N", "github.com:9418/O/N"),
    ("https://www.github.com:22/O/N", "www.github.com:22/O/N"),
    ("git://github.com:9418/O/N", "github.com:9418/O/N"),
])
def test_a_github_remote_on_a_port_github_serves_nothing_on_declines(url, written):
    """A port that is another scheme's default would fold to github.com's
    id, and GitHub serves nothing there for this scheme, so the remote
    takes no id. THE PIN OF THE SAME TEXT DIFFERS, by its own rule: a pin
    names no scheme, so a port some scheme takes as its default is dropped
    and the pin is github.com's id. The two never give two ids for one
    remote, since the remote gives none. RED WHEN the remote takes an id,
    with or without the port, or the pin keeps the port."""
    from scripts.database import pin_file_value

    assert pi.classify_remote_origin(url) == (pi.OUTCOME_DECLINE, None)
    assert pin_file_value(written.encode()) == ("github.com/o/n", None)


@pytest.mark.parametrize("url", [
    "https://192.168.1.1/o/r",
    "https://0xc0.0xa8.1.1/o/r",
    "https://0300.0250.1.1/o/r",
    "https://3232235777/o/r",
    "git@0xc0a80101:o/r",
    "ssh://git@192.168.257/o/r",
])
def test_every_spelling_of_an_ipv4_host_is_one_id(url):
    """git's transports read a hex, octal, short or single-number IPv4 host
    as the dotted address (`inet_aton`), so every spelling is one server
    and one id. RED WHEN a spelling keeps an id of its own."""
    assert pi.classify_remote_origin(url) == (pi.OUTCOME_CANONICAL, "192.168.1.1/o/r")


@pytest.mark.parametrize("url, expected", [
    ("https://0xc0.0xa8.1.1:8443/o/r", "192.168.1.1:8443/o/r"),
    ("https://1.example/o/r", "1.example/o/r"),
    ("https://0x.example/o/r", "0x.example/o/r"),
])
def test_control_a_port_stays_and_a_name_is_not_read_as_an_address(url, expected):
    assert pi.normalize_remote_url(url) == expected


@pytest.mark.parametrize("url, expected", [
    ("host:o/r@x", (pi.OUTCOME_DECLINE, None)),
    ("git@host:o/r@x", (pi.OUTCOME_DECLINE, None)),
    ("https://host/o/r@x", (pi.OUTCOME_DECLINE, None)),
    ("ssh://host/o/r@x", (pi.OUTCOME_CANONICAL, "host/o/r%40x")),
    ("git://host/o/r@x", (pi.OUTCOME_CANONICAL, "host/o/r%40x")),
])
def test_an_at_sign_in_a_path_has_an_id_only_where_git_decodes_the_path(url, expected):
    """An scp or http(s) path is sent as written and a raw `@` in it has
    the shape of a credential (`deploy-token:SECRET@host/o/r`), so those
    decline. An ssh:// or git:// path is decoded and escaped again, so the
    same path is `%40` there. RED WHEN an scp or http(s) path holding `@`
    takes an id, or the url spellings lose theirs."""
    assert pi.classify_remote_origin(url) == expected


@pytest.mark.parametrize("urls, expected", [
    (("git@host:srv/repo", "git@host:/srv/repo", "host:srv/repo", "ssh://git@host/srv/repo"), "host/srv/repo"),
    (("git@host:~/srv/repo", "ssh://git@host/~/srv/repo", "git@host:~git/srv/repo"), "host/~git/srv/repo"),
    (("host:~/srv/repo", "ssh://host/~/srv/repo"), "host/~/srv/repo"),
])
def test_the_scp_path_convention(urls, expected):
    """A relative and an absolute scp path are one id, the id of the ssh url
    with that path; a `~/` path names its login's home, and with no login
    it keeps the bare ``~. RED WHEN the relative and absolute forms part,
    or a home path loses its login."""
    assert {url: pi.normalize_remote_url(url) for url in urls} == dict.fromkeys(urls, expected)


@pytest.mark.parametrize("value", [b"https://h.example/o/r", 5, None, ["https://h.example/o/r"]])
def test_a_value_that_is_not_text_is_no_origin(value):
    """RED WHEN the classifier raises on a value that is not a string."""
    assert pi.classify_remote_origin(value) == (pi.OUTCOME_NO_PORTABLE_ORIGIN, None)


@pytest.mark.parametrize("url", [
    "https://github.com:443/O/N",
    "ssh://git@github.com:22/O/N",
    "http://github.com:80/O/N",
    "https://www.github.com:443/O/N",
    "ssh://git@ssh.github.com:443/O/N",
])
def test_control_a_default_port_keeps_the_github_slug(url):
    from shared import backlog

    assert pi.normalize_remote_url(url) == "github.com/o/n"
    assert backlog._slug_from_remote_url(url) == ("o", "n")


HELPERS = [
    "codecommit::us-east-1://my-repo",
    "codecommit://my-repo",
    "persistent-https://source.example/o/r",
    "sso://source.example/o/r",
    "keybase://private/team/repo",
]


@pytest.mark.parametrize("url", HELPERS)
def test_a_remote_helper_transport_has_no_portable_origin(url):
    """A remote-helper transport has no portable id: it takes the folder
    name, as a repository with no remote does, rather than declining."""
    assert pi.normalize_remote_url(url) is None
    assert pi.classify_remote_origin(url) == (pi.OUTCOME_NO_PORTABLE_ORIGIN, None)


@pytest.mark.parametrize("url, outcome", [
    ("ftp://host.example/o/r", "no_portable_origin"),
    ("ftps://host.example/o/r", "no_portable_origin"),
    # git has no rsync transport (removed in git 2.8), so rsync:// goes to a
    # git-remote-rsync helper like any scheme git does not transport.
    ("rsync://host.example/o/r", "no_portable_origin"),
    ("git@[2001:db8::2]:o/r", "canonical"),
    ("ssh://git@[2001:db8::1]/o/r", "canonical"),
    ("https://[2001:db8::3]/o/r", "canonical"),
    ("codecommit::\x01x", "decline"),
])
def test_control_other_schemes_and_ipv6_classify_as_before(url, outcome):
    assert pi.classify_remote_origin(url)[0] == outcome


def test_a_remote_helper_origin_binds_and_discloses_its_folder_name(tmp_path, monkeypatch, caplog):
    """The repository binds its folder name, `project-id show` discloses the
    source as a remote helper, and one warning names the remedy without the
    url (a helper address can carry an account id or a token)."""
    import logging

    from fixtures.identity_git import assert_outside_repository, make_repo
    from scripts import memory_api
    from scripts.memory_api import PACTMemory

    assert_outside_repository(tmp_path)
    secret = "codecommit::us-east-1://SECRETTOKEN@my-repo"
    repo = make_repo(tmp_path / "work" / "proj", remote=secret)
    identity = pi.detect_id_for_root(repo, repo / ".git", asked_root=repo)
    assert (identity.project_id, identity.id_shape, identity.detail) == ("proj", "basename", pi.REMOTE_HELPER_DETAIL)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.chdir(repo)
    monkeypatch.setattr(memory_api, "_REMOTE_HELPER_WARNED", set())
    # DEBUG, not WARNING: the token must reach no log record at any level.
    with caplog.at_level(logging.DEBUG):
        memory = PACTMemory(session_id="s", db_path=tmp_path / "m.db")
        PACTMemory(session_id="s", db_path=tmp_path / "m.db")
    assert (memory.project_id, memory._project_id_source) == ("proj", "remote helper")
    warned = [r.getMessage() for r in caplog.records if "remote-helper or ftp transport" in r.getMessage()]
    assert len(warned) == 1, warned
    assert "pact-project-id" in warned[0]
    assert caplog.records, "control: the records were captured"
    assert not [r.getMessage() for r in caplog.records if "SECRETTOKEN" in r.getMessage()], caplog.text


def test_a_remote_helper_separate_git_dir_names_the_id_it_uses(tmp_path, monkeypatch, caplog):
    """A separate-git-dir repository with a remote-helper origin binds its git
    dir's name, and the disclosure says the id is its folder-name id (the git
    dir's name here), not the checkout's folder name. RED WHEN the warning or
    the detail names the checkout's folder name as the id."""
    import logging
    import subprocess

    from fixtures.identity_git import assert_outside_repository
    from scripts import memory_api
    from scripts.memory_api import PACTMemory

    assert_outside_repository(tmp_path)
    (tmp_path / "e2e").mkdir()
    work = tmp_path / "work"
    subprocess.run(["git", "init", "-q", "--separate-git-dir", str(tmp_path / "e2e" / "store"), str(work)], check=True, env=git_env_without_location())
    subprocess.run(["git", "-C", str(work), "remote", "add", "origin", "codecommit::us-east-1://myrepo"], check=True, env=git_env_without_location())
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.chdir(work)
    monkeypatch.setattr(memory_api, "_REMOTE_HELPER_WARNED", set())
    with caplog.at_level(logging.WARNING):
        memory = PACTMemory(session_id="s", db_path=tmp_path / "m.db")
    assert memory.project_id == "store"
    warned = [r.getMessage() for r in caplog.records if "remote-helper or ftp transport" in r.getMessage()]
    assert len(warned) == 1, warned
    assert "is its folder-name id 'store'" in warned[0], warned
    # The detail this repository is given, not only the constant's text.
    identity = pi.detect_id_for_root(work, tmp_path / "e2e" / "store", asked_root=work)
    assert (identity.project_id, identity.detail) == ("store", pi.REMOTE_HELPER_DETAIL)
    assert "or its git dir's name for a --separate-git-dir repository" in pi.REMOTE_HELPER_DETAIL
    assert "uses its folder name:" not in pi.REMOTE_HELPER_DETAIL


def _present_store(path):
    from scripts.database import db_connection, ensure_initialized

    with db_connection(path) as conn:
        ensure_initialized(conn)


def test_project_id_show_discloses_a_remote_helper_origin(tmp_path, monkeypatch, capfd):
    """`project-id show` names the remote-helper source and says the bucket is
    shared by folder name and that a pin isolates it; never the url."""
    import json

    from fixtures.identity_git import assert_outside_repository, make_repo
    from scripts.cli import main

    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "work" / "proj", remote="codecommit::us-east-1://SECRETTOKEN@my-repo")
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.chdir(repo)
    _present_store(tmp_path / "m.db")
    with pytest.raises(SystemExit) as exit_info:
        main(["project-id", "show", "--db-path", str(tmp_path / "m.db")])
    captured = capfd.readouterr()
    assert exit_info.value.code == 0, captured.err
    shown = json.loads(captured.out)["result"]
    assert (shown["project_id"], shown["id_shape"], shown["source"]) == ("proj", "basename", "remote helper")
    assert shown["identity_detail"] == pi.REMOTE_HELPER_DETAIL
    assert "shared" in shown["identity_detail"] and "pact-project-id" in shown["identity_detail"]
    assert "SECRETTOKEN" not in captured.out + captured.err


def test_control_show_has_no_identity_detail_for_a_canonical_origin(tmp_path, monkeypatch, capfd):
    import json

    from fixtures.identity_git import assert_outside_repository, make_repo
    from scripts.cli import main

    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "work" / "proj", remote="https://github.com/acme/proj.git")
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.chdir(repo)
    _present_store(tmp_path / "m.db")
    with pytest.raises(SystemExit) as exit_info:
        main(["project-id", "show", "--db-path", str(tmp_path / "m.db")])
    assert exit_info.value.code == 0
    assert json.loads(capfd.readouterr().out)["result"]["identity_detail"] is None


@pytest.mark.parametrize("url, expected", [
    ("https://github.com/O/R.GIT", None),
    ("git@github.com:O/R.Git", None),
    ("https://github.com/O/R.git/", "github.com/o/r"),
])
def test_the_backlog_strips_a_git_suffix_as_the_id_does(url, expected):
    """A github.com path drops one literal `.git`; a `.GIT` spelling
    declines and never binds `repo`'s id (measured: `repo.GIT`, `repo.Git`
    and `repo.git.git` reach nothing, and no GitHub name ends in `.git`).
    The id and the backlog's slug agree on both."""
    from shared import backlog

    slug = backlog._slug_from_remote_url(url)
    assert pi.normalize_remote_url(url) == expected
    assert (None if slug is None else f"github.com/{slug[0]}/{slug[1]}") == expected


@pytest.mark.parametrize("url", [
    "git@github.com:~/o/r",
    "ssh://git@github.com/~/o/r",
    "ssh://git@github.com/%7E/o/r",
    "git@github.com:~user/o/r",
    "https://github.com/~/o/r",
    "https://github.com/o/r/.git",
    "git@github.com:o/r/.git",
    "ssh://git@github.com/o/r/.git/",
    # Read as the server reads it: an escape decoded, .git in any case.
    "https://github.com/O/R/%2Egit",
    "https://github.com/O/R/.GIT",
    "https://github.com/O/R/%2EGIT",
    "https://github.com/%7E/o/r",
    # A github.com id is exactly owner/repo, and each name a GitHub name.
    "https://github.com/o/r/extra",
    "git@github.com:o/r/x/y",
    "https://github.com/O/R%2Fx",
    "https://github.com/o~x/r",
    "https://github.com/o/r~",
    "git@github.com:o/r+x",
    "https://github.com/o/r%C3%A9",
    "https://github.com/O/Caf%C3%A9",
    "https://github.com/o/café",
    "https://github.com/git/git%2Egit",
    "https://github.com/git/git%2egit/",
])
def test_a_github_path_github_does_not_serve_declines(url):
    """github.com serves no home-relative path and no `o/r/.git` (measured:
    https://github.com/O/R/.git is 'not found'); git sends `~/o/r` as
    written. GitHub drops only a literal `.git` (measured:
    https://github.com/git/git%2Egit is 'not found', not git/git). Each declines, and the backlog reads no slug from it."""
    from shared import backlog

    assert pi.normalize_remote_url(url) is None
    assert pi.classify_remote_origin(url)[0] == pi.OUTCOME_DECLINE
    assert backlog._slug_from_remote_url(url) is None


@pytest.mark.parametrize("url, expected", [
    ("git@host:~/srv/repo", "host/~git/srv/repo"),
    ("git@host:srv/repo/.git", "host/srv/repo"),
    ("https://github.com/o/r.git/", "github.com/o/r"),
])
def test_control_a_plain_sshd_keeps_home_and_dot_git_paths(url, expected):
    assert pi.normalize_remote_url(url) == expected


@pytest.mark.parametrize("url", [
    "https://localhost/o/r",
    "https://LOCALHOST:8443/o/r",
    "git@localhost:o/r",
    "ssh://git@dev.localhost/o/r",
    "ssh://git@127.0.0.1/o/r",
    "https://127.255.0.9:3000/o/r",
    "https://127.1/o/r",
    "https://0x7f.1/o/r",
    "https://[::1]/o/r",
    "git@[::1]:o/r",
    "ssh://git@[::1]:2222/o/r",
    "https://0.0.0.0/o/r",
    "https://0/o/r",
    "git@0.0:o/r",
    "https://0x0:8080/o/r",
    "https://[::]/o/r",
    "https://[::0]/o/r",
    "git@[0:0:0:0:0:0:0:0]:o/r",
    "https://[::127.0.0.1]/o/r",
    "https://[::ffff:127.0.0.1]/o/r",
    "ssh://git@127.0.0.1:2222/me/lh.git",
    # A trailing dot is the fully qualified spelling of the same host.
    "https://localhost./o/r",
    "https://dev.localhost./o/r",
    "https://127.0.0.1./o/r",
    "git@localhost.:o/r",
    "ssh://git@127.1.:22/o/r",
    # The other loopback names a stock hosts file holds.
    "https://ip6-localhost/o/r",
    "https://ip6-loopback/o/r",
    "https://localhost.localdomain/o/r",
    "http://ip6-localhost:3000/o/r",
    "git@localhost6:o/r",
    "ssh://git@LOCALHOST4.localdomain4./o/r",
    "https://localhost6.localdomain6:8443/o/r",
])
def test_a_loopback_remote_has_no_id_and_takes_the_folder_name(url):
    """A loopback remote, or one on the unspecified address (measured on
    Linux: a connection to 0.0.0.0, 0, 0x0 or [::] reaches this machine), is
    a local server or a tunnel on this machine: two unrelated repositories
    reached that way would share an id, so it never gets one. It takes the
    folder-name id, as the merge base saved it and as a local-path remote
    does, instead of refusing every save; the backlog reads no slug from it.
    RED WHEN a loopback host gets an id, or when it declines."""
    from shared import backlog

    assert pi.normalize_remote_url(url) is None, url
    assert pi.classify_remote_origin(url) == (pi.OUTCOME_NO_PORTABLE_ORIGIN, None), url
    assert pi._is_loopback_origin(url), url
    assert backlog._slug_from_remote_url(url) is None


@pytest.mark.requires_embedding_backend
def test_a_loopback_origin_saves_under_the_folder_name(tmp_path, monkeypatch, capfd):
    """The repro: origin ssh://git@127.0.0.1:2222/me/lh.git saved nothing
    (PROJECT_IDENTITY_UNRESOLVED). It now saves under the folder name, and
    project-id show reports source loopback origin with the pin in
    identity_detail. RED WHEN the save is refused or the source misnames it."""
    import json

    from fixtures.identity_git import assert_outside_repository, make_repo
    from scripts.cli import main

    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    repo = make_repo(tmp_path / "lh", remote="ssh://git@127.0.0.1:2222/me/lh.git")
    monkeypatch.chdir(repo)
    store = tmp_path / "m.db"
    for argv in (["setup"], ["save", json.dumps({"context": "loopback"})], ["project-id", "show"]):
        with pytest.raises(SystemExit) as exit_info:
            main([*argv, "--db-path", str(store)])
        captured = capfd.readouterr()
        assert captured.out, captured.err
        envelope = json.loads(captured.out)
        assert exit_info.value.code == 0, envelope
    result = envelope["result"]
    assert (result["project_id"], result["source"]) == ("lh", "loopback origin"), result
    assert "its origin's host is this machine" in result["identity_detail"], result
    assert "pact-project-id" in result["identity_detail"], result
    from scripts.database import db_connection

    with db_connection(store) as conn:
        stored = [row[0] for row in conn.execute("SELECT project_id FROM memories")]
    assert stored == ["lh"], stored


@pytest.mark.parametrize("url, expected", [
    ("https://localhost.example.com/o/r", "localhost.example.com/o/r"),
    ("https://128.0.0.1/o/r", "128.0.0.1/o/r"),
    ("https://10.0.0.1/o/r", "10.0.0.1/o/r"),
    ("https://10.0.0.0/o/r", "10.0.0.0/o/r"),
    # A connection to 0.0.0.1 does not reach this machine (measured).
    ("https://0.0.0.1/o/r", "0.0.0.1/o/r"),
    ("https://[::2]/o/r", "[::2]/o/r"),
])
def test_a_host_that_only_looks_local_keeps_its_id(url, expected):
    """Control: only loopback is left out."""
    assert pi.normalize_remote_url(url) == expected


@pytest.mark.parametrize("url", [
    "https://evil.com#@github.com/o/r",
    "https://evil.com?@github.com/o/r",
    "http://evil.com#@github.com/o/r",
    "https://evil.com#@github.com:22/o/r",
])
def test_an_http_authority_ends_where_curl_ends_it(url):
    """curl ends an http(s) authority at the first '/', '?' or '#', so git
    connects to evil.com: the url names no id, and it declines (not the
    folder name) with the query-or-fragment detail. RED WHEN the login is
    taken up to the '@' after a '?' or '#', binding github.com/o/r."""
    assert pi.normalize_remote_url(url) is None
    assert pi.classify_remote_origin(url) == (pi.OUTCOME_DECLINE, None)
    assert "query or fragment" in pi.unrepresentable_detail(url)


@pytest.mark.parametrize("url", ["git://x@github.com/o/r", "git://x@gitlab.com/o/r"])
def test_a_git_daemon_url_with_a_login_reaches_no_host(url):
    """git's daemon client looks the whole authority up as a host
    (`x@github.com`), so the url is one git cannot use: no portable origin,
    as for any other host name no resolver answers. A non-GitHub host is
    one of the cases, since a GitHub-only rule would refuse the github.com
    one on its own. RED WHEN it binds the host's o/r."""
    assert pi.normalize_remote_url(url) is None
    assert pi.classify_remote_origin(url) == (pi.OUTCOME_NO_PORTABLE_ORIGIN, None)


@pytest.mark.parametrize("url", [
    "https://user@github.com/o/r",
    "https://user:secret@github.com/o/r.git",
    "http://github.com/o/r",
    "ssh://git@github.com/o/r",
    "git@github.com:o/r.git",
])
def test_a_real_remote_keeps_its_id(url):
    """Controls: a login before the host, http and the ssh spellings still
    give github.com/o/r."""
    assert pi.normalize_remote_url(url) == "github.com/o/r"


@pytest.mark.parametrize("url", [
    "ssh://git@example.com:" + "0" * 4400 + "22/o/r",
    "https://example.com:" + "0" * 4400 + "443/o/r",
])
def test_a_port_padded_past_ints_digit_limit_still_parses(url):
    """A port with more leading zeros than int() takes (4300 digits) is the
    port it pads, never an error: the grammar is pure and total. RED WHEN
    the id writer calls int() on the padded text and raises ValueError."""
    expected = "example.com/o/r"  # each scheme's own default port drops
    assert pi.normalize_remote_url(url) == expected
    assert pi.classify_remote_origin(url) == (pi.OUTCOME_CANONICAL, expected)


@pytest.mark.parametrize("url", [
    "HTTPS://github.com/o/r",
    "Https://github.com/o/r",
    "SSH://git@github.com/o/r",
    "GIT://github.com/o/r",
])
def test_a_scheme_is_matched_case_sensitively_as_git_does(url):
    """git matches a scheme case-sensitively: it hands `HTTPS://` to a remote
    helper `git-remote-HTTPS` (measured, git 2.56.1), so such an origin is a
    remote-helper transport with no portable id, never github.com's. RED WHEN
    the parser folds the scheme's case."""
    from shared import backlog

    assert pi.normalize_remote_url(url) is None
    assert pi.classify_remote_origin(url) == (pi.OUTCOME_NO_PORTABLE_ORIGIN, None)
    assert backlog._slug_from_remote_url(url) is None


@pytest.mark.parametrize("scp_url, ssh_url, expected", [
    ("git@[example.com]:o/r", "ssh://git@example.com/o/r", "example.com/o/r"),
    ("git@[example.com:2222]:o/r", "ssh://git@example.com:2222/o/r", "example.com:2222/o/r"),
    ("[example.com:2222]:o/r.git", "ssh://example.com:2222/o/r.git", "example.com:2222/o/r"),
    ("git@[example.com:22]:/o/r", "ssh://git@example.com:22/o/r", "example.com/o/r"),
    ("git@[example.com:022]:o/r", "ssh://git@example.com:022/o/r", "example.com/o/r"),
    ("git@[github.com:22]:Acme/Widget", "ssh://git@github.com:22/Acme/Widget", "github.com/acme/widget"),
    ("git@[ssh.github.com:443]:Acme/Widget", "ssh://git@ssh.github.com:443/Acme/Widget", "github.com/acme/widget"),
])
def test_a_bracketed_scp_host_name_takes_the_id_of_its_ssh_url(scp_url, ssh_url, expected):
    """git reads a bracketed scp host holding no colon as a host name and
    one holding a single colon as a name and a port (measured, git 2.56.1:
    `git@[example.com:2222]:o/r` runs ssh with `-p 2222 git@example.com`),
    so it names the server its ssh:// url names and takes that id. RED WHEN
    a bracketed host name is read as an IPv6 literal and declines, or its
    port is lost."""
    assert pi.classify_remote_origin(scp_url) == (pi.OUTCOME_CANONICAL, expected)
    assert pi.classify_remote_origin(ssh_url) == (pi.OUTCOME_CANONICAL, expected)
    assert pi.unrepresentable_detail(scp_url) is None


def test_a_bracketed_scp_port_the_id_keeps_is_noted_as_a_url_port_is():
    assert pi.ssh_alias_detail("git@[example.com:2222]:o/r") == pi.PORT_SPLIT_DETAIL
    assert pi.ssh_alias_detail("ssh://git@example.com:2222/o/r") == pi.PORT_SPLIT_DETAIL
    assert pi.ssh_alias_detail("git@[example.com:22]:o/r") is None  # control: a port that folds away


@pytest.mark.parametrize("scp_url, ssh_url", [
    ("git@[example.com:0]:o/r", "ssh://git@example.com:0/o/r"),
    ("git@[example.com:99999]:o/r", "ssh://git@example.com:99999/o/r"),
    ("git@[example.com:abc]:o/r", "ssh://git@example.com:abc/o/r"),
    ("git@[example.com:]:o/r", None),
])
def test_a_bracketed_scp_port_git_cannot_connect_to_is_an_unusable_origin(scp_url, ssh_url):
    """git hands `-p 0` to ssh, and takes `host:99999`, `host:abc` and
    `host:` whole as a host name no resolver answers (measured, git
    2.56.1), as it does for the url form. RED WHEN such a port declines as
    an IPv6 literal, or is dropped and the host takes an id."""
    assert pi.classify_remote_origin(scp_url) == (pi.OUTCOME_NO_PORTABLE_ORIGIN, None)
    assert pi._git_cannot_use(scp_url)
    if ssh_url is not None:
        assert pi.classify_remote_origin(ssh_url) == (pi.OUTCOME_NO_PORTABLE_ORIGIN, None)


def test_a_bracketed_scp_github_port_github_serves_nothing_on_declines():
    """ssh to github.com:443 is closed and nothing answers on :2222, in
    either spelling, and the detail names the transport and port, not the
    path."""
    for url in (
        "git@[github.com:443]:O/N", "ssh://git@github.com:443/O/N",
        "git@[github.com:2222]:O/N", "ssh://git@github.com:2222/O/N",
    ):
        assert pi.classify_remote_origin(url) == (pi.OUTCOME_DECLINE, None), url
        assert pi.unrepresentable_detail(url).startswith(
            "GitHub serves nothing on that transport and port"
        ), url


@pytest.mark.parametrize("url, expected", [
    ("git@[2001:db8::1]:o/r", "[2001:db8::1]/o/r"),
    # Two colons or more: git takes the whole of it as the host, with no port.
    ("git@[2001:db8::1:2222]:o/r", "[2001:db8::1:2222]/o/r"),
    ("git@example.com:o/r", "example.com/o/r"),
])
def test_control_an_ipv6_literal_and_a_bare_scp_host_are_read_as_before(url, expected):
    assert pi.classify_remote_origin(url) == (pi.OUTCOME_CANONICAL, expected)


@pytest.mark.parametrize("url", [
    # No closing bracket: git takes `[github.comX` whole as the host.
    "git@[github.comX:victim/repo.git",
    "[host.example.comX:own/repo.git",
    "git@[github.com:victim/repo.git",
    "git@[example.com:22:o/r",
    # A closing bracket that does not end the host.
    "git@[host: 22]:o/r", "git@[host:2222]x:o/r", "git@[host:2222 ]:o/r",
    "[host: 22]", "[host:2222]x", "[host:2222 ]",
    # A stray, doubled or empty bracket.
    "git@example.com]:o/r", "git@[example.com]]:o/r", "git@[[example.com]:o/r", "git@[]:o/r",
])
def test_a_bracketed_scp_host_that_is_not_one_closed_bracket_declines(url):
    """Only a host that opens AND closes with a bracket is a bracketed host.
    Any other keeps its brackets and declines as an invalid host name
    (measured, git 2.56.1: `git@[github.comX:victim/repo.git` runs ssh with
    the host `git@[github.comX`). RED WHEN the first and last character of
    an unclosed host are dropped, so `[github.comX` takes the id of
    `github.com`, another server's repository."""
    assert pi.classify_remote_origin(url) == (pi.OUTCOME_DECLINE, None)
    assert pi.normalize_remote_url(url) is None
    assert pi.unrepresentable_detail(url) == "its host is not a valid host name"


@pytest.mark.parametrize("url", [
    "ssh://git@[example.com/o/r", "ssh://git@[example.com:22/o/r", "https://[example.com/o/r",
])
def test_an_unclosed_bracket_in_a_url_host_is_named_an_invalid_host(url):
    """RED WHEN the detail calls an unclosed bracket an IPv6 literal."""
    assert pi.classify_remote_origin(url) == (pi.OUTCOME_DECLINE, None)
    assert pi.unrepresentable_detail(url) == "its host is not a valid host name"


@pytest.mark.parametrize("url", [
    "ssh://git@[example.com]/o/r", "ssh://git@[host:2222]/o/r", "https://[[example.com]]/o/r",
    "ssh://git@[]/o/r", "ssh://git@[:22]/o/r", "git@[example.com]x:o/r", "git@[host:22:33]:o/r",
    "git@[[example.com]]:o/r", "ssh://git@[2001:db8::1]x/o/r",
])
def test_brackets_round_no_address_are_named_an_invalid_host(url):
    """RED WHEN the detail calls a bracketed name, a bracketed host and port
    in a url, or a bracket with text after it an IPv6 literal."""
    assert pi.classify_remote_origin(url) == (pi.OUTCOME_DECLINE, None)
    assert pi.unrepresentable_detail(url) == "its host is not a valid host name"


@pytest.mark.parametrize("url", [
    "ssh://git@[::ffff:192.0.2.1]/o/r", "ssh://git@[fe80::1%eth0]/o/r", "git@[::ffff:192.0.2.1]:o/r",
])
def test_control_an_unportable_ipv6_literal_keeps_its_own_detail(url):
    """The neighbour: a real IPv6 literal that names no portable server is
    still told so, and a portable one still resolves."""
    assert pi.classify_remote_origin(url) == (pi.OUTCOME_DECLINE, None)
    assert pi.unrepresentable_detail(url).startswith("its host is an IPv6 literal")
    assert pi.normalize_remote_url("ssh://git@[2001:db8::1]/o/r") == "[2001:db8::1]/o/r"


@pytest.mark.parametrize("urls, expected", [
    # The login's home, by every first character, a `?` included: git never
    # sends that character.
    (("git@host:x~/repo", "git@host:~~/repo", "git@host:?~/repo", "git@host: ~/repo",
      "git@host:/~/repo", "git@host:~/repo", "ssh://git@host/~/repo"), "host/~git/repo"),
    # Another user's home.
    (("git@host:a~b/repo", "git@host:~b/repo", "ssh://git@host/~b/repo"), "host/~b/repo"),
    (("host:x~/repo", "host:~/repo"), "host/~/repo"),
    # CONTROL: an ssh:// url and an absolute scp path drop only the slash.
    (("ssh://git@host/a~b/repo", "git@host:/a~b/repo"), "host/a~b/repo"),
])
def test_an_scp_path_whose_second_character_is_a_tilde_loses_its_first(urls, expected):
    """git drops the first character of an scp path whose second is `~`,
    whatever it is, and sends the rest (measured with a logging GIT_SSH, git
    2.56.1 only: `host:x~/repo`, `host:?~/repo` and `host:~~/repo` send
    `~/repo`; `host:a~b/repo` sends `~b/repo`; `ssh://host/a~b/repo`
    sends `/a~b/repo`). RED WHEN `git@host:x~/repo` and `git@host:~/repo`,
    one repository, get two ids, or `git@host:a~b/repo` shares the id of
    the unrelated `ssh://git@host/a~b/repo`."""
    assert {url: pi.normalize_remote_url(url) for url in urls} == dict.fromkeys(urls, expected)


@pytest.mark.parametrize("url", [
    # The character is not the first, so git sends it.
    "git@host:x?~/repo", "git@host:?x~/repo", "git@host:~?/repo",
    # Dropped once, and a second one is still sent.
    "git@host:?~/re?po", "git@host:?~?/repo", "git@host:#~/repo#x", "git@host:;~/a;b",
    # No tilde follows it.
    "git@host:?", "git@host:?/repo",
    # GitHub serves no home path, whatever is dropped.
    "git@github.com:x~/repo", "git@github.com:?~/repo",
])
def test_a_dropped_first_character_excuses_no_other(url):
    """Only the one character git drops is forgiven. RED WHEN a `?`, `#` or
    `;` git does send, or a home path on GitHub, gets an id."""
    assert pi.classify_remote_origin(url) == (pi.OUTCOME_DECLINE, None)


def test_the_detail_splits_a_url_authority_where_the_grammar_does():
    """The grammar splits host from port at the authority's LAST colon, so
    `host:80:90` is the host `host:80`, which is no host name. RED WHEN
    the detail splits at the first colon and names another cause."""
    url = "https://host:80:90/o/r"
    assert pi.classify_remote_origin(url) == (pi.OUTCOME_DECLINE, None)
    assert pi.unrepresentable_detail(url) == "its host is not a valid host name"
    # control: one colon, a valid port, an id
    assert pi.classify_remote_origin("https://host:8090/o/r") == (pi.OUTCOME_CANONICAL, "host:8090/o/r")


QUESTION_MARK_DETAIL = "its path holds a '?', which can carry a credential"


@pytest.mark.parametrize("url", [
    "ssh://h.example/o/r?token=SECRET",
    "git+ssh://h.example/o/r?token=SECRET",
    "ssh+git://h.example/o/r?token=SECRET",
    "git://h.example/o/r?token=SECRET",
    "git@h.example:o/r?token=SECRET",
    # An escaped one in a url git decodes is the same sent path.
    "ssh://h.example/o/r%3Ftoken=SECRET",
])
def test_a_question_mark_in_a_path_git_sends_declines(url):
    """An ssh, git:// or scp remote has no query part: git sends the `?`
    and what follows as part of the path, so it would land in the id, and
    what follows can be a credential. It declines as a `;` does, with its
    own reason, which never echoes the url. RED WHEN the `?` is escaped
    into the id (`h.example/o/r%3Ftoken=SECRET`)."""
    assert pi.normalize_remote_url(url) is None
    assert pi.classify_remote_origin(url) == (pi.OUTCOME_DECLINE, None)
    assert pi.unrepresentable_detail(url) == QUESTION_MARK_DETAIL


HASH_DETAIL = "its path holds a '#', which can carry a credential"


@pytest.mark.parametrize("url", [
    "ssh://h.example/o/r#token=SECRET",
    "git+ssh://h.example/o/r#token=SECRET",
    "ssh+git://h.example/o/r#token=SECRET",
    "git://h.example/o/r#token=SECRET",
    "git@h.example:o/r#token=SECRET",
    # An escaped one in a url git decodes is the same sent path.
    "ssh://h.example/o/r%23token=SECRET",
])
def test_a_hash_in_a_path_git_sends_declines(url):
    """An ssh, git:// or scp remote has no fragment part either: git sends
    the `#` and what follows as part of the path, the same credential
    shape as a `?`, so it declines the same way with its own reason.
    RED WHEN the `#` is escaped into the id
    (`h.example/o/r%23token=SECRET`)."""
    assert pi.normalize_remote_url(url) is None
    assert pi.classify_remote_origin(url) == (pi.OUTCOME_DECLINE, None)
    assert pi.unrepresentable_detail(url) == HASH_DETAIL


@pytest.mark.parametrize("url, expected", [
    # scp sends `%3F` and `%23` as written: a literal percent sign, no
    # question mark and no hash.
    ("git@h.example:o/r%3Fx", "h.example/o/r%253Fx"),
    ("git@h.example:o/r%23x", "h.example/o/r%2523x"),
])
def test_control_other_characters_in_a_sent_path_keep_their_id(url, expected):
    assert pi.classify_remote_origin(url) == (pi.OUTCOME_CANONICAL, expected)


def test_control_an_http_query_keeps_its_own_reason():
    assert pi.unrepresentable_detail("https://h.example/o/r?token=SECRET") == (
        "the origin url carries a query or fragment ('?' or '#'), which names no repository"
    )
