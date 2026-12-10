"""The Night 0 replay.

Replays ``Night_Watch_Night_0.json`` exactly as the file describes: ``seq``
waves are sent one at a time (waiting for each reply), ``ooo`` waves are sent
in the order given by ``waves[i]["order"]``, at most 100 ms apart, without
waiting for the previous reply.

The same harness runs against a deployed URL when ``NIGHT_WATCH_BASE_URL`` is
set in the environment.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import httpx
import pytest

from tests.conftest import load_night0

ROOT = Path(__file__).resolve().parent.parent
NIGHT0 = load_night0()

GRADED_FIELDS = [
    "decision",
    "reason_codes",
    "matched_rules",
    "actions",
    "balance_after",
    "error",
]


def check(delivery, status, body):
    seq = delivery["event"]["seq"]
    expected = delivery["body"]

    assert status == delivery["status"], (
        f"seq {seq}: status {status} != {delivery['status']} (body={body!r})"
    )

    for field in GRADED_FIELDS:
        if field not in expected:
            continue
        assert body.get(field) == expected[field], (
            f"seq {seq}: {field} {body.get(field)!r} != {expected[field]!r}"
        )

    if "facts" in expected:
        got = body.get("facts", {})
        assert set(got) == set(expected["facts"]), (
            f"seq {seq}: facts key set {sorted(got)} != {sorted(expected['facts'])}"
        )
        for key, value in expected["facts"].items():
            assert got[key] == value, (
                f"seq {seq}: facts[{key}] {got[key]!r} != {value!r}"
            )
        assert "event.amount" not in got, f"seq {seq}: event.* leaked into facts"


async def replay(client, night) -> None:
    deliveries = night["deliveries"]
    by_seq = {d["event"]["seq"]: d for d in deliveries}

    i = 0
    while i < len(deliveries):
        delivery = deliveries[i]
        if delivery["wave"] == "ooo":
            group = []
            while i < len(deliveries) and deliveries[i]["wave"] == "ooo":
                group.append(deliveries[i])
                i += 1
            order = None
            for wave in night.get("waves", []):
                if wave.get("kind") != "ooo":
                    continue
                if sorted(wave["order"]) == sorted(
                    x["event"]["seq"] for x in group
                ):
                    order = wave["order"]
            assert order is not None, "ooo wave without a matching order"

            tasks = []
            for k, seq in enumerate(order):
                if k:
                    await asyncio.sleep(0.05)  # 50 ms < 100 ms
                tasks.append(
                    asyncio.create_task(
                        client.post("/decide", json=by_seq[seq]["event"])
                    )
                )
            responses = await asyncio.gather(*tasks)
            for seq, response in zip(order, responses):
                check(by_seq[seq], response.status_code, response.json())
        else:
            response = await client.post("/decide", json=delivery["event"])
            check(delivery, response.status_code, response.json())
            i += 1


@pytest.fixture
def app_client():
    """An async httpx client bound to the ASGI app."""
    import httpx

    from app.main import app

    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://testserver")


def test_night0_local(app_client):
    async def run():
        async with app_client as client:
            await replay(client, NIGHT0)

    asyncio.run(run())


def test_night0_taka_invariant(app_client):
    """The saved reference is -22500 = -1.5 x 15000 (a legitimate payment held)."""
    deliveries = {d["event"]["seq"]: d for d in NIGHT0["deliveries"]}
    transfer = deliveries[6]
    assert transfer["event"]["type"] == "TRANSFER"
    assert transfer["event"]["amount"] == 15000
    assert transfer["body"]["decision"] == "HOLD"
    assert NIGHT0["saved_reference"] == -1.5 * 15000


def test_night0_deployed():
    base = os.environ.get("NIGHT_WATCH_BASE_URL")
    if not base:
        pytest.skip("NIGHT_WATCH_BASE_URL is not set")

    async def run():
        async with httpx.AsyncClient(base_url=base, timeout=30.0) as client:
            await replay(client, NIGHT0)

    asyncio.run(run())
