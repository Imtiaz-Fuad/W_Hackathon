"""The validation layer.

One test per bullet of the plan's Section 8.6: the check order, the
per-type required fields and the error codes.
"""

from __future__ import annotations

import copy
from typing import Any, Dict, Optional

import pytest

from app.validate import validate_event


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

ACCOUNTS = [
    {"account_id": "ACC1", "customer_id": "C1", "balance": 100000},
    {"account_id": "ACC2", "customer_id": "C2", "balance": 0},
]

CUSTOMER = {
    "id": "C1",
    "segment": "GENERAL",
    "age_band": "26-35",
    "account_age_days": 100,
    "last_active_days": 1,
    "avg_monthly_out": 50000,
    "home_geo": "DHAKA",
}

COUNTERPARTY = {
    "account_id": "ACC2",
    "bank": "B",
    "name": "P",
    "first_seen": None,
}

KNOWN = {"ACC1", "ACC2"}


def base(**over) -> dict:
    event = {
        "session_id": "S1",
        "seq": 2,
        "type": "TRANSFER",
        "ts": "2026-03-10T12:00:00+06:00",
        "received_at": "2026-03-10T12:00:00+06:00",
        "customer": dict(CUSTOMER),
        "account_id": "ACC1",
        "amount": 1000,
        "rail": "NPSB",
        "device_id": "D1",
        "geo": "DHAKA",
        "counterparty": dict(COUNTERPARTY),
    }
    event.update(over)
    return event


def check(event: dict, session_exists: bool = True,
          known: Optional[set] = None) -> Optional[str]:
    return validate_event(event, session_exists=session_exists,
                          known_accounts=KNOWN if known is None else known)


def start_event(**over) -> dict:
    event = {
        "session_id": "S1",
        "seq": 1,
        "type": "SESSION_START",
        "ts": "2026-03-10T12:00:00+06:00",
        "received_at": "2026-03-10T12:00:00+06:00",
        "config": {
            "night_start": "2026-03-10T00:00:00+06:00",
            "night_end": "2026-03-11T00:00:00+06:00",
            "hold_capacity_per_hour": 10,
            "gap_timeout_ms": 1500,
            "accounts": copy.deepcopy(ACCOUNTS),
            "rules": {"version": "R-1",
                      "default": {"decision": "APPROVE", "reason": "NONE"},
                      "rules": []},
        },
    }
    event.update(over)
    return event


# --------------------------------------------------------------------------
# 1. The check order.
# --------------------------------------------------------------------------

def test_a_non_object_is_malformed_json():
    assert validate_event([1, 2, 3], session_exists=True) == "MALFORMED_JSON"
    assert validate_event("hello", session_exists=True) == "MALFORMED_JSON"
    assert validate_event(None, session_exists=True) == "MALFORMED_JSON"
    assert validate_event(42, session_exists=True) == "MALFORMED_JSON"


def test_a_missing_type_is_a_missing_field():
    event = base()
    del event["type"]
    assert check(event) == "MISSING_FIELD"

    event = base(type=None)
    assert check(event) == "MISSING_FIELD"


def test_an_unknown_type_is_reported_before_the_envelope():
    # The envelope is broken too, but the type comes first.
    event = base(type="NOT_A_TYPE")
    del event["ts"]
    assert check(event) == "UNKNOWN_TYPE"


def test_the_envelope_is_checked_before_the_per_type_fields():
    event = base()
    del event["session_id"]
    del event["amount"]
    assert check(event) == "MISSING_FIELD"


def test_the_per_type_fields_are_checked_before_the_session():
    # The session does not exist and the amount is wrong: the per-type
    # check comes first.
    event = base(amount=-5)
    assert check(event, session_exists=False) == "INVALID_FIELD"


def test_the_session_is_checked_before_the_accounts():
    event = base(account_id="NOPE")
    assert check(event, session_exists=False) == "UNKNOWN_SESSION"


# --------------------------------------------------------------------------
# 2. The envelope fields.
# --------------------------------------------------------------------------

@pytest.mark.parametrize("field", ["session_id", "seq", "type", "ts", "received_at"])
def test_a_missing_envelope_field_is_a_missing_field(field):
    event = base()
    del event[field]
    assert check(event) == "MISSING_FIELD"


@pytest.mark.parametrize("field", ["session_id", "seq", "type", "ts", "received_at"])
def test_a_null_envelope_field_is_a_missing_field(field):
    event = base(**{field: None})
    assert check(event) == "MISSING_FIELD"


def test_a_non_integer_seq_is_invalid():
    assert check(base(seq="2")) == "INVALID_FIELD"
    assert check(base(seq=2.0)) == "INVALID_FIELD"
    assert check(base(seq=True)) == "INVALID_FIELD"
    assert check(base(seq=0)) == "INVALID_FIELD"
    assert check(base(seq=-1)) == "INVALID_FIELD"


def test_an_empty_session_id_is_invalid():
    assert check(base(session_id="")) == "INVALID_FIELD"


@pytest.mark.parametrize("ts", [
    "2026-03-10T12:00:00+06:00",   # good
])
def test_a_good_timestamp_passes(ts):
    assert check(base(ts=ts)) is None


@pytest.mark.parametrize("ts", [
    "2026-03-10 12:00:00+06:00",     # a space, not "T"
    "2026-03-10T12:00:00",           # no offset
    "2026-03-10T12:00:00+05:00",     # the wrong offset
    "2026-03-10T12:00:00+0600",      # no colon in the offset
    "2026-13-10T12:00:00+06:00",     # month 13
    "2026-02-30T12:00:00+06:00",     # a day that does not exist
    "2026-03-10T25:00:00+06:00",     # hour 25
    "not a timestamp",
    "",
    12345,
    None,
])
def test_a_bad_timestamp_is_invalid(ts):
    event = base(ts=ts)
    if ts is None:
        assert check(event) == "MISSING_FIELD"
    else:
        assert check(event) == "INVALID_FIELD"


# --------------------------------------------------------------------------
# 3. The amount.
# --------------------------------------------------------------------------

@pytest.mark.parametrize("amount", [0, -1, -1000])
def test_a_non_positive_amount_is_invalid(amount):
    assert check(base(amount=amount)) == "INVALID_FIELD"


@pytest.mark.parametrize("amount", [1.0, 1000.5, "1000", True, None])
def test_a_non_integer_amount_is_invalid(amount):
    event = base(amount=amount)
    if amount is None:
        assert check(event) == "MISSING_FIELD"
    else:
        assert check(event) == "INVALID_FIELD"


def test_a_huge_amount_is_fine():
    assert check(base(amount=2 ** 53)) is None


# --------------------------------------------------------------------------
# 4. The enumerations.
# --------------------------------------------------------------------------

def test_an_unknown_rail_is_invalid():
    assert check(base(rail="NPS")) == "INVALID_FIELD"
    assert check(base(rail="npsb")) == "INVALID_FIELD"
    assert check(base(rail="")) == "INVALID_FIELD"
    assert check(base(rail=5)) == "INVALID_FIELD"


@pytest.mark.parametrize("rail", ["NPSB", "BEFTN", "RTGS", "INTERNAL"])
def test_the_known_rails_pass(rail):
    assert check(base(rail=rail)) is None


def test_an_unknown_entry_mode_is_invalid():
    event = base(type="CARD_TXN")
    event.update({"card_id": "CARD1", "entry_mode": "MANUAL",
                  "merchant": {"id": "M", "category": "X", "country": "BD"}})
    assert check(event) == "INVALID_FIELD"


def test_an_unknown_verdict_is_invalid():
    event = base(type="ANALYST_VERDICT")
    del event["customer"]
    del event["account_id"]
    del event["amount"]
    del event["rail"]
    del event["device_id"]
    del event["geo"]
    del event["counterparty"]
    event["ref_seq"] = 2
    event["verdict"] = "MAYBE"
    assert check(event) == "INVALID_FIELD"


def test_an_unknown_segment_is_invalid():
    customer = dict(CUSTOMER, segment="ROCKET")
    assert check(base(customer=customer)) == "INVALID_FIELD"


def test_an_unknown_age_band_is_invalid():
    customer = dict(CUSTOMER, age_band="18-25 and 26-35")
    assert check(base(customer=customer)) == "INVALID_FIELD"


# --------------------------------------------------------------------------
# 5. The customer block.
# --------------------------------------------------------------------------

@pytest.mark.parametrize("field", [
    "id", "segment", "age_band", "account_age_days",
    "last_active_days", "avg_monthly_out", "home_geo",
])
def test_a_missing_customer_field_is_a_missing_field(field):
    customer = dict(CUSTOMER)
    del customer[field]
    assert check(base(customer=customer)) == "MISSING_FIELD"


def test_a_null_customer_field_is_a_missing_field():
    customer = dict(CUSTOMER, home_geo=None)
    assert check(base(customer=customer)) == "MISSING_FIELD"


def test_a_non_object_customer_is_invalid():
    assert check(base(customer="C1")) == "INVALID_FIELD"
    assert check(base(customer=[1])) == "INVALID_FIELD"


def test_a_negative_customer_number_is_invalid():
    assert check(base(customer=dict(CUSTOMER, account_age_days=-1))) == "INVALID_FIELD"
    assert check(base(customer=dict(CUSTOMER, avg_monthly_out=-1))) == "INVALID_FIELD"


def test_a_zero_avg_monthly_out_is_allowed():
    assert check(base(customer=dict(CUSTOMER, avg_monthly_out=0))) is None


# --------------------------------------------------------------------------
# 6. The counterparty and the other nested blocks.
# --------------------------------------------------------------------------

def test_a_missing_counterparty_field_is_a_missing_field():
    for field in ("account_id", "bank", "name"):
        cp = dict(COUNTERPARTY)
        del cp[field]
        assert check(base(counterparty=cp)) == "MISSING_FIELD"


def test_a_null_first_seen_is_allowed():
    cp = dict(COUNTERPARTY, first_seen=None)
    assert check(base(counterparty=cp)) is None


def test_a_missing_first_seen_key_is_a_missing_field():
    cp = dict(COUNTERPARTY)
    del cp["first_seen"]
    assert check(base(counterparty=cp)) == "MISSING_FIELD"


def test_a_malformed_first_seen_is_invalid():
    # A date is YYYY-MM-DD.
    cp = dict(COUNTERPARTY, first_seen="2026-03-10")
    assert check(base(counterparty=cp)) is None

    for bad in ("2026-3-10", "10-03-2026", "2026-13-01", "2026-02-30",
                "2026-03-10T00:00:00+06:00", "yesterday", "2026-03-10 "):
        cp = dict(COUNTERPARTY, first_seen=bad)
        assert check(base(counterparty=cp)) == "INVALID_FIELD", bad


def test_a_missing_merchant_field_is_a_missing_field():
    event = base(type="CARD_TXN")
    event.update({"card_id": "CARD1", "entry_mode": "POS",
                  "merchant": {"id": "M", "category": "X"}})
    assert check(event) == "MISSING_FIELD"


def test_a_missing_beneficiary_field_is_a_missing_field():
    event = base(type="BENEFICIARY_ADD")
    for field in ("customer", "account_id", "amount", "rail", "device_id",
                  "geo", "counterparty"):
        event.pop(field, None)
    event["beneficiary"] = {"account_id": "B-1", "bank": "X"}
    assert check(event) == "MISSING_FIELD"


# --------------------------------------------------------------------------
# 7. The per-type required fields.
# --------------------------------------------------------------------------

PER_TYPE = {
    "RULES_UPDATE": ["rules"],
    "ANALYST_VERDICT": ["ref_seq", "verdict"],
    "BENEFICIARY_ADD": ["customer", "beneficiary"],
    "BILL_PAY": ["customer", "account_id", "amount", "biller_category"],
    "CARD_TXN": ["customer", "account_id", "amount", "card_id", "merchant",
                 "entry_mode"],
    "DEVICE_CHANGE": ["customer", "old_device_id", "new_device_id"],
    "LOGIN": ["customer", "device_id", "geo", "success"],
    "MFS_CASHOUT": ["customer", "account_id", "amount", "agent_id", "geo"],
    "PASSWORD_RESET": ["customer", "device_id", "method"],
    "REMITTANCE_IN": ["customer", "account_id", "amount", "source_country"],
    "SALARY_CREDIT": ["customer", "account_id", "amount", "source"],
    "SIM_SWAP": ["customer"],
    "TRANSFER": ["customer", "account_id", "amount", "rail", "device_id", "geo",
                 "counterparty"],
}


def _full_event(etype: str) -> dict:
    """A complete, valid event of the given type."""
    event = {
        "session_id": "S1",
        "seq": 2,
        "type": etype,
        "ts": "2026-03-10T12:00:00+06:00",
        "received_at": "2026-03-10T12:00:00+06:00",
    }
    event.update({
        "customer": dict(CUSTOMER),
        "account_id": "ACC1",
        "amount": 1000,
        "rail": "NPSB",
        "device_id": "D1",
        "geo": "DHAKA",
        "counterparty": dict(COUNTERPARTY),
        "card_id": "CARD1",
        "merchant": {"id": "M", "category": "X", "country": "BD"},
        "entry_mode": "POS",
        "agent_id": "A1",
        "biller_category": "UTILITIES",
        "source": "ACME",
        "source_country": "BD",
        "old_device_id": "D0",
        "new_device_id": "D2",
        "method": "SMS",
        "beneficiary": {"account_id": "B-1", "bank": "X", "name": "N"},
        "rules": {"version": "R-1",
                  "default": {"decision": "APPROVE", "reason": "NONE"},
                  "rules": []},
        "ref_seq": 1,
        "verdict": "FRAUD",
        "success": True,
    })
    return event


@pytest.mark.parametrize("etype,fields", sorted(PER_TYPE.items()))
def test_every_required_field_is_required(etype, fields):
    event = _full_event(etype)
    assert check(event) is None, "the complete event must be valid"

    for field in fields:
        broken = copy.deepcopy(event)
        del broken[field]
        assert check(broken) == "MISSING_FIELD", (
            "%s without %s must be MISSING_FIELD" % (etype, field)
        )

        broken = copy.deepcopy(event)
        broken[field] = None
        assert check(broken) == "MISSING_FIELD", (
            "%s with a null %s must be MISSING_FIELD" % (etype, field)
        )


def test_session_end_needs_nothing_extra():
    event = {
        "session_id": "S1",
        "seq": 2,
        "type": "SESSION_END",
        "ts": "2026-03-10T12:00:00+06:00",
        "received_at": "2026-03-10T12:00:00+06:00",
    }
    assert check(event) is None


def test_the_optional_memo_may_be_absent_or_null():
    assert check(base()) is None
    assert check(base(memo=None)) is None
    assert check(base(memo="hello")) is None


# --------------------------------------------------------------------------
# 8. The session and the accounts.
# --------------------------------------------------------------------------

def test_a_non_start_event_in_an_unknown_session_is_rejected():
    assert check(base(), session_exists=False) == "UNKNOWN_SESSION"


def test_a_session_start_does_not_need_the_session():
    assert check(start_event(), session_exists=False) is None


def test_an_unknown_account_is_rejected():
    assert check(base(account_id="NOPE")) == "UNKNOWN_ACCOUNT"


def test_an_unknown_internal_counterparty_is_rejected():
    cp = dict(COUNTERPARTY, account_id="NOPE")
    assert check(base(rail="INTERNAL", counterparty=cp)) == "UNKNOWN_ACCOUNT"


def test_a_non_internal_counterparty_may_be_outside_the_accounts():
    cp = dict(COUNTERPARTY, account_id="OUTSIDE")
    assert check(base(rail="NPSB", counterparty=cp)) is None


def test_a_money_in_event_checks_its_account():
    event = {
        "session_id": "S1", "seq": 2, "type": "SALARY_CREDIT",
        "ts": "2026-03-10T12:00:00+06:00",
        "received_at": "2026-03-10T12:00:00+06:00",
        "customer": dict(CUSTOMER), "account_id": "ACC1",
        "amount": 1000, "source": "ACME",
    }
    assert check(event) is None
    event["account_id"] = "NOPE"
    assert check(event) == "UNKNOWN_ACCOUNT"


# --------------------------------------------------------------------------
# 9. The SESSION_START config.
# --------------------------------------------------------------------------

@pytest.mark.parametrize("field", [
    "night_start", "night_end", "hold_capacity_per_hour", "gap_timeout_ms",
    "accounts", "rules",
])
def test_a_missing_config_field_is_a_missing_field(field):
    event = start_event()
    del event["config"][field]
    assert check(event, session_exists=False) == "MISSING_FIELD"


def test_a_null_config_field_is_a_missing_field():
    event = start_event()
    event["config"]["gap_timeout_ms"] = None
    assert check(event, session_exists=False) == "MISSING_FIELD"


def test_a_bad_config_value_is_invalid():
    event = start_event()
    event["config"]["hold_capacity_per_hour"] = -1
    assert check(event, session_exists=False) == "INVALID_FIELD"

    event = start_event()
    event["config"]["hold_capacity_per_hour"] = 1.0
    assert check(event, session_exists=False) == "INVALID_FIELD"

    event = start_event()
    event["config"]["night_start"] = "not a timestamp"
    assert check(event, session_exists=False) == "INVALID_FIELD"

    event = start_event()
    event["config"]["accounts"] = "not a list"
    assert check(event, session_exists=False) == "INVALID_FIELD"

    event = start_event()
    event["config"]["rules"] = []
    assert check(event, session_exists=False) == "INVALID_FIELD"


def test_a_bad_account_entry_is_rejected():
    event = start_event()
    event["config"]["accounts"][0]["balance"] = "100"
    assert check(event, session_exists=False) == "INVALID_FIELD"

    event = start_event()
    del event["config"]["accounts"][0]["account_id"]
    assert check(event, session_exists=False) == "MISSING_FIELD"


def test_a_missing_config_is_a_missing_field():
    event = start_event()
    del event["config"]
    assert check(event, session_exists=False) == "MISSING_FIELD"


# --------------------------------------------------------------------------
# 10. The success flag must be a boolean.
# --------------------------------------------------------------------------

def test_a_non_boolean_success_is_invalid():
    for value in ("true", 1, 0, None):
        event = base(type="LOGIN")
        for field in ("account_id", "amount", "rail", "counterparty"):
            event.pop(field, None)
        event["success"] = value
        if value is None:
            assert check(event) == "MISSING_FIELD"
        else:
            assert check(event) == "INVALID_FIELD"


def test_a_boolean_success_passes():
    event = base(type="LOGIN")
    for field in ("account_id", "amount", "rail", "counterparty"):
        event.pop(field, None)
    event["success"] = True
    assert check(event) is None
    event["success"] = False
    assert check(event) is None


# --------------------------------------------------------------------------
# 11. The rules_update rules block.
# --------------------------------------------------------------------------

def test_the_rules_must_be_an_object():
    event = base(type="RULES_UPDATE")
    for field in ("customer", "account_id", "amount", "rail", "device_id",
                  "geo", "counterparty"):
        event.pop(field, None)
    event["rules"] = []
    assert check(event) == "INVALID_FIELD"

    event["rules"] = None
    assert check(event) == "MISSING_FIELD"
