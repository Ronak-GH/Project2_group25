"""End-to-end workflow: branch, bounded retry loop, human approval pause/resume, no double refund."""
import asyncio
import os
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["UNDERSTAND_MODE"] = "rules"

from agent.workflow import Services, run_ticket  # noqa: E402

T = lambda tid, cust, msg: {"ticket_id": tid, "customer_id": cust, "received_at": "2026-12-15T10:00", "message": msg}  # noqa: E731
APPROVE = lambda r: {"approved": True, "by": "test"}  # noqa: E731


@pytest.fixture()
def db(tmp_path, monkeypatch):
    path = tmp_path / "payments.db"
    monkeypatch.setenv("PAYMENTS_DB", str(path))
    return path


def refunds(db, oid):
    with sqlite3.connect(db) as con:
        return con.execute("SELECT amount FROM refunds WHERE order_id=?", (oid,)).fetchall()


def run(ticket, approver=APPROVE, env=None):
    async def go():
        async with Services(payment_env=env) as svc:
            return await run_ticket(ticket, svc, approver=approver)
    return asyncio.run(go())


def steps(s):
    return [e["step"] for e in s["audit_events"]]


def test_auto_refund_path(db):
    s = run(T("W1", "C201", "My Bluetooth headphones ORD-5001 arrived with a cracked casing."))
    assert s["decided_action"] == "refund" and s["outcome"] == "refunded" and refunds(db, "ORD-5001") == [(1548,)]
    assert "human_approval" not in steps(s) and "POL-STD-V2 §S2" in s["reply"]


def test_human_approval_pauses_and_resumes(db):
    t = T("W2", "C202", "The mixer grinder in ORD-5002 came damaged.")
    paused = run(t, approver=None)
    assert paused["outcome"] == "awaiting_approval" and paused["approval_request"]["amount"] == 3299
    assert refunds(db, "ORD-5002") == []                                   # nothing paid while waiting
    declined = run(dict(t, ticket_id="W2b"), approver=lambda r: {"approved": False, "by": "test"})
    assert declined["outcome"] == "rejected" and refunds(db, "ORD-5002") == []
    approved = run(dict(t, ticket_id="W2c"))
    assert approved["outcome"] == "refunded" and refunds(db, "ORD-5002") == [(3299,)]


def test_bounded_retry_after_lost_payment_reply(db):
    s = run(T("W3", "C201", "My Bluetooth headphones ORD-5001 arrived with a cracked casing."),
            env={"PAYMENT_SIMULATE_LOST_RESPONSE": "1"})
    events = [e for e in s["audit_events"] if e["step"] == "refund"]
    assert [e["event"] for e in events] == ["attempt_failed", "mcp:create_refund"]
    assert events[1]["replayed"] is True and s["outcome"] == "refunded"
    assert refunds(db, "ORD-5001") == [(1548,)]                            # exactly one refund


def test_repeated_complaint_never_refunds_twice(db):
    msg = "I was charged twice for the canvas shoes, order ORD-5020."
    first, second = run(T("W4", "C205", msg)), run(T("W4-again", "C205", msg))
    assert first["outcome"] == second["outcome"] == "refunded"
    assert first["refund"]["refund_id"] == second["refund"]["refund_id"] and second["refund"]["replayed"]
    assert refunds(db, "ORD-5020") == [(1250,)]


def test_branches_reject_and_escalate(db):
    rej = run(T("W5", "C207", "I changed my mind about the kurta in ORD-5004, refund me."))
    assert rej["outcome"] == "rejected" and "refund" not in steps(rej)
    esc = run(T("W6", "C208", "Please refund order ORD-5002, the mixer grinder is damaged."))
    assert esc["outcome"] == "escalated" and "Mixer" not in esc["reply"]      # never reveals another customer's order
    hum = run(T("W7", "C207", "I want to speak to a human agent, not a bot. ORD-5015"))
    assert hum["outcome"] == "escalated" and steps(hum)[:2] == ["guard_input", "reply"]


def test_not_delivered_goes_through_a2a(db):
    s = run(T("W8", "C204", "I never received my smartwatch, order ORD-5009."))
    a2a = [e for e in s["audit_events"] if e["event"] == "a2a:task"][0]
    assert a2a["task_state"] == "TASK_STATE_COMPLETED" and a2a["status"] == "lost"
    assert s["outcome"] == "refunded" and refunds(db, "ORD-5009") == [(1948,)]
