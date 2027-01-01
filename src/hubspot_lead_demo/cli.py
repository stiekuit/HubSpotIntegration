"""Command line: demo, setup, send, serve."""

import argparse
import json
import logging
import os
import sys
from collections.abc import Sequence
from pathlib import Path

import uvicorn
from pydantic import ValidationError

from .app import build_pipeline, create_app
from .config import Settings
from .fake_hubspot import FakeHubSpot
from .hubspot import HubSpotClient, HubSpotError
from .models import Lead, SyncResult

DEMO_LEADS = [
    Lead(email="thandi@northwind-logistics.example", first_name="Thandi", last_name="M",
         company="Northwind Logistics", job_title="Head of Operations",
         message="We need a HubSpot integration with an AI agent this quarter. "
                 "Budget is approved. Can we get a proposal and a demo?"),
    Lead(email="sam@brightpath.example", first_name="Sam", company="Brightpath",
         job_title="Marketing Manager", message="Could you send pricing for CRM automation?"),
    Lead(email="student@gmail.com", first_name="Alex",
         message="I am writing an essay about chatbots. Any tips?"),
]


def show(lead: Lead, result: SyncResult) -> None:
    print(f"\n{lead.email}")
    if result.already_processed:
        print("  already processed: nothing written")
        return
    q = result.qualification
    if q:
        print(f"  score    {q.score}/100, {q.tier} (scored by {q.source})")
        print(f"  summary  {q.summary}")
    print(f"  contact  {result.contact_id} {'created' if result.contact_created else 'updated'}")
    print(f"  company  {result.company_id or 'none: personal email address'}")
    if result.deal_id:
        print(f"  deal     {result.deal_id} {'created' if result.deal_created else 'kept'}")
    else:
        print("  deal     none: cold lead")


def demo(settings: Settings, use_ai: bool) -> None:
    print("SIMULATED HubSpot: nothing leaves this machine"
          + (", except enquiry text sent to Claude." if use_ai else "."))
    fake = FakeHubSpot()
    client = HubSpotClient("simulated", transport=fake.transport())
    pipeline = build_pipeline(settings, client, use_ai=use_ai, sleep=lambda _: None)
    pipeline.setup()
    for lead in DEMO_LEADS:
        show(lead, pipeline.process(lead))
    print("\nThe first lead is sent a second time:")
    show(DEMO_LEADS[0], pipeline.process(DEMO_LEADS[0]))
    print("\nRecords now held:",
          ", ".join(f"{len(rows)} {kind}" for kind, rows in fake.records.items()))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hubspot-lead-demo", description=__doc__)
    parser.add_argument("--no-ai", action="store_true", help="score with keyword rules only")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("demo", help="run sample leads against a simulated HubSpot")
    commands.add_parser("setup", help="create the custom properties in HubSpot")
    send = commands.add_parser("send", help="send one lead from a JSON file to HubSpot")
    send.add_argument("file", type=Path)
    serve = commands.add_parser("serve", help="run the HTTP service")
    serve.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # its URLs contain email addresses
    settings = Settings.from_env()
    use_ai = not args.no_ai and bool(os.environ.get("ANTHROPIC_API_KEY"))
    if args.command == "demo":
        demo(settings, use_ai)
        return 0
    if not settings.hubspot_token:
        print("HUBSPOT_ACCESS_TOKEN is not set. See docs/SETUP.md.", file=sys.stderr)
        return 2

    client = HubSpotClient(settings.hubspot_token)
    pipeline = build_pipeline(settings, client, use_ai=use_ai)
    try:
        if args.command == "setup":
            print("Created:", ", ".join(pipeline.setup()) or "nothing, all properties exist")
        elif args.command == "send":
            lead = Lead.model_validate(json.loads(args.file.read_text(encoding="utf-8")))
            show(lead, pipeline.process(lead))
        else:
            uvicorn.run(create_app(settings, pipeline), host="127.0.0.1", port=args.port)
    except (HubSpotError, ValidationError, OSError, json.JSONDecodeError) as error:
        print(f"Failed: {error}", file=sys.stderr)
        return 1
    finally:
        client.close()
    return 0
