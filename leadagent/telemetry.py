"""Sentry setup and the span helpers for the agent and its tools.

Model calls are captured by Sentry's Google GenAI integration, which switches itself on
because `google-genai` is installed. The agent span, the tool spans and the audit span are ours.
"""
import json
import os

import sentry_sdk

AGENT_NAME = "lead-researcher"


def init(release: str, **overrides) -> None:
    options = dict(
        dsn=os.environ.get("SENTRY_DSN") or None,
        release=f"lead-agent@{release}",
        environment="challenge",
        traces_sample_rate=1.0,
        # Inputs here are public company data, so recording prompts and results is safe.
        data_collection={"gen_ai": {"inputs": True, "outputs": True}},
        # Short-lived CLI: leave time to drain the span queue on exit.
        shutdown_timeout=15,
    )
    options.update(overrides)
    sentry_sdk.init(**options)


def agent_span(model: str, prompt: str):
    return sentry_sdk.start_span(
        name=f"invoke_agent {AGENT_NAME}",
        attributes={
            "sentry.op": "gen_ai.invoke_agent",
            "gen_ai.operation.name": "invoke_agent",
            "gen_ai.provider.name": "google_genai",
            "gen_ai.request.model": model,
            "gen_ai.agent.name": AGENT_NAME,
            "gen_ai.input.messages": json.dumps(
                [{"role": "user", "parts": [{"type": "text", "content": prompt}]}]
            ),
        },
    )


def tool_span(name: str, arguments: dict, parent):
    return sentry_sdk.start_span(
        name=f"execute_tool {name}",
        parent_span=parent,
        attributes={
            "sentry.op": "gen_ai.execute_tool",
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.agent.name": AGENT_NAME,
            "gen_ai.tool.name": name,
            "gen_ai.tool.call.arguments": json.dumps(arguments),
        },
    )


def fail(span, exc: Exception) -> None:
    span.status = "error"
    span.set_attribute("error.type", type(exc).__name__)
    span.set_attribute("sentry.status.message", str(exc)[:300])
