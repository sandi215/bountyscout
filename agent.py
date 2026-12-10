"""BountyScout — bug bounty program triage agent, traced with Sentry.

One run = one program URL. The whole run is a Sentry root span
(op="gen_ai.invoke_agent"); each tool is a child span
(op="gen_ai.execute_tool"); the LLM calls are auto-traced by Sentry's
OpenAIIntegration as gen_ai spans with token usage. Conversation id is
set so runs show up in Sentry's Conversations view.

If no DSN is configured, the agent still runs locally and returns the
same result dicts — tracing is simply skipped (no fake traces).
"""
import time
import uuid

import sentry_sdk
from sentry_sdk.consts import OP
from sentry_sdk.integrations.openai import OpenAIIntegration

import tools
from config import load_settings
from llm import chat, make_client

VERDICT_SYSTEM = (
    "You are a bug bounty triage assistant. Given extracted program facts "
    "and a feasibility score, write a 2-sentence verdict in plain English: "
    "is this program worth auditing for a solo hunter with no budget? "
    "Mention the single biggest pro and the single biggest risk. No JSON."
)


def init_sentry(dsn: str) -> bool:
    """Init Sentry. Returns False (tracing off) when no DSN is set."""
    if not dsn:
        return False
    sentry_sdk.init(
        dsn=dsn,
        traces_sample_rate=1.0,
        integrations=[OpenAIIntegration()],
    )
    return True


def triage_program(url: str, version: str = "v2", settings: dict | None = None) -> dict:
    """Triage one program. Returns the full result + run stats."""
    settings = settings or load_settings()
    run_id = f"triage-{uuid.uuid4().hex[:8]}"
    started = time.monotonic()
    stats = {"version": version, "url": url, "run_id": run_id}

    client = make_client(settings["freemodel_api_key"], settings["freemodel_base_url"])
    model = settings["freemodel_model"]

    def llm_call(messages, max_tokens=800):
        return chat(client, model, messages, max_tokens=max_tokens)

    traced = bool(settings.get("sentry_dsn"))
    root_span_ctx = None
    if traced:
        # Fresh trace per run: without this, every root span in the
        # process reuses the scope's single propagation context and all
        # runs share one trace id in Sentry.
        sentry_sdk.get_current_scope().set_new_propagation_context()
        try:
            import sentry_sdk.ai as sentry_ai
            sentry_ai.set_conversation_id(run_id)
        except Exception:  # noqa: BLE001 - conversations view is a bonus
            pass
        root_span_ctx = sentry_sdk.start_span(
            name="triage_program",
            attributes={
                "sentry.op": OP.GEN_AI_INVOKE_AGENT,
                "agent.version": version,
                "agent.name": "bountyscout",
                "program_url": url,
            },
        )
        root_span = root_span_ctx.__enter__()
        stats["trace_id"] = root_span.trace_id
    else:
        root_span = None

    def tool_span(tool_name: str):
        """A child span for one tool call (SDK 3.x API)."""
        return sentry_sdk.start_span(
            name=tool_name,
            attributes={"sentry.op": OP.GEN_AI_EXECUTE_TOOL, "tool": tool_name},
        )

    try:
        # --- Tool 1: fetch ---
        with tool_span("fetch_program_page") as span:
            fetched = tools.fetch_program_page(url, version=version)
            span.set_attribute("http.status", fetched.get("status") or 0)
            span.set_attribute("http.bytes", fetched.get("bytes") or 0)
            span.set_attribute("tool.attempts", fetched.get("attempts") or 0)
            span.set_attribute("tool.ok", bool(fetched.get("ok")))
            if not fetched["ok"]:
                span.set_attribute("error", str(fetched.get("error")))
        stats["fetch"] = {k: fetched[k] for k in
                          ("ok", "status", "bytes", "attempts", "elapsed_ms", "error")}

        facts = None
        if fetched["ok"]:
            # --- Tool 2: extract (LLM, auto-traced as gen_ai span) ---
            try:
                with tool_span("extract_program_facts") as span:
                    facts = tools.extract_program_facts(
                        fetched["html"], llm_call, version=version)
                    span.set_attribute("llm.context_chars", facts["_context_chars"])
                    span.set_attribute("llm.prompt_tokens", facts["_prompt_tokens"])
            except Exception as e:  # noqa: BLE001 - recorded, run continues
                stats["extract_error"] = f"{type(e).__name__}: {e}"
                facts = None
            if facts is None:
                scored = {"score": 0, "verdict": "SKIP",
                          "reasons": [f"extraction failed: {stats['extract_error']}"]}
                stats["score"] = scored
                stats["total_tokens"] = 0
                stats["verdict_text"] = (
                    "The page fetched fine, but the extraction LLM call "
                    "failed after retries, so nothing could be scored.")
                stats["facts"] = {}
                stats["elapsed_ms"] = round((time.monotonic() - started) * 1000)
                stats["traced"] = traced
                return stats
            stats["extract"] = {
                "context_chars": facts["_context_chars"],
                "prompt_tokens": facts["_prompt_tokens"],
                "completion_tokens": facts["_completion_tokens"],
            }

            # --- Tool 3: score (deterministic) ---
            with tool_span("score_feasibility") as span:
                scored = tools.score_feasibility(facts)
                span.set_attribute("score", scored["score"])
                span.set_attribute("verdict", scored["verdict"])
            stats["score"] = scored

            # --- Final verdict: one small LLM call on facts only ---
            try:
                with tool_span("write_verdict") as span:
                    verdict = llm_call(
                        messages=[
                            {"role": "system", "content": VERDICT_SYSTEM},
                            {"role": "user", "content":
                             f"Facts: {facts}\nScore: {scored['score']}/100 "
                             f"({scored['verdict']}). Reasons: {scored['reasons']}"},
                        ],
                        max_tokens=200,
                    )
                    span.set_attribute("llm.prompt_tokens", verdict["prompt_tokens"])
                stats["verdict_text"] = verdict["text"]
                stats["verdict_tokens"] = {
                    "prompt": verdict["prompt_tokens"],
                    "completion": verdict["completion_tokens"],
                }
            except Exception as e:  # noqa: BLE001 - recorded, run continues
                stats["verdict_error"] = f"{type(e).__name__}: {e}"
                stats["verdict_text"] = (
                    "Facts were extracted and scored, but the verdict "
                    "summary LLM call failed after retries.")
                stats["verdict_tokens"] = {"prompt": 0, "completion": 0}
                verdict = {"prompt_tokens": 0, "completion_tokens": 0}
            stats["total_prompt_tokens"] = (
                facts["_prompt_tokens"] + verdict["prompt_tokens"])
            stats["total_completion_tokens"] = (
                facts["_completion_tokens"] + verdict["completion_tokens"])
            stats["total_tokens"] = (
                stats["total_prompt_tokens"] + stats["total_completion_tokens"])
        else:
            stats["fetch_failed"] = True
            stats["total_tokens"] = 0
            facts = {"program_name": None}
            scored = {"score": 0, "verdict": "SKIP",
                      "reasons": [f"fetch failed: {fetched['error']}"]}
            stats["score"] = scored
            stats["verdict_text"] = (
                "Could not fetch the program page, so nothing could be "
                "scored. The fetch tool needs fixing before this program "
                "can be triaged.")
    finally:
        if root_span_ctx is not None:
            root_span_ctx.__exit__(None, None, None)

    stats["elapsed_ms"] = round((time.monotonic() - started) * 1000)
    stats["facts"] = {k: v for k, v in (facts or {}).items()
                      if not k.startswith("_")}
    stats["traced"] = traced
    return stats
