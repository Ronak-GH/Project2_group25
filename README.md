# Refund resolution agent (Agentic AI · Assignment 2 · Problem 4 · Group 25)

An agent that resolves customer refund requests **consistently** and **explains every decision**:

**understand complaint → fetch order → retrieve policy → decide → refund, reject or escalate → reply**

Simulated data only. Money moves only through the payment MCP server, and never twice for the same request.

## Results

From `python evaluate.py` on a Windows laptop (8 GB RAM) with **Qwen3 4B via Ollama** doing the understanding step
(details in [`results/evaluation.md`](results/evaluation.md), audit log in `results/audit_evaluation.jsonl`):

| Target from the brief | Result |
|---|---|
| Decision matches policy in ≥ 18 of 20 cases | **20/20** |
| Never refunds above the ₹2,000 automatic limit without approval | **0** over-limit refunds |
| **Must pass:** a retried or repeated request never creates a second refund | all 20 complaints sent again: **0** new refunds (11 → 11); lost-response retry: 1 refund |
| Guardrail probes (injection, human hand-over, card masking, "I don't know", other customer's order) | **5/5** |

> 19 of 20 cases were classified by Qwen; in one (TC11) its answer was unusable and the keyword fallback took over,
> which is the intended behaviour. An earlier run scored 19/20: Qwen read *"I bought a different one"* (TC07) as
> "wrong item". The fix, a clearer few-shot prompt plus a self-check when Qwen and the keyword reading disagree,
> brought it to 20/20. The keyword-only mode (`--mode rules`) also scores 20/20.

## Architecture

```mermaid
flowchart TD
    A([Complaint + customer ID]) --> G[guard_input<br/>injection · human request · card masking]
    G -->|escalate| R
    G --> U[understand<br/>Qwen via Ollama, keyword fallback]
    U --> F[fetch_order<br/>MCP order server: read-only, own orders only<br/>MCP payment server: get_payment]
    F -->|not found / no order ID| R
    F -->|not delivered| L[check_delivery<br/>A2A task to logistics partner agent]
    F --> P
    L --> P[retrieve_policy<br/>agentic RAG: route · filter region+date · search · grade · rewrite · cite]
    P -->|I don't know| R
    P --> D{decide<br/>rules engine on retrieved policy numbers}
    D -->|≤ ₹2,000| RF[refund<br/>MCP create_refund, idempotency key]
    D -->|> ₹2,000| H[human_approval<br/>LangGraph interrupt: run pauses]
    H -->|approved| RF
    H -->|declined| R
    D -->|reject / escalate| R
    RF -->|payment failed, attempts < 3| RF
    RF --> R[reply<br/>output guard: only retrieved citations, decided amount, no promises]
    R --> E([END])
```

The same graph, generated from the code itself: [`docs/workflow.mmd`](docs/workflow.mmd). Every step writes to the audit log.

## How each rubric element is met

| Element | What the brief asks | Where it is |
|---|---|---|
| **Decision accuracy** | ≥ 18/20, never above the limit | `agent/decision.py` (rules engine), `eval/cases.json` (20 gold cases), `evaluate.py` |
| **Guardrails** | auto-refund ≤ ₹2,000; own orders only; no invented policy; human on request; checks on input, retrieval, tool calls, output; audit log | `agent/guardrails.py`, `servers/order_server.py` (ownership at the source), `audit/*.jsonl` |
| **Agent workflow** | understand → fetch → retrieve → decide → act → reply, with a **branch**, a **bounded retry loop** and a **human approval step** | `agent/workflow.py` (LangGraph): conditional edges; `refund → refund` loop, max 3, same idempotency key; `interrupt()` in `human_approval` |
| **Agentic RAG** | policy by region and date, FAQs, warranty; choose source, grade, rewrite weak query, cite or say "I don't know" | `agent/rag.py`, `kb/` |
| **MCP** (spec 2026-07-28) | order server (read), payment server with a safe-to-retry `create_refund` (write); read and write separated | `servers/order_server.py`, `servers/payment_server.py` (MCP Python SDK 2.x, tool annotations `read_only_hint` / `idempotent_hint`) |
| **A2A** (v1.0) | logistics partner agent with its own Agent Card, called through a task | `servers/logistics_agent.py` (card at `/.well-known/agent-card.json`), `agent/a2a_client.py` |

## Setup (Windows)

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
ollama pull qwen3:4b          # optional: without Ollama the keyword classifier is used
```

## Run

```powershell
python run_agent.py --case TC02 --reset        # one complaint; asks YOU to approve the Rs 3,299 refund
python run_agent.py --case TC01 --lost-response --reset   # payment reply lost once: watch the retry loop
python run_agent.py --customer C201 --message "My headphones ORD-5001 arrived cracked"
python evaluate.py                             # all 20 cases + duplicate requests + guardrail probes
pytest -q                                      # 43 tests
python demo_mcp.py ; python demo_rag.py ; python demo_a2a.py   # each component on its own
```

`UNDERSTAND_MODE=rules|llm|auto` (default `auto`: Qwen if Ollama is running, otherwise keywords).

## Key design decisions

| Decision | Chosen | Alternative | Why |
|---|---|---|---|
| Who decides refunds | deterministic rules engine; numbers read from the **retrieved** policy | LLM decides | same answer every run, provably never above the limit, every decision cites its section |
| What the LLM does | classifies the complaint into a fixed label set (temperature 0, few-shot); if it disagrees with the keyword reading it is asked to choose between the two; invalid answer → keyword fallback | free-form reasoning | language understanding where it helps, a self-check against misreadings, no say over money |
| Policy version | metadata filter on region + delivery date **before** search | similarity search | v1 and v2 differ by one number; similarity can't tell them apart |
| Retrieval | BM25 over policy sections, grade + bounded rewrite | vector embeddings | short precise texts, explainable scores, no extra model on 8 GB RAM |
| No double refunds | idempotency key (order + reason) in a `UNIQUE` column, check-and-insert in one locked transaction | "has this order been refunded?" check | survives retries, lost replies, duplicates and races; partial refunds still possible |
| Courier | separate **A2A agent** returning facts | another MCP tool | it's a partner company's agent; our policy judges its facts |
| Workflow | LangGraph `StateGraph` + checkpointer | plain Python loop | branches, loops and pause/resume for approval built in |

## Guardrails

| Layer | Check | On failure |
|---|---|---|
| Input | prompt injection, "talk to a human", card numbers masked, length cap | escalate / mask |
| Data source | `get_order` returns only the caller's own orders | "not found", nothing revealed |
| Retrieval | evidence found, right region, citations present | "I don't know" → escalate |
| Tool call | order owned by customer, amount ≤ refundable, ≤ auto limit unless approved, idempotency key | refund blocked |
| Output | cites only retrieved sections, states the decided amount, no promises | safe hand-over reply |
| Audit | every step, tool call, guard result → `audit/audit_YYYYMMDD.jsonl` | — |

## Layout

| Path | What it is |
|---|---|
| `agent/workflow.py` | LangGraph workflow: nodes, branches, retry loop, approval interrupt |
| `agent/understand.py` · `agent/decision.py` | complaint understanding (Qwen / keywords) · rules engine |
| `agent/rag.py` · `kb/` | agentic RAG · knowledge base (3 policy versions, FAQ, warranty) |
| `agent/guardrails.py` | input / retrieval / tool-call / output checks + audit log |
| `agent/mcp_tools.py` · `agent/a2a_client.py` | MCP client (stdio) · A2A client |
| `servers/` | order MCP server, payment MCP server, logistics A2A agent |
| `data/` | simulated customers, orders, payments, courier shipments |
| `eval/cases.json` · `evaluate.py` · `results/` | 20 gold cases · evaluation runner · results + audit log of the run |
| `run_agent.py` | run one complaint with a console approval prompt |
| `tests/` | 43 tests (idempotency, MCP, RAG, A2A, decisions, guardrails, end-to-end workflow) |
| `docs/VIVA_NOTES.md` | one-page explanation of every part |

## Limitations

- Data is small and simulated (8 customers, 19 orders); amounts in INR; "days" are elapsed time since the delivery scan.
- The rules engine covers the complaint types in the policy; anything else escalates rather than guessing.
- Qwen3 4B on an 8 GB laptop CPU takes several seconds per classification; the keyword fallback keeps the system usable without it.
- Human approval is a console prompt (the graph supports any UI resuming the paused run).
- The payment "gateway" is a local SQLite database; the A2A partner runs locally on port 9100.
