"""Emailing an approved draft. The mail service is simulated here, so no email leaves the tests."""
# ruff: noqa: F811 - pytest passes the imported fixtures by name

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from test_agent_and_pages import (  # noqa: F401
    HOT,
    NOW,
    SETTINGS,
    fake,
    hubspot,
    lead_pipeline,
    queued,
    signed_in,
    store,
    token,
)
from test_people_and_alerts import Mail

from hubspot_lead_demo.app import create_app
from hubspot_lead_demo.cli import check
from hubspot_lead_demo.handover import ApprovalError, approve
from hubspot_lead_demo.hubspot import HubSpotError
from hubspot_lead_demo.outbox import OPT_OUT, Outbox
from hubspot_lead_demo.reactivation import Reactivator
from hubspot_lead_demo.store import stamp
from hubspot_lead_demo.web import create_router

LIVE = replace(SETTINGS, simulated=False, resend_api_key="re_x", email_from="Ann <ann@crm.co.uk>",
               email_reply_to="sales@crm.co.uk")


@pytest.fixture
def mail():
    return Mail()


@pytest.fixture
def press(hubspot, store, mail, fake):
    """Approves a draft to an address that looks real."""
    def go(d, *, to="thandi@harbour.co.za", message="Edited", who="mia", settings=LIVE):
        fake.records["contacts"][d["contact_id"]]["properties"]["email"] = to
        with store._connect() as run:
            run("UPDATE drafts SET contact_email = ? WHERE id = ?", to, d["id"])
        return approve(hubspot, store, d["id"], subject="New", message=message, who=who,
                       outbox=Outbox(settings, transport=mail.transport))
    return go


def test_approval_emails_the_customer_once_and_records_it(queued, store, fake, mail, press):
    d = queued[0]
    task_id = press(d)
    task = fake.records["tasks"][task_id]["properties"]
    (request, body), = mail.sent
    assert (body["to"], body["from"], body["reply_to"], body["subject"]) == (
        ["thandi@harbour.co.za"], LIVE.email_from, LIVE.email_reply_to, "New")
    assert body["text"] == f"Edited\n\nAnn\n\n{OPT_OUT}"
    assert d["id"] in request.headers["idempotency-key"]
    assert task["hs_task_status"] == "COMPLETED" and "approved by mia" in task["hs_task_body"]
    assert "Sent by email on" in task["hs_task_body"] and "Edited" in task["hs_task_body"]
    with pytest.raises(ApprovalError, match="handled"):
        press(d)
    assert len(mail.sent) == 1 and store.draft(d["id"])["mail_id"] == "x"


def test_a_sent_account_stays_out_of_the_search_without_its_task(
        queued, hubspot, store, fake, press):
    task_id = press(queued[0])
    del fake.records["tasks"][task_id]
    report = Reactivator(hubspot, None, "m", now=NOW, store=store).run(queue=True)
    assert any("got an email" in s.why for s in report.skipped)


def test_a_reply_goes_out_without_the_opt_out_line(hubspot, store, mail, press):
    lead_pipeline(hubspot, store).process(HOT)
    press(store.drafts(waiting=True)[0])
    assert mail.sent[0][1]["text"] == "Edited\n\nAnn"


@pytest.mark.parametrize("kind", ["reply", "reconnect"])
def test_nobody_who_unsubscribed_gets_an_email(
        kind, hubspot, store, fake, mail, press):
    if kind == "reply":
        lead_pipeline(hubspot, store).process(HOT)
    else:
        Reactivator(hubspot, None, "m", now=NOW, store=store).run(queue=True)
    d = store.drafts(waiting=True)[0]
    fake.records["contacts"][d["contact_id"]]["properties"]["hs_email_optout"] = "true"
    with pytest.raises(ApprovalError, match="changed"):
        press(d)
    assert not mail.sent and "unsubscribed" in store.draft(d["id"])["problem"]


@pytest.mark.parametrize("status", [401, 422, 429])
def test_a_refused_email_keeps_the_draft_and_can_be_changed(
        status, queued, store, fake, mail, press):
    d, mail.status = queued[0], status
    with pytest.raises(ApprovalError, match="mail"):
        press(d)
    now = store.draft(d["id"])
    assert now["status"] == "pending" and str(status) in now["problem"]
    assert not fake.records.get("tasks") and store.edit(d["id"], "a", "b")
    mail.status = 200
    assert press(d, message="Other")
    assert mail.sent[-1][1]["text"].startswith("Other")


def test_an_unclear_answer_is_repeated_with_the_same_key_and_text(
        queued, store, mail, press):
    d, mail.status = queued[0], 500
    with pytest.raises(ApprovalError, match="unclear"):
        press(d)
    assert not store.edit(d["id"], "a", "b") and not store.delete(d["id"])
    mail.status = 401  # says nothing about the first try
    with pytest.raises(ApprovalError, match="unclear"):
        press(d)
    mail.status = 200
    press(d, message="Something else")
    first, *rest = [(r.headers["idempotency-key"], body) for r, body in mail.sent]
    assert rest == [first, first]


def test_an_unclear_answer_is_not_repeated_when_the_key_is_forgotten(
        queued, store, mail, press):
    d, mail.status = queued[0], 500
    with pytest.raises(ApprovalError, match="unclear"):
        press(d)
    with store._connect() as run:
        run("UPDATE drafts SET send_started = ?", stamp(datetime.now(UTC) - timedelta(hours=24)))
    mail.status = 200
    with pytest.raises(ApprovalError, match="too-late"):
        press(d)
    assert len(mail.sent) == 1 and store.reject(d["id"], "mia")


def test_hubspot_failing_after_the_email_only_repeats_the_record(
        queued, hubspot, store, fake, mail, press):
    d, real = queued[0], hubspot.create

    def lost_answer(*a, **k):
        real(*a, **k)
        raise HubSpotError(0, "connection failed")

    hubspot.create = lost_answer
    with pytest.raises(ApprovalError, match="unrecorded"):
        press(d)
    hubspot.create = real
    assert not store.reject(d["id"], "x") and not store.delete(d["id"])
    task_id = press(d, who="sam")
    assert len(mail.sent) == 1 and list(fake.records["tasks"]) == [task_id]
    assert store.draft(d["id"])["decided_by"] == "mia"


def test_an_open_task_stops_the_email(queued, hubspot, store, mail, press):
    from hubspot_lead_demo.handover import create_task
    create_task(hubspot, queued[0])
    with pytest.raises(ApprovalError, match="changed"):
        press(queued[0])
    assert not mail.sent


def test_made_up_addresses_get_no_email(queued, store, fake, mail, press):
    task_id = press(queued[0], to="ana@shop.example.com")
    assert not mail.sent
    assert "made-up test address" in fake.records["tasks"][task_id]["properties"]["hs_task_body"]


def test_the_demo_never_sends_even_with_every_setting(store, hubspot, mail):
    settings = replace(LIVE, simulated=True)
    Reactivator(hubspot, None, "m", now=NOW, store=store).run(queue=True)
    app = create_app(settings, None, store)
    # Simulated HubSpot alone is enough, whatever outbox comes along.
    app.include_router(create_router(
        settings, store, hubspot, None, lambda: None, reset=lambda: None,
        outbox=Outbox(LIVE, transport=mail.transport)))
    pages = signed_in(app)
    d = store.drafts(waiting=True)[0]
    shown = pages.get("/drafts").text
    assert "Approve and send (simulated)" in shown and "sending is simulated" in shown
    page = pages.post(f"/drafts/{d['id']}", data={
        "token": token(pages), "action": "approve", "subject": "S", "message": "M"}).text
    assert "no email left this demo" in page and not mail.sent


@pytest.mark.parametrize(("settings", "button", "start"), [
    (LIVE, "Approve and send<", "Emails an approved draft"),
    (replace(LIVE, email_reply_to=""), "Approve and save task<", "as a HubSpot task")])
def test_pages_say_what_approval_does(
        settings, button, start, queued, store, hubspot, mail):
    app = create_app(settings, None, store)
    app.include_router(create_router(settings, store, hubspot, None, lambda: None,
                                     outbox=Outbox(settings, transport=mail.transport)))
    pages = signed_in(app)
    assert button in pages.get("/drafts").text and start in pages.get("/").text
    mail.status = 500
    with store._connect() as run:
        run("UPDATE drafts SET send_started = ?", stamp())
    shown = pages.get("/drafts").text
    assert "Try sending again" in shown and " readonly" in shown and "Yes, delete it" not in shown
    with store._connect() as run:
        run("UPDATE drafts SET sent_at = ?, mail_id = 'x'", stamp())
    shown = pages.get("/drafts").text
    assert "Save the record in HubSpot" in shown and "Yes, reject it" not in shown


def test_old_maybe_sent_drafts_keep_the_account_out(queued, store):
    with store._connect() as run:
        run("UPDATE drafts SET updated_at = ?, send_started = 'x' WHERE id = ?",
            stamp(datetime.now(UTC) - timedelta(days=100)), queued[0]["id"])
    store.clear_old(90)
    left = store.draft(queued[0]["id"])
    assert left["status"] == "rejected" and left["contact_email"] == ""


def test_no_connection_means_nothing_was_sent(queued, press, mail, store):
    mail.status = 0
    with pytest.raises(ApprovalError, match="mail"):
        press(queued[0])
    mail.transport = httpx.MockTransport(lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("x")))
    with pytest.raises(ApprovalError, match="unclear"):
        press(queued[0])


def test_check_names_a_missing_mail_setting(tmp_path, capsys):
    check(replace(LIVE, email_reply_to="", database_url=str(tmp_path / "c.db")), False)
    assert "EMAIL_REPLY_TO is not set" in capsys.readouterr().out
