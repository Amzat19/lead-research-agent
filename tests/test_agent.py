import json
from types import SimpleNamespace as NS

import anthropic
import httpx2
import pytest
import sentry_sdk
from sentry_sdk.transport import Transport

import run_batch
from leadagent import agent, audit, telemetry, tools

BRIEF = {"domain": "acme.com", "what_they_do": "x", "sells_to": "businesses", "status": "operating",
         "open_sales_roles": 1, "verdict": "qualified", "reasoning": "r",
         "claims": [{"claim": "c", "source_url": "https://acme.com", "quote": "Tools for teams"},
                    {"claim": "c", "source_url": "https://acme.com", "quote": "Never said"}]}


def api_message(name, args, i):
    return {"id": f"msg_{i}", "type": "message", "role": "assistant", "model": "claude-opus-5-6",
            "stop_reason": "tool_use", "stop_sequence": None,
            "content": [{"type": "tool_use", "id": f"tu_{i}", "name": name, "input": args}],
            "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 90,
                      "cache_creation_input_tokens": 0}}


class Capture(Transport):
    items: list = []

    def capture_envelope(self, envelope):
        for item in envelope.items:
            payload = item.payload.json
            if payload and "items" in payload:
                self.items.extend(payload["items"])


def test_real_sdk_calls_become_linked_spans(monkeypatch):
    """Goes through the real Anthropic client, so Sentry's own integration is under test too."""
    replies = iter([api_message("fetch_page", {"url": "https://acme.com"}, 1),
                    api_message("fetch_page", {"url": "https://acme.com/404"}, 2),
                    api_message("submit_brief", BRIEF, 3)])

    def page(url):
        if url.endswith("404"):
            raise tools.ToolError("HTTP 404")
        return {"source_url": url, "text": "Tools for teams."}

    monkeypatch.setitem(tools.FUNCTIONS, "fetch_page", page)
    Capture.items = []
    telemetry.init("test", dsn="https://k@o1.ingest.sentry.io/1", transport=Capture)
    http = anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(
        lambda request: httpx2.Response(200, json=next(replies))))
    result = agent.research("Acme", "n", anthropic.Anthropic(api_key="test", http_client=http))
    sentry_sdk.flush()

    def attr(span, key):
        return span["attributes"].get(key, {}).get("value")

    spans = [s for s in Capture.items if "span_id" in s]
    ops = [attr(s, "sentry.op") for s in spans]
    assert ops.count("gen_ai.invoke_agent") == 1
    assert ops.count("gen_ai.chat") == 3
    assert ops.count("gen_ai.execute_tool") == 3
    root = next(s for s in spans if attr(s, "sentry.op") == "gen_ai.invoke_agent")
    gen_ai = [s for s in spans if (attr(s, "sentry.op") or "").startswith("gen_ai")]
    assert {s["trace_id"] for s in gen_ai} == {result["trace_id"]}
    assert all(s["parent_span_id"] == root["span_id"] for s in gen_ai if s is not root)
    assert len({attr(s, "gen_ai.conversation.id") for s in gen_ai}) == 1
    assert attr(gen_ai[0], "gen_ai.conversation.id")
    chat = next(s for s in spans if attr(s, "sentry.op") == "gen_ai.chat")
    assert attr(chat, "gen_ai.usage.input_tokens") == 100
    assert attr(chat, "gen_ai.usage.cache_read.input_tokens") == 90
    failed = [s for s in spans if attr(s, "error.type") == "ToolError"]
    assert len(failed) == 1 and failed[0]["status"] == "error"
    assert attr(root, "brief.unsupported_claims") == 1


def test_audit_separates_wrong_source_from_not_found():
    results = [json.dumps({"source_url": "https://a.com/", "text": "We\u2019re hiring, now."}),
               json.dumps({"source_url": "https://b.com", "text": "Other"})]
    claims = [{"claim": "", "source_url": u, "quote": q} for u, q in
              [("https://a.com", "we're hiring now"), ("https://b.com", "We're hiring"),
               ("https://a.com", "nope"), ("https://a.com", "")]]
    report = audit.audit({"claims": claims}, results)
    assert [d["audit"] for d in report["details"]] == [
        "supported", "wrong_source", "not_found", "not_found"]


@pytest.mark.parametrize("url", ["http://127.0.0.1", "http://169.254.169.254/x", "file:///etc/passwd"])
def test_fetch_refuses_non_public(url):
    with pytest.raises(tools.ToolError):
        tools.fetch_page(url)


def test_grading():
    want = run_batch.expected({"domains": ["acme.com"], "sells_to": "businesses",
                               "status": "operating", "board": ["ashby", "acme"]}, 1)
    assert run_batch.grade(BRIEF, want)["correct"]
    assert run_batch.grade({**BRIEF, "domain": "https://www.acme.com/", "open_sales_roles": 2},
                           want)["wrong"] == ["open_sales_roles"]
    assert run_batch.grade(None, want)["wrong"] == ["no_brief"]
