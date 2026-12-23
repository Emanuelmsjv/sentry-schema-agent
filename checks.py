"""Verification and security checks for the challenge submission."""

import json
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).parent
errors = []


def check(cond, msg):
    if not cond:
        errors.append(msg)
        print("FAIL:", msg)
    else:
        print("ok:", msg)


# 1. Syntax and behavioural self-check
for name in ("schema_agent.py", "make_demo.py", "selfcheck.py"):
    r = subprocess.run([sys.executable, "-m", "py_compile", str(ROOT / name)], capture_output=True)
    check(r.returncode == 0, f"compiles: {name}")
r = subprocess.run([sys.executable, str(ROOT / "selfcheck.py")], capture_output=True, text=True)
check(r.returncode == 0 and "selfcheck OK" in r.stdout, "selfcheck: 120 runs + malformed tool")

# 2. Run data integrity
runs = json.loads((ROOT / "runs.json").read_text(encoding="utf-8"))
check(len(runs) == 120, "runs.json has 120 runs")
for v in ("1.0.0", "1.1.0", "1.2.0"):
    rs = [r for r in runs if r["version"] == v]
    check(len(rs) == 40, f"release {v}: 40 runs")
    check(all(r["tokens_in"] >= 0 and r["tokens_out"] >= 0 for r in rs), f"release {v}: non-negative tokens")
    check(all(r["spans"] for r in rs), f"release {v}: every run has spans")
check(sum(r["outcome"] == "hallucinated" for r in runs if r["version"] == "1.0.0") == 20, "v1: 20 hallucinations")
check(sum(r["outcome"] == "hallucinated" for r in runs if r["version"] == "1.2.0") == 0, "v3: 0 hallucinations")
check(sum(r["rejection"] for r in runs if r["version"] == "1.2.0") == 20, "v3: 20 gate rejections")

# 3. Security: no secrets in files that will be published, .env ignored
check(".env" in (ROOT / ".gitignore").read_text(), ".env is gitignored")
secret_patterns = [
    r"gsk_[A-Za-z0-9]{20,}", r"sntryh_[A-Za-z0-9_-]{20,}",
    r"ingest\.[a-z0-9.-]+\.sentry\.io/\d+", r"(?m)^API_KEY=\S{10,}$",
]
for p in sorted(ROOT.rglob("*")):
    if not p.is_file() or p.name == ".env" or "__pycache__" in p.parts:
        continue
    text = p.read_text(encoding="utf-8", errors="ignore")
    for pat in secret_patterns:
        check(not re.search(pat, text), f"no secret ({pat[:18]}...) in {p.name}")

# 4. Security: no outbound AI calls, no dynamic code execution in shipped code
code = (ROOT / "schema_agent.py").read_text(encoding="utf-8")
check("urllib" not in code and "requests" not in code, "no outbound HTTP in agent")
check("eval(" not in code and "exec(" not in code and "pickle" not in code, "no dynamic execution")

# 5. Demo HTML escapes embedded JSON
demo = (ROOT / "docs" / "index.html").read_text(encoding="utf-8")
check("<script>" in demo and "</script>" in demo and "\\u003c" in (ROOT / "make_demo.py").read_text(),
      "demo escapes < in embedded JSON")
check("I Forced My Agent to Return JSON" in demo, "demo title present")

if errors:
    print(f"\n{len(errors)} check(s) FAILED")
    sys.exit(1)
print("\nALL CHECKS PASSED")
