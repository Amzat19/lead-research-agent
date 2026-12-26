"""The lead-research agent: a company name in, a sourced and qualified brief out."""
import contextvars
import json
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import anthropic
import sentry_sdk

from . import telemetry, tools
from .audit import audit

MODEL = os.environ.get("AGENT_MODEL") or "claude-opus-5-6"
EFFORT = os.environ.get("AGENT_EFFORT") or "medium"
MAX_TURNS = 20

SYSTEM = """You research companies for a sales team and decide whether each one is worth contacting.

Find out, using the tools:
- the company's website domain, and what it does
- whether it sells mainly to businesses or to consumers
- its status: operating independently, acquired by another company, shut down, or not found
- how many sales roles it has open right now

A sales role is an open job whose title contains one of these, ignoring case: "account executive",
"account manager", "sales development", "business development representative", "BDR", "SDR",
"sales manager", "head of sales". Count each posting separately. Use null if you could not find
the company's job board.

Verdict:
- qualified: operating independently, sells mainly to businesses, and has at least one open sales role
- not_qualified: at least one of those is known to be false
- unverifiable: the company could not be found, or a deciding fact could not be established

Support the domain, status, customer type and sales role count with claims that quote a tool result
word for word. Finish by calling submit_brief once."""


def price(model: str, usage: dict) -> float | None:
    """USD at list price, as a cross-check on the cost Sentry works out."""
    rates = {"claude-opus-5-6": (4.0, 5.0, 0.20, 20.0),
             "claude-sonnet-5-6": (2.0, 2.5, 0.10, 10.0)}.get(model)
    if not rates:
        return None
    keys = ("input", "cache_write", "cache_read", "output")
    return sum(usage[k] * r for k, r in zip(keys, rates)) / 1_000_000


def research(company: str, note: str, client=None) -> dict:
    client = client or anthropic.Anthropic()
    prompt = f"Company: {company}\nNote from the sales team: {note}"
    messages = [{"role": "user", "content": prompt}]
    usage = dict.fromkeys(("input", "cache_write", "cache_read", "output"), 0)
    calls, results, brief, stop = [], [], None, None
    started = time.perf_counter()

    with sentry_sdk.isolation_scope(), sentry_sdk.new_scope() as scope:
        sentry_sdk.new_trace()
        scope.set_attribute("gen_ai.conversation.id", f"lead-{uuid.uuid4().hex[:12]}")
        with telemetry.agent_span(MODEL, prompt) as span:
            span.set_attribute("lead.company", company)

            def execute(block):
                with telemetry.tool_span(block.name, block.input, span) as tool_span:
                    try:
                        output = ("Brief received." if block.name == "submit_brief"
                                  else tools.run(block.name, block.input))
                        tool_span.set_attribute("gen_ai.tool.call.result", output)
                        return output, False
                    except tools.ToolError as exc:
                        telemetry.fail(tool_span, exc)
                        return str(exc), True

            turns = 0
            while brief is None and turns < MAX_TURNS:
                turns += 1
                response = client.messages.create(
                    model=MODEL, max_tokens=16_000, system=SYSTEM, tools=tools.SCHEMAS,
                    messages=messages, output_config={"effort": EFFORT},
                    cache_control={"type": "ephemeral"},
                )
                usage["input"] += response.usage.input_tokens
                usage["cache_write"] += response.usage.cache_creation_input_tokens or 0
                usage["cache_read"] += response.usage.cache_read_input_tokens or 0
                usage["output"] += response.usage.output_tokens
                stop = response.stop_reason
                if stop != "tool_use":
                    break
                messages.append({"role": "assistant", "content": response.content})
                blocks = [b for b in response.content if b.type == "tool_use"]
                with ThreadPoolExecutor(len(blocks)) as pool:
                    futures = [pool.submit(contextvars.copy_context().run, execute, b)
                               for b in blocks]
                    outputs = [f.result() for f in futures]
                content = []
                for block, (output, failed) in zip(blocks, outputs):
                    calls.append({"tool": block.name, "input": block.input, "error": failed,
                                  "chars": len(output)})
                    if block.name == "submit_brief":
                        brief = block.input
                    elif not failed:
                        results.append(output)
                    content.append({"type": "tool_result", "tool_use_id": block.id,
                                    "content": output, "is_error": failed})
                messages.append({"role": "user", "content": content})

            report = audit(brief, results) if brief else None
            span.set_attribute("agent.turns", turns)
            span.set_attribute("agent.stop_reason", stop or "none")
            if brief:
                span.set_attribute("gen_ai.output.messages", json.dumps(
                    [{"role": "assistant", "parts": [{"type": "text", "content": json.dumps(brief)}]}]))
                span.set_attribute("brief.verdict", brief["verdict"])
                span.set_attribute("brief.claims", report["claims"])
                span.set_attribute("brief.unsupported_claims",
                                   report["claims"] - report["supported"])
            else:
                span.status = "error"
                span.set_attribute("error.type", "no_brief")
            result = {
                "company": company, "trace_id": span.trace_id, "brief": brief, "audit": report,
                "turns": turns, "stop_reason": stop, "tool_calls": calls, "usage": usage,
                "cost_usd": price(MODEL, usage), "seconds": round(time.perf_counter() - started, 2),
            }
            score = SCORER(company, brief) if SCORER else None
            if score:
                result["score"] = score
                span.set_attribute("eval.correct", score["correct"])
                span.set_attribute("eval.wrong_fields", ",".join(score["wrong"]) or "none")
            return result


# Set by the batch runner. Grades the finished brief so the score lands on the same trace;
# the agent never sees it.
SCORER = None
