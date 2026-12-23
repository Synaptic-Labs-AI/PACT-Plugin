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


# The credential words a name must contain to be judged as an assignment
# (after folding, so DB_PAſſWORD and paßword qualify). An authorization name
# is the header pass's, never this one's.
_ASSIGNMENT_WORDS: tuple[str, ...] = (
    "pass", "secret", "token", "apikey", "api_key", "api-key", "accesskey", "access_key",
    "access-key", "privatekey", "private_key", "private-key", "credential", "cookie",
)


def _apply_redaction(text: str) -> str:
    """Every redaction pass, with no pre-check (tests compare it against redact).

    Every pass finds its spans in the original text: key blocks, token shapes
    (Bearer included), URL userinfo, and the name-value lexer. The union is
    replaced once, so no pass reads another's output and none can move the
    quote that ends a value another is judging.
    """
    spans = _pem_spans(text)
    for pattern in _SECRET_VALUE_PATTERNS:
        spans.extend(match.span() for match in pattern.finditer(text))
    spans.extend((match.end(1), match.end() - 1) for match in _URL_USERINFO.finditer(text))
    spans.extend(_Lexer(text).spans())
    return _replace_spans(text, spans)


def _replace_spans(text: str, spans: list[tuple[int, int]]) -> str:
    """``text`` with each run of overlapping or touching spans replaced by one
    REDACTED marker."""
    out: list[str] = []
    cursor = 0
    run_start = run_end = -1
    for start, end in sorted(span for span in spans if span[1] > span[0]):
        if run_end >= 0 and start <= run_end:
            run_end = max(run_end, end)
            continue
        if run_end >= 0:
            out.append(text[cursor:run_start])
            out.append(REDACTED)
            cursor = run_end
        run_start, run_end = start, end
    if run_end >= 0:
        out.append(text[cursor:run_start])
        out.append(REDACTED)
        cursor = run_end
    out.append(text[cursor:])
    return "".join(out)


# Whether a quoted part may close on a later line. True: a part continues
# across line breaks to a closing quote on a later line, and only a part that
# never closes is withheld to the end of its own line. False: every part
# ends at its own line's end.
_QUOTES_CROSS_LINES = True

# Whitespace is exactly these four characters; every other character,
# NBSP and the Unicode line separators included, continues a word.
_WS = " \t\r\n"
# What ends glued text outside a value's own quotes: JSON structure and the
# shell metacharacters.
_GLUE_ENDS = ",}];&|()<>"
# A name (a maximal run of word characters, "." and "-") followed by an
# optional quote, then the separator, the longest form first, with optional
# whitespace around it. The look-behind starts a name only where a run
# begins, and the look-ahead-then-backreference takes the whole run
# atomically, so a long run is never retried character by character.
_PAIR = re.compile(r"(?<![\w.-])(?=(?P<name>[\w.-]+))(?P=name)([\"']?)\s*(::=|:=|\?=|\+=|=>|:|=)(\s*)")
# A separator token alone, for a word that ends in one.
_SEPARATOR_TOKEN = re.compile(r"::=|:=|\?=|\+=|=>|:|=")
# A separator after a withheld value (the R12 "followed by" rule).
_FOLLOWING_SEPARATOR = re.compile(r"\s*(?:::=|:=|\?=|\+=|=>|:|=)\s*")
# A scheme word: letter-led letters, digits and ._~+/- , or punctuation only.
_SCHEME = re.compile(r"[^\W\d_](?:[^\W_]|[._~+/-])*|[^\w \t\r\n\"'\\:=]+")
# A secret flag's name and separator, without its value, so a flag inside
# another flag's value is found too. Any whitespace may separate a flag from
# its value (taken whole, so it never gives back a character to become the
# value), and the value may not start with "-" or a named whitespace.
_FLAG_NAME = re.compile(
    _SECRET_FLAG.pattern.split("(=|[ \\t]+)", 1)[0]
    + r"(=|(?=(?P<gap>\s+))(?P=gap))(?![- \t\r\n])"
)
# A whole number under a count-like name (max_tokens=4096): kept.
_WHOLE_NUMBER = re.compile(r"[+-]?\d+(?:\.\d+)?(?=[ \t\r\n,;&]|$)")
# A whole number filling a value exactly (under a quote-opened name).
_WHOLE_NUMBER_ONLY = re.compile(r"[+-]?\d+(?:\.\d+)?")
# The R17 compound names: a run ending in one of these, once folded and with
# "_" "-" "." removed, is a credential even when glued to text before it.
_COMPOUND_ENDINGS = ("privatekey", "apikey", "accesskey")
_NAME_PUNCTUATION = re.compile(r"[_.-]")

# Stops for the word walks (_Lexer._walk). Unquoted before a glue stop, and
# glued continuation after a quoted part: whitespace, a backslash, a quote or
# a glue stop. Unquoted after a glue stop: whitespace or a backslash only.
_STOPS_OPEN = re.compile(r"[ \t\r\n\\'\",}\];&|()<>]")
_STOPS_PLAIN = re.compile(r"[ \t\r\n\\]")


@functools.lru_cache(maxsize=4096)
def _credential_kind(name: str) -> str:
    """"" (not a credential), "count" (kept when its value is a whole
    number), "authorization" (always scheme mode) or "secret"."""
    if not any(word in _fold_name(name) for word in _ASSIGNMENT_WORDS) \
            and "authorization" not in _fold_name(name):
        return ""
    if "authorization" in _name_segments(name):
        return "authorization"
    if _is_string_secret_name(name):
        return "count"
    if is_secret_key(name):
        return "secret"
    folded = _NAME_PUNCTUATION.sub("", _fold_name(name))
    return "secret" if folded.endswith(_COMPOUND_ENDINGS) else ""


class _Lexer:
    """The name-value pass: one left-to-right shell-word reading of a text.

    Every name followed by a separator is found, at every position, and each
    credential's value is read from its own separator as one shell word:
    bash single quotes, double quotes with \\" and \\\\ escapes, a backslash
    outside quotes joining the next character, glue stops only outside the
    value's own quotes, and whitespace of exactly space, tab, CR and LF. Each
    walk is memoised by its state at every stop it passes, and quotes are
    paired from precomputed indexes, so the pass is linear in the text.
    """

    def __init__(self, text: str) -> None:
        self._text = text
        self._n = len(text)
        self._ends: dict[tuple[str, int], int] = {}
        self._followed: dict[tuple[int, int], int] = {}

    # The indexes below are built on first use: most texts hold no credential
    # pair, and then none is needed.

    @functools.cached_property
    def _single(self) -> list[int]:
        return [m.start() for m in re.finditer("'", self._text)]

    @functools.cached_property
    def _double(self) -> list[int]:
        return [m.start() for m in re.finditer('"', self._text) if not self._escaped(m.start())]

    @functools.cached_property
    def _newlines(self) -> list[int]:
        return [m.start() for m in re.finditer("\n", self._text)]

    @functools.cached_property
    def _quotes(self) -> list[int]:
        return sorted(self._single + self._double)

    @functools.cached_property
    def _open_stops(self) -> list[int]:
        return [m.start() for m in _STOPS_OPEN.finditer(self._text)]

    @functools.cached_property
    def _plain_stops(self) -> list[int]:
        return [m.start() for m in _STOPS_PLAIN.finditer(self._text)]

    @functools.cached_property
    def _openers(self) -> dict[int, int]:
        return self._lex_openers()

    @functools.cached_property
    def _opener_positions(self) -> list[int]:
        return sorted(self._openers)

    @functools.cached_property
    def _spaces(self) -> list[int]:
        return [m.start() for m in re.finditer(r"[ \t\r\n]", self._text)]

    # --- quotes -------------------------------------------------------------

    def _escaped(self, position: int) -> bool:
        slashes = 0
        while position - slashes - 1 >= 0 and self._text[position - slashes - 1] == "\\":
            slashes += 1
        return slashes % 2 == 1

    @staticmethod
    def _after(positions: list[int], position: int) -> int | None:
        index = bisect.bisect_right(positions, position)
        return positions[index] if index < len(positions) else None

    def _line_end(self, position: int) -> int:
        end = self._after(self._newlines, position - 1)
        return self._n if end is None else end

    def _part(self, quote_at: int) -> tuple[int, bool]:
        """(closing quote offset, True), or (end of its line, False) when the
        quoted part at ``quote_at`` never closes."""
        positions = self._single if self._text[quote_at] == "'" else self._double
        close = self._after(positions, quote_at)
        line_end = self._line_end(quote_at)
        if close is None or (not _QUOTES_CROSS_LINES and close > line_end):
            return line_end, False
        return close, True

    def _lex_openers(self) -> dict[int, int]:
        """Each quote that opens a part in the text's own shell reading, with
        the offset its part ends at (its closing quote, or its line's end)."""
        openers: dict[int, int] = {}
        stops = sorted(self._single + [m.start() for m in re.finditer('"', self._text)]
                       + [m.start() for m in re.finditer(r"\\", self._text)])
        index, position = 0, 0
        while index < len(stops):
            at = stops[index]
            if at < position:
                index += 1
                continue
            if self._text[at] == "\\":
                position = at + 2
            elif self._text[at] == "'" or not self._escaped(at):
                end, _closed = self._part(at)
                openers[at] = end
                position = end + 1
            index += 1
        return openers

    # --- words --------------------------------------------------------------

    def _walk(self, mode: str, position: int) -> int:
        """End of a word walked from ``position`` in ``mode``.

        "open": unquoted, no glue stop passed yet; "plain": unquoted after a
        glue stop (quotes open nothing); "glued": continuation after a closed
        quoted part, which a glue stop ends.
        """
        text, visited = self._text, []
        while True:
            stops = self._plain_stops if mode == "plain" else self._open_stops
            stop = self._after(stops, position - 1)
            stop = self._n if stop is None else stop
            known = self._ends.get((mode, stop))
            if known is not None:
                end = known
                break
            visited.append((mode, stop))
            if stop >= self._n:
                end = self._n
                break
            char = text[stop]
            if char in _WS:
                end = stop
                break
            if char == "\\":
                if stop + 1 < self._n and text[stop + 1] == "\n":
                    end = stop + 1
                    break
                position = stop + 2
                continue
            if char in _GLUE_ENDS:
                if mode == "glued":
                    end = stop
                    break
                mode, position = "plain", stop + 1
                continue
            close, closed = self._part(stop)
            if not closed:
                end = close
                break
            mode, position = "glued", close + 1
        end = min(end, self._n)
        for state in visited:
            self._ends[state] = end
        return end

    def word_end(self, start: int) -> int:
        """End of the shell word that starts at ``start`` (``start`` if none)."""
        if start >= self._n or self._text[start] in _WS:
            return start
        if self._text[start] in "'\"":
            close, closed = self._part(start)
            return self._walk("glued", close + 1) if closed else close
        return self._walk("open", start)

    def _enclosing_close(self, name_start: int, separator_end: int, value_start: int) -> int | None:
        """Where the string a quote-opened name sits in closes, or None.

        The name is quote-opened when a quote glued before it (or before its
        glued prefix) opened a part, in the text's own reading, that is still
        open at the separator. A closer, or an empty pair, opens nothing. The
        name's string ends at its own line, so a value that separator
        whitespace carries onto a later line is not enclosed: it starts with
        fresh quote state.
        """
        if value_start > self._line_end(name_start):
            return None
        # The opener is judged by the text's own quote state over the whole
        # glued prefix: parts never nest, so only the last part opened before
        # the name can still be open at it, and it must open inside the
        # prefix (no whitespace between it and the name).
        index = bisect.bisect_left(self._opener_positions, name_start) - 1
        if index < 0:
            return None
        quote_at = self._opener_positions[index]
        space = bisect.bisect_left(self._spaces, name_start) - 1
        if space >= 0 and self._spaces[space] > quote_at:
            return None
        end = self._openers[quote_at]
        if end < separator_end:
            return None
        return end

    def _value_spans(self, value_start: int, enclosing: int | None) -> list[tuple[int, int]]:
        """The spans of one value word read from ``value_start``.

        Under a quote-opened name the value runs to the enclosing string's
        closing quote, which is kept, and goes on after it as glued text.
        """
        if enclosing is None:
            return [(value_start, self.word_end(value_start))]
        if enclosing >= self._n or self._text[enclosing] not in "'\"":
            return [(value_start, enclosing)]  # never closes: to its line's end
        return [(value_start, enclosing), (enclosing + 1, self._walk("glued", enclosing + 1))]

    # --- pairs --------------------------------------------------------------

    def _pairs(self) -> list[tuple[int, int, int, str, bool, int]]:
        """(name start, separator end, value start, kind, spaced, quote) per
        credential pair; ``quote`` is the offset of a quote between the name
        and its separator, or -1."""
        pairs = []
        for match in _PAIR.finditer(self._text):
            kind = _credential_kind(match.group(1))
            if not kind:
                continue
            pairs.append((match.start(), match.end(3), match.end(), kind,
                          bool(match.group(4)), match.end(1) if match.group(2) else -1))
        return pairs

    def spans(self) -> list[tuple[int, int]]:
        text, spans = self._text, []
        pairs = self._pairs()
        names = [pair[0] for pair in pairs]
        for name_start, separator_end, value_start, kind, spaced, quote in pairs:
            enclosing = self._enclosing_close(name_start, separator_end, value_start)
            if quote >= 0 and quote in self._openers:
                # A quote between the name and its separator that opens a part:
                # the value also runs inside that part to its closer, then on
                # as glued text, and both readings are withheld. A count-like
                # name keeps this reading only when the whole part is a number.
                close = self._openers[quote]
                if not (kind == "count" and self._whole_number_to(value_start, close)):
                    if close < self._n and text[close] in "'\"":
                        close = self._walk("glued", close + 1)
                    spans.extend(self._with_following([(value_start, max(value_start, close))]))
            if kind == "count" and self._keeps_number(value_start, enclosing):
                continue
            spans.extend(self._value_reading(value_start, enclosing,
                                             kind == "authorization" or spaced, names))
        for match in _FLAG_NAME.finditer(text):
            enclosing = self._enclosing_close(match.start(1), match.end(1), match.end())
            spans.extend(self._value_reading(match.end(), enclosing, False, names))
        return spans

    def _value_reading(self, value_start: int, enclosing: int | None, scheme_mode: bool,
                       names: list[int]) -> list[tuple[int, int]]:
        """The withheld spans of one value (a pair's or a flag's)."""
        text = self._text
        if enclosing == value_start and enclosing < self._n and text[enclosing] in "'\"":
            # The name's string closes at the value's first character:
            # withhold both readings, the closer and its glued continuation,
            # and a fresh value read from there as if the name were not
            # quote-opened.
            spans = self._with_following(self._value_spans(value_start, enclosing))
            fresh = [(value_start, self.word_end(value_start))]
            if scheme_mode and fresh[0][1] > value_start:
                fresh = [(value_start, self._scheme_end(value_start, fresh[0][1], names))]
            return spans + self._with_following(fresh)
        value = self._value_spans(value_start, enclosing)
        if scheme_mode and enclosing is None and value[0][1] > value_start:
            value = [(value_start, self._scheme_end(value_start, value[0][1], names))]
        return self._with_following(value)

    def _keeps_number(self, value_start: int, enclosing: int | None) -> bool:
        """True when a count-like name's value is a whole number to keep.

        Under a quote-opened name the whole enclosed value must be the number:
        everything up to the string's closer, with nothing glued after it.
        """
        if enclosing is None:
            return _WHOLE_NUMBER.match(self._text, value_start) is not None
        return self._whole_number_to(value_start, enclosing)

    def _whole_number_to(self, value_start: int, close: int) -> bool:
        """True when ``[value_start, close)`` is exactly a whole number, ``close``
        is a real closing quote, and nothing is glued after it."""
        if close >= self._n or self._text[close] not in "'\"":
            return False
        if not _WHOLE_NUMBER_ONLY.fullmatch(self._text, value_start, close):
            return False
        return self._walk("glued", close + 1) == close + 1

    def _with_following(self, value: list[tuple[int, int]]) -> list[tuple[int, int]]:
        """``value`` with its last span carried by the "followed by" rule."""
        start, end = value[-1]
        return [*value[:-1], (start, self._followed_end(start, end))]

    def _scheme_end(self, start: int, first_end: int, names: list[int]) -> int:
        """End of a scheme word and the credential word after it (R14)."""
        text = self._text
        if not _SCHEME.fullmatch(text, start, first_end):
            return first_end
        if _FOLLOWING_SEPARATOR.match(text, first_end):
            return first_end  # a name with its own separator, not a scheme
        second = first_end
        while second < self._n and text[second] in " \t":
            second += 1
        if second == first_end or second >= self._n or text[second] in _WS:
            return first_end
        second_end = self.word_end(second)
        # A credential pair inside the credential word: the extent stops at
        # that pair's name (and a delimiter directly before it); the pair is
        # read on its own.
        index = bisect.bisect_left(names, second)
        if index < len(names) and names[index] < second_end:
            cut = names[index]
            if cut > second and not (text[cut - 1].isalnum() or text[cut - 1] == "_"):
                cut -= 1
            return first_end if cut <= second else cut
        return second_end

    def _followed_end(self, start: int, end: int) -> int:
        """``end``, carried over each separator that follows the word
        ``[start, end)`` and the word after it.

        The separator may also end the word itself, after separator
        whitespace that does not end a word (NBSP and the like) and outside a
        quoted part of the word. Every state this walk passes ends where the
        walk ends, so a chain of values ("a = b = c ...") is walked once.
        """
        visited: list[tuple[int, int]] = []
        while True:
            known = self._followed.get((start, end))
            if known is not None:
                end = known
                break
            visited.append((start, end))
            separator = _FOLLOWING_SEPARATOR.match(self._text, end)
            if separator is not None:
                after = separator.end()
            elif self._ends_in_separator(start, end):
                after = end
                while after < self._n and self._text[after] in " \t\r\n":
                    after += 1
            else:
                break
            following = self.word_end(after)
            if following <= end:
                break
            start, end = after, following
        for state in visited:
            self._followed[state] = end
        return end

    def _ends_in_separator(self, start: int, end: int) -> bool:
        """True when the word ``[start, end)`` ends in non-word-ending
        whitespace and then a separator, outside any quoted part of the word."""
        text = self._text
        separator = end
        while separator > start and end - separator < 3 and text[separator - 1] in ":=?+>":
            separator -= 1
        if separator == end or not _SEPARATOR_TOKEN.fullmatch(text, separator, end):
            return False
        gap = separator
        while gap > start and text[gap - 1].isspace() and text[gap - 1] not in _WS:
            gap -= 1
        if gap == separator:
            return False
        # Outside a quoted part: walk the word's parts up to the separator.
        position = start
        while True:
            quote = self._after(self._quotes, position - 1)
            if quote is None or quote >= separator:
                return True
            close, closed = self._part(quote)
            if not closed or close >= separator:
                return False
            position = close + 1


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
