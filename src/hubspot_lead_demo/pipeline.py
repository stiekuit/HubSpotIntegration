"""Take one lead from enquiry to HubSpot records."""

import html
import logging
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from .hubspot import HubSpotClient
from .models import Lead, Qualification, SyncResult
from .qualifier import Qualifier
from .replies import Replier
from .store import Store

log = logging.getLogger(__name__)

# HubSpot can create a company from the contact's email domain by itself. In a live test that
# took about a second, and the link to the contact another second.
COMPANY_WAITS = (1.0, 1.0, 2.0, 2.0, 2.0)

_CONTACT = {"groupName": "contactinformation"}
PROPERTIES: list[tuple[str, dict[str, Any]]] = [
    ("contacts", {**_CONTACT, "name": "ai_lead_score", "label": "AI lead score",
                  "type": "number", "fieldType": "number"}),
    ("contacts", {**_CONTACT, "name": "ai_lead_tier", "label": "AI lead tier",
                  "type": "enumeration", "fieldType": "select",
                  "options": [{"label": t.title(), "value": t, "displayOrder": i, "hidden": False}
                              for i, t in enumerate(("hot", "warm", "cold"))]}),
    ("contacts", {**_CONTACT, "name": "ai_last_lead_id", "label": "AI last lead ID",
                  "type": "string", "fieldType": "text"}),
    ("deals", {"groupName": "dealinformation", "name": "source_lead_id",
               "label": "Source lead ID", "type": "string", "fieldType": "text",
               "hasUniqueValue": True}),
]


class LeadPipeline:
    def __init__(
        self, hubspot: HubSpotClient, qualifier: Qualifier, *, pipeline: str,
        deal_stage: str = "", sleep: Callable[[float], None] = time.sleep,
        store: Store | None = None, replier: Replier | None = None,
    ) -> None:
        self._hubspot = hubspot
        self._qualifier = qualifier
        self._pipeline = pipeline
        self._deal_stage = deal_stage
        self._sleep = sleep
        self._store = store
        self._replier = replier
        self._locks = [threading.Lock() for _ in range(64)]

    def setup(self) -> list[str]:
        """Create the custom properties. Returns the ones that were missing."""
        return [
            f"{kind}.{definition['name']}"
            for kind, definition in PROPERTIES
            if self._hubspot.ensure_property(kind, definition)
        ]

    def process(self, lead: Lead) -> SyncResult:
        """Score and save one lead. A second click waits, then finds the lead already done.

        The lock covers one running copy of the app, not several.
        """
        with self._locks[hash(lead.lead_id) % len(self._locks)]:
            return self._process(lead)

    def _process(self, lead: Lead) -> SyncResult:
        """Every step can be repeated. ai_last_lead_id is written last, as the done mark."""
        hs = self._hubspot
        known = hs.get("contacts", lead.email, ["ai_last_lead_id", "ai_lead_score",
                                                "hubspot_owner_id"], id_property="email")
        first = self._store.score(lead.lead_id) if known and self._store else None
        # HubSpot remembers only the contact's newest lead. Our own record knows the older ones.
        if known and first and first.contact_id == str(known["id"]):
            return first.model_copy(update={"already_processed": True})
        if known and known["properties"].get("ai_last_lead_id") == lead.lead_id:
            return SyncResult(lead_id=lead.lead_id, contact_id=known["id"],
                              contact_created=False, already_processed=True)

        # Someone who already has an open deal gets no second one.
        deal_id = self._open_deal(str(known["id"])) if known else None
        q = self._qualifier.qualify(lead)
        # A short "thank you" must not turn a hot contact cold while their deal is open.
        before = float(known["properties"].get("ai_lead_score") or 0) if known and deal_id else 0
        kept = int(before) if before > q.score else None
        details = {"firstname": lead.first_name, "lastname": lead.last_name,
                   "jobtitle": lead.job_title, "company": lead.company}
        contact, created = hs.upsert("contacts", "email", lead.email, {
            # An empty form field must not wipe what sales already recorded.
            **{name: value for name, value in details.items() if value},
            **({} if kept else {"ai_lead_score": str(q.score), "ai_lead_tier": q.tier}),
        })
        contact_id = contact["id"]
        company = self._company(lead, contact_id)
        company_id = str(company["id"]) if company else None
        owner_id = ((known or {}).get("properties", {}).get("hubspot_owner_id")
                    or (company or {}).get("properties", {}).get("hubspot_owner_id") or "")
        if company_id:
            hs.associate("contacts", contact_id, "companies", company_id)

        deal_created = False
        if not deal_id and q.tier != "cold":
            deal_id, deal_created = self._deal(lead, owner_id)
        if deal_id:
            hs.associate("deals", deal_id, "contacts", contact_id)
            if company_id:
                hs.associate("deals", deal_id, "companies", company_id)

        note = hs.create("notes", {
            "hs_timestamp": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "hs_note_body": note_body(lead, q),
        })
        hs.associate("notes", note["id"], "contacts", contact_id)
        if deal_id:
            hs.associate("notes", note["id"], "deals", deal_id)

        # An open deal means that sales is talking to this person, so even a cold message from them
        # needs an answer.
        drafted = bool(deal_id and self._replier and self._replier.queue(
            lead, q, contact_id=contact_id, company_id=company_id, deal_id=deal_id,
            owner_id=owner_id))
        hs.update("contacts", contact_id, {"ai_last_lead_id": lead.lead_id})
        log.info("lead %s: %s (%s)", lead.lead_id, q.tier, q.score)
        result = SyncResult(
            lead_id=lead.lead_id, contact_id=contact_id, contact_created=created,
            company_id=company_id, deal_id=deal_id, deal_created=deal_created, qualification=q,
            kept_score=kept, reply_drafted=drafted,
        )
        if self._store:
            self._store.save_score(result)
        return result

    def _company(self, lead: Lead, contact_id: str) -> dict[str, Any] | None:
        """Use the company that HubSpot has or is about to make. Create one only if none comes."""
        domain = lead.company_domain
        if not domain:
            return None
        found = self._existing_company(contact_id, domain)
        for seconds in COMPANY_WAITS:
            if found:
                break
            self._sleep(seconds)
            found = self._existing_company(contact_id, domain)
        if not found:
            found = self._hubspot.create(
                "companies", {"domain": domain, "name": lead.company or domain}
            )
        elif lead.company and not found["properties"].get("name"):
            # Companies that HubSpot makes can be nameless. A name already there is kept.
            self._hubspot.update("companies", found["id"], {"name": lead.company})
        return found

    def _existing_company(self, contact_id: str, domain: str) -> dict[str, Any] | None:
        """Look at the contact's own links first, because search can lag behind."""
        for company_id in self._hubspot.linked_ids("contacts", contact_id, "companies"):
            company = self._hubspot.get("companies", company_id,
                                        ["domain", "name", "hubspot_owner_id"])
            if company and company["properties"].get("domain") == domain:
                return company
        return self._hubspot.find("companies", "domain", domain, ["name", "hubspot_owner_id"])

    def _open_deal(self, contact_id: str) -> str | None:
        """The newest open deal of this person in our pipeline."""
        for deal_id in sorted(self._hubspot.linked_ids("contacts", contact_id, "deals"), key=int,
                              reverse=True):
            deal = self._hubspot.get("deals", deal_id, ["hs_is_closed", "pipeline"])
            if (deal and deal["properties"].get("hs_is_closed") != "true"
                    and deal["properties"].get("pipeline") == self._pipeline):
                return deal_id
        return None

    def _deal(self, lead: Lead, owner_id: str) -> tuple[str, bool]:
        """At most one deal per lead. An existing deal is left alone: sales may have moved it on."""
        def existing() -> str | None:
            deal = self._hubspot.get(
                "deals", lead.lead_id, ["source_lead_id"], id_property="source_lead_id"
            )
            return str(deal["id"]) if deal else None

        if found := existing():
            return found, False
        if not self._deal_stage:
            self._deal_stage = self._hubspot.first_stage(self._pipeline)
        deal = self._hubspot.create("deals", {
            "dealname": f"{lead.company or lead.email} - website enquiry",
            "pipeline": self._pipeline,
            "dealstage": self._deal_stage,
            "source_lead_id": lead.lead_id,
            **({"hubspot_owner_id": owner_id} if owner_id else {}),
        })
        return str(deal["id"]), True


def note_body(lead: Lead, q: Qualification) -> str:
    """HubSpot notes are HTML, so everything typed by a visitor or the model is escaped."""
    e = html.escape
    scorer = "Claude" if q.source == "claude" else "keyword rules"
    return (
        f"<p><b>Lead score: {q.score}/100 ({q.tier})</b>, by {scorer}</p>"
        f"<p>{e(q.summary)}</p><p><b>Suggested next step:</b> {e(q.next_step)}</p>"
        f"<p><b>Enquiry:</b> {e(lead.message)}</p>"
    )
