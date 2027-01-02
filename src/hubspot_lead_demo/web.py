"""The approval and monitoring pages, behind a password."""

import hashlib
import hmac
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated
from urllib.parse import parse_qs, urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from starlette.concurrency import run_in_threadpool

from . import pages
from .config import Settings
from .hubspot import HubSpotClient, HubSpotError
from .reactivation import ApprovalError, Reactivator, approve
from .store import Store

log = logging.getLogger(__name__)
PER_CLICK = 3
MONITOR_DAYS = 30
MAX_FORM = 50_000
HEADERS = {
    "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
                               "form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
}


def create_router(
    settings: Settings, store: Store, hubspot: HubSpotClient,
    reactivator: Callable[[], Reactivator], *, reset: Callable[[], None] | None = None,
) -> APIRouter:
    """reset is only given when HubSpot is simulated. It puts the made-up accounts back."""
    router = APIRouter()
    simulated = reset is not None
    basic = HTTPBasic(realm="Quiet accounts")
    # Browsers attach the password by themselves, so forms also need a value that only our own
    # pages contain. Without it, another site could press the buttons.
    form_token = hmac.new(settings.admin_password.encode(), b"form", hashlib.sha256).hexdigest()

    def user(given: Annotated[HTTPBasicCredentials, Depends(basic)]) -> str:
        expected = settings.admin_password
        if not expected or not hmac.compare_digest(given.password.encode(), expected.encode()):
            raise HTTPException(401, "wrong password", {"WWW-Authenticate": "Basic"})
        return given.username or "admin"

    User = Annotated[str, Depends(user)]

    async def form(request: Request) -> dict[str, str]:
        body = await request.body()
        if len(body) > MAX_FORM:
            raise HTTPException(413, "form is too large")
        try:
            fields = {k: v[0] for k, v in parse_qs(body.decode(), keep_blank_values=True).items()}
        except ValueError as error:
            raise HTTPException(400, "form can't be read") from error
        if not hmac.compare_digest(fields.get("token", "").encode(), form_token.encode()):
            raise HTTPException(403, "open the page again and retry")
        return fields

    Form = Annotated[dict[str, str], Depends(form)]

    def back(**notice: str) -> RedirectResponse:
        return RedirectResponse("/?" + urlencode(notice), 303, HEADERS)

    @router.get("/")
    def drafts(_: User, done: str = "", problem: str = "") -> HTMLResponse:
        body = pages.drafts(store.drafts(waiting=True), store.drafts(waiting=False, limit=10),
                            form_token, NOTICES.get(done, ""), NOTICES.get(problem, ""),
                            can_reset=simulated)
        return HTMLResponse(pages.page("Drafts to approve", body, simulated=simulated),
                            headers=HEADERS)

    @router.post("/find")
    def find(_: User, fields: Form) -> RedirectResponse:
        try:
            report = reactivator().run(limit=PER_CLICK, queue=True)
        except HubSpotError as error:
            log.error("search for quiet accounts failed: %s", error)
            return back(problem="hubspot")
        return back(done="found" if any(s.queued for s in report.suggestions) else "none")

    if reset:
        @router.post("/reset")
        def start_again(_: User, fields: Form) -> RedirectResponse:
            reset()
            return back(done="reset")

    @router.post("/drafts/{draft_id}")
    async def decide(draft_id: str, who: User, fields: Form) -> RedirectResponse:
        if fields.get("action") == "reject":
            done = await run_in_threadpool(store.reject, draft_id, who)
            return back(done="rejected") if done else back(problem="handled")
        if fields.get("action") != "approve":
            raise HTTPException(400, "unknown action")
        try:
            await run_in_threadpool(
                lambda: approve(hubspot, store, draft_id, who=who,
                                subject=" ".join(fields.get("subject", "").split())[:200],
                                # Browsers send line ends as CRLF.
                                message=fields.get("message", "").replace("\r\n", "\n")[:5000]))
        except ApprovalError as error:
            return back(problem=error.code)
        return back(done="approved")

    @router.get("/monitoring")
    def monitoring(_: User) -> HTMLResponse:
        now = datetime.now(UTC)
        since = now - timedelta(days=MONITOR_DAYS)
        today = now.replace(hour=0, minute=0, second=0, microsecond=0)
        body = pages.monitoring(store.run_summary(since), store.decisions(since),
                                store.failures(since), store.spent_since(today),
                                settings.daily_budget_usd, MONITOR_DAYS)
        return HTMLResponse(pages.page("Monitoring", body, simulated=simulated), headers=HEADERS)

    return router


# The address carries only a code, so a link can't put its own words on the page.
NOTICES = {
    "found": "New drafts are ready below.",
    "none": "No new account has been quiet for 180 days or more.",
    "reset": "The demo is back at the start.",
    "approved": "Approved. The task is in HubSpot.",
    "rejected": "Rejected. This account is left alone for 180 days.",
    "hubspot": "HubSpot did not answer properly. Nothing is lost, and it is safe to try again.",
    "handled": "Someone already handled this draft, or is doing it now.",
    "empty": "The subject and message can't be empty.",
}
