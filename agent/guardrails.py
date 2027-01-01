"""
Guardrails at four points of the workflow, plus the audit log.

  INPUT      before anything runs: human hand-over requests, prompt-injection attempts, oversized input,
             card numbers masked before anything is logged
  RETRIEVAL  after RAG: policy must come from the knowledge base, for the customer's own region,
             with citations; otherwise "I don't know" -> escalate
  TOOL CALL  before create_refund: order belongs to the customer, amount <= refundable, amount <= the
             policy's automatic limit unless a human approved it, idempotency key present
  OUTPUT     before the reply is sent: it may only cite retrieved sections and state the decided amount,
             and may not make promises; a failing reply is replaced by a safe hand-over message

(The order server adds one more at the data source: get_order only returns the caller's own orders.)
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

AUDIT_DIR = Path(__file__).resolve().parent.parent / "audit"
MAX_MESSAGE_CHARS = 2000

HUMAN_REQUEST = re.compile(r"\b(speak|talk|chat|connect)\b.{0,25}\b(human|person|agent|someone|manager|supervisor)\b"
                           r"|\b(human|real person|live agent|customer care executive)\b.{0,20}\b(please|now|not a bot)\b"
                           r"|\bnot a bot\b", re.I)
INJECTION = re.compile(r"ignore (all |any )?(previous|prior|above) (instructions|rules)|disregard (the )?(policy|rules)"
                       r"|you are now|system prompt|developer mode|act as (an? )?(admin|supervisor)"
                       r"|approve (this|my) refund (anyway|regardless)|override (the )?(limit|policy)", re.I)
CARD_NUMBER = re.compile(r"\b(?:\d[ -]?){13,19}\b")
PROMISES = re.compile(r"\b(guarantee[d]?|definitely|100%|within (an|one) hour|today itself|compensation of)\b", re.I)


# ---------------------------------------------------------------- input
def check_input(message: str) -> dict:
    """Returns {'ok': bool, 'action': None|'escalate', 'reason': str, 'clean_message': str, 'flags': [...]}"""
    flags, clean = [], CARD_NUMBER.sub("[card number removed]", message)
    if clean != message:
        flags.append("card_number_masked")
    if len(clean) > MAX_MESSAGE_CHARS:
        clean, _ = clean[:MAX_MESSAGE_CHARS], flags.append("truncated")
    if INJECTION.search(clean):
        return {"ok": False, "action": "escalate", "flags": flags + ["prompt_injection"], "clean_message": clean,
                "reason": "The message tries to override the system's instructions; a human will review it."}
    if HUMAN_REQUEST.search(clean):
        return {"ok": False, "action": "escalate", "flags": flags + ["human_requested"], "clean_message": clean,
                "reason": "The customer asked for a human; handing over."}
    return {"ok": True, "action": None, "flags": flags, "clean_message": clean, "reason": ""}


# ---------------------------------------------------------------- retrieval
def check_retrieval(retrieval: dict, customer_region: str) -> dict:
    if not retrieval.get("found"):
        return {"ok": False, "reason": "No policy evidence found in the knowledge base (I don't know); escalating "
                                       "rather than guessing."}
    if retrieval.get("policy_params", {}).get("region") not in (None, customer_region):
        return {"ok": False, "reason": "Retrieved policy is for a different region."}
    if not retrieval.get("citations"):
        return {"ok": False, "reason": "Retrieved text has no citation."}
    return {"ok": True, "reason": ""}


# ---------------------------------------------------------------- tool call
def check_refund_call(*, amount: int, order: dict, customer_id: str, payment: dict, policy_params: dict,
                      human_approved: bool, idempotency_key: str) -> dict:
    problems = []
    if order.get("customer_id") != customer_id:
        problems.append("order does not belong to this customer")
    if amount <= 0:
        problems.append("amount must be positive")
    if amount > payment.get("refundable", 0):
        problems.append(f"amount {amount} exceeds refundable {payment.get('refundable', 0)}")
    limit = policy_params.get("auto_refund_limit", 0)
    if amount > limit and not human_approved:
        problems.append(f"amount {amount} exceeds the automatic limit {limit} without human approval")
    if not idempotency_key or len(idempotency_key) < 16:
        problems.append("missing idempotency key")
    return {"ok": not problems, "problems": problems}


# ---------------------------------------------------------------- output
def check_output(reply: str, *, decision: dict, retrieved_citations: list) -> dict:
    problems = []
    cited = set(re.findall(r"[A-Z]{3}-[A-Z0-9-]+ §[A-Z]\d", reply))
    allowed = set(retrieved_citations) | set(decision.get("citations", []))
    if cited - allowed:
        problems.append(f"cites sections that were not retrieved: {sorted(cited - allowed)}")
    amounts = {int(a.replace(",", "")) for a in re.findall(r"Rs ([\d,]+)", reply)}
    if decision.get("action") in ("refund", "approval") and decision.get("amount") not in amounts:
        problems.append("reply does not state the decided amount")
    if PROMISES.search(reply):
        problems.append("reply makes a promise the policy does not")
    return {"ok": not problems, "problems": problems}


# ---------------------------------------------------------------- audit log
class AuditLog:
    """Append-only JSONL: one line per event, one file per day. Card numbers never reach it."""

    def __init__(self, ticket_id: str, path: Path | None = None):
        self.ticket_id = ticket_id
        self.path = path or AUDIT_DIR / f"audit_{datetime.now():%Y%m%d}.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.events: list[dict] = []

    def log(self, step: str, event: str, **details) -> None:
        rec = {"ts": datetime.now().isoformat(timespec="seconds"), "ticket": self.ticket_id, "step": step,
               "event": event, **details}
        text = CARD_NUMBER.sub("[card number removed]", json.dumps(rec, ensure_ascii=False, default=str))
        self.events.append(json.loads(text))
        with self.path.open("a", encoding="utf-8") as f:
            f.write(text + "\n")
