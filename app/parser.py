"""The deterministic English -> compiled-rule parser.

The desk's wording is free but its *meaning* is fixed (Rule Language 1.7), and
every meaning is a composition of a small finite vocabulary.  This module is a
phrase-driven recursive-descent parser over the rule text.

Pipeline:

    raw text
      -> normalise (NFC, smart quotes, whitespace)
      -> extract OUTCOME / REASON / FREEZE / STOP marker spans
      -> remaining text is the CONDITION
      -> recursive descent over a clause list -> condition tree
      -> a leaf resolves its subject phrase to a fact name
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .tables import (
    BUILTINS,
    FEATURES,
    FEATURE_BY_SIGNATURE,
    FEATURE_BY_SIGNATURE_NOINC,
    OUT4,
    FeatureSpec,
    is_int,
)


class ParseError(Exception):
    """The rule text cannot be compiled."""


# --------------------------------------------------------------------------
# Normalisation
# --------------------------------------------------------------------------

def normalise(text: str) -> str:
    t = unicodedata.normalize("NFC", text)
    t = t.replace("\u2019", "'").replace("\u2018", "'")
    t = t.replace("\u201c", '"').replace("\u201d", '"')
    t = t.replace("\u2013", "-").replace("\u2014", "-")
    t = t.replace("\u00a0", " ")
    t = re.sub(r"\s+", " ", t).strip()
    return t


# --------------------------------------------------------------------------
# Marker tables
# --------------------------------------------------------------------------

STOP_TRUE = [
    "don't check any further rules",
    "do not check any further rules",
    "dont check any further rules",
    "stop checking any further rules",
    "don't evaluate any further rules",
    "do not evaluate any further rules",
    "don't look at any later rules",
    "do not look at any later rules",
    "don't check the rest of the rules",
    "do not check the rest of the rules",
    "don't consider any further rules",
    "do not consider any further rules",
    "stop checking further rules",
]

STOP_FALSE = [
    "keep checking the rest",
    "keep checking the remaining rules",
    "keep checking further rules",
    "continue checking the rest",
    "continue checking the remaining rules",
    "do check the rest of the rules",
    "keep evaluating the rest",
    "keep evaluating the remaining rules",
    "keep going through the rest",
    "check the rest of the rules",
]

OUTCOME_MARKERS = [
    # decision + optional "for the analysts"
    ("hold it for the analysts", "HOLD"),
    ("hold this for the analysts", "HOLD"),
    ("hold the payment for the analysts", "HOLD"),
    ("hold the transaction for the analysts", "HOLD"),
    ("approve it", "APPROVE"),
    ("approve this", "APPROVE"),
    ("approve the payment", "APPROVE"),
    ("approve the transaction", "APPROVE"),
    ("decline it", "DECLINE"),
    ("decline this", "DECLINE"),
    ("decline the payment", "DECLINE"),
    ("decline the transaction", "DECLINE"),
    ("hold it", "HOLD"),
    ("hold this", "HOLD"),
    ("hold the payment", "HOLD"),
    ("hold the transaction", "HOLD"),
]

REASON_MARKERS = [
    ("as an account takeover", "ACCOUNT_TAKEOVER"),
    ("as a account takeover", "ACCOUNT_TAKEOVER"),
    ("as account takeover", "ACCOUNT_TAKEOVER"),
    ("as a mule activity", "MULE_ACTIVITY"),
    ("as mule activity", "MULE_ACTIVITY"),
    ("as a social engineering scam", "SOCIAL_ENGINEERING_SCAM"),
    ("as social engineering scam", "SOCIAL_ENGINEERING_SCAM"),
    ("as card testing", "CARD_TESTING"),
    ("as a card testing", "CARD_TESTING"),
    ("as a dormant reactivation", "DORMANT_REACTIVATION"),
    ("as dormant reactivation", "DORMANT_REACTIVATION"),
    ("with no fraud reason", "NONE"),
    ("with no fraud reasons", "NONE"),
    ("without a fraud reason", "NONE"),
]

FREEZE_MARKERS = [
    ("freeze the account", True),
    ("freeze that account", True),
    ("freeze the customer's account", True),
]

FORBIDDEN_OUTCOME_WORDS = ["stop", "block", "reject", "flag", "allow"]


# --------------------------------------------------------------------------
# Span helpers
# --------------------------------------------------------------------------

def _find_phrase(text: str, phrase: str) -> List[int]:
    """All start positions of ``phrase`` in ``text`` (case-insensitive)."""
    low = text.lower()
    pl = phrase.lower()
    out = []
    start = 0
    while True:
        i = low.find(pl, start)
        if i < 0:
            break
        out.append(i)
        start = i + 1
    return out


def _extract_markers(text: str) -> Tuple[str, Dict[str, Any]]:
    """Remove the outcome / reason / freeze / stop marker spans.

    Returns (remaining_text, info).  ``info`` holds the parsed pieces.
    """
    info: Dict[str, Any] = {
        "decision": None,
        "reason": None,
        "freeze": False,
        "stop": None,
    }

    candidates: List[Tuple[int, int, str, Any]] = []  # (start, end, kind, value)

    # A quoted value is data, never a marker: "the memo is \"hold it for the
    # analysts\"" must keep the quoted words intact.
    quoted: List[Tuple[int, int]] = [
        (mo.start(), mo.end()) for mo in QUOTED_RE.finditer(text)
    ]

    def in_quoted(pos: int) -> bool:
        return any(s <= pos < e for s, e in quoted)

    for phrase in STOP_TRUE:
        for i in _find_phrase(text, phrase):
            if not in_quoted(i):
                candidates.append((i, i + len(phrase), "stop", True))
    for phrase in STOP_FALSE:
        for i in _find_phrase(text, phrase):
            if not in_quoted(i):
                candidates.append((i, i + len(phrase), "stop", False))
    for phrase, dec in OUTCOME_MARKERS:
        for i in _find_phrase(text, phrase):
            if not in_quoted(i):
                candidates.append((i, i + len(phrase), "decision", dec))
    for phrase, reason in REASON_MARKERS:
        for i in _find_phrase(text, phrase):
            if not in_quoted(i):
                candidates.append((i, i + len(phrase), "reason", reason))
    for phrase, val in FREEZE_MARKERS:
        for i in _find_phrase(text, phrase):
            if not in_quoted(i):
                candidates.append((i, i + len(phrase), "freeze", val))

    # Longest match wins at each position; earlier positions win over later.
    candidates.sort(key=lambda c: (c[0], -(c[1] - c[0])))
    chosen: List[Tuple[int, int, str, Any]] = []
    occupied: List[Tuple[int, int]] = []
    for c in candidates:
        s, e = c[0], c[1]
        if any(not (e <= os_ or s >= oe) for os_, oe in occupied):
            continue
        occupied.append((s, e))
        chosen.append(c)

    chosen.sort(key=lambda c: c[0])

    keep = [True] * len(text)
    for s, e, kind, value in chosen:
        for i in range(s, e):
            keep[i] = False
        if kind == "decision":
            if info["decision"] is None:
                info["decision"] = value
        elif kind == "reason":
            if info["reason"] is None:
                info["reason"] = value
        elif kind == "freeze":
            info["freeze"] = True
        elif kind == "stop":
            if info["stop"] is None:
                info["stop"] = value

    remaining = "".join(ch for i, ch in enumerate(text) if keep[i])
    remaining = re.sub(r"\s+", " ", remaining).strip()
    remaining = _clean_marker_holes(remaining)
    return remaining, info


# Words that surround a removed marker and are themselves part of the marker
# phrase's grammar ("..., then decline it ..., and don't check ...").
_HOLE_NOISE = [
    r"^then\b[\s,]*",
    r"^and\b[\s,]*",
    r"^or\b[\s,]*",
    r"^then\b[\s,]*",
    r"[,;]\s*and\s*$",
    r"[,;]\s*or\s*$",
    r"[,;]\s*then\s*$",
    r"^[,;]\s*",
    r"\s*[,;]\s*$",
]


def _clean_marker_holes(text: str) -> str:
    """Tidy up the punctuation left behind by the removed marker spans."""
    trailing = ""
    stripped = text.strip()
    if stripped.endswith(".") and not stripped.endswith("..."):
        trailing = "."
        stripped = stripped[:-1].rstrip()

    changed = True
    while changed:
        changed = False
        for rx in _HOLE_NOISE:
            new = re.sub(rx, "", stripped, count=1).strip()
            if new != stripped:
                stripped = new
                changed = True
    # A dangling "and"/"or"/"then" left between two holes.
    stripped = re.sub(r"\b(?:and|or|then)\s*$", "", stripped).strip()
    stripped = re.sub(r"^\s*(?:and|or|then)\b\s*", "", stripped).strip()
    # A trailing run of empty comma-separated slots left by removed markers.
    stripped = re.sub(
        r"(?:\s*[,;]\s*|\s+)\b(?:then|and|or)\b\s*(?:[,;]\s*\b(?:then|and|or)\b\s*)*[,;]?\s*$",
        "",
        stripped,
    ).strip()
    stripped = re.sub(r"(?:\s*[,;]\s*)+$", "", stripped).strip()
    return stripped.strip(" ,;") + trailing


# --------------------------------------------------------------------------
# Filler stripping
# --------------------------------------------------------------------------

LEADING_FILLERS = [
    "if and only if",
    "as soon as",
    "whenever that happens",
    "when that happens",
    "in case",
    "whenever",
    "once that matches",
    "once that happens",
    "as long as",
    "provided that",
    "when",
    "whenever",
    "once",
    "if",
]

TRAILING_FILLERS = [
    "once that matches",
    "whenever that happens",
    "once that happens",
    "and then",
    "then",
]

CONDITION_FILLERS = [
    "on top of both of those",
    "on top of those",
    "on top of that",
    "in addition to that",
    "in addition to those",
    "besides that",
    "besides those",
    "along with that",
    "along with those",
    "as well as",
    "in addition",
    "and also",
]


def _strip_leading_filler(text: str) -> str:
    changed = True
    while changed:
        changed = False
        low = text.lower()
        for filler in LEADING_FILLERS:
            if low.startswith(filler + " "):
                text = text[len(filler):].strip()
                changed = True
                break
            if low == filler:
                return ""
    return text


def _strip_trailing_filler(text: str) -> str:
    changed = True
    while changed:
        changed = False
        low = text.lower().rstrip(" .,;:")
        for filler in TRAILING_FILLERS:
            if low.endswith(" " + filler):
                text = text[: len(text.rstrip(" .,;:")) - len(filler)].strip()
                changed = True
                break
    return text


def _strip_condition_filler(text: str) -> str:
    low = text.lower()
    for filler in CONDITION_FILLERS:
        if low.startswith(filler + " "):
            return text[len(filler):].strip()
        if low == filler:
            return ""
    return text


# --------------------------------------------------------------------------
# Masking
# --------------------------------------------------------------------------

class Mask:
    """Replaces a span with a placeholder so it is never split."""

    def __init__(self, text: str):
        self.text = text
        self.spans: List[Tuple[int, int]] = []
        self.chars = list(text)

    def add(self, start: int, end: int, placeholder: str = "\x00") -> None:
        self.spans.append((start, end))
        for i in range(start, end):
            if self.chars[i] != "\x00":
                self.chars[i] = placeholder

    def masked(self) -> str:
        return "".join(self.chars)

    def is_masked(self, pos: int) -> bool:
        for s, e in self.spans:
            if s <= pos < e:
                return True
        return False


QUOTED_RE = re.compile(r'"([^"]*)"')


def mask_quoted(text: str) -> Mask:
    m = Mask(text)
    for mo in QUOTED_RE.finditer(text):
        m.add(mo.start(), mo.end())
    return m


PAREN_RE = re.compile(r"\([^()]*\)")


def mask_parens(text: str, mask: Mask) -> None:
    """Mask parenthesised spans (they may nest one level)."""
    for _ in range(3):
        found = False
        for mo in PAREN_RE.finditer(mask.masked()):
            if not mask.is_masked(mo.start()):
                mask.add(mo.start(), mo.end())
                found = True
        if not found:
            break


# Boundary phrases.  The number must stay visible, the connective must not
# be split on.
BOUNDARY_RE = re.compile(
    r"(?:no more than|at least|more than|less than)\s+-?\d+(?:\s+[A-Za-z]+)?"
    r"|-?\d+(?:\s+[A-Za-z]+)*\s+(?:or more|or less|or fewer|or greater)"
)

FORBIDDEN_BOUNDARY_RE = re.compile(
    r"\b(?:over|under|above|below|up to|within|between|around|about)\s+-?\d+"
)


# The introducers of a value list.  The list that follows may hold several
# elements separated by commas; the commas must not split the clause.
LIST_INTRODUCERS = (
    "is one of",
    "is none of these",
    "is none of",
    "contains any of these, ignoring case",
)

# A phrase that must not be split on even though it contains a connective.
ATOMIC_PHRASES = (
    "is missing or null",
    "is nothing other than",
    "is something other than",
    "is not equal to",
)

# A clause that qualifies the clause before it rather than standing on its
# own: "..., including this one".  It is merged back into its predecessor.
QUALIFIER_CLAUSES = (
    "including this one",
    "including the current one",
    "including this event",
    "including this payment",
    "including this transaction",
    "counting this one",
    "including itself",
)

# A bare list element: an enum word, a number or a quoted string.
# No ``^`` anchor: ``Pattern.match(text, pos)`` already anchors at ``pos``.
BARE_VALUE_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]*")

# Words that never start a list element: they open a new clause instead
# ("the rail is one of "NPSB", "RTGS", the memo is missing or null").
_NOT_A_VALUE_RE = re.compile(
    r"^(?:the|a|an|and|or|but|it|this|that|these|those|is|are|was|were|"
    r"if|when|then|else|not|no|yes|true|false|null|whose|which|who)\b",
    re.IGNORECASE,
)


def mask_atomic_phrases(text: str, mask: Mask) -> None:
    """Mask phrases that must never be split on, even though they hold a
    connective ("is missing or null")."""
    low = text.lower()
    for phrase in ATOMIC_PHRASES:
        start = 0
        while True:
            i = low.find(phrase, start)
            if i < 0:
                break
            start = i + 1
            if mask.is_masked(i):
                continue
            mask.add(i, i + len(phrase))


def mask_qualifier_clauses(text: str, mask: Mask) -> None:
    """Mask a trailing qualifier clause ("including this one").

    The qualifier belongs to the clause before it, so the comma that
    introduces it must not split the clause list.  The qualifier's own words
    are masked too; the clause text is recovered from the original string.
    """
    low = text.lower()
    for phrase in QUALIFIER_CLAUSES:
        start = 0
        while True:
            i = low.find(phrase, start)
            if i < 0:
                break
            start = i + 1
            if mask.is_masked(i):
                continue
            # The word before the qualifier must be a comma or a space
            # preceded by a comma, so that only a real qualifier is masked.
            j = i - 1
            while j >= 0 and text[j].isspace():
                j -= 1
            if j >= 0 and text[j] != ",":
                continue
            mask.add(i, i + len(phrase))
            # Mask the comma that introduces the qualifier.
            if j >= 0:
                mask.add(j, j + 1)
            # ... and the comma that follows it, so that the qualifier does
            # not split the clause in two.
            k = i + len(phrase)
            while k < len(text) and text[k].isspace():
                k += 1
            if k < len(text) and text[k] == ",":
                mask.add(k, k + 1)


def _aside_end(text: str, start: int) -> int:
    """The end of a ", which is never true" / ", which is always true" aside."""
    end = start
    while end < len(text) and text[end].isspace():
        end += 1
    for word in ("which is never true", "which is always true"):
        if text[end:end + len(word)].lower() == word:
            return end + len(word)
    return start


# The empty-list phrasings are fixed phrases, not lists of elements.
EMPTY_LIST_PHRASES = (
    "an empty list of values, which is never true",
    "an empty list of values",
    "one of an empty list of values, which is never true",
    "one of an empty list of values",
)


def mask_value_lists(text: str, mask: Mask) -> None:
    """Mask the span of a value list so its commas never split a clause.

    The list starts after an introducer and runs over as many elements as
    look like values (a quoted string or a bare word).  It stops at the first
    element that does not look like a value -- that comma belongs to the
    clause structure, not to the list.  A trailing ", which is ..." aside
    belongs to the list and is masked with it.
    """
    low = text.lower()
    # The empty-list phrasings are fixed phrases.
    for phrase in EMPTY_LIST_PHRASES:
        start = 0
        while True:
            i = low.find(phrase, start)
            if i < 0:
                break
            start = i + 1
            if mask.is_masked(i):
                continue
            mask.add(i, i + len(phrase))

    for introducer in LIST_INTRODUCERS:
        start = 0
        while True:
            i = low.find(introducer, start)
            if i < 0:
                break
            start = i + 1
            if mask.is_masked(i):
                continue
            pos = i + len(introducer)
            # Skip whitespace and a colon ("these:").
            while pos < len(text) and (text[pos].isspace() or text[pos] == ":"):
                pos += 1
            end = pos
            while True:
                # Skip the whitespace before the element.
                while pos < len(text) and text[pos].isspace():
                    pos += 1
                mo = QUOTED_RE.match(text, pos)
                if mo is not None:
                    end = mo.end()
                    pos = end
                else:
                    # A bare element must not sit inside an already protected
                    # span (a parenthesised enumeration, an atomic phrase).
                    if mask.is_masked(pos):
                        break
                    mo = BARE_VALUE_RE.match(text, pos)
                    if mo is None or _NOT_A_VALUE_RE.match(mo.group(0)):
                        break
                    end = mo.end()
                    pos = end
                # A following comma continues the list.
                probe = pos
                while probe < len(text) and text[probe].isspace():
                    probe += 1
                if probe < len(text) and text[probe] == ",":
                    after = probe + 1
                    aside = _aside_end(text, after)
                    if aside != after:
                        # The aside closes the list and must not split it.
                        mask.add(i, aside)
                        break
                    pos = probe + 1
                    while pos < len(text) and text[pos].isspace():
                        pos += 1
                    continue
                break
            else:
                pass
            if end > i and not mask.is_masked(i):
                mask.add(i, end)



# --------------------------------------------------------------------------
# Clause splitting
# --------------------------------------------------------------------------

def _find_top_level(text: str, needle: str, mask: Mask) -> int:
    """Index of ``needle`` at depth 0 (outside masked spans)."""
    idx = text.find(needle)
    while idx >= 0:
        if not mask.is_masked(idx) and not mask.is_masked(idx + len(needle) - 1):
            return idx
        idx = text.find(needle, idx + 1)
    return -1


def split_top(text: str) -> List[Tuple[str, str]]:
    """Split a clause list into (clause, connective) pairs.

    The connective is the one that joins this clause to the next: "and", "or"
    or "," (which the caller reads as a plain list separator).
    """
    text = text.strip()
    if not text:
        return []

    mask = mask_quoted(text)
    mask_parens(text, mask)
    mask_atomic_phrases(text, mask)
    mask_qualifier_clauses(text, mask)
    mask_value_lists(text, mask)

    # Mask boundary phrases.  The whole phrase is masked so it is never split
    # on, but the number stays visible (it is copied to just before the mask)
    # because the number cross-check and the leaf parser need it.
    for mo in BOUNDARY_RE.finditer(mask.masked()):
        if mask.is_masked(mo.start()):
            continue
        bm = BOUNDARY_RE.match(text, mo.start())
        if not bm:
            continue
        span = bm.group(0)
        num = re.search(r"-?\d+", span)
        if num:
            # keep the number, mask everything after it
            mask.add(mo.start() + num.end(), mo.end())
            # also mask a preceding connective such as "no more than"
            head = span[: num.start()]
            if head.strip():
                mask.add(mo.start(), mo.start() + num.start())
        else:
            mask.add(mo.start(), mo.end())

    # Atomic "either ... or ..." / "both ... and ..." spans.
    atomics = _find_atomics(text, mask)

    # Now split on top-level commas and bare connectives.
    pieces: List[Tuple[str, str]] = []
    start = 0
    connective = ""
    i = 0
    n = len(text)
    while i < n:
        if any(s <= i < e for s, e in atomics):
            # skip the whole atomic span
            end = max(e for s, e in atomics if s <= i < e)
            i = end
            continue
        if mask.is_masked(i):
            i += 1
            continue
        ch = text[i]
        if ch == ",":
            pieces.append((text[start:i].strip(), ","))
            connective = ""
            start = i + 1
            i += 1
            continue
        if text[i:i + 5] == " and ":
            pieces.append((text[start:i].strip(), "and"))
            start = i + 5
            i += 5
            continue
        if text[i:i + 4] == " or ":
            pieces.append((text[start:i].strip(), "or"))
            start = i + 4
            i += 4
            continue
        i += 1
    pieces.append((text[start:].strip(), connective))

    return [p for p in pieces if p[0]]


def split_atomic(text: str) -> Optional[Tuple[str, str, str]]:
    """Split a leading "either ... or ..." / "both ... and ..." span.

    Returns (kind, left, right) where kind is "ANY" or "ALL", or None when
    the text does not *start* with an atomic group marker.

    The marker must be the first thing in the text: an "either" that appears
    deeper inside a clause belongs to that clause, not to the whole group.
    """
    text = text.strip()
    mask = mask_quoted(text)
    mask_parens(text, mask)
    mask_atomic_phrases(text, mask)
    mask_value_lists(text, mask)
    for mo in BOUNDARY_RE.finditer(mask.masked()):
        if mask.is_masked(mo.start()):
            continue
        bm = BOUNDARY_RE.match(text, mo.start())
        if not bm:
            continue
        span = bm.group(0)
        num = re.search(r"-?\d+", span)
        if num:
            mask.add(mo.start() + num.end(), mo.end())
            head = span[: num.start()]
            if head.strip():
                mask.add(mo.start(), mo.start() + num.start())
        else:
            mask.add(mo.start(), mo.end())

    low = text.lower()
    for word, closer, kind in (("either", " or ", "ANY"), ("both", " and ", "ALL")):
        i = low.find(word)
        if i < 0:
            continue
        # The marker must open the text (only leading whitespace before it).
        if text[:i].strip():
            continue
        after = i + len(word)
        after_ok = after >= len(text) or not text[after].isalnum()
        if not after_ok:
            continue
        if kind == "ALL":
            tail = low[after:after + 12].lstrip()
            if tail.startswith("of those") or tail.startswith("of these") \
                    or tail.startswith("of the"):
                continue
        j = after
        end = -1
        while True:
            k = text.find(closer, j)
            if k < 0:
                break
            if mask.is_masked(k):
                j = k + 1
                continue
            end = k
            break
        if end < 0:
            continue
        left = text[after:end].strip()
        right = text[end + len(closer):].strip()
        return kind, left, right
    return None


def _find_atomics(text: str, mask: Mask) -> List[Tuple[int, int]]:
    """Locate "either ... or ..." and "both ... and ..." spans at depth 0."""
    atomics: List[Tuple[int, int]] = []
    low = text.lower()

    for word, closer in (("either", " or "), ("both", " and ")):
        pos = 0
        while True:
            i = low.find(word, pos)
            if i < 0:
                break
            # the word must stand alone
            before_ok = i == 0 or not text[i - 1].isalnum()
            after = i + len(word)
            after_ok = after >= len(text) or not text[after].isalnum()
            if not (before_ok and after_ok):
                pos = after
                continue
            if mask.is_masked(i):
                pos = after
                continue
            # "both of those" / "both of these" is filler, not a group marker.
            if word == "both":
                tail = low[after:after + 12].lstrip()
                if tail.startswith("of those") or tail.startswith("of these") \
                        or tail.startswith("of the"):
                    pos = after
                    continue
            # find the matching closer at depth 0
            j = after
            end = -1
            while True:
                k = text.find(closer, j)
                if k < 0:
                    break
                if mask.is_masked(k):
                    j = k + 1
                    continue
                end = k
                break
            if end < 0:
                pos = after
                continue
            atomics.append((i, end + len(closer)))
            pos = end + len(closer)

    return atomics


# --------------------------------------------------------------------------
# Group parsing
# --------------------------------------------------------------------------

GROUP_ALL_MARKERS = [
    "all of these",
    "all of the following",
    "all of them",
    "all of an empty list of conditions are met, which is always true",
]

GROUP_ANY_MARKERS = [
    "any one of these",
    "any of the following",
    "any of them",
    "any one of an empty list of values, which is never true",
]

SPELLED_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}

NOT_PREFIX = "it is not the case that"


def _merge_qualifier_clauses(clauses: List[str]) -> List[str]:
    """Fold "..., including this one" into the clause it qualifies."""
    out: List[str] = []
    for clause in clauses:
        low = clause.strip().lower().rstrip(".,;:")
        if out and low in QUALIFIER_CLAUSES:
            out[-1] = out[-1] + ", " + clause.strip()
            continue
        out.append(clause)
    return out


def parse_condition(text: str, depth: int = 0) -> dict:
    if depth > 5:
        raise ParseError("condition nested too deeply")
    text = text.strip()
    if not text:
        raise ParseError("empty condition")

    # "it is not the case that ..."
    low = text.lower()
    if low.startswith(NOT_PREFIX):
        inner = text[len(NOT_PREFIX):].strip()
        return {"not": parse_condition(inner, depth + 1)}

    # Empty group phrasing: "all of an empty list of conditions are met,
    # which is always true" -> an always-true group.  The "any" twin is
    # never true.
    if "all of an empty list of conditions are met" in low:
        return {"all": []}
    if "any of an empty list of conditions" in low or \
            "any one of an empty list of conditions" in low:
        return {"any": []}

    kind = None
    body = text

    # Strip the leading filler ("on top of both of those", ...).
    body = _strip_condition_filler(body)

    m = re.match(
        r"^(?:all of these|all of the following|any one of these|any of the following)\s*:\s*",
        body, re.IGNORECASE,
    )
    if m:
        kind = "ALL" if m.group(0).lower().startswith("all") else "ANY"
        body = body[m.end():].strip()
    else:
        m = re.match(
            r"^(" + "|".join(SPELLED_NUMBERS) + r")\s+things(?:\s+come\s+together)?\s*:\s*",
            body, re.IGNORECASE,
        )
        if m:
            kind = "ALL"
            body = body[m.end():].strip()
        else:
            m = re.match(r"^(both|either)\b", body, re.IGNORECASE)
            if m:
                kind = "ALL" if m.group(1).lower() == "both" else "ANY"
                body = body[m.end():].strip()

    # An atomic "either ... or ..." / "both ... and ..." group.
    if kind is None:
        atomic = split_atomic(body)
        if atomic is not None:
            kind, left, right = atomic
            return {
                "all" if kind == "ALL" else "any": [
                    parse_condition(left, depth + 1),
                    parse_condition(right, depth + 1),
                ]
            }

    pieces = split_top(body)
    clauses = _merge_qualifier_clauses([p for p, _ in pieces])

    connectives = [c for p, c in pieces if p and c in ("and", "or")]
    if len(set(connectives)) > 1:
        raise ParseError("mixed and/or at one level: %r" % (text,))

    if len(clauses) == 1:
        only = _strip_condition_filler(clauses[0])
        if only == text.strip() and kind is None:
            # No progress: this clause is a leaf.
            return parse_leaf(only)
        return parse_condition(only, depth + 1)

    if kind is None:
        kind = "ANY" if "or" in connectives else "ALL"

    children = [parse_condition(_strip_condition_filler(c), depth + 1) for c in clauses]
    return {"all": children} if kind == "ALL" else {"any": children}


# --------------------------------------------------------------------------
# Comparison phrases
# --------------------------------------------------------------------------

COMPARISON_PHRASES: List[Tuple[str, str]] = [
    ("is not equal to", "neq"),
    ("is something other than", "neq"),
    ("is none of these", "not_in"),
    ("is none of", "not_in"),
    ("is one of", "in"),
    ("contains any of these, ignoring case", "contains_any"),
    ("is missing or null", "is_missing"),
    ("is not", "neq"),
    ("is equal to", "eq"),
    ("are equal to", "eq"),
    ("equals", "eq"),
    ("equal to", "eq"),
    ("is the same as", "eq"),
    ("is", "eq"),
    ("was", "eq"),
    ("were", "eq"),
]

UNIT_WORDS = [
    "minutes", "minute", "taka", "times", "time", "payments", "payment",
    "transactions", "transaction", "events", "event", "days", "day",
    "attempts", "attempt", "logins", "login", "bills", "bill", "hours", "hour",
]


# Subject phrases that contain a comparison word inside them.  The word
# belongs to the subject, so the comparison search must skip it:
# "the counterparty is new equals the number 1" -- the "is" is part of the
# subject, the comparison is "equals".
_SUBJECT_PHRASES: Optional[List[str]] = None


def _subject_phrases() -> List[str]:
    global _SUBJECT_PHRASES
    if _SUBJECT_PHRASES is None:
        _SUBJECT_PHRASES = (
            [phrase for phrase, _f, _v in BOOL_PHRASES]
            + [phrase for phrase, _p, _v in IMPLIED_VALUES]
            + [phrase for phrase, _p in FIELD_PHRASES]
        )
    return _SUBJECT_PHRASES


def _mask_subject_phrases(text: str) -> str:
    """Blank out subject phrases that contain a comparison word."""
    out = list(text)
    low = text.lower()
    for phrase in _subject_phrases():
        start = 0
        while True:
            i = low.find(phrase, start)
            if i < 0:
                break
            start = i + 1
            for j in range(i, i + len(phrase)):
                out[j] = "\x00"
    return "".join(out)


def _find_comparison(text: str) -> Optional[Tuple[str, str, str]]:
    """Find the earliest, longest comparison introducer.

    Returns (subject, comparison, op) or None.
    """
    low = text.lower()
    # The search runs over a copy in which the known subject phrases are
    # blanked out, so a comparison word inside a subject ("the counterparty is
    # new") is not mistaken for the comparison itself.
    scan = _mask_subject_phrases(text).lower()
    best = None
    for phrase, op in COMPARISON_PHRASES:
        start = 0
        while True:
            i = scan.find(phrase, start)
            if i < 0:
                break
            before_ok = i == 0 or not (scan[i - 1].isalnum())
            after = i + len(phrase)
            after_ok = after >= len(text) or not text[after].isalnum()
            if before_ok and after_ok:
                if best is None or i < best[0] or (i == best[0] and len(phrase) > best[3]):
                    best = (i, i + len(phrase), op, len(phrase))
            start = i + 1
    if best is None:
        return None
    return text[: best[0]].strip(), text[best[1]:].strip(), best[2]


# --------------------------------------------------------------------------
# Values
# --------------------------------------------------------------------------

def parse_value(text: str) -> Any:
    """Parse a single JSON value from a comparison tail."""
    text = text.strip()
    if not text:
        raise ParseError("missing value")

    low = text.lower()
    for marker, checker in (("the number", "n"), ("the string", "s"),
                            ("the boolean", "b"), ("the text", "t")):
        if low.startswith(marker + " "):
            rest = text[len(marker):].strip()
            if checker == "n":
                m = re.match(r"^-?\d+$", rest)
                if not m:
                    raise ParseError("typed number without a number: %r" % rest)
                return int(rest)
            if checker == "s":
                mo = QUOTED_RE.match(rest)
                if not mo:
                    raise ParseError("typed string without a string: %r" % rest)
                return mo.group(1)
            if checker == "b":
                if rest.lower() not in ("true", "false"):
                    raise ParseError("bad boolean: %r" % rest)
                return rest.lower() == "true"
            return rest

    mo = QUOTED_RE.match(text)
    if mo:
        trailing = text[mo.end():].strip()
        if trailing:
            raise ParseError("trailing text after string value: %r" % trailing)
        return mo.group(1)

    m = re.match(r"^-?\d+(\.\d+)?$", text)
    if m:
        if "." in text:
            raise ParseError("numbers must be whole: %r" % text)
        return int(text)

    if low in ("true", "false"):
        return low == "true"
    if low == "null":
        return None

    # A bare enum word, e.g. `RTGS`
    if re.match(r"^[A-Za-z][A-Za-z0-9_+.-]*$", text):
        return text

    raise ParseError("cannot parse value: %r" % text)


def parse_value_list(text: str) -> List[Any]:
    """Parse the elements of an "is one of ..." / "is none of ..." list."""
    text = text.strip()
    if not text:
        raise ParseError("missing list")

    low = text.lower()
    if "an empty list of values" in low:
        return []

    # "these: A, B, C" -- the list follows the colon.
    if ":" in text:
        head, tail = text.split(":", 1)
        if "these" in head.lower() or "empty list" in head.lower():
            text = tail.strip()
        else:
            text = tail.strip()

    # Strip a trailing explanation.
    text = re.sub(r",\s*which is never true\s*$", "", text, flags=re.IGNORECASE)
    text = re.sub(r",\s*which is always true\s*$", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*which is never true\s*$", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*which is always true\s*$", "", text, flags=re.IGNORECASE)

    parts: List[str] = []
    buf = ""
    in_quote = False
    for ch in text:
        if ch == '"':
            in_quote = not in_quote
            buf += ch
            continue
        if not in_quote and (ch == "," or ch == ";"):
            parts.append(buf.strip())
            buf = ""
            continue
        buf += ch
    if buf.strip():
        parts.append(buf.strip())

    out: List[Any] = []
    for part in parts:
        part = part.strip()
        if not part:
            continue
        # split on a bare "or"
        for sub in re.split(r"\s+or\s+", part):
            sub = sub.strip()
            if not sub:
                continue
            out.append(parse_value(sub))
    return out


def strip_unit(text: str) -> str:
    """Remove a trailing unit word ("50000 Taka" -> "50000")."""
    text = text.strip()
    low = text.lower()
    for unit in UNIT_WORDS:
        if low.endswith(" " + unit):
            return text[: len(text) - len(unit)].strip()
    return text


# --------------------------------------------------------------------------
# Subject resolution
# --------------------------------------------------------------------------

# -- T1: event type nouns -> type sets (and optional filter) ---------------

OUT4_ENUM_RE = re.compile(
    r"\(([^()]*)\)"
)

# The desk says "log in", "logged in", "sign in", "sign-in", "signed in".
LOGIN_RE = re.compile(
    r"\b(?:log(?:ged|s)?[- ]?in|sign(?:ed|s)?[- ]?in|signin|login|logins)\b",
    re.IGNORECASE,
)


def _mentions_login(low: str) -> bool:
    return LOGIN_RE.search(low) is not None


def _classify_types(text: str) -> Tuple[Optional[frozenset], Optional[str]]:
    """Return (type set, filter key) implied by the phrase, or (None, None)."""
    low = text.lower()

    # An explicit parenthesised enumeration of the four kinds.
    for mo in OUT4_ENUM_RE.finditer(text):
        inner = mo.group(1).lower()
        kinds = set()
        if "transfer" in inner:
            kinds.add("TRANSFER")
        if "mfs" in inner and ("cash" in inner or "cashout" in inner or "cash-out" in inner):
            kinds.add("MFS_CASHOUT")
        if "card" in inner:
            kinds.add("CARD_TXN")
        if "bill" in inner:
            kinds.add("BILL_PAY")
        if kinds == set(OUT4):
            return frozenset(OUT4), None
        if len(kinds) == 1:
            return frozenset(kinds), None

    if "outgoing payment" in low or "outgoing transaction" in low or "outgoing money" in low:
        return frozenset(OUT4), None

    filter_key = None
    # "failed to log in", "failed logins", "logins that failed", ...
    if ("fail" in low and _mentions_login(low)) or "unsuccessful login" in low:
        return frozenset({"LOGIN"}), "success_is_false"
    if ("successful" in low or "succeeded" in low) and _mentions_login(low):
        return frozenset({"LOGIN"}), "success_is_true"
    if _mentions_login(low):
        return frozenset({"LOGIN"}), None

    if "password reset" in low:
        return frozenset({"PASSWORD_RESET"}), None
    if "sim swap" in low or "sim change" in low:
        return frozenset({"SIM_SWAP"}), None
    if "device change" in low:
        return frozenset({"DEVICE_CHANGE"}), None
    if "beneficiary" in low:
        return frozenset({"BENEFICIARY_ADD"}), None
    if "bill payment" in low or low.strip().startswith("bills") or " bill " in low:
        return frozenset({"BILL_PAY"}), None
    if "card payment" in low or "card transaction" in low:
        return frozenset({"CARD_TXN"}), None
    # "the largest card payment of the same card" -- the aggregate noun is
    # "card payment", which is a CARD_TXN.
    if "card" in low and ("payment" in low or "transaction" in low or "txn" in low):
        return frozenset({"CARD_TXN"}), None
    # "the number of MFS agents" -- an agent only exists on a cash-out.
    if "mfs" in low and ("agent" in low or "cash" in low):
        return frozenset({"MFS_CASHOUT"}), None
    # "the number of accounts that sent money to the same payee" -- money sent
    # to a payee is a transfer.
    if "payee" in low and ("sent money" in low or "sent" in low or "paid" in low
                           or "money to" in low or "transfer" in low):
        return frozenset({"TRANSFER"}), None
    # "the number of different devices used by the same customer" -- devices
    # are used on a login.
    if "device" in low and ("used by" in low or "used on" in low):
        return frozenset({"LOGIN"}), None
    # "the number of different customers on the same device" -- a device is
    # seen on a login and on a transfer.
    if "device" in low and ("customer" in low or "people" in low or "person" in low):
        return frozenset({"LOGIN", "TRANSFER"}), None
    if "mfs cash" in low or "cash-out" in low or "cash out" in low or "cashout" in low:
        return frozenset({"MFS_CASHOUT"}), None
    if "transfer" in low:
        return frozenset({"TRANSFER"}), None
    return None, None


# -- T2: key phrases --------------------------------------------------------

KEY_PHRASES: List[Tuple[str, str]] = [
    ("the same customer", "CUST"),
    ("this customer", "CUST"),
    ("of the same customer", "CUST"),
    ("for the same customer", "CUST"),
    ("the customer", "CUST"),
    ("the same card", "CARD"),
    ("this card", "CARD"),
    ("of the same card", "CARD"),
    ("the card", "CARD"),
    ("the same device", "DEV"),
    ("this device", "DEV"),
    ("of the same device", "DEV"),
    ("the device", "DEV"),
    ("the same payee account", "CPA"),
    ("the same payee", "CPA"),
    ("this payee", "CPA"),
    ("the payee account", "CPA"),
    ("the payee", "CPA"),
    ("the same account", "ACC"),
    ("this account", "ACC"),
    ("of the same account", "ACC"),
    ("from the same account", "ACC"),
    ("the account", "ACC"),
]


def _classify_key(text: str) -> Optional[str]:
    low = text.lower()
    for phrase, key in KEY_PHRASES:
        if phrase in low:
            return key
    return None


# -- T3: window phrases -----------------------------------------------------

WINDOW_RE = re.compile(
    r"in\s+the\s+(\d+)\s+minutes?\s+before\s+this\s+(?:one|event|transaction|payment)"
)
WINDOW_LAST_RE = re.compile(
    r"in\s+the\s+(?:last|past)\s+(\d+)\s+minutes?"
)
WINDOW_DURING_RE = re.compile(r"during\s+the\s+(\d+)\s+minutes?")
WINDOW_WITHIN_RE = re.compile(r"within\s+the\s+(\d+)\s+minutes?")
WINDOW_OVER_RE = re.compile(r"over\s+the\s+(?:last|past)\s+(\d+)\s+minutes?")


def _classify_window(text: str) -> Optional[int]:
    for rx in (WINDOW_RE, WINDOW_LAST_RE, WINDOW_DURING_RE):
        mo = rx.search(text.lower())
        if mo:
            return int(mo.group(1))
    return None


# -- T4: filter phrases -----------------------------------------------------

def _classify_filter(text: str, types: Optional[frozenset], base_filter: Optional[str]) -> Optional[str]:
    low = text.lower()
    if base_filter:
        return base_filter
    if "at least 10000" in low or "of 10000 or more" in low or "10000 taka or more" in low:
        return "amount_ge_10000"
    if "at most 100" in low or "of 100 or less" in low or "100 taka or less" in low:
        return "amount_le_100"
    if "never paid" in low or "new payee" in low or "first time" in low:
        return None
    return None


# -- T5: aggregate cues -----------------------------------------------------

COUNT_CUES = ["the number of", "how many", "count of", "the count", "the number of times"]
DISTINCT_CUES = [
    "the number of different", "the number of distinct", "how many different",
    "the number of unique", "how many separate", "different values of",
    "the number of separate",
]
SUM_CUES = ["the total", "the sum of", "total amount", "the sum", "how much money"]
MAX_CUES = ["the largest", "the maximum", "the biggest", "the highest", "largest"]
LATEST_CUES = ["the latest", "the most recent", "the last", "the memo of", "the method of"]
MINS_SINCE_CUES = [
    "how many minutes since", "minutes since", "how long ago", "whole minutes",
    "minutes ago", "the new device", "the device it moved to",
]


def _classify_agg(text: str) -> Optional[str]:
    low = text.lower()
    if any(c in low for c in DISTINCT_CUES):
        return "distinct"
    # "how many minutes since ..." is a time, not a count, so the
    # minutes-since cue is checked before the count cue ("how many").
    if any(c in low for c in MINS_SINCE_CUES):
        return "mins_since"
    if any(c in low for c in COUNT_CUES):
        return "count"
    if any(c in low for c in SUM_CUES):
        return "sum"
    if any(c in low for c in MAX_CUES):
        return "max"
    if any(c in low for c in LATEST_CUES):
        return "latest"
    return None


# -- T6: "minutes ago" subjects --------------------------------------------

MINUTES_AGO_RE = re.compile(
    r"^(?P<ev>.+?)\s+(?:was|were|had been|is|are)?\s*(?P<n>\d+)\s+minutes?\s+ago\s*"
    r"(?:(?P<b>or less|or fewer|or more|more than|less than)\s*)?$",
    re.IGNORECASE,
)

# Keyword cues for the "N minutes ago" family.  The desk words these many
# ways ("the customer's SIM was swapped", "their SIM", "the latest SIM swap"),
# so the lookup is by keyword, not by an exact phrase.
RECENT_EVENT_NOUNS: List[Tuple[Tuple[str, ...], str]] = [
    (("sim",), "f.mins_since_sim_swap"),
    (("password", "reset"), "f.mins_since_reset"),
    (("device",), "f.mins_since_device_change"),
    (("failed login", "unsuccessful login", "login attempt that failed"), "f.mins_since_fail"),
    (("successful login",), "f.mins_since_login"),
    (("outgoing payment", "outgoing transaction", "outgoing transfer"), "f.mins_since_out"),
]

BOUNDARY_OPS = {
    "or less": "lte",
    "or fewer": "lte",
    "or more": "gte",
    "more than": "gt",
    "less than": "lt",
}


def _resolve_minutes_ago(subject: str) -> Optional[dict]:
    mo = MINUTES_AGO_RE.match(subject.strip())
    if not mo:
        return None
    ev = mo.group("ev")
    n = int(mo.group("n"))
    bound = (mo.group("b") or "or less").lower()
    op = BOUNDARY_OPS.get(bound, "lte")

    low = ev.lower()
    feature = None
    for cues, fname in RECENT_EVENT_NOUNS:
        if all(cue in low for cue in cues):
            feature = fname
            break
    if feature is None:
        # Undefined concept: build a stable slug and let it read as missing.
        return {"fact": _unknown_slug(ev), "op": op, "value": n}
    return {"fact": feature, "op": op, "value": n}


# -- Boolean built-in phrases ----------------------------------------------

# -- Built-in fact phrases --------------------------------------------------
#
# The plain-language names of the built-in facts.  These are checked before
# the event-field phrases: "the account balance" is a built-in fact, not an
# event field.
BUILTIN_PHRASES: List[Tuple[str, str]] = [
    ("the account balance", "account.balance"),
    ("the available balance", "account.balance"),
    ("the balance before this transaction", "account.balance"),
    ("the balance of the account", "account.balance"),
    ("the hour of the transaction", "txn.hour"),
    ("the transaction hour", "txn.hour"),
    ("the hour of the day", "txn.hour"),
    ("the amount as a percentage of the average monthly outgoing amount",
     "txn.amount_pct_of_monthly_avg"),
    ("the amount percentage of the average monthly outgoing amount",
     "txn.amount_pct_of_monthly_avg"),
    ("the amount as a percentage of the customer's average monthly outgoing amount",
     "txn.amount_pct_of_monthly_avg"),
    ("the number of days since the counterparty was first seen",
     "counterparty.first_seen_days"),
    ("the days since the counterparty was first seen",
     "counterparty.first_seen_days"),
    ("the number of days since the payee was first seen",
     "counterparty.first_seen_days"),
    ("the days since the payee was first seen",
     "counterparty.first_seen_days"),
    ("how many days since the payee was first seen",
     "counterparty.first_seen_days"),
    ("how many days since the counterparty was first seen",
     "counterparty.first_seen_days"),
    ("the number of minutes since the latest beneficiary add for this payee",
     "counterparty.mins_since_beneficiary_add"),
    ("the minutes since the latest beneficiary add for this payee",
     "counterparty.mins_since_beneficiary_add"),
    ("the number of minutes since the payee was added as a beneficiary",
     "counterparty.mins_since_beneficiary_add"),
    ("the minutes since the payee was added as a beneficiary",
     "counterparty.mins_since_beneficiary_add"),
    ("the number of minutes since the customer added this payee as a beneficiary",
     "counterparty.mins_since_beneficiary_add"),
]


BOOL_PHRASES: List[Tuple[str, str, Any]] = [
    ("a payee they have never paid before", "counterparty.is_new", True),
    ("a payee this customer has never paid before", "counterparty.is_new", True),
    ("a payee the customer has never paid before", "counterparty.is_new", True),
    ("a payee never paid before", "counterparty.is_new", True),
    ("a new payee", "counterparty.is_new", True),
    ("a payee they have not paid before", "counterparty.is_new", True),
    ("never paid this payee before", "counterparty.is_new", True),
    ("the payee is a confirmed fraudster", "counterparty.confirmed_fraud", True),
    ("the payee is confirmed as a fraudster", "counterparty.confirmed_fraud", True),
    ("the analysts confirmed this payee as a fraudster", "counterparty.confirmed_fraud", True),
    ("a payee flagged as fraud", "counterparty.confirmed_fraud", True),
    ("a confirmed fraud payee", "counterparty.confirmed_fraud", True),
    ("a payee confirmed as a fraudster", "counterparty.confirmed_fraud", True),
    ("the counterparty is a confirmed fraudster", "counterparty.confirmed_fraud", True),
    ("the counterparty is confirmed as a fraudster", "counterparty.confirmed_fraud", True),
    ("the counterparty is confirmed as fraud", "counterparty.confirmed_fraud", True),
    ("the counterparty has been confirmed as a fraudster",
     "counterparty.confirmed_fraud", True),
    ("the counterparty was confirmed as a fraudster", "counterparty.confirmed_fraud", True),
    ("the counterparty is flagged as fraud", "counterparty.confirmed_fraud", True),
    ("the counterparty is a known fraudster", "counterparty.confirmed_fraud", True),
    ("the counterparty is a confirmed fraud payee", "counterparty.confirmed_fraud", True),
    ("the counterparty was flagged as a fraud payee", "counterparty.confirmed_fraud", True),
    ("the payee is flagged as a confirmed fraud payee",
     "counterparty.confirmed_fraud", True),
    ("the payee is a confirmed fraud payee", "counterparty.confirmed_fraud", True),
    ("the counterparty is a brand new payee", "counterparty.is_new", True),
    ("the counterparty is new", "counterparty.is_new", True),
    ("the counterparty has never been paid before", "counterparty.is_new", True),
    ("made from the customer's usual city", "txn.geo_is_home", True),
    ("made from the customer's home city", "txn.geo_is_home", True),
    ("from the home city", "txn.geo_is_home", True),
    ("from the usual city", "txn.geo_is_home", True),
    ("from the customer's usual city", "txn.geo_is_home", True),
    ("the login succeeded", "event.success", True),
    ("the login worked", "event.success", True),
    ("the login failed", "event.success", False),
]


# -- Event field phrases ----------------------------------------------------

FIELD_PHRASES: List[Tuple[str, str]] = [
    ("the transaction amount", "event.amount"),
    ("the payment amount", "event.amount"),
    ("the amount", "event.amount"),
    ("the rail", "event.rail"),
    ("sent by rtgs", "event.rail"),
    ("sent by npsb", "event.rail"),
    ("sent by beftn", "event.rail"),
    ("sent by internal", "event.rail"),
    ("the customer segment", "event.customer.segment"),
    ("the segment", "event.customer.segment"),
    ("elderly customers", "event.customer.segment"),
    ("elderly people", "event.customer.segment"),
    ("elderly customer", "event.customer.segment"),
    ("student customers", "event.customer.segment"),
    ("students", "event.customer.segment"),
    ("salaried customers", "event.customer.segment"),
    ("salaried customer", "event.customer.segment"),
    ("business customers", "event.customer.segment"),
    ("business customer", "event.customer.segment"),
    ("expatriate families", "event.customer.segment"),
    ("expat families", "event.customer.segment"),
    ("general customers", "event.customer.segment"),
    ("the customer age band", "event.customer.age_band"),
    ("the age band", "event.customer.age_band"),
    ("the account age", "event.customer.account_age_days"),
    ("how old the account is", "event.customer.account_age_days"),
    ("the days since the last activity", "event.customer.last_active_days"),
    ("how long the customer has been inactive", "event.customer.last_active_days"),
    ("the average monthly outgoing amount", "event.customer.avg_monthly_out"),
    ("the average monthly amount", "event.customer.avg_monthly_out"),
    ("the home city", "event.customer.home_geo"),
    ("the usual city", "event.customer.home_geo"),
    ("the customer's home city", "event.customer.home_geo"),
    ("the customer's usual city", "event.customer.home_geo"),
    ("the city", "event.geo"),
    ("the geo", "event.geo"),
    ("the place", "event.geo"),
    ("the device used", "event.device_id"),
    ("the device", "event.device_id"),
    ("the memo text", "event.memo"),
    ("the memo", "event.memo"),
    ("the merchant category", "event.merchant.category"),
    ("the merchant country", "event.merchant.country"),
    ("the merchant", "event.merchant.id"),
    ("the biller category", "event.biller_category"),
    ("the entry mode", "event.entry_mode"),
    ("used online", "event.entry_mode"),
    ("used at a point of sale", "event.entry_mode"),
    ("the agent", "event.agent_id"),
    ("the mfs agent", "event.agent_id"),
    ("the card", "event.card_id"),
    ("the payee account", "event.counterparty.account_id"),
    ("the payee bank", "event.counterparty.bank"),
    ("the payee name", "event.counterparty.name"),
    ("the first time the customer paid this payee", "event.counterparty.first_seen"),
    ("the counterparty is new", "counterparty.is_new"),
    ("the counterparty is a new payee", "counterparty.is_new"),
    ("the payee is new", "counterparty.is_new"),
    ("the source", "event.source"),
    ("who paid the salary", "event.source"),
    ("the source country", "event.source_country"),
    ("where the remittance came from", "event.source_country"),
    ("the old device", "event.old_device_id"),
    ("the new device", "event.new_device_id"),
    ("the reset method", "event.method"),
    ("how the password was reset", "event.method"),
    ("the beneficiary account", "event.beneficiary.account_id"),
    ("the beneficiary bank", "event.beneficiary.bank"),
    ("the beneficiary name", "event.beneficiary.name"),
    ("the referenced seq", "event.ref_seq"),
    ("the earlier event", "event.ref_seq"),
    ("the verdict", "event.verdict"),
    ("the event type", "event.type"),
]

IMPLIED_VALUES: List[Tuple[str, str, Any]] = [
    ("sent by rtgs", "event.rail", "RTGS"),
    ("sent by npsb", "event.rail", "NPSB"),
    ("sent by beftn", "event.rail", "BEFTN"),
    ("sent by internal", "event.rail", "INTERNAL"),
    ("elderly customers", "event.customer.segment", "ELDERLY"),
    ("elderly people", "event.customer.segment", "ELDERLY"),
    ("elderly customer", "event.customer.segment", "ELDERLY"),
    ("student customers", "event.customer.segment", "STUDENT"),
    ("students", "event.customer.segment", "STUDENT"),
    ("salaried customers", "event.customer.segment", "SALARIED"),
    ("salaried customer", "event.customer.segment", "SALARIED"),
    ("business customers", "event.customer.segment", "BUSINESS"),
    ("business customer", "event.customer.segment", "BUSINESS"),
    ("expatriate families", "event.customer.segment", "EXPAT_FAMILY"),
    ("expat families", "event.customer.segment", "EXPAT_FAMILY"),
    ("general customers", "event.customer.segment", "GENERAL"),
    ("used online", "event.entry_mode", "ONLINE"),
    ("used at a point of sale", "event.entry_mode", "POS"),
]

AGE_BANDS = ["18-25", "26-35", "36-45", "46-59", "60+"]

# The leading article is dropped from an unknown-concept slug: "the risk
# score" -> "f.risk_score" (plan 3.13).
_SLUG_ARTICLE_RE = re.compile(r"^(?:the|a|an)\s+")


def _unknown_slug(subject: str) -> str:
    low = subject.lower()
    low = _SLUG_ARTICLE_RE.sub("", low)
    slug = re.sub(r"[^a-z0-9]+", "_", low).strip("_")
    return "f." + (slug or "unknown")


# The name stem a feature family uses when its window is not in the table.
# The rule names an unknown window the way the table names the known ones:
# "the number of outgoing payments ... in the 40 minutes before this one"
# -> f.out_count_40m, "the number of failed logins ... in the 15 minutes
# before this one" -> f.failed_logins_15m.
_UNKNOWN_WINDOW_STEMS: List[Tuple[frozenset, Optional[str], str, str]] = [
    # (types, filter, aggregate, stem)
    (frozenset(OUT4), None, "count", "out_count"),
    (frozenset(OUT4), None, "sum", "out_sum"),
    (frozenset({"LOGIN"}), "success_is_false", "count", "failed_logins"),
    (frozenset({"LOGIN"}), None, "count", "logins"),
    (frozenset({"LOGIN"}), None, "distinct", "devices"),
    (frozenset({"LOGIN"}), "success_is_false", "distinct", "devices"),
    (frozenset({"LOGIN"}), None, "sum", "cust_amt"),
    (frozenset({"CARD_TXN"}), None, "count", "card_count"),
    (frozenset({"CARD_TXN"}), None, "max", "card_max"),
    (frozenset({"CARD_TXN"}), "amount_le_100", "count", "small_card"),
    (frozenset({"MFS_CASHOUT"}), None, "count", "cash_count"),
    (frozenset({"MFS_CASHOUT"}), None, "max", "cash_max"),
    (frozenset({"BILL_PAY"}), None, "count", "bills"),
    (frozenset({"TRANSFER"}), None, "count", "out_count"),
    (frozenset({"TRANSFER"}), None, "max", "tr_max"),
    (frozenset({"TRANSFER"}), None, "sum", "out_sum"),
    (frozenset({"TRANSFER"}), "first_seen_missing_or_null", "sum", "out_new_sum"),
    (frozenset({"TRANSFER"}), None, "distinct", "senders"),
    (frozenset({"TRANSFER", "MFS_CASHOUT"}), "amount_ge_10000", "count", "dev_big"),
    (frozenset({"LOGIN"}), "success_is_false", "count", "dev_fail"),
    (frozenset({"LOGIN", "TRANSFER"}), None, "distinct", "dev_people"),
]


def _unknown_window_name(types, filt, agg, window: int) -> Optional[str]:
    """Name a feature whose window the table does not have."""
    for tset, tfilt, tagg, stem in _UNKNOWN_WINDOW_STEMS:
        if tset != types or tagg != agg:
            continue
        if tfilt != filt:
            continue
        return "f.%s_%dm" % (stem, window)
    return None


def _resolve_subject(subject: str) -> dict:
    """Resolve a subject phrase to (fact name, implied value)."""
    text = subject.strip().rstrip(",")
    low = text.lower()
    if not low:
        raise ParseError("empty subject")

    # 1. minutes-ago subjects
    leaf = _resolve_minutes_ago(text)
    if leaf is not None:
        return leaf

    # 2. boolean built-in phrases
    for phrase, fact, value in BOOL_PHRASES:
        if phrase in low:
            return {"fact": fact, "value": value, "implied": True}

    # 3. phrases that imply a value ("sent by RTGS", "elderly customers").
    #    These come before the plain field phrases because they are the more
    #    specific reading of the same words.
    for phrase, path, value in IMPLIED_VALUES:
        if phrase in low:
            return {"fact": path, "value": value, "implied": True}

    # 3b. age bands ("aged 60 or more" -> the "60+" band).
    if "aged" in low or "older" in low or "age band" in low:
        for band in AGE_BANDS:
            if band in low:
                return {"fact": "event.customer.age_band", "value": band, "implied": True}
        # "aged 60 or more" names the top band even though the text writes
        # "60" and not "60+".
        mo = re.search(r"\b(?:aged|age|older)\s+(\d+)\b", low)
        if mo is not None:
            age = int(mo.group(1))
            best = None
            for band in AGE_BANDS:
                lo_part = band.split("-")[0].rstrip("+")
                hi_part = band.split("-")[-1].rstrip("+")
                if not (lo_part.isdigit() and hi_part.isdigit()):
                    continue
                if int(lo_part) <= age <= int(hi_part):
                    best = band
                elif age > int(hi_part):
                    best = band
            if best is not None:
                return {"fact": "event.customer.age_band", "value": best, "implied": True}

    # 3c. the "latest" / "mins_since" families.  They must be checked before
    # the plain field phrases when the phrase names a *recent* thing -- "the
    # memo of the last transfer" is f.last_memo, not event.memo.
    recent = _resolve_recent_family(text, low, None, None, _classify_agg(text))
    if recent is not None:
        return {"fact": recent, "value": None, "implied": False}

    # 3d. the built-in facts, by their plain-language names ("the account
    #     balance").  They come before the event-field phrases: "the account
    #     balance" is a built-in, not an event field.
    for phrase, fact in BUILTIN_PHRASES:
        if phrase in low:
            return {"fact": fact, "value": None, "implied": False}

    # 3d. event field phrases
    for phrase, path in FIELD_PHRASES:
        if phrase in low:
            return {"fact": path, "value": None, "implied": False}

    # 4. structural signature lookup
    types, base_filter = _classify_types(text)
    key = _classify_key(text)
    window = _classify_window(text)
    inc = "including this one" in low or "including the current one" in low
    agg = _classify_agg(text)
    filt = _classify_filter(text, types, base_filter)

    if types is None:
        # No type set at all: an undefined concept.
        return {"fact": _unknown_slug(text), "value": None, "implied": False,
                "unknown": True}

    if key is None:
        key = "ACC" if types == frozenset(OUT4) else None

    if agg is None:
        agg = "count"

    distinct_of = None
    latest_of = None
    if agg == "distinct":
        # The noun right after "different" says what is counted.  The key
        # phrase ("of the same customer") must not be mistaken for it.
        mo = re.search(r"\bdifferent\s+([a-z]+)", low)
        noun = mo.group(1) if mo else None
        if noun == "customer" or noun == "customers" or noun == "people":
            distinct_of = "customer.id"
        elif noun == "device" or noun == "devices":
            distinct_of = "device_id"
        elif noun == "agent" or noun == "agents":
            distinct_of = "agent_id"
        elif noun == "account" or noun == "accounts":
            distinct_of = "account_id"
        elif "agent" in low:
            distinct_of = "agent_id"
        elif "account" in low:
            distinct_of = "account_id"
        elif "device" in low:
            distinct_of = "device_id"
    if agg == "latest":
        if "memo" in low:
            latest_of = "memo"
        elif "method" in low:
            latest_of = "method"
        elif "device" in low:
            latest_of = "new_device_id"

    spec = _lookup_feature(types, key, window, filt, inc, agg, distinct_of, latest_of)
    if spec is not None:
        return {"fact": spec.name, "value": None, "implied": False}

    # The "latest" / "mins_since" families use dedicated subject phrases.
    # They only apply when the phrase names a *recent* thing -- never to a
    # counted thing ("the number of outgoing payments ... in the 40 minutes
    # before this one" is a count, not a "last outgoing payment").
    feature = _resolve_recent_family(text, low, types, key, agg)
    if feature is not None:
        return {"fact": feature, "value": None, "implied": False}

    # A window the table does not have: name it the way the table names the
    # known ones ("f.out_count_40m").
    if window is not None:
        name = _unknown_window_name(types, filt, agg, window)
        if name is not None:
            return {"fact": name, "value": None, "implied": False, "unknown": True}

    # Undefined concept -> an unknown fact name that always reads as missing.
    return {"fact": _unknown_slug(text), "value": None, "implied": False,
            "unknown": True}


def _lookup_feature(types, key, window, filt, inc, agg, distinct_of, latest_of):
    sig = (types, key, window, filt, inc, agg, distinct_of, latest_of)
    spec = FEATURE_BY_SIGNATURE.get(sig)
    if spec is not None:
        return spec
    # Relaxation: the phrase names one of the feature's types but not all of
    # them ("the number of transfers of the same device of at least 10000"
    # names TRANSFER; the feature counts TRANSFER and MFS_CASHOUT).
    if types is not None:
        cands = [
            s for s in FEATURES.values()
            if types < s.types
            and (s.key, s.window, s.filter, s.inc, s.agg, s.distinct_of,
                 s.latest_of) == (key, window, filt, inc, agg, distinct_of, latest_of)
        ]
        if len(cands) == 1:
            return cands[0]
        if len(cands) > 1:
            raise ParseError("ambiguous feature: %r" % (sig,))
    # Relaxation: drop `inc`.
    sig2 = (types, key, window, filt, agg, distinct_of, latest_of)
    cands = FEATURE_BY_SIGNATURE_NOINC.get(sig2) or []
    if len(cands) == 1:
        return cands[0]
    if len(cands) > 1:
        raise ParseError("ambiguous feature: %r" % (sig2,))
    # Relaxation: drop distinct_of / latest_of.
    sig3 = (types, key, window, filt, inc, agg)
    cands3 = [s for s in FEATURES.values()
              if (s.types, s.key, s.window, s.filter, s.inc, s.agg) == sig3]
    if len(cands3) == 1:
        return cands3[0]
    if len(cands3) > 1:
        raise ParseError("ambiguous feature: %r" % (sig3,))
    # Relaxation: drop agg (keep count).
    sig4 = (types, key, window, filt, inc, "count", None, None)
    spec4 = FEATURE_BY_SIGNATURE.get(sig4)
    if spec4 is not None:
        return spec4
    return None


RECENT_FAMILY = [
    # (marker phrases, feature name)
    (("sim swap",), "f.mins_since_sim_swap"),
    (("sim was swapped",), "f.mins_since_sim_swap"),
    (("password reset",), "f.mins_since_reset"),
    (("password was reset",), "f.mins_since_reset"),
    (("device change",), "f.mins_since_device_change"),
    (("device was changed",), "f.mins_since_device_change"),
    (("failed login",), "f.mins_since_fail"),
    (("successful login",), "f.mins_since_login"),
    (("outgoing payment",), "f.mins_since_out"),
    (("outgoing transaction",), "f.mins_since_out"),
]


def _resolve_recent_family(text: str, low: str, types, key, agg) -> Optional[str]:
    """Resolve 'the last memo of a transfer', 'how long since the SIM swap'.

    Only the ``latest`` and ``mins_since`` aggregates use these phrases.  A
    counted phrase ("the number of outgoing payments ...") must never be
    resolved as "the last outgoing payment".
    """
    if agg not in ("latest", "mins_since"):
        return None

    # "the memo of the last transfer" / "the memo of the last outgoing
    # payment" name the *value* of the last event, not a time since it.
    if "memo" in low:
        if "outgoing payment" in low or "outgoing transaction" in low:
            return "f.last_out_memo"
        if "transfer" in low:
            return "f.last_memo"
    if "reset method" in low or ("method" in low and "password" in low):
        return "f.last_reset_method"
    if "new device" in low or "device it moved to" in low:
        return "f.new_device"

    for markers, name in RECENT_FAMILY:
        if not any(m in low for m in markers):
            continue
        if name == "f.mins_since_sim_swap" and "sim" not in low:
            continue
        if name == "f.mins_since_reset" and "password" not in low and "reset" not in low:
            continue
        if name == "f.mins_since_device_change" and "device" not in low:
            continue
        if name == "f.mins_since_fail" and "fail" not in low:
            continue
        if name == "f.mins_since_login" and "successful login" not in low:
            continue
        if name == "f.mins_since_out" and "outgoing" not in low:
            continue
        # Distinguish the "latest" feature from the "mins_since" feature.
        if name == "f.mins_since_sim_swap" and "latest" in low and "minutes" not in low:
            return "f.mins_since_sim_swap"
        return name

    return None


# --------------------------------------------------------------------------
# Leaf parsing
# --------------------------------------------------------------------------

# A numeric threshold that sits *inside* the subject, as in
# "the account has already sent 1 or more outgoing payments" or
# "the customer has failed to log in 2 or more times".
#
# Group 1: the connective that introduces the threshold.
# Group 2: the number.
THRESHOLD_RES: List[Tuple[re.Pattern, str]] = [
    (re.compile(r"\b(?:no more than|at most)\s+(-?\d+)", re.IGNORECASE), "lte"),
    (re.compile(r"\b(?:at least)\s+(-?\d+)", re.IGNORECASE), "gte"),
    (re.compile(r"\b(?:more than|greater than)\s+(-?\d+)", re.IGNORECASE), "gt"),
    (re.compile(r"\b(?:less than|fewer than)\s+(-?\d+)", re.IGNORECASE), "lt"),
    (re.compile(r"(-?\d+)\s+(?:or more|or greater)", re.IGNORECASE), "gte"),
    (re.compile(r"(-?\d+)\s+(?:or less|or fewer|or fewer than)", re.IGNORECASE), "lte"),
]


# Unit words that may follow a threshold and belong to the counted noun
# ("2 or more times", "1 or more outgoing payments").
THRESHOLD_UNIT_RE = re.compile(
    r"^\s*(?:times?|payments?|transactions?|attempts?|occurrences?|events?|"
    r"logins?|sign-?ins?|bills?|counts?)\b",
    re.IGNORECASE,
)


def _find_threshold(text: str) -> Optional[Tuple[str, str, int]]:
    """Find a numeric threshold embedded in the clause.

    Returns (subject_without_threshold, op, value, is_filter) or None.

    The threshold's own phrase is kept in the subject when it doubles as a
    filter cue: "the number of transfers of the same device of at least
    10000" keeps "of at least 10000" so that the subject resolves to the
    amount-filtered feature.  Such a threshold is a *filter*, not the
    comparison of the clause: the clause still compares the count itself
    ("... is 1 or more").
    """
    best = None
    for rx, op in THRESHOLD_RES:
        mo = rx.search(text)
        if mo is None:
            continue
        if best is None or mo.start() < best[0]:
            best = (mo.start(), op, int(mo.group(1)), mo.end())
    if best is None:
        return None
    start, op, value, end = best
    rest = text[end:]
    # A unit word right after the threshold belongs to the counted noun.
    um = THRESHOLD_UNIT_RE.match(rest)
    if um is not None:
        rest = rest[um.end():]
    head = text[:start]
    # A comparison word just before the threshold belongs to the comparison,
    # not to the subject ("the risk score is more than 70" -> the subject is
    # "the risk score").
    head = re.sub(r"\s*\b(?:is|was|were|are)\s*$", "", head, flags=re.IGNORECASE)
    # "of at least 10000" / "of 100 or less" is a filter cue, not a threshold:
    # it must stay in the subject so that the subject resolves to the
    # amount-filtered feature.
    is_filter = head.rstrip().lower().endswith("of")
    if is_filter:
        head = head.rstrip()[: -len("of")].rstrip() + " of " + text[start:end]
    subject = re.sub(r"\s+", " ", head + " " + rest).strip()
    subject = re.sub(r"\s+([,.;])", r"\1", subject)
    return subject, op, value, is_filter


def _leaf_for_comparison(fact: str, op: str, comparison: str,
                         filters: Optional[List[int]] = None) -> dict:
    """Build the leaf for a comparison tail ("50000 or more", '"NPSB", ...').

    The boundary phrasings are resolved here, so that "the amount is 50000 or
    more" is gte 50000 and not an unparseable value.

    ``filters`` holds the numbers of the filter cues that the subject carried
    ("of at least 10000").  They are part of the rule's meaning, so they are
    recorded on the leaf and the number cross-check sees them.
    """
    leaf = _leaf_value(fact, op, comparison)
    if filters:
        leaf["filters"] = list(filters)
    return leaf


def _leaf_value(fact: str, op: str, comparison: str) -> dict:
    if op == "is_missing":
        return {"fact": fact, "op": "is_missing"}

    if op in ("in", "not_in"):
        values = parse_value_list(comparison)
        return {"fact": fact, "op": op, "value": values}

    if op == "contains_any":
        values = parse_value_list(comparison)
        for v in values:
            if not isinstance(v, str):
                raise ParseError("contains_any needs strings: %r" % comparison)
        return {"fact": fact, "op": op, "value": values}

    tail = comparison.strip()

    # Boundary phrasings.  A unit word may sit between the number and the
    # connective ("50000 Taka or more").
    bm = re.match(r"^(?P<pre>.*?)no more than\s+(?P<n>-?\d+)\b.*$", tail, re.IGNORECASE)
    if bm:
        return {"fact": fact, "op": "lte", "value": int(bm.group("n"))}
    bm = re.match(r"^(?P<pre>.*?)at least\s+(?P<n>-?\d+)\b.*$", tail, re.IGNORECASE)
    if bm:
        return {"fact": fact, "op": "gte", "value": int(bm.group("n"))}
    bm = re.match(r"^(?P<pre>.*?)more than\s+(?P<n>-?\d+)\b.*$", tail, re.IGNORECASE)
    if bm:
        return {"fact": fact, "op": "gt", "value": int(bm.group("n"))}
    bm = re.match(r"^(?P<pre>.*?)less than\s+(?P<n>-?\d+)\b.*$", tail, re.IGNORECASE)
    if bm:
        return {"fact": fact, "op": "lt", "value": int(bm.group("n"))}
    bm = re.match(r"^(?P<pre>.*?)(?P<n>-?\d+)\b(?:\s+[A-Za-z]+)?\s+or more\b.*$", tail, re.IGNORECASE)
    if bm:
        return {"fact": fact, "op": "gte", "value": int(bm.group("n"))}
    bm = re.match(r"^(?P<pre>.*?)(?P<n>-?\d+)\b(?:\s+[A-Za-z]+)?\s+or less\b.*$", tail, re.IGNORECASE)
    if bm:
        return {"fact": fact, "op": "lte", "value": int(bm.group("n"))}
    bm = re.match(r"^(?P<pre>.*?)(?P<n>-?\d+)\b(?:\s+[A-Za-z]+)?\s+or fewer\b.*$", tail, re.IGNORECASE)
    if bm:
        return {"fact": fact, "op": "lte", "value": int(bm.group("n"))}

    tail = strip_unit(tail)
    if not tail:
        raise ParseError("comparison without a value: %r" % comparison)

    value = parse_value(tail)
    return {"fact": fact, "op": op, "value": value}


def parse_leaf(text: str) -> dict:
    text = text.strip()

    # A forbidden boundary word ("over 50000", "within 30 minutes") is never
    # the desk's wording.  It is a compile error, not a comparison.
    mo = FORBIDDEN_BOUNDARY_RE.search(text)
    if mo is not None:
        raise ParseError("forbidden boundary word %r" % (mo.group(0),))

    # The "N minutes ago" pattern covers the whole clause: the verb belongs to
    # the subject ("the customer's SIM was swapped 60 minutes ago or less").
    # It must be tried before the comparison-introducer split, otherwise "was"
    # would cut the phrase in half.
    ago = _resolve_minutes_ago(text.rstrip(". "))
    if ago is not None:
        return ago

    stripped = text.rstrip(". ")

    # A clause that names both a fact and its value on its own ("elderly
    # customers", "sent by RTGS", "aged 60 or more").  This is checked on the
    # whole clause before anything else, because the implied reading is the
    # only correct one -- "aged 60 or more" is the "60+" age band, not a
    # numeric comparison against 60.
    whole = _resolve_subject(stripped)
    if whole.get("implied"):
        return {"fact": whole["fact"], "op": "eq", "value": whole["value"]}

    # A threshold embedded in the subject: "the account has already sent
    # 1 or more outgoing payments (...) in the 10 minutes before this one".
    # It is tried before the comparison introducer because "is 1 or more" and
    # "1 or more" name the same thing, and the subject form must keep the
    # counted noun ("2 or more times") with the noun it counts.
    thr = _find_threshold(stripped)
    if thr is not None:
        subject, op, value, is_filter = thr
        if not is_filter:
            resolved = _resolve_subject(subject)
            if resolved.get("implied"):
                return {"fact": resolved["fact"], "op": "eq", "value": resolved["value"]}
            return {"fact": resolved["fact"], "op": op, "value": value}
        # The threshold is a filter ("of at least 10000"), so the clause's own
        # comparison is the one that matters ("... is 1 or more").  The
        # subject keeps the filter cue, so it still resolves to the filtered
        # feature.
        found = _find_comparison(stripped)
        if found is not None:
            c_subject, comparison, c_op = found
            resolved = _resolve_subject(c_subject)
            if resolved.get("implied"):
                return {"fact": resolved["fact"], "op": "eq", "value": resolved["value"]}
            return _leaf_for_comparison(resolved["fact"], c_op, comparison,
                                        filters=[value])
        resolved = _resolve_subject(subject)
        if resolved.get("implied"):
            return {"fact": resolved["fact"], "op": "eq", "value": resolved["value"]}
        return {"fact": resolved["fact"], "op": op, "value": value}

    found = _find_comparison(stripped)
    if found is None:
        # A bare subject with no comparison at all: "the number of outgoing
        # payments (...) in the 10 minutes before this one".  The desk means
        # "there is at least one", so the leaf is gte 1 on the resolved fact.
        # An unknown concept is legal here too (plan 3.13): it compiles to a
        # leaf with an unknown fact name, which always reads as missing.
        return {"fact": whole["fact"], "op": "gte", "value": 1}

    subject, comparison, op = found
    resolved = _resolve_subject(subject)
    fact = resolved["fact"]

    # A value that the subject implies ("elderly customers").
    if resolved.get("implied"):
        return {"fact": fact, "op": "eq", "value": resolved["value"]}

    return _leaf_for_comparison(fact, op, comparison)


# --------------------------------------------------------------------------
# The rule parser
# --------------------------------------------------------------------------

def parse_rule(text: str) -> dict:
    """Parse one rule text into a compiled rule body.

    Returns a dict with keys: when, then {decision, reason, freeze}, stop.
    """
    if not isinstance(text, str) or not text.strip():
        raise ParseError("empty rule text")

    normalised = normalise(text)
    remaining, info = _extract_markers(normalised)

    if info["decision"] is None:
        raise ParseError("no decision in %r" % text)
    if info["reason"] is None:
        raise ParseError("no reason in %r" % text)
    if info["stop"] is None:
        raise ParseError("no stop flag in %r" % text)

    condition_text = _strip_trailing_filler(_strip_leading_filler(remaining))

    if not condition_text:
        raise ParseError("no condition in %r" % text)

    try:
        when = parse_condition(condition_text)
    except ParseError:
        raise
    except Exception as exc:  # pragma: no cover - defensive
        raise ParseError("cannot parse condition %r: %s" % (text, exc))

    return {
        "when": when,
        "then": {
            "decision": info["decision"],
            "reason": info["reason"],
            "freeze": bool(info["freeze"]),
        },
        "stop": bool(info["stop"]),
    }
