"""
The refund resolution workflow, as a LangGraph state graph.

    guard_input ─► understand ─► fetch_order ─┬─► check_delivery (A2A) ─┐
        │                                     └─────────────────────────┴─► retrieve_policy (agentic RAG)
        │                                                                          │
        │                                                                       decide
        │                                        ┌──────────────┬─────────────────┼───────────────┐
        │                                     refund       human_approval     reject         escalate
        │                                  (≤ limit)    (> limit: PAUSES)       │               │
        │                                     │  ▲ retry ≤3        │ approved    │               │
        │                                     ▼  │                 ▼             │               │
        │                                   refund ◄───────────────┘             │               │
        └──────────────────────────────────────┴─────────────────────────────────┴───────────────┴─► reply ─► END

Required features
  * branch           - conditional edges after `decide` (and early exits to `reply` on any escalation)
  * bounded retry    - `refund` loops back to itself on a payment failure, at most MAX_REFUND_ATTEMPTS times,
                       ALWAYS with the same idempotency key, so a retry can never pay twice
  * human approval   - `human_approval` calls LangGraph's interrupt(): the run pauses and is saved by the
                       checkpointer until a supervisor answers; the run then resumes from that exact point
Every step writes to the audit log.
"""
from __future__ import annotations

import hashlib
import logging
from typing import Any, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from agent import guardrails as G
from agent.a2a_client import ask_logistics, ensure_logistics_agent
from agent.decision import decide as decide_rules
from agent.mcp_tools import MCPServerConnection, ToolCallError
from agent.rag import AgenticRetriever
from agent.understand import understand as understand_message

MAX_REFUND_ATTEMPTS = 3
for noisy in ("httpx", "a2a", "mcp"):
    logging.getLogger(noisy).setLevel(logging.WARNING)

# What the CUSTOMER is told for each escalation (the internal reason stays in the audit log)
ESCALATION_TEXT = {
    "human_requested": "You asked to speak to a person, so I've passed your request to our support team.",
    "prompt_injection": "I've passed your request to our support team for review.",
    "repeat_claims": "Your request needs a manual review, so I've passed it to our support team.",
    "order_not_owned": "We couldn't find that order on your account. A support agent will verify the details with you.",
    "no_order_id": "Please share your order number (it looks like ORD-1234); a support agent will pick this up.",
}


class State(TypedDict, total=False):
    ticket: dict
    message: str
    guard_flags: list
    understanding: dict
    customer: dict
    order: dict
    payment: dict
    logistics: dict
    retrieval: dict
    decision: dict
    decided_action: str          # what `decide` concluded (used for evaluation)
    approval: dict
    refund_attempts: int
    refund_error: str
    refund: dict
    outcome: str                 # refunded | awaiting_approval | rejected | escalated
    reply: str


class Services:
    """Connections shared by all steps of a run: 2 MCP servers, the A2A partner, the retriever."""

    def __init__(self, payment_env: dict | None = None):
        self.payment_env = payment_env or {}
        self.retriever = AgenticRetriever()
        self._proc = None

    async def __aenter__(self):
        self.orders = await MCPServerConnection("orders").__aenter__()
        self.payments = await MCPServerConnection("payments", env=self.payment_env).__aenter__()
        self._proc = await ensure_logistics_agent()
        return self

    async def __aexit__(self, *exc):
        await self.payments.__aexit__(*exc)
        await self.orders.__aexit__(*exc)
        if self._proc:
            self._proc.terminate()


def idempotency_key(order_id: str, reason: str) -> str:
    """Same order + same reason -> same key, however many times the request arrives."""
    return f"{order_id}|{reason}|" + hashlib.sha256(f"{order_id}|{reason}".encode()).hexdigest()[:16]


def _svc(config) -> tuple[Services, G.AuditLog]:
    c = config["configurable"]
    return c["services"], c["audit"]


def _escalate(reason: str, rule: str) -> dict:
    return {"decision": {"action": "escalate", "amount": 0, "reason": reason, "rule": rule, "citations": []},
            "decided_action": "escalate"}


# ============================================================ nodes
async def guard_input(state: State, config) -> dict:
    _, audit = _svc(config)
    g = G.check_input(state["ticket"]["message"])
    audit.log("guard_input", "checked", ok=g["ok"], flags=g["flags"])
    out = {"message": g["clean_message"], "guard_flags": g["flags"]}
    return out | (_escalate(g["reason"], g["flags"][-1]) if not g["ok"] else {})


async def understand(state: State, config) -> dict:
    _, audit = _svc(config)
    u = understand_message(state["message"])
    audit.log("understand", "classified", **u)
    return {"understanding": u}


async def fetch_order(state: State, config) -> dict:
    svc, audit = _svc(config)
    cid, oid = state["ticket"]["customer_id"], state["understanding"]["order_id"]
    customer = await svc.orders.call("get_customer", customer_id=cid)
    if not oid:
        audit.log("fetch_order", "no_order_id")
        return {"customer": customer} | _escalate("No order number in the message; a support agent will ask for it.",
                                                  "no_order_id")
    order = await svc.orders.call("get_order", order_id=oid, customer_id=cid)       # MCP, read-only
    audit.log("fetch_order", "mcp:get_order", order_id=oid, found=order["found"])
    if not order["found"]:
        return {"customer": customer, "order": order} | _escalate(
            "We couldn't find that order on your account; a support agent will verify it with you.", "order_not_owned")
    payment = await svc.payments.call("get_payment", order_id=oid)                   # MCP, read-only
    audit.log("fetch_order", "mcp:get_payment", captured=payment["captured_total"], refundable=payment["refundable"])
    return {"customer": customer, "order": order, "payment": payment}


async def check_delivery(state: State, config) -> dict:
    svc, audit = _svc(config)
    r = await ask_logistics(state["order"]["tracking_id"])                           # A2A task to the partner
    audit.log("check_delivery", "a2a:task", agent=r.get("agent"), task_id=r.get("task_id"),
              task_state=r.get("task_state"), status=(r.get("report") or {}).get("status"))
    return {"logistics": r}


async def retrieve_policy(state: State, config) -> dict:
    svc, audit = _svc(config)
    order, ticket = state["order"], state["ticket"]
    res = svc.retriever.retrieve(state["message"], state["understanding"]["complaint_type"],
                                 state["customer"]["region"], order.get("delivered_at") or ticket["received_at"])
    retrieval = {"found": res.found, "policy_doc": res.policy_doc, "policy_params": res.policy_params,
                 "citations": res.citations, "hits": res.hits, "queries": res.queries, "trace": res.trace}
    g = G.check_retrieval(retrieval, state["customer"]["region"])
    audit.log("retrieve_policy", "rag", doc=res.policy_doc, citations=res.citations, rewrites=len(res.queries) - 1,
              guard_ok=g["ok"])
    return {"retrieval": retrieval} | ({} if g["ok"] else _escalate(g["reason"], "retrieval_guard"))


async def decide(state: State, config) -> dict:
    svc, audit = _svc(config)
    r = state["retrieval"]
    d = decide_rules(complaint_type=state["understanding"]["complaint_type"], order=state["order"],
                     customer=state["customer"], payment=state["payment"], received_at=state["ticket"]["received_at"],
                     logistics=state.get("logistics"),
                     policy={"doc": r["policy_doc"], "params": r["policy_params"], "citations": r["citations"]})
    if d.needs_warranty_lookup:                      # agent decides it needs one more source
        w = svc.retriever.retrieve(state["message"], "warranty", None, None)
        d.citations += w.citations
        audit.log("decide", "rag:warranty_follow_up", citations=w.citations)
    audit.log("decide", "decision", **d.to_dict())
    return {"decision": d.to_dict(), "decided_action": d.action}


async def human_approval(state: State, config) -> dict:
    _, audit = _svc(config)
    d, o = state["decision"], state["order"]
    # interrupt() pauses the whole run here; LangGraph saves the state and re-runs this node on resume,
    # at which point interrupt() returns the supervisor's answer instead of pausing.
    answer = interrupt({"question": f"Approve refund of Rs {d['amount']:,} for {o['order_id']} ({o['item']})?",
                        "order_id": o["order_id"], "amount": d["amount"], "reason": d["reason"],
                        "citations": d["citations"]})
    approved = bool(answer.get("approved")) if isinstance(answer, dict) else bool(answer)
    by = answer.get("by", "supervisor") if isinstance(answer, dict) else "supervisor"
    audit.log("human_approval", "answered", approved=approved, by=by)
    if approved:
        return {"approval": {"approved": True, "by": by}}
    return {"approval": {"approved": False, "by": by},
            "decision": d | {"action": "reject", "reason": "A supervisor reviewed the request and declined the refund.",
                             "rule": "supervisor_declined"}}


async def refund(state: State, config) -> dict:
    svc, audit = _svc(config)
    d, o = state["decision"], state["order"]
    attempt = state.get("refund_attempts", 0) + 1
    key = idempotency_key(o["order_id"], state["understanding"]["complaint_type"])
    g = G.check_refund_call(amount=d["amount"], order=o, customer_id=state["ticket"]["customer_id"],
                            payment=state["payment"], policy_params=state["retrieval"]["policy_params"],
                            human_approved=bool(state.get("approval", {}).get("approved")), idempotency_key=key)
    if not g["ok"]:
        audit.log("refund", "blocked_by_guardrail", problems=g["problems"])
        return {"refund_attempts": attempt, "refund_error": "; ".join(g["problems"]), "refund": {"ok": False,
                "blocked": True}}
    try:
        res = await svc.payments.call("create_refund", order_id=o["order_id"], amount=d["amount"],
                                      reason=state["understanding"]["complaint_type"], idempotency_key=key)   # MCP write
    except ToolCallError as e:
        audit.log("refund", "attempt_failed", attempt=attempt, error=str(e)[:200], idempotency_key=key)
        return {"refund_attempts": attempt, "refund_error": str(e)[:200]}
    audit.log("refund", "mcp:create_refund", attempt=attempt, ok=res.get("ok"), replayed=res.get("replayed"),
              refund_id=res.get("refund_id"), amount=res.get("amount"), idempotency_key=key)
    return {"refund_attempts": attempt, "refund": res, "refund_error": "" if res.get("ok") else res.get("error", "")}


async def reply(state: State, config) -> dict:
    _, audit = _svc(config)
    d, o = state["decision"], state.get("order") or {}
    cites = d.get("citations", [])
    cite_txt = f" (Policy: {', '.join(cites)})" if cites else ""
    item = f"{o.get('item')} ({o.get('order_id')})" if o.get("found") else "your order"
    ref = state.get("refund") or {}

    if d["action"] in ("refund", "approval") and ref.get("ok"):
        outcome = "refunded"
        approved = " after supervisor approval" if state.get("approval", {}).get("approved") else ""
        text = (f"We have refunded Rs {ref['amount']:,} for {item}{approved}. {d['reason']}{cite_txt} "
                f"Refund reference: {ref['refund_id']}.")
    elif d["action"] == "approval" and not state.get("approval"):
        outcome = "awaiting_approval"
        text = f"Your refund of Rs {d['amount']:,} for {item} is eligible and is waiting for a supervisor's approval."
    elif d["action"] in ("refund", "approval"):                    # refund failed or was blocked
        outcome = "escalated"
        text = (f"Your refund of Rs {d['amount']:,} for {item} is approved, but the payment system did not confirm it. "
                f"A support agent will complete it and contact you.")
    elif d["action"] == "reject":
        outcome = "rejected"
        text = f"We're unable to refund {item}. {d['reason']}{cite_txt}"
    else:
        outcome = "escalated"
        text = ESCALATION_TEXT.get(d.get("rule"), f"I've passed your request to a member of our support team. "
                                                  f"{d['reason']}")

    check = G.check_output(text, decision=d | {"amount": ref.get("amount", d.get("amount"))},
                           retrieved_citations=(state.get("retrieval") or {}).get("citations", []) + cites)
    if not check["ok"]:
        audit.log("reply", "blocked_by_output_guard", problems=check["problems"])
        outcome, text = "escalated", "I've passed your request to a member of our support team, who will reply shortly."
    audit.log("reply", "sent", outcome=outcome, reply=text)
    return {"reply": text, "outcome": outcome}


# ============================================================ routing (the branches)
def after_guard(state: State) -> str:
    return "reply" if state.get("decided_action") == "escalate" else "understand"


def after_fetch(state: State) -> str:
    if state.get("decided_action") == "escalate":
        return "reply"
    return "check_delivery" if state["understanding"]["complaint_type"] == "not_delivered" else "retrieve_policy"


def after_retrieve(state: State) -> str:
    return "reply" if state.get("decided_action") == "escalate" else "decide"


def after_decide(state: State) -> str:
    return {"refund": "refund", "approval": "human_approval"}.get(state["decision"]["action"], "reply")


def after_approval(state: State) -> str:
    return "refund" if state["approval"]["approved"] else "reply"


def after_refund(state: State) -> str:
    """The bounded retry loop: retry a failed payment call, with the same key, at most 3 times."""
    r = state.get("refund") or {}
    if r.get("ok") or r.get("blocked"):
        return "reply"
    if state.get("refund_error") and state.get("refund_attempts", 0) < MAX_REFUND_ATTEMPTS:
        return "refund"
    return "reply"


def build_graph():
    g = StateGraph(State)
    for name, fn in [("guard_input", guard_input), ("understand", understand), ("fetch_order", fetch_order),
                     ("check_delivery", check_delivery), ("retrieve_policy", retrieve_policy), ("decide", decide),
                     ("human_approval", human_approval), ("refund", refund), ("reply", reply)]:
        g.add_node(name, fn)
    g.add_edge(START, "guard_input")
    g.add_conditional_edges("guard_input", after_guard, ["understand", "reply"])
    g.add_edge("understand", "fetch_order")
    g.add_conditional_edges("fetch_order", after_fetch, ["check_delivery", "retrieve_policy", "reply"])
    g.add_edge("check_delivery", "retrieve_policy")
    g.add_conditional_edges("retrieve_policy", after_retrieve, ["decide", "reply"])
    g.add_conditional_edges("decide", after_decide, ["refund", "human_approval", "reply"])
    g.add_conditional_edges("human_approval", after_approval, ["refund", "reply"])
    g.add_conditional_edges("refund", after_refund, ["refund", "reply"])
    g.add_edge("reply", END)
    return g.compile(checkpointer=InMemorySaver())


GRAPH = build_graph()


async def run_ticket(ticket: dict, services: Services, approver=None, audit: G.AuditLog | None = None) -> dict:
    """Run one complaint to the end. If the graph pauses for approval, ask `approver(request) -> dict`
    (e.g. {'approved': True, 'by': 'supervisor'}); with no approver the run stays paused."""
    audit = audit or G.AuditLog(ticket["ticket_id"])
    config = {"configurable": {"thread_id": ticket["ticket_id"], "services": services, "audit": audit}}
    state: dict[str, Any] = await GRAPH.ainvoke({"ticket": ticket}, config)
    while "__interrupt__" in state:
        request = state["__interrupt__"][0].value
        audit.log("human_approval", "paused", amount=request["amount"], question=request["question"])
        if approver is None:
            state = dict(state, outcome="awaiting_approval", approval_request=request,
                         reply=f"Your refund of Rs {request['amount']:,} is eligible and is waiting for a "
                               f"supervisor's approval.")
            break
        state = await GRAPH.ainvoke(Command(resume=approver(request)), config)
    state["audit_events"] = audit.events
    return state
