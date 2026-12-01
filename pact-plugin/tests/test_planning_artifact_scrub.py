"""
Tests for planning-artifact scrub discipline in LLM-loaded markdown.

Background: Planning-artifact patterns (PR/issue refs, SHAs, version markers,
in-session task IDs, letter-cycle labels) are forbidden in files that load
into the LLM's context at runtime — per the LLM-load distinction pin in user
CLAUDE.md, which names four session-loaded directories: agents/*.md,
skills/*/SKILL.md, protocols/*.md and commands/*.md.

This test scans those four plus the two on-demand instruction surfaces,
reference/*.md and templates/*.md. An agent opens them one hop from an
instruction (session_init's in-process-mode notice tells agents to read
reference/unattended-runs.md, the protocols SSOT links
reference/vsm-glossary.md, and an opened template instructs the reader who
opened it), so an unscoped demand there misleads the same way a
session-loaded one does.

Rationale (from the pin): these files load every session; planning artifacts
become dead pointers (no tracker access), consume context, and undermine
project-agnostic posture. The repo must self-describe through behavioral
language; provenance refs belong in commit messages and PR descriptions.

This test walks the LLM-loaded directories enumerated below and scans each
.md file for planning-artifact regex patterns. Legitimate retentions
(fictional example data, external-tracker refs, markdown anchor links,
operational IDs, behavioral provenance via memory IDs) are exempt via
either:

  1. Same-line trailing `<!-- planning-artifact-exempt: <reason> -->` marker.
  2. Preceding-line `<!-- planning-artifact-exempt: <reason> -->` marker.
  3. Block-bracketed pair:
     `<!-- planning-artifact-exempt-block: <reason> -->` ...
     `<!-- planning-artifact-exempt-block-end -->`
     exempts every line between the two markers (inclusive of neither —
     the markers themselves don't contain artifacts). Useful for fenced
     code blocks demonstrating operational sample output where each line
     might mention an exempt operational ID.
  4. Whole-file `<!-- planning-artifact-exempt-file: <reason> -->` marker
     at the top of the file (for files that intentionally demonstrate
     planning-artifact-shaped example data, like pact-memory's example
     memory entries).

Pattern catalog (regex strings are raw to silence escape warnings):

  - PR/issue refs:        ``#\\d{2,4}`` not preceded by ``&`` (HTML entities
                          like ``&#039;``) and not followed by ``-`` or
                          a letter (markdown anchors like
                          ``#12-completion-authority`` or
                          ``#section-heading``).
  - SHA-looking:          7-12 hex chars with at least one letter AND one
                          digit (skips phone numbers, timestamps, message
                          IDs that are pure-digit; skips English words
                          that are pure-letter).
  - Version markers:      ``\\bv\\d+\\.\\d+\\.\\d+\\b``.
  - In-session task IDs:  ``\\bTask #\\d+``.
  - Letter-cycle labels:  ``\\bCommit [A-Z]\\b`` and
                          ``\\bBug [A-Z] dispatch\\b``.

The catalog is conservative: bias toward false-negative (some patterns
may slip through) over false-positive (block legitimate retentions).
False-positives ARE catchable via the explicit exempt marker; over-firing
on legitimate content would block routine doc work.

If a future PR re-introduces an unmarked planning artifact, this test
fails with file:line + matched pattern + suggested action, surfacing
the regression at PR time rather than at next-session context-load.
"""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from fixtures.tracked_files import LLM_LOADED_DIRECTORY_NAMES, census_directory
from fixtures.tracked_files import tracked_glob as _tracked_glob


# ─── Directory scope ─────────────────────────────────────────────────────────

PACT_PLUGIN_ROOT = Path(__file__).parent.parent

# The shared census (tests/fixtures/tracked_files.py), as paths.
LLM_LOADED_DIRECTORIES = tuple(
    PACT_PLUGIN_ROOT / name for name in LLM_LOADED_DIRECTORY_NAMES
)


# ─── Pattern catalog ─────────────────────────────────────────────────────────

# PR/issue refs: digits-only after `#`, 2-4 digits, with two false-positive
# guards:
#   - Negative lookbehind for `&` to skip HTML entities like `&#039;`.
#   - Negative lookahead for `-` or alpha to skip markdown anchor links
#     like `#12-completion-authority` and `#section-heading`.
# The negative-lookahead `(?![\w-])` after the digit run forbids any
# word-character (letter, digit, underscore) or hyphen continuation —
# legitimate PR refs are bounded by whitespace, punctuation, or end-of-line.
_RE_PR_ISSUE = re.compile(r"(?<!&)#\d{2,4}(?![\w-])")

# SHA-looking: 7-12 hex chars, must contain BOTH at least one letter AND
# at least one digit. Skips pure-digit runs (phone numbers, timestamps,
# message IDs) and pure-letter runs (English words).
_RE_SHA_LOOKING = re.compile(
    r"\b(?=[0-9a-f]*[a-f])(?=[0-9a-f]*\d)[0-9a-f]{7,12}\b"
)

# Version markers: literal vX.Y.Z with word boundary.
_RE_VERSION = re.compile(r"\bv\d+\.\d+\.\d+\b")

# In-session task IDs: `Task #N` with at least one digit.
_RE_TASK_ID = re.compile(r"\bTask #\d+")

# Letter-cycle labels: `Commit A`/`Bug A dispatch` shape.
_RE_COMMIT_LETTER = re.compile(r"\bCommit [A-Z]\b")
_RE_BUG_LETTER = re.compile(r"\bBug [A-Z] dispatch\b")


@dataclass(frozen=True)
class PatternSpec:
    name: str
    pattern: re.Pattern[str]
    suggestion: str


PATTERN_CATALOG = (
    PatternSpec(
        name="pr_or_issue_ref",
        pattern=_RE_PR_ISSUE,
        suggestion=(
            "Strip the planning artifact and keep only the behavioral "
            "description. If the reference is a legitimate external-tracker "
            "ref (e.g., upstream-project issue) or fictional example data, "
            "add `<!-- planning-artifact-exempt: <reason> -->` on the "
            "preceding line or trailing same-line."
        ),
    ),
    PatternSpec(
        name="sha_looking",
        pattern=_RE_SHA_LOOKING,
        suggestion=(
            "Strip the commit SHA and reference the behavioral provenance by "
            "name instead. If the value is a memory ID, cron entry ID, or "
            "other operational identifier, add an exempt marker."
        ),
    ),
    PatternSpec(
        name="version_marker",
        pattern=_RE_VERSION,
        suggestion=(
            "Strip the version pin. Plugin version lives in the canonical "
            "4 files (plugin.json, marketplace.json, README.md, "
            "pact-plugin/README.md); LLM-loaded docs should be version-"
            "agnostic. Exempt-mark legitimate external-tool versions "
            "(e.g., GitHub Action refs)."
        ),
    ),
    PatternSpec(
        name="in_session_task_id",
        pattern=_RE_TASK_ID,
        suggestion=(
            "In-session task IDs are ephemeral; strip and describe the role "
            "(e.g., 'the architect task') instead. Exempt-mark sample-output "
            "blocks demonstrating task-tool shape."
        ),
    ),
    PatternSpec(
        name="commit_letter",
        pattern=_RE_COMMIT_LETTER,
        suggestion=(
            "Letter-cycle labels (Commit A/B/...) are planning artifacts. "
            "Describe the change by its behavioral content instead."
        ),
    ),
    PatternSpec(
        name="bug_letter",
        pattern=_RE_BUG_LETTER,
        suggestion=(
            "Letter-cycle bug labels are planning artifacts. Describe the "
            "bug by its symptom or behavioral signature instead."
        ),
    ),
)


# ─── Exempt-marker shapes ────────────────────────────────────────────────────

# Inline marker (same-line or preceding-line). Matches the bare form
# `planning-artifact-exempt:` and the file-level form
# `planning-artifact-exempt-file:` — both shapes carry an exemption.
# The block-start / block-end markers are matched separately so the
# block-spanning semantic does not bleed into single-line scope.
_EXEMPT_INLINE = re.compile(
    r"<!--\s*planning-artifact-exempt(?:-file)?:\s*[^>]*-->"
)
_EXEMPT_FILE_HEADER = re.compile(
    r"<!--\s*planning-artifact-exempt-file:\s*[^>]*-->"
)
_EXEMPT_BLOCK_START = re.compile(
    r"<!--\s*planning-artifact-exempt-block:\s*[^>]*-->"
)
_EXEMPT_BLOCK_END = re.compile(
    r"<!--\s*planning-artifact-exempt-block-end\s*-->"
)


def _file_is_whole_exempt(text: str) -> bool:
    """A file is whole-exempt if a `planning-artifact-exempt-file` HTML
    comment appears anywhere in the first 30 lines. The 30-line window
    covers frontmatter (YAML) + initial doc header + intro paragraph."""
    head = "\n".join(text.splitlines()[:30])
    return _EXEMPT_FILE_HEADER.search(head) is not None


def _block_exempt_indices(lines: list[str]) -> set[int]:
    """Return the set of 0-based line indices that fall between a
    `planning-artifact-exempt-block:` start marker and its matching
    `planning-artifact-exempt-block-end` marker.

    Lines containing the start/end markers themselves are NOT in the set;
    only lines BETWEEN them are exempt. Unmatched block-start (no closing
    marker before end-of-file) raises no error and exempts to EOF — the
    permissive choice given the scanner's overall lean toward false-
    negative over false-positive.

    Two-layer marker-line design: this function returns ONLY the
    between-marker line indices. The marker-line exemption itself
    (the start/end marker lines may legitimately quote an exempt
    token in their reason text) is handled by the companion
    `_line_is_exempt` below, which composes this function's result
    with same-line inline markers, marker-lines themselves, and
    preceding-line markers."""
    exempt: set[int] = set()
    in_block = False
    for idx, line in enumerate(lines):
        if _EXEMPT_BLOCK_START.search(line):
            in_block = True
            continue
        if _EXEMPT_BLOCK_END.search(line):
            in_block = False
            continue
        if in_block:
            exempt.add(idx)
    return exempt


def _unmatched_block_start_lines(lines: list[str]) -> list[int]:
    """Return the 1-based line number(s) of `planning-artifact-exempt-block:`
    start marker(s) that leave the exempt region still-open at EOF (i.e.,
    cause silent exemption to EOF).

    Matches the existing `_block_exempt_indices` parser's actual semantics,
    which uses a single-level boolean (`in_block`) rather than a stack:

      - A start while not in_block opens the region.
      - A start while already in_block is a no-op (already exempting).
      - An end while in_block closes the region.
      - An end while not in_block is inert (orphan).

    Under this semantic, the stealth-exempt-to-EOF condition holds iff
    `in_block` is still True at EOF. The OFFENDING start is the one that
    opened the currently-unclosed region — i.e., the most recent start
    that transitioned in_block False→True without a subsequent end.

    Scope: only unmatched STARTS are reported. Orphan ENDs are inert per
    the existing parser and not a stealth-exempt risk. Inner repeat-starts
    inside an already-open block are also not flagged — they do not change
    the stealth-exempt set; the one to fix is the still-open outer start.

    See `test_block_exempt_unmatched_start_exempts_to_eof` (existing) for
    the load-bearing pin of the permissive-by-design parser; this helper
    is an ADDITIVE lint surface that reports the offending start so a PR
    can fail-fast rather than ship a silent EOF-exemption."""
    in_block = False
    open_at: int | None = None
    for idx, line in enumerate(lines):
        if _EXEMPT_BLOCK_START.search(line):
            if not in_block:
                in_block = True
                open_at = idx + 1
            continue
        if _EXEMPT_BLOCK_END.search(line):
            in_block = False
            open_at = None
    return [open_at] if open_at is not None else []


def _line_is_exempt(
    lines: list[str], idx: int, block_exempt: set[int]
) -> bool:
    """A match on `lines[idx]` is exempt if:
      - The same line carries an inline `planning-artifact-exempt` marker, OR
      - The same line IS itself a block-start or block-end marker (the
        marker's reason text may legitimately quote an exempt token), OR
      - The preceding line carries an inline marker, OR
      - The line falls inside a `planning-artifact-exempt-block: ... -end`
        pair.
    `idx` is 0-based."""
    if idx in block_exempt:
        return True
    line = lines[idx]
    if _EXEMPT_INLINE.search(line):
        return True
    if _EXEMPT_BLOCK_START.search(line) or _EXEMPT_BLOCK_END.search(line):
        return True
    if idx > 0 and _EXEMPT_INLINE.search(lines[idx - 1]):
        return True
    return False


# ─── Scan logic ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Violation:
    file_path: Path
    line_number: int  # 1-based
    pattern_name: str
    match_text: str
    line_text: str
    suggestion: str

    def format(self, root: Path) -> str:
        try:
            relpath = self.file_path.relative_to(root)
        except ValueError:
            relpath = self.file_path
        return (
            f"  {relpath}:{self.line_number} [{self.pattern_name}] "
            f"matched {self.match_text!r}\n"
            f"    line: {self.line_text.strip()[:160]}\n"
            f"    fix:  {self.suggestion}"
        )


def _scan_file(path: Path) -> list[Violation]:
    """Scan one .md file for unmarked planning-artifact patterns."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    if _file_is_whole_exempt(text):
        return []
    lines = text.splitlines()
    block_exempt = _block_exempt_indices(lines)
    violations: list[Violation] = []
    for idx, line in enumerate(lines):
        if _line_is_exempt(lines, idx, block_exempt):
            continue
        for spec in PATTERN_CATALOG:
            for m in spec.pattern.finditer(line):
                violations.append(
                    Violation(
                        file_path=path,
                        line_number=idx + 1,
                        pattern_name=spec.name,
                        match_text=m.group(0),
                        line_text=line,
                        suggestion=spec.suggestion,
                    )
                )
    return violations


def _population(directory: Path) -> list[Path]:
    """Tracked .md files under one LLM-loaded directory, recursively.

    A working-tree walk reads an untracked scratch file as a shipped one.
    """
    return sorted(_tracked_glob(directory, "**/*.md", allow_empty=True))


def _census_population(directory: Path) -> list[Path]:
    """The population of one directory of the shared census.

    A layout that does not ship the directory skips or raises here, by the
    shared rule in the fixture, so no caller scans nothing and passes.
    """
    return _population(census_directory(PACT_PLUGIN_ROOT, directory.name))


def _scan_directory(directory: Path) -> list[Violation]:
    """Scan every tracked .md file under a directory of the shared census."""
    violations: list[Violation] = []
    for md_path in _census_population(directory):
        violations.extend(_scan_file(md_path))
    return violations


# The six instruction directories as this scrub holds them: a literal, not
# the shared census. Parametrizing over the census would remove a narrowed
# directory's case instead of failing it.
SIX_LOADED_DIRECTORIES = (
    "agents", "commands", "protocols", "reference", "skills", "templates",
)


@pytest.mark.parametrize("name", SIX_LOADED_DIRECTORIES)
def test_census_reaches_each_loaded_directory(name):
    """One case for each of the six directories, held here as a literal.

    The per-directory tests below are parametrized over this module's own
    tuple, so narrowing that tuple removes their cases instead of failing
    them. Each of the six cases must find its directory in the shared census
    and in the tuple the census builds, with Markdown under it. A layout
    that does not ship the directory skips or raises at
    ``_census_population``, the way the per-directory tests do.
    """
    assert name in LLM_LOADED_DIRECTORY_NAMES, (
        f"{name}/ is one of the six instruction directories but the shared "
        f"census no longer names it; the scrub silently stopped checking it"
    )
    directory = PACT_PLUGIN_ROOT / name
    assert directory in LLM_LOADED_DIRECTORIES, (
        f"{name}/ is in the shared census but not in LLM_LOADED_DIRECTORIES; "
        f"the scrub silently stopped checking it"
    )
    assert _census_population(directory), (
        f"{name}/ is in the shared census but holds no tracked Markdown; "
        f"either the surface moved or the census is stale"
    )


# ─── Tests ───────────────────────────────────────────────────────────────────


class TestPlanningArtifactScrub:
    """Structural enforcement of the planning-artifact scrub discipline
    across the LLM-loaded directories enumerated in LLM_LOADED_DIRECTORIES.

    Per-directory tests give a focused failure surface (one failing
    directory does not mask violations in others). The detailed assertion
    message names every violation with file:line + pattern + suggestion
    so a contributor can fix or exempt without re-running locally.
    """

    @pytest.mark.parametrize(
        "directory",
        LLM_LOADED_DIRECTORIES,
        ids=lambda p: p.name,
    )
    def test_no_unmatched_block_markers(self, directory: Path):
        """A `planning-artifact-exempt-block:` start with no matching
        `planning-artifact-exempt-block-end` before EOF silently exempts
        every subsequent line in the file (permissive-by-design parser
        behavior, see `test_block_exempt_unmatched_start_exempts_to_eof`).

        That behavior is intentional and preserved, but a STRAY unmatched
        start is the stealth-exempt failure mode: a single forgotten
        block-start at the top of a long LLM-loaded markdown file would
        silently disable ALL planning-artifact enforcement below it,
        without any same-PR signal.

        This additive lint walks the same LLM-loaded directories as
        `test_directory_is_clean` and fails when any .md file contains
        an unmatched block-start. Intentional matched start+end pairs
        remain silent. Whole-file exempt markers do NOT silence this
        lint — an unmatched block-start inside a whole-file-exempt file
        is still a structural defect worth surfacing."""
        offenders: list[tuple[Path, list[int]]] = []
        for md_path in _census_population(directory):
            try:
                text = md_path.read_text(encoding="utf-8")
            except OSError:
                continue
            unmatched = _unmatched_block_start_lines(text.splitlines())
            if unmatched:
                offenders.append((md_path, unmatched))
        if not offenders:
            return
        joined = "\n".join(
            f"  {p.relative_to(PACT_PLUGIN_ROOT)}: unmatched "
            f"planning-artifact-exempt-block: start at line(s) "
            f"{', '.join(str(n) for n in lines)}"
            for p, lines in offenders
        )
        pytest.fail(
            f"\n{len(offenders)} file(s) in {directory.name}/ contain an "
            f"unmatched `<!-- planning-artifact-exempt-block: ... -->` "
            f"start marker (silently exempts to EOF):\n{joined}\n\n"
            "Either close the block with `<!-- planning-artifact-exempt-"
            "block-end -->` or remove the start marker if it was not "
            "intentional."
        )

    @pytest.mark.parametrize(
        "directory",
        LLM_LOADED_DIRECTORIES,
        ids=lambda p: p.name,
    )
    def test_directory_is_clean(self, directory: Path):
        violations = _scan_directory(directory)
        if not violations:
            return
        joined = "\n".join(v.format(PACT_PLUGIN_ROOT) for v in violations)
        pytest.fail(
            f"\n{len(violations)} unmarked planning-artifact pattern(s) "
            f"found in {directory.name}/:\n{joined}\n\n"
            "Either strip the artifact or add an exempt marker:\n"
            "  Same-line: trailing `<!-- planning-artifact-exempt: "
            "<reason> -->`\n"
            "  Preceding-line: `<!-- planning-artifact-exempt: "
            "<reason> -->`\n"
            "  Whole-file:  `<!-- planning-artifact-exempt-file: "
            "<reason> -->` in first 30 lines."
        )


# ─── Self-tests for the scanner itself ───────────────────────────────────────


class TestScannerSelfDiscipline:
    """The scanner is itself logic — pin its behavior with synthetic
    fixtures so future maintenance edits to the regex catalog or exempt
    semantics fail loudly rather than silently weaken enforcement."""

    def _write_md(self, tmp_path: Path, body: str) -> Path:
        md = tmp_path / "fixture.md"
        md.write_text(body, encoding="utf-8")
        return md

    def test_pr_ref_unmarked_fires(self, tmp_path):
        md = self._write_md(tmp_path, "This relates to #1234 work.\n")
        violations = _scan_file(md)
        assert any(
            v.pattern_name == "pr_or_issue_ref" and v.match_text == "#1234"
            for v in violations
        ), f"expected pr_or_issue_ref hit, got: {violations}"

    def test_pr_ref_with_inline_exempt_silent(self, tmp_path):
        md = self._write_md(
            tmp_path,
            "This relates to #1234 work. <!-- planning-artifact-exempt: "
            "fictional example -->\n",
        )
        assert _scan_file(md) == []

    def test_pr_ref_with_preceding_exempt_silent(self, tmp_path):
        md = self._write_md(
            tmp_path,
            "<!-- planning-artifact-exempt: fictional example -->\n"
            "This relates to #1234 work.\n",
        )
        assert _scan_file(md) == []

    def test_whole_file_exempt_silent(self, tmp_path):
        md = self._write_md(
            tmp_path,
            "<!-- planning-artifact-exempt-file: example fixture -->\n"
            "Mentions #1234 and `bef7f24` and v1.2.3 freely.\n",
        )
        assert _scan_file(md) == []

    def test_block_exempt_silent_between_markers(self, tmp_path):
        """Block-bracketed exempt covers every line between the start and
        end markers."""
        md = self._write_md(
            tmp_path,
            "Before block: #1234 fires here.\n"
            "<!-- planning-artifact-exempt-block: sample output demo -->\n"
            "Line A: #5678 inside.\n"
            "Line B: bef7f24 inside.\n"
            "Line C: v1.2.3 inside.\n"
            "<!-- planning-artifact-exempt-block-end -->\n"
            "After block: #9876 fires here.\n",
        )
        violations = _scan_file(md)
        # Only the lines outside the block fire.
        match_texts = sorted(v.match_text for v in violations)
        assert match_texts == ["#1234", "#9876"], (
            f"block-exempt leaked or over-fired: {violations}"
        )

    def test_block_exempt_unmatched_start_exempts_to_eof(self, tmp_path):
        """Unmatched block-start (no closing marker) exempts to EOF.
        Permissive by design — bias toward false-negative over blocking
        legitimate doc work."""
        md = self._write_md(
            tmp_path,
            "Before: #1234 fires.\n"
            "<!-- planning-artifact-exempt-block: no closer demo -->\n"
            "After: #5678 does NOT fire.\n",
        )
        violations = _scan_file(md)
        match_texts = [v.match_text for v in violations]
        assert match_texts == ["#1234"], (
            f"unmatched block-start leak: {violations}"
        )

    def test_anchor_link_does_not_fire(self, tmp_path):
        """`#section-heading` is a markdown anchor, not an issue ref."""
        md = self._write_md(
            tmp_path,
            "See [the section](#section-heading) for more.\n",
        )
        violations = [v for v in _scan_file(md) if v.pattern_name == "pr_or_issue_ref"]
        assert violations == [], f"anchor link false-positive: {violations}"

    def test_numeric_anchor_link_does_not_fire(self, tmp_path):
        """`#12-completion-authority` is an in-doc anchor link to a numbered
        section, NOT a PR/issue ref. The negative-lookahead for `[\\w-]`
        after the digit run excludes it."""
        md = self._write_md(
            tmp_path,
            "[Authority Protocol §12](pact-completion-authority.md#12-completion-authority)\n",
        )
        violations = [v for v in _scan_file(md) if v.pattern_name == "pr_or_issue_ref"]
        assert violations == [], (
            f"numeric anchor link false-positive: {violations}"
        )

    def test_html_entity_does_not_fire(self, tmp_path):
        """`&#039;` is the HTML entity for apostrophe, not an issue ref.
        The negative-lookbehind for `&` excludes HTML entities."""
        md = self._write_md(
            tmp_path,
            "Replace ` ` with `&#039;` to escape.\n",
        )
        violations = [v for v in _scan_file(md) if v.pattern_name == "pr_or_issue_ref"]
        assert violations == [], f"HTML entity false-positive: {violations}"

    def test_sha_looking_fires_on_realistic_sha(self, tmp_path):
        md = self._write_md(tmp_path, "From commit bef7f24 onward.\n")
        violations = _scan_file(md)
        assert any(
            v.pattern_name == "sha_looking" and v.match_text == "bef7f24"
            for v in violations
        ), f"expected sha_looking hit, got: {violations}"

    def test_sha_looking_skips_pure_digits(self, tmp_path):
        """Phone numbers, timestamps, message IDs are pure-digit and exempt
        by the at-least-one-letter constraint."""
        md = self._write_md(
            tmp_path,
            "Phone: 1234567890. Timestamp: 1737384600. msgId: 1234567890.\n",
        )
        violations = [v for v in _scan_file(md) if v.pattern_name == "sha_looking"]
        assert violations == [], f"pure-digit false-positive: {violations}"

    def test_sha_looking_skips_pure_letters(self, tmp_path):
        """English words are pure-letter and exempt by the at-least-one-
        digit constraint."""
        md = self._write_md(
            tmp_path,
            "The deafened cabbage faced bedded effaced facade.\n",
        )
        violations = [v for v in _scan_file(md) if v.pattern_name == "sha_looking"]
        assert violations == [], f"pure-letter false-positive: {violations}"

    def test_version_marker_fires(self, tmp_path):
        md = self._write_md(tmp_path, "Released as v4.2.15 last week.\n")
        violations = _scan_file(md)
        assert any(
            v.pattern_name == "version_marker" for v in violations
        ), f"expected version_marker hit, got: {violations}"

    def test_task_id_fires(self, tmp_path):
        md = self._write_md(tmp_path, "Per Task #14 the architect ...\n")
        violations = _scan_file(md)
        assert any(
            v.pattern_name == "in_session_task_id" for v in violations
        ), f"expected in_session_task_id hit, got: {violations}"

    def test_commit_letter_fires(self, tmp_path):
        md = self._write_md(tmp_path, "Commit B added the field.\n")
        violations = _scan_file(md)
        assert any(
            v.pattern_name == "commit_letter" for v in violations
        ), f"expected commit_letter hit, got: {violations}"

    def test_bug_letter_fires(self, tmp_path):
        md = self._write_md(tmp_path, "Bug C dispatch was routed back.\n")
        violations = _scan_file(md)
        assert any(
            v.pattern_name == "bug_letter" for v in violations
        ), f"expected bug_letter hit, got: {violations}"

    def test_unmatched_block_start_fires_on_orphan_start(self, tmp_path):
        """One block-start, no end → returns the start's line number.
        Pins the additive lint surface introduced for the stealth-exempt
        failure mode."""
        md = self._write_md(
            tmp_path,
            "Some intro line.\n"
            "<!-- planning-artifact-exempt-block: stealth -->\n"
            "More content below.\n",
        )
        unmatched = _unmatched_block_start_lines(
            md.read_text(encoding="utf-8").splitlines()
        )
        assert unmatched == [2], (
            f"expected unmatched start at line 2, got {unmatched}"
        )

    def test_unmatched_block_silent_on_matched_pair(self, tmp_path):
        """A well-formed start+end pair leaves the lint silent."""
        md = self._write_md(
            tmp_path,
            "<!-- planning-artifact-exempt-block: legitimate -->\n"
            "Exempt body.\n"
            "<!-- planning-artifact-exempt-block-end -->\n"
            "Tail content.\n",
        )
        unmatched = _unmatched_block_start_lines(
            md.read_text(encoding="utf-8").splitlines()
        )
        assert unmatched == [], (
            f"matched pair should not fire, got {unmatched}"
        )

    def test_unmatched_block_silent_on_orphan_end(self, tmp_path):
        """Orphan block-end (no preceding start) is INERT per the
        existing parser — does not exempt anything, not a stealth-exempt
        risk, so the lint correctly does not fire."""
        md = self._write_md(
            tmp_path,
            "Some content.\n"
            "<!-- planning-artifact-exempt-block-end -->\n"
            "More content.\n",
        )
        unmatched = _unmatched_block_start_lines(
            md.read_text(encoding="utf-8").splitlines()
        )
        assert unmatched == [], (
            f"orphan end should not fire, got {unmatched}"
        )

    def test_unmatched_block_silent_on_start_start_end(self, tmp_path):
        """start-start-end mirrors the existing parser's single-level
        boolean: the second start is a no-op (already in_block), the
        lone end closes the region, tail is NOT exempt. This sequence
        does not stealth-exempt anything, so the lint correctly stays
        silent — matching `_block_exempt_indices` semantics exactly.

        Counter-pin against a stack-based interpretation that would
        spuriously report the inner start as unmatched."""
        md = self._write_md(
            tmp_path,
            "<!-- planning-artifact-exempt-block: outer -->\n"
            "Outer body.\n"
            "<!-- planning-artifact-exempt-block: inner-noop -->\n"
            "Inner body.\n"
            "<!-- planning-artifact-exempt-block-end -->\n"
            "Tail (NOT exempted per single-level boolean semantic).\n",
        )
        unmatched = _unmatched_block_start_lines(
            md.read_text(encoding="utf-8").splitlines()
        )
        assert unmatched == [], (
            f"start-start-end should leave nothing open per single-level "
            f"boolean semantic, got {unmatched}"
        )

    def test_unmatched_block_reports_open_after_close_reopen(self, tmp_path):
        """A close-then-reopen sequence (start-end-start) leaves the
        SECOND start opening a still-unclosed region: the lint correctly
        reports the second start as the offender, NOT the first
        (already-closed) start."""
        md = self._write_md(
            tmp_path,
            "<!-- planning-artifact-exempt-block: legitimate -->\n"
            "Body 1.\n"
            "<!-- planning-artifact-exempt-block-end -->\n"
            "Gap line.\n"
            "<!-- planning-artifact-exempt-block: stray-reopen -->\n"
            "Tail (stealth-exempted to EOF).\n",
        )
        unmatched = _unmatched_block_start_lines(
            md.read_text(encoding="utf-8").splitlines()
        )
        assert unmatched == [5], (
            f"expected unmatched start at line 5 (the reopen), got {unmatched}"
        )

    def test_pattern_catalog_is_non_empty(self):
        """Defensive — guards against a future refactor that drops all
        patterns and renders the test vacuous."""
        assert len(PATTERN_CATALOG) >= 5
        names = {spec.name for spec in PATTERN_CATALOG}
        # Pin the canonical pattern names so a rename surfaces here.
        assert {
            "pr_or_issue_ref",
            "sha_looking",
            "version_marker",
            "in_session_task_id",
            "commit_letter",
            "bug_letter",
        } <= names


def test_an_untracked_markdown_needle_is_not_scanned(tmp_path):
    """An untracked scratch .md must not join the scrub population.

    Positive control: a TRACKED file carrying the same defect IS scanned and
    reported, so an empty population cannot pass this arm.
    """
    directory = tmp_path / "commands"
    directory.mkdir(parents=True)
    tracked = directory / "tracked.md"
    tracked.write_text("<!-- planning-artifact-exempt-block: stray -->\n",
                       encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(directory)],
                   check=True, capture_output=True)
    subprocess.run(["git", "-C", str(directory), "add", "-A"],
                   check=True, capture_output=True)
    needle = directory / "zzprobe.md"
    needle.write_text("<!-- planning-artifact-exempt-block: stray -->\n",
                      encoding="utf-8")

    population = _population(directory)

    assert tracked in population, "the tracked control is missing from the population"
    assert needle not in population, (
        f"untracked needle entered the scrub population: {needle}")
    flagged = {
        path.name for path in population
        if _unmatched_block_start_lines(path.read_text(encoding="utf-8").splitlines())
    }
    assert flagged == {"tracked.md"}, flagged
