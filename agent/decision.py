"""
Step 4 of the workflow: decide. A deterministic rules engine.

Why rules and not the LLM for the money decision: the same complaint must get the same answer
every time, and the system must never refund above the limit. Every number the engine uses
(windows, limits, thresholds) comes from the RETRIEVED policy document's parameters, and every
decision carries the policy section it rests on. If the needed policy wasn't retrieved, the
engine cannot decide and escalates.

Decisions: refund (automatic, <= limit) | approval (eligible, above limit -> human) | reject | escalate
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime

WARRANTY_MONTHS = {"electronics": 12, "appliances": 24}      # mirrored from kb/warranty.md §W1


@dataclass
class Decision:
    action: str                     # refund | approval | reject | escalate
    amount: int = 0
    reason: str = ""
    rule: str = ""                  # short machine-readable rule id, e.g. "damage_in_window"
    citations: list = field(default_factory=list)
    needs_warranty_lookup: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


def _days(start: str, end: str) -> float:
    return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() / 86400


def _limit(amount: int, params: dict, doc: str, reason: str, rule: str, cites: list) -> Decision:
    """Eligible refund: automatic up to the policy limit, otherwise a human must approve."""
    limit = params["auto_refund_limit"]
    if amount > limit:
        return Decision("approval", amount, f"{reason} Rs {amount:,} is above the Rs {limit:,} automatic limit, "
                                            f"so a supervisor must approve.", rule, cites + [f"{doc} §S5"])
    return Decision("refund", amount, reason, rule, cites)


def decide(*, complaint_type: str, order: dict, customer: dict, payment: dict, policy: dict,
           received_at: str, logistics: dict | None = None) -> Decision:
    """policy = {'doc': 'POL-STD-V2', 'params': {...}, 'citations': [...]} from the agentic retriever."""
    if not policy or not policy.get("params"):
        return Decision("escalate", reason="No applicable policy was found, so the system cannot decide.",
                        rule="no_policy")
    p, doc, cites = policy["params"], policy["doc"], list(policy.get("citations", []))
    price, ship = order["price"], order["shipping_fee"]

    # ---- checks that apply to every complaint
    if customer.get("refunds_last_90d", 0) >= p["repeat_claim_threshold"]:
        return Decision("escalate", reason=f"Customer has {customer['refunds_last_90d']} refunds in the last 90 days "
                                           f"(threshold {p['repeat_claim_threshold']}): risk team review.",
                        rule="repeat_claims", citations=[f"{doc} §S5"])
    if complaint_type != "duplicate_charge" and payment.get("refundable", 0) <= 0:
        return Decision("reject", reason=f"This order was already refunded (Rs {payment.get('refunded_total', 0):,}); "
                                         f"nothing is left to refund.", rule="already_refunded",
                        citations=[f"{doc} §S5"])

    # ---- duplicate charge
    if complaint_type == "duplicate_charge":
        caps = payment.get("captures", [])
        if len(caps) < 2:
            return Decision("reject", reason="Only one charge was found for this order.", rule="no_duplicate",
                            citations=cites)
        extra = min(sum(c["amount"] for c in caps[1:]), payment["refundable"])
        return _limit(extra, p, doc, f"The order was charged {len(caps)} times; the extra charge is refunded in full.",
                      "duplicate_charge", cites)

    # ---- not delivered: needs the logistics partner's report (A2A)
    if complaint_type == "not_delivered":
        rep = (logistics or {}).get("report")
        if not rep or not rep.get("found"):
            return Decision("escalate", reason="The courier could not report on this parcel.",
                            rule="no_logistics_report", citations=cites)
        if rep["status"] == "lost":
            return _limit(price + ship, p, doc, "The courier reports the parcel lost; item price and shipping "
                                                 "are refunded.", "lost_parcel", cites)
        if rep["status"] == "in_transit":
            eta = rep.get("eta")
            if eta and received_at[:10] <= eta:
                return Decision("reject", reason=f"The parcel is still in transit and due by {eta}; it is not yet "
                                                 f"eligible for a refund.", rule="in_transit_not_due", citations=cites)
            return _limit(price + ship, p, doc, f"The parcel is overdue (expected {eta}).", "overdue", cites)
        proof = rep.get("proof") or {}
        valid = bool(proof.get("photo") or proof.get("signature")) and \
            float(proof.get("gps_distance_m", 1e9)) <= p["pod_gps_tolerance_m"]
        if valid:
            who = f" signed by {proof['signed_by']}" if proof.get("signed_by") else ""
            return Decision("reject", reason=f"The courier has valid proof of delivery (photo/signature{who}, "
                                             f"GPS {float(proof['gps_distance_m']):.0f} m from the address). "
                                             f"You can ask for a human review.", rule="valid_proof", citations=cites)
        return _limit(price + ship, p, doc, f"No valid proof of delivery (photo {proof.get('photo')}, signature "
                                             f"{proof.get('signature')}, GPS {float(proof.get('gps_distance_m', 0)):.0f} m); "
                                             f"item price and shipping are refunded.", "no_valid_proof", cites)

    if not order.get("delivered_at"):
        return Decision("escalate", reason="The order has no delivery date, so the return window cannot be checked.",
                        rule="no_delivery_date", citations=cites)
    age = _days(order["delivered_at"], received_at)

    # ---- damaged / defective / wrong item
    if complaint_type in ("damaged", "wrong_item"):
        window = p["damage_report_days"]
        if age <= window:
            what = "Wrong item" if complaint_type == "wrong_item" else "Damaged or defective item"
            return _limit(price + ship, p, doc, f"{what} reported {age:.1f} days after delivery (within {window}); "
                                                 f"item price and shipping are refunded.",
                          f"{complaint_type}_in_window", cites)
        months = WARRANTY_MONTHS.get(order["category"])
        if complaint_type == "damaged" and months and age <= months * 30.4:
            return Decision("reject", reason=f"Reported {age:.0f} days after delivery, past the {window}-day refund "
                                             f"window. The item is under its {months}-month warranty: repair or "
                                             f"replacement through the service centre.",
                            rule="warranty_not_refund", citations=cites, needs_warranty_lookup=True)
        return Decision("reject", reason=f"Reported {age:.0f} days after delivery, past the {window}-day window.",
                        rule="report_window_passed", citations=cites)

    # ---- change of mind
    if complaint_type == "change_of_mind":
        if order["category"] in p["non_returnable"]:
            return Decision("reject", reason=f"{order['category'].replace('_', ' ').capitalize()} items cannot be "
                                             f"returned for change of mind.", rule="non_returnable", citations=cites)
        window = p["change_of_mind_days"]
        if age <= window:
            return _limit(price, p, doc, f"Return requested {age:.1f} days after delivery (within {window}); the item "
                                          f"price is refunded (shipping is not).", "change_of_mind_in_window", cites)
        return Decision("reject", reason=f"Return requested {age:.1f} days after delivery, past the {window}-day "
                                         f"window.", rule="return_window_passed", citations=cites)

    return Decision("escalate", reason="This is not a refund request the system can decide.", rule="not_refund")
