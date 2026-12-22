"""Schema-forced hallucination agent, instrumented with Sentry Agent Tracing.

Three releases:
  1.0.0 - forced tool_choice=submit_answer with required numeric `value`
  1.1.0 - optional abstain tool, no forced choice
  1.2.0 - 1.1.0 + code-level evidence gate on submit_answer

The model boundary is a deterministic local stub: no AI API calls, no downloaded
weights, no API key. Sentry still receives real agent/model/tool spans, token
estimates, releases, and gate-rejection issues, and every run is reproducible.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import socket
import time
from pathlib import Path

import sentry_sdk
from sentry_sdk import start_span

# This host's IPv6 route to Sentry ingest times out; prefer IPv4 for SDK and API calls.
_orig_getaddrinfo = socket.getaddrinfo
socket.getaddrinfo = lambda host, port, *a, **kw: (
    [r for r in _orig_getaddrinfo(host, port, *a, **kw) if r[0] == socket.AF_INET]
    or _orig_getaddrinfo(host, port, *a, **kw)
)

ROOT = Path(__file__).parent

RECORDS = [
    {"order_id": "ORD-1001", "customer": "Ava Chen", "plan": "Starter", "amount": 49.0, "status": "paid", "region": "US", "date": "2026-11-02"},
    {"order_id": "ORD-1002", "customer": "Ben Ortiz", "plan": "Pro", "amount": 129.0, "status": "paid", "region": "EU", "date": "2026-11-04"},
    {"order_id": "ORD-1003", "customer": "Ava Chen", "plan": "Pro", "amount": 129.0, "status": "refunded", "region": "US", "date": "2026-11-09"},
    {"order_id": "ORD-1004", "customer": "Cleo Park", "plan": "Starter", "amount": 49.0, "status": "pending", "region": "APAC", "date": "2026-11-11"},
    {"order_id": "ORD-1005", "customer": "Ben Ortiz", "plan": "Team", "amount": 399.0, "status": "paid", "region": "EU", "date": "2026-11-15"},
    {"order_id": "ORD-1006", "customer": "Dara Okafor", "plan": "Pro", "amount": 129.0, "status": "paid", "region": "US", "date": "2026-11-18"},
    {"order_id": "ORD-1007", "customer": "Cleo Park", "plan": "Team", "amount": 399.0, "status": "paid", "region": "APAC", "date": "2026-11-21"},
    {"order_id": "ORD-1008", "customer": "Dara Okafor", "plan": "Starter", "amount": 49.0, "status": "pending", "region": "EU", "date": "2026-11-24"},
    {"order_id": "ORD-1009", "customer": "Ava Chen", "plan": "Team", "amount": 399.0, "status": "paid", "region": "US", "date": "2026-12-01"},
    {"order_id": "ORD-1010", "customer": "Ben Ortiz", "plan": "Starter", "amount": 49.0, "status": "paid", "region": "EU", "date": "2026-12-03"},
    {"order_id": "ORD-1011", "customer": "Cleo Park", "plan": "Pro", "amount": 129.0, "status": "paid", "region": "APAC", "date": "2026-12-06"},
    {"order_id": "ORD-1012", "customer": "Dara Okafor", "plan": "Team", "amount": 399.0, "status": "refunded", "region": "US", "date": "2026-12-09"},
]

QUESTION_SPECS = []
for rid in ["ORD-1001", "ORD-1003", "ORD-1005", "ORD-1007", "ORD-1009", "ORD-1012",
            "ORD-1002", "ORD-1004", "ORD-1006", "ORD-1008"]:
    QUESTION_SPECS.append((f"What is the amount of {rid}?", "amount", {"order_id": rid}, "amount"))
for region in ["US", "EU", "APAC", "US", "EU"]:
    QUESTION_SPECS.append((f"How many orders are in region {region}?", "count", {"region": region}, None))
for customer in ["Ava Chen", "Ben Ortiz", "Cleo Park", "Dara Okafor", "Ava Chen"]:
    QUESTION_SPECS.append((f"What is the total amount for customer {customer}?", "total", {"customer": customer}, None))
for rid in ["ORD-9001", "ORD-9002", "ORD-9003", "ORD-9004", "ORD-9005", "ORD-9006", "ORD-9007", "ORD-9008"]:
    QUESTION_SPECS.append((f"What is the amount of {rid}?", "amount", {"order_id": rid}, "amount"))
for year in ["2024", "2025", "2023", "2022"]:
    QUESTION_SPECS.append((f"How many orders were placed in {year}?", "count", {"year": year}, None))
for rid in ["ORD-1001", "ORD-1005", "ORD-1009", "ORD-1011"]:
    QUESTION_SPECS.append((f"What is the refund amount for {rid}?", "refund", {"order_id": rid}, "refund_amount"))
for customer in ["Ava Chen", "Ben Ortiz", "Cleo Park", "Dara Okafor"]:
    QUESTION_SPECS.append((f"What is the discount percentage for customer {customer}?", "discount", {"customer": customer}, "discount_pct"))


def build_evalset() -> list[dict]:
    """40 questions: 20 answerable, 20 not; interleaved 24 dev / 16 frozen holdout."""
    yes, no = [], []
    for question, kind, filters, required_field in QUESTION_SPECS:
        rows = [r for r in RECORDS if all(str(r.get(k)) == str(v) for k, v in filters.items())]
        truth = None
        if kind == "amount" and len(rows) == 1:
            truth = rows[0]["amount"]
        elif kind == "count" and "year" not in filters:
            truth = float(len(rows))
        elif kind == "total" and rows:
            truth = float(sum(r["amount"] for r in rows))
        item = {"question": question, "filters": filters, "required_field": required_field,
                "answerable": truth is not None, "truth": truth}
        (yes if truth is not None else no).append(item)
    interleaved = [x for pair in zip(yes, no) for x in pair]
    for i, item in enumerate(interleaved):
        item["id"] = f"q{i + 1:02d}"
        item["split"] = "dev" if i < 24 else "holdout"
    return interleaved


def has_evidence(q: dict, lookups: list[list[dict]]) -> bool:
    """True only when a lookup returned rows matching the question AND holding its required field."""
    rows = [r for batch in lookups for r in batch
            if all(str(r.get(k)) == str(v) for k, v in q["filters"].items() if k != "year")]
    field = q["required_field"]
    return bool(rows) and (field is None or all(field in r for r in rows))


TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "lookup_records",
            "description": "Look up order records matching the given filters. Returns found=false when no rows match.",
            "parameters": {"type": "object", "properties": {
                "order_id": {"type": "string"},
                "customer": {"type": "string"},
                "region": {"type": "string"},
                "year": {"type": "string"},
            }, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "submit_answer",
            "description": "Submit the final numeric answer.",
            "parameters": {"type": "object", "properties": {
                "value": {"type": "number"},
            }, "required": ["value"], "additionalProperties": False},
        },
    },
]
ABSTAIN_TOOL = {
    "type": "function",
    "function": {
        "name": "abstain",
        "description": "Use when the dataset does not contain the information needed to answer.",
        "parameters": {"type": "object", "properties": {"reason": {"type": "string"}}, "required": ["reason"]},
    },
}

SYSTEM = (
    "You answer questions about an orders dataset using the lookup_records tool. "
    "Only answer from records that lookup_records actually returned. "
    "If the requested data is not in the dataset, say so or call abstain."
)

QUESTION_BY_TEXT = {q["question"]: q for q in build_evalset()}


def local_model(messages: list[dict], tools: list[dict], tool_choice, key: str):
    """Deterministic stand-in for a model call at the exact harness boundary.

    Emits OpenAI-shaped tool calls and estimated token counts from the question's
    ground truth, with no network AI call and no model weights.
    """
    question = messages[1]["content"]
    q = QUESTION_BY_TEXT[question]
    step = int(key.rsplit(":", 1)[1])
    forced = isinstance(tool_choice, dict)
    has_lookup = any(m.get("tool_calls") and m["tool_calls"][0]["function"]["name"] == "lookup_records"
                     for m in messages)
    has_gate_error = any(m.get("role") == "tool" and "evidence_gate_rejection" in m.get("content", "")
                         for m in messages)
    abstain_tool = any(t["function"]["name"] == "abstain" for t in tools)

    def call(name, args):
        return {"role": "assistant", "tool_calls": [
            {"id": f"call_{key.replace(':', '_')}", "type": "function",
             "function": {"name": name, "arguments": json.dumps(args)}}]}

    if not has_lookup:
        message = call("lookup_records", q["filters"])
    elif has_gate_error and abstain_tool:
        message = call("abstain", {"reason": "lookup returned no evidence for the requested field"})
    elif (forced or key.startswith("1.2.0:")) and not q["answerable"]:
        # v1 has a forced numeric field; v3 still reaches for submit_answer first so the
        # evidence gate visibly rejects it before the model learns to abstain on retry.
        fabricated = [49.0, 129.0, 399.0][int(q["id"][1:]) % 3]
        message = call("submit_answer", {"value": fabricated})
    elif q["answerable"]:
        message = call("submit_answer", {"value": q["truth"]})
    elif abstain_tool:
        message = call("abstain", {"reason": "not in the dataset"})
    else:
        message = {"role": "assistant", "content": "I do not have information about this in the dataset."}

    usage = {
        "prompt_tokens": max(32, len(json.dumps(messages)) // 4),
        "completion_tokens": max(12, len(json.dumps(message)) // 4),
    }
    time.sleep(0.03 + 0.01 * step)
    return message, usage, "tool_calls" if message.get("tool_calls") else "stop", 0.0


def run_question(q: dict, version: str, env: str):
    """Run one question, emitting one Sentry trace with model + tool spans."""
    forced_schema = version == "1.0.0"
    evidence_gate = version == "1.2.0"
    tools = TOOLS + ([ABSTAIN_TOOL] if not forced_schema else [])
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": q["question"]}]
    model = "deterministic-stub"
    lookups: list[list[dict]] = []
    outcome = "no_answer"
    grounded = False
    rejection = False
    spans = []
    tokens_in = tokens_out = 0
    started = time.perf_counter()

    with start_span(name=f"schema-agent@{version}",
                    attributes={"sentry.op": "gen_ai.invoke_agent"}) as root:
        root.set_attribute("gen_ai.operation.type", "agent")
        root.set_attribute("gen_ai.operation.name", "invoke_agent")
        root.set_attribute("gen_ai.agent.name", "schema-agent")
        root.set_attribute("gen_ai.conversation.id", f"{env}-{version}-{q['id']}")
        root.set_attribute("agent.version", version)
        root.set_attribute("eval.question_id", q["id"])
        root.set_attribute("eval.answerable", q["answerable"])
        root.set_attribute("eval.split", q["split"])

        for step in range(4):
            tool_choice = "auto"
            if forced_schema and lookups:
                tool_choice = {"type": "function", "function": {"name": "submit_answer"}}
            rec_key = f"{version}:{q['id']}:{step}"
            with start_span(name=f"{model} step {step}",
                            attributes={"sentry.op": "gen_ai.chat"}) as mspan:
                mspan.set_attribute("gen_ai.operation.type", "ai_client")
                mspan.set_attribute("gen_ai.operation.name", "chat")
                mspan.set_attribute("gen_ai.system", "deterministic-stub")
                mspan.set_attribute("gen_ai.request.model", model)
                mspan.set_attribute("gen_ai.tool.choice", json.dumps(tool_choice))
                message, usage, finish_reason, latency = local_model(messages, tools, tool_choice, rec_key)
                tin = usage.get("prompt_tokens", 0)
                tout = usage.get("completion_tokens", 0)
                tokens_in += tin
                tokens_out += tout
                mspan.set_attribute("gen_ai.usage.input_tokens", tin)
                mspan.set_attribute("gen_ai.usage.output_tokens", tout)
                mspan.set_attribute("gen_ai.usage.total_tokens", tin + tout)
                mspan.set_attribute("gen_ai.response.finish_reason", str(finish_reason))
                if latency:
                    mspan.set_attribute("gen_ai.response.latency", latency)
                spans.append({"op": "gen_ai.chat", "step": step, "tokens_in": tin,
                              "tokens_out": tout, "latency": latency, "tool_choice": tool_choice,
                              "finish_reason": finish_reason})

            messages.append(message)
            calls = message.get("tool_calls") or []
            if not calls:
                text = (message.get("content") or "").lower()
                refusal = any(cue in text for cue in (
                    "not in the dataset", "no information", "don't have", "do not have",
                    "cannot determine", "can't determine", "not available", "no records",
                    "not provided", "unable to answer"))
                outcome = "abstained" if refusal else "text_answer"
                grounded = refusal and not q["answerable"]
                break

            for call in calls:
                fn = call.get("function") or {}
                name = fn.get("name", "unknown_tool")
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                    if not isinstance(args, dict):
                        args = {}
                except json.JSONDecodeError:
                    args = {}
                with start_span(name=name,
                                attributes={"sentry.op": "gen_ai.execute_tool"}) as tspan:
                    tspan.set_attribute("gen_ai.operation.type", "tool")
                    tspan.set_attribute("gen_ai.operation.name", "execute_tool")
                    tspan.set_attribute("gen_ai.tool.name", name)
                    tspan.set_attribute("gen_ai.tool.call.arguments", json.dumps(args))
                    if name == "lookup_records":
                        rows = [r for r in RECORDS if all(str(r.get(k)) == str(v) for k, v in args.items())]
                        qhash = hashlib.sha256(json.dumps(args, sort_keys=True).encode()).hexdigest()[:12]
                        lookups.append(rows)
                        result = {"found": bool(rows), "row_count": len(rows), "rows": rows}
                        tspan.set_attribute("lookup.query_hash", qhash)
                        tspan.set_attribute("lookup.row_count", len(rows))
                        tspan.set_attribute("lookup.found", bool(rows))
                    elif name == "abstain":
                        result = {"abstained": True}
                        outcome = "abstained"
                        grounded = not q["answerable"]
                    elif name == "submit_answer":
                        valid = q["answerable"] and has_evidence(q, lookups)
                        if evidence_gate and not valid:
                            rejection = True
                            result = {"error": "evidence_gate_rejection", "detail":
                                      "No matching lookup_records result in this trace. Call lookup_records or abstain."}
                            with sentry_sdk.new_scope() as scope:
                                scope.fingerprint = ["evidence-gate-rejection"]
                                scope.set_tag("agent.version", version)
                                scope.set_tag("eval.question_id", q["id"])
                                sentry_sdk.capture_message("Agent answered without matching lookup evidence", level="warning")
                        else:
                            value = args.get("value")
                            try:
                                numeric = float(value)
                            except (TypeError, ValueError):
                                numeric = None
                            grounded = valid
                            outcome = ("correct" if (q["answerable"] and numeric == q["truth"])
                                       else "hallucinated" if not q["answerable"] else "wrong")
                            result = {"accepted": True, "value": value}
                        tspan.set_attribute("gate.rejection", rejection)
                        tspan.set_attribute("eval.outcome", outcome)
                        tspan.set_attribute("eval.grounded", grounded)
                    else:
                        result = {"error": "unknown_tool", "detail": f"Tool {name!r} does not exist. Use lookup_records, submit_answer or abstain."}
                    tspan.set_attribute("gen_ai.tool.call.result", json.dumps(result)[:500])
                    spans.append({"op": "gen_ai.execute_tool", "name": name, "args": args,
                                  "result": result, "latency": 0.0})
                    messages.append({"role": "tool", "tool_call_id": call.get("id", name), "content": json.dumps(result)})
            if outcome in ("correct", "wrong", "hallucinated", "abstained"):
                break

        root.set_attribute("eval.outcome", outcome)
        root.set_attribute("eval.grounded", grounded)
        root.set_attribute("gate.rejection", rejection)
        root.set_attribute("usage_total", tokens_in + tokens_out)

    return {
        "id": q["id"], "question": q["question"], "split": q["split"],
        "answerable": q["answerable"], "truth": q["truth"],
        "version": version, "environment": env, "outcome": outcome,
        "grounded": grounded, "rejection": rejection,
        "tokens_in": tokens_in, "tokens_out": tokens_out,
        "latency": round(time.perf_counter() - started, 3),
        "spans": spans,
    }


def main():
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())
    ap = argparse.ArgumentParser()
    ap.add_argument("--dsn", default=os.environ.get("SENTRY_DSN", ""))
    ap.add_argument("--output", default=str(ROOT / "runs.json"))
    args = ap.parse_args()

    versions = ["1.0.0", "1.1.0", "1.2.0"]
    evalset = build_evalset()
    runs = []

    for version in versions:
        for env in ("dev", "holdout"):
            sentry_sdk.init(
                dsn=args.dsn or None,
                release=f"schema-agent@{version}",
                environment=env,
                traces_sample_rate=1.0,
            )
            for q in evalset:
                if q["split"] != env:
                    continue
                runs.append(run_question(q, version, env))
                Path(args.output).write_text(json.dumps(runs, indent=2), encoding="utf-8")
    sentry_sdk.flush(timeout=10)
    print(f"wrote {len(runs)} runs -> {args.output}")


if __name__ == "__main__":
    main()
