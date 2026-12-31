"""Order MCP server: read-only tools, and customers only ever see their own orders."""
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agent.mcp_tools import MCPServerConnection  # noqa: E402


def call(tool, **args):
    async def go():
        async with MCPServerConnection("orders") as orders:
            return await orders.call(tool, **args)
    return asyncio.run(go())


def test_owner_can_read_their_order():
    o = call("get_order", order_id="ORD-5001", customer_id="C201")
    assert o["found"] and o["price"] == 1499 and o["category"] == "electronics"


def test_other_customer_gets_not_found_without_leak():
    o = call("get_order", order_id="ORD-5002", customer_id="C208")      # belongs to C202
    assert not o["found"] and "item" not in o and "customer_id" not in o


def test_all_tools_are_read_only():
    async def go():
        async with MCPServerConnection("orders") as orders:
            return await orders.list_tools()
    tools = asyncio.run(go())
    assert {t["name"] for t in tools} == {"get_customer", "get_order", "list_customer_orders"}
    assert all(t["read_only"] for t in tools)
