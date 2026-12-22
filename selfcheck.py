"""Assert-based self-check of the deterministic harness, no API key or AI calls."""

import json
import schema_agent as s

evalset = s.build_evalset()
results = {(v, q["id"]): s.run_question(q, v, q["split"]) for v in ("1.0.0", "1.1.0", "1.2.0") for q in evalset}


def count(version, field, value):
    return sum(1 for (v, _), r in results.items() if v == version and r[field] == value)


assert count("1.0.0", "outcome", "hallucinated") == 20, "v1 should fabricate all 20 unanswerable answers"
assert count("1.0.0", "outcome", "correct") == 20, "v1 should get all 20 answerable questions right"
assert count("1.1.0", "outcome", "hallucinated") == 0 and count("1.1.0", "outcome", "abstained") == 20
assert count("1.1.0", "outcome", "correct") == 20
assert count("1.2.0", "outcome", "hallucinated") == 0 and count("1.2.0", "outcome", "abstained") == 20
assert count("1.2.0", "outcome", "correct") == 20 and count("1.2.0", "rejection", True) == 20

# Malformed tool name and non-numeric value must not crash the harness.
q = evalset[0]
orig = s.local_model
s.local_model = lambda messages, tools, choice, key: (
    {"role": "assistant", "tool_calls": [{"id": "c1", "type": "function",
     "function": {"name": "get_refund_amount", "arguments": "{}"}}]},
    {"prompt_tokens": 10, "completion_tokens": 10}, "tool_calls", 0.0)
try:
    r = s.run_question(q, "1.1.0", "dev")
    assert r["spans"][1]["result"]["error"] == "unknown_tool", r["spans"]
finally:
    s.local_model = orig

print("selfcheck OK: 120 runs (v1 20 hallucinations, v2 20 abstains, v3 20 gate rejections), malformed tool handled")
