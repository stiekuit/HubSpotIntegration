"""From an approved draft to a HubSpot task, once.

A draft is a "reply" to a new enquiry, or a message to "reconnect" with a quiet account.
"""

import html
import logging
from datetime import UTC, datetime, timedelta

from .hubspot import HubSpotClient, HubSpotError
from .store import Row, Store

log = logging.getLogger(__name__)

TASK_PREFIX = "Reconnect with "
REPLY_PREFIX = "Reply to "
STALE_CLAIM = timedelta(minutes=5)


def recent_task(hubspot: HubSpotClient, company_id: str, since: datetime) -> str | None:
    """The id of a reconnect task made since then, whether or not it is finished."""
    for task_id in hubspot.linked_ids("companies", company_id, "tasks"):
        task = hubspot.get("tasks", task_id, ["hs_task_subject", "hs_createdate"])
        if task and (task["properties"].get("hs_task_subject") or "").startswith(TASK_PREFIX):
            created = parse_date(task["properties"].get("hs_createdate"))
            if not created or created >= since:
                return task_id
    return None


def reply_task(hubspot: HubSpotClient, draft: Row) -> str | None:
    """The id of the task already made for this enquiry. One person can send several enquiries,
    so the task is known by the enquiry's own id, which is in its text."""
    for task_id in hubspot.linked_ids("contacts", draft["contact_id"], "tasks"):
        task = hubspot.get("tasks", task_id, ["hs_task_body"])
        if task and draft["lead_id"] in (task["properties"].get("hs_task_body") or ""):
            return task_id
    return None


def create_task(hubspot: HubSpotClient, draft: Row, approved_by: str = "") -> str:
    """The links go in the same call, so a failure can't leave a task that repeats miss."""
    prefix = REPLY_PREFIX if draft["kind"] == "reply" else TASK_PREFIX
    properties = {
        "hs_timestamp": datetime.now(UTC).isoformat(timespec="milliseconds"),
        "hs_task_subject": f"{prefix}{draft['company_name']}",
        "hs_task_body": task_body(draft, approved_by),
        "hs_task_type": "EMAIL",
        "hs_task_status": "NOT_STARTED",
    }
    if draft["owner_id"]:
        properties["hubspot_owner_id"] = draft["owner_id"]
    links = [("companies", draft["company_id"]), ("contacts", draft["contact_id"]),
             ("deals", draft.get("deal_id", ""))]
    task = hubspot.create("tasks", properties, links=[link for link in links if link[1]])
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
    if draft["kind"] == "reply":
        why = (f"<p><b>Enquiry:</b> {e(draft['enquiry'])}</p><p>{e(draft['reason'])}</p>"
               f"<p>Enquiry id: {draft['lead_id']}</p>")
    else:
        why = f"<p><b>Quiet for {draft['quiet_days']} days.</b> {e(draft['reason'])}</p>"
    return (
        f"<p><b>{status}</b></p>{why}{study}"
        f"<p><b>To:</b> {e(draft['contact_email'])}<br><b>Subject:</b> {e(draft['subject'])}</p>"
        f"<p>{e(draft['message'])}</p>"
    )


def out_of_date(hubspot: HubSpotClient, draft: Row) -> str:
    """Why a draft should no longer go out. A draft can wait for weeks, and the account was looked
    at only once. Empty when nothing has changed."""
    reply = draft["kind"] == "reply"
    contact = hubspot.get("contacts", draft["contact_id"], [
        "email", "hs_email_optout", "hs_email_hard_bounce_reason_enum", "notes_last_contacted"])
    if not contact or contact["properties"].get("email") != draft["contact_email"]:
        return "This contact was removed from HubSpot, or has another email address now."
    if contact["properties"].get("hs_email_hard_bounce_reason_enum"):
        return "Email to this address bounced."
    since = datetime.fromisoformat(draft["created_at"])
    if reply:
        # Someone who unsubscribed from mailings may still get an answer to their own question.
        last = parse_date(contact["properties"].get("notes_last_contacted"))
        if last and last > since:
            return "Someone has already contacted this person since the enquiry came in."
        deal = hubspot.get("deals", draft["deal_id"], ["hs_is_closed"])
        if not deal or deal["properties"].get("hs_is_closed") == "true":
            return "The deal for this enquiry has been closed or removed."
        return ""
    if contact["properties"].get("hs_email_optout") == "true":
        return "This contact has unsubscribed."
    company = hubspot.get("companies", draft["company_id"], ["notes_last_contacted"])
    last = parse_date(company["properties"].get("notes_last_contacted")) if company else None
    if last and last > since:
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
    hubspot: HubSpotClient, store: Store, draft_id: str, *, subject: str, message: str, who: str,
    recheck: bool = True,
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
        task_id = (reply_task(hubspot, draft) if draft["kind"] == "reply"
                   else recent_task(hubspot, draft["company_id"], made))
        if not task_id:
            if why := out_of_date(hubspot, draft) if recheck else "":
                store.release(draft_id, f"{why} Delete or reject this draft.")
                raise ApprovalError("changed")
            task_id = create_task(hubspot, {**draft, "subject": subject, "message": message}, who)
    except HubSpotError as error:
        log.error("approval of draft %s failed: %s", draft_id, error)
        store.release(draft_id, "HubSpot did not accept the task. It is safe to approve again.")
        raise ApprovalError("hubspot") from error
    store.approved(draft_id, task_id)
    return task_id


def parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
