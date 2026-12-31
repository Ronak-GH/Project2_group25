# Refund resolution agent (Agentic AI · Assignment 2 · Problem 4 · Group 25)

A system that decides customer refund requests consistently and explains each decision:

**understand complaint → fetch order → retrieve policy → decide → refund, reject or escalate → reply**

> 🚧 Built over three days. **Day 1 (done):** data, knowledge base, 20 gold test cases, both MCP servers, must-pass idempotency tests.
> Day 2: agentic RAG, A2A logistics agent, LangGraph workflow. Day 3: guardrails, audit log, evaluation, docs.

## Setup (Windows)

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
ollama pull qwen3:4b
```

## Run what exists so far

```powershell
python demo_mcp.py          # both MCP servers: tools, ownership check, a refund sent twice
pytest -q                   # 9 tests, including the must-pass "no second refund" suite
```

## Layout

| Path | What it is |
|---|---|
| `data/customers.json`, `orders.json` | Simulated order system (read by the **Order MCP server**) |
| `data/payments.json` | Seed for the payment database (captures and past refunds) |
| `data/shipments.json` | Logistics partner's data (read only by the A2A logistics agent, Day 2) |
| `kb/` | Knowledge base: refund policy by **region** and **date**, product FAQs, warranty terms |
| `eval/cases.json` | 20 test complaints with the policy-correct decision and amount |
| `servers/order_server.py` | MCP server, **read-only**: `get_customer`, `get_order`, `list_customer_orders` |
| `servers/payment_server.py` | MCP server: `get_payment` (read), `create_refund` (**write, safe to retry**) |
| `agent/mcp_tools.py` | How the agent connects to both servers over stdio |
| `tests/` | Idempotency (must-pass) and order-server tests |

## Must-pass: a repeated request never creates a second refund

`create_refund` takes an **idempotency key** (derived from order + reason, not from the ticket, so a
re-sent complaint gets the same key). The key is a `UNIQUE` column, and check-then-insert runs in one
locked transaction. `tests/test_idempotency.py` proves it against the real server process:
same key twice, retry after a lost response (`PAYMENT_SIMULATE_LOST_RESPONSE=1`), five simultaneous
duplicates, a new key trying to over-refund, and a key reused with a different amount.

## Built on Assignment 1

Same domain and stack (Ollama + Qwen3 + LangChain, pytest, scenarios with gold answers). The
read-only tools from Assignment 1 (`get_order_status`, `get_refund_status`, `get_delivery_events`,
`search_return_policy`) become the Order MCP server, the payment server, the A2A logistics agent and
the RAG retriever here.
