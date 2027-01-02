"""Sign-ins with roles, deleting old drafts, and alerts. No real email is sent here."""

import json
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from test_agent_and_pages import (  # noqa: F401 - fixtures
    HOT,
    NOW,
    SETTINGS,
    fake,
    hubspot,
    signed_in,
    store,
    token,
    web,
)

from hubspot_lead_demo.alerts import KINDS, Alerts, Choices
from hubspot_lead_demo.app import build_service, create_app
from hubspot_lead_demo.budget import Budget
from hubspot_lead_demo.claude import Usage
from hubspot_lead_demo.handover import approve
from hubspot_lead_demo.people import People, hash_password
from hubspot_lead_demo.reactivation import Reactivator
from hubspot_lead_demo.store import stamp

PASSWORD = "a long first password"


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    monkeypatch.setattr("hubspot_lead_demo.web.WRONG_PASSWORD_WAIT", 0)


def add(web, role, name="Mia"):  # noqa: F811
    page = web.post("/settings/people", data={"token": token(web), "name": name, "role": role,
                                              "password": PASSWORD}).text
    assert "Added." in page
    path = re.findall(r'action="(/settings/people/\w+)"', page)[-1]
    return signed_in(web.app, PASSWORD, name), path


def own_token(web):  # noqa: F811
    return re.search(r'name="token" value="(\w+)"', web.get("/account").text)[1]


# People

def test_viewer_can_look_but_not_change(web):  # noqa: F811
    web.post("/find", data={"token": token(web)})
    viewer, _ = add(web, "viewer")
    page = viewer.get("/drafts").text
    assert "Harbour Foods" in page and "signed in as a viewer" in page and "mia" in page.lower()
    assert "<textarea" not in page and "Find quiet accounts</button>" not in page
    assert "Score enquiry</button>" not in viewer.get("/score").text
    assert 'href="/settings"' not in page and viewer.get("/settings").status_code == 403
    draft = re.search(r'action="(/drafts/\w+)"', web.get("/drafts").text)[1]
    form = {"token": own_token(viewer), "email": "ann@shop.example.com", "message": "Hi",
            "action": "approve", "subject": "S"}
    for path in ("/score", "/find", "/reset", draft, "/settings/people", "/settings/alerts",
                 "/settings/drafts", "/settings/test"):
        assert viewer.post(path, data=form).status_code == 403, path
    assert "approved" not in web.get("/drafts").text


def test_reviewer_decides_but_does_not_manage(web):  # noqa: F811
    reviewer, _ = add(web, "reviewer")
    form = {"token": own_token(reviewer)}
    page = reviewer.post("/find", data=form).text
    draft = re.search(r'action="(/drafts/\w+)"', page)[1]
    page = reviewer.post(draft, data={**form, "action": "approve", "subject": "S",
                                      "message": "M"}).text
    assert "no email left this demo" in page and ">Mia</td>" in page
    assert "Start the demo again</button>" not in page
    for path in ("/reset", "/settings/people", "/settings/alerts", "/settings/drafts"):
        assert reviewer.post(path, data=form).status_code == 403
    assert reviewer.get("/settings").status_code == 403


def test_role_and_removal_count_at_once(web):  # noqa: F811
    person, path = add(web, "viewer")
    form = {"token": token(web)}
    web.post(path, data={**form, "action": "role", "role": "admin"})
    assert person.get("/settings").status_code == 200
    assert web.post(path, data={**form, "action": "role", "role": "king"}).status_code == 400
    assert "Removed." in web.post(path, data={**form, "action": "remove"}).text
    assert person.get("/", follow_redirects=False).status_code == 303
    assert "already removed" in web.post(path, data={**form, "action": "remove"}).text
    assert signed_in(web.app, PASSWORD, "Mia").get("/", follow_redirects=False).status_code == 303


def test_new_password_ends_older_sessions(web):  # noqa: F811
    person, path = add(web, "viewer")
    form = {"token": own_token(person), "password": "my own new password"}
    assert "current password is not right" in person.post(
        "/account", data={**form, "current": "wrong"}).text
    other = signed_in(web.app, PASSWORD, "MIA")
    assert other.get("/").status_code == 200
    assert "password is changed" in person.post("/account", data={**form, "current": PASSWORD}).text
    for old in (other, person):
        assert old.get("/", follow_redirects=False).status_code == 303
    again = signed_in(web.app, "my own new password", "mia")
    web.post(path, data={"token": token(web), "action": "password", "password": PASSWORD})
    assert again.get("/", follow_redirects=False).status_code == 303


def test_people_need_a_free_name_and_a_long_password(web):  # noqa: F811
    add(web, "viewer")
    form = {"token": token(web), "name": "New", "role": "viewer", "password": PASSWORD}
    for change, words in (({"name": " mia "}, "already has that name"),
                          ({"name": "ADMIN"}, "already has that name"),
                          ({"password": "short"}, "12 to 200"), ({"role": "king"}, "choose a role"),
                          ({"name": " "}, "Give a name")):
        assert words in web.post("/settings/people", data={**form, **change}).text
    assert "set on the server" in web.get("/account").text


def test_failed_sign_in_says_where_and_logs_why(web, caplog):  # noqa: F811
    add(web, "viewer")
    assert "can sign in only at <b>testserver</b>" in web.get("/settings").text
    pages = [TestClient(web.app).post("/sign-in", data={"name": name, "password": "wrong-secret"})
             for name in ("mia", "stranger")]
    assert [page.status_code for page in pages] == [401, 401]
    assert pages[0].text == pages[1].text and "site where the person was added" in pages[0].text
    assert "refused: wrong password" in caplog.text
    assert "refused: no such person here" in caplog.text
    for private in ("mia", "stranger", "wrong-secret"):
        assert private not in caplog.text.lower()


def test_one_persons_form_value_does_not_work_for_another(web):  # noqa: F811
    viewer, _ = add(web, "viewer")
    assert web.post("/find", data={"token": own_token(viewer)}).status_code == 403


def test_passwords_are_stored_hashed(store):  # noqa: F811
    people = People(store, "owner password")
    assert store.add_user("Mia", "viewer", hash_password(PASSWORD))
    assert not store.add_user("MIA", "admin", hash_password("x"))
    assert PASSWORD not in str(store.user_named("mia"))
    person = people.sign_in("  MIA", PASSWORD)
    assert person.name == "Mia" and person.may("viewer") and not person.may("reviewer")
    assert people.sign_in("mia", "owner password") is None
    assert people.sign_in("admin", "") is None and People(store, "").sign_in("admin", "") is None
    assert people.sign_in("admin", "owner password").may("admin")
    assert store.session_key() == store.session_key()


# Old drafts

def age(store, days, **where):  # noqa: F811
    (name, value), = where.items()
    at = stamp(datetime.now(UTC) - timedelta(days=days))
    with store._connect() as run:
        run(f"UPDATE drafts SET created_at = ?, updated_at = ? "  # noqa: S608 - our names
            f"WHERE {name} = ?", at, at, value)


def test_old_drafts_go_but_a_decision_still_counts(hubspot, store):  # noqa: F811
    def search():
        return Reactivator(hubspot, None, "m", now=NOW, store=store).run(queue=True)

    search()
    first, second = store.drafts(waiting=True)
    assert store.clear_old(90) == 0
    store.reject(first["id"], "mia", "Something else")
    age(store, 91, id=first["id"])
    age(store, 89, id=second["id"])
    assert store.clear_old(90) == 1 and store.clear_old(90) == 0
    assert store.drafts(waiting=False) == [] and store.decisions(NOW - timedelta(days=400)) == {}
    row = store.draft(first["id"])
    assert first["contact_email"] not in str(row) and first["company_name"] not in str(row)
    assert "mia" not in str(row) and first["message"] not in str(row)
    assert [s.why for s in search().skipped if s.name == first["company_name"]] == [
        "had a draft rejected recently"]
    age(store, 181, id=first["id"])
    store.clear_old(90)
    assert store.draft(first["id"]) is None
    age(store, 91, id=second["id"])
    assert store.clear_old(90) == 1 and store.draft(second["id"]) is None


def test_the_page_shows_the_rule_and_an_admin_can_change_it(web):  # noqa: F811
    assert "deleted 90 days after" in web.get("/drafts").text
    form = {"token": token(web)}
    for bad in ("29", "366", "x", ""):
        assert "between 30 and 365" in web.post("/settings/drafts",
                                                data={**form, "draft_days": bad}).text
    assert "settings are saved" in web.post("/settings/drafts", data={**form,
                                                                      "draft_days": "45"}).text
    assert "deleted 45 days after" in web.get("/drafts").text


# Alerts

class Mail:
    def __init__(self):
        self.sent, self.status = [], 200
        self.transport = httpx.MockTransport(self.answer)

    def answer(self, request):
        self.sent.append((request, json.loads(request.content)))
        if not self.status:
            raise httpx.ConnectError("down")
        return httpx.Response(self.status, json={"id": "x"})

    def subjects(self):
        return [body["subject"].partition(": ")[2] for _, body in self.sent]


MAIL = replace(SETTINGS, resend_api_key="re_secret", alert_from="Demo <alerts@example.com>",
               alert_emails="ops@example.com, sales@example.com", site_url="https://demo.example.com")


@pytest.fixture
def mail():
    return Mail()


@pytest.fixture
def alerts(store, mail):  # noqa: F811
    return Alerts(MAIL, store, transport=mail.transport)


def test_an_alert_is_sent_once_per_gap(alerts, mail, store):  # noqa: F811
    for _ in range(3):
        alerts.claude_failed("HTTP 500")
    (request, body), = mail.sent
    assert body["to"] == ["ops@example.com", "sales@example.com"]
    assert "HTTP 500" in body["text"] and "https://demo.example.com/monitoring" in body["text"]
    assert request.headers["authorization"] == "Bearer re_secret"
    with store._connect() as run:
        run("UPDATE alert_times SET at = ?", stamp(datetime.now(UTC) - timedelta(hours=7)))
    alerts.claude_failed("HTTP 500")
    assert len(mail.sent) == 2 and len(store.latest_alerts()) == 2


@pytest.mark.parametrize("status", [0, 401, 500])
def test_a_failed_email_is_logged_and_tried_again(alerts, mail, store, status):  # noqa: F811
    mail.status = status
    alerts.claude_failed("HTTP 500")
    assert "mail service" in store.latest_alerts()[0]["problem"]
    mail.status = 200
    alerts.claude_failed("HTTP 500")
    assert sorted(a["problem"] for a in store.latest_alerts())[0] == ""


def test_alert_trouble_never_stops_the_work(alerts, store, monkeypatch):  # noqa: F811
    monkeypatch.setattr(type(store), "claim_alert", lambda *_: 1 / 0)
    Budget(store, 1, alerts).record("score", "x", False, Usage(error="HTTP 500"))


def test_spending_alerts(alerts, mail, store):  # noqa: F811
    budget = Budget(store, 1, alerts)
    for cost in (0.5, 0.35, 0.05):
        budget.record("score", "x", True, Usage(cost_usd=cost))
    assert mail.subjects() == ["Spending on Claude is close to the daily limit"]
    budget.record("score", "x", True, Usage(cost_usd=0.2))
    usage = Usage()
    assert not budget.allows(usage)
    budget.record("score", "x", False, usage)
    assert mail.subjects()[1:] == ["The daily limit for Claude is reached"]


def test_unticked_alerts_and_no_recipients_send_nothing(alerts, mail):
    alerts.save(Choices(recipients=["a@example.com"], kinds=["summary"]))
    alerts.claude_failed("x")
    alerts.save(Choices(kinds=list(KINDS)))
    alerts.hubspot_failed(500)
    assert mail.sent == []


def test_daily_job_runs_once_and_holds_no_customer_details(
        alerts, mail, store, hubspot):  # noqa: F811
    Reactivator(hubspot, None, "m", now=NOW, store=store).run(queue=True)
    first, second = store.drafts(waiting=True)
    approve(hubspot, store, first["id"], subject="S", message="M", who="mia")
    age(store, 100, id=first["id"])
    age(store, 5, id=second["id"])
    app = TestClient(create_app(MAIL, None, store, alerts))
    assert [app.get("/tasks/daily").json() for _ in range(2)] == [{"ran": True}, {"ran": False}]
    assert sorted(m.split(" for ")[0] for m in mail.subjects()) == [
        "A draft has waited too long", "Summary"]
    text = mail.sent[-1][1]["text"]
    assert "Old drafts deleted today: 1" in text and "Drafts waiting now: 1" in text
    for _, body in mail.sent:
        for d in (first, second):
            assert d["company_name"] not in str(body) and d["contact_email"] not in str(body)


def test_daily_job_can_need_a_secret(store):  # noqa: F811
    settings = replace(MAIL, cron_secret="s3cret")
    app = TestClient(create_app(settings, None, store, None))
    assert app.get("/tasks/daily").status_code == 401
    answer = app.get("/tasks/daily", headers={"Authorization": "Bearer s3cret"})
    assert answer.json() == {"ran": False}


def test_settings_page_saves_alerts_and_sends_a_test(tmp_path, monkeypatch, mail):
    monkeypatch.setattr("hubspot_lead_demo.app.Alerts", lambda *given: Alerts(
        *given, transport=mail.transport))
    site = replace(MAIL, database_url=str(tmp_path / "a.db"))
    web = signed_in(build_service(site, use_ai=False))  # noqa: F811
    page = web.get("/settings").text
    assert "ops@example.com, sales@example.com" in page and "re_secret" not in page
    form = {"token": token(web), "recipients": "boss@example.com; boss@example.com", "draft": "1",
            "budget_percent": "50", "waiting_days": "2", "gap_hours": "1"}
    for bad in ({"recipients": "nope"}, {"gap_hours": "0"}, {"recipients": ",".join(
            f"{n}@example.com" for n in range(6))}):
        assert "Not saved" in web.post("/settings/alerts", data={**form, **bad}).text
    page = web.post("/settings/alerts", data=form).text
    assert 'value="boss@example.com"' in page and page.count(" checked") == 1
    assert "on its way" in web.post("/settings/test", data=form).text
    web.post("/score", data={**form, "email": HOT.email, "message": HOT.message,
                             "job_title": HOT.job_title})
    assert mail.subjects() == ["Test message", "A new draft waits for approval"]
    assert HOT.message not in str(mail.sent)
    mail.status = 403
    page = web.post("/settings/test", data=form).text
    assert "was not sent" in page and "error 403" in page


def test_without_a_mail_service_the_page_says_so(web):  # noqa: F811
    assert "No alerts are sent yet" in web.get("/settings").text
    assert "No message was sent" in web.post("/settings/test", data={"token": token(web)}).text


def test_hubspot_trouble_raises_an_alert(hubspot, fake, mail, store, alerts):  # noqa: F811
    from test_agent_and_pages import lead_pipeline
    app = TestClient(create_app(replace(MAIL, leads_api_key="k"), lead_pipeline(hubspot, store),
                                store, alerts))
    fake.fail_next = [httpx.Response(401, json={})]
    lead = {"email": HOT.email, "message": HOT.message}
    assert app.post("/leads", json=lead, headers={"X-Api-Key": "k"}).status_code == 502
    assert app.post("/leads", json=lead, headers={"X-Api-Key": "k"}).status_code == 200
    assert mail.subjects()[0] == "HubSpot did not answer properly"
