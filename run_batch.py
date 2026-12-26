"""Run the agent over leads.json, grade every brief, and send the traces to Sentry.

    python run_batch.py v1                 all leads
    python run_batch.py v1 --only Mercury  one lead
"""
import argparse
import json
import os
import re
import statistics
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()
if not os.environ.get("ANTHROPIC_API_KEY"):
    os.environ.pop("ANTHROPIC_API_KEY", None)  # an empty value would block other sign-ins

import sentry_sdk  # noqa: E402

from leadagent import agent, telemetry, tools  # noqa: E402

SALES = re.compile(r"account executive|account manager|sales development|sales manager|head of sales"
                   r"|business development representative|\b[bs]dr\b", re.I)


def live_count(board) -> int | None:
    """Ground truth for the role count, read straight from the right board just before the run."""
    if not board:
        return None
    jobs = tools.list_open_jobs(*board)["jobs"]
    return sum(bool(SALES.search(j["title"])) for j in jobs)


def expected(truth: dict, count: int | None) -> dict:
    if truth["status"] == "not_found":
        verdict = "unverifiable"
    elif truth["status"] == "operating" and truth["sells_to"] == "businesses" and count:
        verdict = "qualified"
    else:
        verdict = "not_qualified"
    return {**truth, "open_sales_roles": count, "verdict": verdict}


def grade(brief: dict | None, want: dict) -> dict:
    if not brief:
        return {"correct": False, "wrong": ["no_brief"]}
    domain = brief["domain"]
    if domain:
        domain = re.sub(r"^https?://", "", domain.lower()).removeprefix("www.").split("/")[0]
    wrong = [f for f in ("sells_to", "status", "verdict") if brief[f] != want[f]]
    if domain not in want["domains"]:
        wrong.append("domain")
    # A company that is gone has no board to count, so only live companies are graded on it.
    if want["board"] and brief["open_sales_roles"] != want["open_sales_roles"]:
        wrong.append("open_sales_roles")
    return {"correct": not wrong, "wrong": wrong}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("release")
    parser.add_argument("--only")
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    if not os.environ.get("SENTRY_DSN"):
        parser.error("SENTRY_DSN is empty. Fill in .env first.")

    leads = [x for x in json.loads(Path("leads.json").read_text("utf-8"))
             if not args.only or x["company"] == args.only]
    with ThreadPoolExecutor(6) as pool:
        counts = list(pool.map(lambda x: live_count(x["truth"]["board"]), leads))
    wants = {x["company"]: expected(x["truth"], c) for x, c in zip(leads, counts)}
    agent.SCORER = lambda company, brief: grade(brief, wants[company])
    telemetry.init(args.release)

    def one(lead):
        try:
            result = agent.research(lead["company"], lead["note"])
        except Exception as exc:  # one failed lead should not lose the other results
            sentry_sdk.capture_exception(exc)
            result = {"company": lead["company"], "crash": f"{type(exc).__name__}: {exc}"}
        score = result.get("score", {"correct": False, "wrong": ["crash"]})
        cost = result.get("cost_usd")
        print(f"{'ok   ' if score['correct'] else 'WRONG'} {lead['company']:<22}"
              f"{result.get('seconds', 0):>7}s  {'$%.4f' % cost if cost else '-':>8}  "
              f"{','.join(score['wrong']) or '-'}  {result.get('crash', '')}", flush=True)
        return result

    with ThreadPoolExecutor(args.workers) as pool:
        results = list(pool.map(one, leads))
    sentry_sdk.flush(timeout=15)

    done = [r for r in results if "crash" not in r]
    summary = {"leads": len(results), "crashed": len(results) - len(done)}
    if done:
        summary |= {
            "correct": sum(r["score"]["correct"] for r in done),
            "claims": sum(r["audit"]["claims"] for r in done if r["audit"]),
            "claims_supported": sum(r["audit"]["supported"] for r in done if r["audit"]),
            "tool_calls": sum(len(r["tool_calls"]) for r in done),
            "tool_errors": sum(c["error"] for r in done for c in r["tool_calls"]),
            "model_calls": sum(r["turns"] for r in done),
            "tokens": sum(sum(r["usage"].values()) for r in done),
            "cost_usd": round(sum(r["cost_usd"] or 0 for r in done), 4),
            "median_seconds": round(statistics.median(r["seconds"] for r in done), 1),
            "max_seconds": max(r["seconds"] for r in done),
        }
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = Path("runs") / f"{args.release}-{stamp}.json"
    out.write_text(json.dumps({"release": args.release, "model": agent.MODEL, "effort": agent.EFFORT,
                               "summary": summary, "expected": wants, "results": results},
                              indent=1, ensure_ascii=False), "utf-8")
    print(json.dumps(summary, indent=1), out, sep="\n")


if __name__ == "__main__":
    main()
