"""Release notes must be valid before they merge, not after.

WHAT THIS EXISTS TO STOP
------------------------
``.github/workflows/release.yml`` tags and releases each version bump on main,
taking the tag message and release body from that version's section of the
root ``CHANGELOG.md``. If a malformed section merges, the release job refuses
it after the fact, and every later release waits behind it until main is
fixed. This test runs on every PR (tests.yml runs the suite), so the current
version's section, and every other version section, is checked before it can
merge.

ONE DEFINITION OF THE RULES
---------------------------
The rules and the extraction live only in
``.github/scripts/check-release-notes.sh``. The release workflow calls that
script, and so does this test, so the PR-time check and the release-time
extraction cannot drift apart. This module does not restate the rules; the
negative table below only proves the script still rejects each class of
mistake (a script that accepts everything would otherwise pass the positive
checks).
"""

import json
import re
import subprocess
from pathlib import Path

import pytest

_CHECKER_REL = Path(".github") / "scripts" / "check-release-notes.sh"
_CHANGELOG_REL = Path("CHANGELOG.md")
_PLUGIN_JSON_REL = Path("pact-plugin") / ".claude-plugin" / "plugin.json"


def _source_repo_root():
    """Repo root by a positive marker, or None outside a checkout.

    Same marker as test_local_lint_parity.py and test_ci_collection_scope.py,
    so "not a checkout" (skip) is never confused with "changelog missing"
    (failure).
    """
    for base in Path(__file__).resolve().parents:
        if (base / ".claude-plugin" / "marketplace.json").exists():
            return base
    return None


def _require_checkout():
    root = _source_repo_root()
    if root is None:
        pytest.skip("not running from a repository checkout")
    return root


def _check(root, version, path, out_dir=None):
    """Run the shared checker; return (exit code, reason, message, body).

    With ``out_dir`` the checker also extracts, and message and body are the
    bytes it wrote; otherwise they are None.
    """
    args = ["/bin/bash", str(root / _CHECKER_REL), version, str(path)]
    if out_dir is not None:
        args += [str(out_dir / "msg"), str(out_dir / "body")]
    result = subprocess.run(args, capture_output=True, text=True, timeout=30)
    message = body = None
    if out_dir is not None and result.returncode == 0:
        message = (out_dir / "msg").read_bytes()
        body = (out_dir / "body").read_bytes()
    return result.returncode, result.stdout.strip(), message, body


def _list(root, path):
    """Run the checker's --list mode; return (exit code, versions or reason)."""
    result = subprocess.run(
        ["/bin/bash", str(root / _CHECKER_REL), "--list", str(path)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    return result.returncode, result.stdout.split()


def test_current_version_has_a_valid_changelog_section():
    """The version this PR ships must have a section the release job accepts."""
    root = _require_checkout()
    version = json.loads((root / _PLUGIN_JSON_REL).read_text(encoding="utf-8"))["version"]
    changelog = root / _CHANGELOG_REL
    assert changelog.is_file(), "the repository must have a root CHANGELOG.md"
    code, reason, _, _ = _check(root, version, changelog)
    assert code == 0, (
        f"plugin.json is at {version}, so CHANGELOG.md needs a valid "
        f"'## v{version}: <summary>' section (see the header of "
        f".github/workflows/release.yml): {reason}"
    )


def test_every_changelog_version_section_is_valid():
    """A later edit to an older section must stay valid: the release job may read it.

    The sections are enumerated by the checker itself (--list), so this test
    shares the release job's parser instead of re-implementing it.
    """
    root = _require_checkout()
    code, versions = _list(root, root / _CHANGELOG_REL)
    assert code == 0, f"CHANGELOG.md fails the whole-file checks: {' '.join(versions)}"
    assert versions, "expected at least one '## v<version>: ' section"
    for version in versions:
        code, reason, _, _ = _check(root, version, root / _CHANGELOG_REL)
        assert code == 0, f"CHANGELOG.md v{version}: {reason}"


# A bullet that lost its line break: "- " straight after text. After the end
# of a sentence or a closing mark (. : ) ] " *) it opens as a bullet does here,
# with a letter, a digit, a backtick, a link's [, an _, a parenthesis, a double
# quote or bold. After a word or a backtick it must open with a capital, bold,
# a link or a backtick, so a suspended hyphen ("pre- and post-change", "x86- and
# arm64", "`--flag`- b") is not one.
_GLUED_BULLET = re.compile(
    r"(?:(?<=[.:)\]\"*])- (?:[A-Za-z0-9`\[_(\"]|\*\*))"
    r"|(?:(?<=[A-Za-z0-9`])- (?:[A-Z\[`]|\*\*))"
)


@pytest.mark.parametrize("line", [
    "text ends here.- The id",
    "text ends here.- **The id.** It is",
    "the rule (see above)- `cli.py` reads it",
    "What changes for you:- **Bold** first",
    "a word- Next bullet",
    'the "quoted"- Next bullet',
    "text ends here.- lowercase start",
    "text ends here.- 3 digits first",
    "text ends here.- [a link](x) first",
    "text ends here.- _italic_ first",
    "text ends here.- (a parenthesis) first",
    'text ends here.- "quoted" first',
])
def test_a_glued_bullet_is_caught(line):
    assert _GLUED_BULLET.search(line), line


@pytest.mark.parametrize("line", [
    "- **The id.** It is",
    "  - A nested bullet",
    "a range - Not a bullet, a spaced dash",
    "the --flag-- Name",
    "well-known names",
    "pre- and post-change reads",
    "x86- and arm64 builds",
    "a `--flag`- b option",
])
def test_an_ordinary_line_is_not_a_glued_bullet(line):
    assert not _GLUED_BULLET.search(line), line


def _prose_lines(lines):
    """(number, line) for each line outside a fenced code block, fenced by
    ``` or ~~~ (a fence closes on its own character). An indented code
    block is not recognised and is read as prose, which can only add a false
    alarm, never hide a glued bullet."""
    fence = None
    for number, line in enumerate(lines, 1):
        marker = line.lstrip()[:3]
        if marker in ("```", "~~~") and fence in (None, marker):
            fence = None if fence else marker
            continue
        if fence is None:
            yield number, line


def test_a_fenced_line_is_not_scanned():
    """Control: a line inside a code fence is not prose, so a dash in code
    there is never read as a glued bullet."""
    lines = ["text", "```", "echo a.- B", "```", "after.- B"]
    assert [n for n, _line in _prose_lines(lines)] == [1, 5]
    tilde = ["text", "~~~", "echo a.- B", "```", "still code", "~~~", "after.- B"]
    assert [n for n, _line in _prose_lines(tilde)] == [1, 7]


def test_no_changelog_bullet_is_glued_to_the_line_before():
    """A list item that lost its line break renders inside the previous one."""
    root = _require_checkout()
    lines = (root / _CHANGELOG_REL).read_text(encoding="utf-8").splitlines()
    glued = [n for n, line in _prose_lines(lines) if _GLUED_BULLET.search(line)]
    assert glued == [], f"CHANGELOG.md lines with a bullet glued mid-line: {glued}"


# v4.8.12's release body as it will be published: the per-version notes file
# before the move to CHANGELOG.md (.github/release-notes/v4.8.12.md at
# b505d81, line 3 on), with one intended wording change (the release.yml
# bullet now names CHANGELOG.md sections instead of that file). Extraction
# from CHANGELOG.md must reproduce it byte for byte.
_V4812_MESSAGE = (
    "v4.8.12: backlog ref checks over REST when GraphQL is blocked, "
    "and releases cut by CI (issue #1667)\n"
)
_V4812_BODY = (
    '## Summary\n'
    '\n'
    'In Claude Code cloud sessions the session proxy refuses GitHub '
    'GraphQL, so every ref in `/PACT:next` read `unverifiable` '
    '(#1667). `hooks/shared/backlog.py` keeps GraphQL as the fast path '
    'and adds REST, both as a fallback and for links to other '
    'repositories. This release also moves tagging and releasing into '
    'CI, because cloud sessions get HTTP 403 when they push a tag or '
    'create a release — which is why v4.8.9–v4.8.11 were merged '
    'without tags or releases.\n'
    '\n'
    '## What landed\n'
    '\n'
    '- Repo slug without GraphQL: `GH_REPO`, then the raw `origin` '
    'URL, then `gh repo view` run inside the project and used only '
    'when it answers github.com. Ambiguous remotes are refused and the '
    'remote URL is never echoed.\n'
    '- REST fallback on a whole-request GraphQL error body: refs '
    'de-duplicated and checked over `gh api --hostname github.com`, up '
    'to 8 in parallel and at most 25, under the same 5 s deadline as '
    'GraphQL. Pending or capped refs read `unverifiable` with a '
    'reason; `GH_HOST` is removed from every child environment.\n'
    '- REST bodies are converted to the GraphQL node shape, so '
    '`_ref_outcome` decides every bucket on both paths; one pure '
    '`_classify_ref` drives read, write and abandoned-work checks, '
    'with bounded issue numbers and linear-time link detection.\n'
    '- Tests: tracker tests moved to `test_backlog_rest_fallback.py` '
    'behind a `_backlog_tracker_guard.py` that fails any real `gh` '
    'call; 155 → 214 tests, 100% line and branch coverage of the new '
    'tracker functions, 43 of 44 mutations caught.\n'
    '- `.github/workflows/release.yml`: on every push to main it gives '
    'each `plugin.json` version bump since v4.8.8 an annotated tag and '
    'a release — tag message and notes from '
    "that version's section of `CHANGELOG.md`, only the highest version "
    'marked Latest. It is idempotent, stops on a tag pointing at the '
    'wrong commit or a missing or invalid `CHANGELOG.md` section, and '
    'authors as the owner of an optional `RELEASE_TOKEN`.\n'
    '\n'
    '## Why\n'
    '\n'
    'A tracker check that is always `unverifiable` in the cloud gives '
    '`/PACT:next` nothing to reconcile. The REST path was checked live '
    'in a cloud session: real refs, including other-repo and comment '
    'links, resolved in about 1 s with correct outcomes. Release '
    'automation closes the other cloud gap for good: the first run '
    'after this merge creates v4.8.9, v4.8.10 and v4.8.11, then '
    'v4.8.12 as Latest.\n'
)


def test_v4812_extraction_matches_the_published_notes(tmp_path):
    root = _require_checkout()
    code, reason, message, body = _check(root, "4.8.12", root / _CHANGELOG_REL, tmp_path)
    assert code == 0, reason
    assert message == _V4812_MESSAGE.encode("utf-8")
    assert body == _V4812_BODY.encode("utf-8")


_GOOD = b"## v1.2.3: short summary\n\n### Summary\n\nText.\n"

# Reasons the checker gives for the restricted-grammar rules.
_FENCE = "code fences"
_HTML = "HTML blocks"
_RULE = "a line of only = or -"
_VHEAD = "a version heading must be exactly"
_H12 = "inside a version section use ### or deeper"
_DISCLOSURE = "<details> or <summary>"

# The reason the checker gives for any byte outside the line-1 allowlist.
_ALLOW = "may contain only printable ASCII, em dash or en dash"


@pytest.mark.parametrize(
    "label, content, expected_reason",
    [
        ("missing colon", b"## v1.2.3 short summary\n\nbody\n", _VHEAD),
        ("heading names another version", b"## v1.2.4: summary\n\nbody\n", "no section for v1.2.3"),
        ("no heading", b"v1.2.3: summary\n\nbody\n", "no section for v1.2.3"),
        ("empty summary", b"## v1.2.3:    \n\nbody\n", "empty summary"),
        ("carriage return", b"## v1.2.3: summary\r\n\nbody\n", "carriage return"),
        ("escape and bell", b"## v1.2.3: \x1b]0;x\x07t \x1b[31mred\n\nbody\n", _ALLOW),
        ("tab", b"## v1.2.3: a\tb\n\nbody\n", _ALLOW),
        ("C1 CSI as UTF-8", b"## v1.2.3: a \xc2\x9b31m\n\nbody\n", _ALLOW),
        # Not valid UTF-8, including the lone 8-bit CSI byte.
        ("lone 8-bit CSI 0x9b", b"## v1.2.3: a \x9b31m\n\nbody\n", _ALLOW),
        ("byte 0xff", b"## v1.2.3: a \xff\n\nbody\n", _ALLOW),
        ("truncated sequence", b"## v1.2.3: a \xe2\x80\n\nbody\n", _ALLOW),
        ("overlong encoding", b"## v1.2.3: a \xc0\xaf\n\nbody\n", _ALLOW),
        ("surrogate", b"## v1.2.3: a \xed\xa0\x80\n\nbody\n", _ALLOW),
        ("past U+10FFFF", b"## v1.2.3: a \xf4\x90\x80\x80\n\nbody\n", _ALLOW),
        # Invisible and reordering format characters.
        ("RLO U+202E", "## v1.2.3: a \u202e b\n\nbody\n".encode(), _ALLOW),
        ("LRE U+202A", "## v1.2.3: a \u202a b\n\nbody\n".encode(), _ALLOW),
        ("LRI U+2066", "## v1.2.3: a \u2066 b\n\nbody\n".encode(), _ALLOW),
        ("PDI U+2069", "## v1.2.3: a \u2069 b\n\nbody\n".encode(), _ALLOW),
        ("LRM U+200E", "## v1.2.3: a \u200e b\n\nbody\n".encode(), _ALLOW),
        ("RLM U+200F", "## v1.2.3: a \u200f b\n\nbody\n".encode(), _ALLOW),
        ("ALM U+061C", "## v1.2.3: a \u061c b\n\nbody\n".encode(), _ALLOW),
        ("ZWSP U+200B", "## v1.2.3: a \u200b b\n\nbody\n".encode(), _ALLOW),
        ("ZWJ U+200D", "## v1.2.3: a \u200d b\n\nbody\n".encode(), _ALLOW),
        ("word joiner U+2060", "## v1.2.3: a \u2060 b\n\nbody\n".encode(), _ALLOW),
        ("BOM U+FEFF", "## v1.2.3: a \ufeff b\n\nbody\n".encode(), _ALLOW),
        ("line separator U+2028", "## v1.2.3: a \u2028 b\n\nbody\n".encode(), _ALLOW),
        ("paragraph separator U+2029", "## v1.2.3: a \u2029 b\n\nbody\n".encode(), _ALLOW),
        ("soft hyphen U+00AD", "## v1.2.3: a \u00ad b\n\nbody\n".encode(), _ALLOW),
        ("past U+10FFFF, lead F5", b"## v1.2.3: a \xf5\x80\x80\x80\n\nbody\n", _ALLOW),
        ("past U+10FFFF, 5-byte F8", b"## v1.2.3: a \xf8\x88\x80\x80\x80\n\nbody\n", _ALLOW),
        ("TAG character U+E0041", "## v1.2.3: a \U000e0041 b\n\nbody\n".encode(), _ALLOW),
        ("DEL", b"## v1.2.3: a\x7fb\n\nbody\n", _ALLOW),
        # Ordinary non-ASCII text is outside the allowlist too.
        ("accented letter", "## v1.2.3: caf\u00e9\n\nbody\n".encode(), _ALLOW),
        ("no-break space U+00A0", "## v1.2.3: a\u00a0b\n\nbody\n".encode(), _ALLOW),
        ("CJK", "## v1.2.3: a \u4e2d\n\nbody\n".encode(), _ALLOW),
        ("emoji", "## v1.2.3: a \U0001f600\n\nbody\n".encode(), _ALLOW),
        ("narrow no-break space U+202F", "## v1.2.3: a\u202fb\n\nbody\n".encode(), _ALLOW),
        # Byte neighbours of the two allowed dashes (E2 80 93 / E2 80 94),
        # and the two-byte prefix they share left on its own.
        ("hyphen U+2010", "## v1.2.3: a \u2010 b\n\nbody\n".encode(), _ALLOW),
        ("figure dash U+2012", "## v1.2.3: a \u2012 b\n\nbody\n".encode(), _ALLOW),
        ("horizontal bar U+2015", "## v1.2.3: a \u2015 b\n\nbody\n".encode(), _ALLOW),
        ("stray E2 80", b"## v1.2.3: a \xe2\x80 b\n\nbody\n", _ALLOW),
        ("stray E2", b"## v1.2.3: a \xe2 b\n\nbody\n", _ALLOW),
        # NUL anywhere in the file.
        ("NUL in line 1", b"## v1.2.3: a\x00b\n\nbody\n", "NUL byte"),
        ("NUL in the body", b"## v1.2.3: summary\n\nbody\x00more\n", "NUL byte"),
        ("NUL-only body", b"## v1.2.3: summary\n\n\x00\n", "NUL byte"),
        ("no body", b"## v1.2.3: summary\n\n   \n", "no release notes"),
        ("empty file", b"", "no section for v1.2.3"),
        # Section structure.
        (
            "duplicate section",
            b"## v1.2.3: one\n\nbody\n\n## v1.2.3: two\n\nbody\n",
            "duplicate section",
        ),
        (
            "missing section among others",
            b"# Changelog\n\n## v1.2.4: newer\n\nx\n\n## v1.2.2: older\n\ny\n",
            "no section for v1.2.3",
        ),
        ("version prefix only (v1.2.30)", b"## v1.2.30: other\n\nbody\n", "no section for v1.2.3"),
        (
            "empty body before the next heading",
            b"## v1.2.3: summary\n\n\n## v1.2.2: older\n\nbody\n",
            "no release notes",
        ),
        # Earlier fence repros: all rejected now, since fences are refused.
        # Reviewer repro (a): a ~~~ fence shown inside a ``` block, with an
        # example version heading in it.
        (
            "version heading inside nested example fences",
            b"## v1.2.3: a\n\n```\n~~~\n## v0.0.1: example heading\n~~~\n```\n\n"
            b"### What landed\n\n- IMPORTANT BULLET\n",
            _FENCE,
        ),
        # Repro (c): an indented fence around a column-0 version heading.
        (
            "indented fence around a version heading",
            b"## v1.2.3: a\n\n  ```\n## v1.2.2: inside\n  ```\n\nafter\n",
            _FENCE,
        ),
        (
            "closing line with an info string does not close",
            b"## v1.2.3: a\n\n```\ncode\n``` not-a-close\n\n## v1.2.2: b\n\nx\n",
            _FENCE,
        ),
        ("unclosed fence", b"## v1.2.3: a\n\nbody\n\n```\ncode\n", _FENCE),
        (
            "unclosed fence before the next section",
            b"## v1.2.3: a\n\n```\ncode\n\n## v1.2.2: b\n\nx\n",
            _FENCE,
        ),
        (
            "version heading indented 1-3 spaces",
            b"## v1.2.3: a\n\nbody\n\n  ## v1.2.2: b\n\nx\n",
            _VHEAD,
        ),
        # HTML comments: GitHub hides their text.
        (
            "section hidden in an HTML comment",
            b"<!-- draft\n## v1.2.3: HIDDEN\n\nHIDDEN BODY\n-->\n\n## v1.2.2: b\n\nx\n",
            "HTML comment",
        ),
        (
            "visible malformed heading plus a hidden valid one",
            b"## v1.2.3 visible looks fine\n\nnotes\n<!--\n## v1.2.3: HIDDEN\n\nHIDDEN\n-->\n",
            "HTML comment",
        ),
        (
            "malformed heading beside a valid one",
            b"## v1.2.3: valid\n\nnotes\n\n## v1.2.3 also this\n\nmore\n",
            _VHEAD,
        ),
        ("CRLF in the body", b"## v1.2.3: a\n\nbody line\r\nmore\n", "carriage return"),
        # The restricted grammar: constructs the checker refuses to model.
        # Code fences, wherever they appear (closes D-1 and D-3 by construction).
        (
            "fence opened on a list-marker line (markerfence)",
            b"## v1.2.3: lists\n\n- ```\n  x\n  ```\n\n### What landed\n\n- BULLET\n",
            _FENCE,
        ),
        ("fence after a numbered marker", b"## v1.2.3: a\n\n1. ```\n   x\n   ```\n", _FENCE),
        ("top-level fence", b"## v1.2.3: a\n\n```\ncode\n```\n", _FENCE),
        ("tilde fence", b"## v1.2.3: a\n\n~~~\ncode\n~~~\n", _FENCE),
        ("inline triple backtick", b"## v1.2.3: a\n\nuse ```x``` here\n", _FENCE),
        ("fence with an info string", b"## v1.2.3: a\n\n```py\nx = 1\n```\n", _FENCE),
        ("fence in the preamble", b"```\nx\n```\n\n## v1.2.3: a\n\nbody\n", _FENCE),
        # HTML blocks.
        ("<pre> block", b"## v1.2.3: a\n\n<pre>\n## v1.2.2: x\n</pre>\n", _HTML),
        ("<script> block", b"## v1.2.3: a\n\nbody\n\n<script>alert(1)</script>\n", _HTML),
        ("<details> block", b"## v1.2.3: a\n\n<details>\n\nhidden\n\n</details>\n", _DISCLOSURE),
        ("indented HTML block", b"## v1.2.3: a\n\n   <div>\nx\n", _HTML),
        # Setext underlines, thematic breaks, front matter.
        ("setext === underline", b"## v1.2.3: a\n\nTitle\n===\n\nbody\n", _RULE),
        ("setext --- underline", b"## v1.2.3: a\n\nTitle\n---\n\nbody\n", _RULE),
        ("front matter", b"---\ntitle: x\n---\n\n## v1.2.3: a\n\nbody\n", _RULE),
        ("thematic break", b"## v1.2.3: a\n\nbody\n\n ----- \n\nmore\n", _RULE),
        # Version headings that are not canonical (D-2, widened).
        ("capital V", b"## v1.2.3: a\n\nbody\n\n## V1.2.2: caps\n\nleak\n", _VHEAD),
        ("no space after ##", b"## v1.2.3: a\n\nbody\n\n##v1.2.2: nospace\n\nleak\n", _VHEAD),
        (
            "Keep a Changelog bracket form",
            b"## v1.2.3: a\n\nbody\n\n## [1.2.2] - 2026-10-26\n\nleak\n",
            _VHEAD,
        ),
        ("h1 version heading", b"## v1.2.3: a\n\nbody\n\n# v1.2.2: h1\n\nleak\n", _VHEAD),
        ("h3 version heading", b"## v1.2.3: a\n\nbody\n\n### v1.2.2: h3\n\nleak\n", _VHEAD),
        ("quoted version heading", b"## v1.2.3: a\n\nbody\n\n> ## v1.2.2: x\n", _VHEAD),
        ("list-item version heading", b"## v1.2.3: a\n\nbody\n\n- ## v1.2.2: x\n", _VHEAD),
        ("indented-code version line", b"## v1.2.3: a\n\nbody\n\n    ## v1.2.2: x\n", _VHEAD),
        # `## vNEXT` is not version-like (no digit), but after the first
        # section any non-version #/## heading is rejected (H-1).
        ("non-numeric version", b"## v1.2.3: a\n\nbody\n\n## vNEXT: later\n\nleak\n", _H12),
        # H-1: a non-version level-1/2 heading after the first section would
        # render as its own section but be published in the one above.
        (
            "[Unreleased] between sections",
            b"## v1.2.4: a\n\nx\n\n## [Unreleased]\n\nwip\n\n## v1.2.3: b\n\ny\n",
            _H12,
        ),
        ("[Unreleased 1.2.4]", b"## v1.2.3: a\n\nbody\n\n## [Unreleased 1.2.4]\n\nwip\n", _H12),
        ("## Upcoming", b"## v1.2.3: a\n\nbody\n\n## Upcoming\n\nwip\n", _H12),
        ("## Version x.y.z", b"## v1.2.3: a\n\nbody\n\n## Version 1.2.2: x\n\nleak\n", _H12),
        ("## Release x.y.z", b"## v1.2.3: a\n\nbody\n\n## Release 1.2.2\n\nleak\n", _H12),
        ("# Title after a section", b"## v1.2.3: a\n\nbody\n\n# Title\n\nmore\n", _H12),
        ("> ## Note after a section", b"## v1.2.3: a\n\nbody\n\n> ## Note\n", _H12),
        ("## VSM in a section", b"## v1.2.3: a\n\nbody\n\n## VSM\n\nmore\n", _H12),
        # H-2: collapsible HTML anywhere, even inline or in code spans.
        ("inline <details>", b"## v1.2.3: a\n\ntext <details> more\n", _DISCLOSURE),
        ("inline <summary>", b"## v1.2.3: a\n\nsee <Summary>x</Summary>\n", _DISCLOSURE),
        # H-3: autolinks are not modelled; a line led by one is an HTML block.
        ("line led by an autolink", b"## v1.2.3: a\n\n<https://example.com> docs\n", _HTML),
    ],
)
def test_checker_rejects(tmp_path, label, content, expected_reason):
    root = _require_checkout()
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_bytes(content)
    code, reason, _, _ = _check(root, "1.2.3", changelog)
    assert code == 1, f"{label}: expected rejection, got exit {code} ({reason})"
    assert expected_reason in reason, f"{label}: unexpected reason {reason!r}"


def test_checker_accepts_ascii_and_the_two_dashes(tmp_path):
    """The allowlist: printable ASCII (all of it), em dash and en dash."""
    root = _require_checkout()
    changelog = tmp_path / "CHANGELOG.md"
    summary = "plain ASCII !\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~ 0-9 \u2014 em \u2013 en \u2014\u2013"
    changelog.write_bytes(_GOOD.replace(b"short summary", summary.encode("utf-8")))
    code, reason, message, _ = _check(root, "1.2.3", changelog, tmp_path)
    assert code == 0, reason
    assert message == f"v1.2.3: {summary}\n".encode("utf-8")


def test_extraction_picks_one_section_trims_and_promotes(tmp_path):
    """Only this version's section; blank edges trimmed; ### promoted to ##.

    A body may follow its heading without a blank line, and the neighbouring
    sections (one newer above, one older below) contribute nothing.
    """
    root = _require_checkout()
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_bytes(
        b"# Changelog\n\nPreamble.\n\n"
        b"## v1.2.4: newer\n\n### Summary\n\nnewer body\n\n"
        b"## v1.2.3: this one\n### Summary\n\nline\n\n#### Detail\n\nmore\n\n\n"
        b"## v1.2.2: older\n\n### Summary\n\nolder body\n"
    )
    code, reason, message, body = _check(root, "1.2.3", changelog, tmp_path)
    assert code == 0, reason
    assert message == b"v1.2.3: this one\n"
    assert body == b"## Summary\n\nline\n\n### Detail\n\nmore\n"


def test_section_ends_only_at_the_next_version_heading(tmp_path):
    """Subheadings (### and deeper) stay in the body; only `## vX.Y.Z: ` ends it.

    `### Validation` starts with a V but is not version-like. (A `##`
    subheading inside a section is rejected instead: see the reject table.)
    """
    root = _require_checkout()
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_bytes(
        b"## v1.2.3: boundaries\n\n### Summary\n\n### Something\n\ntext\n\n"
        b"### Validation\n\n#### Deep\n\nend\n\n"
        b"## v1.2.2: older\n\nolder\n"
    )
    code, reason, _, body = _check(root, "1.2.3", changelog, tmp_path)
    assert code == 0, reason
    assert body == (
        b"## Summary\n\n## Something\n\ntext\n\n## Validation\n\n### Deep\n\nend\n"
    )


@pytest.mark.parametrize(
    "label, content",
    [
        ("[Unreleased] above the newest version", b"## [Unreleased]\n\nwip\n\n## v1.2.3: a\n\nbody\n"),
        ("### Notes inside a section", b"## v1.2.3: a\n\n### Notes\n\nbody\n"),
        ("# comment in indented code", b"## v1.2.3: a\n\nRun:\n\n    # install it\n    make\n"),
        # BB-5: these are not version headings.
        ("- #1667 issue bullet", b"## v1.2.3: a\n\n- #1667 fix\n"),
        ("#1667 at line start", b"## v1.2.3: a\n\n#1667 at line start\n"),
        ("### VSM", b"## v1.2.3: a\n\n### VSM\n\nbody\n"),
        ("### VS Code", b"## v1.2.3: a\n\n### VS Code\n\nbody\n"),
        # I-1: seven #s are not an ATX heading (CommonMark allows 1-6), so a
        # version-like text after them is plain text, not a version heading.
        ("seven hashes", b"## v1.2.3: a\n\n####### 1.2.3 not a heading\n\nbody\n"),
    ],
)
def test_checker_accepts_grammar_edge_cases(tmp_path, label, content):
    root = _require_checkout()
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_bytes(content)
    code, reason, _, _ = _check(root, "1.2.3", changelog)
    assert code == 0, f"{label}: {reason}"
    code, versions = _list(root, changelog)
    assert code == 0, f"{label}: {versions}"


def test_list_mode_rejects_a_malformed_version_heading(tmp_path):
    root = _require_checkout()
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_bytes(b"## v1.2.3: fine\n\nx\n\n## v1.2 broken\n\ny\n")
    code, output = _list(root, changelog)
    assert code == 1 and "must be" in " ".join(output)


def test_checker_accepts_a_large_body(tmp_path):
    """A body far past the 64 KB pipe buffer must be accepted, every time.

    The body check once piped `tail` into `grep -q` under pipefail; grep
    exiting on its first match sent tail SIGPIPE, and the check then
    rejected valid notes at random (a 200 KB body: 20 rejections in 20
    runs). Ten runs here make a regression all but certain to show.
    """
    root = _require_checkout()
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_bytes(
        b"## v1.2.3: big\n\n" + (b"x" * 79 + b"\n") * 2600 + b"\n## v1.2.2: older\n\ny\n"
    )
    assert changelog.stat().st_size > 200_000
    for attempt in range(10):
        code, reason, _, body = _check(root, "1.2.3", changelog, tmp_path)
        assert code == 0, f"attempt {attempt}: {reason}"
        assert body == (b"x" * 79 + b"\n") * 2600


def test_checker_refuses_a_version_that_is_not_semver(tmp_path):
    root = _require_checkout()
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_bytes(_GOOD)
    code, reason, _, _ = _check(root, "1.2", changelog)
    assert code == 1 and "not X.Y.Z" in reason


def test_the_changelog_says_a_tilde_path_gets_its_own_id():
    """The release notes state that the `~` and no-`~` spellings of one
    plain-ssh home path get two ids, as SKILL.md does
    (test_memory_skill_prose_agreement.py pins the SKILL.md side)."""
    root = _require_checkout()
    changelog = (root / _CHANGELOG_REL).read_text(encoding="utf-8")
    assert (
        "So a path written with `~` gets a different id from the same directory "
        "written without it"
    ) in changelog
