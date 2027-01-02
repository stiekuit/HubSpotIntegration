"""HTTP service: receives website leads and HubSpot webhooks."""

import hmac
import json
import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated

import anthropic
from fastapi import FastAPI, Header, HTTPException, Request, Response

from . import webhooks
from .alerts import Alerts
from .budget import Budget
from .config import Settings
from .fake_hubspot import FakeHubSpot
from .guest import SHARE, Guest
from .hubspot import HubSpotClient, HubSpotError
from .models import Lead, SyncResult
from .outbox import Outbox
from .pipeline import LeadPipeline
from .qualifier import Qualifier
from .reactivation import Reactivator, add_samples
from .replies import Replier
from .store import Store
from .web import create_router

log = logging.getLogger(__name__)


def create_app(
    settings: Settings, pipeline: LeadPipeline, store: Store | None = None,
    alerts: Alerts | None = None,
) -> FastAPI:
    app = FastAPI(title="HubSpot AI lead demo", docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        if store:
            try:
                store.check()
            except Exception as error:
                log.exception("database check failed")
                raise HTTPException(503, "database is not available") from error
        return {"status": "ok"}

    @app.post("/leads")
    def leads(lead: Lead, x_api_key: Annotated[str, Header()] = "") -> SyncResult:
        expected = settings.leads_api_key
        if not expected or not hmac.compare_digest(x_api_key.encode(), expected.encode()):
            raise HTTPException(401, "missing or wrong X-Api-Key")
        try:
            result = pipeline.process(lead)
        except HubSpotError as error:
            log.error("lead %s failed: %s", lead.lead_id, error)
            if error.status == 400:
                raise HTTPException(422, "HubSpot refused these details; sending them again "
                                         "will not help") from error
            if alerts:
                alerts.hubspot_failed(error.status)
            # The caller can safely send the same lead again.
            raise HTTPException(502, "HubSpot did not accept the lead; send it again") from error
        if alerts and result.reply_drafted and not result.already_processed:
            alerts.draft_ready()
        return result

    @app.get("/tasks/daily")
    def daily(authorization: Annotated[str, Header()] = "") -> dict[str, bool]:
        """Called by a scheduler. It works once per day, so a stranger's call changes nothing."""
        secret = settings.cron_secret
        if secret and not hmac.compare_digest(authorization.encode(), f"Bearer {secret}".encode()):
            raise HTTPException(401, "missing or wrong secret")
        return {"ran": bool(alerts and alerts.daily())}

    @app.post("/webhooks/hubspot", status_code=204)
    async def hubspot_webhook(request: Request) -> Response:
        body = await request.body()
        if not webhooks.is_valid(
            secret=settings.hubspot_client_secret,
            method="POST",
            # The address HubSpot called. Behind a proxy, request.url is different.
            url=settings.public_webhook_url,
            body=body,
            timestamp=request.headers.get("X-HubSpot-Request-Timestamp", ""),
            signature=request.headers.get("X-HubSpot-Signature-v3", ""),
        ):
            raise HTTPException(401, "bad signature")
        try:
            events = json.loads(body)
        except ValueError as error:
            raise HTTPException(400, "body is not JSON") from error
        for event in events if isinstance(events, list) else [events]:
            if isinstance(event, dict):
                log.info("HubSpot event %s for record %s",
                         event.get("subscriptionType"), event.get("objectId"))
        return Response(status_code=204)

    return app


def build_service(settings: Settings, *, use_ai: bool) -> FastAPI:
    """The whole service: lead intake, webhooks, approval and monitoring pages."""
    store = Store(settings.database_url)
    reset = None
    sleep: Callable[[float], None] = time.sleep
    if settings.simulated:
        fake = FakeHubSpot()
        hubspot = HubSpotClient("simulated", transport=fake.transport())

        def fill() -> None:
            # The same calls in the same order give the same ids, also in another process.
            fake.clear()
            add_samples(hubspot, settings.pipeline, datetime.now(UTC))

        def reset() -> None:
            fill()
            store.clear_drafts()

        # The simulated HubSpot makes no companies by itself, so there is nothing to wait for.
        sleep = _no_wait

        fill()
    else:
        hubspot = HubSpotClient(settings.hubspot_token)
    claude = claude_client(use_ai)
    alerts = Alerts(settings, store)
    budget = Budget(store, settings.daily_budget_usd, alerts)
    pipeline = build_pipeline(settings, hubspot, use_ai=use_ai, budget=budget, sleep=sleep,
                              store=store)
    guest = None
    # Never with a real HubSpot account: everyone may know this password.
    if settings.guest_password and settings.simulated:
        guest = Guest(settings, store, claude,
                      Budget(store, settings.daily_budget_usd, alerts, share=SHARE))
    app = create_app(settings, pipeline, store, alerts)
    app.include_router(create_router(
        settings, store, hubspot, pipeline,
        lambda: Reactivator(hubspot, claude, settings.model, store=store, budget=budget),
        alerts=alerts, outbox=Outbox(settings), reset=reset, guest=guest))
    return app


def _no_wait(_: float) -> None:
    pass


def claude_client(use_ai: bool) -> anthropic.Anthropic | None:
    return anthropic.Anthropic(timeout=60) if use_ai else None


def build_pipeline(
    settings: Settings, hubspot: HubSpotClient, *, use_ai: bool,
    sleep: Callable[[float], None] = time.sleep, budget: Budget | None = None,
    store: Store | None = None,
) -> LeadPipeline:
    claude = claude_client(use_ai)
    replier = Replier(claude, settings.model, store, budget) if store else None
    return LeadPipeline(hubspot, Qualifier(claude, settings.model, budget), replier=replier,
                        pipeline=settings.pipeline, deal_stage=settings.deal_stage, sleep=sleep,
                        store=store)
