# HubSpot AI lead demo

A website enquiry comes in. Claude scores it, and HubSpot gets the contact, the company, a deal
when the lead is worth one, and a note that explains the score to the sales rep.

It also works on the customers you already have: it finds accounts that went quiet, works out a
reason to get in touch, and leaves a drafted message as a HubSpot task for a person to check.

## Try it in two minutes, with no accounts

Python 3.11 or later is needed. Run these inside the project folder.

**Windows (PowerShell)**

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\hubspot-lead-demo.exe --no-ai demo
.\.venv\Scripts\hubspot-lead-demo.exe --no-ai reactivate --simulated --save
.\.venv\Scripts\python.exe -m pytest
```

On Windows, wherever the guides say `hubspot-lead-demo`, type
`.\.venv\Scripts\hubspot-lead-demo.exe`.

**Mac or Linux**

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
hubspot-lead-demo --no-ai demo                     # simulated HubSpot, keyword scoring
hubspot-lead-demo --no-ai reactivate --simulated --save
pytest
```

With `ANTHROPIC_API_KEY` set, `hubspot-lead-demo demo` uses Claude for the scoring. `reactivate` uses it for the
drafts.
To use a real HubSpot account, follow [docs/SETUP.md](docs/SETUP.md).
For the presentation, use [docs/DEMO.md](docs/DEMO.md).

## How it works

```mermaid
flowchart LR
  F[Website form] -->|POST /leads| P[Pipeline]
  P -->|company, role, message| C[Claude]
  C -->|three marks and a summary| R[Tier rules in code]
  R --> P
  P --> H[(HubSpot: contact, company, deal, note)]
  H -->|signed webhook| W[Signature check and log]
```

| File in `src/hubspot_lead_demo` | What it does |
|---|---|
| `hubspot.py` | HubSpot client: retries, upsert, search, links between records |
| `qualifier.py` | Asks Claude for marks, turns them into a tier, falls back to rules |
| `pipeline.py` | The steps for one lead, and the custom properties |
| `reactivation.py` | Finds quiet accounts, drafts a message, saves it as a task |
| `claude.py` | The one place that calls Claude |
| `app.py`, `webhooks.py` | HTTP service and webhook signature check |
| `fake_hubspot.py` | Simulated HubSpot for the demo and tests |
| `cli.py` | The `demo`, `setup`, `send`, `reactivate`, `seed` and `serve` commands |

## Scoring

Claude gives 0-10 marks for fit, intent and urgency. Code calculates
`fit x 4 + intent x 4 + urgency x 2`:

| Score | Tier | Deal created? |
|---|---|---|
| 70 or more | hot | yes |
| 40 to 69 | warm | yes |
| under 40 | cold | no |

The weights and limits are starting values, not tuned on real leads.

## Reconnecting with quiet accounts

`hubspot-lead-demo reactivate` goes through these steps:

1. **Find:** companies with a deal and no logged contact for 180 days. Change it with `--days`.
2. **Check:** leave out accounts with an open deal, accounts that got a reconnect task in the same
   period, and contacts who unsubscribed or whose address bounced.
3. **Rank:** past customers with the most won business come first. `--limit` sets how many.
4. **Draft:** Claude picks a reason from the deal history and writes a short email. Without
   Claude, a template does it.
5. **Hand over:** with `--save`, each draft becomes an email task on the company and contact.
   Without it, you only see a preview.

It never sends an email. A salesperson checks the draft and decides.

## Design decisions

| Decision | Reason |
|---|---|
| HubSpot API version `2026-03` | HubSpot has announced that support for v1-v3 ends in September 2027 |
| The model scores, code decides | The rules can be read, tested and changed without touching a prompt |
| The enquiry is treated as untrusted | A visitor can type instructions. The model has no tools, and its reply must fit a fixed format. An enquiry could still sway its own score |
| Name and email fields are not sent to Claude | They aren't needed for scoring. Anything typed in the message itself is sent |
| Drafts become tasks, never emails | A wrong message to a past customer costs more than a minute of checking |
| "Quiet" uses HubSpot's Last Contacted date | By HubSpot's definition it ignores notes and tasks, so the demo's own records don't reset it |
| Deal history goes to Claude without the contact's name and email | They aren't needed for the draft. Code adds the greeting. Company and deal names and lost reasons are sent |
| Rules take over if Claude fails | An AI outage must not lose a lead |
| `ai_last_lead_id` is written last | It marks the lead as done, so an interrupted lead can be sent again |
| Creates are not retried after a 5xx | The first try may have worked, and a retry could make a duplicate |

## Known limits

- `reactivate` and `seed` have only run against the simulated HubSpot so far.
- An account looks quiet if nobody logged their calls and emails in HubSpot.
- Reasons come only from the deal history in HubSpot. It doesn't look for outside news.
- `reactivate` checks up to 200 companies a run, and ranking ignores differences in currency.
- A task has an assignee only if the company has an owner in HubSpot.
- Tested in a HubSpot test account with keyword scoring. Scoring by Claude has not been run live yet.
- If HubSpot takes longer than the 8-second wait to create its own company for a new contact, the
  demo creates one too, which leaves a duplicate.
- HubSpot doesn't enforce unique company domains, and search can lag. Two new leads from the same
  company at the same moment can create two companies.
- If the last step fails after the note is saved, sending the lead again adds a second note.
- Only a contact's most recent lead is remembered as done. Sending an older one again adds a note,
  but no second deal.
- Webhooks are checked and logged. Nothing acts on them yet.
- `/leads` answers after all HubSpot calls finish. For production, put a queue in front, and add
  monitoring and a data retention policy.
