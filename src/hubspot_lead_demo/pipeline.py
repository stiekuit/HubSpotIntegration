"""Take one lead from enquiry to HubSpot records."""

import html
import logging
from datetime import UTC, datetime
from typing import Any

from .hubspot import HubSpotClient
from .models import Lead, Qualification, SyncResult
from .qualifier import Qualifier

log = logging.getLogger(__name__)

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
        self, hubspot: HubSpotClient, qualifier: Qualifier, *, pipeline: str, deal_stage: str
    ) -> None:
        self._hubspot = hubspot
        self._qualifier = qualifier
        self._pipeline = pipeline
        self._deal_stage = deal_stage

    def setup(self) -> list[str]:
        """Create the custom properties. Returns the ones that were missing."""
        return [
            f"{kind}.{definition['name']}"
            for kind, definition in PROPERTIES
            if self._hubspot.ensure_property(kind, definition)
        ]

    def process(self, lead: Lead) -> SyncResult:
        """Every step can be repeated. ai_last_lead_id is written last, as the done mark."""
        hs = self._hubspot
        known = hs.get("contacts", lead.email, ["ai_last_lead_id"], id_property="email")
        if known and known["properties"].get("ai_last_lead_id") == lead.lead_id:
            return SyncResult(lead_id=lead.lead_id, contact_id=known["id"],
                              contact_created=False, already_processed=True)

        q = self._qualifier.qualify(lead)
        details = {"firstname": lead.first_name, "lastname": lead.last_name,
                   "jobtitle": lead.job_title, "company": lead.company}
        contact, created = hs.upsert("contacts", "email", lead.email, {
            # An empty form field must not wipe what sales already recorded.
            **{name: value for name, value in details.items() if value},
            "ai_lead_score": str(q.score),
            "ai_lead_tier": q.tier,
        })
        contact_id = contact["id"]
        company_id = self._company(lead)
        if company_id:
            hs.associate("contacts", contact_id, "companies", company_id)

        deal_id, deal_created = None, False
        if q.tier != "cold":
            deal_id, deal_created = self._deal(lead)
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

        hs.update("contacts", contact_id, {"ai_last_lead_id": lead.lead_id})
        log.info("lead %s: %s (%s)", lead.lead_id, q.tier, q.score)
        return SyncResult(
            lead_id=lead.lead_id, contact_id=contact_id, contact_created=created,
            company_id=company_id, deal_id=deal_id, deal_created=deal_created, qualification=q,
        )

    def _company(self, lead: Lead) -> str | None:
        domain = lead.company_domain
        if not domain:
            return None
        found = self._hubspot.find("companies", "domain", domain)
        if not found:
            found = self._hubspot.create(
                "companies", {"domain": domain, "name": lead.company or domain}
            )
        return str(found["id"])

    def _deal(self, lead: Lead) -> tuple[str, bool]:
        """One deal per lead. An existing deal is left alone: sales may have moved it on."""
        def existing() -> str | None:
            deal = self._hubspot.get(
                "deals", lead.lead_id, ["source_lead_id"], id_property="source_lead_id"
            )
            return str(deal["id"]) if deal else None

        if found := existing():
            return found, False
        deal = self._hubspot.create("deals", {
            "dealname": f"{lead.company or lead.email} - website enquiry",
            "pipeline": self._pipeline,
            "dealstage": self._deal_stage,
            "source_lead_id": lead.lead_id,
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
