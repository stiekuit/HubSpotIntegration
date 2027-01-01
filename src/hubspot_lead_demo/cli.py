"""Command line: demo, setup, send, reactivate, seed, serve."""

import argparse
import json
import logging
import os
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import anthropic
import uvicorn
from pydantic import ValidationError

from .app import build_pipeline, create_app
from .config import Settings
from .fake_hubspot import FakeHubSpot
from .hubspot import HubSpotClient, HubSpotError
from .models import Lead, SyncResult
from .reactivation import Reactivator, Report, add_samples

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


def show_report(report: Report, days: int) -> None:
    if not report.suggestions:
        print(f"\nNo account to contact has been quiet for {days} days or more.")
    for s in report.suggestions:
        print(f"\n{s.account.name}: quiet for {s.quiet_days} days")
        print(f"  why      {s.draft.reason}")
        print(f"  to       {s.account.contact_email}")
        print(f"  subject  {s.draft.subject} (drafted by {s.source})")
        print("  " + s.email_text.replace("\n", "\n  ").replace("\n  \n", "\n\n"))
        if s.task_id:
            print(f"  task     {s.task_id} created")
    if report.skipped:
        print("\nLeft alone:")
        for skipped in report.skipped:
            print(f"  {skipped.name} {skipped.why}")
    if report.not_shown:
        print(f"\n{report.not_shown} more quiet accounts. Raise --limit to see them.")
    if any(s.task_id for s in report.suggestions):
        print("\nNo email was sent. Each draft is a HubSpot task for a person to check.")
    elif report.suggestions:
        print("\nPreview only: nothing was sent or saved. Add --save to create HubSpot tasks.")


def reactivate(
    settings: Settings, client: HubSpotClient, use_ai: bool, args: argparse.Namespace
) -> None:
    claude = anthropic.Anthropic(timeout=60) if use_ai else None
    report = Reactivator(client, claude, settings.model).run(
        days=args.days, limit=args.limit, save=args.save)
    show_report(report, args.days)


def simulated_reactivate(settings: Settings, use_ai: bool, args: argparse.Namespace) -> None:
    print("SIMULATED HubSpot: nothing leaves this machine"
          + (", except account history sent to Claude." if use_ai else "."))
    client = HubSpotClient("simulated", transport=FakeHubSpot().transport())
    pipeline = build_pipeline(settings, client, use_ai=False, sleep=lambda _: None)
    add_samples(client, settings.pipeline, datetime.now(UTC))
    pipeline.process(DEMO_LEADS[0])  # an account with an open deal, which must be left alone
    reactivate(settings, client, use_ai, args)
    if args.save:
        print("\nRun again straight away:")
        reactivate(settings, client, use_ai, args)


def positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return number


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hubspot-lead-demo", description=__doc__)
    parser.add_argument("--no-ai", action="store_true", help="score with keyword rules only")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("demo", help="run sample leads against a simulated HubSpot")
    commands.add_parser("setup", help="create the custom properties in HubSpot")
    send = commands.add_parser("send", help="send one lead from a JSON file to HubSpot")
    send.add_argument("file", type=Path)
    quiet = commands.add_parser(
        "reactivate", help="find accounts that went quiet and draft a message to each")
    quiet.add_argument("--days", type=positive, default=180, help="quiet for at least this long")
    quiet.add_argument("--limit", type=positive, default=10, help="most accounts to draft for")
    quiet.add_argument("--save", action="store_true", help="save each draft as a HubSpot task")
    quiet.add_argument("--simulated", action="store_true", help="use the simulated HubSpot")
    commands.add_parser("seed", help="add two made-up quiet accounts to a HubSpot test account")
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
    if args.command == "reactivate" and args.simulated:
        simulated_reactivate(settings, use_ai, args)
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
        elif args.command == "reactivate":
            reactivate(settings, client, use_ai, args)
        elif args.command == "seed":
            names = add_samples(client, settings.pipeline, datetime.now(UTC))
            print("Ready:", ", ".join(names))
            print("HubSpot search can take a minute to show them.")
        else:
            uvicorn.run(create_app(settings, pipeline), host="127.0.0.1", port=args.port)
    except (HubSpotError, ValidationError, OSError, json.JSONDecodeError) as error:
        print(f"Failed: {error}", file=sys.stderr)
        return 1
    finally:
        client.close()
    return 0
