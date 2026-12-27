# Lead researcher, traced with Sentry

An agent that takes a company name and a one-line note from a sales team, researches the company with
real tools, and returns a sourced brief: website, what it does, who it sells to, whether it is still
independent, how many sales roles are open, and a verdict.

Every tool call in this job can succeed while the answer is still wrong. So each run is graded, and the
grade is written onto the same Sentry trace.

![An acquisition search that the agent never made, between tool calls that all succeeded](evidence/cover.png)

The [demo video](https://youtu.be/_CwQCxpw7gc) runs for a little over two minutes. The voice is Gemini text-to-speech.

## Results

Correct means every graded field was right: domain, customer type, status, open sales roles and verdict.

| | v1 | v2 | v3 | v4 |
|---|---|---|---|---|
| Original 12 companies | 14/24 | 24/24 | 24/24 | 3/3, then the daily quota ran out |
| 12 later companies | 4/18 | 20/24 | 23/24 | 12/12 |

v4 was written after v3 failed on two of the later companies, so its 12/12 is a check that the fix
works, not a score on unseen data. `python compare.py` rebuilds these numbers from `runs/`.

| Version | What the traces showed | What changed |
|---|---|---|
| v1 | Empty searches, an HTML redirect, a leftover job board, titles miscounted by the model | baseline |
| v2 | Acquisition headline returned by the search and then ignored | tools fixed, counting moved to code |
| v3 | The acquisition search was skipped, or the owner's name on a fetched page was missed | a brief that contradicts its own search results is sent back once |
| v3.1 | Model calls drawn under a finished tool | each tool thread gets its own Sentry scope |
| v4 | | code runs the search, and only counts sales of the company itself |

## How it works

| File | Job |
|---|---|
| `leadagent/agent.py` | The agent loop on the Gemini API |
| `leadagent/tools.py` | `search_news`, `fetch_page`, `find_open_roles`, `submit_brief`. No extra API keys |
| `leadagent/telemetry.py` | Sentry setup, plus the agent and tool spans |
| `leadagent/audit.py` | Checks that every quoted claim appears in the source it cites. No model involved |
| `ask.py` | Researches one company and prints each tool call |
| `run_batch.py` | Runs a lead file, grades each brief against known answers, saves `runs/*.json` |
| `compare.py` | Totals the saved runs by version |
| `make_demo.py` | Builds `evidence/demo.mp4` from a recorded run and the screenshots |

Sentry's Google GenAI integration records model calls and tokens. The agent span also carries
`brief.verdict`, `brief.claims`, `brief.unsupported_claims`, `eval.correct` and `eval.wrong_fields`,
so wrong answers can be found in Sentry even when nothing raised an error.

Expected role counts are read live from each company's own job board just before a batch. The other
expected answers were checked on 26 December 2026 against company websites, announcements and web
search. "Operating" means the site is live and no acquisition turned up, which is weaker than proof.

## Known limits

- The quote audit proves that a quote exists, not that it supports the claim.
- News comes from Hacker News headlines only. A sale nobody posted there can be missed.
- Company names that are common words, such as Close, cause false alarms in the acquisition check.
- The tool and the grader use the same definition of a sales role.

## Run it

Python 3.13, a Sentry project DSN and a Gemini API key. The free tier is enough.

```powershell
py -3.13 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
copy .env.example .env    # then fill it in
.venv\Scripts\python ask.py "Airtable" "No-code databases."
.venv\Scripts\python run_batch.py v4 --leads leads_fresh.json
.venv\Scripts\python compare.py
.venv\Scripts\python -m pytest
```
