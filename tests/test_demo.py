import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from hubspot_lead_demo import webhooks
from hubspot_lead_demo.app import create_app
from hubspot_lead_demo.cli import DEMO_LEADS, main
from hubspot_lead_demo.config import Settings
from hubspot_lead_demo.fake_hubspot import FakeHubSpot
from hubspot_lead_demo.hubspot import HubSpotClient, HubSpotError
from hubspot_lead_demo.models import Assessment, Lead
from hubspot_lead_demo.pipeline import LeadPipeline
from hubspot_lead_demo.qualifier import Qualifier, decide
from hubspot_lead_demo.reactivation import Reactivator, add_samples

HOT, WARM, COLD = DEMO_LEADS
URL = "https://demo.example/webhooks/hubspot"


@pytest.fixture
def fake():
    return FakeHubSpot()


@pytest.fixture
def sleeps():
    return []


@pytest.fixture
def client(fake, sleeps):
    return HubSpotClient("t", transport=fake.transport(), sleep=sleeps.append)


@pytest.fixture
def pipeline(client, sleeps):
    return LeadPipeline(client, Qualifier(None, "m"), pipeline="default", sleep=sleeps.append)


class StubClaude:
    """Stands in for anthropic.Anthropic and records the request."""

    def __init__(self, output, stop_reason="end_turn"):
        self.requests = []

        def parse(**kwargs):
            self.requests.append(kwargs)
            if isinstance(output, Exception):
                raise output
            return SimpleNamespace(stop_reason=stop_reason, parsed_output=output, model="",
                                   usage=SimpleNamespace(input_tokens=1000, output_tokens=100))

        self.beta = SimpleNamespace(messages=SimpleNamespace(parse=parse))


def assessment(**kw):
    return Assessment(**{"fit": 9, "intent": 9, "urgency": 9, "summary": "s", "next_step": "n",
                         **kw})


# Pipeline

def test_hot_lead_creates_linked_records(pipeline, fake):
    r = pipeline.process(HOT)
    assert r.contact_created and r.deal_created and r.qualification.tier == "hot"
    assert ("contacts", r.contact_id, "companies", r.company_id) in fake.links
    assert ("deals", r.deal_id, "contacts", r.contact_id) in fake.links
    assert ("deals", r.deal_id, "companies", r.company_id) in fake.links
    assert len(fake.records["notes"]) == 1


def test_cold_personal_lead_gets_no_company_or_deal(pipeline, fake):
    r = pipeline.process(COLD)
    assert r.company_id is None and r.deal_id is None
    assert "deals" not in fake.records and len(fake.records["contacts"]) == 1


def test_same_lead_twice_writes_nothing_new(pipeline, fake):
    pipeline.process(HOT)
    before = len(fake.calls)
    assert pipeline.process(HOT).already_processed
    assert [m for m, _ in fake.calls[before:]] == ["GET"]


def test_repeat_after_a_failure_midway_makes_no_duplicates(pipeline, fake, client):
    real = client.create

    def create(kind, properties):
        if kind == "notes":
            raise HubSpotError(503, "down")
        return real(kind, properties)

    client.create = create
    with pytest.raises(HubSpotError):
        pipeline.process(HOT)
    client.create = real
    r = pipeline.process(HOT)
    assert not r.already_processed and not r.deal_created
    assert {k: len(v) for k, v in fake.records.items()} == {
        "contacts": 1, "companies": 1, "deals": 1, "notes": 1}


@pytest.mark.parametrize("delay", [1, 2, 3, 6, 9])
def test_company_made_by_hubspot_is_used_and_named(pipeline, fake, delay):
    fake.auto_company_after = delay
    r = pipeline.process(HOT)
    (company,) = fake.records["companies"].values()
    assert company["id"] == r.company_id and company["properties"]["name"] == HOT.company
    assert ("deals", r.deal_id, "companies", r.company_id) in fake.links


def test_company_is_created_when_hubspot_makes_none(pipeline, fake, sleeps):
    pipeline.process(HOT)
    (company,) = fake.records["companies"].values()
    assert company["properties"]["name"] == HOT.company
    assert sum(sleeps) == 8


def test_existing_company_name_is_kept_without_waiting(pipeline, fake, client, sleeps):
    known = client.create("companies", {"domain": HOT.company_domain, "name": "Sales' name"})
    assert pipeline.process(HOT).company_id == known["id"]
    assert fake.records["companies"][known["id"]]["properties"]["name"] == "Sales' name"
    assert sleeps == []


def test_company_linked_to_the_contact_is_found_before_search_catches_up(
    pipeline, fake, client, monkeypatch
):
    fake.auto_company_after = 1
    monkeypatch.setattr(client, "find", lambda *a: None)
    pipeline.process(HOT)
    assert len(fake.records["companies"]) == 1


def test_deal_goes_to_the_first_active_stage(pipeline, fake):
    r = pipeline.process(HOT)
    assert fake.records["deals"][r.deal_id]["properties"]["dealstage"] == "101"


def test_configured_deal_stage_wins(client, fake):
    chosen = LeadPipeline(client, Qualifier(None, "m"), pipeline="default", deal_stage="s",
                          sleep=lambda _: None)
    r = chosen.process(HOT)
    assert fake.records["deals"][r.deal_id]["properties"]["dealstage"] == "s"
    assert not any("pipelines" in path for _, path in fake.calls)


def test_a_double_click_scores_once(pipeline, fake, monkeypatch):
    def slow(lead):
        time.sleep(0.1)
        return Qualifier(None, "m").qualify(lead)

    monkeypatch.setattr(pipeline._qualifier, "qualify", slow)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(pipeline.process, [HOT, HOT]))
    assert sorted(r.already_processed for r in results) == [False, True]
    assert len(fake.records["notes"]) == 1


def test_empty_fields_do_not_erase_existing_data(pipeline, fake):
    r = pipeline.process(HOT)
    pipeline.process(Lead(email=HOT.email, message="Another question about pricing"))
    assert fake.records["contacts"][r.contact_id]["properties"]["firstname"] == "Thandi"


def test_note_escapes_html(pipeline, fake):
    pipeline.process(Lead(email="a@b.example.com", message="<img src=x onerror=alert(1)>"))
    (note,) = fake.records["notes"].values()
    assert "<img" not in note["properties"]["hs_note_body"]


def test_setup_can_be_repeated(pipeline):
    assert len(pipeline.setup()) == 4
    assert pipeline.setup() == []


# HubSpot client

def test_429_waits_as_told_then_retries_a_create(client, fake, sleeps):
    fake.fail_next = [httpx.Response(429, headers={"Retry-After": "3"})]
    assert client.create("notes", {})["id"]
    assert sleeps == [3]


def test_create_is_not_retried_after_a_server_error(client, fake):
    fake.fail_next = [httpx.Response(500)]
    with pytest.raises(HubSpotError):
        client.create("notes", {})
    assert len(fake.calls) == 1


def test_read_is_retried_after_a_server_error_until_the_limit(client, fake, sleeps):
    fake.fail_next = [httpx.Response(503)] * 4
    with pytest.raises(HubSpotError):
        client.get("contacts", "1", [])
    assert len(fake.calls) == 4 and len(sleeps) == 3


def test_upsert_survives_someone_else_creating_the_contact(client, fake):
    client.create("contacts", {"email": "a@b.example.com"})
    fake.fail_next = [httpx.Response(404, json={})]  # the first read misses it
    record, created = client.upsert("contacts", "email", "a@b.example.com", {"firstname": "A"})
    assert not created and record["properties"]["firstname"] == "A"


# Qualifier

def test_claude_scores_and_code_decides():
    stub = StubClaude(assessment())
    q = Qualifier(stub, "m").qualify(HOT)
    assert (q.score, q.tier, q.source) == (90, "hot", "claude")


def test_name_and_email_are_not_sent_to_claude():
    stub = StubClaude(assessment())
    Qualifier(stub, "m").qualify(HOT)
    sent = str(stub.requests[0])
    assert HOT.email not in sent and HOT.first_name not in sent


@pytest.mark.parametrize("stop", ["refusal", "max_tokens", "schema_enforcement_failed"])
def test_unusable_answer_falls_back_to_rules(stop):
    assert Qualifier(StubClaude(assessment(), stop), "m").qualify(HOT).source == "rules"


def test_claude_outage_falls_back_to_rules():
    import anthropic
    import httpx2
    error = anthropic.APIConnectionError(request=httpx2.Request("POST", "https://x.example"))
    assert Qualifier(StubClaude(error), "m").qualify(HOT).source == "rules"


@pytest.mark.parametrize("marks,expected", [
    ((10, 7, 1), (70, "hot")), ((10, 6, 2), (68, "warm")), ((5, 5, 0), (40, "warm")),
    ((5, 4, 1), (38, "cold"))])
def test_tier_boundaries(marks, expected):
    fit, intent, urgency = marks
    assert decide(assessment(fit=fit, intent=intent, urgency=urgency)) == expected


def test_out_of_range_mark_is_rejected():
    with pytest.raises(ValidationError):
        assessment(fit=11)


# Reactivation

NOW = datetime(2027, 1, 1, 9, tzinfo=UTC)


@pytest.fixture
def quiet(client):
    add_samples(client, "default", NOW)
    return Reactivator(client, None, "m", now=NOW)


def company(fake, name):
    return next(c["properties"] for c in fake.records["companies"].values()
                if c["properties"]["name"] == name)


def names(report):
    return [s.account.name for s in report.suggestions]


def test_quiet_accounts_are_found_past_customers_first(quiet):
    report = quiet.run()
    assert names(report) == ["Harbour Foods", "Ridgeway College"]
    assert [s.quiet_days for s in report.suggestions] == [270, 210]


def test_preview_writes_nothing(quiet, fake):
    before = len(fake.calls)
    quiet.run()
    assert all(method == "GET" or path.endswith("/search") for method, path in fake.calls[before:])


def test_saved_drafts_are_linked_tasks_and_are_not_repeated(quiet, fake):
    report = quiet.run(save=True)
    s = report.suggestions[0]
    assert ("tasks", s.task_id, "companies", s.account.company_id) in fake.links
    assert ("tasks", s.task_id, "contacts", s.account.contact_id) in fake.links
    assert fake.records["tasks"][s.task_id]["properties"]["hs_task_status"] == "NOT_STARTED"
    again = quiet.run(save=True)
    assert not again.suggestions and len(fake.records["tasks"]) == 2


def test_an_old_task_does_not_block_a_new_draft(quiet, fake):
    quiet.run(save=True)
    for task in fake.records["tasks"].values():
        task["properties"]["hs_createdate"] = (NOW - timedelta(days=200)).isoformat()
    assert len(quiet.run().suggestions) == 2


def test_recent_contact_means_not_quiet(quiet, fake):
    harbour = company(fake, "Harbour Foods")
    harbour["notes_last_contacted"] = "2026-12-20T10:00:00Z"
    assert names(quiet.run()) == ["Ridgeway College"]
    harbour["notes_last_contacted"] = "2026-06-20T10:00:00.123Z"  # later than the deal
    assert quiet.run().suggestions[0].quiet_days == 194


def test_days_sets_what_counts_as_quiet(quiet):
    assert names(quiet.run(days=240)) == ["Harbour Foods"]


def test_limit_reports_the_rest(quiet):
    report = quiet.run(limit=1)
    assert len(report.suggestions) == 1 and report.not_shown == 1


def test_open_deal_is_left_alone(quiet, client, fake):
    deal = client.create("deals", {"dealstage": "101"})
    harbour = quiet.run().suggestions[0].account.company_id
    client.associate("deals", deal["id"], "companies", harbour)
    report = quiet.run()
    assert names(report) == ["Ridgeway College"] and "open deal" in report.skipped[0].why


@pytest.mark.parametrize("field,value", [
    ("hs_email_optout", "true"), ("hs_email_hard_bounce_reason_enum", "BAD"), ("email", None)])
def test_nobody_who_cannot_be_emailed_is_suggested(quiet, fake, field, value):
    for contact in fake.records["contacts"].values():
        contact["properties"][field] = value
    report = quiet.run()
    assert not report.suggestions and len(report.skipped) == 2


def test_samples_can_be_added_twice(quiet, client, fake):
    add_samples(client, "default", NOW)
    assert {k: len(v) for k, v in fake.records.items()} == {
        "contacts": 2, "companies": 2, "deals": 2, "notes": 2}


def test_lost_reason_stays_out_of_the_customer_message(quiet):
    lost = quiet.run().suggestions[1]
    assert "Budget" in lost.draft.reason and "Budget" not in lost.email_text


def test_search_reads_every_page_up_to_the_limit(client):
    for _ in range(5):
        client.create("companies", {"domain": "x"})
    match = [[{"propertyName": "domain", "operator": "EQ", "value": "x"}]]
    rows, more = client.search("companies", match, [], limit=3)
    assert len(rows) == 3 and more
    rows, more = client.search("companies", match, [], limit=5)
    assert len(rows) == 5 and not more


# Web service

@pytest.fixture
def web(pipeline):
    settings = Settings(leads_api_key="k", hubspot_client_secret="s", public_webhook_url=URL)
    return TestClient(create_app(settings, pipeline))


def test_leads_needs_the_key(web):
    lead = HOT.model_dump()
    assert web.post("/leads", json=lead).status_code == 401
    ok = web.post("/leads", json=lead, headers={"X-Api-Key": "k"})
    assert ok.status_code == 200 and ok.json()["deal_created"]


def test_leads_refuses_everyone_when_no_key_is_configured(pipeline):
    web = TestClient(create_app(Settings(), pipeline))
    assert web.post("/leads", json=HOT.model_dump()).status_code == 401


def test_bad_email_is_rejected(web):
    bad = {"email": "x", "message": "m"}
    assert web.post("/leads", json=bad, headers={"X-Api-Key": "k"}).status_code == 422
    refused = {"email": "a@b.example", "message": "m"}
    assert web.post("/leads", json=refused, headers={"X-Api-Key": "k"}).status_code == 422


def webhook_headers(body, *, age_ms=0, secret="s"):
    ts = str(int(time.time() * 1000) - age_ms)
    return {"X-HubSpot-Request-Timestamp": ts,
            "X-HubSpot-Signature-v3": webhooks.sign(secret, "POST", URL, body, ts)}


def test_webhook_signature(web):
    body = b'[{"subscriptionType":"contact.creation","objectId":1}]'

    def post(content, headers):
        return web.post("/webhooks/hubspot", content=content, headers=headers).status_code

    assert post(body, webhook_headers(body)) == 204
    assert post(body + b" ", webhook_headers(body)) == 401
    assert post(body, webhook_headers(body, age_ms=301_000)) == 401
    assert post(body, webhook_headers(body, secret="wrong")) == 401
    assert post(body, {}) == 401


# Command line

def test_offline_demo_runs(capsys):
    assert main(["--no-ai", "demo"]) == 0
    out = capsys.readouterr().out
    assert "SIMULATED" in out and "already processed" in out


def test_simulated_reactivation_runs(capsys):
    assert main(["--no-ai", "reactivate", "--simulated", "--save"]) == 0
    out = capsys.readouterr().out
    assert "No email was sent" in out and "already has a recent reconnect task" in out


def test_live_command_without_a_token_explains(monkeypatch, capsys):
    monkeypatch.delenv("HUBSPOT_ACCESS_TOKEN", raising=False)
    assert main(["setup"]) == 2
    assert "HUBSPOT_ACCESS_TOKEN" in capsys.readouterr().err
