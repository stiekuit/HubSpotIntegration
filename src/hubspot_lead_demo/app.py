"""HTTP service: receives website leads and HubSpot webhooks."""

import hmac
import json
import logging
import time
from collections.abc import Callable
from typing import Annotated

import anthropic
from fastapi import FastAPI, Header, HTTPException, Request, Response

from . import webhooks
from .config import Settings
from .hubspot import HubSpotClient, HubSpotError
from .models import Lead, SyncResult
from .pipeline import LeadPipeline
from .qualifier import Qualifier

log = logging.getLogger(__name__)


def create_app(settings: Settings, pipeline: LeadPipeline) -> FastAPI:
    app = FastAPI(title="HubSpot AI lead demo")

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/leads")
    def leads(lead: Lead, x_api_key: Annotated[str, Header()] = "") -> SyncResult:
        expected = settings.leads_api_key
        if not expected or not hmac.compare_digest(x_api_key.encode(), expected.encode()):
            raise HTTPException(401, "missing or wrong X-Api-Key")
        try:
            return pipeline.process(lead)
        except HubSpotError as error:
            log.error("lead %s failed: %s", lead.lead_id, error)
            # The caller can safely send the same lead again.
            raise HTTPException(502, "HubSpot did not accept the lead; send it again") from error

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


def build_pipeline(
    settings: Settings, hubspot: HubSpotClient, *, use_ai: bool,
    sleep: Callable[[float], None] = time.sleep,
) -> LeadPipeline:
    client = anthropic.Anthropic(timeout=60) if use_ai else None
    return LeadPipeline(hubspot, Qualifier(client, settings.model),
                        pipeline=settings.pipeline, deal_stage=settings.deal_stage, sleep=sleep)
