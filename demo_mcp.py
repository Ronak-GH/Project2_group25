"""
Day 1 demo: start both MCP servers, list their tools, read an order, then issue the same
refund twice to show the second call is replayed, not paid again.

    python demo_mcp.py
"""
import asyncio

from agent.mcp_tools import MCPServerConnection
from servers.payment_server import reset_db

KEY = "ORD-5001|damaged|demo-0000001"


async def main():
    reset_db()                                   # fresh payments.db from data/payments.json
    async with MCPServerConnection("orders") as orders, MCPServerConnection("payments") as pay:
        for name, conn in (("Order server", orders), ("Payment server", pay)):
            print(f"\n{name} tools:")
            for t in await conn.list_tools():
                print(f"  {'READ ' if t['read_only'] else 'WRITE'}  {t['name']}")

        print("\nC201 reads own order ORD-5001:", await orders.call("get_order", order_id="ORD-5001", customer_id="C201"))
        print("C208 tries C202's order ORD-5002:", await orders.call("get_order", order_id="ORD-5002", customer_id="C208"))

        print("\nRefund attempt 1:", await pay.call("create_refund", order_id="ORD-5001", amount=1548,
                                                   reason="damaged", idempotency_key=KEY))
        print("Refund attempt 2 (same request):", await pay.call("create_refund", order_id="ORD-5001", amount=1548,
                                                                reason="damaged", idempotency_key=KEY))
        p = await pay.call("get_payment", order_id="ORD-5001")
        print(f"\nORD-5001: captured {p['captured_total']}, refunded {p['refunded_total']} "
              f"in {len(p['refunds'])} refund(s), still refundable {p['refundable']}")


if __name__ == "__main__":
    asyncio.run(main())
