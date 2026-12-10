"""Compile a ruleset (English) into executable rules.

Compiling a ruleset never raises out of the request: failures are turned into
422 COMPILATION_FAILED by the caller.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter
from typing import Any, Dict, List, Optional, Set, Tuple

from .parser import ParseError, parse_rule
from .rules import CompiledRule, CompiledRuleset
from .tables import BUILTINS, DECISIONS, EVENT_FIELD_NAMES, FEATURES, RULE_REASONS


class CompilationError(Exception):
    """The ruleset cannot be compiled."""


# --------------------------------------------------------------------------
# Cache
# --------------------------------------------------------------------------

_CACHE: Dict[str, dict] = {}


def _cache_key(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------
# Condition walking helpers
# --------------------------------------------------------------------------

def walk_conditions(cond: dict):
    if not isinstance(cond, dict):
        return
    if "all" in cond:
        for c in cond["all"]:
            for x in walk_conditions(c):
                yield x
    elif "any" in cond:
        for c in cond["any"]:
            for x in walk_conditions(c):
                yield x
    elif "not" in cond:
        for x in walk_conditions(cond["not"]):
            yield x
    else:
        yield cond


def walk_leaves(cond: dict):
    for node in walk_conditions(cond):
        if "fact" in node:
            yield node


def walk_values(cond: dict):
    for node in walk_leaves(cond):
        if "value" in node:
            v = node["value"]
            if isinstance(v, list):
                for el in v:
                    yield el
            else:
                yield v


def walk_fact_names(cond: dict):
    for node in walk_leaves(cond):
        f = node.get("fact")
        if isinstance(f, str):
            yield f


# --------------------------------------------------------------------------
# Number / string cross-check
# --------------------------------------------------------------------------

QUOTED_RE = re.compile(r'"([^"]*)"')


def _nfc(s: str) -> str:
    """NFC-normalise a string.

    The parser normalises the quoted values it reads, so the cross-check
    must compare the normalised forms: "cafe" + U+0301 and "caf" + U+00E9 are
    the same word.
    """
    return unicodedata.normalize("NFC", s)


def numbers_in_text(text: str) -> Counter:
    masked = QUOTED_RE.sub('""', text)
    masked = re.sub(
        r"\b(one|two|three|four|five|six|seven|eight|nine|ten)\s+things\b",
        "",
        masked,
        flags=re.IGNORECASE,
    )
    return Counter(int(m) for m in re.findall(r"-?\d+", masked))


def numbers_in_rule(rule: dict) -> Counter:
    vals: Counter = Counter()
    for v in walk_values(rule["when"]):
        if type(v) is int:
            vals[v] += 1
    for f in walk_fact_names(rule["when"]):
        for m in re.findall(r"-?\d+", f):
            vals[int(m)] += 1
    # The filter cues of the subject ("of at least 10000") are part of the
    # rule's meaning even though they are not a compared value.
    for node in walk_leaves(rule["when"]):
        for v in node.get("filters") or ():
            if type(v) is int:
                vals[v] += 1
    return vals


def strings_in_text(text: str) -> Counter:
    return Counter(_nfc(s) for s in QUOTED_RE.findall(text))


def strings_in_rule(rule: dict, text: str = "") -> Counter:
    """The quoted strings the compiled rule carries.

    Only values that were written as quoted literals in the source text are
    counted.  A bare enum word ("the rail is RTGS") is not a quoted string,
    so it is not part of this cross-check -- the check exists to catch a
    quoted literal that the parser dropped or mangled.
    """
    quoted = {_nfc(s) for s in QUOTED_RE.findall(text)}
    return Counter(
        _nfc(v) for v in walk_values(rule["when"])
        if type(v) is str and (not text or _nfc(v) in quoted)
    )


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def _validate_leaf(node: dict, unknown_facts: Set[str]) -> None:
    fact = node.get("fact")
    op = node.get("op")
    value = node.get("value")

    if not isinstance(fact, str) or not fact:
        raise CompilationError("leaf without a fact")
    if op not in ("eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in",
                  "contains_any", "is_missing"):
        raise CompilationError("bad operator %r" % (op,))

    # The subject's filter cues ("of at least 10000") travel with the leaf.
    filters = node.get("filters")
    if filters is not None:
        if not isinstance(filters, list) or not all(
            type(v) is int for v in filters
        ):
            raise CompilationError("filters must be a list of integers")

    # Known fact?  Unknown names are legal but always read as missing.
    if fact.startswith("event."):
        if fact not in EVENT_FIELD_NAMES:
            unknown_facts.add(fact)
    elif fact not in FEATURES and fact not in BUILTINS:
        unknown_facts.add(fact)

    if op == "is_missing":
        if "value" in node:
            raise CompilationError("is_missing must not carry a value")
        return

    if "value" not in node:
        raise CompilationError("operator %r without a value" % (op,))

    if op in ("eq", "neq"):
        if isinstance(value, (list, dict)):
            raise CompilationError("%s needs a scalar value" % op)
    elif op in ("gt", "gte", "lt", "lte"):
        if type(value) is not int:
            raise CompilationError("%s needs an integer value" % op)
    elif op in ("in", "not_in"):
        if not isinstance(value, list):
            raise CompilationError("%s needs a list value" % op)
        for el in value:
            if isinstance(el, (list, dict)):
                raise CompilationError("%s needs a list of scalars" % op)
    elif op == "contains_any":
        if not isinstance(value, list):
            raise CompilationError("contains_any needs a list value")
        for el in value:
            if type(el) is not str:
                raise CompilationError("contains_any needs a list of strings")


def _validate_shape(cond: dict, depth: int = 0) -> None:
    if depth > 5:
        raise CompilationError("condition nested too deeply")
    if not isinstance(cond, dict):
        raise CompilationError("condition is not an object")
    keys = [k for k in ("all", "any", "not", "fact") if k in cond]
    if len(keys) != 1:
        raise CompilationError("condition node must have exactly one of all/any/not/fact")
    if "all" in cond or "any" in cond:
        children = cond.get("all" if "all" in cond else "any")
        if not isinstance(children, list):
            raise CompilationError("all/any must hold a list")
        for c in children:
            _validate_shape(c, depth + 1)
    elif "not" in cond:
        _validate_shape(cond["not"], depth + 1)
    else:
        return


def validate_compiled(text: str, compiled: dict, unknown_facts: Set[str]) -> None:
    when = compiled["when"]
    _validate_shape(when)
    for node in walk_leaves(when):
        _validate_leaf(node, unknown_facts)

    then = compiled["then"]
    if then["decision"] not in DECISIONS:
        raise CompilationError("bad decision %r" % (then["decision"],))
    if then["reason"] not in RULE_REASONS:
        raise CompilationError("bad reason %r" % (then["reason"],))
    if then["freeze"] and then["decision"] != "DECLINE":
        raise CompilationError("freeze on a non-DECLINE rule")

    # Every number and quoted string in the text must appear in the compiled
    # rule, and vice versa.
    tn = numbers_in_text(text)
    rn = numbers_in_rule(compiled)
    if tn != rn:
        raise CompilationError("number mismatch: text %r vs rule %r" % (dict(tn), dict(rn)))

    ts = strings_in_text(text)
    rs = strings_in_rule(compiled, text)
    if ts != rs:
        raise CompilationError("string mismatch: text %r vs rule %r" % (dict(ts), dict(rs)))


# --------------------------------------------------------------------------
# Ruleset compilation
# --------------------------------------------------------------------------

def compile_rule_text(text: str) -> Tuple[dict, Set[str]]:
    """Compile one rule text; raises CompilationError."""
    unknown: Set[str] = set()
    key = _cache_key(text)
    cached = _CACHE.get(key)
    if cached is None:
        try:
            parsed = parse_rule(text)
        except ParseError as exc:
            raise CompilationError(str(exc)) from exc
        validate_compiled(text, parsed, unknown)
        _CACHE[key] = parsed
        compiled = parsed
    else:
        compiled = cached
        # Recompute unknown facts cheaply for the cached copy.
        for node in walk_leaves(compiled["when"]):
            fact = node.get("fact")
            if not isinstance(fact, str):
                continue
            if fact.startswith("event."):
                if fact not in EVENT_FIELD_NAMES:
                    unknown.add(fact)
            elif fact not in FEATURES and fact not in BUILTINS:
                unknown.add(fact)
    return compiled, unknown


def compile_ruleset(ruleset: Any) -> CompiledRuleset:
    """Compile a whole ruleset.  Raises CompilationError."""
    if not isinstance(ruleset, dict):
        raise CompilationError("ruleset is not an object")

    version = ruleset.get("version")
    if not isinstance(version, str):
        raise CompilationError("ruleset version is not a string")

    default = ruleset.get("default")
    if not isinstance(default, dict):
        raise CompilationError("ruleset default is not an object")
    default_decision = default.get("decision")
    default_reason = default.get("reason")
    if default_decision not in DECISIONS:
        raise CompilationError("bad default decision %r" % (default_decision,))
    if default_reason not in RULE_REASONS:
        raise CompilationError("bad default reason %r" % (default_reason,))

    raw_rules = ruleset.get("rules")
    if not isinstance(raw_rules, list):
        raise CompilationError("ruleset rules is not a list")

    compiled_rules: List[CompiledRule] = []
    unknown_facts: Set[str] = set()

    for raw in raw_rules:
        if not isinstance(raw, dict):
            raise CompilationError("rule is not an object")
        rid = raw.get("id")
        if not isinstance(rid, str):
            raise CompilationError("rule id is not a string")
        priority = raw.get("priority")
        if type(priority) is not int:
            raise CompilationError("rule priority is not an integer")
        enabled = raw.get("enabled")
        if type(enabled) is not bool:
            raise CompilationError("rule enabled is not a boolean")
        text = raw.get("text")
        if not isinstance(text, str):
            raise CompilationError("rule text is not a string")

        try:
            compiled, unknown = compile_rule_text(text)
        except CompilationError:
            if not enabled:
                # A disabled rule that fails to parse is simply skipped.
                continue
            raise

        unknown_facts |= unknown
        compiled_rules.append(
            CompiledRule(
                id=rid,
                priority=priority,
                enabled=enabled,
                when=compiled["when"],
                decision=compiled["then"]["decision"],
                reason=compiled["then"]["reason"],
                freeze=bool(compiled["then"]["freeze"]),
                stop=bool(compiled["stop"]),
            )
        )

    return CompiledRuleset(
        version=version,
        default_decision=default_decision,
        default_reason=default_reason,
        rules=compiled_rules,
        unknown_facts=unknown_facts,
    )
