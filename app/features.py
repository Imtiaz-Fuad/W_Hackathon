"""Built-in facts and table-driven features.

Everything here is pure: it reads the current event plus the night's history and
returns values.  No I/O, no mutation of the ledger.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from .tables import (
    BUILTINS,
    FEATURES,
    KEY_PATHS,
    MONEY_OUT,
    FeatureSpec,
    is_int,
)

# --------------------------------------------------------------------------
# The missing sentinel
# --------------------------------------------------------------------------

class _Missing:
    __slots__ = ()

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "MISSING"

    def __bool__(self) -> bool:
        return False


MISSING = _Missing()


# --------------------------------------------------------------------------
# Time
# --------------------------------------------------------------------------

TS_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})\+06:00$")

DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")

DHAKA = timezone(timedelta(hours=6))


def parse_ts(value: Any) -> Optional[datetime]:
    """Strictly parse ``YYYY-MM-DDTHH:MM:SS+06:00``.

    Returns None when the value is not a timestamp of exactly that form.
    """
    if not isinstance(value, str):
        return None
    m = TS_RE.match(value)
    if not m:
        return None
    y, mo, d, h, mi, s = (int(x) for x in m.groups())
    try:
        return datetime(y, mo, d, h, mi, s, tzinfo=DHAKA)
    except ValueError:
        return None


def parse_date(value: Any) -> Optional[date]:
    if not isinstance(value, str):
        return None
    m = DATE_RE.match(value)
    if not m:
        return None
    y, mo, d = (int(x) for x in m.groups())
    try:
        return date(y, mo, d)
    except ValueError:
        return None


# --------------------------------------------------------------------------
# Path reads
# --------------------------------------------------------------------------

def get_path(obj: Any, path: str) -> Any:
    """Read a dotted path.  Missing (absent or null) is returned as MISSING."""
    cur = obj
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return MISSING
        cur = cur[part]
    return MISSING if cur is None else cur


def typed(value: Any) -> Any:
    """Tag a value with its type so that 1 and "1" never compare equal."""
    t = type(value)
    if t is bool:
        return ("b", value)
    if t is int:
        return ("i", value)
    if t is float:
        return ("f", value)
    if t is str:
        return ("s", value)
    if value is None:
        return ("n", None)
    return ("o", repr(value))


def key_value(spec: FeatureSpec, event: dict) -> Any:
    """The value of the feature's key in this event (MISSING when absent)."""
    return get_path(event, KEY_PATHS[spec.key])


# --------------------------------------------------------------------------
# Feature context
# --------------------------------------------------------------------------

class FeatureCtx:
    """Everything a feature may read while one event is being processed."""

    def __init__(self, current: dict, history: List[dict], ledger: Any, now: datetime):
        self.current = current
        self.history = history
        self.ledger = ledger
        self.now = now
        self._cache: Dict[str, Any] = {}

    # -- reads ----------------------------------------------------------
    def read_fact(self, name: str) -> Any:
        cached = self._cache.get(name, _NOT_CACHED)
        if cached is not _NOT_CACHED:
            return cached
        if name.startswith("event."):
            value = get_path(self.current, name[len("event."):])
        elif name in FEATURES:
            value = compute_feature(FEATURES[name], self)
        elif name in BUILTINS:
            value = compute_builtin(name, self)
        else:
            value = MISSING
        self._cache[name] = value
        return value

    def available_balance(self, account_id: Any) -> Any:
        accounts = getattr(self.ledger, "accounts", None) or {}
        acc = accounts.get(account_id)
        if acc is None:
            return MISSING
        return acc.balance


class _NotCached:
    __slots__ = ()


_NOT_CACHED = _NotCached()


# --------------------------------------------------------------------------
# The one generic feature function
# --------------------------------------------------------------------------

def _in_window(spec: FeatureSpec, ctx: FeatureCtx, ev: dict) -> bool:
    if spec.window is None:
        return True
    ts = parse_ts(ev.get("ts"))
    if ts is None:
        return False
    delta = (ctx.now - ts).total_seconds()
    return 0 <= delta <= spec.window * 60


def _sort_key(ev: dict):
    ts = parse_ts(ev.get("ts"))
    return (ts is not None, ts, ev.get("seq") or 0)


def compute_feature(spec: FeatureSpec, ctx: FeatureCtx) -> Any:
    """Compute one feature for the current event."""
    cur_key = key_value(spec, ctx.current)
    if cur_key is MISSING:
        return MISSING

    candidates: List[dict] = []
    for ev in ctx.history:
        if ev.get("type") not in spec.types:
            continue
        if not _in_window(spec, ctx, ev):
            continue
        k = key_value(spec, ev)
        if k is MISSING:
            continue
        if typed(k) != typed(cur_key):
            continue
        if spec.filter_fn is not None and not spec.filter_fn(ev):
            continue
        candidates.append(ev)

    if spec.inc:
        c = ctx.current
        if (
            c.get("type") in spec.types
            and key_value(spec, c) is not MISSING
            and (spec.filter_fn is None or spec.filter_fn(c))
        ):
            candidates.append(c)

    agg = spec.agg

    if agg == "count":
        return len(candidates)

    if agg == "distinct":
        values = set()
        for ev in candidates:
            v = get_path(ev, spec.distinct_of or "")
            if v is MISSING:
                continue
            values.add(typed(v))
        return len(values)

    if agg == "sum":
        total = 0
        for ev in candidates:
            a = ev.get("amount")
            if is_int(a):
                total += a
        return total

    if agg == "max":
        best = None
        for ev in candidates:
            a = ev.get("amount")
            if is_int(a) and (best is None or a > best):
                best = a
        return MISSING if best is None else best

    if agg == "latest":
        earlier = [ev for ev in candidates if ev is not ctx.current]
        if not earlier:
            return MISSING
        last = max(earlier, key=_sort_key)
        v = get_path(last, spec.latest_of or "")
        return MISSING if v is MISSING else v

    if agg == "mins_since":
        earlier = [ev for ev in candidates if ev is not ctx.current]
        if not earlier:
            return MISSING
        last = max(earlier, key=_sort_key)
        ts = parse_ts(last.get("ts"))
        if ts is None:
            return MISSING
        return int((ctx.now - ts).total_seconds() // 60)

    raise AssertionError("unknown aggregate %r" % (agg,))


# --------------------------------------------------------------------------
# Built-in facts
# --------------------------------------------------------------------------

def compute_builtin(name: str, ctx: FeatureCtx) -> Any:
    ev = ctx.current
    etype = ev.get("type")

    if name == "account.balance":
        if etype not in MONEY_OUT:
            return MISSING
        acc_id = ev.get("account_id")
        if not isinstance(acc_id, str):
            return MISSING
        return ctx.available_balance(acc_id)

    if name == "txn.hour":
        if etype not in MONEY_OUT:
            return MISSING
        ts = parse_ts(ev.get("ts"))
        if ts is None:
            return MISSING
        return ts.hour

    if name == "txn.geo_is_home":
        if etype not in MONEY_OUT:
            return MISSING
        geo = ev.get("geo")
        if geo is None:
            return MISSING
        cust = ev.get("customer")
        home = cust.get("home_geo") if isinstance(cust, dict) else None
        if home is None:
            return MISSING
        return geo == home

    if name == "txn.amount_pct_of_monthly_avg":
        if etype not in MONEY_OUT:
            return MISSING
        cust = ev.get("customer")
        avg = cust.get("avg_monthly_out") if isinstance(cust, dict) else None
        amt = ev.get("amount")
        if not is_int(avg) or not is_int(amt):
            return MISSING
        return (amt * 100) // max(1, avg)

    if name == "counterparty.is_new":
        if etype != "TRANSFER":
            return MISSING
        cp = ev.get("counterparty")
        if not isinstance(cp, dict):
            return MISSING
        return cp.get("first_seen") is None

    if name == "counterparty.first_seen_days":
        if etype != "TRANSFER":
            return MISSING
        cp = ev.get("counterparty")
        if not isinstance(cp, dict):
            return MISSING
        fs = cp.get("first_seen")
        if fs is None:
            return MISSING
        fd = parse_date(fs)
        ts = parse_ts(ev.get("ts"))
        if fd is None or ts is None:
            return MISSING
        return (ts.date() - fd).days

    if name == "counterparty.confirmed_fraud":
        if etype != "TRANSFER":
            return MISSING
        cp = ev.get("counterparty")
        if not isinstance(cp, dict):
            return MISSING
        payee = cp.get("account_id")
        fraud = getattr(ctx.ledger, "fraud_payees", None)
        if fraud is None:
            return False
        return payee in fraud

    if name == "counterparty.mins_since_beneficiary_add":
        if etype != "TRANSFER":
            return MISSING
        cp = ev.get("counterparty")
        if not isinstance(cp, dict):
            return MISSING
        payee = cp.get("account_id")
        cust = ev.get("customer")
        cust_id = cust.get("id") if isinstance(cust, dict) else None
        now = parse_ts(ev.get("ts"))
        if now is None:
            return MISSING
        best = None
        for h in ctx.history:
            if h.get("type") != "BENEFICIARY_ADD":
                continue
            hc = h.get("customer")
            if not isinstance(hc, dict) or hc.get("id") != cust_id:
                continue
            ben = h.get("beneficiary")
            if not isinstance(ben, dict) or ben.get("account_id") != payee:
                continue
            t = parse_ts(h.get("ts"))
            if t is None:
                continue
            if best is None or t > best:
                best = t
        if best is None:
            return MISSING
        return int((now - best).total_seconds() // 60)

    return MISSING
