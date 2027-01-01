"""Settings, read from environment variables."""

import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Settings:
    # repr=False keeps secrets out of logs and tracebacks.
    hubspot_token: str = field(default="", repr=False)
    hubspot_client_secret: str = field(default="", repr=False)
    leads_api_key: str = field(default="", repr=False)
    public_webhook_url: str = ""
    pipeline: str = "default"
    deal_stage: str = ""  # empty: the first stage of the pipeline
    model: str = "claude-opus-5-6"

    @classmethod
    def from_env(cls) -> "Settings":
        env = os.environ.get
        return cls(
            hubspot_token=env("HUBSPOT_ACCESS_TOKEN", ""),
            hubspot_client_secret=env("HUBSPOT_CLIENT_SECRET", ""),
            leads_api_key=env("LEADS_API_KEY", ""),
            public_webhook_url=env("PUBLIC_WEBHOOK_URL", ""),
            pipeline=env("HUBSPOT_PIPELINE") or cls.pipeline,
            deal_stage=env("HUBSPOT_DEAL_STAGE", ""),
            model=env("CLAUDE_MODEL") or cls.model,
        )
