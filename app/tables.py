"""Keyword tables and the feature spec table.

The single source of truth for what a fact means is ``keywords.json``; this module
turns it into dataclasses the engine can use.

Nothing here does I/O beyond reading the JSON file at import time.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Tuple

_HERE = os.path.dirname(os.path.abspath(__file__))
_KEYWORDS_PATH = os.path.join(_HERE, "keywords.json")

try:
    with open(_KEYWORDS_PATH, "r", encoding="utf-8") as fh:
        KEYWORDS: Dict[str, Any] = json.load(fh)
except Exception as exc:  # pragma: no cover - packaging safety net
    # A missing keyword table would silently empty the feature table, the
    # event types and the money pipeline.  Fail loudly at import instead.
    raise RuntimeError(
        "cannot read the keyword table %r: %s" % (_KEYWORDS_PATH, exc)
    ) from exc


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def is_int(x: Any) -> bool:
    """True only for a real integer. ``bool`` is a subclass of ``int`` in Python
    and JSON ``5.0`` parses to ``float`` -- neither is an integer here."""
    return type(x) is int


def is_bool(x: Any) -> bool:
    return type(x) is bool


def is_str(x: Any) -> bool:
    return type(x) is str


# --------------------------------------------------------------------------
# Feature specs
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class FeatureSpec:
    name: str
    types: FrozenSet[str]
    key: str                       # 'ACC' | 'CUST' | 'CARD' | 'DEV' | 'CPA'
    window: Optional[int]          # minutes; None = no window
    inc: bool                      # does the current event count?
    agg: str                       # count | distinct | sum | max | latest | mins_since
    distinct_of: Optional[str] = None
    latest_of: Optional[str] = None
    filter: Optional[str] = None   # filter key, resolved via FILTERS below
    filter_fn: Optional[Callable[[dict], bool]] = None

    @property
    def filter_key(self) -> Optional[str]:
        return self.filter


def _amount_ge(n: int) -> Callable[[dict], bool]:
    def _f(ev: dict) -> bool:
        a = ev.get("amount")
        return is_int(a) and a >= n
    return _f


def _amount_le(n: int) -> Callable[[dict], bool]:
    def _f(ev: dict) -> bool:
        a = ev.get("amount")
        return is_int(a) and a <= n
    return _f


def _success_is(v: bool) -> Callable[[dict], bool]:
    def _f(ev: dict) -> bool:
        s = ev.get("success")
        return is_bool(s) and s is v
    return _f


def _first_seen_missing_or_null(ev: dict) -> bool:
    cp = ev.get("counterparty")
    if not isinstance(cp, dict) or "first_seen" not in cp:
        return True
    return cp.get("first_seen") is None


FILTERS: Dict[str, Callable[[dict], bool]] = {
    "amount_ge_10000": _amount_ge(10000),
    "amount_le_100": _amount_le(100),
    "success_is_false": _success_is(False),
    "success_is_true": _success_is(True),
    "first_seen_missing_or_null": _first_seen_missing_or_null,
}


def _build_features() -> Dict[str, FeatureSpec]:
    out: Dict[str, FeatureSpec] = {}
    for row in KEYWORDS.get("features", []):
        spec = FeatureSpec(
            name=row["name"],
            types=frozenset(row["types"]),
            key=row["key"],
            window=row.get("window"),
            inc=bool(row.get("inc", False)),
            agg=row["agg"],
            distinct_of=row.get("distinct_of"),
            latest_of=row.get("latest_of"),
            filter=row.get("filter"),
            filter_fn=FILTERS.get(row.get("filter") or ""),
        )
        out[spec.name] = spec
    return out


FEATURES: Dict[str, FeatureSpec] = _build_features()

BUILTINS: FrozenSet[str] = frozenset(KEYWORDS.get("builtins", []))
EVENT_FIELD_NAMES: FrozenSet[str] = frozenset(KEYWORDS.get("event_fields", []))
EVENT_TYPES: FrozenSet[str] = frozenset(KEYWORDS.get("event_types", []))
MONEY_IN: FrozenSet[str] = frozenset(KEYWORDS.get("money_in", []))
MONEY_OUT: FrozenSet[str] = frozenset(KEYWORDS.get("money_out", []))
NON_MONEY: FrozenSet[str] = frozenset(KEYWORDS.get("non_money", []))
OUT4: FrozenSet[str] = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})

DECISIONS: FrozenSet[str] = frozenset(KEYWORDS.get("decisions", []))
RULE_REASONS: FrozenSet[str] = frozenset(KEYWORDS.get("reasons", []))
SYSTEM_REASONS: FrozenSet[str] = frozenset(KEYWORDS.get("system_reasons", []))

ERROR_STATUS: Dict[str, int] = {
    "MALFORMED_JSON": 400,
    "MISSING_FIELD": 400,
    "INVALID_FIELD": 400,
    "UNKNOWN_TYPE": 400,
    "UNKNOWN_SESSION": 400,
    "UNKNOWN_ACCOUNT": 400,
    "PAYLOAD_MISMATCH": 409,
    "STALE_SEQ": 409,
    "COMPILATION_FAILED": 422,
}

# The key each feature groups on, and where that key lives in an event.
KEY_PATHS: Dict[str, str] = {
    "ACC": "account_id",
    "CUST": "customer.id",
    "CARD": "card_id",
    "DEV": "device_id",
    "CPA": "counterparty.account_id",
}

# Structural signature used by the rule parser to resolve a plain-English
# subject phrase to exactly one feature.
FEATURE_BY_SIGNATURE: Dict[Tuple, FeatureSpec] = {}


def _signature(spec: FeatureSpec) -> Tuple:
    return (
        frozenset(spec.types),
        spec.key,
        spec.window,
        spec.filter,
        spec.inc,
        spec.agg,
        spec.distinct_of,
        spec.latest_of,
    )


for _spec in FEATURES.values():
    FEATURE_BY_SIGNATURE.setdefault(_signature(_spec), _spec)

# A looser signature: ignores `inc` (used by the parser's relaxation ladder).
FEATURE_BY_SIGNATURE_NOINC: Dict[Tuple, List[FeatureSpec]] = {}
for _spec in FEATURES.values():
    _sig = (
        frozenset(_spec.types),
        _spec.key,
        _spec.window,
        _spec.filter,
        _spec.agg,
        _spec.distinct_of,
        _spec.latest_of,
    )
    FEATURE_BY_SIGNATURE_NOINC.setdefault(_sig, []).append(_spec)


def known_fact(name: str) -> bool:
    """True when the name is a keyword of the table."""
    return (
        name in FEATURES
        or name in BUILTINS
        or name.startswith("event.")
    )
