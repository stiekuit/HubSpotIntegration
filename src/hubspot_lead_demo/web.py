"""The web pages. Each person signs in, and the role decides what they may change."""

import base64
import hashlib
import hmac
import logging
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated
from urllib.parse import parse_qs, urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from . import pages, settings_page
from .alerts import KINDS, Alerts, Choices, addresses
from .config import Settings
from .evaluate import claude_run, load, score_leads
from .guest import Guest
from .handover import ApprovalError, approve
from .hubspot import HubSpotClient, HubSpotError
from .models import Lead, Qualification, SyncResult
from .outbox import SIMULATED, TEST_ADDRESS, Outbox
from .people import (
    GUEST,
    MAX_PASSWORD,
    MIN_PASSWORD,
    OWNER,
    ROLES,
    People,
    Person,
    hash_password,
    tidy,
)
from .pipeline import LeadPipeline
from .reactivation import Reactivator
from .store import Store

log = logging.getLogger(__name__)
PER_CLICK = 3
MONITOR_DAYS = 30
MAX_FORM = 50_000
COOKIE = "demo_session"
SESSION_HOURS = 12
WRONG_PASSWORD_WAIT = 0.5  # seconds; slows down guessing
# The browser runs our own script and no other, even if text from HubSpot held one.
SCRIPT_HASH = base64.b64encode(hashlib.sha256(pages.SCRIPT.encode()).digest()).decode()
HEADERS = {
    "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
                               f"script-src 'sha256-{SCRIPT_HASH}'; "
                               "form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
}


def create_router(
    settings: Settings, store: Store, hubspot: HubSpotClient,
    pipeline: LeadPipeline, reactivator: Callable[[], Reactivator], *,
    alerts: Alerts | None = None, outbox: Outbox | None = None,
    reset: Callable[[], None] | None = None, guest: Guest | None = None,
) -> APIRouter:
    """reset is only given when HubSpot is simulated. It puts the made-up accounts back."""
    router = APIRouter()
    simulated = reset is not None
    searching = threading.Lock()

    people = People(store, settings.admin_password,
                    settings.guest_password if guest else "")
    alerts = alerts or Alerts(settings, store)
    # A simulated HubSpot can never lead to a real email, whatever the settings say.
    outbox = Outbox(settings, simulated=True) if simulated else outbox or Outbox(settings)
    session_key = store.session_key().encode()

    def sign(purpose: str, *text: str) -> str:
        return hmac.new(session_key, "|".join((purpose, *text)).encode(),
                        hashlib.sha256).hexdigest()

    def user(request: Request) -> Person:
        person_id, _, rest = request.cookies.get(COOKIE, "").partition(".")
        until, _, signature = rest.partition(".")
        if until.isdecimal() and int(until) > time.time():
            person = people.find(person_id)
            # The version changes with the password, which ends every older session.
            if person and hmac.compare_digest(
                    signature.encode(), sign("session", person_id, until, person.version).encode()):
                return person
        raise HTTPException(303, "sign in first", {"Location": "/sign-in"})

    User = Annotated[Person, Depends(user)]

    def reviewer(who: User) -> Person:
        if not who.may("reviewer"):
            raise HTTPException(403, "your role can look, but not change anything")
        return who

    def admin(who: User) -> Person:
        if not who.may("admin"):
            raise HTTPException(403, "only an admin can do this")
        return who

    Reviewer = Annotated[Person, Depends(reviewer)]
    Admin = Annotated[Person, Depends(admin)]

    def form_token(who: Person) -> str:
        """Browsers attach the cookie by themselves, so forms also need a value that only our own
        pages contain. Without it, another site could press the buttons."""
        return sign("form", who.id, who.version)

    async def fields_of(request: Request) -> dict[str, str]:
        body = await request.body()
        if len(body) > MAX_FORM:
            raise HTTPException(413, "form is too large")
        try:
            return {k: v[0] for k, v in parse_qs(body.decode(), keep_blank_values=True).items()}
        except ValueError as error:
            raise HTTPException(400, "form can't be read") from error

    Fields = Annotated[dict[str, str], Depends(fields_of)]

    def form(who: User, fields: Fields) -> dict[str, str]:
        if not hmac.compare_digest(fields.get("token", "").encode(), form_token(who).encode()):
            raise HTTPException(403, "open the page again and retry")
        return fields

    Form = Annotated[dict[str, str], Depends(form)]

    def back(to: str = "/drafts", **notice: str) -> RedirectResponse:
        return RedirectResponse(f"{to}?" + urlencode(notice), 303, HEADERS)

    def show(who: Person, path: str, title: str, intro: str, body: str) -> HTMLResponse:
        return HTMLResponse(pages.page(settings.site_title, path, title, intro, body,
                                       who=who, simulated=simulated), headers=HEADERS)

    @router.get("/sign-in")
    def sign_in(done: str = "") -> HTMLResponse:
        message = "Your password is changed. Sign in with the new one." if done else ""
        return HTMLResponse(pages.sign_in(settings.site_title, done=message), headers=HEADERS)

    @router.post("/sign-in")
    def open_session(request: Request, fields: Fields) -> Response:
        who = people.sign_in(fields.get("name", ""), fields.get("password", ""))
        if not who:
            # For the owner of the log only. The page never says which of the two was wrong.
            known = people.knows(fields.get("name", ""))
            log.warning("sign-in refused: %s", "wrong password" if known else "no such person here")
            time.sleep(WRONG_PASSWORD_WAIT)
            return HTMLResponse(pages.sign_in(settings.site_title,
                                              "That name or password is not right. Sign-ins "
                                              "work only on the site where the person was "
                                              "added."), 401, HEADERS)
        until = str(int(time.time()) + SESSION_HOURS * 3600)
        value = f"{who.id}.{until}.{sign('session', who.id, until, who.version)}"
        answer = RedirectResponse("/", 303, HEADERS)
        secure = "https" in (request.url.scheme, request.headers.get("x-forwarded-proto"))
        answer.set_cookie(COOKIE, value, httponly=True,
                          max_age=SESSION_HOURS * 3600, samesite="lax", secure=secure)
        return answer

    @router.post("/sign-out")
    def close_session() -> RedirectResponse:
        answer = RedirectResponse("/sign-in", 303, HEADERS)
        answer.delete_cookie(COOKIE)
        return answer

    @router.get("/")
    def start(who: User) -> HTMLResponse:
        return show(who, "/", "AI reads the CRM. Code sets the rules. A person presses send.",
                    "Two working flows on HubSpot. Each one shows its reasons, and no customer "
                    "gets an email before a person approves it.", pages.start(outbox))

    def score_page(who: Person, fields: dict[str, str], result: SyncResult | None = None,
                   problem: str = "", marks: Qualification | None = None) -> HTMLResponse:
        if who.guest and guest:
            return show(who, "/score", "Score an enquiry",
                        "Pick an example or write your own with made-up details. Claude reads the "
                        "message, the job title and the company part of the email address.",
                        pages.guest_score(fields, form_token(who), marks, problem,
                                          guest.per_minute))
        return show(who, "/score", "Score an enquiry",
                    "Pick an example or write your own. Claude does not get the email address, "
                    "only the company part of it.",
                    pages.score(fields, form_token(who), result, problem,
                                can_act=who.may("reviewer")))

    @router.get("/score")
    def score_form(who: User, example: int = 0) -> HTMLResponse:
        chosen = pages.EXAMPLES[example if 0 <= example < len(pages.EXAMPLES) else 0]
        return score_page(who, dict(zip(pages.FIELDS, chosen[1:], strict=True)))

    @router.post("/score")
    def score(who: User, fields: Form) -> HTMLResponse:
        if not (who.may("reviewer") or (who.guest and guest and guest.per_minute)):
            raise HTTPException(403, "your role can look, but not change anything")
        try:
            lead = Lead(email=fields.get("email", ""), first_name=fields.get("first_name", ""),
                        job_title=fields.get("job_title", ""),
                        message=fields.get("message", "").replace("\r\n", "\n"))
        except ValidationError:
            return score_page(who, fields, problem="Check the email address, and write a message.")
        if who.guest and guest:
            if not guest.may_score():
                return score_page(who, fields, problem=NOTICES["busy"])
            return score_page(who, fields, marks=guest.qualifier.qualify(lead))
        try:
            result = pipeline.process(lead)
        except HubSpotError as error:
            log.error("lead %s failed: %s", lead.lead_id, error)
            if error.status != 400:
                alerts.hubspot_failed(error.status)
            return score_page(who, fields, problem=NOTICES["refused" if error.status == 400
                                                      else "hubspot"])
        if result.reply_drafted and not result.already_processed:
            alerts.draft_ready()
        return score_page(who, fields, result)

    @router.get("/results")
    def results(who: User) -> HTMLResponse:
        return show(who, "/results", "Claude compared with simple rules",
                    "The same enquiries go through both. The right answers were written down "
                    "first.",
                    pages.results(load("leads"), score_leads(None, settings.model).answers,
                                  claude_run()))

    @router.get("/drafts")
    def drafts(who: User, done: str = "", problem: str = "") -> HTMLResponse:
        days = alerts.choices().draft_days
        if who.guest:
            return show(who, "/drafts", "Review the drafts",
                        "Examples of a reply to a new enquiry, and of messages to accounts that "
                        "went quiet. A reviewer can edit, approve, reject or delete a draft.",
                        pages.guest_drafts(Guest.drafts(), outbox))
        store.clear_old(days)  # also here, for a service without the daily job
        body = pages.drafts(store.drafts(waiting=True), store.drafts(waiting=False, limit=10),
                            form_token(who), NOTICES.get(done, ""), NOTICES.get(problem, ""),
                            can_act=who.may("reviewer"), draft_days=days, outbox=outbox,
                            can_reset=simulated and who.may("admin"),
                            left_alone=store.last_search() if done in SEARCHED else None)
        return show(who, "/drafts", "Review the drafts",
                    "Replies to new enquiries, and messages to accounts that went quiet. "
                    + pages.on_approval(outbox), body)

    @router.post("/find")
    def find(_: Reviewer, fields: Form) -> RedirectResponse:
        try:
            # A second press waits, then skips the accounts that the first one drafted for.
            with searching:
                report = reactivator().run(limit=PER_CLICK, queue=True)
                store.save_search([s.model_dump() for s in report.skipped])
        except HubSpotError as error:
            log.error("search for quiet accounts failed: %s", error)
            alerts.hubspot_failed(error.status)
            return back(problem="hubspot")
        if any(s.queued for s in report.suggestions):
            alerts.draft_ready()
            return back(done="more" if report.not_shown else "found")
        if any(d["kind"] == "reconnect" for d in store.drafts(waiting=True)):
            return back(done="waiting")
        return back(done="explained" if report.skipped else "none")

    if reset:
        @router.post("/reset")
        def start_again(_: Admin, fields: Form) -> RedirectResponse:
            reset()
            return back(done="reset")

    @router.post("/drafts/{draft_id}")
    async def decide(draft_id: str, who: Reviewer, fields: Form) -> RedirectResponse:
        action = fields.get("action")
        if action in ("reject", "delete"):
            draft = await run_in_threadpool(store.draft, draft_id)
            reply = "-reply" if draft and draft["kind"] == "reply" else ""
            if action == "reject":
                reason = fields.get("reason", "")
                done = await run_in_threadpool(
                    store.reject, draft_id, who.name, reason if reason in pages.REASONS else "")
                code = "rejected"
            else:
                done, code = await run_in_threadpool(store.delete, draft_id), "deleted"
            return back(done=code + reply) if done else back(problem="handled")
        subject = " ".join(fields.get("subject", "").split())[:200]
        # Browsers send line ends as CRLF.
        message = fields.get("message", "").replace("\r\n", "\n")[:5000]
        if action == "save":
            if not subject or not message.strip():
                return back(problem="empty")
            done = await run_in_threadpool(store.edit, draft_id, subject, message)
            return back(done="saved") if done else back(problem="handled")
        if action != "approve":
            raise HTTPException(400, "unknown action")
        try:
            await run_in_threadpool(lambda: approve(hubspot, store, draft_id, who=who.name,
                                                    subject=subject, message=message,
                                                    # Each copy of the hosted demo has its own
                                                    # simulated HubSpot, which a restart empties.
                                                    recheck=not simulated, outbox=outbox))
        except ApprovalError as error:
            if error.code in ("hubspot", "unrecorded"):
                await run_in_threadpool(alerts.hubspot_failed, 0)
            return back(problem=error.code)
        draft = await run_in_threadpool(store.draft, draft_id) or {}
        return back(done={"": "approved", SIMULATED: "simulated", TEST_ADDRESS: "test-address"}
                    .get(draft.get("mail_id", ""), "sent"))

    @router.get("/monitoring")
    def monitoring(who: User) -> HTMLResponse:
        now = datetime.now(UTC)
        since = now - timedelta(days=MONITOR_DAYS)
        today = now.replace(hour=0, minute=0, second=0, microsecond=0)
        body = pages.monitoring(store.run_summary(since), store.decisions(since),
                                store.failures(since), store.latest_runs(),
                                store.spent_since(today),
                                settings.daily_budget_usd, MONITOR_DAYS,
                                store.reject_reasons(since),
                                store.daily(since), now.date())
        return show(who, "/monitoring", "Every run, and what it cost",
                    "See what ran, who did the work, and how the demo recovered when something "
                    "failed.", body)

    # Settings, for admins

    def good_password(fields: dict[str, str]) -> bool:
        return MIN_PASSWORD <= len(fields.get("password", "")) <= MAX_PASSWORD

    @router.get("/settings")
    def settings_form(request: Request, who: Admin, done: str = "",
                      problem: str = "") -> HTMLResponse:
        body = settings_page.settings(
            store.users(), alerts.choices(), store.latest_alerts(), form_token(who),
            NOTICES.get(done, ""), NOTICES.get(problem, ""), mail_ready=alerts.ready,
            address=request.headers.get("host", "this address"))
        return show(who, "/settings", "People, alerts and old drafts",
                    "Only admins see this page.", body)

    @router.post("/settings/people")
    def add_person(_: Admin, fields: Form) -> RedirectResponse:
        name, role = tidy(fields.get("name", "")), fields.get("role", "")
        if not name or role not in ROLES:
            return back("/settings", problem="person")
        if not good_password(fields):
            return back("/settings", problem="password")
        if name.casefold() in (OWNER, GUEST) or not store.add_user(name, role,
                                                          hash_password(fields["password"])):
            return back("/settings", problem="taken")
        return back("/settings", done="added")

    @router.post("/settings/people/{user_id}")
    def change_person(_: Admin, user_id: str, fields: Form) -> RedirectResponse:
        action, role = fields.get("action"), fields.get("role", "")
        if action == "role" and role in ROLES:
            done, code = store.set_role(user_id, role), "role"
        elif action == "password":
            if not good_password(fields):
                return back("/settings", problem="password")
            done = store.set_password(user_id, hash_password(fields["password"]))
            code = "reset-password"
        elif action == "remove":
            done, code = store.remove_user(user_id), "removed"
        else:
            raise HTTPException(400, "unknown action")
        return back("/settings", done=code) if done else back("/settings", problem="gone")

    def save_choices(**changes: object) -> bool:
        try:
            alerts.save(Choices.model_validate(alerts.choices().model_dump() | changes))
        except ValidationError:
            return False
        return True

    @router.post("/settings/drafts")
    def save_draft_days(_: Admin, fields: Form) -> RedirectResponse:
        good = save_choices(draft_days=fields.get("draft_days", ""))
        return back("/settings", done="choices") if good else back("/settings", problem="days")

    @router.post("/settings/alerts")
    def save_alerts(_: Admin, fields: Form) -> RedirectResponse:
        good = save_choices(recipients=addresses(fields.get("recipients", "")),
                            kinds=[kind for kind in KINDS if fields.get(kind)],
                            **{name: fields.get(name, "") for name in
                               ("budget_percent", "waiting_days", "gap_hours")})
        return back("/settings", done="choices") if good else back("/settings", problem="alerts")

    @router.post("/settings/test")
    def send_test(_: Admin, fields: Form) -> RedirectResponse:
        if not alerts.ready or not alerts.choices().recipients:
            return back("/settings", problem="no-mail")
        if alerts.test():
            return back("/settings", problem="test-failed")
        return back("/settings", done="test")

    # Everyone can change their own password, so that only they know it

    @router.get("/account")
    def account(who: User, done: str = "", problem: str = "") -> HTMLResponse:
        return show(who, "/account", "Your sign-in", f"{who.name}, {who.role}. {ROLES[who.role]}.",
                    settings_page.account(who, form_token(who), NOTICES.get(done, ""),
                                          NOTICES.get(problem, "")))

    @router.post("/account")
    def change_password(who: User, fields: Form) -> RedirectResponse:
        if who.fixed:
            raise HTTPException(400, "this password is set on the server")
        if not people.sign_in(who.name, fields.get("current", "")):
            time.sleep(WRONG_PASSWORD_WAIT)
            return back("/account", problem="current")
        if not good_password(fields):
            return back("/account", problem="password")
        store.set_password(who.id, hash_password(fields["password"]))
        return RedirectResponse("/sign-in?done=1", 303, HEADERS)

    return router


SEARCHED = ("found", "more", "waiting", "explained", "none")
# The address carries only a code, so a link can't put its own words on the page.
NOTICES = {
    "found": "New drafts are ready below.",
    "more": "New drafts are ready below. More accounts are quiet, so search again for the next "
            "ones.",
    "waiting": "The search worked, and nothing new needs a draft. The drafts below are waiting "
               "for you.",
    "explained": "The search worked, and nothing new needs a draft. The list below says why each "
               "account was left alone.",
    "none": "The search worked, but no account has been quiet for 180 days or more.",
    "reset": "The demo is back at the start.",
    "approved": "Approved. The task is in HubSpot.",
    "sent": "Approved. The email is on its way, and HubSpot has a record of it.",
    "simulated": "Approved. Sending is simulated here, so no email left this demo. The record is "
                 "in the simulated HubSpot.",
    "test-address": "Approved, but no email was sent, because the address is made up for tests. "
                    "The record in HubSpot says so.",
    "mail": "Not sent. The draft below says why.",
    "unclear": "The mail service gave no clear answer, so the email may have gone. Try again "
               "within a day: that can't send it twice.",
    "too-late": "An earlier try may have sent this email. Look in the mail service before you "
                "write to this customer again.",
    "unrecorded": "The email is done, but HubSpot did not save the record. Trying again sends no "
                  "second email.",
    "saved": "Your changes are saved. The draft is still waiting, and nothing went to HubSpot.",
    "deleted": "Deleted. Find quiet accounts can draft for this account again.",
    "rejected": "Rejected. This account is left alone for 180 days.",
    "rejected-reply": "Rejected. Nobody has answered this enquiry yet.",
    "deleted-reply": "Deleted. The enquiry is still in HubSpot, and nobody has answered it yet.",
    "hubspot": "HubSpot did not answer properly. Nothing is lost, and it is safe to try again.",
    "refused": "HubSpot refused these details, so trying them again will not help. Check that the "
               "email address is real, or ends in .example.com for a test.",
    "handled": "Someone already handled this draft, or is doing it now.",
    "changed": "Not approved, because something changed in HubSpot. The draft below says what.",
    "busy": "Guests share a small number of scores per minute, and they are used up. Wait a minute "
            "and try again.",
    "empty": "The subject and message can't be empty.",
    "added": "Added. Give them their name and password yourself. They can change the password "
             "after signing in.",
    "role": "The role is changed, and it counts from now on.",
    "reset-password": "The password is changed, and older sign-ins of this person have ended.",
    "removed": "Removed. This person can't sign in any more.",
    "choices": "Your settings are saved.",
    "test": "The test message is on its way.",
    "test-failed": "The test message was not sent. The list of sent alerts says why.",
    "person": "Give a name, and choose a role.",
    "password": f"Use a password of {MIN_PASSWORD} to {MAX_PASSWORD} characters.",
    "taken": "Someone already has that name.",
    "gone": "This person was already removed.",
    "days": "Choose between 30 and 365 days.",
    "alerts": "Not saved. Check the email addresses, at most five, and the numbers.",
    "no-mail": "No message was sent, because the mail service or the recipients are missing.",
    "current": "Your current password is not right.",
}
