"""Settings, read from environment variables."""

import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    # repr=False keeps secrets out of logs and tracebacks.
    hubspot_token: str = field(default="", repr=False)
    hubspot_client_secret: str = field(default="", repr=False)
    leads_api_key: str = field(default="", repr=False)
    admin_password: str = field(default="", repr=False)
    guest_password: str = field(default="", repr=False)
    guest_scores_per_minute: int = 2
    database_url: str = field(default="demo.db", repr=False)
    daily_budget_usd: float = 2.0
    public_webhook_url: str = ""
    simulated: bool = False
    site_title: str = "CRM AI demo"
    pipeline: str = "default"
    deal_stage: str = ""  # empty: the first stage of the pipeline
    model: str = "claude-opus-5-6"
    site_url: str = ""
    resend_api_key: str = field(default="", repr=False)
    alert_from: str = ""
    alert_emails: str = field(default="", repr=False)
    email_from: str = ""
    email_reply_to: str = field(default="", repr=False)
    draft_days: int = 90
    cron_secret: str = field(default="", repr=False)

    @property
    def sends_email(self) -> bool:
        """Approved drafts go to the customer only when all three are set."""
        return bool(self.resend_api_key and self.email_from and self.email_reply_to)

    @classmethod
    def from_env(cls) -> "Settings":
        env = os.environ.get
        host = env("VERCEL_PROJECT_PRODUCTION_URL", "")  # set by Vercel, without https://
        return cls(
            hubspot_token=env("HUBSPOT_ACCESS_TOKEN", ""),
            hubspot_client_secret=env("HUBSPOT_CLIENT_SECRET", ""),
            leads_api_key=env("LEADS_API_KEY", ""),
            admin_password=env("ADMIN_PASSWORD", ""),
            guest_password=env("GUEST_PASSWORD", ""),
            guest_scores_per_minute=int(env("GUEST_SCORES_PER_MINUTE")
                                        or cls.guest_scores_per_minute),
            database_url=env("DATABASE_URL") or cls.database_url,
            daily_budget_usd=float(env("DAILY_AI_BUDGET_USD") or 2),
            public_webhook_url=env("PUBLIC_WEBHOOK_URL", ""),
            simulated=env("SIMULATED", "").lower() in ("1", "true", "yes"),
            site_title=env("SITE_TITLE") or cls.site_title,
            pipeline=env("HUBSPOT_PIPELINE") or cls.pipeline,
            deal_stage=env("HUBSPOT_DEAL_STAGE", ""),
            model=env("CLAUDE_MODEL") or cls.model,
            site_url=env("SITE_URL") or (f"https://{host}" if host else ""),
            resend_api_key=env("RESEND_API_KEY") or env("HubSpotRESEND_API_KEY", ""),
            alert_from=env("ALERT_FROM", ""),
            alert_emails=env("ALERT_EMAILS", ""),
            email_from=env("EMAIL_FROM", ""),
            email_reply_to=env("EMAIL_REPLY_TO", ""),
            draft_days=int(env("DRAFT_DAYS") or cls.draft_days),
            cron_secret=env("CRON_SECRET", ""),
        )


def load_env_file(path: Path) -> None:
    """Read NAME=value lines. Variables that are already set win."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        name, separator, value = line.partition("=")
        name, value = name.strip(), value.strip().strip("\"'")
        if separator and name and not name.startswith("#") and value:
            os.environ.setdefault(name, value)
