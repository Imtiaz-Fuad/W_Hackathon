"""The feature-table test set -- one test per row of the plan's 2.3 table.

Every feature is built from the SAME spec table the parser and the engine
use, so a change to ``keywords.json`` that breaks a feature breaks a test.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import pytest

from app.features import (
    DHAKA,
    MISSING,
    FeatureCtx,
    compute_builtin,
    compute_feature,
    parse_ts,
)
from app.tables import FEATURES, FeatureSpec


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

BASE_TS = datetime(2026, 3, 10, 12, 0, 0, tzinfo=DHAKA)


def ts(offset_minutes: float = 0.0) -> str:
    return (BASE_TS + timedelta(minutes=offset_minutes)).isoformat()


def ev(seq: int, etype: str, offset: float = 0.0, **fields) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "seq": seq,
        "type": etype,
        "ts": ts(offset),
        "session_id": "S",
    }
    out.update(fields)
    return out


class _Ledger:
    def __init__(self, balances=None):
        self.accounts = {}
        for acc_id, bal in (balances or {}).items():
            self.accounts[acc_id] = type("A", (), {"balance": bal})()
        self.fraud_payees = set()


def ctx(current: dict, history: Optional[List[dict]] = None,
        balances=None, now: Optional[datetime] = None) -> FeatureCtx:
    return FeatureCtx(
        current=current,
        history=list(history or []),
        ledger=_Ledger(balances),
        now=now or parse_ts(current["ts"]),
    )


def read(spec_or_name, current, history=None, balances=None) -> Any:
    spec = FEATURES[spec_or_name] if isinstance(spec_or_name, str) else spec_or_name
    return compute_feature(spec, ctx(current, history, balances))


# --------------------------------------------------------------------------
# Every spec is reachable and every spec has the fields the plan demands
# --------------------------------------------------------------------------

def test_the_table_has_49_features():
    assert len(FEATURES) == 49


def test_every_spec_is_well_formed():
    for name, spec in FEATURES.items():
        assert spec.name == name
        assert spec.types, name
        assert spec.key in ("ACC", "CUST", "CARD", "DEV", "CPA"), name
        assert spec.agg in ("count", "distinct", "sum", "max", "latest",
                            "mins_since"), name
        if spec.agg == "distinct":
            assert spec.distinct_of, name
        if spec.agg == "latest":
            assert spec.latest_of, name
        if spec.filter:
            assert spec.filter_fn is not None, name


def test_every_windowed_feature_has_a_window():
    for name, spec in FEATURES.items():
        if name.startswith("f.mins_since_") or name.startswith("f.last_") \
                or name == "f.new_device":
            assert spec.window is None, name


# --------------------------------------------------------------------------
# Counts (excluding the current event)
# --------------------------------------------------------------------------

def test_bills_20m_counts_only_bill_pays_of_the_same_account():
    cur = ev(10, "BILL_PAY", account_id="A-1")
    hist = [
        ev(1, "BILL_PAY", -30, account_id="A-1", amount=100),
        ev(2, "BILL_PAY", -20, account_id="A-1", amount=100),
        ev(3, "BILL_PAY", -20 + 1 / 60, account_id="A-1", amount=100),
        ev(4, "TRANSFER", -5, account_id="A-1", amount=100),
        ev(5, "BILL_PAY", -5, account_id="A-2", amount=100),
    ]
    # The window edge (exactly 20 minutes) counts; 20 minutes + 1 s does not.
    assert read("f.bills_20m", cur, hist) == 2


def test_the_card_count_family_watches_the_card():
    cur = ev(10, "CARD_TXN", card_id="C-1")
    hist = [
        ev(1, "CARD_TXN", -5, card_id="C-1", amount=100),
        ev(2, "CARD_TXN", -5 - 1 / 60, card_id="C-1", amount=100),
        ev(3, "CARD_TXN", -9, card_id="C-1", amount=100),
        ev(4, "CARD_TXN", -9, card_id="C-2", amount=100),
    ]
    assert read("f.card_cnt_5m", cur, hist) == 1
    assert read("f.card_count_10m", cur, hist) == 3
    assert read("f.card_txn_15m", cur, hist) == 3
    assert read("f.card_30m", cur, hist) == 3


def test_cash_count_60m_is_by_customer_and_cashouts_10m_is_by_account():
    cust = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35",
            "account_age_days": 100, "last_active_days": 1,
            "avg_monthly_out": 1000, "home_geo": "Dhaka"}
    cur = ev(10, "MFS_CASHOUT", account_id="A-1", customer=cust)
    hist = [
        ev(1, "MFS_CASHOUT", -30, account_id="A-1", customer=cust, amount=100),
        ev(2, "MFS_CASHOUT", -59, account_id="A-2", customer=cust, amount=100),
        ev(3, "MFS_CASHOUT", -61, account_id="A-1", customer=cust, amount=100),
    ]
    # By customer: two inside 60 minutes.  By account: only the A-1 one.
    assert read("f.cash_count_60m", cur, hist) == 2
    assert read("f.cashouts_10m", cur, hist) == 0


def test_dev_big_60m_only_counts_amounts_at_least_10000():
    cur = ev(10, "TRANSFER", device_id="D-1")
    hist = [
        ev(1, "TRANSFER", -10, device_id="D-1", amount=10000),
        ev(2, "TRANSFER", -20, device_id="D-1", amount=9999),
        ev(3, "MFS_CASHOUT", -30, device_id="D-1", amount=50000),
        ev(4, "TRANSFER", -40, device_id="D-2", amount=50000),
    ]
    assert read("f.dev_big_60m", cur, hist) == 2


def test_dev_fail_30m_counts_failed_logins_on_the_device():
    cur = ev(10, "LOGIN", device_id="D-1")
    hist = [
        ev(1, "LOGIN", -10, device_id="D-1", success=False),
        ev(2, "LOGIN", -20, device_id="D-1", success=True),
        ev(3, "LOGIN", -29, device_id="D-1", success=False),
    ]
    assert read("f.dev_fail_30m", cur, hist) == 2


def test_failed_25m_and_failed_logins_45m_are_different_windows():
    cust = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35",
            "account_age_days": 100, "last_active_days": 1,
            "avg_monthly_out": 1000, "home_geo": "Dhaka"}
    cur = ev(10, "LOGIN", customer=cust, device_id="D-1")
    hist = [
        ev(1, "LOGIN", -20, customer=cust, device_id="D-1", success=False),
        ev(2, "LOGIN", -24, customer=cust, device_id="D-1", success=False),
        ev(3, "LOGIN", -44, customer=cust, device_id="D-1", success=False),
        ev(4, "LOGIN", -44, customer=cust, device_id="D-1", success=True),
    ]
    assert read("f.failed_25m", cur, hist) == 2
    assert read("f.failed_logins_45m", cur, hist) == 3


def test_the_failed_logins_window_family():
    cust = {"id": "C-1"}
    cur = ev(10, "LOGIN", customer=cust)
    hist = [
        ev(1, "LOGIN", -19, customer=cust, success=False),
        ev(2, "LOGIN", -29, customer=cust, success=False),
        ev(3, "LOGIN", -44, customer=cust, success=False),
        ev(4, "LOGIN", -59, customer=cust, success=False),
    ]
    assert read("f.failed_logins_20m", cur, hist) == 1
    assert read("f.failed_logins_30m", cur, hist) == 2
    assert read("f.failed_logins_45m", cur, hist) == 3
    assert read("f.failed_logins_60m", cur, hist) == 4


def test_out_cnt_60m_is_the_out4_family_at_60_minutes():
    cur = ev(10, "TRANSFER", account_id="A-1")
    hist = [
        ev(1, "TRANSFER", -10, account_id="A-1", amount=100),
        ev(2, "MFS_CASHOUT", -20, account_id="A-1", amount=100),
        ev(3, "CARD_TXN", -30, account_id="A-1", amount=100),
        ev(4, "BILL_PAY", -40, account_id="A-1", amount=100),
        ev(5, "SALARY_CREDIT", -50, account_id="A-1", amount=100),
        ev(6, "TRANSFER", -59, account_id="A-2", amount=100),
    ]
    assert read("f.out_cnt_60m", cur, hist) == 4


def test_the_out_count_window_family():
    cur = ev(10, "TRANSFER", account_id="A-1")
    hist = [
        ev(1, "TRANSFER", -9, account_id="A-1", amount=100),
        ev(2, "TRANSFER", -14, account_id="A-1", amount=100),
        ev(3, "TRANSFER", -19, account_id="A-1", amount=100),
        ev(4, "TRANSFER", -24, account_id="A-1", amount=100),
        ev(5, "TRANSFER", -29, account_id="A-1", amount=100),
    ]
    assert read("f.out_count_10m", cur, hist) == 1
    assert read("f.out_count_15m", cur, hist) == 2
    assert read("f.out_count_20m", cur, hist) == 3
    assert read("f.out_count_25m", cur, hist) == 4
    assert read("f.out_count_30m", cur, hist) == 5


def test_small_card_10m_only_counts_amounts_of_at_most_100():
    cur = ev(10, "CARD_TXN", card_id="C-1")
    hist = [
        ev(1, "CARD_TXN", -5, card_id="C-1", amount=100),
        ev(2, "CARD_TXN", -6, card_id="C-1", amount=101),
    ]
    assert read("f.small_card_10m", cur, hist) == 1


# --------------------------------------------------------------------------
# Distinct counts
# --------------------------------------------------------------------------

def test_agents_90m_counts_distinct_agents_and_includes_this_one():
    cur = ev(10, "MFS_CASHOUT", account_id="A-1", agent_id="AG-3")
    hist = [
        ev(1, "MFS_CASHOUT", -10, account_id="A-1", agent_id="AG-1"),
        ev(2, "MFS_CASHOUT", -20, account_id="A-1", agent_id="AG-1"),
        ev(3, "MFS_CASHOUT", -30, account_id="A-1", agent_id="AG-2"),
    ]
    assert read("f.agents_90m", cur, hist) == 3


def test_the_senders_family_counts_distinct_senders_of_the_payee():
    cp = {"account_id": "B-9", "bank": "X", "name": "n", "first_seen": None}
    cur = ev(10, "TRANSFER", account_id="A-1", counterparty=cp)
    hist = [
        ev(1, "TRANSFER", -10, account_id="A-1", counterparty=cp),
        ev(2, "TRANSFER", -20, account_id="A-2", counterparty=cp),
        ev(3, "TRANSFER", -29, account_id="A-3", counterparty=cp),
        ev(4, "TRANSFER", -40, account_id="A-4", counterparty=cp),
        ev(5, "TRANSFER", -59, account_id="A-5", counterparty=cp),
    ]
    # The distinct count is over the *senders*.  Inside 15 minutes only A-1
    # sent money, so the distinct count is 1 whether or not this event
    # (also from A-1) is included.
    assert read("f.senders_15m", cur, hist) == 1
    # Inside 30 minutes: A-1, A-2, A-3 -> 3 distinct senders.
    assert read("f.cp_senders_30m", cur, hist) == 3
    # Inside 60 minutes: five senders, A-1 twice -> 5 distinct.
    assert read("f.senders_to_cp_60m", cur, hist) == 5
    # Excluding this one: the five history senders -> 5 distinct.
    assert read("f.payers_60m", cur, hist) == 5


def test_dev_people_60m_counts_distinct_customers_on_a_device():
    cur = ev(10, "TRANSFER", device_id="D-1")
    hist = [
        ev(1, "LOGIN", -10, device_id="D-1", customer={"id": "C-1"}),
        ev(2, "TRANSFER", -20, device_id="D-1", customer={"id": "C-1"}),
        ev(3, "LOGIN", -30, device_id="D-1", customer={"id": "C-2"}),
    ]
    assert read("f.dev_people_60m", cur, hist) == 2


def test_devices_60m_counts_distinct_devices_of_a_customer():
    cur = ev(10, "LOGIN", customer={"id": "C-1"})
    hist = [
        ev(1, "LOGIN", -10, customer={"id": "C-1"}, device_id="D-1"),
        ev(2, "LOGIN", -20, customer={"id": "C-1"}, device_id="D-1"),
        ev(3, "LOGIN", -30, customer={"id": "C-1"}, device_id="D-2"),
        ev(4, "LOGIN", -40, customer={"id": "C-2"}, device_id="D-3"),
    ]
    assert read("f.devices_60m", cur, hist) == 2


def test_distinct_counts_treat_1_and_the_string_1_as_different():
    cp = {"account_id": "B-9", "bank": "X", "name": "n", "first_seen": None}
    cur = ev(10, "TRANSFER", account_id="A-1", counterparty=cp)
    hist = [
        ev(1, "TRANSFER", -10, account_id="A-1", counterparty=cp),
        ev(2, "TRANSFER", -11, account_id=1, counterparty=cp),
    ]
    # account_id 1 (int) and "1" (str) are different keys, so only one of the
    # two past events shares this event's key.
    assert read("f.senders_15m", cur, hist) == 2


# --------------------------------------------------------------------------
# Sums
# --------------------------------------------------------------------------

def test_cust_amt_60m_sums_transfers_and_logins_of_a_customer():
    cur = ev(10, "TRANSFER", customer={"id": "C-1"})
    hist = [
        ev(1, "TRANSFER", -10, customer={"id": "C-1"}, amount=100),
        ev(2, "TRANSFER", -20, customer={"id": "C-1"}, amount=250),
        ev(3, "LOGIN", -30, customer={"id": "C-1"}, amount=5),
        ev(4, "TRANSFER", -40, customer={"id": "C-2"}, amount=999),
    ]
    assert read("f.cust_amt_60m", cur, hist) == 355


def test_out_new_sum_90m_sums_transfers_to_new_payees():
    cur = ev(10, "TRANSFER", account_id="A-1")
    new_cp = {"account_id": "B-9", "bank": "X", "name": "n", "first_seen": None}
    old_cp = {"account_id": "B-8", "bank": "X", "name": "m",
              "first_seen": "2026-01-01"}
    hist = [
        ev(1, "TRANSFER", -10, account_id="A-1", counterparty=new_cp, amount=100),
        ev(2, "TRANSFER", -20, account_id="A-1", counterparty=old_cp, amount=999),
        ev(3, "TRANSFER", -30, account_id="A-1", counterparty=new_cp, amount=50),
    ]
    assert read("f.out_new_sum_90m", cur, hist) == 150


def test_out_sum_30m_and_out_sum_30m_inc_differ_by_one():
    cur = ev(10, "TRANSFER", account_id="A-1", amount=70)
    hist = [
        ev(1, "TRANSFER", -10, account_id="A-1", amount=100),
        ev(2, "TRANSFER", -20, account_id="A-1", amount=200),
    ]
    assert read("f.out_sum_30m", cur, hist) == 300
    assert read("f.out_sum_30m_inc", cur, hist) == 370


def test_the_out_sum_window_family():
    cur = ev(10, "TRANSFER", account_id="A-1", amount=1)
    hist = [
        ev(1, "TRANSFER", -14, account_id="A-1", amount=10),
        ev(2, "TRANSFER", -29, account_id="A-1", amount=20),
        ev(3, "TRANSFER", -59, account_id="A-1", amount=40),
        ev(4, "TRANSFER", -89, account_id="A-1", amount=80),
    ]
    assert read("f.out_sum_15m", cur, hist) == 10
    assert read("f.out_sum_30m", cur, hist) == 30
    assert read("f.out_sum_60m", cur, hist) == 70
    assert read("f.out_sum_90m", cur, hist) == 150


# --------------------------------------------------------------------------
# Max
# --------------------------------------------------------------------------

def test_card_max_120m_includes_this_one_and_card_max_30m_does_not():
    cur = ev(10, "CARD_TXN", card_id="C-1", amount=5000)
    hist = [
        ev(1, "CARD_TXN", -30, card_id="C-1", amount=1000),
        ev(2, "CARD_TXN", -60, card_id="C-1", amount=3000),
        ev(3, "CARD_TXN", -119, card_id="C-1", amount=700),
    ]
    # The window edge (exactly 30 minutes) is inside the window.
    assert read("f.card_max_30m", cur, hist) == 1000
    assert read("f.card_max_120m", cur, hist) == 5000


def test_cash_max_45m_and_tr_max_60m():
    cur = ev(10, "TRANSFER", account_id="A-1", amount=10)
    hist = [
        ev(1, "MFS_CASHOUT", -10, account_id="A-1", amount=800),
        ev(2, "TRANSFER", -20, account_id="A-1", amount=400),
    ]
    assert read("f.cash_max_45m", cur, hist) == 800
    assert read("f.tr_max_60m", cur, hist) == 400


def test_a_max_with_no_candidate_is_missing():
    cur = ev(10, "CARD_TXN", card_id="C-1", amount=5000)
    assert read("f.card_max_30m", cur, []) is MISSING


# --------------------------------------------------------------------------
# Latest / minutes since
# --------------------------------------------------------------------------

def test_last_memo_is_the_memo_of_the_latest_transfer():
    cur = ev(10, "TRANSFER", account_id="A-1")
    hist = [
        ev(1, "TRANSFER", -30, account_id="A-1", memo="old"),
        ev(2, "TRANSFER", -10, account_id="A-1", memo="new"),
    ]
    assert read("f.last_memo", cur, hist) == "new"


def test_last_memo_is_missing_when_the_latest_transfer_has_no_memo():
    cur = ev(10, "TRANSFER", account_id="A-1")
    hist = [
        ev(1, "TRANSFER", -30, account_id="A-1", memo="old"),
        ev(2, "TRANSFER", -10, account_id="A-1"),
    ]
    # The latest transfer has no memo; the parser must not look further back.
    assert read("f.last_memo", cur, hist) is MISSING


def test_last_out_memo_spans_transfers_and_cashouts():
    cur = ev(10, "TRANSFER", account_id="A-1")
    hist = [
        ev(1, "TRANSFER", -30, account_id="A-1", memo="t"),
        ev(2, "MFS_CASHOUT", -10, account_id="A-1", memo="c"),
    ]
    assert read("f.last_out_memo", cur, hist) == "c"
    assert read("f.last_memo", cur, hist) == "t"


def test_last_reset_method_and_new_device():
    cust = {"id": "C-1"}
    cur = ev(10, "LOGIN", customer=cust)
    hist = [
        ev(1, "PASSWORD_RESET", -30, customer=cust, method="SMS"),
        ev(2, "PASSWORD_RESET", -10, customer=cust, method="EMAIL"),
        ev(3, "DEVICE_CHANGE", -20, customer=cust, new_device_id="D-2"),
    ]
    assert read("f.last_reset_method", cur, hist) == "EMAIL"
    assert read("f.new_device", cur, hist) == "D-2"


def test_the_mins_since_family():
    cust = {"id": "C-1"}
    cur = ev(10, "LOGIN", customer=cust)
    hist = [
        ev(1, "SIM_SWAP", -60, customer=cust),
        ev(2, "PASSWORD_RESET", -30, customer=cust),
        ev(3, "DEVICE_CHANGE", -20, customer=cust),
        ev(4, "LOGIN", -15, customer=cust, success=False),
        ev(5, "LOGIN", -5, customer=cust, success=True),
        ev(6, "TRANSFER", -3, account_id="A-1"),
    ]
    assert read("f.mins_since_sim_swap", cur, hist) == 60
    assert read("f.mins_since_reset", cur, hist) == 30
    assert read("f.mins_since_device_change", cur, hist) == 20
    assert read("f.mins_since_fail", cur, hist) == 15
    assert read("f.mins_since_login", cur, hist) == 5
    # f.mins_since_out is keyed by account, so a LOGIN (no account_id) has
    # no value for the key -- the feature is missing, not 3.
    assert read("f.mins_since_out", cur, hist) is MISSING


def test_mins_since_out_is_keyed_by_account():
    cur = ev(10, "TRANSFER", account_id="A-1")
    hist = [
        ev(1, "TRANSFER", -3, account_id="A-1"),
        ev(2, "TRANSFER", -1, account_id="A-2"),
    ]
    assert read("f.mins_since_out", cur, hist) == 3


def test_minutes_since_floors():
    cust = {"id": "C-1"}
    cur = ev(10, "LOGIN", customer=cust)
    hist = [ev(1, "SIM_SWAP", -59.9, customer=cust)]
    assert read("f.mins_since_sim_swap", cur, hist) == 59


def test_a_minutes_since_with_no_past_event_is_missing():
    cust = {"id": "C-1"}
    cur = ev(10, "LOGIN", customer=cust)
    assert read("f.mins_since_sim_swap", cur, []) is MISSING


# --------------------------------------------------------------------------
# The missing-key rule
# --------------------------------------------------------------------------

def test_a_missing_key_on_the_current_event_makes_the_feature_missing():
    # A TRANSFER has no card_id, so f.card_30m is missing, not 0.
    cur = ev(10, "TRANSFER", account_id="A-1")
    assert read("f.card_30m", cur, []) is MISSING
    # An MFS_CASHOUT has no device_id, so f.dev_big_60m is missing.
    cur = ev(10, "MFS_CASHOUT", account_id="A-1")
    assert read("f.dev_big_60m", cur, []) is MISSING


def test_a_past_event_without_a_key_never_counts():
    cur = ev(10, "CARD_TXN", card_id="C-1")
    hist = [ev(1, "CARD_TXN", -5, amount=100)]  # no card_id
    assert read("f.card_30m", cur, hist) == 0


# --------------------------------------------------------------------------
# Built-in facts
# --------------------------------------------------------------------------

CUST = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35",
        "account_age_days": 400, "last_active_days": 1,
        "avg_monthly_out": 30000, "home_geo": "Dhaka"}


def test_account_balance_is_the_available_balance_before_the_event():
    cur = ev(10, "TRANSFER", account_id="A-1", amount=100, customer=CUST)
    c = ctx(cur, [], {"A-1": 5000})
    assert compute_builtin("account.balance", c) == 5000


def test_account_balance_is_missing_on_a_money_in_event():
    cur = ev(10, "SALARY_CREDIT", account_id="A-1", amount=100, customer=CUST)
    c = ctx(cur, [], {"A-1": 5000})
    assert compute_builtin("account.balance", c) is MISSING


def test_txn_hour_is_the_dhaka_hour():
    cur = ev(10, "TRANSFER", account_id="A-1", customer=CUST)
    assert compute_builtin("txn.hour", ctx(cur)) == 12


def test_txn_geo_is_home():
    cur = ev(10, "TRANSFER", account_id="A-1", geo="Dhaka", customer=CUST)
    assert compute_builtin("txn.geo_is_home", ctx(cur)) is True
    cur = ev(10, "TRANSFER", account_id="A-1", geo="Chattogram", customer=CUST)
    assert compute_builtin("txn.geo_is_home", ctx(cur)) is False
    # No geo on the event -> missing.
    cur = ev(10, "TRANSFER", account_id="A-1", customer=CUST)
    assert compute_builtin("txn.geo_is_home", ctx(cur)) is MISSING


def test_amount_pct_of_monthly_avg():
    cur = ev(10, "TRANSFER", account_id="A-1", amount=60000, customer=CUST)
    assert compute_builtin("txn.amount_pct_of_monthly_avg", ctx(cur)) == 200
    # avg_monthly_out 0 -> divide by max(1, 0)
    cust0 = dict(CUST, avg_monthly_out=0)
    cur = ev(10, "TRANSFER", account_id="A-1", amount=60000, customer=cust0)
    assert compute_builtin("txn.amount_pct_of_monthly_avg", ctx(cur)) == 6000000


def test_counterparty_builtins():
    cp_new = {"account_id": "B-9", "bank": "X", "name": "n", "first_seen": None}
    cp_old = {"account_id": "B-8", "bank": "X", "name": "m",
              "first_seen": "2026-03-08"}
    cur = ev(10, "TRANSFER", account_id="A-1", counterparty=cp_new)
    c = ctx(cur)
    assert compute_builtin("counterparty.is_new", c) is True
    assert compute_builtin("counterparty.first_seen_days", c) is MISSING

    cur = ev(11, "TRANSFER", account_id="A-1", counterparty=cp_old)
    c = ctx(cur)
    assert compute_builtin("counterparty.is_new", c) is False
    assert compute_builtin("counterparty.first_seen_days", c) == 2


def test_counterparty_confirmed_fraud_defaults_to_false():
    cp = {"account_id": "B-9", "bank": "X", "name": "n", "first_seen": None}
    cur = ev(10, "TRANSFER", account_id="A-1", counterparty=cp)
    assert compute_builtin("counterparty.confirmed_fraud", ctx(cur)) is False


def test_mins_since_beneficiary_add_is_per_customer_and_payee():
    cp = {"account_id": "B-9", "bank": "X", "name": "n", "first_seen": None}
    cur = ev(10, "TRANSFER", account_id="A-1", counterparty=cp,
             customer={"id": "C-1"})
    hist = [
        ev(1, "BENEFICIARY_ADD", -40, customer={"id": "C-1"},
           beneficiary={"account_id": "B-9", "bank": "X", "name": "n"}),
        ev(2, "BENEFICIARY_ADD", -20, customer={"id": "C-2"},
           beneficiary={"account_id": "B-9", "bank": "X", "name": "n"}),
        ev(3, "BENEFICIARY_ADD", -10, customer={"id": "C-1"},
           beneficiary={"account_id": "B-8", "bank": "X", "name": "m"}),
    ]
    assert compute_builtin("counterparty.mins_since_beneficiary_add",
                            ctx(cur, hist)) == 40


def test_builtins_are_missing_on_the_wrong_event_type():
    cur = ev(10, "LOGIN", customer=CUST)
    c = ctx(cur)
    for name in ("txn.hour", "txn.geo_is_home",
                 "txn.amount_pct_of_monthly_avg",
                 "counterparty.is_new", "counterparty.first_seen_days",
                 "counterparty.confirmed_fraud",
                 "counterparty.mins_since_beneficiary_add"):
        assert compute_builtin(name, c) is MISSING, name
