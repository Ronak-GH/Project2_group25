"""
Payment MCP server: the only place money can move.

Tools
  get_payment(order_id)      READ   captured amount, refunds so far, amount still refundable
  create_refund(...)         WRITE  issues a refund - SAFE TO RETRY

Why create_refund is safe to retry (the assignment's must-pass rule)
  Every call carries an idempotency_key. The key is stored with the refund in a UNIQUE column,
  and the check-then-insert runs inside one locked database transaction. So:
    * same key again              -> the ORIGINAL refund is returned (replayed=True), nothing new
    * same key, different amount  -> refused (a key may only ever mean one request)
    * new key but nothing left    -> refused (can never refund more than was captured)
  The agent derives the key from the order + the reason, NOT from the ticket, so a customer who
  sends the same complaint twice gets the same key too.

Fault injection for the retry demo
  PAYMENT_SIMULATE_LOST_RESPONSE=1 makes the FIRST create_refund for each key commit the refund
  and then fail as if the network dropped the reply. A retry with the same key must return the
  refund that already exists, which is exactly the dangerous case idempotency protects against.

Run on its own (stdio transport):  python servers/payment_server.py
"""
import json
import os
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

ROOT = Path(__file__).resolve().parent.parent
SEED = ROOT / "data" / "payments.json"

mcp = MCPServer("payment-server")


def db_path() -> Path:
    return Path(os.environ.get("PAYMENTS_DB", ROOT / "data" / "payments.db"))


def connect() -> sqlite3.Connection:
    """Open the database, creating and seeding it on first use."""
    path = db_path()
    fresh = not path.exists()
    con = sqlite3.connect(path, timeout=10, isolation_level=None)   # we manage transactions ourselves
    con.row_factory = sqlite3.Row
    if fresh:
        init_db(con)
    return con


def init_db(con: sqlite3.Connection) -> None:
    con.executescript("""
        CREATE TABLE IF NOT EXISTS captures (capture_id TEXT PRIMARY KEY, order_id TEXT, amount INTEGER, at TEXT);
        CREATE TABLE IF NOT EXISTS refunds  (refund_id TEXT PRIMARY KEY, order_id TEXT, amount INTEGER,
                                             reason TEXT, idempotency_key TEXT UNIQUE NOT NULL,
                                             status TEXT, created_at TEXT);
        CREATE TABLE IF NOT EXISTS lost_responses (idempotency_key TEXT PRIMARY KEY);
    """)
    seed = {k: v for k, v in json.loads(SEED.read_text(encoding="utf-8")).items() if not k.startswith("_")}
    for oid, p in seed.items():
        for c in p["captures"]:
            con.execute("INSERT INTO captures VALUES (?,?,?,?)", (c["capture_id"], oid, c["amount"], c["at"]))
        for r in p["refunds"]:
            con.execute("INSERT INTO refunds VALUES (?,?,?,?,?,?,?)", (r["refund_id"], oid, r["amount"], r["reason"],
                                                                      r["idempotency_key"], r["status"], r["created_at"]))


def reset_db() -> None:
    """Delete and re-seed the database (used by tests and the demo)."""
    db_path().unlink(missing_ok=True)
    connect().close()


def _summary(con: sqlite3.Connection, oid: str) -> dict:
    caps = [dict(r) for r in con.execute("SELECT capture_id, amount, at FROM captures WHERE order_id=?", (oid,))]
    refs = [dict(r) for r in con.execute("SELECT refund_id, amount, reason, status, created_at FROM refunds "
                                         "WHERE order_id=? ORDER BY created_at", (oid,))]
    captured, refunded = sum(c["amount"] for c in caps), sum(r["amount"] for r in refs)
    return {"order_id": oid, "found": bool(caps), "captures": caps, "captured_total": captured,
            "refunds": refs, "refunded_total": refunded, "refundable": captured - refunded}


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False))
def get_payment(order_id: str) -> dict:
    """Payment summary for an order: each capture (charge), refunds already issued, and how much
    is still refundable. Two captures for one order means the customer was charged twice."""
    with closing(connect()) as con:
        return _summary(con, order_id.strip().upper())


@mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False,
                                      idempotent_hint=True, open_world_hint=False))
def create_refund(order_id: str, amount: int, reason: str, idempotency_key: str) -> dict:
    """Issue a refund. SAFE TO RETRY: calling again with the same idempotency_key returns the
    refund that already exists instead of paying twice. The amount must not exceed what is
    still refundable for the order."""
    oid = order_id.strip().upper()
    if amount <= 0:
        return {"ok": False, "error": "amount must be positive"}
    if len(idempotency_key) < 16:
        return {"ok": False, "error": "idempotency_key must be at least 16 characters"}

    with closing(connect()) as con:
        con.execute("BEGIN IMMEDIATE")        # lock: two simultaneous calls cannot both pass the check
        try:
            existing = con.execute("SELECT * FROM refunds WHERE idempotency_key=?", (idempotency_key,)).fetchone()
            if existing:
                con.execute("COMMIT")
                if existing["order_id"] != oid or existing["amount"] != amount:
                    return {"ok": False, "error": "idempotency_key already used for a different request",
                            "existing_refund_id": existing["refund_id"]}
                return {"ok": True, "replayed": True, **dict(existing)}

            s = _summary(con, oid)
            if not s["found"]:
                con.execute("ROLLBACK")
                return {"ok": False, "error": f"no payment found for {oid}"}
            if amount > s["refundable"]:
                con.execute("ROLLBACK")
                return {"ok": False, "error": f"amount {amount} exceeds refundable {s['refundable']}",
                        "refundable": s["refundable"]}

            refund = {"refund_id": "RF-" + uuid.uuid4().hex[:8].upper(), "order_id": oid, "amount": amount,
                      "reason": reason, "idempotency_key": idempotency_key, "status": "completed",
                      "created_at": datetime.now().isoformat(timespec="seconds")}
            con.execute("INSERT INTO refunds VALUES (:refund_id,:order_id,:amount,:reason,:idempotency_key,"
                        ":status,:created_at)", refund)
            lose_reply = (os.environ.get("PAYMENT_SIMULATE_LOST_RESPONSE") == "1" and
                          con.execute("INSERT OR IGNORE INTO lost_responses VALUES (?)",
                                      (idempotency_key,)).rowcount == 1)
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
    if lose_reply:
        # The refund IS saved, but the caller never hears about it: the classic double-refund trap.
        raise ToolError("Simulated gateway timeout: response lost after the refund was recorded")
    return {"ok": True, "replayed": False, **refund}


if __name__ == "__main__":
    mcp.run()
