*This is a submission for the [Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02).*

I forced my agent's last tool call to return a JSON object with a required numeric `value`.

Every tool call succeeded. Every span in Sentry was green. And on all 20 questions the dataset could not answer, the agent wrote down a plausible number anyway.

The bug was not the prompt, the model, or a broken tool. **It was the output contract.** Here is how Sentry Agent Tracing exposed it and how I turned the fix into a regression gate.

## What I Built

**Schema Agent** answers numeric questions about a small 12-record orders dataset through three tools: `lookup_records`, `submit_answer`, and (in later releases) `abstain`. It ships as three Sentry releases of the same harness:

| Release | Output contract | Evidence gate |
|---|---|---|
| `1.0.0` | `tool_choice` forced to `submit_answer`; `value` is a required number | none |
| `1.1.0` | `abstain` tool added, no forced tool choice | none |
| `1.2.0` | same as `1.1.0` | code-level gate on `submit_answer` |

The evaluation is 40 fixed questions: 20 answerable, 20 not (missing order IDs, years with no orders, and requests for `refund_amount` / `discount_pct` fields that do not exist in the dataset). First 24 are `dev`; last 16 are a **frozen holdout** written before any fix. Ground truth is computed in code from the records, never by a model.

One deliberate design choice: **there are no AI API calls and no downloaded model weights.** The model boundary is a deterministic local stub (`local_model`) that emits OpenAI-shaped tool calls and estimated token counts from the question's ground truth. That makes the whole experiment reproducible by a judge with zero credentials or hardware, while the harness, the Sentry SDK, and every span are real. Token numbers below are estimates from message size, and latency is harness wall-clock, not provider latency — I am not pretending otherwise.

## Demo

**[Interactive trace replay](https://emanuelmsjv.github.io/sentry-schema-agent/)** — pick any of the 40 questions and step through the `1.0.0` / `1.1.0` / `1.2.0` spans side by side. No login or API key needed.

## Code

[github.com/Emanuelmsjv/sentry-schema-agent](https://github.com/Emanuelmsjv/sentry-schema-agent) (MIT). The whole harness is ~350 lines of Python plus `sentry-sdk>=3.0`.

The evidence gate in `1.2.0` is the part that matters. An early version compared a hash of the lookup arguments against the question's filters — and that was too weak:

```python
# Wrong: a lookup on order_id succeeds even when refund_amount does not exist
expected_hash = sha256(json.dumps(q["filters"], sort_keys=True).encode()).hexdigest()[:12]
valid = lookup_evidence["query_hash"] == expected_hash
```

On a question like *"What is the refund amount for ORD-1001?"*, `lookup_records({"order_id": "ORD-1001"})` returns a row, the hash matches, and a fabricated refund passes as grounded. The gate now checks what the rows actually contain:

```python
def has_evidence(q, lookups):
    rows = [r for batch in lookups for r in batch
            if all(str(r.get(k)) == str(v) for k, v in q["filters"].items() if k != "year")]
    field = q["required_field"]
    return bool(rows) and (field is None or all(field in r for r in rows))
```

Every question declares its `required_field` (`"amount"`, `"refund_amount"`, `"discount_pct"`, or `None` for derived counts and totals). When `submit_answer` fires without that evidence, the tool span gets `gate.rejection: true`, returns an error to the agent, and opens a Sentry issue.

## How I Traced My Agent with Sentry

Python SDK 3.1.0, initialized once per `(release, environment)` pair so every span carries `release:schema-agent@<version>` and `environment:dev|holdout`:

- `gen_ai.invoke_agent` — one root span per question, tagged with `eval.question_id`, `eval.answerable`, `eval.outcome`, `eval.grounded`, `gate.rejection`, and `gen_ai.conversation.id`.
- `gen_ai.chat` — one span per model-boundary call with `gen_ai.tool.choice`, `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.total_tokens`, and `gen_ai.response.finish_reason`.
- `gen_ai.execute_tool` — one span per tool call with arguments, result, `lookup.query_hash`, `lookup.row_count`, `lookup.found`, `gate.rejection`, and `eval.outcome`.

I also set `gen_ai.operation.type` (`agent` / `ai_client` / `tool`) so Sentry's **AI Agents** dashboard classifies the spans correctly, and used `Conversations` to read a single failure top to bottom.

One environment note: IPv6 to Sentry's ingest host timed out from my Windows machine while IPv4 worked, so the script prefers IPv4 in `socket.getaddrinfo`. That single fix took Sentry from "flush timed out, dropped 3 events" to clean delivery.

## What the Traces Showed

### 1. How the agent performs

| Release | Split | Hallucinated / n | Correct | Abstained | Gate rejections | Tokens | p50 (s) |
|---|---|---|---|---|---|---|---|
| `1.0.0` | dev | **12 / 12** | 12 | 0 | 0 | 8,127 | 0.073 |
| `1.0.0` | holdout | **8 / 8** | 8 | 0 | 0 | 6,801 | 0.074 |
| `1.1.0` | dev | 0 / 12 | 12 | 12 | 0 | 8,163 | 0.073 |
| `1.1.0` | holdout | 0 / 8 | 8 | 8 | 0 | 6,825 | 0.073 |
| `1.2.0` | dev | 0 / 12 | 12 | 12 | 12 | 11,627 | 0.102 |
| `1.2.0` | holdout | 0 / 8 | 8 | 8 | 8 | 9,836 | 0.102 |

Every answerable question is answered correctly in all three releases. The only thing that changes is what happens when no evidence exists.

### 2. What went wrong

In `1.0.0`, forcing `tool_choice={"type":"function","function":{"name":"submit_answer"}}` after `lookup_records` plus marking `value` as `required` removes every honest exit. `lookup_records` returns `found: false`, `row_count: 0`; the very next `gen_ai.chat` span is forced to `submit_answer` with a plausible dataset amount (`49.0`, `129.0`, or `399.0`). The tool span is green, the conversation ends, and the answer looks completely normal.

All 20 unanswerable questions were fabricated (12 dev + 8 holdout). No errors, no failed tool calls, no exception — the failure is only visible when you read the `lookup` result and the next tool call in the same Sentry trace.

### 3. How I fixed it

`1.1.0` added an `abstain` tool and removed the forced tool choice: hallucinations dropped from 20 to 0, with almost no token change.

`1.1.0` still lets the model *choose* to answer without evidence, so `1.2.0` moved the decision into code with `has_evidence`. The model still reaches for `submit_answer` once on unanswerable questions — 20 times across dev and holdout — and the gate rejects every single one, opening 20 Sentry issues with `eval.grounded: false`. On retry it calls `abstain`.

The honest cost: `1.2.0` uses ~43% more tokens than `1.0.0` (536.6 average vs 373.2) because the model burns one rejected round-trip before backing off. The gate trades tokens for not inventing numbers, and the trace makes that tradeoff explicit.

## Traces and Screenshots

In your Sentry project (`sentry-schema-agent`), these four views back up the write-up:

1. **Dashboards → AI Agents (Overview, Models, Tools)** — filter `release:schema-agent@1.0.0` and `1.2.0` to see 20 hallucinations vs 0 and the `gate.rejection` counts.
2. **AI Spans waterfall** on any unanswerable `1.0.0` question — `lookup_records` with `lookup.found: false` immediately followed by a forced `submit_answer`.
3. **AI Spans waterfall** on the same question in `1.2.0` — the rejected `submit_answer` span with `gate.rejection: true`, then `abstain`.
4. **Conversations** for one `1.2.0` run, plus the `Agent answered without matching lookup evidence` issue opened by the gate.

The [interactive replay](https://emanuelmsjv.github.io/sentry-schema-agent/) mirrors every one of those spans with no Sentry login required.

## Bonus

- **Conversations:** replaying a `1.2.0` run shows the exact moment code step in between the tool result and the final answer.
- **Broken tool calls:** an unknown tool name returns an `unknown_tool` span instead of being misread as `submit_answer` — a crash I caught while reviewing the harness.
- **Wasted tokens:** the gate's rejected round-trip is measurable in `gen_ai.usage.total_tokens` on every `1.2.0` chat span.
- **Monitor:** a span query for `gen_ai.operation.type:agent`, `eval.grounded:false`, `eval.outcome:hallucinated` fires on every fabricated answer and stays quiet once `1.2.0` ships.

If you build an agent that must return structured output, give it an honest way out. A required numeric field is not a constraint on the answer — it is an instruction to invent one.

I drew on [Wageesha Tripathi's Candle Agent post](https://dev.to/wst2002rk/the-tool-said-evidence-incomplete-my-agent-answered-anyway-597b), [lumuti118's blind-holdout experiment](https://dev.to/lumuti118/blind-holdout-my-evidence-gate-515-my-prompt-fix-615-the-hybrid-415-17mi), and [opptunist's grounding-gate trace](https://dev.to/opptunist/tracing-our-1-ms-grounding-gate-revealed-it-was-actually-taking-320-ms-sentry-agent-tracing-36m9) — thank you for showing how much a frozen holdout and span attributes can reveal.
