"""The web pages, behind a password."""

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

from . import pages
from .config import Settings
from .evaluate import claude_run, load, score_leads
from .handover import ApprovalError, approve
from .hubspot import HubSpotClient, HubSpotError
from .models import Lead, SyncResult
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
    reset: Callable[[], None] | None = None,
) -> APIRouter:
    """reset is only given when HubSpot is simulated. It puts the made-up accounts back."""
    router = APIRouter()
    simulated = reset is not None
    searching = threading.Lock()

    def sign(purpose: str, text: str = "") -> str:
        """Made from the password, so changing the password ends every session."""
        return hmac.new(settings.admin_password.encode(), f"{purpose}|{text}".encode(),
                        hashlib.sha256).hexdigest()

    # Browsers attach the cookie by themselves, so forms also need a value that only our own
    # pages contain. Without it, another site could press the buttons.
    form_token = sign("form")

    def user(request: Request) -> str:
        name, _, rest = request.cookies.get(COOKIE, "").partition(".")
        until, _, signature = rest.partition(".")
        if (settings.admin_password and until.isdecimal()
                and hmac.compare_digest(signature.encode(),
                                        sign("session", f"{name}.{until}").encode())
                and int(until) > time.time()):
            return base64.urlsafe_b64decode(name).decode()
        raise HTTPException(303, "sign in first", {"Location": "/sign-in"})

    User = Annotated[str, Depends(user)]

    async def fields_of(request: Request) -> dict[str, str]:
        body = await request.body()
        if len(body) > MAX_FORM:
            raise HTTPException(413, "form is too large")
        try:
            return {k: v[0] for k, v in parse_qs(body.decode(), keep_blank_values=True).items()}
        except ValueError as error:
            raise HTTPException(400, "form can't be read") from error

    Fields = Annotated[dict[str, str], Depends(fields_of)]

    def form(fields: Fields) -> dict[str, str]:
        if not hmac.compare_digest(fields.get("token", "").encode(), form_token.encode()):
            raise HTTPException(403, "open the page again and retry")
        return fields

    Form = Annotated[dict[str, str], Depends(form)]

    def back(**notice: str) -> RedirectResponse:
        return RedirectResponse("/drafts?" + urlencode(notice), 303, HEADERS)

    def show(path: str, title: str, intro: str, body: str) -> HTMLResponse:
        return HTMLResponse(pages.page(settings.site_title, path, title, intro, body,
                                       simulated=simulated), headers=HEADERS)

    @router.get("/sign-in")
    def sign_in() -> HTMLResponse:
        return HTMLResponse(pages.sign_in(settings.site_title), headers=HEADERS)

    @router.post("/sign-in")
    def open_session(request: Request, fields: Fields) -> Response:
        expected = settings.admin_password
        given = fields.get("password", "")
        if not expected or not hmac.compare_digest(given.encode(), expected.encode()):
            time.sleep(WRONG_PASSWORD_WAIT)
            return HTMLResponse(pages.sign_in(settings.site_title, "That password is not right."),
                                401, HEADERS)
        name = " ".join(fields.get("name", "").split())[:60] or "admin"
        until = int(time.time()) + SESSION_HOURS * 3600
        value = f"{base64.urlsafe_b64encode(name.encode()).decode()}.{until}"
        answer = RedirectResponse("/", 303, HEADERS)
        secure = "https" in (request.url.scheme, request.headers.get("x-forwarded-proto"))
        answer.set_cookie(COOKIE, f"{value}.{sign('session', value)}", httponly=True,
                          max_age=SESSION_HOURS * 3600, samesite="lax", secure=secure)
        return answer

    @router.post("/sign-out")
    def close_session() -> RedirectResponse:
        answer = RedirectResponse("/sign-in", 303, HEADERS)
        answer.delete_cookie(COOKIE)
        return answer

    @router.get("/")
    def start(_: User) -> HTMLResponse:
        return show("/", "AI reads the CRM. Code sets the rules. A person presses send.",
                    "Two working flows on HubSpot. Each one shows its reasons, and neither emails "
                    "a customer by itself.", pages.start())

    def score_page(fields: dict[str, str], result: SyncResult | None = None,
                   problem: str = "") -> HTMLResponse:
        return show("/score", "Score an enquiry",
                    "Pick an example or write your own. Claude does not get the email address, "
                    "only the company part of it.",
                    pages.score(fields, form_token, result, problem))

    @router.get("/score")
    def score_form(_: User, example: int = 0) -> HTMLResponse:
        chosen = pages.EXAMPLES[example if 0 <= example < len(pages.EXAMPLES) else 0]
        return score_page(dict(zip(pages.FIELDS, chosen[1:], strict=True)))

    @router.post("/score")
    def score(_: User, fields: Form) -> HTMLResponse:
        try:
            lead = Lead(email=fields.get("email", ""), first_name=fields.get("first_name", ""),
                        job_title=fields.get("job_title", ""),
                        message=fields.get("message", "").replace("\r\n", "\n"))
        except ValidationError:
            return score_page(fields, problem="Check the email address, and write a message.")
        try:
            return score_page(fields, pipeline.process(lead))
        except HubSpotError as error:
            log.error("lead %s failed: %s", lead.lead_id, error)
            return score_page(fields, problem=NOTICES["refused" if error.status == 400
                                                      else "hubspot"])

    @router.get("/results")
    def results(_: User) -> HTMLResponse:
        return show("/results", "Claude compared with simple rules",
                    "The same enquiries go through both. The right answers were written down "
                    "first.",
                    pages.results(load("leads"), score_leads(None, settings.model).answers,
                                  claude_run()))

    @router.get("/drafts")
    def drafts(_: User, done: str = "", problem: str = "") -> HTMLResponse:
        body = pages.drafts(store.drafts(waiting=True), store.drafts(waiting=False, limit=10),
                            form_token, NOTICES.get(done, ""), NOTICES.get(problem, ""),
                            can_reset=simulated,
                            left_alone=store.last_search() if done in SEARCHED else None)
        return show("/drafts", "Review the drafts",
                    "Replies to new enquiries, and messages to accounts that went quiet. Approving "
                    "saves a task in HubSpot. It never sends the email.", body)

    @router.post("/find")
    def find(_: User, fields: Form) -> RedirectResponse:
        try:
            # A second press waits, then skips the accounts that the first one drafted for.
            with searching:
                report = reactivator().run(limit=PER_CLICK, queue=True)
                store.save_search([s.model_dump() for s in report.skipped])
        except HubSpotError as error:
            log.error("search for quiet accounts failed: %s", error)
            return back(problem="hubspot")
        if any(s.queued for s in report.suggestions):
            return back(done="more" if report.not_shown else "found")
        if any(d["kind"] == "reconnect" for d in store.drafts(waiting=True)):
            return back(done="waiting")
        return back(done="explained" if report.skipped else "none")

    if reset:
        @router.post("/reset")
        def start_again(_: User, fields: Form) -> RedirectResponse:
            reset()
            return back(done="reset")

    @router.post("/drafts/{draft_id}")
    async def decide(draft_id: str, who: User, fields: Form) -> RedirectResponse:
        action = fields.get("action")
        if action in ("reject", "delete"):
            draft = await run_in_threadpool(store.draft, draft_id)
            reply = "-reply" if draft and draft["kind"] == "reply" else ""
            if action == "reject":
                reason = fields.get("reason", "")
                done = await run_in_threadpool(
                    store.reject, draft_id, who, reason if reason in pages.REASONS else "")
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
            await run_in_threadpool(lambda: approve(hubspot, store, draft_id, who=who,
                                                    subject=subject, message=message,
                                                    # Each copy of the hosted demo has its own
                                                    # simulated HubSpot, which a restart empties.
                                                    recheck=not simulated))
        except ApprovalError as error:
            return back(problem=error.code)
        return back(done="approved")

    @router.get("/monitoring")
    def monitoring(_: User) -> HTMLResponse:
        now = datetime.now(UTC)
        since = now - timedelta(days=MONITOR_DAYS)
        today = now.replace(hour=0, minute=0, second=0, microsecond=0)
        body = pages.monitoring(store.run_summary(since), store.decisions(since),
                                store.failures(since), store.latest_runs(),
                                store.spent_since(today),
                                settings.daily_budget_usd, MONITOR_DAYS,
                                store.reject_reasons(since),
                                store.daily(since), now.date())
        return show("/monitoring", "Every run, and what it cost",
                    "See what ran, who did the work, and how the demo recovered when something "
                    "failed.", body)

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
    "empty": "The subject and message can't be empty.",
}
