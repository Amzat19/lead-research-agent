"""Print a before and after table from saved runs: python compare.py runs/a.json runs/b.json"""
import json
import statistics
import sys


def stats(path):
    run = json.load(open(path, encoding="utf-8"))
    rows = [r for r in run["results"] if "crash" not in r]
    calls = [c for r in rows for c in r["tool_calls"]]
    searches = [c for c in calls if c["tool"] == "search_news"]
    return {
        "run": run["release"], "leads": len(run["results"]), "crashed": len(run["results"]) - len(rows),
        "correct": sum(r["score"]["correct"] for r in rows),
        "tool_errors": sum(c["error"] for c in calls),
        "model_calls": sum(r["turns"] for r in rows), "tool_calls": len(calls),
        "news_searches": len(searches), "empty_searches": sum(c["chars"] <= EMPTY for c in searches),
        "tokens": sum(r["usage"]["input"] + r["usage"]["output"] for r in rows),
        "cost_usd": round(sum(r["cost_usd"] or 0 for r in rows), 4),
        "median_seconds": round(statistics.median(r["seconds"] for r in rows), 1),
        "total_seconds": round(sum(r["seconds"] for r in rows), 1),
        "claims": sum(r["audit"]["claims"] for r in rows if r["audit"]),
        "quotes_found_in_cited_source": sum(r["audit"]["supported"] for r in rows if r["audit"]),
    }


sys.path.insert(0, ".")
from leadagent import tools  # noqa: E402

tools._get = lambda *a, **k: type("R", (), {"json": lambda self: {"hits": []}})()
EMPTY = len(json.dumps(tools.search_news("x"), ensure_ascii=False))
columns = [stats(path) for path in sys.argv[1:]]
for key in columns[0]:
    print(f"{key:<30}" + "".join(f"{str(c[key]):>12}" for c in columns))
