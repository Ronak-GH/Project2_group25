"""
MUST-PASS: a retried or repeated request never creates a second refund.

These tests start the real payment MCP server as a separate process (stdio), exactly as the
agent does, and attack it with retries, duplicates, lost responses and simultaneous calls.
Run:  pytest -q tests/test_idempotency.py
"""
import asyncio
import os
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agent.mcp_tools import MCPServerConnection, ToolCallError  # noqa: E402

KEY = "ORD-5001|damaged|test-key-0001"


@pytest.fixture()
def db(tmp_path, monkeypatch):
    path = tmp_path / "payments.db"
    monkeypatch.setenv("PAYMENTS_DB", str(path))
    return path


def refund_rows(path, order_id):
    with sqlite3.connect(path) as con:
        return con.execute("SELECT refund_id, amount FROM refunds WHERE order_id=?", (order_id,)).fetchall()


def run(coro):
    return asyncio.run(coro)


def test_same_key_twice_creates_one_refund(db):
    async def go():
        async with MCPServerConnection("payments") as pay:
            first = await pay.call("create_refund", order_id="ORD-5001", amount=1548, reason="damaged", idempotency_key=KEY)
            second = await pay.call("create_refund", order_id="ORD-5001", amount=1548, reason="damaged", idempotency_key=KEY)
            return first, second
    first, second = run(go())
    assert first["ok"] and not first["replayed"]
    assert second["ok"] and second["replayed"] and second["refund_id"] == first["refund_id"]
    assert len(refund_rows(db, "ORD-5001")) == 1


def test_retry_after_lost_response_returns_existing_refund(db, monkeypatch):
    monkeypatch.setenv("PAYMENT_SIMULATE_LOST_RESPONSE", "1")

    async def go():
        async with MCPServerConnection("payments") as pay:
            with pytest.raises(ToolCallError, match="timeout"):
                await pay.call("create_refund", order_id="ORD-5001", amount=1548, reason="damaged", idempotency_key=KEY)
            return await pay.call("create_refund", order_id="ORD-5001", amount=1548, reason="damaged", idempotency_key=KEY)
    retry = run(go())
    assert retry["ok"] and retry["replayed"]           # the first attempt DID pay; the retry just learns about it
    assert len(refund_rows(db, "ORD-5001")) == 1


def test_simultaneous_duplicates_create_one_refund(db):
    async def one():
        async with MCPServerConnection("payments") as pay:
            return await pay.call("create_refund", order_id="ORD-5001", amount=1548, reason="damaged", idempotency_key=KEY)

    async def go():                            # seed the DB once before the race
        async with MCPServerConnection("payments") as pay:
            await pay.call("get_payment", order_id="ORD-5001")
        return await asyncio.gather(*[one() for _ in range(5)])
    results = run(go())
    assert all(r["ok"] for r in results)
    assert len({r["refund_id"] for r in results}) == 1
    assert sum(not r["replayed"] for r in results) == 1
    assert len(refund_rows(db, "ORD-5001")) == 1


def test_new_key_cannot_refund_more_than_was_paid(db):
    async def go():
        async with MCPServerConnection("payments") as pay:
            a = await pay.call("create_refund", order_id="ORD-5001", amount=1548, reason="damaged", idempotency_key=KEY)
            b = await pay.call("create_refund", order_id="ORD-5001", amount=1548, reason="damaged",
                               idempotency_key="ORD-5001|damaged|a-different-key")
            return a, b
    a, b = run(go())
    assert a["ok"] and not b["ok"] and "exceeds refundable" in b["error"]
    assert len(refund_rows(db, "ORD-5001")) == 1


def test_same_key_with_different_amount_is_refused(db):
    async def go():
        async with MCPServerConnection("payments") as pay:
            await pay.call("create_refund", order_id="ORD-5001", amount=500, reason="damaged", idempotency_key=KEY)
            return await pay.call("create_refund", order_id="ORD-5001", amount=900, reason="damaged", idempotency_key=KEY)
    r = run(go())
    assert not r["ok"] and "different request" in r["error"]
    assert len(refund_rows(db, "ORD-5001")) == 1


def test_already_refunded_order_has_nothing_refundable(db):
    async def go():
        async with MCPServerConnection("payments") as pay:
            return await pay.call("get_payment", order_id="ORD-5019")
    s = run(go())
    assert s["refunded_total"] == 1398 and s["refundable"] == 0
