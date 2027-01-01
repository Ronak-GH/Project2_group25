"""
Run the refund agent on one complaint, with a real human-approval prompt for large refunds.

    python run_agent.py --case TC02                      # one of the 20 test cases
    python run_agent.py --customer C201 --message "My headphones ORD-5001 arrived cracked"
    python run_agent.py --case TC01 --lost-response      # payment reply lost once -> watch the retry loop
    python run_agent.py --case TC02 --auto-approve        # no prompt (for scripts)

Options: --reset  start from a fresh payments database first
         UNDERSTAND_MODE=rules|llm|auto (default auto: Qwen via Ollama if running, else keyword rules)
"""
import argparse
import asyncio
import json
from datetime import datetime
from pathlib import Path

from agent.workflow import Services, run_ticket
from servers.payment_server import reset_db

CASES = {c["case_id"]: c for c in json.loads(Path("eval/cases.json").read_text(encoding="utf-8"))}


def ask_supervisor(request: dict) -> dict:
    print("\n" + "=" * 70)
    print("HUMAN APPROVAL NEEDED (workflow paused)")
    print(f"  {request['question']}")
    print(f"  Why: {request['reason']}")
    print(f"  Policy: {', '.join(request['citations'])}")
    answer = input("  Approve? [y/n]: ").strip().lower()
    print("=" * 70)
    return {"approved": answer.startswith("y"), "by": "supervisor (console)"}


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--case")
    ap.add_argument("--customer")
    ap.add_argument("--message")
    ap.add_argument("--auto-approve", action="store_true")
    ap.add_argument("--lost-response", action="store_true", help="simulate a lost payment reply once")
    ap.add_argument("--reset", action="store_true")
    a = ap.parse_args()

    if a.case:
        ticket = CASES[a.case.upper()]["ticket"]
    elif a.customer and a.message:
        ticket = {"ticket_id": f"TKT-{datetime.now():%H%M%S}", "customer_id": a.customer,
                  "received_at": datetime.now().isoformat(timespec="minutes"), "message": a.message}
    else:
        ap.error("give --case, or --customer and --message")
    if a.reset:
        reset_db()

    approver = (lambda r: {"approved": True, "by": "auto-approve"}) if a.auto_approve else ask_supervisor
    env = {"PAYMENT_SIMULATE_LOST_RESPONSE": "1"} if a.lost_response else {}
    print(f"Ticket {ticket['ticket_id']} from {ticket['customer_id']}: \"{ticket['message']}\"")
    async with Services(payment_env=env) as svc:
        s = await run_ticket(ticket, svc, approver=approver)

    print("\nSteps (audit log):")
    for e in s["audit_events"]:
        extra = {k: v for k, v in e.items() if k not in ("ts", "ticket", "step", "event")}
        print(f"  {e['step']:<16} {e['event']:<22} {json.dumps(extra, ensure_ascii=False)[:150]}")
    d = s["decision"]
    print(f"\nDecision: {s['decided_action'].upper()}  amount: Rs {d.get('amount', 0):,}  rule: {d.get('rule')}")
    print(f"Outcome:  {s['outcome']}")
    print(f"Reply:    {s['reply']}")


if __name__ == "__main__":
    asyncio.run(main())
