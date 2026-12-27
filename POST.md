---
title: My agent told me to sell to a company that had already been sold. The bug was a tool call it never made.
published: false
description: I graded every run of a lead-research agent and put the grade on its Sentry trace. The hardest bug to find was a step that was missing.
tags: devchallenge, sentrychallenge, ai, python
cover_image: https://raw.githubusercontent.com/Amzat19/lead-research-agent/main/evidence/cover.png
---

*This is a submission for the [Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02)*

My agent researched Airtable and told me it was independent and worth contacting. Bending Spoons had finished buying it in September.

Nothing failed. Four tool calls, no errors, and every quote in the answer was real. The problem was a fifth call, the search for an acquisition, **which the agent had been told to make and never did**.

**The short version**
- In my first version, **24 of 42 answers were wrong**. In 16 of those 24 runs, not one tool call had failed.
- I put a grade on every Sentry trace, so I could search for wrong answers instead of errors.
- On 12 companies the first two versions had never seen, correct answers went from **4 of 18 to 20 of 24, then 23 of 24**. The last version got 12 of 12, after I fixed what it had missed there.
- Cost per company fell by about half, and time per company by about a third.
- One of my fixes was right 3 times and a false alarm 14 times. The traces showed that too.

## What I Built

I built an agent that researches sales leads. You give it a company name and a one-line note. It gives you back a sourced brief: the website, who the company sells to, whether it is still independent, how many sales roles it has open right now, and a verdict on whether to contact it.

It is for small sales teams who check leads by hand. A wrong answer here is expensive in a boring way: somebody spends a morning writing to a company that was bought four months ago.

- **Model:** Gemini 3.5 Flash-Lite, low thinking
- **Harness:** my own loop in Python on the `google-genai` SDK, no agent framework
- **Tools:** Hacker News headline search, a web page fetcher, a reader for public job boards (Greenhouse, Ashby and Lever), and `submit_brief`

## Demo

<!-- Upload evidence/demo.mp4 to YouTube and put its link on the next line -->
{% embed VIDEO_LINK %}

It is 2 minutes 20 seconds long. It shows a real run of the finished agent at real speed, then the traces that exposed each problem. The voice is synthetic (Gemini text-to-speech). The runs and traces are real.

## Code

{% embed https://github.com/Amzat19/lead-research-agent %}

The repository has the agent, the test companies with their answer keys, every saved run behind the numbers below, and 24 tests. Each version is tagged from `v1` to `v4`, so you can compare any two.

## How I Traced My Agent with Sentry

I used the Sentry Python SDK (`sentry-sdk` 3.1.0). Model calls and token counts come from its Google GenAI integration, which switches itself on when `google-genai` is installed. I added two kinds of span myself: one for the whole agent run and one for each tool call.

```python
with sentry_sdk.start_span(name="invoke_agent lead-researcher", attributes={
    "sentry.op": "gen_ai.invoke_agent",
    "gen_ai.agent.name": "lead-researcher",
    ...
}) as span:
```

So one trace holds the full story: each model call with its tokens, each tool call with its arguments and result, and the HTTP requests underneath.

The part that paid off most was putting **the grade on the trace**. After each run, plain code compares the brief with an answer key and writes the result onto the agent span:

```python
span.set_attribute("eval.correct", score["correct"])
span.set_attribute("eval.wrong_fields", ",".join(score["wrong"]) or "none")
```

A wrong answer is now something I can search for in Sentry, next to the calls that caused it. Each version of the agent is a Sentry release, so I could look at one version at a time.

## What the Traces Showed

I ran the agent on 24 companies in three groups: 12 I built it with, 6 I held back, and 6 I picked after version 2.

| | v1 | v2 | v3 | v4 |
|---|---|---|---|---|
| Correct, original 12 | 14 of 24 | 24 of 24 | 24 of 24 | 3 of 3* |
| Correct, 12 later companies | 4 of 18 | 20 of 24 | 23 of 24 | 12 of 12 |
| Median time, later 12 | 23.4s | 10.5s | 11.3s | 15.6s |
| Tokens per company, later 12 | 27,802 | 6,832 | 12,551 | 9,713 |
| Cost per 100 companies, later 12 | $0.69 | $0.29 | $0.43 | $0.36 |

\*My free quota for the day ran out before version 4 could rerun the rest. Counts above 12 are repeat runs of the same companies. Costs are Google's list prices; I ran on the free tier. Times include public websites and job boards, which vary from run to run.

### Version 1: green traces, wrong answers

I filtered for wrong answers and got five from the first 12 companies. **Every one had status `ok`.** The traces showed four separate causes:

1. **Searches that found nothing but looked fine.** 124 of 178 news searches came back empty. The agent wrote queries like `site:boards.greenhouse.io/ramp`, which this search does not support, or piled in more words than any headline contains. The tool returned an empty list and no explanation, so the agent kept trying. In the trace it is a column of `15 B` results.
2. **A redirect that was not followed.** Drift's site returned a page saying "Redirecting…". The redirect was in the HTML, so my fetcher treated it as the content. The agent ran ten tool calls and gave up.
3. **The wrong job board.** Ramp has an old board with one job on it, "Copy of Chief Legal Officer". The agent found it and reported 0 sales roles. The real board, on another provider, had 178 jobs, 35 of them in sales.
4. **Counting by eye.** The model counted job titles in long lists and got it wrong for Apollo, Hex and Notion.

**The fix:** an empty search now says why it was empty. The fetcher follows HTML redirects. One tool checks all three job board providers at once, and code does the counting.

Version 2 was right on all 12, used about a quarter of the tokens on the later companies, and took less than half the time.

### Version 2: it read the headline and ignored it

Then I tried the companies I had held back. Version 2 said Intercom was independent. The trace shows its own search returning "Salesforce to Acquire Fin (formerly Intercom) for $3.6B", and then a brief with `status: "operating"`. It did the same with Brex, which Capital One bought.

**The fix:** when the agent submits "operating" but its own search results mention a sale, code sends the brief back once with those headlines. That corrected Intercom in both runs.

It was not free. The check stopped 17 of 48 briefs and changed the answer in only 3. The other 14 were already right, and most were stopped over headlines about the company *buying* someone else, and tokens per company went up by about 70% across all 24 companies.

### Version 3: the bug was a call that was not there

Repeating the runs is what caught this one. Airtable was right in the first run and wrong in the second. Every call in the wrong trace looked healthy. The problem was what was missing: the instructions say to search for "Airtable acquired", and the agent never did. My check had nothing to compare. When I ran Airtable again, it skipped the search again.

I also recorded a demo run on Brex, and the agent got it wrong on camera. It found January's announcement and decided the deal was still pending. The trace shows it had already fetched brex.com, where the page text says "Brex LLC is a wholly owned subsidiary of Capital One".

**The fix, version 4:** code now runs the acquisition search itself before accepting "operating". It only counts headlines where the company is the one being bought. It also reads ownership statements on the pages the agent fetched, and it tells the agent today's date.

Version 4 got all 12 later companies right. On Airtable you can see it working: the agent submitted "operating", was sent back with the headlines, searched again and answered "acquired". It still raises false alarms. Checked directly on live headlines, the rule flags 7 of the 17 independent companies. I ran version 4 on three of those from the original 12 (Apollo, Lattice and Close). All three were sent back, all three came out right, and they used about 24,000 tokens each.

### What I would not claim

- **Version 4's 12 of 12 is not a score on unseen companies.** I wrote it after seeing version 3 fail on two of them, it has one run each, and only three of the original 12 have been rerun on it.
- I had seen Drift's redirect page and the old job boards while choosing data sources, before the first run. The traces showed me what they did to the answers.
- Companies I call independent had a live site and no sale that I could find. That is weaker than proof.
- News comes only from Hacker News headlines, so a quiet sale can still slip through.

## Traces and Screenshots

**Version 1's wrong answers.** One search in Sentry, five wrong briefs, all with status `ok`.

![Sentry trace explorer listing five wrong answers from version 1, all with span status ok](https://raw.githubusercontent.com/Amzat19/lead-research-agent/main/evidence/02-v1-wrong-answers-status-ok.jpg)

**Drift, version 1.** The selected call returned "Redirecting…". Every `15 B` is a search that found nothing. Errors: 0.

![Sentry agent timeline for Drift with repeated empty searches and a fetched page that only says Redirecting](https://raw.githubusercontent.com/Amzat19/lead-research-agent/main/evidence/01-v1-drift-zero-errors.jpg)

**Ramp, version 1.** The leftover board, with one job.

![Sentry tool output showing a Ramp job board with a single job called Copy of Chief Legal Officer](https://raw.githubusercontent.com/Amzat19/lead-research-agent/main/evidence/05-v1-ramp-trace.jpg)

**Intercom, version 2.** The Salesforce headline is in the search result on the right. The brief at the bottom left says `operating`.

![Sentry trace for Intercom showing the acquisition headline in the search output and a brief that says operating](https://raw.githubusercontent.com/Amzat19/lead-research-agent/main/evidence/06-v2-intercom-ignored-headline.jpg)

**Airtable, version 3.** Four healthy tool calls. The acquisition search is missing.

![Sentry timeline for Airtable in version 3 with one news search and no search for an acquisition](https://raw.githubusercontent.com/Amzat19/lead-research-agent/main/evidence/10-v3-airtable-skipped-search.jpg)

**Airtable, version 4.** The red step is the brief being sent back. The agent then searches again and changes its answer.

![Sentry timeline for Airtable in version 4 with a rejected submit_brief step listing acquisition headlines](https://raw.githubusercontent.com/Amzat19/lead-research-agent/main/evidence/11-v4-airtable-challenged.jpg)

## Bonus

**A quote check that passes is not proof.** The agent must quote its sources word for word, and code checks that each quote is really there. In version 1, **12 of the 24 wrong answers passed with every quote verified.** In the Airtable miss, the claim "Airtable is operating independently" was backed by a real quote from its homepage: "Teams at over 500,000 forward-thinking organizations use Airtable every day." The quote is real. It just says nothing about who owns the company.

**The traces also caught a bug in my tracing.** Some model calls were drawn underneath a news search that had already finished. My tools run in parallel threads that shared one Sentry scope, so whichever finished last could leave its span marked as current. Giving each thread its own scope fixed it:

```python
with sentry_sdk.new_scope(), telemetry.tool_span(block.name, block.args, span) as tool_span:
```

My first tracing test missed it because it only ran one tool at a time. If you run tools in parallel, test with two that overlap.

Before:

![Sentry timeline with model calls nested under a finished search_news tool](https://raw.githubusercontent.com/Amzat19/lead-research-agent/main/evidence/08-v3-airtable-wrong-nesting.jpg)

After, on a different company:

![Sentry waterfall with every model call directly under the agent span](https://raw.githubusercontent.com/Amzat19/lead-research-agent/main/evidence/09-v3.1-nesting-fixed.jpg)

**What I am taking away:** a trace shows you what the agent did, and an error rate only tells you what broke. The bugs that mattered here were an empty result, a headline nobody acted on, and a call that never happened. None of them raised an error. Once the grade was on the trace, each took minutes to find.
