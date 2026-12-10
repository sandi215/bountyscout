"""Verify the Sentry DSN end-to-end WITHOUT printing the DSN.

Sends one test event + one test transaction through the real SDK
transport and records only the HTTP status codes returned by the
ingest endpoint. 200 = the envelope was accepted by Sentry.
"""
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT_DIR))

import sentry_sdk
from sentry_sdk.transport import HttpTransport

from config import load_settings

STATUSES = []


class RecordingTransport(HttpTransport):
    def _request(self, method, endpoint_type, body, headers, **kwargs):
        resp = super()._request(method, endpoint_type, body, headers, **kwargs)
        try:
            STATUSES.append(getattr(resp, "status", getattr(resp, "status_code", "?")))
        except Exception:  # noqa: BLE001 - recording only
            STATUSES.append("?")
        return resp


def main() -> int:
    settings = load_settings()
    dsn = settings["sentry_dsn"]
    if not dsn:
        print("ERROR: no DSN in sentry.env")
        return 2
    sentry_sdk.init(
        dsn=dsn,
        traces_sample_rate=1.0,
        transport=RecordingTransport,
    )
    with sentry_sdk.start_span(
        name="verify_sentry_connection",
        attributes={"sentry.op": "test", "check": "dsn-connectivity"},
    ):
        with sentry_sdk.start_span(name="verify_span"):
            pass
        sentry_sdk.capture_message("BountyScout DSN connectivity check")
    sentry_sdk.flush(timeout=15)
    print("ingest HTTP statuses:", STATUSES)
    ok = bool(STATUSES) and all(s == 200 for s in STATUSES)
    print("RESULT:", "DELIVERED (all 200)" if ok else "NOT VERIFIED — check statuses above")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
