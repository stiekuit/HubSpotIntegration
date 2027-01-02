"""Command line: demo, setup, send, reactivate, seed, serve, evaluate, check."""

import argparse
import json
import logging
import os
import secrets
import sys
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import uvicorn
from pydantic import ValidationError

from .app import build_pipeline, build_service, claude_client
from .budget import Budget
from .claude import Usage, ask
from .config import Settings, load_env_file
from .evaluate import evaluate
from .fake_hubspot import FakeHubSpot
from .hubspot import HubSpotClient, HubSpotError
from .models import Assessment, Lead, SyncResult
from .reactivation import Reactivator, Report, add_samples
from .store import Store

DEMO_LEADS = [
    Lead(email="thandi@northwind.example.com", first_name="Thandi", last_name="M",
         company="Northwind Logistics", job_title="Head of Operations",
         message="We need a HubSpot integration with an AI agent this quarter. "
                 "Budget is approved. Can we get a proposal and a demo?"),
    Lead(email="sam@brightpath.example.com", first_name="Sam", company="Brightpath",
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
    if result.kept_score:
        print(f"  note     the contact keeps its higher score of {result.kept_score}")
    if result.reply_drafted:
        print("  reply    drafted; approve it under Review drafts on the web page")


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
        if s.draft.sources:
            print(f"  related  case study {', '.join(s.draft.sources)}")
        print(f"  to       {s.account.contact_email}")
        print(f"  subject  {s.draft.subject} (drafted by {s.source})")
        print("  " + s.email_text.replace("\n", "\n  ").replace("\n  \n", "\n\n"))
        if s.usage.calls:
            print(f"  used     {s.usage.tool_calls} tool calls, about ${s.usage.cost_usd:.3f}"
                  + (f"; Claude failed: {s.usage.error}" if s.usage.error else ""))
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
    settings: Settings, client: HubSpotClient, use_ai: bool, args: argparse.Namespace,
    store: Store | None = None,
) -> None:
    report = Reactivator(
        client, claude_client(use_ai), settings.model, store=store,
        budget=Budget(store, settings.daily_budget_usd),
    ).run(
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


def run_evaluation(settings: Settings, use_ai: bool, output: Path | None) -> None:
    if use_ai:
        print("Asking Claude about 24 leads, 4 accounts and 4 replies. This uses API credit.\n")
    text = []
    for result in evaluate(claude_client(use_ai), settings.model):
        text += [result.name, *(f"  {line}" for line in "\n".join(result.lines).split("\n"))]
        text += ["  to look at:", *(f"    {m}" for m in result.mistakes)] if result.mistakes else []
        text.append("")
    if not use_ai:
        text.append("Claude was not measured: ANTHROPIC_API_KEY is not set, or --no-ai was given.")
    print("\n".join(text))
    if output:
        output.write_text("\n".join(text) + "\n", encoding="utf-8")


def check(settings: Settings, use_ai: bool) -> bool:
    """Is everything connected? Writes nothing to HubSpot. Asks Claude one small question."""
    good = True

    def report(name: str, problem: str, fix: str = "") -> None:
        nonlocal good
        good = good and not problem
        print(f"{'ok     ' if not problem else 'PROBLEM'}  {name}"
              + (f": {problem}. {fix}" if problem else ""))

    if settings.hubspot_token:
        client = HubSpotClient(settings.hubspot_token)
        try:
            client.search("companies", [], ["name"], limit=1)
            report("HubSpot", "")
        except HubSpotError as error:
            report("HubSpot", str(error), "See step 1 in docs/SETUP.md.")
        finally:
            client.close()
    else:
        report("HubSpot", "HUBSPOT_ACCESS_TOKEN is not set", "See docs/SETUP.md.")
    if claude := claude_client(use_ai):
        usage = Usage()
        ask(claude, settings.model, "Assess this enquiry.",
            {"message": "We need a CRM quote this month."}, Assessment, usage)
        report("Claude", usage.error, "Credit: https://platform.claude.com/spending/billing")
    else:
        report("Claude", "ANTHROPIC_API_KEY is not set", "Rules and templates are used instead.")
    mail = {"EMAIL_FROM": settings.email_from, "EMAIL_REPLY_TO": settings.email_reply_to}
    if any(mail.values()) and not settings.sends_email:
        mail["RESEND_API_KEY"] = settings.resend_api_key
        missing = ", ".join(name for name, value in mail.items() if not value)
        report("Emailing customers", f"{missing} is not set", "Approved drafts become tasks.")
    elif settings.sends_email:
        report("Emailing customers is on: approving a draft sends it", "")
    try:
        Store(settings.database_url).check()
        report("Database", "")
    except Exception as error:  # any driver's error, shown without the address
        report("Database", type(error).__name__, "Check DATABASE_URL.")
    return good


def run_server(settings: Settings, use_ai: bool, port: int) -> None:
    where = "ADMIN_PASSWORD"
    if not settings.admin_password:
        where = "this password"
        settings = replace(settings, admin_password=secrets.token_urlsafe(12))
        print(f"Password for this run: {settings.admin_password}")
    print(f"Open http://127.0.0.1:{port} and sign in as admin with {where}. Press Ctrl+C to stop.")
    uvicorn.run(build_service(settings, use_ai=use_ai), host="127.0.0.1", port=port)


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
    serve.add_argument("--simulated", action="store_true", help="use the simulated HubSpot")
    measure = commands.add_parser("evaluate", help="measure quality and cost on fixed cases")
    measure.add_argument("--output", type=Path, help="also write the result to this file")
    commands.add_parser("check", help="test the connections to HubSpot, Claude and the database")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # its URLs contain email addresses
    load_env_file(Path(".env"))
    settings = Settings.from_env()
    use_ai = not args.no_ai and bool(os.environ.get("ANTHROPIC_API_KEY"))
    if args.command == "demo":
        demo(settings, use_ai)
        return 0
    if args.command == "reactivate" and args.simulated:
        simulated_reactivate(settings, use_ai, args)
        return 0
    if args.command == "evaluate":
        run_evaluation(settings, use_ai, args.output)
        return 0
    if args.command == "check":
        return 0 if check(settings, use_ai) else 1
    if args.command == "serve" and (args.simulated or settings.simulated):
        database = "simulated.db" if settings.database_url == Settings.database_url else \
            settings.database_url
        run_server(replace(settings, simulated=True, database_url=database), use_ai, args.port)
        return 0
    if not settings.hubspot_token:
        print("HUBSPOT_ACCESS_TOKEN is not set. See docs/SETUP.md.", file=sys.stderr)
        return 2

    client = HubSpotClient(settings.hubspot_token)
    store = Store(settings.database_url)
    pipeline = build_pipeline(settings, client, use_ai=use_ai,
                              budget=Budget(store, settings.daily_budget_usd))
    try:
        if args.command == "setup":
            print("Created:", ", ".join(pipeline.setup()) or "nothing, all properties exist")
        elif args.command == "send":
            lead = Lead.model_validate(json.loads(args.file.read_text(encoding="utf-8")))
            show(lead, pipeline.process(lead))
        elif args.command == "reactivate":
            reactivate(settings, client, use_ai, args, store)
        elif args.command == "seed":
            names = add_samples(client, settings.pipeline, datetime.now(UTC))
            print("Ready:", ", ".join(names))
            print("HubSpot search can take a minute to show them.")
        else:
            run_server(settings, use_ai, args.port)
    except (HubSpotError, ValidationError, OSError, json.JSONDecodeError) as error:
        print(f"Failed: {error}", file=sys.stderr)
        return 1
    finally:
        client.close()
    return 0
