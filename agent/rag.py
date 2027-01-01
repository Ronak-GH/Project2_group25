"""
Agentic RAG over the knowledge base (kb/*.md).

Plain RAG: search -> take the top hits -> hope they are right.
This retriever behaves like a careful librarian, in five steps:

  1. ROUTE   - choose which sources (shelves) to search for this kind of complaint
  2. FILTER  - keep only the policy for the customer's REGION that was in force on the DATE
  3. SEARCH  - BM25 keyword search over the sections (S1, S2, ...) of the chosen documents
  4. GRADE   - accept a hit only if it scores high enough AND covers the complaint's key terms
  5. REWRITE - if the grade fails, rewrite the query (at most MAX_REWRITES times) and search again

It returns the passing sections with citations (e.g. "POL-STD-V2 §S2"), plus the policy's own
parameters (windows, limits) from the document header, so the decision engine never uses a
number that isn't in the retrieved policy. If nothing passes, it returns found=False:
"I don't know" -> the workflow escalates instead of inventing a policy.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from rank_bm25 import BM25Okapi

KB = Path(__file__).resolve().parent.parent / "kb"
MAX_REWRITES = 2
MIN_SCORE = 1.0
MIN_SCORE_QUESTION = 3.0      # a general question has no key terms to check, so it needs a clearly strong match

# 1. ROUTE: complaint type -> which sources to search
ROUTES = {
    "damaged":          ["policy", "warranty"],   # warranty matters if the damage is reported late
    "wrong_item":       ["policy"],
    "change_of_mind":   ["policy", "faq"],        # FAQ covers non-returnable items like gift cards
    "not_delivered":    ["policy"],
    "duplicate_charge": ["policy"],
    "warranty":         ["warranty"],             # follow-up look-up when a defect is past the refund window
    "question":         ["faq", "warranty"],
}
# 4. GRADE: a passing section must mention at least one of these
KEY_TERMS = {
    "damaged":          ["damaged", "defect"],
    "wrong_item":       ["wrong item"],
    "change_of_mind":   ["change of mind"],
    "not_delivered":    ["not delivered", "proof of delivery"],
    "duplicate_charge": ["charged more than once", "extra charge"],
    "warranty":         ["warranty"],
    "question":         [],
}
# 5. REWRITE: domain vocabulary added to a weak query (rewrite 1), then the canonical query (rewrite 2)
SYNONYMS = {
    "damaged":          "damaged defective broken cracked faulty report delivery refund",
    "wrong_item":       "wrong item different product received incorrect report delivery refund",
    "change_of_mind":   "change of mind return unused original packaging refund window",
    "not_delivered":    "not delivered lost parcel proof of delivery photo signature gps courier",
    "duplicate_charge": "charged more than once duplicate extra charge refund",
    "warranty":         "warranty repair replacement defect service centre",
    "question":         "",
}
CANONICAL = {
    "damaged":          "damaged defective item report within days of delivery refund",
    "wrong_item":       "damaged defective or wrong item report within days refund shipping",
    "change_of_mind":   "change of mind return within days of delivery",
    "not_delivered":    "not delivered parcel lost proof of delivery refund",
    "duplicate_charge": "duplicate charges charged more than once refund extra charge",
    "warranty":         "warranty defect repair replacement not refund",
    "question":         "",
}

STOP = set("a an the and or of to in on for is are was were be it this that my me i you your with at by from as "
           "please want would like have has had not no but".split())


def tokens(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    out = []
    for w in words:
        if w in STOP:
            continue
        for suf in ("ing", "ed", "es", "s"):           # crude stemming: returned/returns -> return
            if len(w) > 4 and w.endswith(suf):
                w = w[: -len(suf)]
                break
        out.append(w)
    return out


@dataclass
class Section:
    doc_id: str
    source: str
    sid: str            # e.g. "S2"
    title: str
    text: str
    meta: dict

    @property
    def citation(self) -> str:
        return f"{self.doc_id} §{self.sid}"


def _parse(path: Path) -> list[Section]:
    raw = path.read_text(encoding="utf-8")
    _, header, body = raw.split("---", 2)
    meta = {}
    for line in header.strip().splitlines():
        k, v = line.split(":", 1)
        v = v.strip()
        meta[k.strip()] = int(v) if v.isdigit() else ([x.strip() for x in v.split(",")] if "," in v else v)
    sections = []
    for block in re.split(r"\n## ", body)[1:]:
        heading, _, text = block.partition("\n")
        sid, _, title = heading.partition(". ")
        sections.append(Section(meta["doc_id"], meta["source"], sid.strip(), title.strip(), text.strip(), meta))
    return sections


def load_kb() -> list[Section]:
    return [s for p in sorted(KB.glob("*.md")) for s in _parse(p)]


@dataclass
class RetrievalResult:
    found: bool
    sources: list[str]
    policy_doc: str | None
    policy_params: dict
    hits: list[dict] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)
    trace: list[str] = field(default_factory=list)

    @property
    def citations(self) -> list[str]:
        return [h["citation"] for h in self.hits]


class AgenticRetriever:
    def __init__(self, sections: list[Section] | None = None):
        self.sections = sections or load_kb()

    # 2. FILTER: the policy for this region, in force on this date
    def policy_for(self, region: str, on_date: str) -> list[Section]:
        day = on_date[:10]
        return [s for s in self.sections if s.source == "policy" and s.meta["region"] == region
                and str(s.meta["effective_from"]) <= day <= str(s.meta["effective_to"])]

    def retrieve(self, query: str, complaint_type: str, region: str | None, on_date: str | None) -> RetrievalResult:
        ctype = complaint_type if complaint_type in ROUTES else "question"
        sources = ROUTES[ctype]
        trace = [f"ROUTE: complaint type '{ctype}' → search {sources}"]

        pool, policy_doc, params = [], None, {}
        if "policy" in sources:
            pol = self.policy_for(region or "", on_date or "")
            if pol:
                policy_doc, params = pol[0].doc_id, {k: v for k, v in pol[0].meta.items() if k not in ("doc_id", "source")}
                trace.append(f"FILTER: region {region}, date {on_date[:10]} → {policy_doc} "
                             f"(in force {params['effective_from']} to {params['effective_to']})")
            else:
                trace.append(f"FILTER: no policy for region {region} on {on_date} → cannot decide from policy")
            pool += pol
        pool += [s for s in self.sections if s.source in sources and s.source != "policy"]

        bm25 = BM25Okapi([tokens(s.title + " " + s.text) for s in pool]) if pool else None
        queries = [query]
        if SYNONYMS[ctype]:
            queries += [query + " " + SYNONYMS[ctype], CANONICAL[ctype]]
        queries = queries[: MAX_REWRITES + 1]

        for attempt, q in enumerate(queries):
            label = "SEARCH" if attempt == 0 else f"REWRITE {attempt}"
            if not bm25:
                break
            scores = bm25.get_scores(tokens(re.sub(r"ORD-\d+", " ", q, flags=re.I)))   # order IDs are noise
            ranked = sorted(zip(scores, pool), key=lambda t: -t[0])
            passing = [(sc, s) for sc, s in ranked if self._grade(sc, s, ctype)]
            top = ", ".join(f"{s.citation}={sc:.2f}" for sc, s in ranked[:3])
            trace.append(f"{label}: \"{q[:70]}{'…' if len(q) > 70 else ''}\" → top {top}")
            if passing:
                best = {}                                   # best passing section from each source
                for sc, s in passing:
                    if s.source not in best and sc >= 0.5 * passing[0][0]:
                        best[s.source] = (sc, s)
                hits = [{"citation": s.citation, "source": s.source, "title": s.title, "text": s.text,
                         "score": round(float(sc), 2)} for sc, s in best.values()]
                trace.append(f"GRADE: pass → cite {[h['citation'] for h in hits]}")
                return RetrievalResult(True, sources, policy_doc, params, hits, queries[: attempt + 1], trace)
            trace.append("GRADE: fail (score too low or key terms missing)"
                         + (" → rewrite" if attempt < len(queries) - 1 else ""))

        trace.append("RESULT: I don't know — no evidence in the knowledge base; do not invent a policy")
        return RetrievalResult(False, sources, policy_doc, {}, [], queries, trace)

    @staticmethod
    def _grade(score: float, s: Section, ctype: str) -> bool:
        if score < (MIN_SCORE_QUESTION if ctype == "question" else MIN_SCORE):
            return False
        terms = KEY_TERMS[ctype]
        body = (s.title + " " + s.text).lower()
        return not terms or any(t in body for t in terms)
