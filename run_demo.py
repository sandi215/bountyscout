"""Run BountyScout over a list of programs, v1 then v2, and compare.

Usage:
  python run_demo.py [--version v1|v2|both] [--programs URL,URL,...]

Writes one JSON per version to run-results/<ts>-v1.json / -v2.json and
prints a comparison table (tokens, latency, fetch outcome, score).
Trace IDs are printed so the matching Sentry traces can be found.
"""
import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT_DIR))

from agent import init_sentry, triage_program  # noqa: E402
from config import load_settings  # noqa: E402

DEFAULT_PROGRAMS = [
    # Fetchable program page with real rewards (bug B shows here:
    # v1 sends ~156 KB of raw HTML straight into the LLM).
    "https://bugbounty.fyi/programs/apple-security-bounty",
    # Cloudflare-protected program page (bug A shows here: 403 + retries).
    "https://app.intigriti.com/programs/ideals/ideals/detail",
]


def run_version(version: str, programs: list, settings: dict) -> dict:
    results = []
    for url in programs:
        print(f"[{version}] triaging {url} ...", flush=True)
        try:
            result = triage_program(url, version=version, settings=settings)
        except Exception as e:  # noqa: BLE001 - one bad program must not kill the run
            result = {
                "version": version, "url": url, "run_id": "crashed",
                "fetch": {"ok": False, "status": None, "bytes": 0,
                          "attempts": 0, "elapsed_ms": 0, "error": str(e)},
                "score": {"score": 0, "verdict": "SKIP",
                          "reasons": [f"agent crashed: {type(e).__name__}: {e}"]},
                "total_tokens": 0, "elapsed_ms": 0, "facts": {},
                "traced": bool(settings.get("sentry_dsn")),
                "agent_error": f"{type(e).__name__}: {e}",
            }
            print(f"[{version}]   AGENT ERROR: {type(e).__name__}: {e}", flush=True)
        results.append(result)
        fetch = result["fetch"]
        print(f"[{version}]   fetch ok={fetch['ok']} status={fetch['status']} "
              f"attempts={fetch['attempts']} bytes={fetch['bytes']} "
              f"tokens={result.get('total_tokens', 0)} "
              f"score={result['score']['verdict']} "
              f"trace={result.get('trace_id', 'not-traced')}", flush=True)
    return {
        "version": version,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "programs": results,
        "totals": {
            "tokens": sum(r.get("total_tokens", 0) for r in results),
            "prompt_tokens": sum(r.get("total_prompt_tokens", 0) for r in results),
            "elapsed_ms": sum(r["elapsed_ms"] for r in results),
            "fetches_ok": sum(1 for r in results if r["fetch"]["ok"]),
            "fetch_attempts": sum(r["fetch"]["attempts"] for r in results),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="BountyScout demo runner")
    parser.add_argument("--version", choices=["v1", "v2", "both"], default="both")
    parser.add_argument("--programs", default=",".join(DEFAULT_PROGRAMS),
                        help="comma-separated program URLs")
    args = parser.parse_args()

    settings = load_settings()
    if not settings["freemodel_api_key"]:
        print("ERROR: no FreeModel key in ~/workspace/free-llm/freemodel.env",
              file=sys.stderr)
        return 2
    traced = init_sentry(settings["sentry_dsn"])
    print(f"Sentry tracing: {'ON' if traced else 'OFF (no DSN in sentry.env)'}")
    print(f"LLM: {settings['freemodel_model']} via FreeModel (free tier, $0)")

    programs = [u.strip() for u in args.programs.split(",") if u.strip()]
    versions = ["v1", "v2"] if args.version == "both" else [args.version]

    out_dir = PROJECT_DIR / "run-results"
    out_dir.mkdir(exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    summaries = {}

    for version in versions:
        summary = run_version(version, programs, settings)
        summaries[version] = summary
        out_path = out_dir / f"{ts}-{version}.json"
        out_path.write_text(json.dumps(summary, indent=2))
        print(f"[{version}] results -> {out_path}")

    if len(summaries) == 2:
        v1, v2 = summaries["v1"], summaries["v2"]
        print("\n=== BEFORE vs AFTER (same programs, same agent) ===")
        print(f"total tokens        v1={v1['totals']['tokens']:,}  "
              f"v2={v2['totals']['tokens']:,}")
        print(f"prompt tokens       v1={v1['totals']['prompt_tokens']:,}  "
              f"v2={v2['totals']['prompt_tokens']:,}")
        print(f"fetch attempts      v1={v1['totals']['fetch_attempts']}  "
              f"v2={v2['totals']['fetch_attempts']}")
        print(f"fetches ok          v1={v1['totals']['fetches_ok']}/{len(programs)}  "
              f"v2={v2['totals']['fetches_ok']}/{len(programs)}")
        print(f"total latency       v1={v1['totals']['elapsed_ms']:,}ms  "
              f"v2={v2['totals']['elapsed_ms']:,}ms")
        if v1["totals"]["tokens"]:
            saved = 100 * (1 - v2["totals"]["tokens"] / v1["totals"]["tokens"])
            print(f"token reduction: {saved:.0f}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
