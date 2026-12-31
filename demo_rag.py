"""
Day 2 demo: watch the agentic retriever route, filter, search, grade, rewrite and cite.

    python demo_rag.py
"""
from agent.rag import AgenticRetriever

EXAMPLES = [
    ("TC05: jeans returned on day 8, delivered in September",
     "These jeans are not what I expected. I'd like to return them.", "change_of_mind", "IN-STANDARD", "2026-09-26"),
    ("TC06: sneakers returned on day 8, delivered in October",
     "I don't like the sneakers, please refund.", "change_of_mind", "IN-STANDARD", "2026-10-05"),
    ("TC09: parcel never arrived (weak query, gets rewritten)",
     "I never received my smartwatch, order ORD-5009.", "not_delivered", "IN-STANDARD", "2026-12-15"),
    ("Question the knowledge base cannot answer",
     "Do you ship to Nepal?", "question", None, None),
]

r = AgenticRetriever()
for title, query, ctype, region, date in EXAMPLES:
    res = r.retrieve(query, ctype, region, date)
    print(f"\n=== {title}")
    for line in res.trace:
        print("  " + line)
    if res.found:
        print(f"  PARAMS: {res.policy_params}" if res.policy_params else "")
        for h in res.hits:
            print(f"  CITE {h['citation']} ({h['title']}): {h['text'][:110]}…")
