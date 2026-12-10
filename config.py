"""Load local env files. Values are NEVER printed or logged."""
import os
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
FREEMODEL_ENV = Path.home() / "workspace" / "free-llm" / "freemodel.env"
SENTRY_ENV = PROJECT_DIR / "sentry.env"


def _load_env_file(path: Path) -> dict:
    values = {}
    if not path.exists():
        return values
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        values[key.strip()] = val.strip().strip("'").strip('"')
    return values


def load_settings() -> dict:
    """Return settings. Secrets stay in memory only — callers must not log them."""
    fm = _load_env_file(FREEMODEL_ENV)
    se = _load_env_file(SENTRY_ENV)
    return {
        "freemodel_api_key": fm.get("FREEMODEL_API_KEY")
        or os.environ.get("FREEMODEL_API_KEY", ""),
        "freemodel_base_url": "https://freemodel.in/api/v1",
        "freemodel_model": "claude-haiku-5.5",
        "sentry_dsn": se.get("SENTRY_DSN") or os.environ.get("SENTRY_DSN", ""),
    }
