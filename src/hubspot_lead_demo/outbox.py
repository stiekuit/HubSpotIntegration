"""Emails an approved draft to the customer. Only an approval calls this.

The demo with made-up accounts never sends: it does everything else and says so. The same goes
for made-up addresses in a real HubSpot account, because those emails would bounce.
"""

import logging
import re
from datetime import timedelta
from email.utils import parseaddr

import httpx

from .config import Settings
from .store import Row

log = logging.getLogger(__name__)
RESEND = "https://api.resend.com/emails"
ADDRESS = re.compile(r"[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+")
# Names that are reserved for examples and tests (RFC 2606), so nobody can have a mailbox there.
MADE_UP = re.compile(r"(^|\.)(example(\.(com|net|org))?|test|invalid|localhost)$")
# Resend remembers a key for 24 hours. Until then, a repeat can't send a second email.
REPEAT_IS_SAFE = timedelta(hours=23)
OPT_OUT = "If you would rather not hear from us, reply to this email and say so."
# Kept in place of the mail service's id when nothing was really sent
SIMULATED, TEST_ADDRESS = "simulated", "test address"
NOT_REAL = (SIMULATED, TEST_ADDRESS)


class MailError(Exception):
    """sent_maybe: no clear answer came, so the email may be on its way."""

    def __init__(self, problem: str, *, sent_maybe: bool) -> None:
        super().__init__(problem)
        self.sent_maybe = sent_maybe


class Outbox:
    def __init__(self, settings: Settings, *, simulated: bool | None = None,
                 transport: httpx.BaseTransport | None = None) -> None:
        self._settings = settings
        self._transport = transport
        self.simulated = settings.simulated if simulated is None else simulated
        # When this is off, an approved draft becomes a task and a person sends the email.
        self.on = self.simulated or settings.sends_email

    def ending(self, draft: Row) -> str:
        """What code adds below the message. The approver sees it on the page."""
        name = parseaddr(self._settings.email_from)[0]
        # An answer to someone's own question needs no way out. A message out of the blue does.
        return "\n\n".join(part for part in (
            name, OPT_OUT if draft["kind"] != "reply" else "") if part)

    def text(self, draft: Row) -> str:
        return "\n\n".join(part for part in (draft["message"].rstrip(), self.ending(draft)) if part)

    def send(self, draft: Row) -> str:
        """The id of the email. The draft's own id makes a repeat harmless."""
        to = draft["contact_email"]
        if self.simulated:
            return SIMULATED
        if not ADDRESS.fullmatch(to):
            raise MailError("This is not a usable email address.", sent_maybe=False)
        if MADE_UP.search(to.rpartition("@")[2].lower()):
            return TEST_ADDRESS
        try:
            with httpx.Client(timeout=15, transport=self._transport) as client:
                answer = client.post(RESEND, headers={
                    "Authorization": f"Bearer {self._settings.resend_api_key}",
                    "Idempotency-Key": f"draft-{draft['id']}"}, json={
                    "from": self._settings.email_from, "to": [to],
                    "reply_to": self._settings.email_reply_to,
                    "subject": draft["subject"], "text": self.text(draft)})
        except (httpx.ConnectError, httpx.ConnectTimeout) as error:
            raise MailError("The mail service could not be reached.", sent_maybe=False) from error
        except httpx.HTTPError as error:
            raise MailError("The mail service did not answer.", sent_maybe=True) from error
        status = answer.status_code
        if status >= 400:
            # 409 means that an earlier try with this key did arrive.
            raise MailError(f"The mail service answered with error {status}.",
                            sent_maybe=status >= 500 or status == 409)
        try:
            return str(answer.json()["id"])
        except (ValueError, KeyError, TypeError):
            log.warning("the mail service accepted an email but gave no id")
            return "sent"
