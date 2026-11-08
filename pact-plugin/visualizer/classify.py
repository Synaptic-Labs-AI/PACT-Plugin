"""Location: pact-plugin/visualizer/classify.py
Summary: The journal-event classifier: the single table that maps a raw PACT
         journal event type to a visual category, icon and severity, then the
         per-type title/detail renderer and the bounded raw-payload trimmer.
         Also owns the canonical six-field HANDOFF projection with its legacy
         read-side aliases.
Used by: visualizer.model (event list, handoffs, findings/alerts extraction),
         visualizer.demo (scripted events are classified by the same table).

The classifier is deliberately total: an unknown event type returns None (it
is counted by the model and omitted from the response) and no renderer may
raise on a partially formed event. Plain text only — no HTML is ever produced
here, because the page renders these strings with textContent.
"""

from __future__ import annotations

import bisect
import functools
import json
import re
from collections.abc import Mapping
from typing import Any

from .journal import RawEvent
from .settings import (
    MAX_DETAIL_CHARS,
    MAX_FIELD_CHARS,
    MAX_TITLE_CHARS,
    normalize_variety,
)

# Canonical handoff fields, in the order the PACT templates teach them. Kept
# in sync by hand with hooks/shared/handoff_schema.HANDOFF_CANONICAL_FIELDS:
# the visualizer is a standalone stdlib package and must not import the hooks
# package (it is launched as `python -m visualizer` with only the plugin root
# on sys.path).
HANDOFF_CANONICAL_FIELDS: tuple[str, ...] = (
    "produced",
    "decisions",
    "reasoning_chain",
    "uncertainty",
    "integration",
    "open_questions",
)

# Mirrors hooks/shared/handoff_schema.HANDOFF_RECOMMENDED_FIELDS. The PACT
# template surfaces mark reasoning_chain recommended, not required, so a
# five-key handoff is well-formed. Never fold it into the required set: real
# handoffs omit it and the debrief badge would then report a valid record as
# incomplete.
HANDOFF_RECOMMENDED_FIELDS: tuple[str, ...] = ("reasoning_chain",)

# Derived, like the SSOT's HANDOFF_REQUIRED_FIELDS: canonical minus recommended.
HANDOFF_REQUIRED_FIELDS: tuple[str, ...] = tuple(
    field for field in HANDOFF_CANONICAL_FIELDS
    if field not in HANDOFF_RECOMMENDED_FIELDS
)

# The read-side legacy spellings the PACT protocol docs once taught. Mirrors
# hooks/shared/handoff_schema.HANDOFF_LEGACY_ALIASES; never written, only read.
HANDOFF_LEGACY_ALIASES: dict[str, str] = {
    "key_decisions": "decisions",
    "areas_of_uncertainty": "uncertainty",
    "integration_points": "integration",
}

# --- Redaction --------------------------------------------------------------

REDACTED = "[redacted]"
# Between redaction rounds only: a marker for a withheld quoted value that
# closed. Every one becomes REDACTED before returning.
_CLOSED_MARK = "[redacted\ue000]"

# Credential-shaped values. Each match is replaced whole by REDACTED.
_SECRET_VALUE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"gh[opusr]_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}"),
    re.compile(r"sk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"(?:AKIA|ASIA)[0-9A-Z]{16}"),
    re.compile(r"xox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]{8,}"),
)
# The Bearer pattern above; its span is carried past a credential pair it
# swallows ("Bearer access_token: v"), like any value.
_BEARER = _SECRET_VALUE_PATTERNS[-1]

# A PEM private key block, from its BEGIN line to the nearest END line. Found
# by _pem_spans with two forward searches per block, not by a lazy
# ``[\s\S]*?`` that rescans to the end of the text from every BEGIN.
_PEM_BEGIN = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
_PEM_END = re.compile(r"-----END [A-Z ]*PRIVATE KEY-----")


def _pem_spans(text: str) -> list[tuple[int, int]]:
    """Each private key block, from its BEGIN line to the nearest END line."""
    spans: list[tuple[int, int]] = []
    position = 0
    while True:
        begin = _PEM_BEGIN.search(text, position)
        if begin is None:
            return spans
        end = _PEM_END.search(text, begin.end())
        if end is None:
            return spans
        spans.append((begin.start(), end.end()))
        position = end.end()

# ``scheme://user:password@host``: the user and host stay, the password goes.
_URL_USERINFO = re.compile(r"(://[^/\s:@]+:)[^@\s/]+@")

# ``--password <v>`` / ``--token=<v>`` command-line flags.
_SECRET_FLAG = re.compile(
    r"(?i)(--(?:pa(?:ss|\u00df)word|pa(?:ss|\u00df)wd|token|secret|api[_-]?key|acce(?:ss|\u00df)[_-]?token"
    r"|auth[_-]?token|client[_-]?secret|private[_-]?key))(=|[ \t]+)(?![-\s])(\"[^\"]*\"|'[^']*'|\S+)"
)

# Name segments that mark a credential when a segment ENDS with one (so
# ``authtoken`` and ``GITHUB_TOKEN`` match, ``max_tokens`` does not).
_SECRET_SEGMENT_SUFFIXES: tuple[str, ...] = (
    "token", "secret", "secrets", "password", "passwords", "passwd",
    "credential", "credentials", "apikey", "accesskey", "privatekey",
)
# Segments that mark a credential anywhere in a name.
_SECRET_SEGMENTS = frozenset({"authorization"})
# Segments that mark a credential only as the LAST segment of a name, for any
# value: ``cookie``, ``Set-Cookie`` and ``session_cookies`` are withheld,
# ``cookies_enabled`` is not.
_SECRET_LAST_SEGMENTS = frozenset({"cookie", "cookies"})
# ``tokens`` as the whole LAST segment (api_tokens, tokens), and the exact
# lowercase name ``pass``, withhold only a value that holds text: a string, or
# a list/object with a string in it. A number is kept, so
# session_consolidated's integer ``pass`` and counts such as
# ``max_tokens: 4096`` stay visible. Any other name whose last segment is
# ``pass`` (PASS, Pass, DB_PASS, dbPass, MYSQL_PASS) is a credential for every
# value, numbers included. ``passes`` and ``phase_pass_count`` are never
# credential names.
_STRING_SECRET_LAST_SEGMENTS = frozenset({"tokens"})
_STRING_SECRET_NAMES = frozenset({"pass"})
_SECRET_LAST_SEGMENT_AFTER_A_PREFIX = frozenset({"pass"})
# A leading number in an assignment's value, ending at the value's end or a
# separator: ``4096`` in ``max_tokens=4096,password=v``.
_LEADING_NUMBER = re.compile(r"-?\d+(?:\.\d+)?(?=$|[,;&])")
# Adjacent segment pairs that spell a credential: ``api_key``, ``x-api-key``.
_SECRET_SEGMENT_PAIRS = frozenset({("api", "key"), ("access", "key"), ("private", "key")})

# Lower-case substrings that every redaction pass above needs to match
# first: a string holding none of them has nothing any pass could replace, so
# it returns without running them (a plain substring test is several times
# cheaper than one regex search). Keep it a superset of every pattern.
_REDACTION_TRIGGERS: tuple[str, ...] = (
    "ghp_", "gho_", "ghu_", "ghs_", "ghr_", "github_pat_", "sk-", "akia", "asia", "xox",
    "bearer", "authorization", "://", "--", "pass", "secret", "token",
    "apikey", "api_key", "api-key", "accesskey", "access_key", "access-key",
    "privatekey", "private_key", "private-key",
    "credential", "cookie",
)


# The only non-ASCII characters the passes' (?i) matching folds onto an ASCII
# letter: dotted I, dotless I, long s and the Kelvin sign. lower() maps the
# Kelvin sign to "k" and the dotted I to "i" plus a combining dot, so the
# pre-check also maps the rest (plain str.replace is C-fast, translate is not).
_ASCII_CASE_FOLDS = {"\u0130": "i", "\u0131": "i", "\u017f": "s", "\u212a": "k"}
_LOWER_FOLD_FIXES = (("\u0307", ""), ("\u0131", "i"), ("\u017f", "s"), ("\u00df", "ss"))


def _may_hold_secret(text: str) -> bool:
    lowered = text.lower()
    if not text.isascii():
        for old, new in _LOWER_FOLD_FIXES:
            lowered = lowered.replace(old, new)
    return any(trigger in lowered for trigger in _REDACTION_TRIGGERS)


_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_SEGMENT_SPLIT = re.compile(r"[^a-z0-9]+")


def _name_segments(name: str) -> list[str]:
    """Split an identifier into folded segments at ``_ - .`` and camelCase.

    The fold is casefold (so the long s and the Kelvin sign become s and k, and
    a sharp s becomes ss) with the dotted I's combining dot dropped and the
    dotless I mapped to i, so a name the passes match case-insensitively is
    judged by the same credential words.
    """
    return [seg for seg in _SEGMENT_SPLIT.split(_fold_name(_CAMEL_BOUNDARY.sub("_", name))) if seg]


def _fold_name(name: str) -> str:
    return name.casefold().replace("\u0307", "").replace("\u0131", "i")


def redact(text: str) -> str:
    """Replace credential-shaped substrings of ``text`` with ``[redacted]``.

    Location: classify.redact.
    Summary: Applied to every payload string before it is bounded, so a
             truncation can never cut a secret into a shape the patterns no
             longer match. Value patterns are replaced whole; an
             Authorization header loses scheme and credential; URL userinfo
             loses its password; secret flags and assignments keep the name
             and lose the value. Pure; never raises.
    Used by: as_text, trim_raw (every string leaf, at any depth), model
             (session-list project_dir), roster loaders through as_text.
    """
    if not isinstance(text, str) or not text:
        return text
    if len(text) <= _REDACT_CACHE_MAX_CHARS:
        return _redact_cached(text)
    if len(text) <= _REDACT_LONG_CACHE_MAX_CHARS:
        return _redact_long_cached(text)
    return _redact_uncached(text)


# A model build redacts the same field text many times over (the raw copy,
# the title, the derived panels), and a poll rebuilds it all again. Two
# bounded caches: many short strings, and a few long ones (handoff prose,
# long commands). Worst case 16384 x 4096 + 512 x 65536 characters, about
# 96 Mi characters (more in bytes: a non-ASCII str stores up to 4 bytes a
# character, and a redacted output is held beside its input); longer strings
# are never cached.
_REDACT_CACHE_MAX_CHARS = 4096
_REDACT_CACHE_ENTRIES = 16384
_REDACT_LONG_CACHE_MAX_CHARS = 65536
_REDACT_LONG_CACHE_ENTRIES = 512


@functools.lru_cache(maxsize=_REDACT_CACHE_ENTRIES)
def _redact_cached(text: str) -> str:
    return _redact_uncached(text)


@functools.lru_cache(maxsize=_REDACT_LONG_CACHE_ENTRIES)
def _redact_long_cached(text: str) -> str:
    return _redact_uncached(text)


def _redact_uncached(text: str) -> str:
    return _apply_redaction(text) if _may_hold_secret(text) else text


def _apply_redaction(text: str) -> str:
    """Every redaction pass, with no pre-check (tests compare it against redact).

    Self-delimiting values (key blocks, token shapes, Bearer tokens) are
    replaced first, so a name's value that runs into one reads as one word.
    The name and flag passes then all find their spans in that same text and
    the union is replaced once: no name pass sees another's marker, so none
    can move the quote that closes a value another is judging.
    """
    text = _replace_spans(text, _pem_spans(text))
    for pattern in _SECRET_VALUE_PATTERNS:
        if pattern is not _BEARER:
            text = pattern.sub(REDACTED, text)
    # A second round over the replaced text can only withhold more: a marker
    # now joins text glued after a closed value ('--secret="["v') to it.
    for _ in range(2):
        # One _ValueEnds per text: every name pass shares its match indexes.
        ends = _ValueEnds(text)
        spans = _with_trailing_values(text, _name_spans(text, ends), ends)
        if not spans:
            # Nothing withheld leaves the text as it was, so a second round
            # would find nothing either.
            break
        text = _replace_spans(text, spans)
    return text.replace(_CLOSED_MARK, REDACTED)


def _with_trailing_values(
    text: str, spans: list[tuple[int, int]], ends: _ValueEnds
) -> list[tuple[int, int]]:
    """Each span, carried over a separator that directly follows it and the
    value token after that separator ('password=abcprivateKey =V'): the span
    swallowed a name, whose value goes too."""
    carried: list[tuple[int, int]] = []
    for start, end in spans:
        separator = _TRAILING_SEPARATOR.match(text, end)
        if separator is not None and end > start:
            value_end = ends.plain(separator.end(), len(text))
            if value_end is not None:
                end = value_end
        carried.append((start, end))
    return carried


def _name_spans(text: str, ends: _ValueEnds) -> list[tuple[int, int]]:
    """The Bearer, Authorization, URL password, assignment and flag value spans."""
    spans = _extended_spans(text, _BEARER, 0, ends)
    _scan_names(text, _authorization_value, spans, ends)
    spans.extend((match.end(1), match.end() - 1) for match in _URL_USERINFO.finditer(text))
    _scan_names(text, _assignment_value, spans, ends)
    spans.extend(_extended_spans(text, _SECRET_FLAG, 3, ends))
    return spans


def _replace_spans(text: str, spans: list[tuple[int, int]]) -> str:
    """``text`` with each run of overlapping or touching spans replaced by one
    REDACTED marker.

    A run whose last value was quoted and closed (by its quote, or by the
    character that ends glued text after it) gets _CLOSED_MARK instead, so the
    next round ends a value glued to the marker where that value ended.
    """
    out: list[str] = []
    cursor = 0
    run_start = run_end = -1
    last_start = -1

    def flush() -> None:
        quoted = text[last_start] in "\"'"
        closed = text[run_end - 1] in "\"'" or (run_end < len(text) and text[run_end] in _GLUE_ENDS)
        out.append(text[cursor:run_start])
        out.append(_CLOSED_MARK if quoted and closed else REDACTED)

    for start, end in sorted(span for span in spans if span[1] > span[0]):
        if run_end >= 0 and start <= run_end:
            if end >= run_end:
                run_end, last_start = end, start
            continue
        if run_end >= 0:
            flush()
            cursor = run_end
        run_start, run_end, last_start = start, end, start
    if run_end >= 0:
        flush()
        cursor = run_end
    out.append(text[cursor:])
    return "".join(out)


def _extended_spans(
    text: str, pattern: re.Pattern[str], group: int, ends: _ValueEnds
) -> list[tuple[int, int]]:
    """The span of ``group`` in each ``pattern`` match, carried past swallowed pairs.

    A span ends where the match does, unless it runs into a credential name
    (or a secret flag) with its own separator, whose value is then withheld
    too (_ValueEnds.extend). Scanning resumes after the match.
    """
    spans: list[tuple[int, int]] = []
    search = 0
    while True:
        match = pattern.search(text, search)
        if match is None:
            return spans
        start = match.start(group)
        end = match.end(group)
        if pattern is _SECRET_FLAG:
            end = ends.flag_value_end(start, end, len(text))
        spans.append((start, ends.extend(start, end, len(text))))
        search = match.end()

# ``name = value`` / ``name: value`` / ``"name": value`` assignments and
# Authorization headers under any name. The name stays; the value goes. An
# assignment's name must hold a credential word (_ASSIGNMENT_WORDS) and is then
# judged by segment (is_secret_key), so ``max_tokens: 4096`` keeps its value
# and its value is scanned as ordinary text. An unquoted value runs to the next
# whitespace. An Authorization name (any name with an "authorization" segment)
# loses the word after the separator AND the token after it, so a custom
# scheme's credential never stays visible.
#
# Every ``name<sep>`` in a text, found in one linear pass: a name is a maximal
# run of ``[\w.-]`` (the look-behind starts it only where a run begins, and
# the look-ahead-then-backreference takes the whole run atomically, so it is
# never given back character by character), optionally closed by a
# quote, then ``:`` or ``=``. Judging the name in code, instead of a lazy
# ``\b[\w.-]*?word`` that restarts at every word boundary, keeps a long run of
# short words linear.
_NAME_AND_SEPARATOR = re.compile(
    r"(?<![\w.-])((?=(?P<run>[\w.-]+))(?P=run)[\"']?)(\s*[:=]\s*)"
)
# (?i) as in the passes: a scheme word may hold a letter that folds to ASCII.
_SCHEME_WORD = re.compile(r"(?i)[A-Za-z][A-Za-z0-9-]*[ \t]+")
_SPACE = re.compile(r"\s")
_SPACE_OR_QUOTE = re.compile(r"[\s'\"]")
# What ends text glued after a closing quote: whitespace, a quote (a further
# quoted part), JSON structure, or a shell metacharacter.
_GLUE_ENDS = ",}];&|()<>"
_GLUE_STOP = re.compile(r"[\s'\",}\];&|()<>\\]")
# A separator that follows a withheld span: the span swallowed a name.
_TRAILING_SEPARATOR = re.compile(r"[ \t]*[:=][ \t]*")


class _MatchIndex:
    """Every start of one pattern's matches below one bound, found lazily once.

    A search from any offset returns the match at the first known start at or
    after it, so a chain of values that each look ahead for the same pattern
    scans the text once in total, not once per value. A match attempt at a
    position does not depend on where the search began, so the answer equals
    ``pattern.search(text, position, bound)``.
    """

    def __init__(self, pattern: re.Pattern[str], text: str, bound: int, origin: int) -> None:
        self._pattern = pattern
        self._text = text
        self._bound = bound
        self._origin = origin
        self._scanned = origin
        self._starts: list[int] = []
        self._matches: list[re.Match[str]] = []

    def search(self, position: int) -> re.Match[str] | None:
        if position < self._origin:
            return self._pattern.search(self._text, position, self._bound)
        index = bisect.bisect_left(self._starts, position)
        while index == len(self._starts) and self._scanned < self._bound:
            match = self._pattern.search(self._text, self._scanned, self._bound)
            if match is None:
                self._scanned = self._bound
                break
            self._starts.append(match.start())
            self._matches.append(match)
            self._scanned = match.start() + 1
            index = bisect.bisect_left(self._starts, position)
        return self._matches[index] if index < len(self._starts) else None


class _ValueEnds:
    """Where a value that starts at a given offset ends, without rescanning.

    The scanner may ask for many values that run to the same far-away
    whitespace (a chain of rejected names); the stop positions are indexed
    once per text and found by bisection, so each answer costs O(log n).
    Quoted values end at their closing quote; unquoted ones at the next
    whitespace (plain) or the next whitespace or quote (header credential).
    """

    def __init__(self, text: str) -> None:
        self._text = text
        self._spaces: list[int] | None = None
        self._stops: list[int] | None = None
        self._indexes: dict[tuple[re.Pattern[str], int], _MatchIndex] = {}
        self._extended: dict[tuple[int, int], tuple[int, int]] = {}
        self._words: dict[tuple[int, int], int] = {}
        self._glue_stops: list[int] | None = None
        self._unescaped: dict[tuple[int, int, int], int] = {}

    @staticmethod
    def _next(stops: list[int], position: int, bound: int) -> int:
        index = bisect.bisect_left(stops, position)
        return min(stops[index], bound) if index < len(stops) else bound

    def _quoted(self, start: int, bound: int) -> int | None:
        """End of a quoted value at ``start``, or None when none starts there.

        The value runs to the first unescaped matching quote and then on
        through any glued non-whitespace, further quoted parts included, like
        a shell word (``"abc"V``, ``'a'"V"``). A quote with no unescaped match
        withholds the rest of its line.
        """
        quote = self._text[start]
        if quote not in "\"'":
            return None
        close = self._closing(start, bound)
        if close == start + 1:
            return self._after_empty_quotes(close + 1, bound)
        if close < 0:
            return self._line_end(start, bound)
        return self._word_end(close + 1, bound)

    def _closing(self, start: int, bound: int) -> int:
        """Offset of the first unescaped quote matching ``text[start]``, or -1."""
        quote = self._text[start]
        position = start + 1
        while True:
            close = self._text.find(quote, position, bound)
            if close < 0:
                return -1
            slashes = 0
            while close - slashes - 1 > start and self._text[close - slashes - 1] == "\\":
                slashes += 1
            if slashes % 2 == 0:
                return close
            position = close + 1

    def _line_end(self, start: int, bound: int) -> int:
        end = self._text.find("\n", start, bound)
        return bound if end < 0 else end

    def _word_end(self, position: int, bound: int) -> int:
        """End of the glued non-whitespace from ``position``, quoted parts whole.

        A JSON structural character (``,`` ``}`` ``]``) or a shell
        metacharacter (``;`` ``&`` ``|`` ``(`` ``)`` ``<`` ``>``) also ends it,
        so a compact object ('{"token":"abc","note":"keep"}') loses only its
        value.

        Every offset this walk passes ends where it ends; remembering them
        keeps a run of glued quoted values linear.
        """
        visited: list[int] = []
        while True:
            known = self._words.get((position, bound))
            if known is not None:
                end = known
                break
            visited.append(position)
            if position >= bound or self._text[position].isspace() or self._text[position] in _GLUE_ENDS:
                end = position
                break
            if self._text[position] == "\\":
                # Outside quotes a backslash makes the next character part of
                # the word, as in a shell: \' is a literal quote, "\ " a space.
                position += 2
                continue
            if self._text[position] in "\"'":
                close = self._closing(position, bound)
                if close < 0:
                    end = self._line_end(position, bound)
                    break
                position = close + 1
                continue
            if self._glue_stops is None:
                self._glue_stops = [m.start() for m in _GLUE_STOP.finditer(self._text)]
            position = self._next(self._glue_stops, position + 1, bound)
        for offset in visited:
            self._words[(offset, bound)] = end
        return end

    def _after_empty_quotes(self, position: int, bound: int) -> int:
        """End of a value that opens with empty quotes: ``''V`` and ``""V``.

        Text glued straight after the empty quotes is the value (the quotes
        hold nothing), up to whitespace or a quote, carried past any
        credential pair it swallows (``""token =&v``).
        """
        if position >= bound or self._text[position].isspace() or self._text[position] in "\"'":
            return position
        if self._stops is None:
            self._stops = [m.start() for m in _SPACE_OR_QUOTE.finditer(self._text)]
        return self.extend(position, self._next(self._stops, position, bound), bound)

    def extend(self, start: int, end: int, bound: int) -> int:
        """``end``, carried past every credential pair the span swallows.

        A value that runs into a credential name with its own separator
        (``password=a,token= b``, ``Authorization: abc123 password: v``)
        takes that pair's value too, and so on along a run-together chain,
        so no swallowed pair leaves its own value visible. A non-credential
        pair inside a value (``password=ab;c=d``) changes nothing.
        """
        # The walk is a fixed sequence of (search, end) states, so every state
        # it passes through ends where this walk ends. Remembering them lets
        # the next value in a run-together chain, which starts at a state this
        # walk already passed, finish at once instead of re-walking the chain.
        search = start
        visited: list[tuple[int, int]] = []
        while True:
            known = self._extended.get((search, bound))
            if known is not None and known[0] == end:
                end = known[1]
                break
            visited.append((search, end))
            pair = self.search(_NAME_AND_SEPARATOR, search, bound)
            flag = self.search(_SECRET_FLAG, search, bound)
            if flag is not None and flag.start() < end and (pair is None or flag.start() < pair.start()):
                end = max(end, flag.end())
                search = flag.start(3)
                continue
            if pair is None or pair.start() >= end:
                break
            name = pair.group(1).rstrip("\"'").lstrip(".-")
            if _is_credential_name(name):
                # A swallowed pair's value may open with a scheme word
                # ("password=Basic v"): take the word and its token.
                # A pair with nothing after its separator has no value to
                # take ('"... authorization=PASSWD":' ends at its quote).
                after = self._header_token_end(pair.end(), bound)
                if after > end and after > pair.end():
                    end = after
            search = pair.end()
        for state_search, state_end in visited:
            self._extended[(state_search, bound)] = (state_end, end)
        return end

    def search(self, pattern: re.Pattern[str], position: int, bound: int) -> re.Match[str] | None:
        """``pattern.search(text, position, bound)``, from a per-bound index."""
        index = self._indexes.get((pattern, bound))
        if index is None:
            index = self._indexes[(pattern, bound)] = _MatchIndex(pattern, self._text, bound, position)
        return index.search(position)

    def _header_token_end(self, start: int, bound: int) -> int:
        """End of an optional scheme word plus one token, without extension."""
        scheme = _SCHEME_WORD.match(self._text, start, bound)
        if scheme is not None:
            end = self._token_end(scheme.end(), bound)
            if end > scheme.end():
                return end
        return self._token_end(start, bound)

    def _token_end(self, start: int, bound: int) -> int:
        """End of the plain value token at ``start``, without extension."""
        if start >= bound:
            return start
        quoted = self._quoted(start, bound)
        if quoted is not None:
            return quoted
        if self._text[start].isspace():
            return start
        if self._spaces is None:
            self._spaces = [m.start() for m in _SPACE.finditer(self._text)]
        return self._unescaped_stop(self._spaces, start, bound)

    def flag_value_end(self, start: int, end: int, bound: int) -> int:
        """End of a secret flag's value matched as ``text[start:end]``.

        A quoted value continues only across a backslash glued to its closing
        quote, and an unquoted one does not stop at an escaped space.
        """
        if self._text[start] in "\"'":
            # Only an escape glued to the closing quote ('a' then \' then 'b v')
            # continues the value, as one shell word; other glued text, such as
            # a separator, stays the trailing-value rule's.
            close = self._closing(start, bound)
            if 0 <= close < bound - 1 and self._text[close + 1] == "\\":
                return max(end, self._word_end(close + 1, bound))
            return end
        if self._spaces is None:
            self._spaces = [m.start() for m in _SPACE.finditer(self._text)]
        return max(end, self._unescaped_stop(self._spaces, start, bound))

    def plain(self, start: int, bound: int) -> int | None:
        """End of ``"..."``, ``'...'`` or a run of non-space at ``start``."""
        if start >= bound:
            return None
        if self._text.startswith(_CLOSED_MARK, start):
            # A withheld closed value: text glued to it goes too, up to
            # where glued text after a closing quote ends.
            return self.extend(start, self._word_end(start + len(_CLOSED_MARK), bound), bound)
        quoted = self._quoted(start, bound)
        if quoted is not None:
            return self.extend(start, quoted, bound)
        if self._text[start].isspace():
            return None
        if self._spaces is None:
            self._spaces = [m.start() for m in _SPACE.finditer(self._text)]
        return self.extend(start, self._unescaped_stop(self._spaces, start, bound), bound)

    def _unescaped_stop(self, stops: list[int], start: int, bound: int) -> int:
        """The first stop at or after ``start`` that no backslash escapes.

        As in a shell, a backslash makes the next character part of the word,
        so an escaped space or quote does not end the token.
        """
        end = self._next(stops, start, bound)
        if end >= bound or not self._escaped(start, end):
            return end
        # Past the first stop, a backslash run cannot reach back before
        # ``start`` (a stop lies between), so each later stop's answer is the
        # same for every start: remember it, and a chain stays linear.
        position = end + 1
        visited: list[int] = []
        while True:
            end = self._next(stops, position, bound)
            known = self._unescaped.get((id(stops), end, bound))
            if known is not None:
                end = known
                break
            if end >= bound or not self._escaped(0, end):
                break
            visited.append(end)
            position = end + 1
        for stop in visited:
            self._unescaped[(id(stops), stop, bound)] = end
        return end

    def _escaped(self, start: int, position: int) -> bool:
        """True when an odd run of backslashes ends just before ``position``."""
        slashes = 0
        while position - slashes - 1 >= start and self._text[position - slashes - 1] == "\\":
            slashes += 1
        return slashes % 2 == 1

    def _credential(self, start: int, bound: int) -> int | None:
        if start >= bound:
            return None
        quoted = self._quoted(start, bound)
        if quoted is not None:
            return self.extend(start, quoted, bound)
        if self._text[start] in "\"'" or self._text[start].isspace():
            return None
        if self._stops is None:
            self._stops = [m.start() for m in _SPACE_OR_QUOTE.finditer(self._text)]
        return self.extend(start, self._unescaped_stop(self._stops, start, bound), bound)

    def after_space(self, start: int) -> bool:
        return start > 0 and self._text[start - 1].isspace()

    def scheme_and_plain(self, start: int, bound: int) -> int | None:
        """End of a first word and the plain value after it, or None if no
        such word starts at ``start``. A word followed by a separator is a
        name, not a scheme."""
        scheme = _SCHEME_WORD.match(self._text, start, bound)
        if scheme is None or self._text.startswith((":", "="), scheme.end()):
            return None
        end = self.plain(scheme.end(), bound)
        pair = self.search(_NAME_AND_SEPARATOR, scheme.end(), bound)
        if end is not None and pair is not None and pair.start() < end:
            name = pair.group(1).rstrip("\"'").lstrip(".-")
            if _is_credential_name(name):
                # The word after the scheme holds a credential pair of its own
                # ("Basic abc,token=v"): that pair is judged on its own, so
                # its value ends by its own rule, not inside this token.
                return None
        return end

    def header(self, start: int, bound: int) -> int | None:
        """End of an optional scheme word plus its credential at ``start``."""
        scheme = _SCHEME_WORD.match(self._text, start, bound)
        # A word followed by a separator is a name ("abcprivateKey =v"), not a
        # scheme; the separator after it is the trailing-value rule's.
        if scheme is not None and not self._text.startswith((":", "="), scheme.end()):
            end = self._credential(scheme.end(), bound)
            if end is not None:
                return end
        return self._credential(start, bound)


def _scan_names(
    text: str, judge, found: list[tuple[int, int]] | None = None, ends: _ValueEnds | None = None
) -> str:
    """Apply ``judge`` to every ``name<sep>`` in ``text``, left to right.

    ``judge(name, ends, value_start, bound)`` sees one name whose value
    starts at ``value_start`` and may not reach past ``bound``. It returns:
    None to leave the name alone (scanning resumes after its separator);
    ``("redact", end)`` to replace ``text[value_start:end]``; or
    ``("isolate", keep, end)`` to keep ``text[value_start:keep]`` and scan
    ``text[keep:end]`` on its own, so no name inside it reaches past ``end``.
    Inside an isolated span both kinds of name are judged (_judge_any), as a
    rejected value was once redacted whole on its own. Isolated spans nest
    inside one another and are scanned in place, never by recursion, so a
    chain of rejected names stays linear and cannot exhaust the stack.
    """
    out: list[str] = []
    position = 0
    search_from = 0
    bounds: list[tuple[int, object, bool]] = [(len(text), judge, False)]
    if ends is None:
        ends = _ValueEnds(text)
    def leave_region() -> int:
        end, _, header_tail = bounds.pop()
        if header_tail:
            # The value's last word may be a header name whose separator lies
            # just past the value: resume there when that name is redacted.
            start = end
            while start > position and (text[start - 1].isalnum() or text[start - 1] in "_.-"):
                start -= 1
            outer_bound = bounds[-1][0]
            match = _NAME_AND_SEPARATOR.match(text, start, outer_bound) if start < end else None
            if match is not None:
                name = match.group(1).rstrip("\"'").lstrip(".-")
                verdict = _authorization_value(name, ends, match.end(), outer_bound)
                if verdict is not None and verdict[0] == "redact":
                    return start
        return end

    while True:
        while len(bounds) > 1 and search_from >= bounds[-1][0]:
            search_from = leave_region()
        bound, active, _ = bounds[-1]
        match = ends.search(_NAME_AND_SEPARATOR, search_from, bound)
        if match is None:
            if len(bounds) == 1:
                break
            search_from = leave_region()
            continue
        # A leading "-" or "." is punctuation, not part of the name (--pass,
        # .token): the name starts at its first word character.
        name = match.group(1).rstrip("\"'").lstrip(".-")
        verdict = active(name, ends, match.end(), bound)
        if verdict is None:
            search_from = match.end()
        elif verdict[0] == "redact":
            out.append(text[position:match.end()])
            out.append(REDACTED)
            if found is not None:
                found.append((match.end(), verdict[1]))
            position = search_from = verdict[1]
        else:
            kind, keep, end = verdict
            search_from = keep
            if end > keep:
                bounds.append((end, _judge_any, kind == "isolate-header"))
    out.append(text[position:])
    return "".join(out)


def _authorization_value(name: str, ends: _ValueEnds, start: int, bound: int):
    if "authorization" not in _fold_name(name):
        return None
    end = ends.header(start, bound)
    if end is None:
        return None
    if "authorization" in _name_segments(name):
        return ("redact", end)
    # A rejected name (unauthorization): its own value is scanned on its own,
    # and a header name that ends it ("no Authorization : V") is still caught.
    return ("isolate-header", start, end)


# The credential words a name must contain to be judged as an assignment
# (after folding, so DB_PAſſWORD and paßword qualify). An authorization name
# is the header pass's, never this one's.
_ASSIGNMENT_WORDS: tuple[str, ...] = (
    "pass", "secret", "token", "apikey", "api_key", "api-key", "accesskey", "access_key",
    "access-key", "privatekey", "private_key", "private-key", "credential", "cookie",
)


def _assignment_value(name: str, ends: _ValueEnds, start: int, bound: int):
    folded = _fold_name(name)
    if not any(word in folded for word in _ASSIGNMENT_WORDS):
        return None
    end = ends.plain(start, bound)
    if end is None:
        return None
    if _is_string_secret_name(name):
        number = _LEADING_NUMBER.match(ends._text, start, end)
        if number is not None:
            # A count under a pass/tokens name (max_tokens=4096) is not text:
            # keep it, and scan the rest of its value token on its own.
            return ("isolate", number.end(), end)
    if is_secret_key(name) or _is_string_secret_name(name):
        # After a separator and whitespace ("password: Basic v"), any first
        # word may be a scheme, as for an Authorization header: the word and
        # the token after it both go. A value glued to its separator
        # ("password=a token= b") is one word, as in a shell assignment.
        if ends.after_space(start):
            return ("redact", ends.scheme_and_plain(start, bound) or end)
        return ("redact", end)
    # A rejected name (max_tokens, tokenizer, passes): its own value token is
    # scanned on its own, so a word inside it never becomes a name that
    # reaches past it.
    return ("isolate", start, end)


def _is_credential_name(name: str) -> bool:
    """True for a name whose value the assignment or Authorization rule withholds."""
    return (is_secret_key(name) or _is_string_secret_name(name)
            or "authorization" in _name_segments(name))


def _judge_any(name: str, ends: _ValueEnds, start: int, bound: int):
    """Inside an isolated value: either rule may claim the name.

    An Authorization name that the header rule redacts wins; otherwise the
    assignment rule decides, as a rejected value once went through every pass
    on its own. A rejected header here claims nothing, so the names in its
    value stay visible to both rules.
    """
    header = _authorization_value(name, ends, start, bound)
    if header is not None and header[0] == "redact":
        return header
    return _assignment_value(name, ends, start, bound)


def is_secret_key(key: object) -> bool:
    """True when a mapping key names a credential, so its value is withheld.

    Location: classify.is_secret_key.
    Summary: Matches credential words as name SEGMENTS, not substrings, so a
             count field such as ``max_tokens`` or ``input_tokens`` keeps its
             value while ``token``, ``api_token``, ``GITHUB_TOKEN``,
             ``authToken``, ``x-api-key`` and ``Set-Cookie`` are withheld.
    Used by: trim_raw, _without_secret_keys, redact (assignment names).
    """
    return isinstance(key, str) and _is_secret_name(key)


@functools.lru_cache(maxsize=4096)
def _is_secret_name(key: str) -> bool:
    """is_secret_key for a string; cached, because journals repeat their keys."""
    segments = _name_segments(key)
    if segments and segments[-1] in _SECRET_LAST_SEGMENTS:
        return True
    if segments and segments[-1] in _SECRET_LAST_SEGMENT_AFTER_A_PREFIX \
            and key not in _STRING_SECRET_NAMES:
        return True
    if any(seg in _SECRET_SEGMENTS for seg in segments):
        return True
    if any(seg.endswith(_SECRET_SEGMENT_SUFFIXES) for seg in segments):
        return True
    return any(pair in _SECRET_SEGMENT_PAIRS for pair in zip(segments, segments[1:]))


def _is_string_secret_name(key: object) -> bool:
    """True for a name whose value is withheld only when it holds text (``DB_PASS``)."""
    return isinstance(key, str) and _ends_in_string_secret(key)


@functools.lru_cache(maxsize=4096)
def _ends_in_string_secret(key: str) -> bool:
    segments = _name_segments(key)
    if key in _STRING_SECRET_NAMES:
        return True
    return bool(segments) and segments[-1] in _STRING_SECRET_LAST_SEGMENTS


def withholds(key: object, value: Any) -> bool:
    """True when a mapping entry's whole value is replaced by ``[redacted]``.

    Location: classify.withholds.
    Summary: A credential-named key withholds any value; a ``pass``- or
             ``tokens``-named key (the whole last segment) withholds a value
             that holds text (a string, or a list/object with a string leaf).
    Used by: trim_raw, _without_secret_keys.
    """
    return is_secret_key(key) or (_holds_text(value) and _is_string_secret_name(key))


def _holds_text(value: Any, depth: int = 0) -> bool:
    """True for a string, or a list/object with a string anywhere in it (bounded)."""
    if isinstance(value, str):
        return True
    if depth >= 5:
        return isinstance(value, (Mapping, list, tuple))
    if isinstance(value, Mapping):
        return any(_holds_text(item, depth + 1) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_holds_text(item, depth + 1) for item in value)
    return False


SEVERITIES = frozenset({"info", "success", "warning", "danger", "muted"})

# type -> (category, icon, default severity). Types missing here are
# "unrecognized": counted in meta.event_count but omitted from the event feed.
EVENT_TYPE_INFO: dict[str, tuple[str, str, str]] = {
    "session_start": ("session", "session", "success"),
    # A bare session_end is the SessionEnd hook's process-exit record; only
    # a wrap-up record (source "wrap-up") is a PR mark — see classify_event.
    "session_end": ("session", "session", "muted"),
    "phase_transition": ("phase", "phase", "info"),
    "agent_dispatch": ("dispatch", "dispatch", "info"),
    "dispatch_decision": ("dispatch", "dispatch", "info"),
    "dispatch_site": ("dispatch", "dispatch", "info"),
    "dispatch_variety": ("variety", "variety", "info"),
    "variety_assessed": ("variety", "variety", "info"),
    "agent_handoff": ("handoff", "handoff", "success"),
    # The durable trace that the b1 mixed-store guard withheld both the
    # agent_handoff event and its snapshot. A loss is a warning, not silence.
    "handoff_emit_suppressed": ("handoff", "handoff", "warning"),
    "teachback_ack": ("teachback", "teachback", "success"),
    # The creation leg: the only journal evidence of a task once the task
    # store has been reaped, so the board survives a GC'd store.
    "task_created": ("task", "task", "info"),
    "task_metadata_snapshot": ("task", "task", "info"),
    "checkpoint": ("checkpoint", "save", "success"),
    "commit": ("commit", "commit", "success"),
    "review_dispatch": ("review", "review", "info"),
    "review_finding": ("finding", "bug", "warning"),
    "remediation": ("remediation", "bug", "warning"),
    "pr_ready": ("pr", "pr", "success"),
    "algedonic_signal": ("alert", "alert", "danger"),
    "blocker_raised": ("alert", "alert", "danger"),
    "compaction_attributed": ("compact", "compact", "muted"),
    "compaction_summary_dropped": ("compact", "compact", "warning"),
    "lifecycle_decision": ("gate", "gate", "info"),
    "gate_health": ("gate", "gate", "danger"),
    "journal_emit_skipped": ("gate", "gate", "warning"),
    "handoff_refusal_degraded": ("handoff", "handoff", "warning"),
    "team_realigned": ("session", "session", "warning"),
    "session_paused": ("session", "session", "info"),
    "session_refreshed": ("session", "session", "info"),
    "session_consolidated": ("session", "session", "muted"),
    "session_resumption_surfaced": ("session", "session", "info"),
    "session_refresh_consumed": ("session", "session", "muted"),
    "session_pause_consumed": ("session", "session", "muted"),
    "cleanup_summary": ("session", "session", "muted"),
    "s2_state_seeded": ("session", "session", "info"),
    "artifact_paths": ("task", "task", "info"),
    "missed_wake": ("wake", "wake", "warning"),
    "unflagged_background_wait": ("wake", "wake", "warning"),
    "background_stop_gate": ("gate", "gate", "muted"),
    "pin_pruned": ("memory", "raw", "info"),
    "pin_marker_write": ("memory", "raw", "info"),
    "pin_prune_skipped": ("memory", "raw", "warning"),
}

VISUAL_TYPES: frozenset[str] = frozenset(EVENT_TYPE_INFO)


def is_visual_type(event_type: object) -> bool:
    """True when the classifier knows how to render this event type.

    Location: classify.is_visual_type.
    Summary: The visibility gate: only known types become feed rows; unknown
             types are counted by the model and omitted.
    Used by: model, tests.
    """
    return isinstance(event_type, str) and event_type in VISUAL_TYPES


def event_type_of(data: Mapping[str, Any]) -> str:
    """Return the raw event's type string, or "" when absent/malformed."""
    value = data.get("type")
    return value if isinstance(value, str) else ""


def as_text(value: Any, limit: int = MAX_TITLE_CHARS) -> str:
    """Coerce a scalar JSON value to bounded plain text.

    Location: classify.as_text.
    Summary: Strings pass through (bounded); ints/floats/bools become their
             str form; containers become "" because they are not display text.
             Newlines and control characters are collapsed to spaces so a
             single event can never inject extra feed rows. Credential-shaped
             text is redacted first, before the bound is applied.
    Used by: classify renderers, model, roster, demo.
    """
    if isinstance(value, str):
        text = redact(value)
    elif isinstance(value, (int, float, bool)):
        text = str(value)
    else:
        return ""
    text = " ".join(text.replace("\r", " ").replace("\n", " ").split())
    return text[:limit]


def as_int(value: Any, default: int | None = None) -> int | None:
    """Best-effort integer coercion that rejects bools and non-numeric text."""
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        try:
            return int(value.strip())
        except ValueError:
            return default
    return default


def as_str_list(value: Any, limit: int = 40) -> list[str]:
    """Coerce a JSON array of scalars to a bounded list of plain strings."""
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value[:limit]:
        text = as_text(item, MAX_FIELD_CHARS)
        if text:
            out.append(text)
    return out


def trim_text(value: str, limit: int) -> str:
    """Bound a text field to exactly ``limit`` chars or fewer.

    Location: classify.trim_text.
    Summary: When truncation is needed the ellipsis is included INSIDE the
             cap (limit-1 chars + one ellipsis) so the contract's 240/500
             bounds are upper bounds on the rendered string. Titles composed
             from several bounded parts can exceed their cap, so the ellipsis
             branch is reached on the classify_event path.
    Used by: classify_event.
    """
    if len(value) <= limit:
        return value
    if limit <= 1:
        return value[:limit]
    return value[: limit - 1] + "…"


def trim_raw(data: Mapping[str, Any]) -> dict:
    """Bounded copy of a raw journal event for the model's ``raw`` field.

    Location: classify.trim_raw.
    Summary: Caps strings at settings.MAX_FIELD_CHARS, containers at 40
             entries, and recursion at depth 5 so a hostile or huge event can
             never balloon the payload. Keys are preserved in insertion order.
             Every string leaf is redacted before it is capped, and the value
             of a credential-named key becomes ``[redacted]`` whatever it is.
    Used by: classify_event, model.
    """
    return _trim_mapping(data, depth=0)


class LazyRaw(Mapping):
    """A read-only view that equals ``trim_raw(data)``, computed on first read.

    Location: classify.LazyRaw.
    Summary: Redacting and bounding every event's raw copy is most of a model
             build, while the payload keeps only the newest events and the
             derivations read the raw fields of some types only. Every read
             sees exactly trim_raw's output, so a derivation cannot tell this
             view from the eager copy.
    Used by: classify_event (trim=False), model.derive_model.
    """

    __slots__ = ("_data", "_trimmed")

    def __init__(self, data: Mapping[str, Any]) -> None:
        self._data = data
        self._trimmed: dict | None = None

    def _view(self) -> dict:
        if self._trimmed is None:
            self._trimmed = trim_raw(self._data)
        return self._trimmed

    def __getitem__(self, key: str) -> Any:
        return self._view()[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self._view().get(key, default)

    def __iter__(self):
        return iter(self._view())

    def __len__(self) -> int:
        return len(self._view())


def _trim_value(value: Any, depth: int) -> Any:
    if depth >= 5 and isinstance(value, (Mapping, list, tuple)):
        return "[truncated]"
    if isinstance(value, str):
        return redact(value)[:MAX_FIELD_CHARS]
    if isinstance(value, bool) or value is None or isinstance(value, (int, float)):
        return value
    if isinstance(value, Mapping):
        return _trim_mapping(value, depth + 1)
    if isinstance(value, (list, tuple)):
        return [_trim_value(item, depth + 1) for item in list(value)[:40]]
    return redact(str(value))[:MAX_FIELD_CHARS]


def _trim_mapping(data: Mapping[str, Any], depth: int) -> dict:
    out: dict = {}
    for index, (key, value) in enumerate(data.items()):
        if index >= 40:
            out["_truncated_keys"] = True
            break
        out[str(key)[:200]] = REDACTED if withholds(key, value) else _trim_value(value, depth)
    return out


# The values the SSOT (hooks/shared/handoff_schema._EMPTY_VALUES) counts as
# EMPTY. Membership, never truthiness: 0 and False are content.
_HANDOFF_EMPTY_VALUES: tuple[Any, ...] = (None, "", [], {})


def _without_secret_keys(value: Any, depth: int = 0) -> Any:
    """A JSON-like value with secrets withheld BEFORE it is serialized.

    A credential-named key's value is withheld whole, and every string leaf
    and every key is redacted here, as trim_raw does: JSON escaping turns
    whitespace inside a secret (``Bearer`` + tab or newline) into ``\\t`` /
    ``\\n``, which the patterns no longer match once the text is encoded.
    """
    if depth >= 5:
        if isinstance(value, (Mapping, list)):
            return "[truncated]"
        return redact(value) if isinstance(value, str) else value
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in list(value.items())[:40]:
            name = redact(str(key))
            if name in out:
                # Two keys that redact (or stringify) to the same text must not
                # overwrite each other: number the later ones.
                number = 2
                while f"{name} {number}" in out:
                    number += 1
                name = f"{name} {number}"
            out[name] = REDACTED if withholds(key, item) else _without_secret_keys(item, depth + 1)
        return out
    if isinstance(value, list):
        return [_without_secret_keys(item, depth + 1) for item in value[:40]]
    return redact(value) if isinstance(value, str) else value


def _compact_json(value: Any) -> str:
    """Bounded, redacted compact JSON text for a structured handoff value."""
    try:
        text = json.dumps(_without_secret_keys(value), ensure_ascii=False,
                          separators=(", ", ": "), default=str)
    except (TypeError, ValueError):
        return ""
    return as_text(text, MAX_FIELD_CHARS)


def _handoff_field_text(value: Any) -> str | None:
    """Render one handoff field value as bounded text (None when absent/blank).

    Location: classify._handoff_field_text.
    Summary: Strings and numbers render as text (0 and False are content).
             A list joins its items with a middle dot — a dict item renders
             as compact JSON, so structured decisions are never dropped — and
             an empty list or dict renders "(none)", because under the
             presence-only schema the key IS present. A dict renders as
             compact JSON. Credential-named keys are withheld and every
             string is redacted.
    Used by: extract_handoff_fields.
    """
    if value is None:
        return None
    if isinstance(value, list):
        parts = [
            _compact_json(item) if isinstance(item, (Mapping, list)) else as_text(item, MAX_FIELD_CHARS)
            for item in value[:40]
        ]
        joined = " · ".join(part for part in parts if part)
        return as_text(joined, MAX_FIELD_CHARS) or "(none)"
    if isinstance(value, Mapping):
        return _compact_json(value) if value else "(none)"
    return as_text(value, MAX_FIELD_CHARS) or None


def _resolve_handoff_field(source: Mapping[str, Any], field: str) -> Any:
    """hooks/shared/handoff_schema.resolve_handoff_field, mirrored exactly.

    The canonical value when it is not EMPTY, else the first alias value
    that is not EMPTY, else the canonical value unchanged.
    """
    value = source.get(field)
    if value not in _HANDOFF_EMPTY_VALUES:
        return value
    for alias, canonical in HANDOFF_LEGACY_ALIASES.items():
        if canonical == field:
            alias_value = source.get(alias)
            if alias_value not in _HANDOFF_EMPTY_VALUES:
                return alias_value
    return value


def extract_handoff_fields(handoff: Any) -> dict[str, str | None]:
    """Project a handoff payload onto the six canonical fields.

    Location: classify.extract_handoff_fields.
    Summary: Every canonical key is always present in the result. Each field
             is resolved like the hooks' resolve_handoff_field (membership in
             the EMPTY set, never truthiness, so a canonical 0 or False wins
             and an empty canonical value falls through to its legacy alias),
             then rendered by _handoff_field_text: absent or blank is None.
    Used by: model (handoffs array), demo, tests.
    """
    source: Mapping[str, Any] = handoff if isinstance(handoff, Mapping) else {}
    return {
        field: _handoff_field_text(_resolve_handoff_field(source, field))
        for field in HANDOFF_CANONICAL_FIELDS
    }


def handoff_schema_complete_raw(handoff: object) -> bool:
    """True when every REQUIRED handoff key is PRESENT in the raw payload.

    Mirrors hooks/shared/handoff_schema.validate_handoff_schema exactly:
    presence only (``field in handoff``), never the value. An empty string, an
    empty list, an empty object and an explicit null are all sanctioned by the
    templates and are NOT defects; only a missing required key is. Legacy
    aliases do not count, because the SSOT validator reports an alias-only
    record as missing its canonical key.

    Input is the RAW metadata.handoff dict, never the extract_handoff_fields
    projection: the projection erases the present/absent distinction this
    predicate exists to test, and a value-based test on it was the defect that
    recurred five times. This is the ONLY completeness predicate.
    """
    if not isinstance(handoff, Mapping):
        return False
    return all(field in handoff for field in HANDOFF_REQUIRED_FIELDS)


def classify_event(
    raw: RawEvent, context: Mapping[str, Any] | None = None, *, trim: bool = True
) -> dict | None:
    """Classify one raw journal event into the contract's event shape.

    Location: classify.classify_event.
    Summary: Looks the type up in EVENT_TYPE_INFO (unknown -> None), renders
             title/detail from the event's own fields, derives severity, agent
             and task_id, bounds every string, and attaches a trimmed raw copy.
             With ``trim=False`` ``raw`` is a LazyRaw that runs trim_raw on
             first read, for a caller that reads only some events' raw
             fields; that caller must replace it with ``dict(raw)`` on every
             event it emits.
    Used by: model.build_model, demo, tests.
    """
    data = raw.data
    event_type = event_type_of(data)
    info = EVENT_TYPE_INFO.get(event_type)
    if info is None:
        return None
    category, icon, default_severity = info
    ctx = context or {}
    title, detail, severity = _render(event_type, data, ctx, default_severity)
    agent = _agent_name(event_type, data)
    task_id = as_text(data.get("task_id"), 200) or None
    phase = as_text(data.get("phase"), 40).upper() or None
    event = {
        "seq": raw.seq,
        "ts": as_text(data.get("ts"), 64),
        "type": event_type,
        "category": category,
        "phase": phase,
        "agent": agent,
        "task_id": task_id,
        "title": trim_text(title, MAX_TITLE_CHARS),
        "detail": trim_text(detail, MAX_DETAIL_CHARS),
        "severity": severity if severity in SEVERITIES else default_severity,
        "icon": icon,
        "raw": trim_raw(data) if trim else LazyRaw(data),
    }
    if event_type == "session_end" and as_text(data.get("source"), 40) == "wrap-up":
        event["wrapup"] = True
        event["category"] = "pr"
        event["icon"] = "pr"
    if event_type == "review_dispatch":
        event["agents"] = as_str_list(data.get("reviewers"), 40)
    return event


def _agent_name(event_type: str, data: Mapping[str, Any]) -> str | None:
    """Resolve the acting agent for a raw event.

    Location: classify._agent_name.
    Summary: Most events name the actor in ``agent``; a review finding's
             actor is its ``reviewer``, a dispatch decision's is the spawned
             ``name`` (null stays null), remediation names a ``fixer`` and a
             task snapshot an ``owner``. dispatch_site and teachback_ack carry
             no actor; the model fills them from the task they name.
    Used by: classify_event.
    """
    candidates: tuple[str, ...]
    if event_type == "review_finding":
        candidates = ("reviewer", "agent")
    elif event_type == "dispatch_decision":
        candidates = ("name",)
    elif event_type in {"dispatch_site", "teachback_ack"}:
        candidates = ()
    elif event_type == "remediation":
        candidates = ("fixer", "agent")
    elif event_type == "task_metadata_snapshot":
        candidates = ("owner", "agent")
    else:
        candidates = ("agent", "owner", "reviewer", "fixer")
    for key in candidates:
        name = as_text(data.get(key), 200)
        if name:
            return name
    return None


def _render(
    event_type: str,
    data: Mapping[str, Any],
    context: Mapping[str, Any],
    default_severity: str,
) -> tuple[str, str, str]:
    """Render (title, detail, severity) for a known event type."""
    renderer = _RENDERERS.get(event_type)
    if renderer is None:
        return event_type.replace("_", " ").title(), "", default_severity
    result = renderer(data, context, default_severity)
    return result


def _render_session_start(
    data: Mapping[str, Any], context: Mapping[str, Any], severity: str
) -> tuple[str, str, str]:
    project = as_text(context.get("project"), 120) or as_text(
        _basename(data.get("project_dir")), 120
    )
    team = as_text(context.get("team"), 120) or as_text(data.get("team"), 120)
    cloud = bool(context.get("cloud")) or as_text(data.get("lead_address"), 200) == "main"
    title = f"Run started · {project}" if project else "Run started"
    parts = []
    if team:
        parts.append(f"team {team}")
    parts.append("cloud run" if cloud else "local run")
    return title, " · ".join(parts), severity


def _render_session_end(
    data: Mapping[str, Any], context: Mapping[str, Any], severity: str
) -> tuple[str, str, str]:
    state = as_text(data.get("pr_state"), 20).upper()
    pr_number = as_int(data.get("pr_number"), None)
    source = as_text(data.get("source"), 40)
    if source != "wrap-up":
        return "Session process ended", f"source {source}" if source else "", "muted"
    if state == "MERGED":
        number = f" PR {pr_number}" if pr_number is not None else ""
        detail = f"PR {pr_number} MERGED" if pr_number is not None else "MERGED"
        return f"SHIPPED · wrap-up recorded{number}", detail, "success"
    if state in {"", "NONE", "UNKNOWN"}:
        return "Wrap-up recorded", "no PR", "info"
    detail = f"PR {pr_number} {state}" if pr_number is not None else state
    return "Wrap-up recorded", detail, "warning" if state == "CLOSED" else "info"


def _render_phase_transition(
    data: Mapping[str, Any], context: Mapping[str, Any], severity: str
) -> tuple[str, str, str]:
    phase = as_text(data.get("phase"), 40).upper() or "phase"
    status = as_text(data.get("status"), 20).lower()
    reason = as_text(data.get("skip_reason"), MAX_DETAIL_CHARS)
    if status == "completed":
        return f"{phase} completed", "", "success"
    if status == "skipped":
        return f"{phase} skipped", reason or "earned skip", "warning"
    if status in {"started", "active"}:
        return f"{phase} started", "", "info"
    return f"{phase} transition", status, severity


def _render_dispatch(
    data: Mapping[str, Any], context: Mapping[str, Any], severity: str
) -> tuple[str, str, str]:
    agent = as_text(data.get("agent"), 120)
    phase = as_text(data.get("phase"), 40).upper()
    task_id = as_text(data.get("task_id"), 60)
    scope = as_list_text(data.get("scope"))
    title = f"{agent or 'agent'} dispatched to {phase or 'work'}"
    parts = []
    if task_id:
        parts.append(f"task #{task_id}")
    if scope:
        parts.append(scope)
    return title, " · ".join(parts), severity


def _render_dispatch_decision(
    data: Mapping[str, Any], context: Mapping[str, Any], severity: str
) -> tuple[str, str, str]:
    decision = as_text(data.get("decision"), 40).upper() or "DECISION"
    subject = (
        as_text(data.get("name"), 120)
        or as_text(data.get("subagent_type"), 120)
        or as_text(data.get("agent"), 120)
    )
    title = f"Dispatch gate: {decision}" + (f" {subject}" if subject else "")
    parts = [
        as_text(data.get("rule"), 160),
        as_text(data.get("reason"), MAX_DETAIL_CHARS),
    ]
    resolved = as_text(data.get("resolved_team"), 120) or as_text(data.get("team_name"), 120)
    if resolved:
        parts.append(f"resolved team {resolved}")
    detail = " · ".join(part for part in parts if part)
    if decision in {"DENY", "DENIED", "BLOCK", "BLOCKED"}:
        return title, detail, "danger"
    if decision in {"WARN", "WARNING"}:
        return title, detail, "warning"
    return title, detail, "success"


def _render_handoff(
    data: Mapping[str, Any], context: Mapping[str, Any], severity: str
) -> tuple[str, str, str]:
    agent = as_text(data.get("agent"), 120) or "agent"
    task_id = as_text(data.get("task_id"), 60)
    title = f"{agent} handed off task {task_id}" if task_id else f"{agent} handed off"
    handoff = data.get("handoff")
    fields = extract_handoff_fields(handoff)
    detail = (
        fields["produced"]
        or as_text(data.get("task_subject"), MAX_DETAIL_CHARS)
        or ""
    )
    return title, detail, severity


def _render_teachback(
    data: Mapping[str, Any], context: Mapping[str, Any], severity: str
) -> tuple[str, str, str]:
    agent = as_text(data.get("agent"), 120) or "teammate"
    task_id = as_text(data.get("task_id"), 60)
    detail = as_text(data.get("concern"), MAX_DETAIL_CHARS)
    if not detail and task_id:
        detail = f"task #{task_id}"
    return f"{agent} passed teachback", detail, severity


def _render_task_snapshot(
    data: Mapping[str, Any], context: Mapping[str, Any], severity: str
) -> tuple[str, str, str]:
    task_id = as_text(data.get("task_id"), 60) or "?"
    subject = as_text(data.get("subject"), 160)
    owner = as_text(data.get("owner"), 120)
    title = f"Task {task_id} metadata snapshot"
    detail = " · ".join(part for part in (owner, subject) if part)
    return title, detail, severity


def _render_checkpoint(
    data: Mapping[str, Any], context: Mapping[str, Any], severity: str
) -> tuple[str, str, str]:
    phase = as_text(data.get("phase"), 40).upper()
    agents = data.get("active_agents")
    count = len(agents) if isinstance(agents, list) else 0
    title = f"Save point · {phase} complete" if phase else "Save point"
    return title, f"{count} active agents", severity


def _render_commit(
    data: Mapping[str, Any], context: Mapping[str, Any], severity: str
) -> tuple[str, str, str]:
    sha = as_text(data.get("sha"), 60)
    message = as_text(data.get("message"), 200)
    if sha and message:
        title = f"Commit {sha} · {message}"
    elif sha:
        title = f"Commit {sha}"
    else:
        title = "Commit"
    return title, as_text(data.get("note"), MAX_DETAIL_CHARS), severity


def _render_review(
    data: Mapping[str, Any], context: Mapping[str, Any], severity: str
) -> tuple[str, str, str]:
    pr_number = as_int(data.get("pr_number"), None)
    reviewers = as_str_list(data.get("reviewers"))
    title = f"{len(reviewers)} reviewers dispatched to PR" if reviewers else "Review dispatched"
    parts = []
    if reviewers:
        parts.append(", ".join(reviewers))
    if pr_number is not None:
        parts.append(f"PR {pr_number}")
    return title, " · ".join(parts), severity


def _render_finding(
    data: Mapping[str, Any], context: Mapping[str, Any], severity: str
) -> tuple[str, str, str]:
    finding = as_text(data.get("finding"), MAX_DETAIL_CHARS)
    raw_severity = as_text(data.get("severity"), 40).lower()
    if raw_severity == "blocking":
        label, level = "Blocking", "danger"
    elif raw_severity == "suggestion":
        label, level = "Suggestion", "warning"
    elif raw_severity == "nitpick":
        label, level = "Nitpick", "info"
    else:
        label, level = raw_severity.title() or "Finding", severity
    short = finding[:80].rstrip()
    title = f"{label} · {short}" if short else label
    return title, finding, level


def _render_remediation(
    data: Mapping[str, Any], context: Mapping[str, Any], severity: str
) -> tuple[str, str, str]:
    items = as_str_list(data.get("items"))
    fixer = as_text(data.get("fixer"), 120)
    cycle = as_int(data.get("cycle"), None)
    if len(items) == 1:
        title = f"Remediation: {items[0]}"
    elif cycle is not None:
        title = f"Remediation · cycle {cycle}"
    else:
        title = "Remediation"
    return title, f"fixer {fixer}" if fixer else "", severity


def _render_pr_ready(
    data: Mapping[str, Any], context: Mapping[str, Any], severity: str
) -> tuple[str, str, str]:
    commits = as_int(data.get("commits"), None)
    pr_number = as_int(data.get("pr_number"), None)
    number = str(pr_number) if pr_number is not None else ""
    title = f"PR ready · {commits} commits" if commits is not None else "PR ready"
    detail = f"PR {number}" if number else as_text(data.get("pr_url"), MAX_DETAIL_CHARS)
    return title, detail, severity


def _render_alert(
    data: Mapping[str, Any], context: Mapping[str, Any], severity: str
) -> tuple[str, str, str]:
    category = as_text(data.get("category"), 60).upper()
    level = as_text(data.get("level"), 20).upper()
    summary = as_text(data.get("summary"), MAX_DETAIL_CHARS) or as_text(
        data.get("detail"), MAX_DETAIL_CHARS
    )
    event_type = event_type_of(data)
    if event_type == "blocker_raised":
        phase = as_text(data.get("phase"), 40).upper()
        title = f"Blocker raised for {phase}" if phase else "Blocker raised"
        return title, summary, severity
    title = "ALGEDONIC ALERT" + (f" · {category}" if category else "")
    if level and level != "ALERT":
        title += f" · {level}"
    return title, summary, severity


def _render_compaction(
    data: Mapping[str, Any], context: Mapping[str, Any], severity: str
) -> tuple[str, str, str]:
    if event_type_of(data) == "compaction_summary_dropped":
        cause = as_text(data.get("cause"), 120)
        return "Compaction summary dropped", cause, "warning"
    verdict = as_text(data.get("verdict"), 40)
    basis = as_text(data.get("basis"), 40)
    detail = " · ".join(part for part in (f"verdict {verdict}" if verdict else "", f"basis {basis}" if basis else "") if part)
    return "Context compacted", detail, severity


def _render_lifecycle(
    data: Mapping[str, Any], context: Mapping[str, Any], severity: str
) -> tuple[str, str, str]:
    verdict = as_text(data.get("verdict"), 40).lower()
    rules = as_str_list(data.get("rules"), 12)
    count = as_int(data.get("advisories_count"), None)
    if count is None:
        count = len(rules)
    if verdict == "advisory" or count:
        title = f"Gate advisory · {count} rule{'s' if count != 1 else ''} flagged"
        return title, ", ".join(rules), "warning"
    tool = as_text(data.get("tool_name"), 80)
    title = f"Gate allow · {tool}" if tool else "Gate allow"
    return title, "", "muted"


def _render_gate_health(
    data: Mapping[str, Any], context: Mapping[str, Any], severity: str
) -> tuple[str, str, str]:
    hook = as_text(data.get("hook"), 120) or "gate"
    stage = as_text(data.get("stage"), 80)
    error = as_text(data.get("error"), MAX_DETAIL_CHARS)
    title = f"Gate health failure · {hook}"
    detail = " · ".join(part for part in (stage, error) if part)
    return title, detail, "danger"


def _render_emit_skipped(
    data: Mapping[str, Any], context: Mapping[str, Any], severity: str
) -> tuple[str, str, str]:
    skipped = as_text(data.get("skipped_type"), 120)
    cause = as_text(data.get("cause"), 120)
    detail = " · ".join(part for part in (skipped, cause) if part)
    return "Journal emit skipped", detail, "warning"


def _render_refusal(
    data: Mapping[str, Any], context: Mapping[str, Any], severity: str
) -> tuple[str, str, str]:
    agent_type = as_text(data.get("agent_type"), 120) or "teammate"
    classes = as_str_list(data.get("classes"), 8)
    detail = ", ".join(classes) or as_text(data.get("detail"), MAX_DETAIL_CHARS)
    return f"HANDOFF refusal degraded · {agent_type}", detail, "warning"


def _render_realign(
    data: Mapping[str, Any], context: Mapping[str, Any], severity: str
) -> tuple[str, str, str]:
    old = as_text(data.get("from"), 120)
    new = as_text(data.get("to"), 120)
    detail = f"{old} → {new}" if old or new else ""
    return "Team dir realigned", detail, "warning"


def _render_session_lifecycle(
    data: Mapping[str, Any], context: Mapping[str, Any], severity: str
) -> tuple[str, str, str]:
    event_type = event_type_of(data)
    labels = {
        "session_paused": "Session paused",
        "session_refreshed": "Session refreshed",
        "session_consolidated": "Memory consolidation complete",
        "session_resumption_surfaced": "Resumption state available",
        "session_refresh_consumed": "Refresh consumed",
        "session_pause_consumed": "Pause consumed",
        "cleanup_summary": "Cleanup summary",
        "s2_state_seeded": "State seeded",
    }
    title = labels.get(event_type, "Session event")
    parts: list[str] = []
    pr_number = as_int(data.get("pr_number"), None)
    if pr_number is not None:
        parts.append(f"PR {pr_number}")
    for key in ("branch", "worktree_path"):
        value = as_text(data.get(key), 160)
        if value:
            parts.append(value)
    worktrees = as_str_list(data.get("worktrees"), 10)
    if worktrees:
        parts.append(", ".join(worktrees))
    if event_type == "cleanup_summary":
        teams = as_int(data.get("teams_reaped"), None)
        tasks = as_int(data.get("tasks_reaped"), None)
        if teams is not None or tasks is not None:
            parts.append(f"teams {teams or 0} · tasks {tasks or 0}")
    return title, " · ".join(parts), severity


def _render_artifact_paths(
    data: Mapping[str, Any], context: Mapping[str, Any], severity: str
) -> tuple[str, str, str]:
    workflow = as_text(data.get("workflow"), 80) or "artifacts"
    paths = as_str_list(data.get("paths"), 10)
    title = f"Artifacts · {workflow}"
    return title, ", ".join(paths), severity


def _render_wake(
    data: Mapping[str, Any], context: Mapping[str, Any], severity: str
) -> tuple[str, str, str]:
    event_type = event_type_of(data)
    if event_type == "missed_wake":
        task_id = as_text(data.get("task_id"), 60)
        agent = as_text(data.get("agent"), 120)
        since = as_text(data.get("since"), 64)
        title = f"Missed wake · task {task_id}" if task_id else "Missed wake"
        detail = " · ".join(part for part in (agent, f"since {since}" if since else "") if part)
        return title, detail, "warning"
    agent = as_text(data.get("agent"), 120) or "teammate"
    command = as_text(data.get("command"), MAX_DETAIL_CHARS)
    return f"Unflagged background wait · {agent}", command, "warning"


def _render_background_gate(
    data: Mapping[str, Any], context: Mapping[str, Any], severity: str
) -> tuple[str, str, str]:
    verdict = as_text(data.get("verdict"), 60)
    running = as_int(data.get("running"), None)
    detail = f"{running} running" if running is not None else ""
    return f"Background stop gate · {verdict or 'evaluated'}", detail, severity


def _render_pin(
    data: Mapping[str, Any], context: Mapping[str, Any], severity: str
) -> tuple[str, str, str]:
    event_type = event_type_of(data)
    outcome = as_text(data.get("outcome"), 80)
    if event_type == "pin_pruned":
        return "Memory pin pruned", as_text(data.get("heading"), 160), severity
    if event_type == "pin_marker_write":
        title = f"Pin marker · {outcome}" if outcome else "Pin marker"
        detail = " · ".join(
            part for part in (as_text(data.get("route"), 120), as_text(data.get("command"), 120))
            if part
        )
        return title, detail, severity
    title = f"Pin prune skipped · {outcome}" if outcome else "Pin prune skipped"
    return title, as_text(data.get("reason"), MAX_DETAIL_CHARS), severity


def _basename(value: Any) -> str:
    """Final path component of a string, or ""."""
    text = as_text(value, 500)
    if not text:
        return ""
    return text.rstrip("/").rsplit("/", 1)[-1]


def as_list_text(value: Any) -> str:
    """Join a list of scalars into one bounded display string."""
    return ", ".join(as_str_list(value, 10))



def _render_variety(
    data: Mapping[str, Any], context: Mapping[str, Any], severity: str
) -> tuple[str, str, str]:
    variety = normalize_variety(data.get("variety"))
    task_id = as_text(data.get("task_id"), 60)
    scope = as_text(data.get("scope"), 40)
    # Every variety_assessed carries a task_id; only ``scope`` tells a
    # dispatch stamp from the feature assessment.
    if scope == "dispatch":
        title = f"Dispatch variety · task {task_id}" if task_id else "Dispatch variety"
    elif variety:
        title = f"Variety assessed · {variety['total']}/16"
    else:
        title = "Variety assessed"
    detail = ""
    if variety:
        detail = (
            f"novelty {variety['novelty']} · scope {variety['scope']} · "
            f"uncertainty {variety['uncertainty']} · risk {variety['risk']}"
        )
    return title, detail, severity


def _render_dispatch_site(
    data: Mapping[str, Any], context: Mapping[str, Any], severity: str
) -> tuple[str, str, str]:
    task_id = as_text(data.get("task_id"), 60) or "?"
    variety = normalize_variety(data.get("variety"))
    detail = f"variety {variety['total']}" if variety else ""
    return f"Dispatch site · task #{task_id}", detail, severity


def _render_dispatch_variety(
    data: Mapping[str, Any], context: Mapping[str, Any], severity: str
) -> tuple[str, str, str]:
    variety = normalize_variety(data.get("variety"))
    task_id = as_text(data.get("task_id"), 60)
    title = f"Dispatch variety · task {task_id}" if task_id else "Dispatch variety"
    detail = f"{variety['total']}/16" if variety else ""
    return title, detail, severity


_RENDERERS = {
    "session_start": _render_session_start,
    "session_end": _render_session_end,
    "phase_transition": _render_phase_transition,
    "agent_dispatch": _render_dispatch,
    "dispatch_decision": _render_dispatch_decision,
    "dispatch_site": _render_dispatch_site,
    "dispatch_variety": _render_dispatch_variety,
    "variety_assessed": _render_variety,
    "agent_handoff": _render_handoff,
    "teachback_ack": _render_teachback,
    "task_metadata_snapshot": _render_task_snapshot,
    "checkpoint": _render_checkpoint,
    "commit": _render_commit,
    "review_dispatch": _render_review,
    "review_finding": _render_finding,
    "remediation": _render_remediation,
    "pr_ready": _render_pr_ready,
    "algedonic_signal": _render_alert,
    "blocker_raised": _render_alert,
    "compaction_attributed": _render_compaction,
    "compaction_summary_dropped": _render_compaction,
    "lifecycle_decision": _render_lifecycle,
    "gate_health": _render_gate_health,
    "journal_emit_skipped": _render_emit_skipped,
    "handoff_refusal_degraded": _render_refusal,
    "team_realigned": _render_realign,
    "session_paused": _render_session_lifecycle,
    "session_refreshed": _render_session_lifecycle,
    "session_consolidated": _render_session_lifecycle,
    "session_resumption_surfaced": _render_session_lifecycle,
    "session_refresh_consumed": _render_session_lifecycle,
    "session_pause_consumed": _render_session_lifecycle,
    "cleanup_summary": _render_session_lifecycle,
    "s2_state_seeded": _render_session_lifecycle,
    "artifact_paths": _render_artifact_paths,
    "missed_wake": _render_wake,
    "unflagged_background_wait": _render_wake,
    "background_stop_gate": _render_background_gate,
    "pin_pruned": _render_pin,
    "pin_prune_skipped": _render_pin,
    "pin_marker_write": _render_pin,
}
