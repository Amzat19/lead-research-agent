"""The lead-research agent: a company name in, a sourced and qualified brief out."""
import contextvars
import json
import os
import time
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import sentry_sdk
from google import genai
from google.genai import types

from . import telemetry, tools
from .audit import audit

MODEL = os.environ.get("AGENT_MODEL") or "gemini-3.5-flash-lite"
THINKING = os.environ.get("AGENT_THINKING") or "low"
MAX_TURNS = 20
CALLS_PER_MINUTE = 14  # the free tier allows 15
_recent_calls: deque[float] = deque()

SYSTEM = """You research companies for a sales team and decide whether each one is worth contacting.

Find out, using the tools:
- the company's website domain, and what it does
- whether it sells mainly to businesses or to consumers
- its status: operating independently, acquired by another company, shut down, or not found
- how many sales roles it has open right now

A sales role is an open job whose title contains one of these, ignoring case: "account executive",
"account manager", "sales development", "business development representative", "BDR", "SDR",
"sales manager", "head of sales". find_open_roles applies this rule, so report its count. Use null if
you could not find the company's job board.

A website that now belongs to another company, or redirects to one, means acquired or shut down. For
companies that look independent, still check the news once for "<company> acquired".

Verdict:
- qualified: operating independently, sells mainly to businesses, and has at least one open sales role
- not_qualified: at least one of those is known to be false
- unverifiable: the company could not be found, or a deciding fact could not be established

Support the domain, status, customer type and sales role count with claims that quote a tool result
word for word. Keep each quote to one short unbroken phrase, without JSON or line breaks, and cite
the source_url of the result it came from. Finish by calling submit_brief once."""


def pace(limit: int = CALLS_PER_MINUTE) -> float:
    """Wait until fewer than `limit` model calls were made in the last minute."""
    waited = 0.0
    while True:
        now = time.monotonic()
        while _recent_calls and now - _recent_calls[0] > 60:
            _recent_calls.popleft()
        if len(_recent_calls) < limit:
            return waited
        nap = 60.1 - (now - _recent_calls[0])
        time.sleep(nap)
        waited += nap


def price(model: str, usage: dict) -> float | None:
    """USD at list price. The free tier bills nothing, so this is what the run would cost."""
    rates = {"gemini-3.5-flash-lite": (0.30, 0.03, 2.50)}.get(model)
    if not rates:
        return None
    uncached = usage["input"] - usage["cache_read"]
    return (uncached * rates[0] + usage["cache_read"] * rates[1] + usage["output"] * rates[2]) / 1e6


CONFIG = types.GenerateContentConfig(
    system_instruction=SYSTEM,
    tools=[types.Tool(function_declarations=[
        types.FunctionDeclaration(name=t["name"], description=t["description"],
                                  parameters_json_schema=t["input_schema"])
        for t in tools.SCHEMAS])],
    automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    thinking_config=types.ThinkingConfig(thinking_level=THINKING.upper()),
    max_output_tokens=8_000,
)


def new_client() -> genai.Client:
    return genai.Client(api_key=os.environ["GEMINI_API_KEY"], http_options=types.HttpOptions(
        timeout=60_000, retry_options=types.HttpRetryOptions(
            attempts=4, initial_delay=2, http_status_codes=[429, 500, 502, 503, 504])))


def research(company: str, note: str, client=None) -> dict:
    client = client or new_client()
    prompt = f"Company: {company}\nNote from the sales team: {note}"
    contents = [types.Content(role="user", parts=[types.Part(text=prompt)])]
    usage = dict.fromkeys(("input", "cache_read", "output"), 0)
    calls, results, brief, stop, waited = [], [], None, None, 0.0
    started = time.perf_counter()

    with sentry_sdk.isolation_scope(), sentry_sdk.new_scope() as scope:
        sentry_sdk.new_trace()
        scope.set_attribute("gen_ai.conversation.id", f"lead-{uuid.uuid4().hex[:12]}")
        with telemetry.agent_span(MODEL, prompt) as span:
            span.set_attribute("lead.company", company)

            challenged = False

            def execute(block):
                nonlocal challenged
                # Each thread gets its own scope. On a shared one, overlapping tools leave the wrong
                # span current and Sentry nests every later model call under a finished tool.
                with sentry_sdk.new_scope(), telemetry.tool_span(block.name, block.args, span) as tool_span:
                    try:
                        tools.validate(block.name, block.args)
                        if block.name == "submit_brief" and not challenged:
                            # Code does this search, because the agent sometimes skips it.
                            if block.args["status"] == "operating":
                                try:
                                    results.append(json.dumps(tools.find_deals(company)))
                                except tools.ToolError as exc:
                                    tool_span.set_attribute("brief.deal_check_error", str(exc))
                            deals = tools.unresolved_deals(company, block.args, results)
                            if deals:
                                challenged = True
                                raise tools.ToolError(
                                    f"Not accepted yet. The status is 'operating', but there is evidence "
                                    f"of a sale. Today is {date.today()}.\n" + "\n".join(deals) +
                                    "\nWork out who bought whom, and whether the deal closed or was called "
                                    "off. Search again if this does not settle it. Then submit again.")
                        output = ("Brief received." if block.name == "submit_brief"
                                  else tools.run(block.name, block.args))
                        tool_span.set_attribute("gen_ai.tool.call.result", output)
                        return output, False
                    except tools.ToolError as exc:
                        telemetry.fail(tool_span, exc)
                        return str(exc), True

            turns = 0
            while brief is None and turns < MAX_TURNS:
                turns += 1
                waited += pace()
                _recent_calls.append(time.monotonic())
                response = client.models.generate_content(
                    model=MODEL, contents=contents, config=CONFIG)
                used = response.usage_metadata
                usage["input"] += used.prompt_token_count or 0
                usage["cache_read"] += used.cached_content_token_count or 0
                usage["output"] += ((used.candidates_token_count or 0)
                                    + (used.thoughts_token_count or 0))
                candidate = response.candidates[0] if response.candidates else None
                stop = candidate.finish_reason.name if candidate else "NO_CANDIDATE"
                blocks = response.function_calls or []
                if not blocks:
                    break
                # Sent back whole: Gemini needs its thought signatures returned unchanged.
                contents.append(candidate.content)
                with ThreadPoolExecutor(len(blocks)) as pool:
                    futures = [pool.submit(contextvars.copy_context().run, execute, b)
                               for b in blocks]
                    outputs = [f.result() for f in futures]
                parts = []
                for block, (output, failed) in zip(blocks, outputs):
                    calls.append({"tool": block.name, "input": block.args, "error": failed,
                                  "chars": len(output)})
                    if not failed:
                        if block.name == "submit_brief":
                            brief = block.args
                        else:
                            results.append(output)
                    parts.append(types.Part(function_response=types.FunctionResponse(
                        id=block.id, name=block.name,
                        response={"error" if failed else "output": output})))
                contents.append(types.Content(role="user", parts=parts))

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
                "cost_usd": price(MODEL, usage), "seconds": round(time.perf_counter() - started - waited, 2),
                "rate_limit_wait": round(waited, 2),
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
