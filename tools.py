"""BountyScout tools — v1 (buggy) vs v2 (fixed).

Tool 1 — fetch_program_page:
  v1 BUG: requests.get(url) with NO timeout, NO User-Agent, and 3 blind
  retries of the same call. Cloudflare-protected pages answer 403 to the
  default python-requests UA, so v1 burns 3 failed spans and still has
  nothing. No timeout also means a hanging host can stall the run.
  v2 FIX: timeout=15s, browser User-Agent, ONE retry only on 5xx/timeout,
  4xx fails fast with a structured error (no point retrying a 403).

Tool 2 — extract_program_facts:
  v1 BUG: the ENTIRE raw HTML (often 100-300 KB) is pasted into the LLM
  prompt. Traces show prompt_tokens in the tens of thousands for a job
  that needs ~2 KB of visible text.
  v2 FIX: strip tags, keep visible text, keep only lines about rewards /
  scope / KYC / eligibility, cap at ~6,000 chars before calling the LLM.

Tool 3 — score_feasibility: deterministic, no LLM. Free to join, reward
tier, scope breadth, KYC friction, live signals -> 0-100 + GAS/PARK/SKIP.
"""
import json
import re
import time

import requests
from bs4 import BeautifulSoup

BROWSER_UA = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )
}

# Lines worth keeping for the LLM: anything about money, scope, or gates.
KEYWORDS = [
    "reward", "bounty", "payout", "prize", "scope", "in scope",
    "out of scope", "critical", "high", "medium", "low", "kyc",
    "eligible", "submit", "asset", "domain", "program", "tier",
]

EXTRACT_SYSTEM = (
    "You extract structured facts about a bug bounty program. "
    "Reply with JSON only, no other text. Schema: "
    '{"program_name": str|null, "platform": str|null, '
    '"reward_min_usd": number|null, "reward_max_usd": number|null, '
    '"scope_assets": [str, ...] (max 8), '
    '"kyc_required": true|false|"unknown", '
    '"live_signals": [str, ...] (short phrases proving the program is live)}. '
    "If a field is unknown, use null (or \"unknown\" for kyc_required)."
)


def fetch_program_page(url: str, version: str = "v2") -> dict:
    """Fetch a program page. Returns status/bytes/html/error + attempts."""
    started = time.monotonic()
    if version == "v1":
        # BUG: no timeout, no UA, 3 blind retries.
        last_error = None
        for attempt in range(1, 4):
            try:
                resp = requests.get(url)
                return {
                    "ok": resp.status_code == 200,
                    "status": resp.status_code,
                    "bytes": len(resp.content),
                    "html": resp.text if resp.status_code == 200 else "",
                    "error": None if resp.status_code == 200
                    else f"HTTP {resp.status_code}",
                    "attempts": attempt,
                    "elapsed_ms": round((time.monotonic() - started) * 1000),
                }
            except Exception as e:  # noqa: BLE001 - surfaced as tool data
                last_error = f"{type(e).__name__}: {e}"
                time.sleep(1)
        return {
            "ok": False, "status": None, "bytes": 0, "html": "",
            "error": last_error, "attempts": 3,
            "elapsed_ms": round((time.monotonic() - started) * 1000),
        }

    # v2: timeout + browser UA, one retry only on 5xx/timeout.
    last_error = None
    for attempt in range(1, 3):
        try:
            resp = requests.get(url, headers=BROWSER_UA, timeout=15)
            if resp.status_code == 200:
                return {
                    "ok": True, "status": 200, "bytes": len(resp.content),
                    "html": resp.text, "error": None, "attempts": attempt,
                    "elapsed_ms": round((time.monotonic() - started) * 1000),
                }
            if 400 <= resp.status_code < 500:
                # Deterministic client error — retrying never helps.
                return {
                    "ok": False, "status": resp.status_code, "bytes": 0,
                    "html": "", "error": f"HTTP {resp.status_code} (no retry)",
                    "attempts": attempt,
                    "elapsed_ms": round((time.monotonic() - started) * 1000),
                }
            last_error = f"HTTP {resp.status_code}"
        except Exception as e:  # noqa: BLE001 - surfaced as tool data
            last_error = f"{type(e).__name__}: {e}"
        time.sleep(2)
    return {
        "ok": False, "status": None, "bytes": 0, "html": "",
        "error": last_error, "attempts": 2,
        "elapsed_ms": round((time.monotonic() - started) * 1000),
    }


def html_to_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    text = soup.get_text("\n")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return "\n".join(lines)


def relevant_excerpt(text: str, max_chars: int = 6000) -> str:
    """Keep lines mentioning rewards/scope/gates, plus a short head/tail."""
    lines = text.splitlines()
    kept = []
    for i, line in enumerate(lines):
        low = line.lower()
        if any(k in low for k in KEYWORDS):
            kept.append(line)
            if i + 1 < len(lines):
                kept.append(lines[i + 1])
    excerpt = "\n".join(dict.fromkeys(kept))  # dedupe, keep order
    if len(excerpt) < 500:  # too little signal — fall back to the head
        excerpt = text[:max_chars]
    return excerpt[:max_chars]


def extract_program_facts(html: str, llm_call, version: str = "v2") -> dict:
    """LLM extraction. v1 sends raw HTML; v2 sends a trimmed excerpt.

    llm_call(messages, max_tokens) -> {"text", "prompt_tokens", ...}.
    Returns facts + the exact context size sent to the model.
    """
    if version == "v1":
        context = html  # BUG: whole raw HTML into the prompt
    else:
        context = relevant_excerpt(html_to_text(html))

    result = llm_call(
        messages=[
            {"role": "system", "content": EXTRACT_SYSTEM},
            {"role": "user", "content": f"Program page content:\n\n{context}"},
        ],
        max_tokens=500,
    )
    facts = {
        "program_name": None, "platform": None, "reward_min_usd": None,
        "reward_max_usd": None, "scope_assets": [], "kyc_required": "unknown",
        "live_signals": [],
    }
    try:
        parsed = json.loads(result["text"])
        if isinstance(parsed, dict):
            facts.update({k: parsed.get(k, facts[k]) for k in facts})
    except (json.JSONDecodeError, TypeError):
        # LLM returned non-JSON; keep raw text for the verdict step.
        facts["_raw_llm_text"] = result["text"][:500]
    facts["_context_chars"] = len(context)
    facts["_prompt_tokens"] = result["prompt_tokens"]
    facts["_completion_tokens"] = result["completion_tokens"]
    return facts


def score_feasibility(facts: dict) -> dict:
    """Deterministic 0-100 score + verdict. No LLM involved."""
    score = 0
    reasons = []

    reward_max = facts.get("reward_max_usd")
    if isinstance(reward_max, (int, float)):
        if reward_max >= 5000:
            score += 40
            reasons.append(f"top reward ${reward_max:,.0f} (high ceiling)")
        elif reward_max >= 1000:
            score += 30
            reasons.append(f"top reward ${reward_max:,.0f}")
        elif reward_max >= 100:
            score += 15
            reasons.append(f"top reward ${reward_max:,.0f} (small)")
        else:
            reasons.append("reward ceiling low or unknown")
    else:
        reasons.append("no reward figure found on page")

    scope = facts.get("scope_assets") or []
    if len(scope) >= 5:
        score += 25
        reasons.append(f"{len(scope)} scope assets listed")
    elif len(scope) >= 1:
        score += 15
        reasons.append(f"{len(scope)} scope assets listed")
    else:
        reasons.append("no scope assets extracted")

    if facts.get("kyc_required") is False:
        score += 15
        reasons.append("no KYC required")
    elif facts.get("kyc_required") == "unknown":
        score += 5
        reasons.append("KYC status unknown")
    else:
        reasons.append("KYC/ID check required (friction)")

    if facts.get("live_signals"):
        score += 20
        reasons.append(f"live signals: {len(facts['live_signals'])} found")
    else:
        reasons.append("no live-status signal on page")

    score = min(score, 100)
    if score >= 70:
        verdict = "GAS"
    elif score >= 40:
        verdict = "PARK"
    else:
        verdict = "SKIP"
    return {"score": score, "verdict": verdict, "reasons": reasons}
