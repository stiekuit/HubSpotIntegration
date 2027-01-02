"""The HTML for the approval and monitoring pages. Every value is escaped."""

import html
from typing import Any

from .store import Row

CSS = """
:root{color-scheme:light dark;--bg:#f6f7f8;--card:#fff;--ink:#1d2730;--soft:#5b6873;--line:#dbe0e5;
--go:#0b6b57;--bad:#a8321f}
@media(prefers-color-scheme:dark){:root{--bg:#14191d;--card:#1d242a;--ink:#e6eaed;--soft:#9daab5;
--line:#333d46;--go:#4cc2a5;--bad:#f08a75}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:16px/1.5 system-ui,sans-serif}main,header{max-width:860px;margin:auto;padding:16px}
header{display:flex;flex-wrap:wrap;gap:20px;align-items:baseline}header b{margin-right:auto}
a{color:var(--go)}h1{font-size:1.5rem;margin:.5rem 0}h2{font-size:1.15rem;margin:0}
.card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:18px;
margin:16px 0}.soft{color:var(--soft)}.bad{color:var(--bad)}label{display:block;margin:12px 0 4px;
font-weight:600}input,textarea{width:100%;font:inherit;color:inherit;background:var(--bg);
border:1px solid var(--line);border-radius:6px;padding:9px}textarea{min-height:190px;
resize:vertical}button{font:inherit;font-weight:600;min-height:44px;padding:8px 18px;margin:14px 8px
0 0;border-radius:6px;border:1px solid var(--go);background:var(--go);color:var(--card);
cursor:pointer}button.quiet{background:none;color:var(--ink);border-color:var(--line)}
:focus-visible{outline:3px solid var(--go);outline-offset:2px}.wide{overflow-x:auto}
table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:7px 14px 7px 0;
border-bottom:1px solid var(--line);font-variant-numeric:tabular-nums}
"""


def e(value: Any) -> str:
    return html.escape(str(value))


def page(title: str, body: str, *, simulated: bool) -> str:
    notice = " (simulated HubSpot)" if simulated else ""
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{e(title)}</title>'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<style>{CSS}</style></head><body><header><b>Quiet accounts{notice}</b>"
            f'<a href="/">Drafts</a><a href="/monitoring">Monitoring</a></header>'
            f"<main><h1>{e(title)}</h1>{body}</main></body></html>")


def _writer(source: str) -> str:
    return "Claude" if source == "claude" else "a template"


def drafts(waiting: list[Row], done: list[Row], token: str, message: str, problem: str,
           *, can_reset: bool) -> str:
    parts = []
    if message:
        parts.append(f'<p class="card" role="status">{e(message)}</p>')
    if problem:
        parts.append(f'<p class="card bad" role="alert">{e(problem)}</p>')
    parts.append(
        f'<form method="post" action="/find"><input type="hidden" name="token" value="{e(token)}">'
        "<button>Find quiet accounts</button>"
        '<span class="soft">Drafts up to three messages. With Claude this can take a minute.'
        "</span></form>")
    if not waiting:
        parts.append('<p class="card">No drafts are waiting.</p>')
    for d in waiting:
        study = (f"<br>Related case study: {e(', '.join(d['sources']))}" if d["sources"] else "")
        fault = f'<p class="bad">{e(d["problem"])}</p>' if d["problem"] else ""
        i = e(d["id"])
        parts.append(
            f'<form class="card" method="post" action="/drafts/{i}">'
            f'<input type="hidden" name="token" value="{e(token)}"><h2>{e(d["company_name"])}</h2>'
            f'<p class="soft">Quiet for {d["quiet_days"]} days. Written by '
            f'{_writer(d["source"])}, to {e(d["contact_email"])}.</p>{fault}'
            f'<p>{e(d["reason"])}{study}</p>'
            f'<label for="s{i}">Subject</label><input id="s{i}" name="subject" required '
            f'maxlength="200" value="{e(d["subject"])}">'
            f'<label for="m{i}">Message</label><textarea id="m{i}" name="message" required '
            f'maxlength="5000">\n{e(d["message"])}</textarea>'
            '<button name="action" value="approve">Approve and create task</button>'
            '<button class="quiet" name="action" value="reject" formnovalidate>Reject</button>'
            "</form>")
    if can_reset:
        parts.append(f'<form method="post" action="/reset"><input type="hidden" name="token" '
                     f'value="{e(token)}"><button class="quiet">Start the demo again</button>'
                     "</form>")
    parts.append('<p class="soft">Approving creates a HubSpot task. No email is sent.</p>')
    if done:
        rows = [[d["company_name"], d["status"], d["decided_by"], d["task_id"] or "none",
                 d["updated_at"][:16].replace("T", " ") + " UTC"] for d in done]
        parts.append("<h2>Recently decided</h2>"
                     + table(["Company", "Result", "By", "HubSpot task", "When"], rows))
    return "".join(parts)


def table(heads: list[str], rows: list[list[Any]]) -> str:
    top = "".join(f"<th>{e(h)}</th>" for h in heads)
    body = "".join("<tr>" + "".join(f"<td>{e(c)}</td>" for c in row) + "</tr>" for row in rows)
    return (f'<div class="wide" tabindex="0"><table><thead><tr>{top}</tr></thead>'
            f"<tbody>{body}</tbody></table></div>")


def monitoring(
    runs: list[Row], decisions: dict[str, dict[str, int]], failures: list[Row],
    spent_today: float, limit: float, days: int,
) -> str:
    def cost(value: float | None) -> str:
        return "no data" if value is None else f"${value:.4f}"

    parts = [f'<p class="card">Claude today: <b>${spent_today:.2f}</b> of the ${limit:.2f} daily '
             "limit. Costs are estimates: tokens used times list price.</p>",
             f"<h2>AI runs, last {days} days</h2>"]
    if runs:
        parts.append(table(
            ["Job", "Runs", "By Claude", "Failed over to rules", "Tool calls (errors)", "Cost",
             "Cost each", "Seconds each"],
            [[r["kind"], r["runs"], r["by_claude"], r["failed"],
              f"{r['tool_calls']} ({r['tool_errors']})", cost(r["cost_usd"]), cost(r["cost_each"]),
              "no data" if r["seconds_each"] is None else f"{r['seconds_each']:.1f}"]
             for r in runs]))
    else:
        parts.append("<p>No runs yet.</p>")
    parts.append("<h2>What people did with the drafts</h2>")
    if decisions:
        parts.append(table(["Written by", "Approved as is", "Approved after edits", "Rejected"],
                           [[_writer(source), n["as is"], n["edited"], n["rejected"]]
                            for source, n in sorted(decisions.items())]))
    else:
        parts.append("<p>Nobody has decided on a draft yet.</p>")
    parts.append("<h2>Latest problems</h2>")
    if failures:
        parts.append(table(["When (UTC)", "Job", "Problem"],
                           [[f["at"][:16].replace("T", " "), f["kind"], f["error"]]
                            for f in failures]))
    else:
        parts.append("<p>None.</p>")
    return "".join(parts)
