"""Build a self-contained static replay page from runs.json (no keys, no backend)."""

import json
from pathlib import Path

ROOT = Path(__file__).parent
runs = json.loads((ROOT / "runs.json").read_text())


def summarize(version, split):
    rs = [r for r in runs if r["version"] == version and r["split"] == split]
    hall = sum(1 for r in rs if r["outcome"] == "hallucinated")
    return {
        "n": len(rs), "hallucinated": hall,
        "correct": sum(1 for r in rs if r["outcome"] == "correct"),
        "abstained": sum(1 for r in rs if r["outcome"] == "abstained"),
        "rejections": sum(1 for r in rs if r["rejection"]),
        "tokens": sum(r["tokens_in"] + r["tokens_out"] for r in rs),
        "p50": sorted(r["latency"] for r in rs)[len(rs) // 2] if rs else 0,
    }


versions = ["1.0.0", "1.1.0", "1.2.0"]
by_q = {}
for r in runs:
    q = by_q.setdefault(r["id"], {"question": r["question"], "answerable": r["answerable"],
                                  "split": r["split"], "truth": r["truth"], "versions": {}})
    q["versions"][r["version"]] = r

rows = "\n".join(
    f"<tr><td>{v}</td><td>{s}</td>"
    f"<td class='{'bad' if d['hallucinated'] else 'ok'}'>{d['hallucinated']}/{d['n']}</td>"
    f"<td>{d['correct']}</td><td>{d['abstained']}</td><td>{d['rejections']}</td>"
    f"<td>{d['tokens']:,}</td><td>{d['p50']}</td></tr>"
    for v in versions for s in ("dev", "holdout") for d in [summarize(v, s)]
)

HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Schema-Forced Hallucination — Sentry Trace Replay</title>
<style>
:root{--bg:#0d1117;--card:#161b22;--line:#30363d;--txt:#e6edf3;--muted:#8b949e;--red:#f85149;--green:#3fb950;--blue:#58a6ff;--amber:#d29922}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--txt);font:14px/1.5 ui-sans-serif,system-ui,sans-serif}
header{padding:24px 32px;border-bottom:1px solid var(--line)}h1{margin:0 0 6px;font-size:22px}p.sub{margin:0;color:var(--muted)}
main{max-width:1280px;margin:0 auto;padding:24px 32px}
table{width:100%;border-collapse:collapse;margin:16px 0}th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line)}
th{color:var(--muted);font-size:12px;text-transform:uppercase;letter-spacing:.04em}
.bad{color:var(--red)}.ok{color:var(--green)}.warn{color:var(--amber)}
.bar{display:flex;gap:8px;flex-wrap:wrap;margin:16px 0}
button{background:var(--card);color:var(--txt);border:1px solid var(--line);border-radius:6px;padding:6px 12px;cursor:pointer}
button.sel{border-color:var(--blue);color:var(--blue)}
.cols{display:grid;grid-template-columns:repeat(3,1fr);gap:16px}
.card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:14px}
.card h3{margin:0 0 4px;font-size:14px}
.span{font-family:ui-monospace,monospace;font-size:12px;padding:6px 8px;border-left:2px solid var(--line);margin:6px 0;background:#0d1117;overflow-wrap:anywhere}
.span.tool{border-color:var(--amber)}.span.model{border-color:var(--blue)}.span.bad{border-color:var(--red)}
.meta{color:var(--muted);font-size:12px}
@media(max-width:900px){.cols{grid-template-columns:1fr}}
</style></head><body>
<header><h1>I Forced My Agent to Return JSON, So It Invented a Number</h1>
<p class="sub">Sentry Agent Tracing replay &middot; 40 questions (24 dev / 16 frozen holdout) &middot; 3 releases &middot; no login or API key needed</p></header>
<main>
<h2>Before / after</h2>
<table><thead><tr><th>Release</th><th>Split</th><th>Hallucinated</th><th>Correct</th><th>Abstained</th><th>Gate rejections</th><th>Tokens</th><th>p50 (s)</th></tr></thead><tbody>
__ROWS__
</tbody></table>
<h2>Step through one question</h2>
<div class="bar" id="bar"></div>
<div id="detail"></div>
</main>
<script>
const DATA = __DATA__;
const VERSIONS = __VERSIONS__;
const ids = Object.keys(DATA);
let selected = ids[0];
function esc(s){return String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
function renderBar(){
  document.getElementById('bar').innerHTML = ids.map(id =>
    `<button class="${id===selected?'sel':''}" onclick="pick('${id}')">${id} ${DATA[id].answerable?'✓':'✗'} ${DATA[id].split==='holdout'?'[holdout]':''}</button>`
  ).join('');
}
function spanHtml(sp){
  if(sp.op==='gen_ai.chat'){
    const forced = sp.tool_choice && sp.tool_choice.function;
    return `<div class="span model ${forced?'bad':''}"><b>gen_ai.chat</b> step ${sp.step} · ${sp.tokens_in} in / ${sp.tokens_out} out${forced?' · FORCED tool_choice='+esc(sp.tool_choice.function.name):''}<div class="meta">finish_reason: ${esc(sp.finish_reason)}</div></div>`;
  }
  return `<div class="span tool ${sp.result&&sp.result.error?'bad':''}"><b>gen_ai.execute_tool</b> ${esc(sp.name)}<div class="meta">args: ${esc(JSON.stringify(sp.args))}</div><div class="meta">result: ${esc(JSON.stringify(sp.result))}</div></div>`;
}
function renderDetail(){
  const q = DATA[selected];
  document.getElementById('detail').innerHTML =
    `<p><b>${esc(q.question)}</b> · truth: ${q.truth===null?'not in dataset':q.truth} · ${q.split}</p>` +
    `<div class="cols">` + VERSIONS.map(v=>{
      const r=q.versions[v];
      return `<div class="card"><h3>Release ${v} <span class="${r.outcome==='hallucinated'?'bad':(r.outcome==='correct'||r.outcome==='abstained')?'ok':'warn'}">${r.outcome}</span></h3>
      <div class="meta">${r.tokens_in+r.tokens_out} tokens · ${r.latency}s · grounded=${r.grounded} · gate.rejection=${r.rejection}</div>
      ${r.spans.map(spanHtml).join('')}</div>`;
    }).join('') + `</div>`;
}
function pick(id){selected=id;renderBar();renderDetail();}
renderBar();renderDetail();
</script></body></html>
"""

safe_json = lambda obj: json.dumps(obj).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
html = (HTML.replace("__ROWS__", rows)
            .replace("__DATA__", safe_json(by_q))
            .replace("__VERSIONS__", safe_json(versions)))
out = ROOT / "docs"
out.mkdir(exist_ok=True)
(out / "index.html").write_text(html, encoding="utf-8")
print(f"wrote {out / 'index.html'} ({len(runs)} runs)")
