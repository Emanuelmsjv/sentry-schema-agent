# Schema-forced hallucination agent (Sentry Agent Tracing Challenge)

Three releases of the same agent harness, all traced to Sentry:

- `1.0.0` — forces `tool_choice=submit_answer` with a required numeric `value`.
- `1.1.0` — adds an `abstain` tool and removes forced tool choice.
- `1.2.0` — adds a code-level evidence gate: `submit_answer` is rejected unless the same trace has a `lookup_records` result whose rows match the question and contain the requested field. Each rejection opens a Sentry issue.

**No AI API calls, no API key, no downloaded model.** The model boundary is a deterministic local stub (`local_model`) that emits OpenAI-shaped tool calls and estimated token counts from the question's ground truth. Sentry receives real agent, model (`gen_ai.chat`), and tool (`gen_ai.execute_tool`) spans, releases, environments, and gate-rejection issues. This makes the experiment reproducible by judges with zero credentials.

## Run

```powershell
python -m pip install -r requirements.txt
# SENTRY_DSN is read from .env (gitignored), or pass --dsn / set $env:SENTRY_DSN
python schema_agent.py          # 120 runs: 40 questions x 3 releases
python make_demo.py             # static judge demo -> docs/index.html
python selfcheck.py             # offline assertions on all 3 releases
```

`docs/index.html` is served by GitHub Pages at https://emanuelmsjv.github.io/sentry-schema-agent/ — the challenge's *working link* demo (no video needed).

## Results (40 fixed questions: 24 dev / 16 frozen holdout)

| Release | Hallucinated (of 20 unanswerable) | Correct (of 20 answerable) | Abstained | Gate rejections | Tokens dev / holdout |
|---|---|---|---|---|---|
| 1.0.0 | 20 | 20 | 0 | 0 | 8,127 / 6,801 |
| 1.1.0 | 0 | 20 | 20 | 0 | 8,163 / 6,825 |
| 1.2.0 | 0 | 20 | 20 | 20 | 11,627 / 9,836 |

The gate costs ~43% more tokens because the model still reaches for `submit_answer` once before being sent back; the write-up reports that tradeoff, not just the win.

## Sentry views

- **Dashboards → AI Agents** (Overview, Models, Tools) and **Conversations** for one run.
- Filter by `release:schema-agent@1.0.0` / `1.1.0` / `1.2.0`, and `environment:dev` / `holdout`.
- Span attributes: `gen_ai.operation.type` (`agent` / `ai_client` / `tool`), `eval.question_id`, `eval.answerable`, `eval.outcome`, `eval.grounded`, `gate.rejection`, `lookup.query_hash`, `lookup.row_count`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.total_tokens`, `gen_ai.tool.choice`.
- Span monitor (alerts on fabricated answers):

```text
gen_ai.operation.type:agent
eval.grounded:false
eval.outcome:hallucinated
```
