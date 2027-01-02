"""Find past customers and prospects that went quiet, and draft a message to each.

Nothing is sent. A draft becomes a HubSpot task, straight away or after approval on the web page,
so a person decides what goes out.
"""

import html
import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import anthropic
from pydantic import BaseModel, Field

from .agent import Draft, write_draft
from .budget import Budget
from .claude import Usage
from .hubspot import HubSpotClient, HubSpotError, Json
from .knowledge import Library
from .models import Lead
from .store import Row, Store

log = logging.getLogger(__name__)

TASK_PREFIX = "Reconnect with "
MAX_SCAN = 200  # each company scanned costs a few more HubSpot calls

MAX_NOTES = 5
STALE_CLAIM = timedelta(minutes=5)


class Deal(BaseModel):
    name: str
    won: bool
    closed: datetime
    amount: float = 0
    lost_reason: str = ""


class Account(BaseModel):
    company_id: str
    name: str
    industry: str = ""
    owner_id: str = ""
    last_touch: datetime
    deals: list[Deal]  # newest first
    contact_id: str
    contact_email: str
    contact_first_name: str = ""

    @property
    def won_total(self) -> float:
        return sum(d.amount for d in self.deals if d.won)

    @property
    def was_customer(self) -> bool:
        return any(d.won for d in self.deals)


class Suggestion(BaseModel):
    account: Account
    quiet_days: int
    draft: Draft
    source: Literal["claude", "rules"]
    usage: Usage = Field(default_factory=Usage, exclude=True)
    task_id: str | None = None
    queued: bool = False

    @property
    def email_text(self) -> str:
        name = self.account.contact_first_name
        return f"{f'Hi {name},' if name else 'Hello,'}\n\n{self.draft.message}"


class Skipped(BaseModel):
    name: str
    why: str


class Report(BaseModel):
    suggestions: list[Suggestion]
    skipped: list[Skipped]
    not_shown: int = 0  # dormant too, but beyond the limit


def draft_with_rules(account: Account, library: Library) -> Draft:
    """Plain templates, so the feature works without the model. The best matching case study is
    only a hint for the salesperson: a template can't judge whether it belongs in the email."""
    topic = " ".join([account.industry, *(d.name for d in account.deals)])
    hits = library.search(topic.replace(account.name, ""), limit=1)
    sources = [hits[0].id] if hits else []
    latest = account.deals[0]
    when = f"{latest.closed:%B %Y}"
    if account.was_customer:
        won = next(d for d in account.deals if d.won)
        return Draft(
            reason=f"Past customer: {won.name} was won in {won.closed:%B %Y}.",
            sources=sources,
            subject="How is everything running?",
            message=f"We last worked together in {won.closed:%B %Y}, and I wanted to check how "
                    "things are going since then. Is there anything you'd like to improve or "
                    "add?\n\nWould a short call in the next week or two be useful?",
        )
    return Draft(
        reason=f"{latest.name} did not go ahead in {when}. Plans may have changed since."
               + (f" Lost reason on record: {latest.lost_reason}." if latest.lost_reason else ""),
        sources=sources,
        subject="Is this still on your list?",
        message=f"We spoke about a project around {when}, and it wasn't the right time. I wanted "
                "to ask whether anything has changed on your side.\n\nIs it worth a short call, "
                "or should I check back later in the year?",
    )


class Reactivator:
    def __init__(
        self, hubspot: HubSpotClient, claude: anthropic.Anthropic | None, model: str,
        *, now: datetime | None = None, store: Store | None = None,
        budget: Budget | None = None, library: Library | None = None,
    ) -> None:
        self._hubspot = hubspot
        self._claude = claude
        self._model = model
        self._now = now or datetime.now(UTC)
        self._store = store
        self._budget = budget or Budget()
        self._library = library or Library()

    def run(
        self, *, days: int = 180, limit: int = 10, save: bool = False, queue: bool = False
    ) -> Report:
        """Most valuable past customers first. save makes HubSpot tasks. queue puts the drafts on
        the approval page. With neither, nothing is written."""
        cutoff = self._now - timedelta(days=days)
        accounts: list[Account] = []
        skipped: list[Skipped] = []
        for company in self._candidates(cutoff):
            found = self._check(company, cutoff)
            if isinstance(found, Account):
                accounts.append(found)
            elif found:
                skipped.append(found)
        accounts.sort(key=lambda a: (-a.won_total, not a.was_customer, a.last_touch))
        suggestions = []
        for account in accounts[:limit]:
            suggestion = self._suggest(account)
            if save:
                suggestion.task_id = create_task(self._hubspot, draft_row(suggestion))
            elif queue and self._store:
                suggestion.queued = self._store.add_draft(draft_row(suggestion))
            suggestions.append(suggestion)
        return Report(suggestions=suggestions, skipped=skipped,
                      not_shown=max(0, len(accounts) - limit))

    def _candidates(self, cutoff: datetime) -> list[Json]:
        """Companies with a deal that were last contacted before the cutoff, or never."""
        has_deal = {"propertyName": "num_associated_deals", "operator": "GTE", "value": "1"}
        last = "notes_last_contacted"
        before = str(int(cutoff.timestamp() * 1000))
        rows, more = self._hubspot.search(
            "companies",
            [[has_deal, {"propertyName": last, "operator": "LT", "value": before}],
             [has_deal, {"propertyName": last, "operator": "NOT_HAS_PROPERTY"}]],
            ["name", "domain", "industry", "hubspot_owner_id", last],
            limit=MAX_SCAN,
        )
        if more:
            log.warning("Only the first %s quiet companies were checked", MAX_SCAN)
        return rows

    def _check(self, company: Json, cutoff: datetime) -> Account | Skipped | None:
        """The account when it is worth contacting, or why not. None: it isn't quiet."""
        hs, company_id, props = self._hubspot, str(company["id"]), company["properties"]
        name = props.get("name") or props.get("domain") or f"Company {company_id}"
        deals: list[Deal] = []
        for deal_id in hs.linked_ids("companies", company_id, "deals"):
            row = hs.get("deals", deal_id, ["dealname", "amount", "closedate", "hs_is_closed",
                                            "hs_is_closed_won", "closed_lost_reason"])
            if not row:
                continue
            deal = row["properties"]
            if deal.get("hs_is_closed") != "true":
                return Skipped(name=name, why="has an open deal, so sales is already on it")
            if closed := _date(deal.get("closedate")):
                deals.append(Deal(
                    name=deal.get("dealname") or "An earlier deal", closed=closed,
                    won=deal.get("hs_is_closed_won") == "true",
                    amount=float(deal.get("amount") or 0),
                    lost_reason=deal.get("closed_lost_reason") or "",
                ))
        if not deals:
            return None
        deals.sort(key=lambda d: d.closed, reverse=True)
        contacted = _date(props.get("notes_last_contacted"))
        last_touch = max(contacted, deals[0].closed) if contacted else deals[0].closed
        if last_touch >= cutoff:
            return None
        if why := self._decided(company_id, cutoff):
            return Skipped(name=name, why=why)
        if recent_task(hs, company_id, cutoff):
            return Skipped(name=name, why="already has a recent reconnect task")
        contact = self._contact(company_id)
        if not contact:
            return Skipped(name=name, why="has no contact who can be emailed")
        return Account(
            company_id=company_id, name=name, industry=props.get("industry") or "",
            owner_id=props.get("hubspot_owner_id") or "", last_touch=last_touch, deals=deals,
            contact_id=str(contact["id"]), contact_email=contact["properties"]["email"],
            contact_first_name=contact["properties"].get("firstname") or "",
        )

    def _decided(self, company_id: str, cutoff: datetime) -> str:
        """What our own records say against another draft now. Empty when nothing does."""
        draft = self._store.last_draft(company_id, cutoff) if self._store else None
        if not draft:
            return ""
        if draft["status"] == "rejected":
            return "had a draft rejected recently"
        if draft["status"] != "approved":
            return "has a draft waiting for approval"
        # Someone who deletes the task in HubSpot wants the account to be found again.
        if self._hubspot.get("tasks", draft["task_id"], ["hs_task_subject"]):
            return "already has a recent reconnect task"
        return ""

    def _contact(self, company_id: str) -> Json | None:
        """The most recently contacted person who has not unsubscribed or bounced."""
        people = []
        for contact_id in self._hubspot.linked_ids("companies", company_id, "contacts"):
            row = self._hubspot.get("contacts", contact_id, [
                "email", "firstname", "hs_email_optout", "hs_email_hard_bounce_reason_enum",
                "notes_last_contacted"])
            if not row:
                continue
            props = row["properties"]
            if (props.get("email") and props.get("hs_email_optout") != "true"
                    and not props.get("hs_email_hard_bounce_reason_enum")):
                people.append(row)
        return max(people, default=None,
                   key=lambda p: p["properties"].get("notes_last_contacted") or "")

    def _suggest(self, account: Account) -> Suggestion:
        quiet_days = (self._now - account.last_touch).days
        usage = Usage()
        draft = None
        if self._claude and self._budget.allows(usage):
            draft = write_draft(
                self._claude, self._model,
                # The contact's name and email are not needed for the draft, so they are not sent.
                account={"today": f"{self._now:%Y-%m-%d}", "company": account.name,
                         "industry": account.industry, "days_since_last_contact": quiet_days,
                         "was_customer": account.was_customer},
                history=lambda: self._history(account), library=self._library,
                secrets=[d.lost_reason for d in account.deals], usage=usage)
        self._budget.record("draft a message", account.company_id, bool(draft), usage)
        return Suggestion(account=account, quiet_days=quiet_days, usage=usage,
                          draft=draft or draft_with_rules(account, self._library),
                          source="claude" if draft else "rules")

    def _history(self, account: Account) -> dict[str, Any]:
        """What the agent sees when it looks the account up."""
        deals = [{"name": d.name, "outcome": "won" if d.won else "lost",
                  "closed": f"{d.closed:%Y-%m-%d}", "internal_lost_reason": d.lost_reason}
                 for d in account.deals[:5]]
        try:
            notes: Any = self._notes(account)
        except HubSpotError as error:
            log.warning("notes for company %s: %s", account.company_id, error)
            notes = "could not be read; work from the deals"
        return {"past_deals": deals, "recent_notes": notes}

    def _notes(self, account: Account) -> list[dict[str, str]]:
        ids = self._hubspot.linked_ids("contacts", account.contact_id, "notes")
        rows = [self._hubspot.get("notes", i, ["hs_note_body", "hs_timestamp"])
                for i in sorted(ids, key=int, reverse=True)[:MAX_NOTES]]
        return [{"date": (row["properties"].get("hs_timestamp") or "")[:10],
                 "text": without_contact_details(row["properties"].get("hs_note_body") or "",
                                                 account.contact_first_name)}
                for row in rows if row]


def without_contact_details(note: str, first_name: str) -> str:
    """Plain text without email addresses, phone numbers and the contact's first name.

    Other personal details that someone typed into a note are not recognised."""
    text = html.unescape(re.sub(r"<[^>]+>", " ", note))
    text = re.sub(r"\S+@\S+", "[email]", text)
    text = re.sub(r"(?<![\d-])(?!\d{4}-\d\d-\d\d\b)\+?\d[\d ()-]{7,}\d", "[phone]", text)
    if first_name:
        text = re.sub(rf"\b{re.escape(first_name)}\b", "[contact]", text, flags=re.IGNORECASE)
    return " ".join(text.split())[:1000]


def recent_task(hubspot: HubSpotClient, company_id: str, since: datetime) -> str | None:
    """The id of a reconnect task made since then, whether or not it is finished."""
    for task_id in hubspot.linked_ids("companies", company_id, "tasks"):
        task = hubspot.get("tasks", task_id, ["hs_task_subject", "hs_createdate"])
        if task and (task["properties"].get("hs_task_subject") or "").startswith(TASK_PREFIX):
            created = _date(task["properties"].get("hs_createdate"))
            if not created or created >= since:
                return task_id
    return None


def draft_row(s: Suggestion) -> Row:
    """The draft as plain values, for the database and for the task."""
    return {
        "company_id": s.account.company_id, "company_name": s.account.name,
        "contact_id": s.account.contact_id, "contact_email": s.account.contact_email,
        "owner_id": s.account.owner_id, "quiet_days": s.quiet_days, "source": s.source,
        "reason": s.draft.reason, "sources": s.draft.sources, "subject": s.draft.subject,
        "message": s.email_text,
    }


def create_task(hubspot: HubSpotClient, draft: Row, approved_by: str = "") -> str:
    """The links go in the same call, so a failure can't leave a task that repeats miss."""
    properties = {
        "hs_timestamp": datetime.now(UTC).isoformat(timespec="milliseconds"),
        "hs_task_subject": f"{TASK_PREFIX}{draft['company_name']}",
        "hs_task_body": task_body(draft, approved_by),
        "hs_task_type": "EMAIL",
        "hs_task_status": "NOT_STARTED",
    }
    if draft["owner_id"]:
        properties["hubspot_owner_id"] = draft["owner_id"]
    task = hubspot.create("tasks", properties, links=[
        ("companies", draft["company_id"]), ("contacts", draft["contact_id"])])
    return str(task["id"])


def task_body(draft: Row, approved_by: str = "") -> str:
    """Task notes are HTML, so CRM and model text is escaped."""
    def e(text: str) -> str:
        return html.escape(text).replace("\n", "<br>")

    writer = "Claude" if draft["source"] == "claude" else "a template"
    status = (f"Draft by {writer}, approved by {e(approved_by)}. Send it yourself." if approved_by
              else f"Draft by {writer}. Check it, edit it, then send it yourself.")
    study = (f"<p><b>Related case study:</b> {e(', '.join(draft['sources']))}</p>"
             if draft["sources"] else "")
    return (
        f"<p><b>{status}</b></p>"
        f"<p><b>Quiet for {draft['quiet_days']} days.</b> {e(draft['reason'])}</p>{study}"
        f"<p><b>To:</b> {e(draft['contact_email'])}<br><b>Subject:</b> {e(draft['subject'])}</p>"
        f"<p>{e(draft['message'])}</p>"
    )


def out_of_date(hubspot: HubSpotClient, draft: Row) -> str:
    """Why a draft should no longer go out. A draft can wait for weeks, and the search looked at
    the account only once. Empty when nothing has changed."""
    contact = hubspot.get("contacts", draft["contact_id"], [
        "email", "hs_email_optout", "hs_email_hard_bounce_reason_enum"])
    if not contact or contact["properties"].get("email") != draft["contact_email"]:
        return "This contact was removed from HubSpot, or has another email address now."
    if contact["properties"].get("hs_email_optout") == "true":
        return "This contact has unsubscribed."
    if contact["properties"].get("hs_email_hard_bounce_reason_enum"):
        return "Email to this address bounced."
    company = hubspot.get("companies", draft["company_id"], ["notes_last_contacted"])
    last = _date(company["properties"].get("notes_last_contacted")) if company else None
    if last and last > datetime.fromisoformat(draft["created_at"]):
        return "Someone has contacted this account since the draft was written."
    for deal_id in hubspot.linked_ids("companies", draft["company_id"], "deals"):
        deal = hubspot.get("deals", deal_id, ["hs_is_closed"])
        if deal and deal["properties"].get("hs_is_closed") != "true":
            return "This account has an open deal now, so sales is already on it."
    return ""


class ApprovalError(Exception):
    """Why an approval did not go through: handled, empty, changed or hubspot."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def approve(
    hubspot: HubSpotClient, store: Store, draft_id: str, *, subject: str, message: str, who: str
) -> str:
    """Turn a draft into a HubSpot task, once, even when the button is pressed twice."""
    draft = store.draft(draft_id)
    if not draft:
        raise ApprovalError("handled")
    if not subject.strip() or not message.strip():
        raise ApprovalError("empty")
    if not store.claim(draft_id, subject, message, who, datetime.now(UTC) - STALE_CLAIM):
        raise ApprovalError("handled")
    try:
        # An earlier try may have made the task and then lost the answer.
        made = datetime.fromisoformat(draft["created_at"])
        task_id = recent_task(hubspot, draft["company_id"], made)
        if not task_id:
            if why := out_of_date(hubspot, draft):
                store.release(draft_id, f"{why} Delete or reject this draft.")
                raise ApprovalError("changed")
            task_id = create_task(hubspot, {**draft, "subject": subject, "message": message}, who)
    except HubSpotError as error:
        log.error("approval of draft %s failed: %s", draft_id, error)
        store.release(draft_id, "HubSpot did not accept the task. It is safe to approve again.")
        raise ApprovalError("hubspot") from error
    store.approved(draft_id, task_id)
    return task_id


def _date(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


# Made-up history, for a demo account that is too new to have quiet customers.
# example.com is reserved for examples, so these addresses belong to nobody.
SAMPLES: list[tuple[Lead, dict[str, Any]]] = [
    (Lead(email="naledi@harbourfoods.example.com", first_name="Naledi", company="Harbour Foods",
          message="sample", submission_id="sample-harbour-foods"),
     {"dealname": "Harbour Foods - order portal", "won": True, "amount": "48000", "days": 270,
      "note": "Portal is live. Naledi said the next step would be orders that arrive by email: "
              "staff still type those in by hand. Agreed to look at it after the busy season."}),
    (Lead(email="omar@ridgeway.example.com", first_name="Omar", company="Ridgeway College",
          message="sample", submission_id="sample-ridgeway-college"),
     {"dealname": "Ridgeway College - admissions chatbot", "won": False, "amount": "20000",
      "days": 210, "closed_lost_reason": "Budget moved to next year",
      "note": "Good demo. Omar wants fewer repeat questions about courses and fees at intake. "
              "Would prefer to start small, with one course."}),
]


def add_samples(hubspot: HubSpotClient, pipeline_id: str, now: datetime) -> list[str]:
    """Create two accounts that went quiet. Safe to repeat. Returns the companies' names."""
    for lead, deal in SAMPLES:
        found = hubspot.get("deals", lead.lead_id, ["source_lead_id"],
                            id_property="source_lead_id")
        # The company comes first, so HubSpot can match the contact to it by domain. On a repeat
        # the deal leads to it, because search can lag.
        linked = hubspot.linked_ids("deals", found["id"], "companies") if found else []
        company = ({"id": linked[0]} if linked
                   else hubspot.find("companies", "domain", lead.company_domain)
                   or hubspot.create("companies", {"domain": lead.company_domain,
                                                   "name": lead.company}))
        contact, _ = hubspot.upsert("contacts", "email", lead.email,
                                    {"firstname": lead.first_name, "company": lead.company})
        hubspot.associate("contacts", contact["id"], "companies", company["id"])
        if not hubspot.linked_ids("contacts", contact["id"], "notes"):
            quiet_since = now - timedelta(days=deal["days"])
            note = hubspot.create("notes", {
                "hs_timestamp": quiet_since.isoformat(timespec="milliseconds"),
                "hs_note_body": deal["note"]})
            hubspot.associate("notes", note["id"], "contacts", contact["id"])
        if not found:
            found = hubspot.create("deals", {
                "dealname": deal["dealname"],
                "pipeline": pipeline_id,
                "dealstage": hubspot.closed_stage(pipeline_id, won=deal["won"]),
                "amount": deal["amount"],
                "closedate": (now - timedelta(days=deal["days"])).isoformat(
                    timespec="milliseconds"),
                "closed_lost_reason": deal.get("closed_lost_reason", ""),
                "source_lead_id": lead.lead_id,
            })
        hubspot.associate("deals", found["id"], "companies", company["id"])
        hubspot.associate("deals", found["id"], "contacts", contact["id"])
    return [lead.company for lead, _ in SAMPLES]
