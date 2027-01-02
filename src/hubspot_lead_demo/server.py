"""The hosted service. Settings come from environment variables only."""

import logging
import os

from fastapi import FastAPI

from .app import build_service
from .config import Settings

MIN_PASSWORD = 12


def create() -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # its URLs contain email addresses
    settings = Settings.from_env()
    missing = []
    if not settings.database_url.startswith(("postgres://", "postgresql://")):
        missing.append("DATABASE_URL (a PostgreSQL address)")
    if len(settings.admin_password) < MIN_PASSWORD:
        missing.append(f"ADMIN_PASSWORD (at least {MIN_PASSWORD} characters)")
    if not settings.simulated and not settings.hubspot_token:
        missing.append("HUBSPOT_ACCESS_TOKEN, or SIMULATED=1")
    if settings.guest_password and settings.guest_password == settings.admin_password:
        missing.append("a GUEST_PASSWORD that differs from ADMIN_PASSWORD")
    if missing:
        raise RuntimeError("Set these before starting: " + "; ".join(missing))
    return build_service(settings, use_ai=bool(os.environ.get("ANTHROPIC_API_KEY")))
