"""The public sign-in: what a guest can do, and what a guest must never see."""
# ruff: noqa: F811 - pytest passes the imported fixtures by name

import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from test_agent_and_pages import (  # noqa: F401
    PATHS,
    SETTINGS,
    ScriptedClaude,
    signed_in,
    store,
    token,
)
from test_people_and_alerts import no_wait  # noqa: F401

from hubspot_lead_demo.app import build_service
from hubspot_lead_demo.budget import Budget
from hubspot_lead_demo.claude import Usage
from hubspot_lead_demo.guest import Guest
from hubspot_lead_demo.models import Lead
from hubspot_lead_demo.store import Store, stamp

OPEN = replace(SETTINGS, guest_password="anyone may know this")
TYPED = {"email": "zoe@private.example.com", "first_name": "Zoe", "job_title": "Owner",
         "message": "Budget is approved, we need a quote this month for Projectx"}


@pytest.fixture
def admin(tmp_path):
    return signed_in(build_service(replace(OPEN, database_url=str(tmp_path / "g.db")),
                                   use_ai=False))


@pytest.fixture
def guest(admin):
    return signed_in(admin.app, OPEN.guest_password, " Guest ")


def score(web, **changes):
    return web.post("/score", data={"token": own_form_token(web), **TYPED, **changes})


def own_form_token(web):
    return re.search(r'name="token" value="(\w+)"', web.get("/score").text)[1]


def test_a_guest_sees_nothing_that_others_typed_or_decided(admin, guest):
    assert "created" in score(admin).text
    form = {"token": token(admin)}
    page = admin.post("/find", data=form).text
    first, *_ = re.findall(r'action="/drafts/(\w+)"', page)
    admin.post(f"/drafts/{first}", data={**form, "action": "reject"})
    assert "private.example.com" in admin.get("/drafts").text
    for path in (*PATHS, "/drafts?done=explained", "/drafts?done=found"):
        page = guest.get(path, follow_redirects=False)
        if path == "/settings":
            assert page.status_code == 403
            continue
        assert page.status_code == 200
        for word in ("private", "Zoe", "Projectx", ">admin<"):
            assert word not in page.text, path


def test_a_guest_reads_examples(guest):
    page = guest.get("/drafts").text
    assert all(name in page for name in ("northwind.example.com", "Harbour Foods", "Ridgeway"))
    assert "<textarea" not in page and "Recently decided" not in page


def test_a_guest_changes_nothing(admin, guest):
    form = {"token": own_form_token(guest)}
    for path in ("/find", "/reset", "/drafts/x", "/settings/people", "/settings/drafts",
                 "/settings/alerts", "/settings/test"):
        assert guest.post(path, data=form).status_code == 403
    answer = guest.post("/account", data={**form, "current": OPEN.guest_password,
                                          "password": "a new long password"})
    assert answer.status_code == 400 and "<form class" not in guest.get("/account").text
    assert signed_in(admin.app, OPEN.guest_password, "guest").get("/").status_code == 200


def test_guests_share_two_scores_a_minute_and_save_nothing(admin, guest, tmp_path):
    other = signed_in(admin.app, OPEN.guest_password, "guest")
    assert "Check the email" in score(guest, email="nope").text  # does not count
    page = score(guest).text
    assert "82" in page and "Nothing you typed was saved" in page
    assert "82" in score(other).text
    assert "Wait a minute" in score(guest).text
    for path in ("/score", "/drafts", "/results", "/monitoring"):
        assert guest.get(path).status_code == 200  # only scoring is limited
    saved = Store(str(tmp_path / "g.db"))
    assert not saved.drafts(waiting=True) and not saved._all("SELECT * FROM scores")
    assert "private" not in str(saved._all("SELECT * FROM runs"))
    with saved._connect() as run:
        run("UPDATE alert_times SET at = ?", stamp(datetime.now(UTC) - timedelta(seconds=61)))
    assert "82" in score(guest).text
    assert "created" in score(admin).text  # the others have no such limit


def test_guests_can_be_limited_to_looking(tmp_path):
    app = build_service(replace(OPEN, guest_scores_per_minute=0,
                                database_url=str(tmp_path / "l.db")), use_ai=False)
    guest = signed_in(app, OPEN.guest_password, "guest")
    assert "Score enquiry</button>" not in guest.get("/score").text
    assert score(guest).status_code == 403


def test_guests_leave_half_the_daily_limit(store):
    claude = ScriptedClaude("refusal")
    desk = Guest(OPEN, store, claude, Budget(store, 2, share=0.5))
    store.record("score", "x", "claude", Usage(cost_usd=1.0))
    desk.qualifier.qualify(Lead(**TYPED))
    assert not claude.requests and Budget(store, 2).allows(Usage())


def test_places_are_counted_in_the_database(store):
    desks = [Guest(OPEN, store, None, Budget()) for _ in range(3)]
    assert [desk.may_score() for desk in desks] == [True, True, False]


@pytest.mark.parametrize("settings", [SETTINGS, replace(OPEN, simulated=False)])
def test_no_guest_without_a_password_or_with_real_hubspot(settings, tmp_path):
    app = build_service(replace(settings, database_url=str(tmp_path / "n.db")), use_ai=False)
    for password in (OPEN.guest_password, ""):
        web = signed_in(app, password, "guest")
        assert web.get("/", follow_redirects=False).status_code == 303
