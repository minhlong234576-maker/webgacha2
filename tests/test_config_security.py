"""Regression: production mode must not sign sessions with a known default key."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

import os
import sys

sys.path.insert(0, str(ROOT))
from app import config  # noqa: E402 — project root must be added before importing app


original_secret = config.SESSION_SECRET


def rejected(secret: str, dry_run: str) -> bool:
    config.SESSION_SECRET = secret
    os.environ["GACHA_DRY_RUN"] = dry_run
    try:
        config.validate_runtime_config()
    except RuntimeError:
        return True
    return False


original_dry_run = os.environ.get("GACHA_DRY_RUN")
try:
    assert rejected("dev-only-change-me", "false")
    assert rejected("doi-chuoi-nay-thanh-chuoi-ngau-nhien", "false")
    assert rejected("", "false")
    assert rejected("   ", "false")
    assert not rejected("test-only-random-session-key", "false")
    assert not rejected("dev-only-change-me", "true")
finally:
    config.SESSION_SECRET = original_secret
    if original_dry_run is None:
        os.environ.pop("GACHA_DRY_RUN", None)
    else:
        os.environ["GACHA_DRY_RUN"] = original_dry_run

print(">>> SESSION CONFIG SECURITY TEST PASS")
