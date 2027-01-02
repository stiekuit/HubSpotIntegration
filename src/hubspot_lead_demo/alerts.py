"""Emails about the service itself: problems, spending, waiting drafts and a daily summary.

An alert never holds a customer's name, address or words, and a failed alert never stops the work.
"""

import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx
from pydantic import BaseModel, Field, ValidationError, field_validator

from .config import Settings
from .store import Store, stamp

log = logging.getLogger(__name__)
RESEND = "https://api.resend.com/emails"
MAX_RECIPIENTS = 5
KINDS = {
    "failed": "Claude failed, and the rules took over",
    "hubspot": "HubSpot did not answer",
    "budget": "Spending on Claude gets close to the daily limit",
    "draft": "A new draft waits for approval",
    "waiting": "A draft has waited too long",
    "summary": "Daily summary of runs, cost and decisions",
}


class Choices(BaseModel):
    """What an admin can change on the settings page."""

    draft_days: int = Field(default=90, ge=30, le=365)
    recipients: list[str] = Field(default=[], max_length=MAX_RECIPIENTS)
    kinds: list[str] = list(KINDS)
    budget_percent: int = Field(default=80, ge=1, le=100)
    waiting_days: int = Field(default=3, ge=1, le=60)
    gap_hours: int = Field(default=6, ge=1, le=72)

    @field_validator("recipients")
    @classmethod
    def _addresses(cls, value: list[str]) -> list[str]:
        if any(not re.fullmatch(r"[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+", v) for v in value):
            raise ValueError("not a valid email address")
        return list(dict.fromkeys(value))

    @field_validator("kinds")
    @classmethod
    def _known(cls, value: list[str]) -> list[str]:
        return [kind for kind in KINDS if kind in value]


def addresses(text: str) -> list[str]:
    return [part for part in re.split(r"[\s,;]+", text) if part]


class Alerts:
    def __init__(self, settings: Settings, store: Store, *,
                 transport: httpx.BaseTransport | None = None) -> None:
        self._settings = settings
        self._store = store
        self._transport = transport
        # Made here, so that a wrong setting stops the start instead of a page later.
        self._defaults = Choices(draft_days=settings.draft_days,
                                 recipients=addresses(settings.alert_emails))
        self.ready = bool(settings.resend_api_key and settings.alert_from)

    def choices(self) -> Choices:
        saved = self._store.setting("choices")
        if saved:
            try:
                return Choices.model_validate_json(saved)
            except ValidationError:
                log.error("the saved settings can't be read, so the defaults apply")
        return self._defaults

    def save(self, choices: Choices) -> None:
        self._store.save_setting("choices", choices.model_dump_json())

    # What happened. Each of these sends at most one email per gap, whatever the number of events.

    def claude_failed(self, error: str) -> None:
        self._raise("failed", "Claude failed, and the rules took over",
                    lambda _: f"The newest problem: {error}\nNo work was lost. Rules and templates "
                              "answer until Claude works again.", "/monitoring")

    def hubspot_failed(self, status: int) -> None:
        answer = f"It answered with error {status}." if status else "No answer arrived."
        self._raise("hubspot", "HubSpot did not answer properly",
                    lambda _: f"{answer} The person or website that sent the request was told to "
                              "try again.", "/monitoring")

    def spent(self, usd: float, limit: float) -> None:
        full = usd >= limit
        title = ("The daily limit for Claude is reached" if full else
                 "Spending on Claude is close to the daily limit")
        self._raise("budget", title,
                    lambda _: f"Spent today: ${usd:.2f} of ${limit:.2f}. At the limit, rules and "
                              "templates take over until midnight UTC.", "/monitoring",
                    key=f"budget {'full' if full else 'near'} {datetime.now(UTC):%Y-%m-%d}",
                    due=lambda choices: usd * 100 >= limit * choices.budget_percent)

    def draft_ready(self) -> None:
        def text(_: Choices) -> str:
            count, _oldest = self._store.waiting()
            return f"Drafts waiting for a person: {count}."
        self._raise("draft", "A new draft waits for approval", text, "/drafts")

    def daily(self) -> bool:
        """The daily job: delete old drafts, then report. Runs once per day, UTC."""
        now = datetime.now(UTC)
        today = now.replace(hour=0, minute=0, second=0, microsecond=0)
        if not self._store.claim_alert(f"daily {today:%Y-%m-%d}", stamp(today)):
            return False
        choices = self.choices()
        cleared = self._store.clear_old(choices.draft_days)
        count, oldest = self._store.waiting()
        if oldest and oldest < stamp(now - timedelta(days=choices.waiting_days)):
            self._raise("waiting", "A draft has waited too long",
                        lambda _: f"Drafts waiting for a person: {count}. The oldest arrived on "
                                  f"{oldest[:10]}.", "/drafts")
        since = today - timedelta(days=1)
        runs = self._store.day(since, today)
        made = self._store.decided(since, today)
        self._raise("summary", f"Summary for {since:%d %B %Y}", lambda _: (
            f"Runs: {runs['runs']}, of which {runs['by_claude']} by Claude.\n"
            f"Failed over to rules: {runs['failed']}\n"
            f"Spent on Claude: ${runs['cost_usd']:.2f}\n"
            f"Drafts approved: {made['approved']}\nDrafts rejected: {made['rejected']}\n"
            f"Drafts waiting now: {count}\nOld drafts deleted today: {cleared}"), "/monitoring")
        return True

    def test(self) -> str:
        """Empty when it worked, otherwise what went wrong."""
        return self._send("test", "Test message", "Alerts from this service reach you.", "",
                          self.choices().recipients, f"test {stamp()}")

    # Sending

    def _raise(self, kind: str, title: str, text: Callable[[Choices], str], path: str, *,
               key: str = "", due: Callable[[Choices], bool] | None = None) -> None:
        """Problems are logged and never reach the caller."""
        if not self.ready:
            return
        try:
            choices = self.choices()
            if kind not in choices.kinds or not choices.recipients or (due and not due(choices)):
                return
            now = datetime.now(UTC)
            gap = now - timedelta(hours=choices.gap_hours)
            # A key that names its day is used once. The others may repeat after the gap.
            if not self._store.claim_alert(key or kind, "" if key else stamp(gap)):
                return
            if self._send(kind, title, text(choices), path, choices.recipients,
                          f"{key or kind} {stamp(now)}"):
                self._store.free_alert(key or kind)  # the next event tries again
        except Exception:
            log.exception("alert %s failed", kind)

    def _send(self, kind: str, title: str, text: str, path: str, to: list[str],
              key: str) -> str:
        where = self._settings.site_url.rstrip("/")
        lines = [text]
        if where and path:
            lines.append(where + path)
        if self._settings.simulated:
            lines.append("This is the demo with made-up accounts.")
        lines.append("An admin chooses who gets which alerts under Settings.")
        problem = ""
        try:
            with httpx.Client(timeout=5, transport=self._transport) as client:
                answer = client.post(RESEND, headers={
                    "Authorization": f"Bearer {self._settings.resend_api_key}",
                    "Idempotency-Key": key[:256]}, json={
                    "from": self._settings.alert_from, "to": to,
                    "subject": f"{self._settings.site_title}: {title}",
                    "text": "\n\n".join(lines)})
            if answer.status_code >= 400:
                problem = f"the mail service refused it, error {answer.status_code}"
        except httpx.HTTPError as error:
            problem = f"the mail service did not answer ({type(error).__name__})"
        if problem:
            log.error("alert %s: %s", kind, problem)
        self._store.log_alert(title, len(to), problem)
        return problem
