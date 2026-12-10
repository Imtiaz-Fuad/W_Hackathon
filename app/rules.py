"""Operators, condition evaluation, rule matching and A1/A2 aggregation."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .features import MISSING

# --------------------------------------------------------------------------
# Operators -- strict types, no coercion
# --------------------------------------------------------------------------

def _is_number(x: Any) -> bool:
    return type(x) in (int, float) and type(x) is not bool


def op_eq(fact: Any, value: Any) -> bool:
    if fact is MISSING or fact is None:
        return False
    if type(fact) is not type(value):
        return False
    return fact == value


def op_neq(fact: Any, value: Any) -> bool:
    if fact is MISSING or fact is None:
        return False
    if type(fact) is not type(value):
        return False
    return fact != value


def _num_cmp(fact: Any, value: Any, op) -> bool:
    if fact is MISSING or fact is None:
        return False
    if not _is_number(fact) or not _is_number(value):
        return False
    return op(fact, value)


def op_gt(fact: Any, value: Any) -> bool:
    return _num_cmp(fact, value, lambda a, b: a > b)


def op_gte(fact: Any, value: Any) -> bool:
    return _num_cmp(fact, value, lambda a, b: a >= b)


def op_lt(fact: Any, value: Any) -> bool:
    return _num_cmp(fact, value, lambda a, b: a < b)


def op_lte(fact: Any, value: Any) -> bool:
    return _num_cmp(fact, value, lambda a, b: a <= b)


def op_in(fact: Any, value: Any) -> bool:
    if fact is MISSING or fact is None:
        return False
    if not isinstance(value, list):
        return False
    for el in value:
        if type(el) is type(fact) and el == fact:
            return True
    return False


def op_not_in(fact: Any, value: Any) -> bool:
    # A missing fact makes every operator except is_missing false -- including
    # not_in.
    if fact is MISSING or fact is None:
        return False
    if not isinstance(value, list):
        return False
    for el in value:
        if type(el) is type(fact) and el == fact:
            return False
    return True


def _norm(s: str) -> str:
    return unicodedata.normalize("NFC", s).lower()


def op_contains_any(fact: Any, value: Any) -> bool:
    if fact is MISSING or fact is None:
        return False
    if type(fact) is not str:
        return False
    if not isinstance(value, list):
        return False
    if len(value) == 0:
        return False
    nf = _norm(fact)
    for el in value:
        if type(el) is not str:
            continue
        ne = _norm(el)
        if ne == "" or ne in nf:
            return True
    return False


def op_is_missing(fact: Any, value: Any) -> bool:
    return fact is MISSING or fact is None


OPS = {
    "eq": op_eq,
    "neq": op_neq,
    "gt": op_gt,
    "gte": op_gte,
    "lt": op_lt,
    "lte": op_lte,
    "in": op_in,
    "not_in": op_not_in,
    "contains_any": op_contains_any,
    "is_missing": op_is_missing,
}


# --------------------------------------------------------------------------
# Compiled rules
# --------------------------------------------------------------------------

@dataclass
class CompiledRule:
    id: str
    priority: int
    enabled: bool
    when: dict
    decision: str
    reason: str
    freeze: bool
    stop: bool


@dataclass
class CompiledRuleset:
    version: str
    default_decision: str
    default_reason: str
    rules: List[CompiledRule] = field(default_factory=list)
    unknown_facts: set = field(default_factory=set)

    @property
    def enabled_rules_sorted(self) -> List[CompiledRule]:
        return sorted(
            (r for r in self.rules if r.enabled),
            key=lambda r: (r.priority, r.id),
        )


@dataclass
class EvalResult:
    decision: str
    reasons: List[str]
    matched_rules: List[str]
    matched: List[CompiledRule] = field(default_factory=list)


# --------------------------------------------------------------------------
# Evaluation
# --------------------------------------------------------------------------

def eval_condition(cond: dict, ctx) -> bool:
    if not isinstance(cond, dict):
        return False
    if "all" in cond:
        return all(eval_condition(c, ctx) for c in cond["all"])
    if "any" in cond:
        return any(eval_condition(c, ctx) for c in cond["any"])
    if "not" in cond:
        return not eval_condition(cond["not"], ctx)
    fact = cond.get("fact")
    op = cond.get("op")
    value = cond.get("value")
    fn = OPS.get(op)
    if fn is None:
        return False
    return fn(ctx.read_fact(fact), value)


def evaluate(ruleset: CompiledRuleset, ctx) -> EvalResult:
    matched: List[CompiledRule] = []
    for rule in ruleset.enabled_rules_sorted:
        if not eval_condition(rule.when, ctx):
            continue
        matched.append(rule)
        if rule.stop:
            break
    return aggregate(matched, ruleset.default_decision, ruleset.default_reason)


SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def aggregate(
    matched: Sequence[CompiledRule],
    default_decision: str,
    default_reason: str,
) -> EvalResult:
    """A1/A2: most severe decision wins; reasons come from the matched rules
    that share that decision, in evaluation order, NONE dropped unless nothing
    else remains."""
    if not matched:
        return EvalResult(default_decision, [default_reason], [], [])

    final = max(
        (r.decision for r in matched),
        key=lambda d: SEVERITY.get(d, 0),
    )

    reasons: List[str] = []
    for r in matched:
        if r.decision == final and r.reason not in reasons:
            reasons.append(r.reason)
    real = [r for r in reasons if r != "NONE"]
    reasons = real if real else ["NONE"]

    return EvalResult(final, reasons, [r.id for r in matched], list(matched))


# --------------------------------------------------------------------------
# The fact set to report
# --------------------------------------------------------------------------

def collect_facts(ruleset: CompiledRuleset) -> List[str]:
    """Ordered list of non-event fact names read by the enabled rules.

    Rules in evaluation order; within a rule, the condition tree in document
    order.  A fact read only under a `not` is still reported.
    """
    out: List[str] = []
    seen = set()

    def walk(cond: dict) -> None:
        if not isinstance(cond, dict):
            return
        if "all" in cond:
            for c in cond["all"]:
                walk(c)
        elif "any" in cond:
            for c in cond["any"]:
                walk(c)
        elif "not" in cond:
            walk(cond["not"])
        else:
            f = cond.get("fact")
            if not isinstance(f, str) or f.startswith("event."):
                return
            if f not in seen:
                seen.add(f)
                out.append(f)

    for rule in ruleset.enabled_rules_sorted:
        walk(rule.when)
    return out


def build_facts(ruleset: CompiledRuleset, ctx) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for name in collect_facts(ruleset):
        v = ctx.read_fact(name)
        out[name] = None if v is MISSING else v
    return out


# --------------------------------------------------------------------------
# Explanation
# --------------------------------------------------------------------------

def make_explanation(
    decision: str,
    result: EvalResult,
    facts: Dict[str, Any],
) -> str:
    rule_id = None
    for r in result.matched:
        if r.decision == decision:
            rule_id = r.id
            break
    if rule_id is None and result.matched:
        rule_id = result.matched[0].id

    reason = result.reasons[0] if result.reasons else "NONE"

    head = decision
    if rule_id:
        head = "%s by %s (%s)" % (decision, rule_id, reason)

    if facts:
        parts = []
        for k, v in facts.items():
            if v is None:
                parts.append("%s=null" % k)
            elif v is True:
                parts.append("%s=true" % k)
            elif v is False:
                parts.append("%s=false" % k)
            else:
                parts.append("%s=%s" % (k, v))
        return "%s; facts: %s." % (head, ", ".join(parts))
    return "%s; facts: none." % head
