"""Agentic RAG: right policy by region and date, routing, grading, rewriting, citations, 'I don't know'."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.rag import MAX_REWRITES, AgenticRetriever  # noqa: E402

R = AgenticRetriever()


def test_date_picks_policy_version():
    # TC05 vs TC06: same region, same question, delivered either side of 1 Oct 2026
    sep = R.retrieve("I want to return these jeans", "change_of_mind", "IN-STANDARD", "2026-09-26T15:00")
    octo = R.retrieve("I want to return these sneakers", "change_of_mind", "IN-STANDARD", "2026-10-05T13:20")
    assert sep.policy_doc == "POL-STD-V1" and sep.policy_params["change_of_mind_days"] == 10
    assert octo.policy_doc == "POL-STD-V2" and octo.policy_params["change_of_mind_days"] == 7


def test_region_picks_policy():
    r = R.retrieve("The air purifier is broken", "damaged", "IN-REMOTE", "2026-12-10T10:30")
    assert r.policy_doc == "POL-RMT-V1" and r.policy_params["damage_report_days"] == 7
    assert r.citations == ["POL-RMT-V1 §S2"]


def test_routing_chooses_sources():
    assert R.retrieve("broken", "damaged", "IN-STANDARD", "2026-12-14").sources == ["policy", "warranty"]
    assert R.retrieve("how long do refunds take?", "question", None, None).sources == ["faq", "warranty"]


def test_weak_query_is_rewritten_then_passes():
    r = R.retrieve("I never received my smartwatch, order ORD-5009.", "not_delivered", "IN-STANDARD", "2026-12-15")
    assert r.found and r.citations == ["POL-STD-V2 §S3"]
    assert len(r.queries) == 2                       # original failed the grade, rewrite 1 passed
    assert any(line.startswith("REWRITE 1") for line in r.trace)


def test_rewrites_are_bounded_and_unknown_says_dont_know():
    r = R.retrieve("Do you ship to Nepal?", "question", None, None)
    assert not r.found and r.citations == [] and r.policy_params == {}
    assert len(r.queries) <= MAX_REWRITES + 1
    assert "I don't know" in r.trace[-1]


def test_no_policy_for_unknown_region_means_no_answer():
    r = R.retrieve("broken item", "damaged", "IN-MARS", "2026-12-14")
    assert r.policy_doc is None and not r.policy_params


def test_warranty_follow_up_lookup():
    r = R.retrieve("My wireless earbuds stopped working", "warranty", "IN-STANDARD", "2026-11-20")
    assert r.found and r.citations == ["WAR-01 §W2"]


def test_faq_answer_is_cited():
    r = R.retrieve("My smartwatch battery drains quickly, what can I do?", "question", None, None)
    assert r.found and r.citations == ["FAQ-01 §F3"]
