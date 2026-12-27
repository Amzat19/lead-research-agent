"""Compare saved runs.

  python compare.py                       every full run in runs/, grouped by version and lead set
  python compare.py runs/a.json ...       the named runs side by side
"""
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")


def empty(call: dict) -> bool:
    """v1 returned {"results": []}, 15 characters. Later versions add a fixed note, 160 characters."""
    return call["tool"] == "search_news" and call["chars"] in (15, 160)


def stats(rows: list[dict]) -> dict:
    done = [r for r in rows if "crash" not in r]
    calls = [c for r in done for c in r["tool_calls"]]
    audits = [r["audit"] for r in done if r["audit"]]
    n = len(done)
    return {
        "leads": len(rows), "crashed": len(rows) - n,
        "correct": sum(r["score"]["correct"] for r in done),
        "correct_%": round(100 * sum(r["score"]["correct"] for r in done) / len(rows)),
        "median_seconds": round(statistics.median(r["seconds"] for r in done), 1),
        "tokens_per_lead": round(sum(r["usage"]["input"] + r["usage"]["output"] for r in done) / n),
        "cost_per_100_leads": round(100 * sum(r["cost_usd"] or 0 for r in done) / n, 2),
        "model_calls_per_lead": round(sum(r["turns"] for r in done) / n, 1),
        "news_searches": sum(c["tool"] == "search_news" for c in calls),
        "empty_searches": sum(map(empty, calls)),
        "tool_errors": sum(c["error"] for c in calls),
        "quotes_checked": sum(a["claims"] for a in audits),
        "quotes_found": sum(a["supported"] for a in audits),
    }


def table(columns: dict[str, dict]) -> None:
    keys = list(next(iter(columns.values())))
    print(f"{'':<22}" + "".join(f"{name:>13}" for name in columns))
    for key in keys:
        print(f"{key:<22}" + "".join(f"{c[key]:>13}" for c in columns.values()))


def load(path) -> dict:
    return json.loads(Path(path).read_text("utf-8"))


if len(sys.argv) > 1:
    table({f"{load(p)['release']} #{i}": stats(load(p)["results"]) for i, p in enumerate(sys.argv[1:], 1)})
    sys.exit()

sets = {frozenset(l["company"] for l in load(f"{name}.json")): name
        for name in ("leads", "leads_heldout", "leads_fresh")}
groups, misses = defaultdict(list), defaultdict(list)
for path in sorted(Path("runs").glob("*.json")):
    run = load(path)
    name = sets.get(frozenset(r["company"] for r in run["results"]))
    if name:  # skips the single-company smoke run
        groups[name, run["release"]].append(run["results"])
for name in sets.values():
    print(f"\n== {name}")
    chosen = {v: runs for (n, v), runs in sorted(groups.items()) if n == name}
    table({v: stats([r for run in runs for r in run]) for v, runs in chosen.items()})
    for v, runs in chosen.items():
        print(f"{v} correct per run:", ", ".join(
            f"{sum(r.get('score', {}).get('correct', False) for r in run)}/{len(run)}" for run in runs))
        for run in runs:
            for r in run:
                if not r.get("score", {}).get("correct"):
                    misses[v, r["company"]].append(",".join(r["score"]["wrong"]) if "score" in r else "crash")
print("\n== wrong answers")
for (v, company), wrong in sorted(misses.items()):
    print(f"{v} {company}: {' | '.join(wrong)}")
print("\n== all 24 companies")
table({v: stats([r for (n, w), runs in groups.items() if w == v for run in runs for r in run])
       for v in sorted({v for _, v in groups})})
