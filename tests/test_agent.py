import json
import threading

import httpx
import pytest
import sentry_sdk
from google import genai
from google.genai import types
from sentry_sdk.transport import Transport

import run_batch
from leadagent import agent, audit, telemetry, tools

BRIEF = {"domain": "acme.com", "what_they_do": "x", "sells_to": "businesses", "status": "operating",
         "open_sales_roles": 1, "verdict": "qualified", "reasoning": "r",
         "claims": [{"claim": "c", "source_url": "https://acme.com", "quote": "Tools for teams"},
                    {"claim": "c", "source_url": "https://acme.com", "quote": "Never said"}]}


@pytest.fixture(autouse=True)
def no_live_deal_search(monkeypatch):
    monkeypatch.setattr(tools, "find_deals", lambda company: {"results": []})


def api_reply(name, args):
    return {"modelVersion": "gemini-3.5-flash-lite",
            "candidates": [{"finishReason": "STOP", "content": {"role": "model", "parts": [
                {"functionCall": {"id": "c1", "name": name, "args": args},
                 "thoughtSignature": "c2ln"}]}}],
            "usageMetadata": {"promptTokenCount": 100, "cachedContentTokenCount": 90,
                              "candidatesTokenCount": 5, "thoughtsTokenCount": 2,
                              "totalTokenCount": 107}}


class Capture(Transport):
    items: list = []

    def capture_envelope(self, envelope):
        for item in envelope.items:
            payload = item.payload.json
            if payload and "items" in payload:
                self.items.extend(payload["items"])


def test_real_sdk_calls_become_linked_spans(monkeypatch):
    """Goes through the real Gemini client, so Sentry's own integration is under test too."""
    replies = iter([api_reply("fetch_page", {"url": "https://acme.com"}),
                    api_reply("fetch_page", {"url": "https://acme.com/404"}),
                    api_reply("submit_brief", BRIEF)])
    sent = []

    def respond(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json=next(replies))

    def page(url):
        if url.endswith("404"):
            raise tools.ToolError("HTTP 404")
        return {"source_url": url, "text": "Tools for teams."}

    monkeypatch.setitem(tools.FUNCTIONS, "fetch_page", page)
    Capture.items = []
    telemetry.init("test", dsn="https://k@o1.ingest.sentry.io/1", transport=Capture)
    client = genai.Client(api_key="SECRET-KEY", http_options=types.HttpOptions(
        httpx_client=httpx.Client(transport=httpx.MockTransport(respond))))
    result = agent.research("Acme", "n", client)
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
    assert attr(chat, "gen_ai.usage.output_tokens") == 7
    assert "SECRET-KEY" not in json.dumps(Capture.items)
    # The thought signature has to go back to the API untouched.
    assert sent[1]["contents"][1]["parts"][0]["thoughtSignature"] == "c2ln"


def test_overlapping_tools_do_not_adopt_later_model_calls(monkeypatch):
    """Two tools that overlap in time must not leave one of them as the current span."""
    both = api_reply("fetch_page", {"url": "https://first.com"})
    both["candidates"][0]["content"]["parts"] += api_reply(
        "fetch_page", {"url": "https://second.com"})["candidates"][0]["content"]["parts"]
    replies = iter([both, api_reply("submit_brief", BRIEF)])
    second_started, first_done = threading.Event(), threading.Event()

    def page(url):
        if "first" in url:
            second_started.wait(5)
        else:
            second_started.set()
            first_done.wait(1)
        return {"source_url": url, "text": "Tools for teams."}

    monkeypatch.setitem(tools.FUNCTIONS, "fetch_page", page)
    Capture.items = []
    telemetry.init("test", dsn="https://k@o1.ingest.sentry.io/1", transport=Capture)
    client = genai.Client(api_key="SECRET-KEY", http_options=types.HttpOptions(
        httpx_client=httpx.Client(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=next(replies))))))
    agent.research("Acme", "n", client)
    sentry_sdk.flush()
    spans = [s for s in Capture.items if "span_id" in s]
    op = {s["span_id"]: s["attributes"].get("sentry.op", {}).get("value") for s in spans}
    assert [op[s["parent_span_id"]] for s in spans if op[s["span_id"]] == "gen_ai.chat"] == [
        "gen_ai.invoke_agent"] * 2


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


def test_fetch_follows_html_redirect(monkeypatch):
    pages = {"https://old.com": '<meta http-equiv="refresh" content="0; url=https://new.com/x">',
             "https://new.com/x": "<title>New</title><p>Now part of New</p>"}
    monkeypatch.setattr(tools, "_get", lambda url: httpx.Response(
        200, text=pages[url], request=httpx.Request("GET", url)))
    page = tools.fetch_page("https://old.com")
    assert (page["source_url"], page["requested_url"]) == ("https://new.com/x", "https://old.com")
    assert "part of New" in page["text"]


def test_roles_come_from_every_provider_largest_first(monkeypatch):
    def get(url):
        if "greenhouse" in url:
            return httpx.Response(200, json={"jobs": [{"title": "Leftover"}]})
        if "ashby" in url:
            return httpx.Response(200, json={"jobs": [
                {"title": "Account Executive"}, {"title": "SDR, EMEA"},
                {"title": "Manager, Enterprise Sales"}]})
        raise tools.ToolError("HTTP 503 from lever")
    monkeypatch.setattr(tools, "_get", get)
    found = tools.find_open_roles("acme")
    assert [b["provider"] for b in found["boards"]] == ["ashby", "greenhouse"]
    assert found["boards"][0]["sales_role_count"] == 2
    assert found["could_not_check"] == ["lever: HTTP 503 from lever"]


HN = {"date": "2026-08-04", "source_url": "https://news.ycombinator.com/item?id=1"}


@pytest.mark.parametrize("title, contradicts", [
    ("BigCo to Acquire Fin (formerly Acme)", True), ("BigCo completes acquisition of Acme (Fin)", True),
    ("Acme enters agreement to be acquired by BigCo", True), ("Acme is shutting down", True),
    ("Acme acquires Tiny", False), ("Tiny has been acquired by Acme", False),
    ("BigCo acquires Acmeville", False), ("Acme raises $10M", False)])
def test_only_a_sale_of_the_company_contradicts_operating(title, contradicts):
    seen = [json.dumps({"results": [{"title": title, **HN}]}), json.dumps({"boards": []})]
    assert bool(tools.unresolved_deals("Acme", {"status": "operating"}, seen)) == contradicts
    assert tools.unresolved_deals("Acme", {"status": "acquired"}, seen) == []


@pytest.mark.parametrize("text, contradicts", [
    ("Fees apply. Acme LLC is a wholly owned subsidiary of BigCo, N.A. Terms", True),
    ("Acme Advisory is a wholly-owned subsidiary of Acme Technologies, Inc.", False),
    ("Acme is now part of your workflow.", False)])
def test_a_page_that_names_an_owner_contradicts_operating(text, contradicts):
    seen = [json.dumps({"source_url": "https://acme.com", "text": text})]
    assert bool(tools.unresolved_deals("Acme", {"status": "operating"}, seen)) == contradicts


def test_agent_that_skipped_the_acquisition_search_is_challenged(monkeypatch):
    monkeypatch.setattr(tools, "find_deals", lambda company: {
        "results": [{"title": "BigCo to acquire Acme", **HN}]})
    replies = iter([api_reply("submit_brief", BRIEF),
                    api_reply("submit_brief", {**BRIEF, "status": "acquired"})])
    sent = []

    def answer(request):
        sent.append(request.content.decode())
        return httpx.Response(200, json=next(replies))

    telemetry.init("test", dsn="https://k@o1.ingest.sentry.io/1", transport=Capture)
    client = genai.Client(api_key="SECRET-KEY", http_options=types.HttpOptions(
        httpx_client=httpx.Client(transport=httpx.MockTransport(answer))))
    result = agent.research("Acme", "n", client)
    assert result["brief"]["status"] == "acquired"
    assert [call["error"] for call in result["tool_calls"]] == [True, False]
    assert "BigCo to acquire Acme" in sent[1]


def test_grading():
    want = run_batch.expected({"domains": ["acme.com"], "sells_to": "businesses",
                               "status": "operating", "board": ["ashby", "acme"]}, 1)
    assert run_batch.grade(BRIEF, want)["correct"]
    assert run_batch.grade({**BRIEF, "domain": "https://www.acme.com/", "open_sales_roles": 2},
                           want)["wrong"] == ["open_sales_roles"]
    assert run_batch.grade(None, want)["wrong"] == ["no_brief"]


@pytest.mark.parametrize("change", [{"verdict": "maybe"}, {"open_sales_roles": "3"}, {"extra": 1}])
def test_bad_arguments_are_rejected(change):
    tools.validate("submit_brief", BRIEF)
    with pytest.raises(tools.ToolError):
        tools.validate("submit_brief", {**BRIEF, **change})
