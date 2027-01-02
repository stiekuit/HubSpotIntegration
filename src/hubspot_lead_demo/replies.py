"""Draft a reply to a promising enquiry. A person approves it on the web page."""

import anthropic

from .agent import REPLY_SYSTEM, Draft, write_draft
from .budget import Budget
from .claude import Usage
from .knowledge import Library
from .models import Lead, Qualification
from .store import Row, Store


def reply_with_rules(q: Qualification) -> Draft:
    """A plain template, so that an enquiry gets a reply without the model."""
    return Draft(
        reason=q.next_step,
        sources=[],
        subject="Your enquiry",
        message="Thank you for getting in touch. Before I suggest anything, I'd like to understand "
                "what you need and by when.\n\nWould a short call in the next few days suit you?",
    )


class Replier:
    def __init__(self, client: anthropic.Anthropic | None, model: str, store: Store,
                 budget: Budget | None = None, library: Library | None = None) -> None:
        self._client = client
        self._model = model
        self._store = store
        self._budget = budget or Budget()
        self._library = library or Library()

    def queue(self, lead: Lead, q: Qualification, *, contact_id: str, company_id: str | None,
              deal_id: str, owner_id: str) -> bool:
        """Put a reply on the approval page. True when one waits, also from an earlier try."""
        if self._store.reply_waits(lead.lead_id):
            return True
        usage = Usage()
        draft = None
        if self._client and self._budget.allows(usage):
            draft = write_reply(self._client, self._model, lead, self._library, usage)
        self._budget.record("draft a reply", lead.lead_id, bool(draft), usage)
        source = "claude" if draft else "rules"
        draft = draft or reply_with_rules(q)
        return self._store.add_draft({
            **reply_row(lead, draft, source), "company_id": company_id or "", "deal_id": deal_id,
            "contact_id": contact_id, "owner_id": owner_id})


def reply_row(lead: Lead, draft: Draft, source: str) -> Row:
    """The reply as plain values, before HubSpot's numbers are added."""
    greeting = f"Hi {lead.first_name}," if lead.first_name else "Hello,"
    return {
        "kind": "reply", "lead_id": lead.lead_id, "enquiry": lead.message,
        "company_name": lead.company or lead.company_domain or lead.email,
        "contact_email": lead.email, "quiet_days": 0, "source": source,
        "reason": draft.reason, "sources": draft.sources, "subject": draft.subject,
        "message": f"{greeting}\n\n{draft.message}",
    }


def write_reply(client: anthropic.Anthropic, model: str, lead: Lead, library: Library,
                usage: Usage) -> Draft | None:
    # Name and email are not needed for the reply, so they are not sent. Code adds the greeting.
    return write_draft(
        client, model, system=REPLY_SYSTEM, history=None, library=library, secrets=[], usage=usage,
        account={"company": lead.company, "company_domain": lead.company_domain,
                 "job_title": lead.job_title, "enquiry": lead.message})
