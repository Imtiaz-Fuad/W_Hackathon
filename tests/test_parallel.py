"""Parallelism: many sessions at once, with 30-way bursts.

The grader runs several nights in parallel and hits one account with bursts
of ~30 requests.  These tests assert that the service stays correct under
that load: no overspend, no negative balance, no cross-session leakage and
every request answered well inside the 8-second limit.
"""

from __future__ import annotations

import asyncio
import time
from typing import List

import httpx
import pytest

from app.main import app, registry


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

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

BURST = 30


def accounts(balance: int = 100000) -> list:
    return [
        {"account_id": "ACC1", "customer_id": "C1", "balance": balance},
        {"account_id": "ACC2", "customer_id": "C2", "balance": 0},
    ]


def ruleset(rules=None) -> dict:
    return {
        "version": "R-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": rules or [],
    }


def rule(rid: str, text: str, priority: int = 10) -> dict:
    return {"id": rid, "priority": priority, "enabled": True, "text": text}


def start_event(session_id: str, rules=None, balance: int = 100000) -> dict:
    return {
        "session_id": session_id,
        "seq": 1,
        "type": "SESSION_START",
        "ts": "2026-03-10T12:00:00+06:00",
        "received_at": "2026-03-10T12:00:00+06:00",
        "config": {
            "night_start": "2026-03-10T00:00:00+06:00",
            "night_end": "2026-03-11T00:00:00+06:00",
            "hold_capacity_per_hour": 10,
            "gap_timeout_ms": 1500,
            "accounts": accounts(balance),
            "rules": rules if rules is not None else ruleset(),
        },
    }


def transfer(session_id: str, seq: int, amount: int = 1000,
             account_id: str = "ACC1",
             ts: str = "2026-03-10T12:00:00+06:00") -> dict:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "TRANSFER",
        "ts": ts,
        "received_at": ts,
        "customer": dict(CUSTOMER),
        "account_id": account_id,
        "amount": amount,
        "rail": "NPSB",
        "device_id": "D1",
        "geo": "DHAKA",
        "counterparty": dict(COUNTERPARTY),
    }


@pytest.fixture
def client():
    registry._sessions.clear()
    transport = httpx.ASGITransport(app=app)
    c = httpx.AsyncClient(transport=transport, base_url="http://testserver")
    try:
        yield c
    finally:
        registry._sessions.clear()


async def post(client, event: dict):
    r = await client.post("/decide", json=event)
    return r.status_code, r.json()


# --------------------------------------------------------------------------
# 1. A 30-way burst against one account never overspends.
# --------------------------------------------------------------------------

def test_a_thirty_way_burst_never_overspends(client):
    async def run():
        await post(client, start_event("S1", balance=100000))

        started = time.monotonic()
        results = await asyncio.gather(*[
            post(client, transfer("S1", seq, amount=10000))
            for seq in range(2, 2 + BURST)
        ])
        elapsed = time.monotonic() - started

        assert all(s == 200 for s, _b in results)
        # Well inside the grader's 8-second limit.
        assert elapsed < 8.0

        approved = [b for _s, b in results if b["decision"] == "APPROVE"]
        declined = [b for _s, b in results
                    if b["reason_codes"] == ["INSUFFICIENT_FUNDS"]]
        assert len(approved) == 10
        assert len(approved) + len(declined) == BURST

        # No balance is ever negative.
        assert all(b["balance_after"] >= 0 for _s, b in results)

        session = registry.get("S1")
        assert session.ledger.accounts["ACC1"].balance == 0

    asyncio.run(run())


def test_a_burst_matches_a_sequential_replay(client):
    async def run():
        rules = ruleset([rule("R-HOLD", "If the amount is 5000 or more, hold it for "
                                        "the analysts as card testing and keep "
                                        "checking the rest")])
        await post(client, start_event("S1", rules=rules, balance=100000))
        burst = await asyncio.gather(*[
            post(client, transfer("S1", seq, amount=10000))
            for seq in range(2, 2 + BURST)
        ])

        await post(client, start_event("S2", rules=rules, balance=100000))
        sequential = [
            await post(client, transfer("S2", seq, amount=10000))
            for seq in range(2, 2 + BURST)
        ]

        for (_bs, bb), (ss, sb) in zip(burst, sequential):
            assert bb["decision"] == sb["decision"]
            assert bb["reason_codes"] == sb["reason_codes"]
            assert bb["matched_rules"] == sb["matched_rules"]
            assert bb["balance_after"] == sb["balance_after"]

    asyncio.run(run())


def test_a_burst_never_produces_a_negative_balance(client):
    async def run():
        await post(client, start_event("S1", balance=5000))

        results = await asyncio.gather(*[
            post(client, transfer("S1", seq, amount=1000))
            for seq in range(2, 2 + BURST)
        ])

        assert all(s == 200 for s, _b in results)
        assert all(b["balance_after"] >= 0 for _s, b in results)

        approved = [b for _s, b in results if b["decision"] == "APPROVE"]
        assert len(approved) == 5

        session = registry.get("S1")
        assert session.ledger.accounts["ACC1"].balance == 0

    asyncio.run(run())


# --------------------------------------------------------------------------
# 2. Several nights in parallel stay isolated.
# --------------------------------------------------------------------------

def test_several_nights_in_parallel_stay_isolated(client):
    async def run():
        sessions = ["S%d" % i for i in range(10)]

        async def one(sid: str, index: int) -> None:
            # Each night has its own balance, so a leak would show up.
            balance = 100000 + index * 1000
            await post(client, start_event(sid, balance=balance))
            results = await asyncio.gather(*[
                post(client, transfer(sid, seq, amount=1000))
                for seq in range(2, 2 + BURST)
            ])
            assert all(s == 200 for s, _b in results)
            assert all(b["balance_after"] >= 0 for _s, b in results)

        await asyncio.gather(*[one(sid, i) for i, sid in enumerate(sessions)])

        for index, sid in enumerate(sessions):
            session = registry.get(sid)
            expected = 100000 + index * 1000 - BURST * 1000
            assert session.ledger.accounts["ACC1"].balance == expected, sid

    asyncio.run(run())


def test_a_freeze_in_one_session_does_not_affect_another(client):
    async def run():
        freeze_rules = ruleset([rule(
            "R-FREEZE",
            "If the amount is 1 or more, decline it as an account takeover, "
            "freeze the account, and don't check any further rules",
        )])
        await post(client, start_event("S1", rules=freeze_rules))
        await post(client, start_event("S2"))

        status, body = await post(client, transfer("S1", 2, amount=100))
        assert body["decision"] == "DECLINE"
        assert body["actions"] == [{"type": "FREEZE", "account_id": "ACC1"}]

        status, body = await post(client, transfer("S2", 2, amount=100))
        assert body["decision"] == "APPROVE"

        session = registry.get("S2")
        assert session.ledger.frozen == set()

    asyncio.run(run())


# --------------------------------------------------------------------------
# 3. The whole load stays inside the time limit.
# --------------------------------------------------------------------------

def test_ten_nights_of_bursts_stay_inside_the_time_limit(client):
    async def run():
        sessions = ["S%d" % i for i in range(10)]

        started = time.monotonic()

        async def one(sid: str) -> None:
            await post(client, start_event(sid))
            await asyncio.gather(*[
                post(client, transfer(sid, seq, amount=1000))
                for seq in range(2, 2 + BURST)
            ])

        await asyncio.gather(*[one(sid) for sid in sessions])
        elapsed = time.monotonic() - started

        # 300 requests across 10 nights.
        assert elapsed < 8.0

    asyncio.run(run())


def test_a_burst_with_gaps_stays_inside_the_time_limit(client):
    async def run():
        await post(client, start_event("S1"))

        started = time.monotonic()
        # A burst with a hole in it: the missing seq 5 is given up after the
        # gap timeout, and the rest still answer.
        results = await asyncio.gather(*[
            post(client, transfer("S1", seq, amount=1000))
            for seq in (2, 3, 4, 6, 7, 8)
        ])
        elapsed = time.monotonic() - started

        assert all(s == 200 for s, _b in results)
        assert elapsed < 8.0

        session = registry.get("S1")
        assert session.given_up == {5}

    asyncio.run(run())


# --------------------------------------------------------------------------
# 4. The burst does not corrupt the ordering.
# --------------------------------------------------------------------------

def test_a_burst_is_processed_in_seq_order(client):
    async def run():
        await post(client, start_event("S1", balance=100000))

        # The seqs arrive in a scrambled order.
        seqs = list(range(2, 2 + BURST))
        scrambled = seqs[::2] + seqs[1::2]
        tasks = [asyncio.create_task(post(client, transfer("S1", s, amount=1000)))
                 for s in scrambled]
        results = await asyncio.gather(*tasks)

        by_seq = {}
        for (status, body), s in zip(results, scrambled):
            assert status == 200
            by_seq[s] = body

        # The balance after each event reflects exactly the events before it
        # in seq order.
        expected = 100000
        for s in seqs:
            expected -= 1000
            assert by_seq[s]["balance_after"] == expected, s

    asyncio.run(run())
