"""The hybrid compiler, end to end through the HTTP service.

Two things are guarded here:

* with no API key the service must behave **exactly** as it did before the
  LLM compiler existed -- the Night 0 replay is the regression test;
* with the LLM in the loop the same night must still produce the same graded
  answers, and a ruleset that neither backend can compile must still fail
  with a 422 while the previous ruleset stays in force.

No test here touches the network: the Gemini client is injected.
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from app import engine
from app.compiler import _BACKEND, _CACHE
from app.llm import GeminiCompiler, LLMConfig
from tests.conftest import load_night0
from tests.test_hybrid_compiler import (
    FakeClient,
    gemini_ok,
)
from tests.test_night0 import GRADED_FIELDS, replay

NIGHT0 = load_night0()


@pytest.fixture(autouse=True)
def _clear_caches():
    """The compiler's caches are process-wide; every test starts clean, so
    a rule compiled by an earlier test never hides the compiler under test."""
    _CACHE.clear()
    _BACKEND.clear()
    yield
    _CACHE.clear()
    _BACKEND.clear()


# --------------------------------------------------------------------------
# The three rules of Night 0 and their official compiled forms
# --------------------------------------------------------------------------

WHEN_R1 = {
    "all": [
        {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
        {"fact": "counterparty.is_new", "op": "eq", "value": True},
        {
            "any": [
                {"fact": "event.amount", "op": "gte", "value": 50000},
                {"fact": "f.out_count_10m", "op": "gte", "value": 1},
            ]
        },
    ]
}

WHEN_R3 = {
    "all": [
        {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
        {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
    ]
}

# The official compiled form of every enabled rule in Night 0, keyed by a
# fragment of its text.  The two R-ATO-02 texts compile to the same rule.
OFFICIAL = {
    "SIM was swapped 60 minutes ago or less, and it's a transfer": {
        "when": WHEN_R1,
        "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER",
                 "freeze": True},
        "stop": True,
    },
    "three things come together": {
        "when": WHEN_R1,
        "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER",
                 "freeze": True},
        "stop": True,
    },
    "failed to log in 2 or more times": {
        "when": WHEN_R3,
        "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER",
                 "freeze": False},
        "stop": False,
    },
}


def _official_for(text: str) -> dict:
    """The official compiled form of a Night 0 rule text."""
    for fragment, compiled in OFFICIAL.items():
        if fragment in text:
            return compiled
    raise AssertionError("no official rule for %r" % (text,))


class AnsweringClient(FakeClient):
    """Answers each call with the official JSON for the rule that was asked
    about, so the test does not depend on the order of the calls."""

    def __init__(self, answer_for=None):
        super().__init__()
        self.answer_for = answer_for or _official_for
        self.asked = []

    async def post(self, url, headers=None, json=None, timeout=None):
        self.calls.append({
            "url": url,
            "headers": headers,
            "json": json,
            "timeout": timeout,
        })
        self.live += 1
        self.max_live = max(self.max_live, self.live)
        try:
            await asyncio.sleep(0)
            text = _rule_text_of(json)
            self.asked.append(text)
            if text is None:
                raise RuntimeError("no rule text in the request")
            return type(
                "R",
                (),
                {"json": staticmethod(lambda: gemini_ok(self.answer_for(text)))},
            )()
        finally:
            self.live -= 1


def _rule_text_of(body) -> str:
    """Pull the rule text out of a Gemini request body."""
    try:
        parts = body["contents"][0]["parts"]
        text = parts[0]["text"]
    except Exception:
        return None
    # The user message holds the rule text after its preamble, and the repair
    # hint (on the second attempt) after the rule text.
    marker = "RULE TEXT:\n"
    if marker not in text:
        return None
    text = text.split(marker, 1)[1]
    for tail in ("\nYour previous answer was rejected:",):
        if tail in text:
            text = text.split(tail, 1)[0]
    return text.strip()


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def make_compiler(client=None, **over):
    cfg_over = {
        "api_key": "test-key",
        "model": "test-model",
        "mode": "hybrid",
        "per_call_timeout_s": 5.0,
        "ruleset_timeout_s": 10.0,
        "max_attempts": 2,
    }
    cfg_over.update(over)
    client = client if client is not None else FakeClient()
    return GeminiCompiler(LLMConfig(**cfg_over), client=client), client


@pytest.fixture
def app_client():
    from app.main import app

    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://testserver")


@pytest.fixture
def use_compiler():
    """Install a compiler for the duration of a test."""
    def _install(compiler):
        engine.set_compiler(compiler)

    yield _install

    engine.set_compiler(None)


_NIGHT_SEQ = [0]


def _fresh_night():
    """A copy of Night 0 with a fresh session id.

    The service's session registry is process-wide, so a session id that was
    used by an earlier test would already hold this night's results and the
    replay would answer from the store instead of running the pipeline.
    """
    _NIGHT_SEQ[0] += 1
    tag = "HYB%d-" % _NIGHT_SEQ[0]
    night = json.loads(json.dumps(NIGHT0))
    for delivery in night["deliveries"]:
        delivery["event"]["session_id"] = tag + delivery["event"]["session_id"]
    return night


# --------------------------------------------------------------------------
# 1. With no API key, nothing changes
# --------------------------------------------------------------------------

def test_the_night_replays_identically_without_an_api_key(app_client, use_compiler):
    """The regression guard: with no key the LLM stage is skipped entirely
    and the service behaves exactly as it did before."""
    use_compiler(make_compiler(api_key="")[0])

    async def run():
        async with app_client as client:
            await replay(client, _fresh_night())

    asyncio.run(run())


def test_the_parser_only_mode_replays_identically(app_client, use_compiler):
    """The emergency switch reproduces today's service byte for byte."""
    use_compiler(make_compiler(mode="parser")[0])

    async def run():
        async with app_client as client:
            await replay(client, _fresh_night())

    asyncio.run(run())


# --------------------------------------------------------------------------
# 2. With the LLM in the loop, the answers are the same
# --------------------------------------------------------------------------

def test_the_night_replays_identically_with_the_llm(app_client, use_compiler):
    """The LLM compiles the official rules to the official JSON, so the night
    produces exactly the same graded answers."""
    compiler, _ = make_compiler(AnsweringClient())
    use_compiler(compiler)

    async def run():
        async with app_client as client:
            await replay(client, _fresh_night())

    asyncio.run(run())


def test_the_llm_is_actually_used_for_the_night(app_client, use_compiler):
    """The night above must really have gone through the model: every one of
    the three enabled rules was compiled by the LLM, not by the parser."""
    compiler, fake = make_compiler(AnsweringClient())
    use_compiler(compiler)

    async def run():
        async with app_client as client:
            await replay(client, _fresh_night())

    asyncio.run(run())

    # All three rules were sent to the model.
    assert len(fake.asked) == 3, fake.asked
    # And all three came back as the LLM's work, not the parser's.
    assert set(_BACKEND.values()) == {"llm"}, _BACKEND


# --------------------------------------------------------------------------
# 3. The ruleset fallback, end to end
# --------------------------------------------------------------------------

def _ruleset(*rules):
    return {
        "version": "R-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": list(rules),
    }


def _start_event(session_id, rules, seq=1):
    return {
        "session_id": session_id,
        "seq": seq,
        "received_at": "2026-12-10T22:30:00+06:00",
        "ts": "2026-12-10T22:30:00+06:00",
        "type": "SESSION_START",
        "config": {
            "night_start": "2026-12-10T22:30:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 1500,
            "accounts": [
                {"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
            ],
            "rules": rules,
        },
    }


def _transfer(seq, amount=1000, session_id="S-RU"):
    return {
        "session_id": session_id,
        "seq": seq,
        "received_at": "2026-12-10T22:31:00+06:00",
        "ts": "2026-12-10T22:31:00+06:00",
        "type": "TRANSFER",
        "customer": {
            "id": "C-1",
            "segment": "SALARIED",
            "age_band": "26-35",
            "account_age_days": 400,
            "last_active_days": 1,
            "avg_monthly_out": 30000,
            "home_geo": "Dhaka",
        },
        "account_id": "A-1",
        "amount": amount,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": "B-9",
            "bank": "Bank X",
            "name": "Someone",
            "first_seen": None,
        },
    }


GOOD_RULE = {
    "id": "R-GOOD",
    "priority": 10,
    "enabled": True,
    "text": "If the amount is 50000 or more, decline it as card testing and "
            "keep checking the rest.",
}
GOOD_COMPILED = {
    "when": {"fact": "event.amount", "op": "gte", "value": 50000},
    "then": {"decision": "DECLINE", "reason": "CARD_TESTING", "freeze": False},
    "stop": False,
}

# A rule the parser cannot compile either ("over" is not the desk's wording).
BAD_RULE = {
    "id": "R-BAD",
    "priority": 10,
    "enabled": True,
    "text": "If the amount is over 50000, decline it as card testing and "
            "keep checking the rest.",
}


def _garbage_client():
    """A client whose model answers are all invalid, so the parser has to
    take over."""
    return FakeClient([
        {"candidates": [{"content": {"parts": [{"text": "not json"}]}}]},
        {"candidates": [{"content": {"parts": [{"text": "not json"}]}}]},
    ])


def test_a_rules_update_the_llm_fails_but_the_parser_can_compile(app_client,
                                                                 use_compiler):
    """The fallback, end to end: the model fails twice, the parser answers,
    and the update is accepted (200, not 422)."""
    compiler, _ = make_compiler(_garbage_client())
    use_compiler(compiler)

    async def run():
        async with app_client as client:
            r1 = await client.post("/decide", json=_start_event(
                "S-FB-%d" % _NIGHT_SEQ[0], _ruleset(GOOD_RULE)))
            assert r1.status_code == 200, r1.text

            r2 = await client.post("/decide", json={
                "session_id": "S-FB-%d" % _NIGHT_SEQ[0],
                "seq": 2,
                "received_at": "2026-12-10T22:32:00+06:00",
                "ts": "2026-12-10T22:32:00+06:00",
                "type": "RULES_UPDATE",
                "rules": _ruleset(GOOD_RULE),
            })
            assert r2.status_code == 200, r2.text

    asyncio.run(run())


def test_a_rules_update_that_no_compiler_can_compile_keeps_the_old_rules(
    app_client, use_compiler
):
    """The last resort is still a 422, and the ruleset that was already
    running stays in force."""
    compiler, _ = make_compiler(_garbage_client())
    use_compiler(compiler)

    async def run():
        async with app_client as client:
            r1 = await client.post("/decide", json=_start_event(
                "S-BAD-%d" % _NIGHT_SEQ[0], _ruleset(GOOD_RULE)))
            assert r1.status_code == 200, r1.text

            r2 = await client.post("/decide", json={
                "session_id": "S-BAD-%d" % _NIGHT_SEQ[0],
                "seq": 2,
                "received_at": "2026-12-10T22:32:00+06:00",
                "ts": "2026-12-10T22:32:00+06:00",
                "type": "RULES_UPDATE",
                "rules": _ruleset(BAD_RULE),
            })
            assert r2.status_code == 422, r2.text
            assert r2.json() == {"error": "COMPILATION_FAILED"}

            # The previous ruleset is still in force: a transfer of 60000
            # still hits R-GOOD and is declined as card testing.
            r3 = await client.post("/decide", json=_transfer(
                3, amount=60000, session_id="S-BAD-%d" % _NIGHT_SEQ[0]))
            assert r3.status_code == 200, r3.text
            body = r3.json()
            assert body["decision"] == "DECLINE", body
            assert body["matched_rules"] == ["R-GOOD"], body
            assert body["reason_codes"] == ["CARD_TESTING"], body

    asyncio.run(run())


def test_the_llm_decides_the_night(app_client, use_compiler):
    """The LLM's answer is what the engine evaluates."""
    compiler, _ = make_compiler(FakeClient([gemini_ok(GOOD_COMPILED)]))
    use_compiler(compiler)

    async def run():
        async with app_client as client:
            r1 = await client.post("/decide", json=_start_event(
                "S-LLM-%d" % _NIGHT_SEQ[0], _ruleset(GOOD_RULE)))
            assert r1.status_code == 200, r1.text

            r2 = await client.post("/decide", json=_transfer(
                2, amount=60000, session_id="S-LLM-%d" % _NIGHT_SEQ[0]))
            assert r2.status_code == 200, r2.text
            body = r2.json()
            assert body["decision"] == "DECLINE", body
            assert body["matched_rules"] == ["R-GOOD"], body
            assert body["reason_codes"] == ["CARD_TESTING"], body

    asyncio.run(run())


def test_a_failed_session_start_leaves_the_night_on_default_only(
    app_client, use_compiler
):
    """A SESSION_START whose rules cannot be compiled is a 422, and the night
    runs on the default decision."""
    compiler, _ = make_compiler(_garbage_client())
    use_compiler(compiler)

    async def run():
        async with app_client as client:
            r1 = await client.post("/decide", json=_start_event(
                "S-DFL-%d" % _NIGHT_SEQ[0], _ruleset(BAD_RULE)))
            assert r1.status_code == 422, r1.text
            assert r1.json() == {"error": "COMPILATION_FAILED"}

            # The default decision applies: APPROVE.
            r2 = await client.post("/decide", json=_transfer(
                2, amount=60000, session_id="S-DFL-%d" % _NIGHT_SEQ[0]))
            assert r2.status_code == 200, r2.text
            body = r2.json()
            assert body["decision"] == "APPROVE", body
            assert body["matched_rules"] == [], body

    asyncio.run(run())


def test_a_duplicate_of_a_failed_compile_returns_the_same_422(
    app_client, use_compiler
):
    """A 422 uses up its seq and is stored: a duplicate returns it again."""
    compiler, _ = make_compiler(_garbage_client())
    use_compiler(compiler)

    start = _start_event("S-DUP-%d" % _NIGHT_SEQ[0], _ruleset(BAD_RULE))

    async def run():
        async with app_client as client:
            r1 = await client.post("/decide", json=start)
            assert r1.status_code == 422, r1.text
            r2 = await client.post("/decide", json=start)
            assert r2.status_code == 422, r2.text
            assert r2.json() == {"error": "COMPILATION_FAILED"}

    asyncio.run(run())
