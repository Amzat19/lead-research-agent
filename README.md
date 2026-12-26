# Lead researcher, traced with Sentry

An agent that takes a company name and a one-line note from a sales team, researches the company with
real tools, and returns a sourced brief: website, what it does, who it sells to, whether it is still
independent, how many sales roles are open, and a verdict.

Every tool call in this job can succeed while the answer is still wrong. So each run also carries its
own evidence check, and the result is written onto the same Sentry trace.

## How it works

| File | Job |
|---|---|
| `leadagent/agent.py` | The agent loop on the Gemini API |
| `leadagent/tools.py` | `search_news`, `fetch_page`, `list_open_jobs`, `submit_brief`. No extra API keys |
| `leadagent/telemetry.py` | Sentry setup, plus the agent and tool spans |
| `leadagent/audit.py` | Checks that every quoted claim appears in the source it cites. No model involved |
| `run_batch.py` | Runs `leads.json`, grades each brief against known answers, saves `runs/*.json` |

Sentry's Google GenAI integration records model calls and tokens. The agent span also carries
`brief.verdict`, `brief.claims`, `brief.unsupported_claims`, `eval.correct` and `eval.wrong_fields`,
so wrong answers can be found in Sentry even when nothing raised an error.

Expected role counts are read live from each company's own job board just before a batch. The other
expected answers in `leads.json` were checked on 26 December 2026 against company websites and web
search. "Operating" means the site is live and no acquisition turned up, which is weaker than proof.

## Run it

Python 3.13, a Sentry project DSN and a Gemini API key. The free tier is enough.

```powershell
py -3.13 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
copy .env.example .env    # then fill it in
.venv\Scripts\python run_batch.py v1 --only Linear
.venv\Scripts\python run_batch.py v1
.venv\Scripts\python -m pytest
```
