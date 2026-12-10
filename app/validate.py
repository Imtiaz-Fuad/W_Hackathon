"""Event validation.

Pure functions: no I/O, no state.  ``validate_event`` returns either ``None``
(the event is good) or an error code string.

Check order (Problem Statement §8.4):

1. JSON parses            -> MALFORMED_JSON
2. is an object           -> MALFORMED_JSON
3. ``type`` present       -> MISSING_FIELD
   ``type`` is known      -> UNKNOWN_TYPE
4. envelope fields        -> MISSING_FIELD / INVALID_FIELD
5. per-type required      -> MISSING_FIELD / INVALID_FIELD
6. session exists         -> UNKNOWN_SESSION   (skipped for SESSION_START)
7. accounts exist         -> UNKNOWN_ACCOUNT
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Set, Tuple

from .features import parse_date, parse_ts
from .tables import (
    EVENT_TYPES,
    MONEY_IN,
    MONEY_OUT,
    is_bool,
    is_int,
    is_str,
)

# --------------------------------------------------------------------------
# Enumerations
# --------------------------------------------------------------------------

RAILS = ("NPSB", "BEFTN", "RTGS", "INTERNAL")
ENTRY_MODES = ("ONLINE", "POS")
VERDICTS = ("FRAUD", "LEGIT")
SEGMENTS = ("STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL")
AGE_BANDS = ("18-25", "26-35", "36-45", "46-59", "60+")

# --------------------------------------------------------------------------
# Required fields per type
# --------------------------------------------------------------------------

REQUIRED_FIELDS: Dict[str, Tuple[str, ...]] = {
    "SESSION_START": (),
    "RULES_UPDATE": ("rules",),
    "SESSION_END": (),
    "ANALYST_VERDICT": ("ref_seq", "verdict"),
    "BENEFICIARY_ADD": ("customer", "beneficiary"),
    "BILL_PAY": ("customer", "account_id", "amount", "biller_category"),
    "CARD_TXN": ("customer", "account_id", "amount", "card_id", "merchant", "entry_mode"),
    "DEVICE_CHANGE": ("customer", "old_device_id", "new_device_id"),
    "LOGIN": ("customer", "device_id", "geo", "success"),
    "MFS_CASHOUT": ("customer", "account_id", "amount", "agent_id", "geo"),
    "PASSWORD_RESET": ("customer", "device_id", "method"),
    "REMITTANCE_IN": ("customer", "account_id", "amount", "source_country"),
    "SALARY_CREDIT": ("customer", "account_id", "amount", "source"),
    "SIM_SWAP": ("customer",),
    "TRANSFER": (
        "customer", "account_id", "amount", "rail", "device_id", "geo", "counterparty",
    ),
}

# Envelope fields every event carries.
ENVELOPE_FIELDS = ("session_id", "seq", "type", "ts", "received_at")


class _Invalid(Exception):
    """Raised internally to abort validation with a code."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _fail(code: str):
    raise _Invalid(code)


# --------------------------------------------------------------------------
# Small field checkers
# --------------------------------------------------------------------------

def _require(obj: dict, key: str) -> Any:
    """A required field: present and not null."""
    if key not in obj or obj[key] is None:
        _fail("MISSING_FIELD")
    return obj[key]


def _check_str(obj: dict, key: str) -> str:
    v = _require(obj, key)
    if not is_str(v):
        _fail("INVALID_FIELD")
    return v


def _check_int(obj: dict, key: str, minimum: Optional[int] = None) -> int:
    v = _require(obj, key)
    if not is_int(v):
        _fail("INVALID_FIELD")
    if minimum is not None and v < minimum:
        _fail("INVALID_FIELD")
    return v


def _check_enum(obj: dict, key: str, allowed) -> str:
    v = _require(obj, key)
    if not is_str(v) or v not in allowed:
        _fail("INVALID_FIELD")
    return v


def _check_timestamp(obj: dict, key: str) -> str:
    v = _require(obj, key)
    if not is_str(v) or parse_ts(v) is None:
        _fail("INVALID_FIELD")
    return v


def _check_date_or_null(obj: dict, key: str) -> None:
    """A date string, or null.  The key must be present."""
    if key not in obj:
        _fail("MISSING_FIELD")
    v = obj[key]
    if v is None:
        return
    if not is_str(v) or parse_date(v) is None:
        _fail("INVALID_FIELD")


# --------------------------------------------------------------------------
# Block validators
# --------------------------------------------------------------------------

def _check_customer(cust: Any) -> None:
    if not isinstance(cust, dict):
        _fail("INVALID_FIELD")
    for key in ("id", "segment", "age_band", "account_age_days",
                "last_active_days", "avg_monthly_out", "home_geo"):
        if key not in cust or cust[key] is None:
            _fail("MISSING_FIELD")
    if not is_str(cust["id"]):
        _fail("INVALID_FIELD")
    if not is_str(cust["segment"]) or cust["segment"] not in SEGMENTS:
        _fail("INVALID_FIELD")
    if not is_str(cust["age_band"]) or cust["age_band"] not in AGE_BANDS:
        _fail("INVALID_FIELD")
    for key in ("account_age_days", "last_active_days", "avg_monthly_out"):
        if not is_int(cust[key]) or cust[key] < 0:
            _fail("INVALID_FIELD")
    if not is_str(cust["home_geo"]):
        _fail("INVALID_FIELD")


def _check_merchant(m: Any) -> None:
    if not isinstance(m, dict):
        _fail("INVALID_FIELD")
    for key in ("id", "category", "country"):
        if key not in m or m[key] is None:
            _fail("MISSING_FIELD")
        if not is_str(m[key]):
            _fail("INVALID_FIELD")


def _check_beneficiary(b: Any) -> None:
    if not isinstance(b, dict):
        _fail("INVALID_FIELD")
    for key in ("account_id", "bank", "name"):
        if key not in b or b[key] is None:
            _fail("MISSING_FIELD")
        if not is_str(b[key]):
            _fail("INVALID_FIELD")


def _check_counterparty(cp: Any) -> None:
    if not isinstance(cp, dict):
        _fail("INVALID_FIELD")
    for key in ("account_id", "bank", "name"):
        if key not in cp or cp[key] is None:
            _fail("MISSING_FIELD")
        if not is_str(cp[key]):
            _fail("INVALID_FIELD")
    # ``first_seen`` must have the key but may be null.
    _check_date_or_null(cp, "first_seen")


def _check_config(cfg: Any) -> None:
    if not isinstance(cfg, dict):
        _fail("INVALID_FIELD")
    for key in ("night_start", "night_end"):
        if key not in cfg or cfg[key] is None:
            _fail("MISSING_FIELD")
        if not is_str(cfg[key]) or parse_ts(cfg[key]) is None:
            _fail("INVALID_FIELD")
    for key in ("hold_capacity_per_hour", "gap_timeout_ms"):
        if key not in cfg or cfg[key] is None:
            _fail("MISSING_FIELD")
        if not is_int(cfg[key]) or cfg[key] < 0:
            _fail("INVALID_FIELD")
    accounts = cfg.get("accounts")
    if accounts is None:
        _fail("MISSING_FIELD")
    if not isinstance(accounts, list):
        _fail("INVALID_FIELD")
    for acc in accounts:
        if not isinstance(acc, dict):
            _fail("INVALID_FIELD")
        for key in ("account_id", "customer_id"):
            if key not in acc or acc[key] is None:
                _fail("MISSING_FIELD")
            if not is_str(acc[key]):
                _fail("INVALID_FIELD")
        if "balance" not in acc or acc["balance"] is None:
            _fail("MISSING_FIELD")
        if not is_int(acc["balance"]):
            _fail("INVALID_FIELD")
    if "rules" not in cfg or cfg["rules"] is None:
        _fail("MISSING_FIELD")
    if not isinstance(cfg["rules"], dict):
        _fail("INVALID_FIELD")


# --------------------------------------------------------------------------
# Per-type validation
# --------------------------------------------------------------------------

def _validate_type_specific(event: dict, etype: str) -> None:
    if etype == "SESSION_START":
        _check_config(_require(event, "config"))
        return

    if etype == "RULES_UPDATE":
        rules = _require(event, "rules")
        if not isinstance(rules, dict):
            _fail("INVALID_FIELD")
        return

    if etype == "SESSION_END":
        return

    if etype == "ANALYST_VERDICT":
        _check_int(event, "ref_seq", minimum=1)
        _check_enum(event, "verdict", VERDICTS)
        return

    if etype == "BENEFICIARY_ADD":
        _check_customer(_require(event, "customer"))
        _check_beneficiary(_require(event, "beneficiary"))
        return

    if etype == "BILL_PAY":
        _check_customer(_require(event, "customer"))
        _check_str(event, "account_id")
        _check_amount(event)
        _check_str(event, "biller_category")
        return

    if etype == "CARD_TXN":
        _check_customer(_require(event, "customer"))
        _check_str(event, "account_id")
        _check_amount(event)
        _check_str(event, "card_id")
        _check_merchant(_require(event, "merchant"))
        _check_enum(event, "entry_mode", ENTRY_MODES)
        return

    if etype == "DEVICE_CHANGE":
        _check_customer(_require(event, "customer"))
        _check_str(event, "old_device_id")
        _check_str(event, "new_device_id")
        return

    if etype == "LOGIN":
        _check_customer(_require(event, "customer"))
        _check_str(event, "device_id")
        _check_str(event, "geo")
        success = _require(event, "success")
        if not is_bool(success):
            _fail("INVALID_FIELD")
        return

    if etype == "MFS_CASHOUT":
        _check_customer(_require(event, "customer"))
        _check_str(event, "account_id")
        _check_amount(event)
        _check_str(event, "agent_id")
        _check_str(event, "geo")
        # ``memo`` is optional.
        return

    if etype == "PASSWORD_RESET":
        _check_customer(_require(event, "customer"))
        _check_str(event, "device_id")
        _check_str(event, "method")
        return

    if etype == "REMITTANCE_IN":
        _check_customer(_require(event, "customer"))
        _check_str(event, "account_id")
        _check_amount(event)
        _check_str(event, "source_country")
        return

    if etype == "SALARY_CREDIT":
        _check_customer(_require(event, "customer"))
        _check_str(event, "account_id")
        _check_amount(event)
        _check_str(event, "source")
        return

    if etype == "SIM_SWAP":
        _check_customer(_require(event, "customer"))
        return

    if etype == "TRANSFER":
        _check_customer(_require(event, "customer"))
        _check_str(event, "account_id")
        _check_amount(event)
        _check_enum(event, "rail", RAILS)
        _check_str(event, "device_id")
        _check_str(event, "geo")
        _check_counterparty(_require(event, "counterparty"))
        # ``memo`` is optional.
        return


def _check_amount(event: dict) -> int:
    amount = _require(event, "amount")
    if not is_int(amount) or amount <= 0:
        _fail("INVALID_FIELD")
    return amount


# --------------------------------------------------------------------------
# The entry point
# --------------------------------------------------------------------------

def validate_event(
    event: Any,
    session_exists: bool,
    known_accounts: Optional[Set[str]] = None,
) -> Optional[str]:
    """Validate one event.

    Returns ``None`` when the event is acceptable, otherwise the error code.
    ``session_exists`` and ``known_accounts`` are only consulted for the
    checks that come after the per-type validation.
    """
    try:
        return _validate_event(event, session_exists, known_accounts or set())
    except _Invalid as exc:
        return exc.code


def _validate_event(
    event: Any,
    session_exists: bool,
    known_accounts: Set[str],
) -> Optional[str]:
    # 1 + 2: JSON parsed and is an object.
    if not isinstance(event, dict):
        _fail("MALFORMED_JSON")

    # 3: type present and known.
    if "type" not in event or event["type"] is None:
        _fail("MISSING_FIELD")
    etype = event["type"]
    if not is_str(etype) or etype not in EVENT_TYPES:
        _fail("UNKNOWN_TYPE")

    # 4: envelope fields.
    for key in ENVELOPE_FIELDS:
        if key not in event or event[key] is None:
            _fail("MISSING_FIELD")
    session_id = event["session_id"]
    if not is_str(session_id) or not session_id:
        _fail("INVALID_FIELD")
    _check_int(event, "seq", minimum=1)
    _check_timestamp(event, "ts")
    _check_timestamp(event, "received_at")

    # 5: per-type required fields.
    _validate_type_specific(event, etype)

    # 6: the session must exist (SESSION_START creates it).
    if etype != "SESSION_START" and not session_exists:
        _fail("UNKNOWN_SESSION")

    # 7: the accounts must exist.
    if etype in MONEY_IN or etype in MONEY_OUT:
        account_id = event["account_id"]
        if account_id not in known_accounts:
            _fail("UNKNOWN_ACCOUNT")
    if etype == "TRANSFER" and event["rail"] == "INTERNAL":
        cp_account = event["counterparty"]["account_id"]
        if cp_account not in known_accounts:
            _fail("UNKNOWN_ACCOUNT")

    return None
