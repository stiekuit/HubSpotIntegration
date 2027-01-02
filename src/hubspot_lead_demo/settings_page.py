"""The HTML of the settings and account pages."""

from .alerts import KINDS, Choices
from .pages import SHOW_TYPED, _when, e, table
from .people import MAX_PASSWORD, MIN_PASSWORD, ROLES, Person
from .store import Row


def _notices(message: str, problem: str) -> str:
    return ((f'<p class="note" role="status">{e(message)}</p>' if message else "")
            + (f'<p class="warn" role="alert">{e(problem)}</p>' if problem else ""))


def _password(field: str, label: str, name: str = "password", *, new: bool = True) -> str:
    limits = f'minlength="{MIN_PASSWORD}" maxlength="{MAX_PASSWORD}" ' if new else ""
    return (f'<div><label for="{field}">{label}</label><input id="{field}" name="{name}" '
            'type="password" data-password '
            f'{limits}autocomplete="{"new" if new else "current"}-password" '
            "required></div>")


def _roles(chosen: str) -> str:
    return "".join(f'<option value="{role}"{" selected" if role == chosen else ""}>'
                   f"{role.title()}</option>" for role in ROLES)


def _person(user: Row, hidden: str) -> str:
    i, name = e(user["id"]), e(user["name"])
    start = f'<form class="row" method="post" action="/settings/people/{i}">{hidden}'
    return (
        f'<section class="card"><div><h3>{name}</h3><p class="soft small">'
        f'{user["role"].title()}, added on {user["created_at"][:10]}</p></div>'
        f'{start}<select name="role" aria-label="Role of {name}">{_roles(user["role"])}</select>'
        '<button class="quiet" name="action" value="role">Change role</button></form>'
        f'<details><summary>New password</summary>{start}'
        f'<input name="password" type="password" data-password '
        f'aria-label="New password for {name}" '
        f'minlength="{MIN_PASSWORD}" maxlength="{MAX_PASSWORD}" autocomplete="new-password" '
        'required><button class="quiet" name="action" value="password">Save password</button>'
        f"{SHOW_TYPED}</form></details><details><summary>Remove</summary>{start}"
        '<button class="danger" name="action" value="remove">Yes, remove this person</button>'
        "</form></details></section>")


def _number(name: str, label: str, value: int, low: int, high: int) -> str:
    return (f'<div><label for="{name}">{label}</label><input id="{name}" name="{name}" '
            f'type="number" min="{low}" max="{high}" value="{value}" required></div>')


def settings(users: list[Row], choices: Choices, sent: list[Row], token: str, message: str,
             problem: str, *, mail_ready: bool, address: str) -> str:
    hidden = f'<input type="hidden" name="token" value="{e(token)}">'
    about = "".join(f"<div><dt>{role.title()}</dt><dd>{what}</dd></div>"
                    for role, what in ROLES.items())
    people = "".join(_person(user, hidden) for user in users) or (
        '<p class="card">Nobody else can sign in yet.</p>')
    kinds = "".join(
        f'<label class="check"><input type="checkbox" name="{kind}" value="1"'
        f'{" checked" if kind in choices.kinds else ""}><span>{label}</span></label>'
        for kind, label in KINDS.items())
    missing = "" if mail_ready else (
        '<p class="warn"><b>No alerts are sent yet.</b> Set <code>RESEND_API_KEY</code> and '
        "<code>ALERT_FROM</code> on the server first.</p>")
    rows = [[_when(a["at"]), a["title"], a["recipients"], a["problem"] or "Sent"] for a in sent]
    return (
        _notices(message, problem) + "<h2>People</h2>"
        f'<p class="note">These people can sign in only at <b>{e(address)}</b>. A copy of the demo '
        "on another computer or website has its own list, so add them there too.</p>"
        f'<div class="two"><form class="card" method="post" action="/settings/people">{hidden}'
        "<h3>Add a person</h3>"
        '<div><label for="name">Name</label><input id="name" name="name" maxlength="60" '
        'autocomplete="off" required></div>'
        f'<div><label for="role">Role</label><select id="role" name="role">{_roles("viewer")}'
        "</select></div>" + _password("new", f"First password, {MIN_PASSWORD} characters or more")
        + SHOW_TYPED + f'<dl>{about}</dl><div><button>Add person</button></div></form>'
        f'<div class="lead">{people}<p class="soft small">You can also always sign in as admin '
        "with the password set on the server.</p></div></div>"
        f'<h2>Alerts by email</h2>{missing}<div class="two">'
        f'<form class="card" method="post" action="/settings/alerts">{hidden}'
        '<div><label for="recipients">Send to</label><input id="recipients" name="recipients" '
        f'value="{e(", ".join(choices.recipients))}" placeholder="name@company.com">'
        '<p class="soft small">Up to five addresses, with a comma between them.</p></div>'
        f"<div><h3>Send an email when</h3></div>{kinds}"
        + _number("budget_percent", "Warn when this much of the daily limit is spent (%)",
                  choices.budget_percent, 1, 100)
        + _number("waiting_days", "A draft has waited too long after (days)",
                  choices.waiting_days, 1, 60)
        + _number("gap_hours", "Repeat the same alert after at least (hours)",
                  choices.gap_hours, 1, 72)
        + "<div><button>Save alerts</button></div></form>"
        f'<section class="card"><h3>Check that it works</h3><p class="soft">Sends one message to '
        f'the saved addresses.</p><form method="post" action="/settings/test">{hidden}'
        '<button class="quiet">Send a test message</button></form>'
        '<p class="soft small">Alerts hold counts, costs and a link. They never hold a '
        "customer's name, address or words. The summary and the check for waiting drafts run once "
        "a day.</p></section></div>"
        + ("<h3>Latest alerts</h3>" + table(["When (UTC)", "Alert", "Recipients", "Result"], rows)
           if rows else "")
        + f'<h2>Old drafts</h2><form class="card narrow" method="post" action="/settings/drafts">'
        f'{hidden}' + _number("draft_days", "Delete a draft this many days after its last change",
                              choices.draft_days, 30, 365)
        + '<p class="soft small">From 30 to 365 days. A shorter time deletes older drafts at once, '
        "and they can't be brought back.</p><div><button>Save</button></div></form>")


def account(who: Person, token: str, message: str, problem: str) -> str:
    if who.guest:
        return ('<p class="card">Many people share this sign-in, so its password can\'t be changed '
                "here.</p>")
    if who.fixed:
        return ('<p class="card">This password is set on the server, as <code>ADMIN_PASSWORD'
                "</code>. Changing it there ends every admin session.</p>")
    return (
        _notices(message, problem) + '<form class="card narrow" method="post" action="/account">'
        f'<input type="hidden" name="token" value="{e(token)}"><h2>Change your password</h2>'
        + _password("current", "Current password", "current", new=False)
        + _password("next", f"New password, {MIN_PASSWORD} characters or more")
        + SHOW_TYPED + "<div><button>Change password</button></div></form>")
