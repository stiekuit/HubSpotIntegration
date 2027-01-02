"""The agent, the database, the pages and the evaluation. Claude's answers are scripted here:
these tests show what the code does with an answer, not how good Claude's answers are."""

import json
import os
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import anthropic
import httpx
import httpx2
import pytest
from fastapi.testclient import TestClient

from hubspot_lead_demo import server
from hubspot_lead_demo.agent import MAX_TURNS, Draft, problems, write_draft
from hubspot_lead_demo.app import build_service, create_app
from hubspot_lead_demo.budget import Budget
from hubspot_lead_demo.charts import nice_top
from hubspot_lead_demo.claude import Usage
from hubspot_lead_demo.cli import DEMO_LEADS, main
from hubspot_lead_demo.config import Settings, load_env_file
from hubspot_lead_demo.evaluate import score_leads, write_drafts, write_replies
from hubspot_lead_demo.fake_hubspot import FakeHubSpot
from hubspot_lead_demo.handover import ApprovalError, approve
from hubspot_lead_demo.hubspot import HubSpotClient, HubSpotError
from hubspot_lead_demo.knowledge import Library
from hubspot_lead_demo.models import Assessment, Lead
from hubspot_lead_demo.pages import EXAMPLES
from hubspot_lead_demo.pipeline import LeadPipeline
from hubspot_lead_demo.qualifier import Qualifier
from hubspot_lead_demo.reactivation import Reactivator, add_samples, without_contact_details
from hubspot_lead_demo.replies import Replier
from hubspot_lead_demo.store import Store
from hubspot_lead_demo.web import create_router

NOW = datetime.now(UTC)
GOOD = {"reason": "They mentioned emailed orders.", "subject": "Orders that arrive by email",
        "message": "When the portal went live, emailed orders were next. Shall we look at it?",
        "sources": ["food-order-portal"]}


def tool(name, arguments=None, call_id="t1"):
    return SimpleNamespace(type="tool_use", id=call_id, name=name, input=arguments or {})


class ScriptedClaude:
    """Gives the listed answers in turn. An answer is a list of tool calls, a stop reason or an
    exception. The last one repeats."""

    def __init__(self, *answers):
        self.answers, self.requests = list(answers), []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **request):
        self.requests.append({**request, "messages": list(request["messages"])})
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        reason, content = (answer, []) if isinstance(answer, str) else ("tool_use", answer)
        return SimpleNamespace(stop_reason=reason, content=content, model="claude-opus-5-6",
                               usage=SimpleNamespace(input_tokens=1000, output_tokens=100))

    def results(self):
        """Every tool result sent back to Claude."""
        return [part for m in self.requests[-1]["messages"] if isinstance(m["content"], list)
                for part in m["content"] if isinstance(part, dict)]


LOOK_UP = [tool("get_account_history"),
           tool("search_case_studies", {"query": "food orders"}, "t2")]


@pytest.fixture
def fake():
    return FakeHubSpot()


@pytest.fixture
def hubspot(fake):
    client = HubSpotClient("t", transport=fake.transport(), sleep=lambda _: None)
    add_samples(client, "default", NOW)
    return client


@pytest.fixture(params=["sqlite", "postgres"])
def store(request, tmp_path):
    if request.param == "sqlite":
        return Store(str(tmp_path / "t.db"))
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set")
    made = Store(url)
    with made._connect() as run:
        run("DELETE FROM drafts")
        run("DELETE FROM runs")
        run("DELETE FROM scores")
        for table in ("users", "settings", "alerts", "alert_times"):
            run(f"DELETE FROM {table}")  # noqa: S608 - our names
    return made


def run_agent(claude, usage=None, secrets=("Budget moved",)):
    return write_draft(claude, "claude-opus-5-6", account={"company": "Harbour"},
                       history=lambda: {"past_deals": ["won 2026"]}, library=Library(),
                       secrets=list(secrets), usage=usage or Usage())


# Agent

def test_agent_looks_things_up_then_drafts():
    claude, usage = ScriptedClaude(LOOK_UP, [tool("submit_draft", GOOD)]), Usage()
    assert run_agent(claude, usage) == Draft(**GOOD)
    assert (usage.calls, usage.tool_calls, usage.tool_errors, usage.error) == (2, 3, 0, "")
    assert usage.cost_usd == pytest.approx(2 * (1000 * 4 + 100 * 20) / 1e6)
    results = claude.results()
    assert [r["tool_use_id"] for r in results] == ["t1", "t2"]
    assert "food-order-portal" in results[1]["content"]


def test_rejected_draft_goes_back_with_the_reasons():
    bad = {**GOOD, "message": "We cut costs by 99%. [Name], call us?", "sources": ["made-up"]}
    claude, usage = ScriptedClaude(LOOK_UP, [tool("submit_draft", bad)],
                                   [tool("submit_draft", GOOD)]), Usage()
    assert run_agent(claude, usage) == Draft(**GOOD)
    sent = claude.results()[-1]
    assert sent["is_error"] and "99" in sent["content"] and "made-up" in sent["content"]
    assert "placeholder" in sent["content"] and usage.tool_errors == 1


@pytest.mark.parametrize("call", [
    tool("delete_everything"), tool("search_case_studies", {"wrong": 1}),
    tool("submit_draft", {"subject": "only"}), tool("get_account_history", {"id": "other"})])
def test_bad_tool_calls_are_answered_not_raised(call):
    claude = ScriptedClaude([call], LOOK_UP, [tool("submit_draft", GOOD)])
    assert run_agent(claude) == Draft(**GOOD)
    assert claude.results()[0]["is_error"]


def test_agent_gives_up_after_the_turn_limit():
    claude, usage = ScriptedClaude(LOOK_UP), Usage()
    assert run_agent(claude, usage) is None
    assert len(claude.requests) == MAX_TURNS and "no usable draft" in usage.error


def test_agent_is_reminded_to_hand_in():
    claude = ScriptedClaude(LOOK_UP, "end_turn", [tool("submit_draft", GOOD)])
    assert run_agent(claude) == Draft(**GOOD)


@pytest.mark.parametrize("stop", ["refusal", "max_tokens", "schema_enforcement_failed"])
def test_cut_off_answers_end_the_run(stop):
    claude, usage = ScriptedClaude(stop), Usage()
    assert run_agent(claude, usage) is None and stop in usage.error
    assert usage.cost_usd > 0  # it is billed all the same


def no_credit():
    response = httpx2.Response(400, request=httpx2.Request("POST", "https://x.example"))
    return anthropic.BadRequestError("Your credit balance is too low", response=response, body=None)


@pytest.mark.parametrize("error,why", [
    (no_credit(), "no credit"),
    (anthropic.APIConnectionError(request=httpx2.Request("POST", "https://x.example")),
     "could not be reached")])
def test_api_failures_are_named(error, why):
    usage = Usage()
    assert run_agent(ScriptedClaude(error), usage) is None and why in usage.error


@pytest.mark.parametrize("change,word", [
    ({"subject": ""}, "empty"), ({"subject": "x" * 81}, "80"), ({"message": "w " * 121}, "120"),
    ({"message": "As the budget moved, shall we talk?"}, "internal"),
    ({"message": "It costs 1,500 now."}, "1500")])
def test_draft_checks(change, word):
    found = problems(Draft(**{**GOOD, **change}), facts="won 2026",
                     known_sources={"food-order-portal"}, secrets=["Budget moved", ""])
    assert len(found) == 1 and word in found[0]


def test_contact_details_are_removed_from_notes():
    text = without_contact_details(
        "<p>Omar&#39;s number is +27 82 555 0100, mail omar@x.example. Met omar 2026-05-01</p>",
        "Omar")
    assert "omar" not in text.lower() and "555" not in text and "2026-05-01" in text


def test_reactivation_by_claude_sends_no_contact_details(hubspot, fake, store):
    claude = ScriptedClaude(LOOK_UP, [tool("submit_draft", GOOD)])
    report = Reactivator(hubspot, claude, "m", now=NOW, store=store,
                         budget=Budget(store, 5)).run(limit=1, save=True)
    s = report.suggestions[0]
    assert s.source == "claude" and s.email_text.startswith("Hi Naledi,")
    sent = str(claude.requests)
    assert "Naledi" not in sent and "example.com" not in sent
    assert fake.records["tasks"][s.task_id]
    (row,) = store.run_summary(NOW - timedelta(days=1))
    assert (row["runs"], row["by_claude"], row["tool_calls"]) == (1, 1, 3)


def test_unreadable_notes_do_not_stop_the_agent(hubspot, monkeypatch):
    real = hubspot.linked_ids

    def linked(kind, record_id, to_kind):
        if to_kind == "notes":
            raise HubSpotError(503, "down")
        return real(kind, record_id, to_kind)

    monkeypatch.setattr(hubspot, "linked_ids", linked)
    claude = ScriptedClaude(LOOK_UP, [tool("submit_draft", GOOD)])
    assert Reactivator(hubspot, claude, "m", now=NOW).run(limit=1).suggestions[0].source == "claude"
    assert "could not be read" in claude.results()[0]["content"]


# Budget and run log

def test_daily_limit_switches_to_templates(hubspot, store):
    store.record("x", "1", "claude", Usage(cost_usd=2))
    claude = ScriptedClaude(LOOK_UP)
    report = Reactivator(hubspot, claude, "m", now=NOW, store=store,
                         budget=Budget(store, 2)).run(limit=1)
    assert report.suggestions[0].source == "rules" and not claude.requests
    assert "daily limit" in store.failures(NOW - timedelta(days=1))[0]["error"]


def test_every_run_is_counted_once_by_who_did_it(store):
    store.record("x", "1", "claude", Usage())
    store.record("x", "2", "rules", Usage())
    store.record("x", "3", "rules", Usage(error="HTTP 500"))
    (row,) = store.run_summary(NOW - timedelta(days=1))
    assert (row["runs"], row["by_claude"], row["failed"], row["claude_off"]) == (3, 1, 1, 1)


def test_run_log_holds_no_personal_data(store, tmp_path):
    Qualifier(None, "m", Budget(store, 1)).qualify(DEMO_LEADS[0])
    with store._connect() as run:
        logged = str([dict(row) for row in run("SELECT * FROM runs").fetchall()])
    assert DEMO_LEADS[0].lead_id in logged
    assert "thandi" not in logged.lower() and "Budget is approved" not in logged


# Approval

@pytest.fixture
def queued(hubspot, store):
    Reactivator(hubspot, None, "m", now=NOW, store=store).run(queue=True)
    return store.drafts(waiting=True)


def test_queued_drafts_are_not_offered_again(queued, hubspot, store):
    assert len(queued) == 2
    report = Reactivator(hubspot, None, "m", now=NOW, store=store).run(queue=True)
    assert not report.suggestions and "waiting for approval" in report.skipped[0].why


def test_approval_makes_one_task_with_the_edited_text(queued, hubspot, store, fake):
    d = queued[0]
    task_id = approve(hubspot, store, d["id"], subject="New", message="Edited <b>", who="mia")
    body = fake.records["tasks"][task_id]["properties"]["hs_task_body"]
    assert "Edited &lt;b&gt;" in body and "approved by mia" in body
    with pytest.raises(ApprovalError, match="handled"):
        approve(hubspot, store, d["id"], subject="New", message="Again", who="mia")
    assert len(fake.records["tasks"]) == 1
    assert store.decisions(NOW - timedelta(days=1)) == {
        "rules": {"as is": 0, "edited": 1, "rejected": 0}}


def test_failed_approval_can_be_repeated_without_a_second_task(queued, hubspot, store, fake):
    d, real = queued[0], hubspot.create

    def lost_answer(*a, **k):
        real(*a, **k)
        raise HubSpotError(0, "connection failed")

    hubspot.create = lost_answer
    with pytest.raises(ApprovalError, match="hubspot"):
        approve(hubspot, store, d["id"], subject=d["subject"], message=d["message"], who="mia")
    hubspot.create = real
    assert store.draft(d["id"])["status"] == "pending"
    task_id = approve(hubspot, store, d["id"], subject=d["subject"], message=d["message"],
                      who="mia")
    assert list(fake.records["tasks"]) == [task_id]
    assert store.decisions(NOW - timedelta(days=1))["rules"]["as is"] == 1


def test_only_one_claim_wins_until_it_is_stale(queued, store):
    i, soon = queued[0]["id"], datetime.now(UTC) + timedelta(minutes=1)
    past = NOW - timedelta(minutes=5)
    assert store.claim(i, "s", "m", "a", past) and not store.claim(i, "s", "m", "b", past)
    assert store.claim(i, "s", "m", "b", soon)


def test_rejected_account_is_left_alone(queued, hubspot, store):
    assert store.reject(queued[0]["id"], "mia") and not store.reject(queued[0]["id"], "mia")
    report = Reactivator(hubspot, None, "m", now=NOW, store=store).run(queue=True)
    assert not report.suggestions


def test_saved_edits_wait_and_count_as_edited(queued, hubspot, store):
    i = queued[0]["id"]
    assert store.edit(i, "New", "Mine")
    d = store.draft(i)
    assert (d["status"], d["subject"], d["message"]) == ("pending", "New", "Mine")
    approve(hubspot, store, i, subject=d["subject"], message=d["message"], who="mia")
    assert store.decisions(NOW - timedelta(days=1))["rules"]["edited"] == 1
    assert not store.edit(i, "Too", "late") and not store.delete(i)
    assert store.draft(i)["subject"] == "New"


@pytest.mark.parametrize(("change", "why"), [
    (lambda c, company, deal: c.update(hs_email_optout="true"), "unsubscribed"),
    (lambda c, company, deal: c.update(hs_email_hard_bounce_reason_enum="OTHER"), "bounced"),
    (lambda c, company, deal: c.update(email="new@harbourfoods.example.com"), "another email"),
    (lambda c, company, deal: company.update(notes_last_contacted="2099-01-01T00:00:00Z"),
     "has contacted"),
    (lambda c, company, deal: deal.update(hs_is_closed="false"), "open deal")])
def test_approval_stops_when_the_account_has_changed(queued, hubspot, store, fake, change, why):
    d = queued[0]
    company = d["company_id"]
    deal = hubspot.linked_ids("companies", company, "deals")[0]
    change(*(fake.records[kind][i]["properties"] for kind, i in (
        ("contacts", d["contact_id"]), ("companies", company), ("deals", deal))))
    with pytest.raises(ApprovalError, match="changed"):
        approve(hubspot, store, d["id"], subject="Mine", message="Edited", who="mia")
    now = store.draft(d["id"])
    assert now["status"] == "pending" and why in now["problem"] and now["subject"] == "Mine"
    assert not fake.records.get("tasks")


def test_an_older_enquiry_sent_again_is_still_known(hubspot, fake, store):
    pipeline = LeadPipeline(hubspot, Qualifier(None, "m"), pipeline="default", store=store,
                            sleep=lambda _: None)
    first, second = (Lead(email="ana@acme.example.com", message=m) for m in ("One", "Two"))
    pipeline.process(first)
    pipeline.process(second)
    notes = len(fake.records["notes"])
    assert pipeline.process(first).already_processed
    assert len(fake.records["notes"]) == notes


# Replies to new enquiries

HOT = DEMO_LEADS[0]


def lead_pipeline(hubspot, store, claude=None):
    return LeadPipeline(hubspot, Qualifier(None, "m"), pipeline="default", store=store,
                        sleep=lambda _: None, replier=Replier(claude, "m", store, Budget(store, 5)))


def test_promising_enquiry_gets_a_reply_to_approve(hubspot, fake, store):
    company = hubspot.create("companies", {"domain": HOT.company_domain, "name": "N",
                                           "hubspot_owner_id": "77"})
    r = lead_pipeline(hubspot, store).process(HOT)
    (d,) = store.drafts(waiting=True)
    assert r.reply_drafted and d["kind"] == "reply" and d["enquiry"] == HOT.message
    assert d["message"].startswith("Hi Thandi,") and not fake.records.get("tasks")
    task_id = approve(hubspot, store, d["id"], subject="Hello", message="Yes <b>", who="mia")
    props = fake.records["tasks"][task_id]["properties"]
    assert props["hs_task_subject"] == "Reply to Northwind Logistics"
    assert props["hubspot_owner_id"] == "77" and "Yes &lt;b&gt;" in props["hs_task_body"]
    for kind, i in (("contacts", r.contact_id), ("companies", company["id"]),
                    ("deals", r.deal_id)):
        assert ("tasks", task_id, kind, i) in fake.links
    assert fake.records["deals"][r.deal_id]["properties"]["hubspot_owner_id"] == "77"


def test_cold_enquiry_gets_no_reply_draft(hubspot, store):
    assert not lead_pipeline(hubspot, store).process(DEMO_LEADS[2]).reply_drafted
    assert store.drafts(waiting=True) == []


def test_second_enquiry_joins_the_open_deal_and_keeps_the_higher_score(hubspot, fake, store):
    pipeline = lead_pipeline(hubspot, store)
    first = pipeline.process(HOT)
    deals = len(fake.records["deals"])
    second = pipeline.process(Lead(email=HOT.email, message="Thanks, bye"))
    assert second.qualification.tier == "cold" and second.kept_score == first.qualification.score
    assert second.deal_id == first.deal_id and not second.deal_created
    assert len(fake.records["deals"]) == deals and len(store.drafts(waiting=True)) == 2
    contact = fake.records["contacts"][first.contact_id]["properties"]
    assert contact["ai_lead_tier"] == "hot"
    fake.records["deals"][first.deal_id]["properties"]["hs_is_closed"] = "true"
    third = pipeline.process(Lead(email=HOT.email, message="Bye again"))
    assert third.deal_id is None and contact["ai_lead_tier"] == "cold"


def test_each_reply_gets_its_own_task_once(hubspot, fake, store):
    pipeline = lead_pipeline(hubspot, store)
    for message in (HOT.message, "We need a quote and a demo"):  # no company: a private address
        pipeline.process(Lead(email="ana@gmail.com", job_title="Director", message=message))
    real, drafts = hubspot.create, store.drafts(waiting=True)
    assert len(drafts) == 2

    def lost_answer(*a, **k):
        real(*a, **k)
        raise HubSpotError(0, "connection failed")

    for d in drafts:
        text = {"subject": d["subject"], "message": d["message"], "who": "mia"}
        hubspot.create = lost_answer
        with pytest.raises(ApprovalError, match="hubspot"):
            approve(hubspot, store, d["id"], **text)
        hubspot.create = real
        approve(hubspot, store, d["id"], **text)
    assert len(fake.records["tasks"]) == 2


@pytest.mark.parametrize(("kind", "change", "why"), [
    ("contacts", {"notes_last_contacted": "2099-01-01T00:00:00Z"}, "already contacted"),
    ("deals", {"hs_is_closed": "true"}, "closed or removed"), ("contacts", None, "was removed")])
def test_reply_is_stopped_when_it_is_no_longer_needed(hubspot, fake, store, kind, change, why):
    r = lead_pipeline(hubspot, store).process(HOT)
    (d,) = store.drafts(waiting=True)
    i = r.contact_id if kind == "contacts" else r.deal_id
    if change:
        fake.records[kind][i]["properties"].update(change)
    else:
        del fake.records[kind][i]
    with pytest.raises(ApprovalError, match="changed"):
        approve(hubspot, store, d["id"], subject="Hello", message="Yes", who="mia")
    assert why in store.draft(d["id"])["problem"]


def test_claude_writes_the_reply_without_contact_details(hubspot, store):
    claude = ScriptedClaude([LOOK_UP[1]], [tool("submit_draft", GOOD)])
    lead_pipeline(hubspot, store, claude).process(HOT)
    (d,) = store.drafts(waiting=True)
    assert d["source"] == "claude" and d["sources"] == ["food-order-portal"]
    sent = str(claude.requests)
    assert HOT.email not in sent and "Thandi" not in sent and HOT.message in sent
    assert [t["name"] for t in claude.requests[0]["tools"]] == [
        "search_case_studies", "submit_draft"]


def test_failed_reply_by_claude_falls_back_to_the_template(hubspot, store):
    r = lead_pipeline(hubspot, store, ScriptedClaude("refusal")).process(HOT)
    (d,) = store.drafts(waiting=True)
    assert r.reply_drafted and d["source"] == "rules"
    assert [f["kind"] for f in store.failures(NOW - timedelta(days=1))] == ["draft a reply"]


def test_a_database_from_before_replies_still_works(tmp_path):
    from hubspot_lead_demo import store as module
    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    for statement in module.SCHEMA:
        old.execute(statement)
    old.execute("""CREATE UNIQUE INDEX one_open_draft ON drafts (company_id)
        WHERE status IN ('pending', 'approving')""")
    old.execute("""INSERT INTO drafts VALUES ('a', '2026-01-01', '2026-01-01', 'pending', 'c', 'C',
        'p', 'e', '', 200, 'rules', 'r', '[]', 's', 'm', '["s", "m"]', '', '', '')""")
    old.commit()
    old.close()
    for _ in range(2):  # starting again must change nothing
        (d,) = Store(path).drafts(waiting=True)
        assert (d["id"], d["kind"], d["enquiry"]) == ("a", "reconnect", "")


def test_deleted_draft_lets_the_account_be_found_again(queued, hubspot, store):
    d = queued[0]
    assert store.delete(d["id"]) and not store.delete(d["id"])
    report = Reactivator(hubspot, None, "m", now=NOW, store=store).run(queue=True)
    assert [s.account.name for s in report.suggestions] == [d["company_name"]]


# Pages

SETTINGS = Settings(admin_password="correct horse battery", simulated=True)


def signed_in(app, password=SETTINGS.admin_password, name="admin"):
    web = TestClient(app)
    web.post("/sign-in", data={"name": name, "password": password})
    return web


@pytest.fixture
def web(tmp_path):
    from dataclasses import replace
    settings = replace(SETTINGS, database_url=str(tmp_path / "web.db"))
    return signed_in(build_service(settings, use_ai=False))


def token(web):
    return re.search(r'name="token" value="(\w+)"', web.get("/drafts").text)[1]


PATHS = ("/", "/score", "/drafts", "/results", "/monitoring", "/settings", "/account")


def test_pages_need_the_password(web, monkeypatch):
    monkeypatch.setattr("hubspot_lead_demo.web.WRONG_PASSWORD_WAIT", 0)
    other = TestClient(web.app, follow_redirects=False)
    assert other.post("/sign-in", data={"name": "x", "password": "no"}).status_code == 401
    for path in PATHS:
        assert web.get(path).status_code == 200
        assert other.get(path).headers["location"] == "/sign-in"
    assert other.post("/find").headers["location"] == "/sign-in"


def test_session_cookie_cannot_be_changed_or_outlive_its_time(web, monkeypatch):
    name, until, signature = web.cookies["demo_session"].split(".")
    other = TestClient(web.app, follow_redirects=False)
    for value in (f"Ym9i.{until}.{signature}", f"{name}.{int(until) + 1}.{signature}", "a.b.c"):
        assert other.get("/", headers={"Cookie": f"demo_session={value}"}).status_code == 303
    monkeypatch.setattr("hubspot_lead_demo.web.time.time", lambda: int(until) + 1)
    assert web.get("/", follow_redirects=False).status_code == 303


def test_session_cookie_is_https_only_behind_a_proxy(web):
    answer = web.post("/sign-in", data={"name": " Admin ", "password": SETTINGS.admin_password},
                      headers={"X-Forwarded-Proto": "https"}, follow_redirects=False)
    cookie = answer.headers["set-cookie"]
    assert "Secure" in cookie and "HttpOnly" in cookie and "SameSite=lax" in cookie


def test_no_configured_password_lets_nobody_in(hubspot, tmp_path, monkeypatch):
    monkeypatch.setattr("hubspot_lead_demo.web.WRONG_PASSWORD_WAIT", 0)
    settings, store = Settings(), Store(str(tmp_path / "x.db"))
    app = create_app(settings, None, store)
    app.include_router(create_router(settings, store, hubspot, None, lambda: None))
    web = signed_in(app, password="")
    assert web.get("/", follow_redirects=False).status_code == 303


def test_scoring_page(web):
    t = token(web)
    form = {"token": t, "email": "Ann@shop.example.com", "job_title": "Owner",
            "message": "Budget is approved, we need a quote <b>this month</b>"}
    page = web.post("/score", data=form).text
    assert "9 x 4 = 36" in page and "82" in page and "Hot" in page and "created" in page
    assert "<b>this month" not in page
    again = web.post("/score", data=form).text
    assert "Already scored" in again and "9 x 4 = 36" in again and "82" in again
    assert "Check the email" in web.post("/score", data={**form, "email": "nope"}).text
    assert "address is personal" in web.post("/score", data={**form, "email": "a@gmail.com"}).text
    assert web.post("/score", data={**form, "token": ""}).status_code == 403
    assert "essay" in web.get("/score?example=2").text
    assert web.get("/score?example=-9").status_code == 200


def test_examples_are_accepted_and_a_refused_address_says_so(web):
    form = {"token": token(web), "job_title": "", "message": "We need a quote"}
    for _, email, *_ in EXAMPLES:
        assert "created" in web.post("/score", data={**form, "email": email}).text
    page = web.post("/score", data={**form, "email": "ann@shop.example"}).text
    assert "HubSpot refused these details" in page and "safe to try again" not in page


def test_overlapping_searches_draft_each_account_once(web, monkeypatch):
    written = []

    def slow(account, library):
        time.sleep(0.1)
        written.append(account.name)
        return Draft(**GOOD)

    monkeypatch.setattr("hubspot_lead_demo.reactivation.draft_with_rules", slow)
    form = {"token": token(web)}
    with ThreadPoolExecutor(2) as pool:
        pages = [a.text for a in pool.map(lambda _: web.post("/find", data=form), range(2))]
    assert len(written) == 2
    assert sum("New drafts are ready" in p for p in pages) == 1
    assert sum("drafts below are waiting" in p for p in pages) == 1


def test_charts_match_the_tables(web, monkeypatch, tmp_path):
    page = web.get("/results").text
    assert "Scores by Claude" in page and "24 of 24 dots" in page and "8 of 24 dots" in page
    assert page.count('data-tip="') == 2 * 24 + 2 * 3
    monkeypatch.setattr("hubspot_lead_demo.evaluate.CLAUDE_RUN", tmp_path / "none.json")
    page = web.get("/results").text
    assert "Scores by Claude" not in page and page.count('data-tip="') == 24 + 3
    assert 'class="card chart"' not in web.get("/monitoring").text
    t = token(web)
    draft = re.search(r'action="/drafts/(\w+)"', web.post("/find", data={"token": t}).text)[1]
    assert "Nobody has decided" in web.get("/monitoring").text
    web.post(f"/drafts/{draft}", data={"token": t, "action": "reject"})
    page = web.get("/monitoring").text
    assert "Rules, Claude off: 2" in page and "Rejected: 1 of 1" in page


def test_daily_runs_add_up(store):
    for source, error in (("claude", ""), ("rules", "no credit"), ("rules", "")):
        store.record("score", "x", source, Usage(cost_usd=0.5, error=error))
    (day,) = store.daily(datetime.now(UTC) - timedelta(days=1))
    assert (day["by_claude"], day["failed"], day["claude_off"], day["cost_usd"]) == (1, 1, 1, 1.5)


@pytest.mark.parametrize(("value", "top"), [(0, 1), (0.0061, 0.01), (0.02, 0.02), (3, 4), (5, 10)])
def test_axis_ends_on_a_round_number(value, top):
    assert nice_top(value) == top


def test_results_page_never_invents_numbers_for_claude(web, monkeypatch, tmp_path):
    run = tmp_path / "run.json"
    monkeypatch.setattr("hubspot_lead_demo.evaluate.CLAUDE_RUN", run)
    page = web.get("/results").text
    assert "8 of 24" in page and "has not been measured" in page and "<th>Claude" not in page

    def parse(**_):
        return SimpleNamespace(stop_reason="end_turn", model="claude-opus-5-6",
                               usage=SimpleNamespace(input_tokens=1000, output_tokens=100),
                               parsed_output=Assessment(fit=0, intent=0, urgency=0, summary="s",
                                                        next_step="n"))

    claude = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(parse=parse)))
    score_leads(claude, "claude-opus-5-6")
    page = web.get("/results").text
    assert "10 of 24" in page and "$0.0060" in page and "<th>Claude" in page


def test_sign_out_ends_the_visit(web):
    assert 'action="/sign-out"' in web.get("/").text
    assert "Open the demo" in web.post("/sign-out").text
    assert web.get("/drafts", follow_redirects=False).headers["location"] == "/sign-in"


def test_forms_need_the_token(web):
    assert web.post("/find", data={"token": "x"}).status_code == 403
    assert web.post("/reset").status_code == 403


def test_the_whole_visit(web):
    t = token(web)
    page = web.post("/find", data={"token": t}).text
    assert "Harbour Foods" in page and "Ridgeway College" in page and "Simulated HubSpot" in page
    assert "food-order-portal" in page and "college-enquiry-assistant" in page
    first, second = re.findall(r'action="/drafts/(\w+)"', page)
    page = web.post(f"/drafts/{first}", data={
        "token": t, "action": "approve", "subject": "Hi", "message": "a\r\nb"}).text
    assert "no email left this demo" in page and "approved" in page
    page = web.post(f"/drafts/{second}", data={"token": t, "action": "reject"}).text
    assert "No messages are waiting" in page and "No replies are waiting" in page
    page = web.post("/find", data={"token": t}).text
    assert "The search worked" in page and "Start the demo again at the end" in page
    assert "<b>Harbour Foods</b> already has a recent reconnect task." in page
    assert "<b>Ridgeway College</b> had a draft rejected recently." in page
    assert "left alone</h2>" not in web.get("/drafts").text
    page = web.get("/monitoring").text
    assert "draft a message" in page and "a template" in page
    web.post("/reset", data={"token": t})
    assert "Harbour Foods" in web.post("/find", data={"token": t}).text


def test_deleting_the_task_lets_an_account_be_found_again(hubspot, fake, store):
    def search():
        return Reactivator(hubspot, None, "m", now=NOW, store=store).run(queue=True)

    search()
    for draft in store.drafts(waiting=True):
        approve(hubspot, store, draft["id"], subject="Hi", message="a", who="mia")
    assert {s.why for s in search().skipped} == {"already has a recent reconnect task"}
    gone = next(d["task_id"] for d in store.drafts(waiting=False)
                if d["company_name"] == "Harbour Foods")
    del fake.records["tasks"][gone]
    fake.links = {link for link in fake.links if gone not in link}
    report = search()
    assert [s.account.name for s in report.suggestions if s.queued] == ["Harbour Foods"]
    assert [s.name for s in report.skipped] == ["Ridgeway College"]


def test_unedited_approval_counts_as_is(web):
    import html
    t = token(web)
    page = web.post("/find", data={"token": t}).text
    draft = re.search(r'action="/drafts/(\w+)"', page)[1]
    subject = html.unescape(re.search(r'name="subject"[^>]*value="([^"]*)"', page)[1])
    # A browser drops the first line break of a textarea and sends the others as CRLF.
    message = html.unescape(re.search(r"<textarea[^>]*>\n(.*?)</textarea>", page, re.S)[1])
    web.post(f"/drafts/{draft}", data={
        "token": t, "action": "approve", "subject": subject,
        "message": message.replace("\n", "\r\n")})
    row = re.search(r"<td[^>]*>a template</td><td[^>]*>(\d)</td><td[^>]*>(\d)</td>",
                    web.get("/monitoring").text)
    assert row.groups() == ("1", "0")


def test_save_and_delete_on_the_page(web):
    t = token(web)
    page = web.post("/find", data={"token": t}).text
    path = re.search(r'action="(/drafts/\w+)"', page)[1]
    form = {"token": t, "subject": "Mine", "message": "One\r\nTwo"}
    page = web.post(path, data={**form, "action": "save"}).text
    assert "Your changes are saved" in page and 'value="Mine"' in page and "\nOne\nTwo<" in page
    assert "be empty" in web.post(path, data={**form, "message": " ", "action": "save"}).text
    page = web.post(path, data={"token": t, "action": "delete"}).text
    assert "Deleted." in page and path not in page
    assert "already handled" in web.post(path, data={**form, "action": "save"}).text
    assert "New drafts are ready" in web.post("/find", data={"token": t}).text


def test_page_escapes_text_and_ignores_words_in_the_address(web):
    page = web.get("/drafts?problem=<script>alert(1)</script>")
    assert "alert(1)" not in page.text
    assert "default-src 'none'" in page.headers["Content-Security-Policy"]


def test_hubspot_failure_is_shown_kindly(hubspot, fake, tmp_path):
    store = Store(str(tmp_path / "y.db"))
    app = create_app(SETTINGS, None, store)
    app.include_router(create_router(SETTINGS, store, hubspot, None,
                                     lambda: Reactivator(hubspot, None, "m", store=store)))
    web = signed_in(app)
    t = token(web)
    fake.fail_next = [httpx.Response(401, json={"message": "secret detail"})]
    page = web.post("/find", data={"token": t}).text
    assert "did not answer properly" in page and "secret detail" not in page


def test_health_reports_a_dead_database(web, monkeypatch):
    assert web.get("/healthz").status_code == 200
    monkeypatch.setattr(Store, "check", lambda self: 1 / 0)
    assert web.get("/healthz").status_code == 503


def test_hosted_service_refuses_unsafe_settings(monkeypatch):
    for name in ("DATABASE_URL", "ADMIN_PASSWORD", "HUBSPOT_ACCESS_TOKEN", "SIMULATED"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(RuntimeError, match="DATABASE_URL.*ADMIN_PASSWORD.*HUBSPOT"):
        server.create()


# Evaluation, search and commands

def test_evaluation_counts_a_failed_claude_as_wrong_and_stops():
    def parse(**_):
        raise no_credit()

    broken = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(parse=parse)))
    result = score_leads(broken, "m")
    assert "no credit" in result.lines[0] and len(result.mistakes) == 2
    assert "Stopped" in write_drafts(ScriptedClaude(no_credit()), "m").lines[0]


def test_evaluation_of_drafts():
    class Smart(ScriptedClaude):
        def create(self, **request):
            account = json.loads(request["messages"][0]["content"])["company"]
            source = {"Eval Foods": "food-order-portal",
                      "Eval College": "college-enquiry-assistant",
                      "Eval Freight": "freight-quoting"}.get(account)
            searched = len(request["messages"]) > 1
            self.answers = [[tool("submit_draft", {
                **GOOD, "sources": [source] if source else []})] if searched
                else [tool("search_case_studies", {"query": source or "shop"})]]
            return super().create(**request)

    lines = write_drafts(Smart([]), "claude-opus-5-6").lines
    assert any("passed the checks: 4 of 4" in line for line in lines)
    assert any("rightly none: 4 of 4" in line for line in lines)


def test_search_ranks_and_can_find_nothing():
    library = Library()
    assert library.search("college admissions chatbot")[0].id == "college-enquiry-assistant"
    assert library.search("zebra") == []


def test_evaluate_command(capsys, tmp_path):
    out = tmp_path / "r.txt"
    assert main(["--no-ai", "evaluate", "--output", str(out)]) == 0
    assert "right tier" in out.read_text() and "Claude was not measured" in capsys.readouterr().out


def test_check_command_says_what_is_missing(monkeypatch, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("HUBSPOT_ACCESS_TOKEN", raising=False)
    assert main(["--no-ai", "check"]) == 1
    out = capsys.readouterr().out
    assert "HUBSPOT_ACCESS_TOKEN" in out and "ok       Database" in out


def test_env_file_does_not_override(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_text("\ufeffA_TEST=file\n# no\nB_TEST='x=y'\nC_TEST=\n", encoding="utf-8")
    monkeypatch.setenv("A_TEST", "shell")
    monkeypatch.setenv("B_TEST", "gone")
    monkeypatch.delenv("B_TEST")
    load_env_file(path)
    assert (os.environ["A_TEST"], os.environ["B_TEST"]) == ("shell", "x=y")
    assert "C_TEST" not in os.environ
    del os.environ["B_TEST"]


def test_reply_on_the_pages(web):
    t = token(web)
    form = {"token": t, "email": HOT.email, "first_name": "Thandi",
            "job_title": HOT.job_title, "message": HOT.message}
    assert "Review the reply" in web.post("/score", data=form).text
    page = web.get("/drafts").text
    assert "They wrote" in page and HOT.message in page and "Hi Thandi," in page
    path = re.search(r'action="(/drafts/\w+)"', page)[1]
    page = web.post(path, data={"token": t, "action": "reject",
                                "reason": "Wrong tone or wording"}).text
    assert "Nobody has answered this enquiry" in page
    assert "rejected: wrong tone or wording" in page
    page = web.get("/monitoring").text
    assert "Why drafts were rejected" in page and "Wrong tone or wording" in page


def test_unknown_reject_reason_is_not_kept(web):
    t = token(web)
    page = web.post("/find", data={"token": t}).text
    path = re.search(r'action="(/drafts/\w+)"', page)[1]
    web.post(path, data={"token": t, "action": "reject", "reason": "my own words"})
    page = web.get("/monitoring").text
    assert "No reason given" in page and "my own words" not in page


def test_evaluation_of_replies():
    claude = ScriptedClaude([tool("submit_draft", {**GOOD, "sources": []})])
    assert "replies that passed the checks: 4 of 4" in write_replies(claude, "m").lines
    assert "Stopped" in write_replies(ScriptedClaude("refusal"), "m").lines[0]


def test_search_says_when_more_accounts_are_quiet(web, monkeypatch):
    monkeypatch.setattr("hubspot_lead_demo.web.PER_CLICK", 1)
    form = {"token": token(web)}
    assert "More accounts are quiet" in web.post("/find", data=form).text
    assert "More accounts are quiet" not in web.post("/find", data=form).text
