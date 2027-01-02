"""The HTML of the web pages. Every value is escaped."""

import html
from datetime import date
from typing import Any

from . import charts
from .models import Qualification, SyncResult
from .outbox import NOT_REAL, Outbox
from .people import Person
from .store import LEFT_ALONE_DAYS, Row

CSS = """
*{box-sizing:border-box}body{margin:0;background:#f3f5f7;color:#1a2630;
font:16px/1.5 Inter,system-ui,sans-serif}a{color:#2443c4}a:hover{color:#16308f}
h1,h2,h3,p{margin:0;text-wrap:pretty}h1{font-size:34px;line-height:1.15;letter-spacing:-.01em}
h2{font-size:22px;line-height:1.25}h3{font-size:16px}.big h1{font-size:clamp(34px,5vw,46px);
line-height:1.08}.big{max-width:820px;padding:20px 0 8px}
body>header{background:#14202b;color:#fff}.bar{max-width:1200px;margin:auto;padding:12px 24px;
display:flex;flex-wrap:wrap;gap:8px 16px;align-items:center}.bar b{font-size:19px}
nav{display:flex;flex-wrap:wrap;gap:4px;flex:1 1 auto}nav a{color:#fff;text-decoration:none;
font-weight:500;padding:10px 12px;border-radius:6px}nav a:hover{color:#fff;background:#2b3a48}
nav a[aria-current]{background:#2443c4}.bar small{font-size:14px;color:#dce3e9}
main{max-width:1200px;margin:auto;padding:36px 24px 64px;display:flex;flex-direction:column;
gap:24px}main>*{min-width:0}.lead{max-width:760px;display:flex;flex-direction:column;gap:8px}
.lead p{font-size:17px}.soft{color:#4a5763}.small{font-size:14px}.bad{color:#a33c08}
.two{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(440px,100%),1fr));gap:20px;
align-items:start}.two.even{align-items:stretch}.card{background:#fff;border:1px solid #d5dbe1;
border-radius:8px;padding:24px;display:flex;flex-direction:column;gap:18px;min-width:0}
.note,.warn{border-radius:6px;padding:12px 16px;max-width:820px;background:#e8edff}
.warn{background:#fff0c2;color:#4a3500}label{display:block;font-weight:600;font-size:14px;
margin-bottom:6px}input,textarea,select{width:100%;font:inherit;color:inherit;background:#fff;
border:1px solid #87929d;border-radius:6px;padding:11px 12px}textarea{min-height:230px;
resize:vertical;display:block}textarea.short{min-height:130px}button,.button{font:inherit;
font-weight:600;min-height:46px;padding:10px 20px;border-radius:6px;border:1px solid #2443c4;
background:#2443c4;color:#fff;cursor:pointer;text-decoration:none;display:inline-block}
button:hover,.button:hover{background:#16308f;color:#fff}button.quiet,.button.quiet{
background:#fff;color:#1a2630;border-color:#87929d;font-weight:500}button.quiet:hover,
.button.quiet:hover{background:#e8edff}button[aria-busy]{opacity:.6;cursor:progress}
.busy{position:fixed;inset:0;z-index:9;display:flex;align-items:center;justify-content:center;
padding:24px;background:rgba(20,32,43,.6);cursor:progress;animation:show .2s .15s both}
.busy div{background:#fff;color:#1a2630;border-radius:12px;padding:36px 44px;max-width:420px;
display:flex;flex-direction:column;align-items:center;gap:12px;text-align:center}
.busy strong{font-size:28px;line-height:1.2}.busy i{width:52px;height:52px;border-radius:50%;
border:6px solid #d5dbe1;border-top-color:#2443c4;animation:turn 1s linear infinite}
@keyframes turn{to{transform:rotate(1turn)}}@keyframes show{from{opacity:0}}
@media(prefers-reduced-motion:reduce){.busy i{animation-duration:6s}}
details{display:flex;flex-wrap:wrap;gap:12px}summary{min-height:46px;padding:10px 8px;
cursor:pointer;font-weight:500}details select{width:auto;max-width:100%;
margin:0 12px 8px 0}button.danger{
background:#a33c08;border-color:#a33c08}
button.danger:hover{background:#7d2d05}
.bar form{margin:0}.bar button{min-height:40px;padding:6px 14px;background:none;
border-color:#87929d}.bar button:hover{background:#2b3a48}
.words{white-space:pre-line}.check{display:flex;gap:10px;align-items:flex-start;font-weight:400;
font-size:16px}.check input{width:20px;height:20px;flex:none;margin:2px 0}.bar .row a{color:#fff}
.narrow{max-width:420px}.row>select,.row>input{width:auto;flex:1 1 180px}
.row{display:flex;flex-wrap:wrap;gap:12px;
align-items:center}:focus-visible{outline:3px solid #7c93f2;outline-offset:2px}
dl{margin:0}dl>div{display:flex;flex-wrap:wrap;gap:2px 12px;padding:10px 0;
border-bottom:1px solid #e4e8ec}dt{flex:0 0 110px;font-weight:500}dd{margin:0;flex:1 1 200px;
min-width:0;overflow-wrap:anywhere}.steps{flex-grow:1}.steps dt{flex-basis:70px;font-size:14px;
font-weight:600;color:#4a5763}.steps .ai{color:#2443c4}.steps .person{color:#a33c08}
.steps>div{border-bottom:0;border-top:1px solid #e4e8ec;flex-wrap:nowrap}
.score{display:flex;flex-wrap:wrap;gap:16px;align-items:flex-end}.score strong{font-size:72px;
line-height:.9;font-weight:600}.tier{border-radius:6px;padding:6px 14px;font-weight:600}
.hot{background:#ffe3d3;color:#8a3005}.warm{background:#fff0c2;color:#5e4300}
.cold{background:#dfe8f0;color:#2c4356}.mark{display:grid;grid-template-columns:72px 1fr 92px;
gap:12px;align-items:center;padding:5px 0}.mark svg{width:100%;height:10px;border-radius:5px;
background:#e4e8ec;display:block}.figures{display:flex;flex-wrap:wrap;gap:16px 44px}
.figures strong{display:block;font-size:34px;line-height:1.2;font-weight:600}
.wide{overflow-x:auto;background:#fff;border:1px solid #d5dbe1;border-radius:8px}
table{border-collapse:collapse;width:100%;min-width:640px}th,td{text-align:left;
vertical-align:top;padding:12px 16px;border-bottom:1px solid #e4e8ec;
font-variant-numeric:tabular-nums}thead th{font-size:14px;color:#4a5763;background:#f9fafb}
tbody tr:last-child td{border-bottom:0}.signin{background:#14202b;color:#fff;min-height:100vh;
display:flex;align-items:center}.signin main{max-width:1000px;width:100%;display:grid;
grid-template-columns:repeat(auto-fit,minmax(min(340px,100%),1fr));gap:48px;align-items:center}
.signin .card{color:#1a2630;padding:32px}.signin p{font-size:18px}.signin .card p{font-size:16px}
@media(max-width:700px){table{min-width:0}table,tbody,tr,td{display:block}thead{display:none}
tr{padding:10px 0;border-bottom:1px solid #d5dbe1}tbody tr:last-child{border-bottom:0}
td{display:grid;grid-template-columns:118px minmax(0,1fr);gap:12px;padding:5px 16px;border:0;
overflow-wrap:anywhere}td::before{content:attr(data-label);font-size:14px;color:#4a5763}}
"""
MENU = [("/", "Start"), ("/score", "Score an enquiry"), ("/drafts", "Review drafts"),
        ("/results", "Compare results"), ("/monitoring", "Monitor runs")]


def e(value: Any) -> str:
    return html.escape(str(value))


def _document(title: str, body: str, css_class: str = "") -> str:
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{e(title)}</title>'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<style>{CSS}{charts.CSS}</style></head><body class="{css_class}">{body}'
            f'<script>{SCRIPT}</script></body></html>')


def page(site: str, path: str, title: str, intro: str, body: str, *, who: Person,
         simulated: bool) -> str:
    menu = MENU + [("/settings", "Settings")] if who.may("admin") else MENU
    links = "".join(f'<a href="{to}"{" aria-current=page" if to == path else ""}>{name}</a>'
                    for to, name in menu)
    where = "Simulated HubSpot, made-up people" if simulated else "Connected to HubSpot"
    return _document(
        f"{title} - {site}",
        f'<header><div class="bar"><b>{e(site)}</b><nav aria-label="Main">{links}</nav>'
        f'<div class="row"><small>{where}</small><a href="/account">{e(who.name)}</a>'
        '<form method="post" action="/sign-out"><button>Sign out</button>'
        '</form></div></div></header><main>'
        f'<div class="lead{" big" if path == "/" else ""}"><h1>{e(title)}</h1>'
        f'<p class="soft">{e(intro)}</p></div>{body}</main>')


def sign_in(site: str, problem: str = "", done: str = "") -> str:
    fault = f'<p class="bad" role="alert">{e(problem)}</p>' if problem else ""
    if done:
        fault = f'<p class="note" role="status">{e(done)}</p>'
    return _document(
        f"Sign in - {site}",
        f'<main><div class="big"><h1>{e(site)}</h1><p>Score new enquiries and win back quiet '
        "customers in HubSpot.</p></div>"
        f'<form class="card" method="post" action="/sign-in">{fault}'
        '<div><label for="name">Your name</label><input id="name" name="name" maxlength="60" '
        'autocomplete="username" required><p class="soft small">It is saved with the drafts you '
        "approve. The owner signs in as admin.</p></div>"
        '<div><label for="password">Password</label><input id="password" name="password" '
        'type="password" data-password autocomplete="current-password" required></div>'
        f"{SHOW_TYPED}"
        "<button>Open the demo</button></form></main>", "signin")


def _steps(rows: list[tuple[str, str]]) -> str:
    return '<dl class="steps">' + "".join(
        f'<div><dt class="{who.lower()}">{who}</dt><dd>{what}</dd></div>'
        for who, what in rows) + "</dl>"


def start(outbox: Outbox) -> str:
    last = ("Simulates the email, and saves a record in HubSpot" if outbox.simulated else
            "Emails an approved draft, and saves a record in HubSpot" if outbox.on else
            "Saves an approved draft as a HubSpot task")
    return (
        '<div class="two even"><section class="card"><h2>Score a new enquiry</h2>'
        '<p class="soft">A website form arrives. See how promising it is, and what reached '
        "HubSpot.</p>" + _steps([
            ("AI", "Marks fit, intent and urgency from 0 to 10"),
            ("Code", "Turns the marks into hot, warm or cold"),
            ("Code", "Writes the contact, company, deal and note once"),
            ("AI", "Drafts a reply when the enquiry is promising"),
            ("Person", "Edits, approves, rejects or deletes the reply"),
            ("Code", last)])
        + '<div><a class="button" href="/score">Score an enquiry</a></div></section>'
        '<section class="card"><h2>Win back a quiet customer</h2>'
        '<p class="soft">Past customers go silent. Find the ones worth a message, and check what '
        "the AI wrote.</p>" + _steps([
            ("Code", "Finds accounts with no contact for 180 days"),
            ("AI", "Looks up their history and a similar project, then drafts an email"),
            ("Person", "Edits, approves, rejects or deletes the draft"),
            ("Code", last)])
        + '<div><a class="button" href="/drafts">Review the drafts</a></div></section></div>'
        '<p class="soft">Want the evidence first? See <a href="/results">how Claude compares with '
        'simple rules</a> or <a href="/monitoring">what happened on every run</a>.</p>')


SHOW_TYPED = ('<label class="check small"><input type="checkbox" data-show>'
              "<span>Show password</span></label>")

# Scoring and drafting take a while. Show that, and ignore further clicks until the answer comes.
# The button is not disabled, because its own name and value must still be sent.
SCRIPT = """
document.addEventListener("submit", event => {
  const page = document.body;
  if (page.dataset.sent) { event.preventDefault(); return; }
  page.dataset.sent = "yes";
  if (event.submitter) {
    event.submitter.setAttribute("aria-busy", "true");
    event.submitter.textContent = "Working\u2026";
  }
  const busy = document.createElement("div");
  busy.className = "busy";
  busy.setAttribute("role", "status");
  busy.innerHTML = "<div><i></i><strong>Working\u2026</strong>" +
    "<span>This can take up to a minute. Please keep this page open.</span></div>";
  page.append(busy);
});
document.addEventListener("change", event => {
  if (!event.target.matches("[data-show]")) { return; }
  for (const field of event.target.form.querySelectorAll("[data-password]")) {
    field.type = event.target.checked ? "text" : "password";
  }
});
window.addEventListener("pageshow", event => { if (event.persisted) { location.reload(); } });
"""

FIELDS = ("email", "first_name", "job_title", "message")
EXAMPLES = [
    ("Ready to buy", "thandi@northwind.example.com", "Thandi", "Head of Operations",
     "We need a HubSpot integration with an AI agent this quarter. Budget is approved. "
     "Can we get a proposal and a demo?"),
    ("Just asking", "sam@brightpath.example.com", "Sam", "Marketing Manager",
     "Could you send pricing for CRM automation?"),
    ("Not a buyer", "student@gmail.com", "Alex", "",
     "I am writing an essay about chatbots. Any tips?"),
]


def score(fields: dict[str, str], token: str, result: SyncResult | None, problem: str,
          *, can_act: bool, guest_side: str = "") -> str:
    hidden = f'<input type="hidden" name="token" value="{e(token)}">'
    email, first_name, title, message = (fields.get(k, "") for k in FIELDS)
    examples = "".join(f'<a class="button quiet" href="/score?example={n}">{e(x[0])}</a>'
                       for n, x in enumerate(EXAMPLES))
    fault = f'<p class="bad" role="alert">{e(problem)}</p>' if problem else ""
    form = (
        f'<form class="card" method="post" action="/score">{hidden}<div><h2>Examples</h2></div>'
        f'<div class="row">{examples}</div>{fault}'
        '<div><label for="email">Email</label><input id="email" name="email" required '
        f'maxlength="254" value="{e(email)}"></div>'
        '<div><label for="first">First name</label><input id="first" name="first_name" '
        f'maxlength="100" value="{e(first_name)}"></div>'
        '<div><label for="title">Job title</label><input id="title" name="job_title" '
        f'maxlength="200" value="{e(title)}"></div>'
        '<div><label for="message">Message</label><textarea class="short" id="message" '
        f'name="message" required maxlength="5000">\n{e(message)}</textarea></div>'
        + ('<div class="row"><button>Score enquiry</button></div>' if can_act else LOOK_ONLY)
        + "</form>")
    if guest_side:
        side = guest_side
    elif not result:
        side = ('<section class="card" id="result"><h2>No score yet</h2><p class="soft">Press '
                "Score enquiry to see the marks, the reason and the HubSpot records.</p></section>")
    else:
        again = (f'<form method="post" action="/score">{hidden}'
                 f'<input type="hidden" name="email" value="{e(email)}">'
                 f'<input type="hidden" name="first_name" value="{e(first_name)}">'
                 f'<input type="hidden" name="job_title" value="{e(title)}">'
                 f'<input type="hidden" name="message" value="{e(message)}">'
                 '<button class="quiet">Send the same form again</button></form>')
        side = f'<section class="card" id="result">{_scored(email, result)}{again}</section>'
    return f'<div class="two">{form}{side}</div>'


def _marks(q: Qualification) -> str:
    marks = "".join(
        f'<div class="mark"><span>{name}</span><svg viewBox="0 0 10 1" '
        f'preserveAspectRatio="none" aria-hidden="true"><rect width="{value}" height="1" '
        f'fill="#2443c4"/></svg><span class="soft small">{value} x {weight} = {value * weight}'
        "</span></div>"
        for name, value, weight in (("Fit", q.fit, 4), ("Intent", q.intent, 4),
                                    ("Urgency", q.urgency, 2)))
    by = "Claude" if q.source == "claude" else "keyword rules"
    return (
        f'<div class="score"><strong>{q.score}</strong><span class="soft">out of 100</span>'
        f'<span class="tier {q.tier}">{q.tier.title()}</span></div><div>{marks}</div>'
        f"<div><h3>Why</h3><p>{e(q.summary)}</p>"
        f'<p class="soft small">Scored by {by}</p></div>'
        f"<div><h3>Suggested next step</h3><p>{e(q.next_step)}</p></div>")


def guest_score(fields: dict[str, str], token: str, q: Qualification | None, problem: str,
                per_minute: int) -> str:
    limit = (f"All guests together can score {per_minute} enquiries per minute." if per_minute
             else "")
    if q:
        then = ("open a deal, and draft a reply for a person to approve" if q.tier != "cold" else
                "and open no deal, because the enquiry is cold")
        text = (_marks(q) + "<div><h3>What happens next</h3><p>Nothing you typed was saved. For a "
                f"reviewer, the app would now write the contact and a note to HubSpot, {then}.</p>"
                "</div>")
    else:
        text = ('<h2>No score yet</h2><p class="soft">Press Score enquiry to see the marks and the '
                f"reason. Nothing you type is saved. {limit}</p>" if per_minute else
                "<h2>No score yet</h2>" + LOOK_ONLY)
    return score(fields, token, None, problem, can_act=bool(per_minute),
                 guest_side=f'<section class="card" id="result">{text}</section>')


def _scored(email: str, result: SyncResult) -> str:
    q = result.qualification
    repeat = ('<p class="note"><b>Already scored.</b> This enquiry was sent before, so nothing new '
              "was written.</p>") if result.already_processed else ""
    if not q:
        return repeat + "<p>The score is on the contact and its note in HubSpot.</p>"
    deal = ("None, because the enquiry is cold" if not result.deal_id else
            f"{result.deal_id}, {'created' if result.deal_created else 'already open'}")
    contact = f"{email}, {'created' if result.contact_created else 'updated'}"
    if result.kept_score:
        contact += f". Keeps its higher score of {result.kept_score} while the deal is open"
    reply = ('<div><h3>Reply</h3><p>A draft is waiting for your approval.</p></div>'
             '<div><a class="button" href="/drafts">Review the reply</a></div>'
             if result.reply_drafted and not result.already_processed else "")
    return repeat + (
        _marks(q) +
        "<div><h3>Written to HubSpot</h3>" + _facts([
            ("Contact", contact),
            ("Company", result.company_id or "None, because the address is personal"),
            ("Deal", deal), ("Note", "The score, the reason and the original message")])
        + "</div>" + reply)


def _facts(rows: list[tuple[str, Any]]) -> str:
    return "<dl>" + "".join(f"<div><dt>{e(k)}</dt><dd>{e(v)}</dd></div>" for k, v in rows) + "</dl>"


def results(cases: list[dict[str, Any]], rules: list[dict[str, Any]],
            claude: dict[str, Any] | None) -> str:
    """Claude's column appears only after a real run. It never holds sample numbers."""
    def answer(given: dict[str, Any], expected: str) -> str:
        if given["tier"] == "failed":
            return "Failed"
        verdict = "right" if given["tier"] == expected else "wrong"
        return f"{given['score']} {given['tier'].title()}, {verdict}"

    def right(given: list[dict[str, Any]]) -> str:
        n = sum(g["tier"] == c["expected"] for g, c in zip(given, cases, strict=True))
        return f"{n} of {len(cases)}"

    heads, rows = ["Enquiry", "Expected", "Keyword rules"], []
    for number, case in enumerate(cases):
        row = [case["message"], case["expected"].title(), answer(rules[number], case["expected"])]
        rows.append(row + ([answer(claude["answers"][number], case["expected"])] if claude else []))
    figures = f"<div><strong>{right(rules)}</strong>right tier, keyword rules</div>"
    if claude:
        heads.append("Claude")
        figures += (f"<div><strong>{right(claude['answers'])}</strong>right tier, Claude</div>"
                    f"<div><strong>${claude['cost_each']:.4f}</strong>per enquiry, Claude</div>"
                    f"<div><strong>{claude['seconds_each']:.1f} s</strong>per enquiry, Claude"
                    "</div>")
        note = (f'<p class="note">Claude ran on {e(claude["date"])} with {e(claude["model"])}. '
                "The cost is an estimate: tokens used times list price.</p>")
    else:
        note = ('<p class="warn"><b>Claude has not been measured yet.</b> Its column appears here '
                "after <code>hubspot-lead-demo evaluate</code> has run with Claude.</p>")
    writers = [(charts.RULES, "keyword rules", rules)]
    if claude:
        writers.insert(0, (charts.CLAUDE, "Claude", claude["answers"]))
    drawn = "".join(charts.score_strip(cases, *writer) for writer in writers)
    return (f'{note}<div class="figures">{figures}</div><div class="two">{drawn}'
            f"{charts.right_by_tier(cases, writers)}</div><h2>Every enquiry</h2>"
            f'{table(heads, rows)}'
            '<p class="soft">The enquiries and expected answers were written for this demo, not '
            "taken from real sales. When Claude is unavailable, the keyword rules take over so "
            "that no enquiry is lost. This table shows what that costs in quality.</p>")


def _writer(source: str) -> str:
    return "Claude" if source == "claude" else "a template"


LOOK_ONLY = ('<p class="note">You are signed in as a viewer, so you can look but not change '
             "anything.</p>")
REASONS = ("Wrong or made-up facts", "Not useful to the customer", "Wrong tone or wording",
           "Wrong person or time", "Something else")


def on_approval(outbox: Outbox) -> str:
    if outbox.simulated:
        return ("Approving sends the email. In this demo the sending is simulated, so nobody gets "
                "one.")
    if outbox.on:
        return "Approving emails the customer at once, and saves a record in HubSpot."
    return ("Approving saves a task in HubSpot, and you send the email yourself. Sending from here "
            "is not set up.")


def _draft(d: Row, hidden: str, can_act: bool, outbox: Outbox) -> str:
    """One waiting draft, with everything the approver needs to judge it."""
    i, reply = e(d["id"]), d["kind"] == "reply"
    fault = f'<p class="bad">{e(d["problem"])}</p>' if d["problem"] else ""
    about = "New enquiry" if reply else f"Quiet for {d['quiet_days']} days"
    facts = [("They wrote", d["enquiry"])] if reply else []
    facts += [("Note for you" if reply else "Reason", d["reason"]),
              ("Case study", ", ".join(d["sources"]) or "None used"), ("To", d["contact_email"])]
    if outbox.on and outbox.ending(d):
        facts.append(("Added at the end", outbox.ending(d)))
    options = "".join(f"<option>{e(reason)}</option>" for reason in REASONS)
    hint = ("The enquiry stays in HubSpot, whatever you choose here." if reply else
            "Rejecting leaves the account alone for 180 days. Deleting lets it be found again.")
    if not can_act:
        return (f'<section class="card"><div><h2>{e(d["company_name"])}</h2>'
                f'<p class="soft small">{about}. Written by {_writer(d["source"])}.</p></div>'
                + _facts([*facts, ("Subject", d["subject"])])
                + f'<p class="words">{e(d["message"])}</p></section>')
    # Once sending has begun, the text must stay as it was, or a repeat could send a second email.
    fixed = " readonly" if d["send_started"] else ""
    button = ("Save the record in HubSpot" if d["sent_at"] else "Try sending again" if fixed else
              "Approve and send (simulated)" if outbox.simulated else
              "Approve and send" if outbox.on else "Approve and save task")
    save = ('<button class="quiet" name="action" value="save">Save changes</button>'
            if not fixed else "")
    return (
        f'<form class="card" method="post" action="/drafts/{i}">{hidden}'
        f'<div><h2>{e(d["company_name"])}</h2><p class="soft small">{about}. '
        f'Written by {_writer(d["source"])}.</p></div>{fault}{_facts(facts)}'
        f'<div><label for="s{i}">Subject</label><input id="s{i}" name="subject" required{fixed} '
        f'maxlength="200" value="{e(d["subject"])}"></div>'
        f'<div><label for="m{i}">Message</label><textarea id="m{i}" name="message" required{fixed} '
        f'maxlength="5000">\n{e(d["message"])}</textarea></div>'
        # The Enter key presses the first button, so that one must be harmless.
        f'<div class="row">{save}<button name="action" value="approve">{button}</button></div>'
        + ("</form>" if d["sent_at"] else
        '<div><details><summary>Reject draft</summary>'
        f'<select name="reason" aria-label="Why reject it?"><option value="">Why? (optional)'
        f'</option>{options}</select>'
        '<button class="danger" name="action" value="reject" formnovalidate>Yes, reject it'
        "</button></details>" + ("" if fixed else "<details><summary>Delete draft</summary>"
        '<button class="danger" name="action" value="delete" formnovalidate>Yes, delete it'
        "</button></details>") + "</div>"
        f'<p class="soft small">{on_approval(outbox)} {hint} Changes that are not saved are lost '
        "when you use a button on another draft.</p></form>"))


def guest_drafts(rows: list[Row], outbox: Outbox) -> str:
    """Examples to read. Other people's drafts are not shown to a guest."""
    replies, quiet = ("".join(_draft(d, "", False, outbox) for d in rows
                              if (d["kind"] == "reply") == wanted) for wanted in (True, False))
    return (f'{LOOK_ONLY}<h2>Replies to new enquiries</h2><div class="two">{replies}</div>'
            f'<h2>Messages to quiet accounts</h2><div class="two">{quiet}</div>')


def drafts(waiting: list[Row], done: list[Row], token: str, message: str, problem: str,
           *, can_act: bool, draft_days: int, can_reset: bool, left_alone: list[Row] | None,
           outbox: Outbox) -> str:
    """left_alone is only given straight after a search."""
    hidden = f'<input type="hidden" name="token" value="{e(token)}">'
    parts = []
    if message:
        parts.append(f'<p class="note" role="status">{e(message)}</p>')
    if problem:
        parts.append(f'<p class="warn" role="alert">{e(problem)}</p>')
    replies = [_draft(d, hidden, can_act, outbox) for d in waiting if d["kind"] == "reply"]
    quiet = [_draft(d, hidden, can_act, outbox) for d in waiting if d["kind"] != "reply"]
    if not can_act:
        parts.append(LOOK_ONLY)
    parts.append("<h2>Replies to new enquiries</h2>")
    parts.append(f'<div class="two">{"".join(replies)}</div>' if replies else
                 '<div class="card"><p>No replies are waiting.'
                 + (' <a href="/score">Score an enquiry</a> to get one.' if can_act else "")
                 + "</p></div>")
    parts.append("<h2>Messages to quiet accounts</h2>")
    parts.append(
        f'<form class="row" method="post" action="/find">{hidden}'
        "<button>Find quiet accounts</button>"
        '<span class="soft small">Drafts up to three messages. With Claude this can take a minute.'
        "</span></form>" if can_act else "")
    if left_alone:
        again = ("To see them drafted again, select Start the demo again at the end of this page."
                 if can_reset else
                 "An account that was emailed or rejected comes back after 180 days."
                 if outbox.on and not outbox.simulated else
                 "An approved account can be found again once its reconnect task is deleted in "
                 "HubSpot. A rejected one comes back after 180 days.")
        items = "".join(f"<li><b>{e(s['name'])}</b> {e(s['why'])}.</li>" for s in left_alone)
        parts.append(f'<div class="card"><h2>Accounts left alone</h2><ul>{items}</ul>'
                     f'<p class="soft small">{again}</p></div>')
    parts.append(f'<div class="two">{"".join(quiet)}</div>' if quiet else
                 '<p class="card">No messages are waiting.</p>')
    if done:
        rows = [[d["company_name"], "reply" if d["kind"] == "reply" else "reconnect",
                 d["status"] + (f": {d['reject_reason'].lower()}" if d["reject_reason"] else ""),
                 d["decided_by"], _email(d), d["task_id"] or "none",
                 _when(d["updated_at"])] for d in done]
        heads = ["Company", "Draft", "Result", "By", "Email", "HubSpot task", "When (UTC)"]
        parts.append("<h2>Recently decided</h2>" + table(heads, rows))
    parts.append(f'<p class="soft small">Drafts are deleted {draft_days} days after their last '
                 "change. After a decision about a quiet account, its HubSpot number and the "
                 f"decision stay for {LEFT_ALONE_DAYS} days, so that nobody contacts it again too "
                 "soon.</p>")
    if can_reset:
        parts.append(f'<form method="post" action="/reset">{hidden}'
                     '<button class="quiet">Start the demo again</button></form>')
    return "".join(parts)


def _email(d: Row) -> str:
    return "not sent" if not d["mail_id"] else d["mail_id"] if d["mail_id"] in NOT_REAL else "sent"


def _when(at: str) -> str:
    return at[:16].replace("T", " ")


def table(heads: list[str], rows: list[list[Any]]) -> str:
    top = "".join(f"<th>{e(h)}</th>" for h in heads)
    # On a phone each row becomes a block, and the label stands in for the column heading.
    body = "".join("<tr>" + "".join(f'<td data-label="{e(h)}">{e(c)}</td>'
                                    for h, c in zip(heads, row, strict=True)) + "</tr>"
                   for row in rows)
    return (f'<div class="wide" tabindex="0"><table><thead><tr>{top}</tr></thead>'
            f"<tbody>{body}</tbody></table></div>")


def monitoring(
    runs: list[Row], decisions: dict[str, dict[str, int]], failures: list[Row],
    latest: list[Row], spent_today: float, limit: float, days: int,
    reasons: list[Row], daily: list[Row], today: date,
) -> str:
    def cost(value: float | None) -> str:
        return "no data" if value is None else f"${value:.4f}"

    parts = ['<div class="figures">'
             f"<div><strong>{sum(r['runs'] for r in runs)}</strong>runs in {days} days</div>"
             f"<div><strong>{sum(r['failed'] for r in runs)}</strong>failed over to rules</div>"
             f"<div><strong>${spent_today:.2f}</strong>spent on Claude today, of a "
             f"${limit:.2f} daily limit{charts.meter(spent_today, limit)}</div></div>"]
    if runs:
        parts.append(charts.activity(daily, latest, today) + charts.verdicts(decisions, _writer))
    parts.append("<h2>By job</h2>")
    if runs:
        parts.append(table(
            ["Job", "Runs", "By Claude", "Failed over to rules", "Rules, Claude off",
             "Tool calls (errors)", "Cost", "Cost each", "Seconds each"],
            [[r["kind"], r["runs"], r["by_claude"], r["failed"], r["claude_off"],
              f"{r['tool_calls']} ({r['tool_errors']})", cost(r["cost_usd"]), cost(r["cost_each"]),
              "no data" if r["seconds_each"] is None else f"{r['seconds_each']:.1f}"]
             for r in runs]))
    else:
        parts.append("<p>No runs yet.</p>")
    if decisions:
        parts.append("<h2>Decisions on drafts</h2>" + table(
            ["Written by", "Approved as is", "Approved after edits", "Rejected"],
            [[_writer(source), n["as is"], n["edited"], n["rejected"]]
             for source, n in sorted(decisions.items())]))
    if reasons:
        parts.append("<h2>Why drafts were rejected</h2>" + table(
            ["Reason", "Drafts"], [[r["reason"] or "No reason given", r["drafts"]]
                                   for r in reasons]))
    for title, rows, empty in (("Latest problems", failures, "None."),
                               ("Latest runs", latest, "No runs yet.")):
        parts.append(f"<h2>{title}</h2>")
        parts.append(table(
            ["When (UTC)", "Job", "Done by", "Took", "Cost", "Problem"],
            [[_when(r["at"]), r["kind"], "Claude" if r["source"] == "claude" else "Rules",
              f"{r['seconds']:.1f} s", cost(r["cost_usd"]), r["error"] or "none"]
             for r in rows]) if rows else f"<p>{empty}</p>")
    parts.append('<p class="soft small">Costs are estimates: tokens used times list price.</p>')
    return "".join(parts)
