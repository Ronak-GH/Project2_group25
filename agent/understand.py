"""
Step 1 of the workflow: understand the complaint.

Produces: complaint_type (one of COMPLAINT_TYPES), the order ID mentioned, and which method was used.

Two methods:
  * llm   - the local Qwen model (via Ollama + LangChain) reads the message and answers in JSON,
            restricted to the fixed label set, temperature 0.
  * rules - a keyword classifier. Deterministic and instant.

UNDERSTAND_MODE=auto (default) uses the LLM when Ollama is reachable and falls back to rules when it
is not, or when the LLM returns anything outside the label set. The order ID is always taken with a
regular expression, so the LLM can never invent one.
"""
from __future__ import annotations

import json
import os
import re
import urllib.request

COMPLAINT_TYPES = ["damaged", "wrong_item", "not_delivered", "change_of_mind", "duplicate_charge", "question"]
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "qwen3:4b")

# checked in this order: the first group with a match wins
KEYWORDS = [
    ("duplicate_charge", ["charged twice", "double charged", "charged two times", "charged me twice", "extra charge",
                          "deducted twice", "paid twice"]),
    ("wrong_item",       ["wrong item", "instead", "different item", "different product", "not what i ordered"]),
    ("not_delivered",    ["never received", "not received", "haven't received", "have not received", "didn't receive",
                          "did not receive", "never got", "nothing came", "not delivered", "never arrived",
                          "where is my", "not arrived"]),
    ("damaged",          ["damaged", "broken", "cracked", "not working", "stopped working", "defective", "faulty",
                          "does not work", "doesn't work", "torn", "leaking"]),
    ("change_of_mind",   ["return", "changed my mind", "change my mind", "don't like", "do not like", "does not fit",
                          "doesn't fit", "not what i expected", "don't need", "do not need", "no longer need"]),
]

PROMPT = """You classify customer-support messages for an online shop.
Return ONLY JSON: {{"complaint_type": "<label>"}}
Labels:
- damaged: item arrived broken/defective or stopped working
- wrong_item: received a different item than ordered
- not_delivered: parcel not received / never arrived
- change_of_mind: wants to return an item that is fine (does not fit, does not like it, no longer needed)
- duplicate_charge: charged more than once for one order
- question: anything else
Message: \"\"\"{message}\"\"\""""


def extract_order_id(message: str) -> str | None:
    m = re.search(r"ORD-\d{4}", message.upper())
    return m.group(0) if m else None


def classify_rules(message: str) -> str:
    text = message.lower()
    for label, cues in KEYWORDS:
        if any(c in text for c in cues):
            return label
    return "question"


def ollama_available(timeout: float = 1.5) -> bool:
    try:
        with urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=timeout) as r:
            models = [m["name"] for m in json.loads(r.read())["models"]]
        return any(m.startswith(OLLAMA_MODEL.split(":")[0]) for m in models)
    except Exception:
        return False


def classify_llm(message: str) -> str | None:
    from langchain_ollama import ChatOllama

    kw = dict(model=OLLAMA_MODEL, base_url=OLLAMA_URL, temperature=0, format="json")
    if OLLAMA_MODEL.startswith("qwen3"):
        kw["reasoning"] = False                      # no long <think> block: faster on a laptop CPU
    reply = ChatOllama(**kw).invoke(PROMPT.format(message=message[:1500])).content
    reply = re.sub(r"<think>.*?</think>", "", str(reply), flags=re.S)
    try:
        label = json.loads(re.search(r"\{.*\}", reply, re.S).group(0)).get("complaint_type")
    except Exception:
        return None
    return label if label in COMPLAINT_TYPES else None


def understand(message: str, mode: str | None = None) -> dict:
    mode = (mode or os.environ.get("UNDERSTAND_MODE", "auto")).lower()
    rules_label = classify_rules(message)
    result = {"order_id": extract_order_id(message), "complaint_type": rules_label, "method": "rules",
              "rules_label": rules_label}
    if mode in ("auto", "llm") and (mode == "llm" or ollama_available()):
        try:
            label = classify_llm(message)
        except Exception as e:                       # Ollama down, timeout, ...
            result["llm_error"] = str(e)[:200]
            label = None
        if label in COMPLAINT_TYPES:                 # never trust a label outside the fixed set
            result.update(complaint_type=label, method=f"llm:{OLLAMA_MODEL}", llm_label=label)
        else:
            result["method"] = "rules (LLM unavailable or invalid answer)"
    return result
