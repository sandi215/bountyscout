# BountyScout — Bug Bounty Program Triage Agent (Sentry Agent Tracing Challenge)

An AI agent that triages bug bounty programs: fetch a program page,
extract scope/rewards with an LLM, and score whether the program is
worth auditing for a solo hunter with no budget.

Built for the [Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02)
(DEV, Dec 9–27 2026). Every run is traced with Sentry Agent Tracing:
model calls, tool calls, and token usage.

## What it does

Three tools, one run per program URL:

1. **`fetch_program_page`** — HTTP GET the program page.
2. **`extract_program_facts`** — LLM (FreeModel `claude-haiku-5.5`, free
   tier) extracts structured facts: program name, platform, reward range,
   scope assets, KYC requirement, live signals.
3. **`score_feasibility`** — deterministic 0–100 score + `GAS` / `PARK` /
   `SKIP` verdict (no LLM).

Plus one small LLM call that writes a 2-sentence verdict from the facts.

## The debugging story (what the traces show)

Two versions of the same agent, same programs, same model:

- **v1 (buggy)**
  - `fetch_program_page` uses `requests.get(url)` with **no timeout, no
    User-Agent, and 3 blind retries**. Cloudflare-protected pages answer
    403 to the default `python-requests` UA, so v1 burns 3 failed spans
    and still has nothing.
  - `extract_program_facts` pastes the **entire raw HTML** (~150 KB)
    into the LLM prompt — tens of thousands of prompt tokens for a job
    that needs ~2 KB of visible text.
- **v2 (fixed)**
  - Fetch: 15 s timeout, browser User-Agent, one retry only on 5xx /
    timeout; 4xx fails fast with a structured error.
  - Extract: strip tags, keep only reward/scope/KYC lines, cap at
    ~6,000 chars before calling the LLM.

Run `run_demo.py` to reproduce the before/after numbers — real tokens,
latency, and trace IDs are printed and saved to `run-results/`.

## Setup (free, no card)

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp sentry.env.example sentry.env   # paste your Sentry DSN, mode 600
```

The FreeModel API key is read from `~/workspace/free-llm/freemodel.env`
(free tier, 1M tokens/month). Never commit `sentry.env` or any key.

For anyone reproducing this outside this machine: any OpenAI-compatible
key works — set `FREEMODEL_API_KEY` (or a `freemodel.env` file with
`FREEMODEL_API_KEY=...`), and set the Sentry DSN via `SENTRY_DSN`
(or `sentry.env`). Both env vars override the files.

## Run

```bash
.venv/bin/python run_demo.py            # v1 then v2, default programs
.venv/bin/python run_demo.py --version v2
.venv/bin/python run_demo.py --programs https://bugbounty.fyi/programs/apple-security-bounty,https://example.com/program
.venv/bin/python verify_sentry.py       # DSN connectivity check only
```

## Files

| File | What it is |
| --- | --- |
| `agent.py` | Orchestration + Sentry tracing (root span `gen_ai.invoke_agent`, tool spans `gen_ai.execute_tool`, LLM spans auto-traced by `OpenAIIntegration`) |
| `tools.py` | The 3 tools, v1 vs v2 behaviour |
| `llm.py` | FreeModel chat client (OpenAI-compatible) with retries — freemodel.in drops connections intermittently from this VM |
| `config.py` | Loads `freemodel.env` + `sentry.env` (values never logged) |
| `run_demo.py` | Runs v1 then v2 over the same programs, prints/saves the comparison |
| `verify_sentry.py` | Sends one test event + transaction, reports ingest HTTP status |
| `run-results/` | JSON results per run (tokens, latency, trace IDs) |

## Cost

$0. Sentry free Developer plan, FreeModel free tier. No paid service
is used anywhere in this project.
