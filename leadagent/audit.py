"""Checks each quoted claim in a brief against what the tools really returned.

Purely mechanical, no model involved. It observes the run and never changes the answer.
"""
import json
import re


def normalise(text: str) -> str:
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    return " ".join(re.sub(r"[^\w$%.']+", " ", text.lower()).split()).strip(" .")


def _strings(node):
    if isinstance(node, dict):
        for value in node.values():
            yield from _strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from _strings(value)
    elif node is not None:
        yield str(node)


def _sources(node, found):
    if isinstance(node, dict):
        if "source_url" in node:
            found.append((node["source_url"], normalise(" ".join(_strings(node)))))
        for value in node.values():
            _sources(value, found)
    elif isinstance(node, list):
        for value in node:
            _sources(value, found)


def audit(brief: dict, tool_results: list[str]) -> dict:
    sources: list[tuple[str, str]] = []
    for result in tool_results:
        _sources(json.loads(result), sources)
    outcomes = []
    for claim in brief["claims"]:
        quote = normalise(claim["quote"])
        cited = claim["source_url"].rstrip("/")
        holders = {url.rstrip("/") for url, text in sources if quote and quote in text}
        if cited in holders:
            state = "supported"
        elif holders:
            state = "wrong_source"
        else:
            state = "not_found"
        outcomes.append({**claim, "audit": state})
    return {
        "claims": len(outcomes),
        "supported": sum(o["audit"] == "supported" for o in outcomes),
        "details": outcomes,
    }
