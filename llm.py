"""FreeModel chat client (OpenAI-compatible API).

The OpenAI client is used so Sentry's OpenAIIntegration can auto-trace
model calls (gen_ai spans with token usage) — no manual token math.

NOTE (10 Dec 2026): freemodel.in is flaky from this VM — the egress
path drops the connection ~2 of 3 times (TLS connects, then the server
never answers). chat() therefore retries transient failures with
backoff instead of failing the whole agent run on one dropped call.
"""
import sys
import time

from openai import (
    APIConnectionError,
    APITimeoutError,
    InternalServerError,
    OpenAI,
    RateLimitError,
)

RETRYABLE = (APIConnectionError, APITimeoutError, RateLimitError, InternalServerError)
MAX_ATTEMPTS = 6
BACKOFFS = [2, 4, 8, 12, 16]  # seconds between attempts


def make_client(api_key: str, base_url: str) -> OpenAI:
    # 20s total timeout: freemodel.in either answers in a few seconds or
    # holds the connection open without responding — don't wait 30s+ per
    # dead attempt when retries will follow anyway.
    return OpenAI(api_key=api_key, base_url=base_url, timeout=20.0)


def chat(client: OpenAI, model: str, messages: list, max_tokens: int = 800,
         temperature: float = 0.2) -> dict:
    """One chat completion with retries on transient failures.

    Returns text + usage counters from the API. Raises the last error
    if every attempt fails.
    """
    last_error = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            resp = client.chat.completions.create(
                model=model,
                messages=messages,
                max_tokens=max_tokens,
                temperature=temperature,
            )
            usage = resp.usage
            return {
                "text": (resp.choices[0].message.content or ""),
                "prompt_tokens": usage.prompt_tokens if usage else 0,
                "completion_tokens": usage.completion_tokens if usage else 0,
                "total_tokens": usage.total_tokens if usage else 0,
                "model": model,
                "llm_attempts": attempt,
            }
        except RETRYABLE as e:
            last_error = e
            print(f"[llm] attempt {attempt}/{MAX_ATTEMPTS} failed "
                  f"({type(e).__name__}), retrying...", file=sys.stderr)
            if attempt < MAX_ATTEMPTS:
                time.sleep(BACKOFFS[min(attempt - 1, len(BACKOFFS) - 1)])
    raise last_error
