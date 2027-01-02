"""From an approved draft to an email and a HubSpot task, once.

The email goes first, and the finished task is its record. Where sending is off, the task asks the
owner to send the email instead.

A draft is a "reply" to a new enquiry, or a message to "reconnect" with a quiet account.
"""

import html
import logging
from datetime import UTC, datetime, timedelta

from .hubspot import HubSpotClient, HubSpotError
from .outbox import NOT_REAL, REPEAT_IS_SAFE, SIMULATED, MailError, Outbox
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


def task_about(hubspot: HubSpotClient, draft: Row, reference: str) -> str | None:
    """The id of the contact's task that holds this enquiry id or draft id in its text. One person
    can send several enquiries, so the contact alone says too little."""
    for task_id in hubspot.linked_ids("contacts", draft["contact_id"], "tasks"):
        task = hubspot.get("tasks", task_id, ["hs_task_body"])
        if task and reference in (task["properties"].get("hs_task_body") or ""):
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
        "hs_task_status": "COMPLETED" if draft.get("sent_at") else "NOT_STARTED",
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
    if draft.get("sent_at"):
        how = ("Simulated, so no email left this demo" if draft["mail_id"] == SIMULATED else
               "Not sent, because this is a made-up test address" if draft["mail_id"] in NOT_REAL
               else f"Sent by email on {draft['sent_at'][:16].replace('T', ' ')} UTC")
        status = f"{how}. Draft by {writer}, approved by {e(approved_by)}."
    else:
        status = f"Draft by {writer}" + (
            f", approved by {e(approved_by)}. Send it yourself." if approved_by
            else ". Check it, edit it, then send it yourself.")
    study = (f"<p><b>Related case study:</b> {e(', '.join(draft['sources']))}</p>"
             if draft["sources"] else "")
    if draft["kind"] == "reply":
        why = (f"<p><b>Enquiry:</b> {e(draft['enquiry'])}</p><p>{e(draft['reason'])}</p>"
               f"<p>Enquiry id: {draft['lead_id']}</p>")
    else:
        why = f"<p><b>Quiet for {draft['quiet_days']} days.</b> {e(draft['reason'])}</p>"
    if draft.get("id"):
        why += f"<p>Draft id: {draft['id']}</p>"
    return (
        f"<p><b>{status}</b></p>{why}{study}"
        f"<p><b>To:</b> {e(draft['contact_email'])}<br><b>Subject:</b> {e(draft['subject'])}</p>"
        f"<p>{e(draft['message'])}</p>"
    )


def out_of_date(hubspot: HubSpotClient, draft: Row, *, mailing: bool = False) -> str:
    """Why a draft should no longer go out. A draft can wait for weeks, and the account was looked
    at only once. Empty when nothing has changed. mailing: the app itself sends the email."""
    reply = draft["kind"] == "reply"
    contact = hubspot.get("contacts", draft["contact_id"], [
        "email", "hs_email_optout", "hs_email_hard_bounce_reason_enum", "notes_last_contacted"])
    if not contact or contact["properties"].get("email") != draft["contact_email"]:
        return "This contact was removed from HubSpot, or has another email address now."
    if contact["properties"].get("hs_email_hard_bounce_reason_enum"):
        return "Email to this address bounced."
    # A person may decide to answer someone's own question after all. The app may not.
    if (mailing or not reply) and contact["properties"].get("hs_email_optout") == "true":
        return "This contact has unsubscribed."
    since = datetime.fromisoformat(draft["created_at"])
    if reply:
        last = parse_date(contact["properties"].get("notes_last_contacted"))
        if last and last > since:
            return "Someone has already contacted this person since the enquiry came in."
        deal = hubspot.get("deals", draft["deal_id"], ["hs_is_closed"])
        if not deal or deal["properties"].get("hs_is_closed") == "true":
            return "The deal for this enquiry has been closed or removed."
        return ""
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
    """Why an approval did not go through: handled, empty, changed, hubspot, mail, unclear (the
    email may have gone), too-late (and a repeat is no longer safe) or unrecorded (it has gone,
    but HubSpot does not know yet)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def approve(
    hubspot: HubSpotClient, store: Store, draft_id: str, *, subject: str, message: str, who: str,
    recheck: bool = True, outbox: Outbox | None = None,
) -> str:
    """Send a draft and save its task, once, even when the button is pressed twice. Without an
    outbox that is on, the task asks a person to send it."""
    if not store.draft(draft_id):
        raise ApprovalError("handled")
    if not subject.strip() or not message.strip():
        raise ApprovalError("empty")
    if not store.claim(draft_id, subject, message, who, datetime.now(UTC) - STALE_CLAIM):
        raise ApprovalError("handled")
    draft = store.draft(draft_id)
    if not draft:
        raise ApprovalError("handled")
    mailing = bool(outbox and outbox.on) or bool(draft["send_started"])
    try:
        if draft["sent_at"]:  # an earlier try sent it, and only the record is missing
            task_id = task_about(hubspot, draft, draft_id)
        else:
            # An earlier try may have made the task and then lost the answer.
            made = datetime.fromisoformat(draft["created_at"])
            task_id = (task_about(hubspot, draft, draft["lead_id"]) if draft["kind"] == "reply"
                       else recent_task(hubspot, draft["company_id"], made))
            if mailing and task_id:
                store.release(draft_id, "HubSpot already has a task for this, so someone may be "
                                        "on it. Delete or reject this draft.")
                raise ApprovalError("changed")
            if not task_id:
                if why := out_of_date(hubspot, draft, mailing=mailing) if recheck else "":
                    store.release(draft_id, f"{why} Delete or reject this draft.")
                    raise ApprovalError("changed")
                if mailing:
                    draft = send(store, outbox, draft)
        if not task_id:
            shown = {**draft, "message": outbox.text(draft)} if outbox and mailing else draft
            task_id = create_task(hubspot, shown, draft["decided_by"])
    except HubSpotError as error:
        log.error("approval of draft %s failed: %s", draft_id, error)
        if draft["sent_at"]:
            store.release(draft_id, "This draft is approved and its email is done. Only the record "
                                    "in HubSpot is missing. Trying again sends no second email.")
            raise ApprovalError("unrecorded") from error
        store.release(draft_id, "HubSpot did not answer properly. It is safe to approve again.")
        raise ApprovalError("hubspot") from error
    store.approved(draft_id, task_id)
    return task_id


def send(store: Store, outbox: Outbox | None, draft: Row) -> Row:
    """Email a claimed draft. Returns it with the time and id of the email."""
    draft_id, before = draft["id"], draft["send_started"]
    if not outbox or not outbox.on:
        store.release(draft_id, "Sending is switched off now, and an earlier try may have sent "
                                "this email.")
        raise ApprovalError("unclear")
    if before and datetime.now(UTC) - datetime.fromisoformat(before) > REPEAT_IS_SAFE:
        store.release(draft_id, "An earlier try may have sent this email, and it is too long ago "
                                "to repeat it safely. Look in the mail service, then reject this "
                                "draft.")
        raise ApprovalError("too-late")
    if not store.start_sending(draft):
        raise ApprovalError("handled")
    try:
        mail_id = outbox.send(draft)
    except MailError as error:
        log.error("email for draft %s failed: %s", draft_id, error)
        if error.sent_maybe or before:
            store.release(draft_id, f"{error} The email may have gone. Try again within a day: "
                                    "that can't send it twice.")
            raise ApprovalError("unclear") from error
        store.not_sent(draft_id)
        store.release(draft_id, f"{error} Nothing was sent.")
        raise ApprovalError("mail") from error
    store.sent(draft_id, mail_id)
    return {**draft, **(store.draft(draft_id) or {})}


def parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
