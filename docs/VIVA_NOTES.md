# Viva notes: refund resolution agent

One page per idea: the simple version first, then the detail examiners ask about.

## 1. The problem in one line
Support staff jump between order, payment and policy screens; decisions vary. The agent does the
same six steps every time and explains each decision with a policy citation.

## 2. Walk one complaint through (TC02, the mixer grinder)
1. **guard_input**: no injection, no human request → continue
2. **understand**: "came damaged, motor does not work" → `damaged`, order `ORD-5002`
3. **fetch_order**: MCP `get_order(ORD-5002, C202)` (only works because C202 owns it); `get_payment` → Rs 3,299 refundable
4. **retrieve_policy**: region IN-STANDARD, delivered 13 Dec → filter picks **POL-STD-V2**; BM25 finds §S2; grade passes
5. **decide**: reported 1.9 days after delivery ≤ 3-day window → eligible for 3,299 + 0; 3,299 > 2,000 limit → **approval**
6. **human_approval**: `interrupt()` pauses the run; supervisor types y/n
7. **refund**: guardrail checks (owner, ≤ refundable, approved, key) → MCP `create_refund` with key `ORD-5002|damaged|…`
8. **reply**: "We have refunded Rs 3,299 … (Policy: POL-STD-V2 §S2, §S5)"; output guard checks citations and amount

## 3. Likely questions

**Why is the decision made by rules, not the LLM?**
The brief demands consistency (≥ 18/20) and "never above the limit". A rules engine gives the same
answer every time and can be proven never to exceed the limit. The LLM is used where language
understanding helps (classifying the complaint) and is restricted to a fixed label set.

**Then where is the "intelligence"?**
In the agentic parts: the retriever decides where to look, grades its own results and rewrites weak
queries; the workflow branches, retries, pauses for a human and escalates when evidence is missing.

**How do you guarantee no second refund?** (the must-pass)
Idempotency key = order + reason (not the ticket, so a re-sent complaint gets the same key). Stored
in a UNIQUE column; check and insert run inside one locked SQLite transaction. Proven by: same key
twice, retry after a lost reply, 5 simultaneous calls, new key over-refunding, key reused with a
different amount, and in the evaluation all 20 complaints sent again → 0 new refunds.
A real example in the evaluation audit log: TC20's repeat (`TKT-720-DUP`) reached `create_refund`
and got `replayed: true`, the original refund.

**What is the dangerous retry case?**
The refund succeeds but the reply is lost. A naive retry pays again. Ours retries with the same key
and gets the existing refund back. Demo: `python run_agent.py --case TC01 --lost-response --reset`.

**What is MCP? Why two servers?**
A standard protocol for an agent to use tools. Each server is its own process announcing its tools.
Orders are read-only; payments hold the only write tool. Tool annotations mark read vs write, and
ownership is enforced inside the order server, not in a prompt.

**MCP vs A2A?**
MCP = agent ↔ tool (our own systems). A2A = agent ↔ agent (a partner company). The courier is a
separate agent with an Agent Card at `/.well-known/agent-card.json`; we send it a message, it runs a
task (submitted → working → completed) and attaches a `delivery_report` artifact. It reports facts;
our policy judges them.

**Why is your RAG "agentic"?**
Route (which sources) → filter (region + date) → search → grade → rewrite (max 2) → cite or "I don't
know". Example: "I never received my smartwatch" fails at first (policy says "not delivered"), the
rewrite adds domain terms and finds §S3. Example of grading: for a jeans return, the gift-card FAQ
scored highest but was rejected for not covering "change of mind".

**How do you handle policy by date?**
A metadata filter on delivery date before the search. TC05 (delivered Sep, v1, 10 days) → refund;
TC06 (delivered Oct, v2, 7 days) → reject, both on day 8.

**Where are the branch, the loop and the human step?**
Branch: conditional edges after `decide` (and early exits to `reply`). Loop: `refund → refund` on a
payment failure, max 3 attempts, same key. Human step: `interrupt()` in `human_approval`; the
checkpointer saves the state and the run resumes from that node with the supervisor's answer.

**Guardrails at the four points?**
Input (injection, human request, card masking) · retrieval (evidence, region, citations) · tool call
(owner, ≤ refundable, ≤ limit unless approved, key) · output (only retrieved citations, decided
amount, no promises) · plus ownership at the data source and the JSONL audit log.

**What if the KB has no answer?**
Retrieval returns found=false; the system escalates and says a person will help. It never answers
policy from the LLM's general knowledge.

**Limitations you'd fix next?**
Embedding search for a large KB; a web approval queue instead of the console; real payment gateway
with its own idempotency; per-courier reliability from outcome history.
