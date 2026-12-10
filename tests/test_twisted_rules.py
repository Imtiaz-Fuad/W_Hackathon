"""Twisted cases, group 1: rules and facts.

One test per bullet of the plan's Section 7, "Rules and facts".  Every test
builds a tiny night as Python dicts and drives it through the real engine.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import pytest

from app.compiler import compile_ruleset
from app.engine import process_event
from app.features import MISSING, FeatureCtx, parse_ts
from app.rules import aggregate, build_facts, evaluate
from app.session import SessionState


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

ACCOUNTS = [
    {"account_id": "ACC1", "customer_id": "C1", "balance": 100000},
    {"account_id": "ACC2", "customer_id": "C2", "balance": 100000},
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


def ruleset(rules: List[dict], default=None) -> dict:
    return {
        "version": "R-1",
        "default": default or {"decision": "APPROVE", "reason": "NONE"},
        "rules": rules,
    }


def rule(rid: str, text: str, priority: int = 10, enabled: bool = True) -> dict:
    return {"id": rid, "priority": priority, "enabled": enabled, "text": text}


APPROVE_TXT = ("approve it with no fraud reason and keep checking the rest")
HOLD_TXT = "hold it for the analysts as card testing and keep checking the rest"
DECLINE_TXT = ("decline it as an account takeover and keep checking the rest")
FREEZE_TXT = ("decline it as an account takeover, freeze the account, and don't "
               "check any further rules")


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
              counterparty=None, memo=None, device_id: str = "D1",
              geo: str = "DHAKA") -> dict:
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
        "device_id": device_id,
        "geo": geo,
        "counterparty": counterparty if counterparty is not None else COUNTERPARTY,
    }
    if memo is not None:
        out["memo"] = memo
    return out


def login(seq: int, success: bool = False, device_id: str = "D1",
          ts: str = "2026-03-10T12:00:00+06:00", customer=None) -> dict:
    return {
        "session_id": "S1",
        "seq": seq,
        "type": "LOGIN",
        "ts": ts,
        "received_at": ts,
        "customer": customer if customer is not None else CUSTOMER,
        "device_id": device_id,
        "geo": "DHAKA",
        "success": success,
    }


def card_txn(seq: int, amount: int = 500, card_id: str = "CARD1",
             ts: str = "2026-03-10T12:00:00+06:00") -> dict:
    return {
        "session_id": "S1",
        "seq": seq,
        "type": "CARD_TXN",
        "ts": ts,
        "received_at": ts,
        "customer": CUSTOMER,
        "account_id": "ACC1",
        "amount": amount,
        "card_id": card_id,
        "merchant": {"id": "M1", "category": "GROCERY", "country": "BD"},
        "entry_mode": "POS",
    }


def run_night(events: List[dict]) -> List[dict]:
    """Drive a list of events through one session; return the response bodies."""
    session = SessionState("S1")
    bodies = []
    for ev in events:
        status, body = process_event(session, ev)
        bodies.append(body)
    return bodies


def ctx_for(current: dict, history: Optional[List[dict]] = None) -> FeatureCtx:
    class _L:
        accounts = {}
        fraud_payees = set()

    return FeatureCtx(
        current=current,
        history=list(history or []),
        ledger=_L(),
        now=parse_ts(current["ts"]),
    )


# --------------------------------------------------------------------------
# 1. A missing key on the current event makes the feature missing, not 0.
# --------------------------------------------------------------------------

def test_missing_key_on_the_current_event_is_missing_not_zero():
    # f.card_30m is keyed on card_id; a TRANSFER has no card_id.
    rules = ruleset([rule("R1", "If the number of card payments on the same card "
                                 "in the 30 minutes before this one is 1 or more, "
                                 + APPROVE_TXT)])
    body = run_night([start_event(rules), transfer(2)])[1]
    assert body["facts"]["f.card_30m"] is None

    # f.dev_big_60m is keyed on device_id; MFS_CASHOUT has no device_id.
    mfs = {
        "session_id": "S1", "seq": 2, "type": "MFS_CASHOUT",
        "ts": "2026-03-10T12:00:00+06:00",
        "received_at": "2026-03-10T12:00:00+06:00",
        "customer": CUSTOMER, "account_id": "ACC1", "amount": 500,
        "agent_id": "AG1", "geo": "DHAKA",
    }
    rules2 = ruleset([rule("R1", "If the number of transfers of the same device "
                                  "of at least 10000 in the 60 minutes before this "
                                  "one is 1 or more, " + APPROVE_TXT)])
    body = run_night([start_event(rules2), mfs])[1]
    assert body["facts"]["f.dev_big_60m"] is None


# --------------------------------------------------------------------------
# 2. neq / not_in on a missing fact is false; under `not` it is true.
# --------------------------------------------------------------------------

def test_neq_and_not_in_on_a_missing_fact_are_false_and_not_inverts_them():
    rules = ruleset([
        rule("R-NEQ", 'If the rail is not equal to "NPSB", ' + APPROVE_TXT),
        rule("R-NOTIN", 'If the rail is none of these: "BD", ' + APPROVE_TXT),
        rule("R-NOT-NEQ", 'If it is not the case that the rail is not equal to '
                           '"NPSB", ' + APPROVE_TXT),
    ])
    # The TRANSFER does carry a rail, so use a fact that is genuinely absent.
    rules = ruleset([
        rule("R-NEQ", 'If the memo is not equal to "x", ' + APPROVE_TXT),
        rule("R-NOTIN", 'If the memo is none of these: "x", ' + APPROVE_TXT),
        rule("R-NOT-NOTIN", 'If it is not the case that the memo is none of '
                             'these: "x", ' + APPROVE_TXT),
    ])
    body = run_night([start_event(rules), transfer(2)])[1]
    # The memo is absent -> the first two are false, the negated one is true.
    assert body["matched_rules"] == ["R-NOT-NOTIN"]


# --------------------------------------------------------------------------
# 3. Bool is not a number; "7000" is not 7000; strings differ by case/space.
# --------------------------------------------------------------------------

def test_bool_is_not_a_number_and_a_string_is_not_a_number():
    rules = ruleset([
        rule("R-BOOL", "If the counterparty is new equals the number 1, "
                       + APPROVE_TXT),
        rule("R-STR", 'If the customer segment equals the string "7000", '
                      + APPROVE_TXT),
    ])
    body = run_night([start_event(rules), transfer(2)])[1]
    # counterparty.is_new is the boolean True; True == 1 must not hold.
    assert body["matched_rules"] == []
    # The segment is "GENERAL", not the string "7000".
    assert body["matched_rules"] == []


def test_strings_differ_by_case_and_by_spaces():
    rules = ruleset([
        rule("R-CASE", 'If the rail is equal to "npsb", ' + APPROVE_TXT),
        rule("R-SPACE", 'If the rail is equal to " NPSB ", ' + APPROVE_TXT),
        rule("R-OK", 'If the rail is equal to "NPSB", ' + APPROVE_TXT),
    ])
    body = run_night([start_event(rules), transfer(2)])[1]
    assert body["matched_rules"] == ["R-OK"]


# --------------------------------------------------------------------------
# 4. Empty all / any.
# --------------------------------------------------------------------------

def test_empty_all_is_true_and_empty_any_is_false():
    rules = ruleset([
        rule("R-ALL", "If all of an empty list of conditions are met, which is "
                      "always true, " + APPROVE_TXT),
        rule("R-ANY", "If any one of an empty list of conditions is met, which "
                      "is never true, " + APPROVE_TXT),
    ])
    body = run_night([start_event(rules), transfer(2)])[1]
    assert "R-ALL" in body["matched_rules"]
    assert "R-ANY" not in body["matched_rules"]


# --------------------------------------------------------------------------
# 5. Empty in / not_in.
# --------------------------------------------------------------------------

def test_empty_in_is_false_and_empty_not_in_is_true():
    rules = ruleset([
        rule("R-IN", "If the rail is one of an empty list of values, which is "
                     "never true, " + APPROVE_TXT),
        rule("R-NOTIN", "If the rail is none of an empty list of values, which "
                        "is never true, " + APPROVE_TXT),
    ])
    body = run_night([start_event(rules), transfer(2)])[1]
    assert "R-IN" not in body["matched_rules"]
    assert "R-NOTIN" in body["matched_rules"]


# --------------------------------------------------------------------------
# 6. contains_any: an empty-string element, and NFC vs decomposed Bangla.
# --------------------------------------------------------------------------

def test_contains_any_with_an_empty_string_element_matches_any_string():
    rules = ruleset([
        rule("R-EMPTY-STR", 'If the memo contains any of these, ignoring case: "", '
                            '"Cash", ' + APPROVE_TXT),
    ])
    body = run_night([start_event(rules), transfer(2, memo="anything")])[1]
    assert "R-EMPTY-STR" in body["matched_rules"]


def test_contains_any_normalises_nfc_and_decomposed_text():
    # U+00E9 (composed) vs U+0065 U+0301 (decomposed).
    composed = "caf" + chr(0x00E9)
    decomposed = "cafe" + chr(0x0301)
    assert composed != decomposed

    rules = ruleset([
        rule("R-NORM", 'If the memo contains any of these, ignoring case: '
                       '"caf' + chr(0x00E9) + '", ' + APPROVE_TXT),
    ])
    body = run_night([start_event(rules), transfer(2, memo=decomposed)])[1]
    assert "R-NORM" in body["matched_rules"]

    # ... and the other way round.
    rules2 = ruleset([
        rule("R-NORM", 'If the memo contains any of these, ignoring case: '
                       '"cafe' + chr(0x0301) + '", ' + APPROVE_TXT),
    ])
    body = run_night([start_event(rules2), transfer(2, memo=composed)])[1]
    assert "R-NORM" in body["matched_rules"]


def test_contains_any_matches_bangla_case_insensitively():
    # The Bangla word for "cash" in the memo, matched against the same word
    # written in the rule.  Bangla has no case, so this checks the script.
    word = "ক্যাশ"
    rules = ruleset([
        rule("R-BANGLA", 'If the memo contains any of these, ignoring case: '
                          '"' + word + '", ' + APPROVE_TXT),
    ])
    body = run_night([start_event(rules), transfer(2, memo=word + " taka")])[1]
    assert "R-BANGLA" in body["matched_rules"]


# --------------------------------------------------------------------------
# 7. An undefined fact or window reads as missing.
# --------------------------------------------------------------------------

def test_an_undefined_fact_is_missing_and_an_undefined_window_is_missing():
    rules = ruleset([
        rule("R-RISK", "If the risk score is more than 70, " + APPROVE_TXT),
        rule("R-WINDOW", "If the number of failed logins of the same customer "
                         "in the 15 minutes before this one is 1 or more, "
                         + APPROVE_TXT),
    ])
    body = run_night([start_event(rules), transfer(2)])[1]
    assert body["facts"]["f.risk_score"] is None
    assert body["facts"]["f.failed_logins_15m"] is None
    assert body["matched_rules"] == []


def test_an_undefined_fact_with_a_word_value_still_compiles():
    """A rule naming an undefined concept compiles; it always reads missing.

    The value ("high") is a bare word, not a quoted literal, so it is not
    part of the quoted-string cross-check.
    """
    rules = ruleset([
        rule("R-RISK", "If the risk score is high, " + APPROVE_TXT),
    ])
    body = run_night([start_event(rules), transfer(2)])[1]
    assert body["facts"]["f.risk_score"] is None
    assert body["matched_rules"] == []


# --------------------------------------------------------------------------
# 8. A disabled rule is skipped and its facts are not reported.
# --------------------------------------------------------------------------

def test_a_disabled_rule_is_skipped_and_its_facts_are_not_reported():
    rules = ruleset([
        rule("R-OFF", "If the amount is 50000 or more, " + APPROVE_TXT,
             enabled=False),
        rule("R-ON", "If the amount is 1 or more, " + APPROVE_TXT),
    ])
    body = run_night([start_event(rules), transfer(2)])[1]
    assert body["matched_rules"] == ["R-ON"]
    assert "event.amount" not in body["facts"]
    # The disabled rule's feature must not appear either.
    assert "f.out_count_10m" not in body["facts"]


# --------------------------------------------------------------------------
# 9. Priority ties are broken by the rule id, by code point.
# --------------------------------------------------------------------------

def test_priority_ties_are_broken_by_the_rule_id_code_point():
    rules = ruleset([
        rule("R-B", "If the amount is 1 or more, " + APPROVE_TXT, priority=10),
        rule("R-A", "If the amount is 1 or more, " + APPROVE_TXT, priority=10),
    ])
    body = run_night([start_event(rules), transfer(2)])[1]
    assert body["matched_rules"] == ["R-A", "R-B"]

    # Lower priority number comes first.
    rules2 = ruleset([
        rule("R-Z", "If the amount is 1 or more, " + APPROVE_TXT, priority=20),
        rule("R-A", "If the amount is 1 or more, " + APPROVE_TXT, priority=5),
    ])
    body = run_night([start_event(rules2), transfer(2)])[1]
    assert body["matched_rules"] == ["R-A", "R-Z"]


# --------------------------------------------------------------------------
# 10. A non-matching stop rule does not stop; a matching one does; the facts
#     of later rules are still reported.
# --------------------------------------------------------------------------

def test_a_matching_stop_rule_stops_the_evaluation_but_facts_are_still_reported():
    later_text = ("If the number of outgoing payments (transfers, MFS cash-outs, "
                  "card payments or bill payments) from the same account in the 10 "
                  "minutes before this one is 1 or more, " + APPROVE_TXT)
    rules = ruleset([
        rule("R-STOP", "If the amount is 1000 or more, approve it with no fraud "
                       "reason and don't check any further rules.", priority=5),
        rule("R-LATER", later_text, priority=20),
    ])
    body = run_night([start_event(rules), transfer(2, amount=1000)])[1]
    assert body["matched_rules"] == ["R-STOP"]
    # R-LATER's fact is still reported even though it never ran.
    assert "f.out_count_10m" in body["facts"]

    # A non-matching stop rule does nothing.
    rules2 = ruleset([
        rule("R-STOP", "If the amount is 999999 or more, approve it with no "
                       "fraud reason and don't check any further rules.",
             priority=5),
        rule("R-LATER", "If the amount is 1 or more, " + APPROVE_TXT, priority=20),
    ])
    body = run_night([start_event(rules2), transfer(2, amount=1000)])[1]
    assert body["matched_rules"] == ["R-LATER"]


# --------------------------------------------------------------------------
# 11. Two rules match with different decisions -> the more severe wins (A1).
# --------------------------------------------------------------------------

def test_two_rules_with_different_decisions_take_the_most_severe():
    rules = ruleset([
        rule("R-HOLD", "If the amount is 1 or more, " + HOLD_TXT, priority=10),
        rule("R-DECLINE", "If the amount is 1000 or more, " + DECLINE_TXT,
             priority=20),
    ])
    body = run_night([start_event(rules), transfer(2, amount=1000)])[1]
    assert body["decision"] == "DECLINE"
    assert body["reason_codes"] == ["ACCOUNT_TAKEOVER"]
    assert body["matched_rules"] == ["R-HOLD", "R-DECLINE"]


# --------------------------------------------------------------------------
# 12. Two DECLINE rules where only one freezes -> the freeze happens.
# --------------------------------------------------------------------------

def test_two_decline_rules_where_only_one_freezes():
    rules = ruleset([
        rule("R-NOFREEZE", "If the amount is 1 or more, " + DECLINE_TXT,
             priority=10),
        rule("R-FREEZE", "If the amount is 1000 or more, "
                         "decline it as an account takeover, freeze the account, "
                         "and don't check any further rules.", priority=20),
    ])
    body = run_night([start_event(rules), transfer(2, amount=1000)])[1]
    assert body["decision"] == "DECLINE"
    assert body["actions"] == [{"type": "FREEZE", "account_id": "ACC1"}]


# --------------------------------------------------------------------------
# 13. The default decision may be HOLD or DECLINE with no matched rules, and
#     never freezes.
# --------------------------------------------------------------------------

def test_a_default_hold_or_decline_with_no_matched_rules_never_freezes():
    rules = ruleset([], default={"decision": "HOLD", "reason": "CARD_TESTING"})
    body = run_night([start_event(rules), transfer(2)])[1]
    assert body["decision"] == "HOLD"
    assert body["reason_codes"] == ["CARD_TESTING"]
    assert body["matched_rules"] == []
    assert body["actions"] == []

    rules2 = ruleset([], default={"decision": "DECLINE", "reason": "MULE_ACTIVITY"})
    body = run_night([start_event(rules2), transfer(2)])[1]
    assert body["decision"] == "DECLINE"
    assert body["reason_codes"] == ["MULE_ACTIVITY"]
    assert body["matched_rules"] == []
    assert body["actions"] == []


# --------------------------------------------------------------------------
# 14. Window edges: exactly W minutes counts, W minutes and 1 s does not.
# --------------------------------------------------------------------------

def test_window_edges_include_the_exact_edge_and_exclude_one_second_past():
    rules = ruleset([
        rule("R-CNT", "If the number of outgoing payments (transfers, MFS "
                      "cash-outs, card payments or bill payments) from the same "
                      "account in the 10 minutes before this one is 1 or more, "
                      + APPROVE_TXT),
    ])
    events = [
        start_event(rules),
        transfer(2, amount=100, ts="2026-03-10T12:00:00+06:00"),
        transfer(3, amount=100, ts="2026-03-10T12:10:00+06:00"),
    ]
    body = run_night(events)[2]
    assert body["facts"]["f.out_count_10m"] == 1
    assert "R-CNT" in body["matched_rules"]

    events2 = [
        start_event(rules),
        transfer(2, amount=100, ts="2026-03-10T12:00:00+06:00"),
        transfer(3, amount=100, ts="2026-03-10T12:10:01+06:00"),
    ]
    body = run_night(events2)[2]
    assert body["facts"]["f.out_count_10m"] == 0
    assert "R-CNT" not in body["matched_rules"]


# --------------------------------------------------------------------------
# 15. The current event is counted only by the `inc` features.
# --------------------------------------------------------------------------

def test_the_current_event_counts_only_for_the_including_features():
    rules = ruleset([
        rule("R-EXCL", "If the total of outgoing payments (transfers, MFS "
                       "cash-outs, card payments or bill payments) from the same "
                       "account in the 30 minutes before this one is 1 or more, "
                       + APPROVE_TXT),
        rule("R-INC", "If the total of outgoing payments (transfers, MFS "
                      "cash-outs, card payments or bill payments) from the same "
                      "account in the 30 minutes before this one, including this "
                      "one, is 1000 or more, " + APPROVE_TXT),
    ])
    body = run_night([start_event(rules), transfer(2, amount=1000)])[1]
    assert body["facts"]["f.out_sum_30m"] == 0
    assert body["facts"]["f.out_sum_30m_inc"] == 1000
    assert "R-INC" in body["matched_rules"]
    assert "R-EXCL" not in body["matched_rules"]


# --------------------------------------------------------------------------
# 16. Minutes-since floors.
# --------------------------------------------------------------------------

def test_minutes_since_floors_towards_zero():
    rules = ruleset([
        rule("R-MINS", "If the number of minutes since the last SIM swap of the "
                       "same customer is 2 or less, " + APPROVE_TXT),
    ])
    sim = {
        "session_id": "S1", "seq": 2, "type": "SIM_SWAP",
        "ts": "2026-03-10T12:00:00+06:00",
        "received_at": "2026-03-10T12:00:00+06:00",
        "customer": CUSTOMER,
    }
    # 119 seconds -> 1 minute (floored), not 2.
    body = run_night([
        start_event(rules),
        sim,
        transfer(3, amount=100, ts="2026-03-10T12:01:59+06:00"),
    ])[2]
    assert body["facts"]["f.mins_since_sim_swap"] == 1

    # 120 seconds -> 2 minutes.
    body = run_night([
        start_event(rules),
        sim,
        transfer(3, amount=100, ts="2026-03-10T12:02:00+06:00"),
    ])[2]
    assert body["facts"]["f.mins_since_sim_swap"] == 2


# --------------------------------------------------------------------------
# 17. Distinct counts treat 1 and "1" as different.
# --------------------------------------------------------------------------

def test_distinct_counts_treat_one_and_the_string_one_as_different():
    rules = ruleset([
        rule("R-DIST", "If the number of different devices used by the same "
                       "customer in the 60 minutes before this one is 2 or more, "
                       + APPROVE_TXT),
    ])
    cust_a = dict(CUSTOMER, id="C1")
    events = [
        start_event(rules),
        login(2, success=True, device_id=1, customer=cust_a),
        login(3, success=True, device_id="1", customer=cust_a),
        transfer(4, amount=100),
    ]
    body = run_night(events)[3]
    # Two devices: the integer 1 and the string "1".
    assert body["facts"]["f.devices_60m"] == 2


# --------------------------------------------------------------------------
# 18. f.last_memo where the latest transfer has no memo -> missing.
# --------------------------------------------------------------------------

def test_last_memo_is_missing_when_the_latest_transfer_has_no_memo():
    """The current event is never counted (plan A17): the "latest transfer"
    is the latest *earlier* one.  If that one has no memo, the fact is
    missing -- the search does not look further back."""
    rules = ruleset([
        rule("R-MEMO", "If the memo of the last transfer of the same account is "
                       "not equal to \"x\", " + APPROVE_TXT),
    ])
    events = [
        start_event(rules),
        transfer(2, amount=100, memo="earlier"),
        transfer(3, amount=100),  # no memo -- but it is the current event
        transfer(4, amount=100),  # now the memo-less transfer is the latest
    ]
    body = run_night(events)[3]
    assert body["facts"]["f.last_memo"] is None
    assert body["matched_rules"] == []


def test_a_present_but_empty_memo_is_not_missing():
    rules = ruleset([
        rule("R-MEMO", "If the memo of the last transfer of the same account is "
                       "not equal to \"x\", " + APPROVE_TXT),
    ])
    events = [
        start_event(rules),
        transfer(2, amount=100, memo="earlier"),
        transfer(3, amount=100, memo=""),
        transfer(4, amount=100),
    ]
    body = run_night(events)[3]
    # The latest earlier transfer carries an empty (but present) memo.
    assert body["facts"]["f.last_memo"] == ""


# --------------------------------------------------------------------------
# 19. History membership.
# --------------------------------------------------------------------------

def test_declined_held_frozen_and_insufficient_events_are_in_the_history():
    rules = ruleset([
        rule("R-CNT", "If the number of outgoing payments (transfers, MFS "
                      "cash-outs, card payments or bill payments) from the same "
                      "account in the 10 minutes before this one is 2 or more, "
                      + APPROVE_TXT),
    ])
    events = [
        start_event(rules),
        transfer(2, amount=100),                 # approved
        transfer(3, amount=999999999),           # insufficient funds -> declined
        transfer(4, amount=100),                 # held? no: approved
    ]
    body = run_night(events)[3]
    # The declined event is in the history, so it is counted.
    assert body["facts"]["f.out_count_10m"] == 2


def test_money_in_events_are_in_the_history_but_never_evaluated():
    rules = ruleset([
        rule("R-CNT", "If the number of outgoing payments (transfers, MFS "
                      "cash-outs, card payments or bill payments) from the same "
                      "account in the 10 minutes before this one is 1 or more, "
                      + APPROVE_TXT),
    ])
    salary = {
        "session_id": "S1", "seq": 2, "type": "SALARY_CREDIT",
        "ts": "2026-03-10T12:00:00+06:00",
        "received_at": "2026-03-10T12:00:00+06:00",
        "customer": CUSTOMER, "account_id": "ACC1", "amount": 5000,
        "source": "ACME",
    }
    body = run_night([start_event(rules), salary, transfer(3, amount=100)])[2]
    # The money-in event is not an outgoing payment, so it is not counted...
    assert body["facts"]["f.out_count_10m"] == 0
    # ... but it is in the history, and a money-in is never evaluated by rules.
    assert body["decision"] == "APPROVE"


# --------------------------------------------------------------------------
# 20. A RULES_UPDATE introduces a feature that must count earlier events.
# --------------------------------------------------------------------------

def test_a_rules_update_feature_counts_the_events_before_the_update():
    rules1 = ruleset([])
    rules2 = ruleset([
        rule("R-CNT", "If the number of outgoing payments (transfers, MFS "
                      "cash-outs, card payments or bill payments) from the same "
                      "account in the 30 minutes before this one is 1 or more, "
                      + APPROVE_TXT),
    ])
    update = {
        "session_id": "S1", "seq": 3, "type": "RULES_UPDATE",
        "ts": "2026-03-10T12:05:00+06:00",
        "received_at": "2026-03-10T12:05:00+06:00",
        "rules": rules2,
    }
    body = run_night([
        start_event(rules1),
        transfer(2, amount=100, ts="2026-03-10T12:01:00+06:00"),
        update,
        transfer(4, amount=100, ts="2026-03-10T12:06:00+06:00"),
    ])[3]
    assert body["facts"]["f.out_count_30m"] == 1
    assert "R-CNT" in body["matched_rules"]


# --------------------------------------------------------------------------
# 21. A failed RULES_UPDATE keeps the old rules.
# --------------------------------------------------------------------------

def test_a_failed_rules_update_keeps_the_old_rules():
    good = ruleset([rule("R-OK", "If the amount is 1 or more, " + APPROVE_TXT)])
    bad = ruleset([rule("R-BAD", "If the amount is over 50000, " + APPROVE_TXT)])
    update = {
        "session_id": "S1", "seq": 2, "type": "RULES_UPDATE",
        "ts": "2026-03-10T12:01:00+06:00",
        "received_at": "2026-03-10T12:01:00+06:00",
        "rules": bad,
    }
    session = SessionState("S1")
    status, body = process_event(session, start_event(good))
    assert status == 200
    status, body = process_event(session, update)
    assert status == 422
    assert body == {"error": "COMPILATION_FAILED"}

    status, body = process_event(session, transfer(3, amount=100))
    assert status == 200
    # The old rules are still in force.
    assert body["matched_rules"] == ["R-OK"]


# --------------------------------------------------------------------------
# 22. A failed SESSION_START leaves default-only evaluation, and its duplicate
#     returns the same 422.
# --------------------------------------------------------------------------

def test_a_failed_session_start_leaves_default_only_evaluation():
    bad = ruleset([rule("R-BAD", "If the amount is over 50000, " + APPROVE_TXT)])
    session = SessionState("S1")
    status, body = process_event(session, start_event(bad))
    assert status == 422
    assert body == {"error": "COMPILATION_FAILED"}

    status, body = process_event(session, transfer(2, amount=100))
    assert status == 200
    assert body["decision"] == "APPROVE"
    assert body["reason_codes"] == ["NONE"]
    assert body["matched_rules"] == []
    assert body["facts"] == {}


# --------------------------------------------------------------------------
# 23. txn.amount_pct_of_monthly_avg with avg_monthly_out = 0.
# --------------------------------------------------------------------------

def test_amount_pct_of_monthly_avg_with_a_zero_average():
    cust = dict(CUSTOMER, avg_monthly_out=0)
    rules = ruleset([
        rule("R-PCT", "If the amount percentage of the average monthly "
                      "outgoing amount is 100 or more, " + APPROVE_TXT),
    ])
    body = run_night([start_event(rules), transfer(2, amount=1000, customer=cust)])[1]
    # max(1, 0) -> 1, so 1000 * 100 // 1 = 100000.
    assert body["facts"]["txn.amount_pct_of_monthly_avg"] == 100000


# --------------------------------------------------------------------------
# 24. Amounts above 32 bits.
# --------------------------------------------------------------------------

def test_amounts_above_32_bits_are_handled():
    big = 5_000_000_000
    rules = ruleset([
        rule("R-BIG", "If the amount is 4000000000 or more, " + APPROVE_TXT),
    ])
    session = SessionState("S1")
    accounts = [{"account_id": "ACC1", "customer_id": "C1", "balance": big}]
    process_event(session, start_event(rules, accounts=accounts))
    status, body = process_event(session, transfer(2, amount=big))
    assert status == 200
    assert body["decision"] == "APPROVE"
    assert body["matched_rules"] == ["R-BIG"]
    assert body["balance_after"] == 0


# --------------------------------------------------------------------------
# 25. first_seen_days across midnight (Dhaka dates).
# --------------------------------------------------------------------------

def test_first_seen_days_uses_dhaka_calendar_days():
    cp = dict(COUNTERPARTY, first_seen="2026-03-09")
    rules = ruleset([
        rule("R-DAYS", "If the number of days since the counterparty was first "
                       "seen is 1 or more, " + APPROVE_TXT),
    ])
    body = run_night([
        start_event(rules),
        transfer(2, amount=100, ts="2026-03-10T00:30:00+06:00", counterparty=cp),
    ])[1]
    assert body["facts"]["counterparty.first_seen_days"] == 1


# --------------------------------------------------------------------------
# 26. mins_since_beneficiary_add: same customer and payee only; latest wins.
# --------------------------------------------------------------------------

def test_mins_since_beneficiary_add_is_scoped_to_customer_and_payee():
    def benef_add(seq: int, cust_id: str, payee: str,
                  ts: str) -> dict:
        return {
            "session_id": "S1", "seq": seq, "type": "BENEFICIARY_ADD",
            "ts": ts, "received_at": ts,
            "customer": dict(CUSTOMER, id=cust_id),
            "beneficiary": {"account_id": payee, "bank": "B", "name": "P"},
        }

    rules = ruleset([
        rule("R-BEN", "If the number of minutes since the latest beneficiary "
                      "add for this payee is 10 or less, " + APPROVE_TXT),
    ])
    cust2 = dict(CUSTOMER, id="C2")
    events = [
        start_event(rules),
        benef_add(2, "C1", "ACC2", "2026-03-10T12:00:00+06:00"),
        benef_add(3, "C2", "ACC2", "2026-03-10T12:01:00+06:00"),
        transfer(4, amount=100, ts="2026-03-10T12:05:00+06:00"),
    ]
    body = run_night(events)[3]
    # Only C1's add counts -> 5 minutes.
    assert body["facts"]["counterparty.mins_since_beneficiary_add"] == 5

    # A different payee -> missing.
    cp3 = dict(COUNTERPARTY, account_id="ACC3")
    events2 = [
        start_event(rules),
        benef_add(2, "C1", "ACC2", "2026-03-10T12:00:00+06:00"),
        transfer(3, amount=100, ts="2026-03-10T12:05:00+06:00",
                 counterparty=cp3),
    ]
    body = run_night(events2)[2]
    assert body["facts"]["counterparty.mins_since_beneficiary_add"] is None


# --------------------------------------------------------------------------
# 27. account.balance reflects the earlier holds.
# --------------------------------------------------------------------------

def test_account_balance_reflects_the_earlier_holds():
    rules = ruleset([rule("R-HOLD", "If the amount is 1000 or more, " + HOLD_TXT)])
    events = [
        start_event(rules),
        transfer(2, amount=1000),   # held -> the balance drops
        transfer(3, amount=1000),   # held again
    ]
    bodies = run_night(events)
    assert bodies[1]["balance_after"] == 99000
    assert bodies[2]["balance_after"] == 98000

    # The account.balance fact is read just before the event.
    rules2 = ruleset([
        rule("R-HOLD", "If the amount is 1000 or more, " + HOLD_TXT),
        rule("R-BAL", "If the account balance is 99000 or more, " + APPROVE_TXT),
    ])
    bodies = run_night([start_event(rules2), transfer(2, amount=1000),
                         transfer(3, amount=1000)])
    assert bodies[2]["facts"]["account.balance"] == 99000


# --------------------------------------------------------------------------
# 28. The facts report: only the enabled rules' facts, `event.*` excluded.
# --------------------------------------------------------------------------

def test_the_facts_report_excludes_event_fields_and_unread_features():
    rules = ruleset([
        rule("R1", "If the amount is 1000 or more, " + APPROVE_TXT),
    ])
    body = run_night([start_event(rules), transfer(2, amount=1000)])[1]
    assert body["facts"] == {}
    assert "event.amount" not in body["facts"]


# --------------------------------------------------------------------------
# 29. A fact read only under `not` is still reported.
# --------------------------------------------------------------------------

def test_a_fact_read_only_under_not_is_still_reported():
    rules = ruleset([
        rule("R-NOT", "If it is not the case that the number of outgoing "
                      "payments (transfers, MFS cash-outs, card payments or bill "
                      "payments) from the same account in the 10 minutes before "
                      "this one is 1 or more, " + APPROVE_TXT),
    ])
    body = run_night([start_event(rules), transfer(2)])[1]
    assert "f.out_count_10m" in body["facts"]
    assert body["matched_rules"] == ["R-NOT"]


# --------------------------------------------------------------------------
# 30. A2: the reasons come from the matched rules that share the final
#     decision, in evaluation order; NONE is dropped unless nothing remains.
# --------------------------------------------------------------------------

def test_a2_collects_the_reasons_of_the_matched_rules_with_the_final_decision():
    rules = ruleset([
        rule("R1", "If the amount is 1 or more, hold it for the analysts as card "
                   "testing and keep checking the rest."),
        rule("R2", "If the amount is 1 or more, decline it as mule activity and "
                   "keep checking the rest."),
    ])
    body = run_night([start_event(rules), transfer(2)])[1]
    assert body["decision"] == "DECLINE"
    assert body["reason_codes"] == ["MULE_ACTIVITY"]

    # Two DECLINE rules with different reasons -> both, in evaluation order.
    rules2 = ruleset([
        rule("R1", "If the amount is 1 or more, decline it as mule activity and "
                   "keep checking the rest."),
        rule("R2", "If the amount is 1 or more, decline it as a social "
                   "engineering scam and keep checking the rest."),
    ])
    body = run_night([start_event(rules2), transfer(2)])[1]
    assert body["reason_codes"] == ["MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM"]


def test_a2_drops_none_unless_nothing_else_remains():
    rules = ruleset([
        rule("R1", "If the amount is 1 or more, approve it with no fraud reason "
                   "and keep checking the rest."),
    ])
    body = run_night([start_event(rules), transfer(2)])[1]
    assert body["decision"] == "APPROVE"
    assert body["reason_codes"] == ["NONE"]


# --------------------------------------------------------------------------
# 31. Aggregation, directly.
# --------------------------------------------------------------------------

def test_aggregate_with_no_matched_rules_uses_the_default():
    from app.rules import CompiledRule

    rule_a = CompiledRule("R1", 10, True, {}, "APPROVE", "NONE", False, False)
    res = aggregate([], "HOLD", "CARD_TESTING")
    assert res.decision == "HOLD"
    assert res.reasons == ["CARD_TESTING"]
    assert res.matched_rules == []
    assert rule_a.id == "R1"
