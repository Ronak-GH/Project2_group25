# Refund resolution agent (Agentic AI · Assignment 2 · Problem 4 · Group 25)

A system that decides customer refund requests consistently and explains each decision:

**understand complaint → fetch order → retrieve policy → decide → refund, reject or escalate → reply**

> 🚧 Built over three days. **Day 1 (done):** data, knowledge base, 20 gold test cases, both MCP servers, must-pass idempotency tests.
> **Day 2:** agentic RAG (done), A2A logistics agent (done), LangGraph workflow. **Day 3:** guardrails, audit log, evaluation, docs.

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
python demo_rag.py          # agentic RAG: route, filter by region/date, search, grade, rewrite, cite
python demo_a2a.py          # A2A: fetch the logistics agent's Agent Card, ask about 4 parcels as tasks
pytest -q                   # 22 tests, including the must-pass "no second refund" suite
```

## Layout

| Path | What it is |
|---|---|
| `data/customers.json`, `orders.json` | Simulated order system (read by the **Order MCP server**) |
| `data/payments.json` | Seed for the payment database (captures and past refunds) |
| `data/shipments.json` | Logistics partner's data (read only by the A2A logistics agent) |
| `kb/` | Knowledge base: refund policy by **region** and **date**, product FAQs, warranty terms |
| `eval/cases.json` | 20 test complaints with the policy-correct decision and amount |
| `servers/order_server.py` | MCP server, **read-only**: `get_customer`, `get_order`, `list_customer_orders` |
| `servers/payment_server.py` | MCP server: `get_payment` (read), `create_refund` (**write, safe to retry**) |
| `servers/logistics_agent.py` | **A2A 1.0 agent** of the courier partner: Agent Card at `/.well-known/agent-card.json`, answers each question as a task |
| `agent/a2a_client.py` | Discovers the partner from its card, sends the task, reads the `delivery_report` artifact |
| `agent/mcp_tools.py` | How the agent connects to both servers over stdio |
| `agent/rag.py` | **Agentic RAG**: route → filter (region + date) → BM25 search → grade → rewrite (max 2) → cite or "I don't know" |
| `tests/` | Idempotency (must-pass), order server, RAG and A2A tests |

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

## Agentic RAG: why it is more than search

| Step | What it does | Why |
|---|---|---|
| Route | complaint type → sources (policy / warranty / FAQ) | search only the right shelf |
| Filter | keep the policy for the customer's **region** in force on the **delivery date** | v1 and v2 differ by one number; similarity search can't tell them apart |
| Search | BM25 over policy sections | fast, explainable, no extra model on 8 GB RAM |
| Grade | score ≥ threshold **and** the section covers the complaint's key terms | rejects lookalike hits (e.g. the gift-card FAQ for a jeans return) |
| Rewrite | add domain terms, then the canonical query; **max 2** | a bounded loop, not endless retries |
| Cite / "I don't know" | returns `POL-STD-V2 §S1` etc. plus the policy's own parameters; nothing passes → `found: false` | the decision uses only retrieved policy; no invented rules |

## MCP vs A2A: why the courier is an agent, not a tool

| | MCP (order, payment servers) | A2A (logistics partner) |
|---|---|---|
| Connects | an agent to **tools and data** | an agent to **another agent** |
| Who owns it | us: our own systems | a partner company, with its own logic |
| Discovery | `list_tools` over the connection | public **Agent Card** at `/.well-known/agent-card.json` |
| Interaction | call a function, get a result | send a message, partner runs a **task** (submitted → working → completed) and attaches an **artifact** |
| Here | `get_order`, `create_refund` | "Delivery status for TRK-9009" → `delivery_report` |
