# HubSpot AI lead demo

A website enquiry comes in. Claude scores it, and HubSpot gets the contact, the company, a deal
when the lead is worth one, and a note that explains the score to the sales rep.

## Try it in two minutes, with no accounts

Python 3.11 or later is needed. Run these inside the project folder.

**Windows (PowerShell)**

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\hubspot-lead-demo.exe --no-ai demo
.\.venv\Scripts\python.exe -m pytest
```

On Windows, wherever the guides say `hubspot-lead-demo`, type
`.\.venv\Scripts\hubspot-lead-demo.exe`.

**Mac or Linux**

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
hubspot-lead-demo --no-ai demo                     # simulated HubSpot, keyword scoring
pytest
```

With `ANTHROPIC_API_KEY` set, `hubspot-lead-demo demo` uses Claude for the scoring.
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
| `app.py`, `webhooks.py` | HTTP service and webhook signature check |
| `fake_hubspot.py` | Simulated HubSpot for the demo and tests |
| `cli.py` | The `demo`, `setup`, `send` and `serve` commands |

## Scoring

Claude gives 0-10 marks for fit, intent and urgency. Code calculates
`fit x 4 + intent x 4 + urgency x 2`:

| Score | Tier | Deal created? |
|---|---|---|
| 70 or more | hot | yes |
| 40 to 69 | warm | yes |
| under 40 | cold | no |

The weights and limits are starting values, not tuned on real leads.

## Design decisions

| Decision | Reason |
|---|---|
| HubSpot API version `2026-03` | HubSpot has announced that support for v1-v3 ends in September 2027 |
| The model scores, code decides | The rules can be read, tested and changed without touching a prompt |
| The enquiry is treated as untrusted | A visitor can type instructions. The model has no tools, and its reply must fit a fixed format. An enquiry could still sway its own score |
| Name and email fields are not sent to Claude | They aren't needed for scoring. Anything typed in the message itself is sent |
| Rules take over if Claude fails | An AI outage must not lose a lead |
| `ai_last_lead_id` is written last | It marks the lead as done, so an interrupted lead can be sent again |
| Creates are not retried after a 5xx | The first try may have worked, and a retry could make a duplicate |

## Known limits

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
