"""Twisted cases, group 2: money.

One test per bullet of the plan's Section 8.4 (puku.md §7 group 2).  Every
test builds a tiny night as Python dicts and drives it through the real
engine.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import pytest

from app.engine import process_event
from app.session import SessionState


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

APPROVE_TXT = "approve it with no fraud reason and keep checking the rest"
HOLD_TXT = "hold it for the analysts as card testing and keep checking the rest"
DECLINE_TXT = "decline it as an account takeover and keep checking the rest"
FREEZE_TXT = ("decline it as an account takeover, freeze the account, and don't "
              "check any further rules")


def ruleset(rules: List[dict], default=None) -> dict:
    return {
        "version": "R-1",
        "default": default or {"decision": "APPROVE", "reason": "NONE"},
        "rules": rules,
    }


def rule(rid: str, text: str, priority: int = 10, enabled: bool = True) -> dict:
    return {"id": rid, "priority": priority, "enabled": enabled, "text": text}


def start_event(rules: Optional[dict] = None, seq: int = 1,
                accounts=None, hold_capacity: int = 10,
                gap_timeout_ms: int = 1500) -> dict:
    return {
        "session_id": "S1",
        "seq": seq,
        "type": "SESSION_START",
        "ts": "2026-03-10T12:00:00+06:00",
        "received_at": "2026-03-10T12:00:00+06:00",
        "config": {
            "night_start": "2026-03-10T00:00:00+06:00",
            "night_end": "2026-03-11T00:00:00+06:00",
            "hold_capacity_per_hour": hold_capacity,
            "gap_timeout_ms": gap_timeout_ms,
            "accounts": accounts if accounts is not None else ACCOUNTS,
            "rules": rules if rules is not None else ruleset([]),
        },
    }


def transfer(seq: int, amount: int = 1000, ts: str = "2026-03-10T12:00:00+06:00",
              account_id: str = "ACC1", customer=None, rail: str = "NPSB",
              counterparty=None, memo=None) -> dict:
    out = {
        "session_id": "S1",
        "seq": seq,
        "type": "TRANSFER",
        "ts": ts,
        "received_at": ts,
        "customer": customer if customer is not None else CUSTOMER,
        "account_id": account_id,
        "amount": amount,
        "rail": rail,
        "device_id": "D1",
        "geo": "DHAKA",
        "counterparty": counterparty if counterparty is not None else COUNTERPARTY,
    }
    if memo is not None:
        out["memo"] = memo
    return out


def salary(seq: int, amount: int = 5000, ts: str = "2026-03-10T12:00:00+06:00",
            account_id: str = "ACC1") -> dict:
    return {
        "session_id": "S1",
        "seq": seq,
        "type": "SALARY_CREDIT",
        "ts": ts,
        "received_at": ts,
        "customer": CUSTOMER,
        "account_id": account_id,
        "amount": amount,
        "source": "ACME",
    }


def verdict(seq: int, ref_seq: int, v: str = "FRAUD",
            ts: str = "2026-03-10T12:10:00+06:00") -> dict:
    return {
        "session_id": "S1",
        "seq": seq,
        "type": "ANALYST_VERDICT",
        "ts": ts,
        "received_at": ts,
        "ref_seq": ref_seq,
        "verdict": v,
    }


def session_with(rules: Optional[dict] = None, accounts=None,
                  hold_capacity: int = 10) -> SessionState:
    session = SessionState("S1")
    process_event(session, start_event(rules, accounts=accounts,
                                       hold_capacity=hold_capacity))
    return session


def balance(session: SessionState, account_id: str = "ACC1") -> int:
    return session.ledger.accounts[account_id].balance


# --------------------------------------------------------------------------
# 1. Money-in to a frozen account is credited; money-out after a freeze is
#    ACCOUNT_FROZEN with no repeated FREEZE action.
# --------------------------------------------------------------------------

def test_money_in_to_a_frozen_account_is_credited_and_money_out_is_frozen():
    rules = ruleset([rule("R-FREEZE", "If the amount is 1 or more, " + FREEZE_TXT)])
    session = session_with(rules)

    status, body = process_event(session, transfer(2, amount=1000))
    assert status == 200
    assert body["decision"] == "DECLINE"
    assert body["actions"] == [{"type": "FREEZE", "account_id": "ACC1"}]
    assert balance(session) == 100000

    # A money-in to the frozen account is credited and approved.
    status, body = process_event(session, salary(3, amount=5000))
    assert status == 200
    assert body["decision"] == "APPROVE"
    assert body["reason_codes"] == ["NONE"]
    assert body["facts"] == {}
    assert body["balance_after"] == 105000
    assert balance(session) == 105000

    # A money-out is ACCOUNT_FROZEN, with no second FREEZE action.
    status, body = process_event(session, transfer(4, amount=1000))
    assert status == 200
    assert body["decision"] == "DECLINE"
    assert body["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert body["matched_rules"] == []
    assert body["actions"] == []
    assert body["facts"] == {}
    assert balance(session) == 105000


# --------------------------------------------------------------------------
# 2. Balance exactly equal to the amount passes; one less is
#    INSUFFICIENT_FUNDS; open holds reduce what is available.
# --------------------------------------------------------------------------

def test_the_balance_boundaries_and_open_holds():
    rules = ruleset([rule("R-HOLD", "If the amount is 1 or more, " + HOLD_TXT)])
    accounts = [{"account_id": "ACC1", "customer_id": "C1", "balance": 1000}]
    session = session_with(rules, accounts=accounts)

    # Exactly the balance: passes.
    status, body = process_event(session, transfer(2, amount=1000))
    assert status == 200
    assert body["decision"] == "HOLD"
    assert body["balance_after"] == 0

    # One less than the balance: insufficient.
    status, body = process_event(session, transfer(3, amount=1))
    assert status == 200
    assert body["decision"] == "DECLINE"
    assert body["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert body["matched_rules"] == []
    assert body["actions"] == []
    assert body["facts"] == {}
    assert body["balance_after"] == 0


def test_open_holds_reduce_the_available_balance():
    rules = ruleset([rule("R-HOLD", "If the amount is 1 or more, " + HOLD_TXT)])
    accounts = [{"account_id": "ACC1", "customer_id": "C1", "balance": 1000}]
    session = session_with(rules, accounts=accounts)

    status, body = process_event(session, transfer(2, amount=600))
    assert body["decision"] == "HOLD"
    assert body["balance_after"] == 400

    # 400 available, but 500 is requested.
    status, body = process_event(session, transfer(3, amount=500))
    assert body["decision"] == "DECLINE"
    assert body["reason_codes"] == ["INSUFFICIENT_FUNDS"]

    # 400 available, and 400 is requested: it passes.
    status, body = process_event(session, transfer(4, amount=400))
    assert body["decision"] == "HOLD"
    assert body["balance_after"] == 0


# --------------------------------------------------------------------------
# 3. A burst of ~30 same-account events never overspends, and the outcome is
#    identical to a sequential replay.
# --------------------------------------------------------------------------

def test_a_burst_of_thirty_never_overspends():
    import asyncio

    rules = ruleset([])
    accounts = [{"account_id": "ACC1", "customer_id": "C1", "balance": 100000}]

    async def burst():
        session = SessionState("S1")
        await session.submit(start_event(rules, accounts=accounts))
        # 30 transfers of 10000 against a balance of 100000.
        results = await asyncio.gather(*[
            session.submit(transfer(seq, amount=10000))
            for seq in range(2, 32)
        ])
        return session, results

    session, results = asyncio.run(burst())

    approved = [b for _s, b in results if b["decision"] == "APPROVE"]
    declined = [b for _s, b in results
                if b["reason_codes"] == ["INSUFFICIENT_FUNDS"]]
    assert len(approved) == 10
    assert len(approved) + len(declined) == 30
    assert balance(session) == 0
    assert all(b["balance_after"] >= 0 for _s, b in results)


def test_a_burst_matches_the_sequential_replay():
    import asyncio

    rules = ruleset([rule("R-HOLD", "If the amount is 5000 or more, " + HOLD_TXT)])
    accounts = [{"account_id": "ACC1", "customer_id": "C1", "balance": 100000}]
    events = [transfer(seq, amount=10000) for seq in range(2, 32)]

    async def burst():
        session = SessionState("S1")
        await session.submit(start_event(rules, accounts=accounts))
        return await asyncio.gather(*[session.submit(e) for e in events])

    burst_results = asyncio.run(burst())

    session = SessionState("S1")
    process_event(session, start_event(rules, accounts=accounts))
    seq_results = [process_event(session, e) for e in events]

    for (_bs, bb), (ss, sb) in zip(burst_results, seq_results):
        assert bb["decision"] == sb["decision"]
        assert bb["reason_codes"] == sb["reason_codes"]
        assert bb["matched_rules"] == sb["matched_rules"]
        assert bb["balance_after"] == sb["balance_after"]


# --------------------------------------------------------------------------
# 4. An INTERNAL transfer: approved credits the receiver at once; held
#    credits only on LEGIT; a receiver outside the accounts is
#    UNKNOWN_ACCOUNT.
# --------------------------------------------------------------------------

def test_an_approved_internal_transfer_credits_the_receiver_at_once():
    rules = ruleset([])
    accounts = [
        {"account_id": "ACC1", "customer_id": "C1", "balance": 100000},
        {"account_id": "ACC2", "customer_id": "C2", "balance": 0},
    ]
    session = session_with(rules, accounts=accounts)
    status, body = process_event(session, transfer(2, amount=5000, rail="INTERNAL"))
    assert status == 200
    assert body["decision"] == "APPROVE"
    assert body["balance_after"] == 95000
    assert balance(session, "ACC1") == 95000
    assert balance(session, "ACC2") == 5000


def test_a_held_internal_transfer_credits_the_receiver_only_on_legit():
    rules = ruleset([rule("R-HOLD", "If the amount is 1 or more, " + HOLD_TXT)])
    accounts = [
        {"account_id": "ACC1", "customer_id": "C1", "balance": 100000},
        {"account_id": "ACC2", "customer_id": "C2", "balance": 0},
    ]
    session = session_with(rules, accounts=accounts)
    status, body = process_event(session, transfer(2, amount=5000, rail="INTERNAL"))
    assert body["decision"] == "HOLD"
    assert balance(session, "ACC1") == 95000
    assert balance(session, "ACC2") == 0

    status, body = process_event(session, verdict(3, ref_seq=2, v="LEGIT"))
    assert status == 200
    # The capture keeps the sender's balance and credits the receiver.
    assert balance(session, "ACC1") == 95000
    assert balance(session, "ACC2") == 5000


def test_an_internal_transfer_to_an_unknown_account_is_rejected():
    from app.validate import validate_event

    rules = ruleset([])
    accounts = [{"account_id": "ACC1", "customer_id": "C1", "balance": 100000}]
    cp = dict(COUNTERPARTY, account_id="A-999")
    event = transfer(2, amount=5000, rail="INTERNAL", counterparty=cp)
    err = validate_event(event, session_exists=True,
                         known_accounts={a["account_id"] for a in accounts})
    assert err == "UNKNOWN_ACCOUNT"


# --------------------------------------------------------------------------
# 5. Hold capacity.
# --------------------------------------------------------------------------

def test_hold_capacity_converts_to_approve_and_keeps_the_matched_rules():
    rules = ruleset([rule("R-HOLD", "If the amount is 1 or more, " + HOLD_TXT)])
    accounts = [{"account_id": "ACC1", "customer_id": "C1", "balance": 100000}]
    session = session_with(rules, accounts=accounts, hold_capacity=1)

    # The first HOLD uses the capacity.
    status, body = process_event(session, transfer(2, amount=1000))
    assert body["decision"] == "HOLD"
    assert body["reason_codes"] == ["CARD_TESTING"]
    assert body["matched_rules"] == ["R-HOLD"]
    assert body["balance_after"] == 99000

    # The second HOLD is converted.
    status, body = process_event(session, transfer(3, amount=1000))
    assert body["decision"] == "APPROVE"
    assert body["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert body["matched_rules"] == ["R-HOLD"]
    # The money is still debited.
    assert body["balance_after"] == 98000
    assert balance(session) == 98000


def test_a_capacity_converted_hold_does_not_use_capacity():
    rules = ruleset([rule("R-HOLD", "If the amount is 1 or more, " + HOLD_TXT)])
    accounts = [{"account_id": "ACC1", "customer_id": "C1", "balance": 100000}]
    session = session_with(rules, accounts=accounts, hold_capacity=1)
    process_event(session, transfer(2, amount=1000))
    process_event(session, transfer(3, amount=1000))   # converted
    # The counter is still 1, so a third event is converted as well.
    status, body = process_event(session, transfer(4, amount=1000))
    assert body["decision"] == "APPROVE"
    assert body["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]


def test_the_capacity_bucket_is_the_dhaka_date_and_hour():
    rules = ruleset([rule("R-HOLD", "If the amount is 1 or more, " + HOLD_TXT)])
    accounts = [{"account_id": "ACC1", "customer_id": "C1", "balance": 100000}]
    session = session_with(rules, accounts=accounts, hold_capacity=1)

    status, body = process_event(session, transfer(
        2, amount=1000, ts="2026-03-10T12:30:00+06:00"))
    assert body["decision"] == "HOLD"

    # The same hour: the capacity is used up.
    status, body = process_event(session, transfer(
        3, amount=1000, ts="2026-03-10T12:45:00+06:00"))
    assert body["decision"] == "APPROVE"
    assert body["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]

    # The next hour: the capacity is fresh again.
    status, body = process_event(session, transfer(
        4, amount=1000, ts="2026-03-10T13:00:00+06:00"))
    assert body["decision"] == "HOLD"

    # The next day: fresh again too.
    status, body = process_event(session, transfer(
        5, amount=1000, ts="2026-03-11T12:30:00+06:00"))
    assert body["decision"] == "HOLD"


def test_resolving_a_hold_does_not_give_the_capacity_back():
    rules = ruleset([rule("R-HOLD", "If the amount is 1 or more, " + HOLD_TXT)])
    accounts = [{"account_id": "ACC1", "customer_id": "C1", "balance": 100000}]
    session = session_with(rules, accounts=accounts, hold_capacity=1)

    status, body = process_event(session, transfer(2, amount=1000))
    assert body["decision"] == "HOLD"

    # The hold is resolved as a fraud; the money comes back.
    process_event(session, verdict(3, ref_seq=2, v="FRAUD"))
    assert balance(session) == 100000

    # The capacity is still used up.
    status, body = process_event(session, transfer(4, amount=1000))
    assert body["decision"] == "APPROVE"
    assert body["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]


# --------------------------------------------------------------------------
# 6. The verdict cases.
# --------------------------------------------------------------------------

def test_a_fraud_verdict_releases_the_reserve():
    rules = ruleset([rule("R-HOLD", "If the amount is 1 or more, " + HOLD_TXT)])
    accounts = [{"account_id": "ACC1", "customer_id": "C1", "balance": 100000}]
    session = session_with(rules, accounts=accounts)
    process_event(session, transfer(2, amount=1000))
    assert balance(session) == 99000
    process_event(session, verdict(3, ref_seq=2, v="FRAUD"))
    assert balance(session) == 100000


def test_a_legit_verdict_captures_the_reserve():
    rules = ruleset([rule("R-HOLD", "If the amount is 1 or more, " + HOLD_TXT)])
    accounts = [{"account_id": "ACC1", "customer_id": "C1", "balance": 100000}]
    session = session_with(rules, accounts=accounts)
    process_event(session, transfer(2, amount=1000))
    process_event(session, verdict(3, ref_seq=2, v="LEGIT"))
    # The money stays debited.
    assert balance(session) == 99000


def test_a_repeated_verdict_changes_nothing():
    rules = ruleset([rule("R-HOLD", "If the amount is 1 or more, " + HOLD_TXT)])
    accounts = [{"account_id": "ACC1", "customer_id": "C1", "balance": 100000}]
    session = session_with(rules, accounts=accounts)
    process_event(session, transfer(2, amount=1000))
    process_event(session, verdict(3, ref_seq=2, v="FRAUD"))
    assert balance(session) == 100000
    # A second FRAUD on the same seq releases nothing more.
    process_event(session, verdict(4, ref_seq=2, v="FRAUD"))
    assert balance(session) == 100000


def test_verdicts_with_no_money_effect():
    rules = ruleset([rule("R-HOLD", "If the amount is 1 or more, " + HOLD_TXT)])
    accounts = [{"account_id": "ACC1", "customer_id": "C1", "balance": 100000}]
    session = session_with(rules, accounts=accounts)

    # An APPROVED transfer: no hold, so no money effect.  The default ruleset
    # approves everything, so a session without rules gives an APPROVE.
    session_ok = session_with(ruleset([]), accounts=accounts)
    process_event(session_ok, transfer(2, amount=1000))
    assert balance(session_ok) == 99000
    process_event(session_ok, verdict(3, ref_seq=2, v="FRAUD"))
    assert balance(session_ok) == 99000

    # A DECLINED transfer: no hold.
    session_ok2 = session_with(ruleset([]), accounts=accounts)
    process_event(session_ok2, transfer(2, amount=999999999))
    assert balance(session_ok2) == 100000
    process_event(session_ok2, verdict(3, ref_seq=2, v="FRAUD"))
    assert balance(session_ok2) == 100000

    # A money-in event: no hold.
    session_ok3 = session_with(ruleset([]), accounts=accounts)
    process_event(session_ok3, salary(2, amount=5000))
    assert balance(session_ok3) == 105000
    process_event(session_ok3, verdict(3, ref_seq=2, v="FRAUD"))
    assert balance(session_ok3) == 105000

    # A future seq: never processed.  A verdict on a seq that has not been
    # processed yet changes nothing.
    session_hold = session_with(rules, accounts=accounts)
    process_event(session_hold, transfer(2, amount=1000))
    assert balance(session_hold) == 99000
    process_event(session_hold, verdict(3, ref_seq=99, v="FRAUD"))
    assert balance(session_hold) == 99000
    # The real verdict still works afterwards.
    process_event(session_hold, verdict(4, ref_seq=2, v="FRAUD"))
    assert balance(session_hold) == 100000

    # A HOLD that became an APPROVE (capacity): no hold record.
    rules2 = ruleset([rule("R-HOLD", "If the amount is 1 or more, " + HOLD_TXT)])
    session2 = session_with(rules2, accounts=accounts, hold_capacity=0)
    status, body = process_event(session2, transfer(2, amount=1000))
    assert body["decision"] == "APPROVE"
    assert body["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert balance(session2) == 99000
    process_event(session2, verdict(3, ref_seq=2, v="FRAUD"))
    assert balance(session2) == 99000


def test_a_verdict_on_a_non_hold_event_is_still_an_ack():
    rules = ruleset([])
    session = session_with(rules)
    status, body = process_event(session, verdict(2, ref_seq=1, v="LEGIT"))
    assert status == 200
    assert body == {"decision": "ACK", "reason_codes": ["NONE"],
                    "matched_rules": [], "actions": []}


# --------------------------------------------------------------------------
# 7. A FRAUD verdict on a processed TRANSFER flags the payee, whatever the
#    decision was, and the flag applies to other customers too.
# --------------------------------------------------------------------------

def test_a_fraud_verdict_flags_the_payee_whatever_the_decision():
    rules = ruleset([rule("R-DECLINE", "If the amount is 1 or more, " + DECLINE_TXT)])
    accounts = [
        {"account_id": "ACC1", "customer_id": "C1", "balance": 100000},
        {"account_id": "ACC2", "customer_id": "C2", "balance": 0},
    ]
    session = session_with(rules, accounts=accounts)

    status, body = process_event(session, transfer(2, amount=1000))
    assert body["decision"] == "DECLINE"

    process_event(session, verdict(3, ref_seq=2, v="FRAUD"))
    assert "ACC2" in session.ledger.fraud_payees


def test_the_fraud_flag_applies_to_other_customers():
    rules = ruleset([
        rule("R-FRAUD", "If the counterparty is confirmed as a fraudster, "
                        + DECLINE_TXT),
    ])
    accounts = [
        {"account_id": "ACC1", "customer_id": "C1", "balance": 100000},
        {"account_id": "ACC3", "customer_id": "C3", "balance": 100000},
        {"account_id": "ACC2", "customer_id": "C2", "balance": 0},
    ]
    session = session_with(rules, accounts=accounts)

    # A different customer transfers to ACC2 and it is approved.
    status, body = process_event(session, transfer(2, amount=1000))
    assert body["decision"] == "APPROVE"

    # The fraud verdict flags ACC2.
    process_event(session, verdict(3, ref_seq=2, v="FRAUD"))
    assert "ACC2" in session.ledger.fraud_payees

    # Another customer transfers to ACC2 -> the flag is visible.
    other = dict(CUSTOMER, id="C9")
    status, body = process_event(session, transfer(
        4, amount=1000, account_id="ACC3", customer=other))
    assert body["facts"]["counterparty.confirmed_fraud"] is True
    assert body["decision"] == "DECLINE"


# --------------------------------------------------------------------------
# 8. The response shapes.
# --------------------------------------------------------------------------

def test_the_money_response_shapes():
    rules = ruleset([rule("R-OK", "If the amount is 1 or more, " + APPROVE_TXT)])
    accounts = [{"account_id": "ACC1", "customer_id": "C1", "balance": 100000}]
    session = session_with(rules, accounts=accounts)

    status, body = process_event(session, transfer(2, amount=1000))
    assert status == 200
    assert list(body.keys()) == [
        "decision", "reason_codes", "matched_rules", "actions",
        "balance_after", "facts", "explanation",
    ]
    assert isinstance(body["explanation"], str)
    assert body["explanation"]


def test_a_money_in_response_has_no_facts_and_an_empty_rule_set():
    rules = ruleset([rule("R-OK", "If the amount is 1 or more, " + APPROVE_TXT)])
    session = session_with(rules)
    status, body = process_event(session, salary(2, amount=5000))
    assert status == 200
    assert body["decision"] == "APPROVE"
    assert body["reason_codes"] == ["NONE"]
    assert body["matched_rules"] == []
    assert body["actions"] == []
    assert body["facts"] == {}
    assert body["balance_after"] == 105000
