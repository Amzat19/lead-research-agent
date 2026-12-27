"""Research one company and watch it work: python ask.py "Brex" "Corporate cards." """
import sys
import time
from contextlib import contextmanager

from dotenv import load_dotenv

load_dotenv()

import sentry_sdk  # noqa: E402

from leadagent import agent, telemetry  # noqa: E402

LOG: list[tuple[float, str]] = []
started = time.perf_counter()


def say(line: str = "") -> None:
    LOG.append((time.perf_counter() - started, line))
    print(line, flush=True)


def watch() -> None:
    """Print each tool call as it runs, without the agent knowing it is being watched."""
    span, fail = telemetry.tool_span, telemetry.fail

    @contextmanager
    def tool_span(name, args, parent):
        detail = (f"status={args.get('status')} verdict={args.get('verdict')}" if name == "submit_brief"
                  else " ".join(str(v) for v in args.values()))
        say(f"  > {name:<16} {detail}")
        with span(name, args, parent) as current:
            yield current

    def failed(current, exc):
        for line in str(exc).splitlines():
            say(f"    ! {line}")
        fail(current, exc)

    telemetry.tool_span, telemetry.fail = tool_span, failed


def main(company: str, note: str = "", release: str = "v4") -> dict:
    telemetry.init(release)
    watch()
    say(f"Researching {company}")
    result = agent.research(company, note)
    brief = result["brief"]
    if not brief:
        say(f"No brief. Stopped because: {result['stop_reason']}")
    else:
        say()
        for field in ("domain", "status", "sells_to", "open_sales_roles", "verdict"):
            say(f"{field:<17} {brief[field]}")
        say()
        say(brief["reasoning"])
    used = result["usage"]
    say()
    say(f"{result['seconds']}s, {used['input'] + used['output']:,} tokens, "
        f"${result['cost_usd']:.4f} at list price")
    say(f"Sentry trace {result['trace_id']}")
    sentry_sdk.flush()
    return result


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main(*sys.argv[1:4])
