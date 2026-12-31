"""
Order MCP server (READ-ONLY).

Exposes the order system to the agent as MCP tools. Every tool is read-only, and every
order look-up requires the customer_id of the person asking: a customer can only ever see
their own orders (guardrail enforced HERE, at the data source, not just in a prompt).

Run on its own (stdio transport):  python servers/order_server.py
"""
import json
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

DATA = Path(__file__).resolve().parent.parent / "data"
READ_ONLY = ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False)

mcp = MCPServer("order-server")


def _load(name: str) -> dict:
    raw = json.loads((DATA / name).read_text(encoding="utf-8"))
    return {k: v for k, v in raw.items() if not k.startswith("_")}


@mcp.tool(annotations=READ_ONLY)
def get_customer(customer_id: str) -> dict:
    """Get a customer's profile: name, region (decides which refund policy applies) and
    number of refunds in the last 90 days."""
    cid = customer_id.strip().upper()
    c = _load("customers.json").get(cid)
    if c is None:
        return {"found": False, "customer_id": cid, "error": "Unknown customer"}
    return {"found": True, "customer_id": cid, **c}


@mcp.tool(annotations=READ_ONLY)
def get_order(order_id: str, customer_id: str) -> dict:
    """Get one order (item, category, price, shipping fee, payment, dates, status, tracking ID).
    Returns the order only if it belongs to customer_id; otherwise 'not found', without saying
    whether the order exists for someone else."""
    oid, cid = order_id.strip().upper(), customer_id.strip().upper()
    o = _load("orders.json").get(oid)
    if o is None or o["customer_id"] != cid:
        return {"found": False, "order_id": oid, "error": "No such order on this customer's account"}
    return {"found": True, "order_id": oid, **o}


@mcp.tool(annotations=READ_ONLY)
def list_customer_orders(customer_id: str) -> dict:
    """List the order IDs, items and statuses on one customer's account."""
    cid = customer_id.strip().upper()
    orders = [{"order_id": k, "item": v["item"], "status": v["status"], "ordered_at": v["ordered_at"]}
              for k, v in _load("orders.json").items() if v["customer_id"] == cid]
    return {"customer_id": cid, "orders": orders}


if __name__ == "__main__":
    mcp.run()          # stdio transport by default
