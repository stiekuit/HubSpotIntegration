# HubSpot AI lead demo

A website enquiry comes in. Claude scores it, and HubSpot gets the contact, the company, a deal
when the lead is worth one, and a note that explains the score to the sales rep. For a promising
enquiry Claude also drafts a reply.

It also works on the customers you already have: it finds accounts that went quiet, works out a
reason to get in touch, and drafts a message.

A person approves each draft on a web page, and only then it is emailed to the customer, once, with a
record in HubSpot. Sending is off until you set it up: approved drafts then become HubSpot tasks. The
demo with made-up accounts only simulates it.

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

To see the web pages with made-up accounts, run
`hubspot-lead-demo --no-ai serve --simulated`, open the address it prints, and sign in as `admin`
with the password it prints.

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
  P -->|hot, warm or open deal| A[Claude agent drafts a reply]
  A <-->|search_case_studies| K[Case studies]
  A --> V[Checks in code, then a person approves]
  V -->|approved| T[One email, and a record in HubSpot]
  H -->|signed webhook| W[Signature check and log]
```

```mermaid
flowchart LR
  Q[Quiet accounts from HubSpot] --> A[Claude agent]
  A <-->|get_account_history| H[(HubSpot deals and notes)]
  A <-->|search_case_studies| K[Case studies]
  A -->|submit_draft| V{Checks in code}
  V -->|reasons| A
  V -->|passed| D[(Database: waiting drafts)]
  D --> P[A person edits, approves, rejects or deletes]
  P -->|approved| T[One email, and a record in HubSpot]
```

| File in `src/hubspot_lead_demo` | What it does |
|---|---|
| `hubspot.py` | HubSpot client: retries, upsert, search, links between records |
| `qualifier.py` | Asks Claude for marks, turns them into a tier, falls back to rules |
| `pipeline.py` | The steps for one lead, and the custom properties |
| `replies.py` | Drafts a reply to a promising enquiry |
| `reactivation.py` | Finds quiet accounts and drafts a message to each |
| `handover.py` | Sends an approved draft once after a last check, and saves it as a HubSpot task |
| `outbox.py` | The email to the customer, real or simulated |
| `agent.py` | Claude looks things up, drafts, and corrects the draft when a check fails |
| `knowledge.py`, `case_studies/` | Keyword search (BM25) over six made-up case studies |
| `claude.py`, `budget.py` | Claude settings, errors, cost of each call, and the daily limit |
| `store.py` | Database: waiting drafts, decisions and a log of AI runs |
| `web.py`, `pages.py` | The web pages: scoring, approval, results, monitoring |
| `guest.py` | The public sign-in and its limits |
| `charts.py` | The charts on the results and monitoring pages |
| `evaluate.py`, `eval_cases/` | Test cases that compare Claude with the rules |
| `app.py`, `server.py`, `webhooks.py` | HTTP service, its hosted version, webhook signature check |
| `fake_hubspot.py` | Simulated HubSpot for the demo and tests |
| `cli.py` | The commands: `demo`, `check`, `setup`, `send`, `reactivate`, `seed`, `evaluate`, `serve` |

## Scoring

Claude gives 0-10 marks for fit, intent and urgency. Code calculates
`fit x 4 + intent x 4 + urgency x 2`:

| Score | Tier | Deal created? |
|---|---|---|
| 70 or more | hot | yes |
| 40 to 69 | warm | yes |
| under 40 | cold | no |

The weights and limits are starting values, not tuned on real leads.

Someone who already has an open deal gets no second one: the new enquiry's note and reply go to
that deal. While it is open, the contact keeps its highest score.

## Replying to new enquiries

A hot or warm enquiry, or any enquiry from someone with an open deal, gets a drafted reply on the
**Review drafts** page. Claude can search the case studies, and the same checks in code apply as
below. Without Claude, a template is used. A person edits, approves, rejects or deletes the reply.
An approved one is emailed, and a finished HubSpot task holds its text, linked to the contact, company and deal, for the owner of
the contact or company. Approval stops when someone has already been in touch, or the deal is
closed.

## Reconnecting with quiet accounts

`hubspot-lead-demo reactivate` goes through these steps:

1. **Find:** companies with a deal and no logged contact for 180 days. Change it with `--days`.
2. **Check:** leave out accounts with an open deal, accounts that got a reconnect task in the same
   period, and contacts who unsubscribed or whose address bounced.
3. **Rank:** past customers with the most won business come first. `--limit` sets how many.
4. **Draft:** Claude looks up the account's deals and notes, searches the case studies, and writes
   a short email. Code checks it for placeholders, numbers that are in no source, case studies it
   never looked up, and quoted internal notes. A draft that fails goes back with the reasons.
   Without Claude, a template does it.
5. **Hand over:** on the approval page, a person edits, approves, rejects or deletes each
   draft, and an approved one is emailed and recorded as a finished task in HubSpot. Edits can be saved for later.
   A rejected account is left alone for 180 days; a deleted draft lets it be found again.
   Approval looks at HubSpot again, and stops when the contact has unsubscribed, someone has been
   in touch, or a deal has opened since the draft was written.

The command does not use the page: `--save` creates the tasks straight away, marked as unchecked
drafts, and without it you only see a preview.

## Sending an approved draft

Approving sends the email when `RESEND_API_KEY`, `EMAIL_FROM` and `EMAIL_REPLY_TO` are set. Without
them, approving saves an open task, and the salesperson sends the email.

- **Who never gets one:** anyone who unsubscribed in HubSpot, whose address bounced, or who was
  contacted since the draft was written. HubSpot is checked at the moment of approval.
- **Once only:** the draft is marked before the email goes, and its id goes along, so Resend ignores
  a repeat within 24 hours. After that, a send with an unclear result is not repeated.
- **If sending fails:** the draft keeps waiting and says why. If HubSpot fails after the email has
  gone, trying again only saves the record.
- **Added by code:** the sender's name, and for quiet accounts a line on how to hear no more. The
  approver sees both.
- **Simulated:** with `SIMULATED=1` or `serve --simulated`, no email can leave. In a real HubSpot
  account, made-up addresses such as `.example.com` are not emailed either.

## Does Claude beat the rules?

`hubspot-lead-demo evaluate` runs 24 enquiries, 16 case study searches, 4 quiet accounts and 4
replies, and prints quality, cost and time. The **Compare results** page shows each enquiry. Results from one run
on 2 January 2027 with Claude Opus 5.6:

| Measure | Rules | Claude |
|---|---|---|
| Right tier (24 enquiries) | 8 | 24 |
| Right decision on creating a deal | 10 | 24 |
| Hot leads scored cold (of 7) | 4 | 0 |
| Right case study first (16 searches) | 11 | uses the same search |
| Right case study in the top three | 12 | uses the same search |
| Drafts that passed the checks (4 accounts) | not measured | 4 |
| Right case study in the draft, or rightly none | not measured | 4 |
| Cost and time per enquiry | none | about $0.006 and 1.7 seconds |
| Cost and time per draft | none | about $0.027 and 5.8 seconds |

The enquiries and their expected answers were written for this demo, not taken from real sales
data. They show whether a change helps or hurts, not how accurate the scores would be in a real
business. A full score on 24 written cases is not proof of full accuracy, and another run can differ.
Costs are estimates: tokens used times list price.

## Running it

- **Control:** on the web page, a draft reaches HubSpot or a customer only after a signed-in person approves it.
  A scored enquiry is written at once, as it would be from a website form. The
  name of the person who signed in is saved with the decision. Two people approving the same draft create one
  task.
- **People:** each person has their own sign-in. Viewers look, reviewers also score enquiries and
  decide on drafts, and admins also manage people and settings. The server checks the role on every
  request, so a new role or a removal counts at once. `admin` with `ADMIN_PASSWORD` always works, so
  nobody can lock everyone out. Each copy of the demo has its own database, so a person added on a PC
  can't sign in to a hosted copy until they are added there too.
- **Guests:** the demo with made-up accounts can have one public sign-in. Guests look around and score
  two enquiries per minute between them. They never see what others typed, and nothing of theirs is
  saved.
- **Alerts:** under **Settings** an admin picks who gets an email, and for what: Claude failed,
  HubSpot did not answer, spending near the daily limit, a new draft, a draft that waited too long,
  and a daily summary. The same alert repeats only after a set number of hours. Alerts never hold a
  customer's name, address or words.
- **Cost:** every AI run is logged with tokens, cost, time and errors. At `DAILY_AI_BUDGET_USD`
  (2 by default), rules and templates take over until the next day, UTC.
- **Failure:** if HubSpot fails during an approval, the draft goes back to waiting. Trying again
  first looks for a task that was already created.
- **Monitoring:** `/monitoring` shows cost, failures, what people did with the drafts, and why they
  rejected some.
  `/healthz` answers 503 when the database is down.
- **Privacy:** the run log holds IDs and numbers only. The drafts table does hold the contact's
  email address and the message, until the draft is deleted.
- **Old drafts:** a draft is deleted 90 days after its last change. An admin can choose 30 to 365
  days. For a quiet account somebody decided on, HubSpot's numbers and the decision stay for 180
  days, or the account would be contacted again too soon.

## Design decisions

| Decision | Reason |
|---|---|
| HubSpot API version `2026-03` | HubSpot has announced that support for v1-v3 ends in September 2027 |
| The model scores, code decides | The rules can be read, tested and changed without touching a prompt |
| The enquiry is treated as untrusted | A visitor can type instructions. Scoring has no tools, and its reply must fit a fixed format. An enquiry could still sway its own score |
| Name and email fields are not sent to Claude | They aren't needed for scoring. Anything typed in the message itself is sent |
| Only an approval sends an email | A wrong message to a past customer costs more than a minute of checking |
| The email goes before the HubSpot record | A missing record can be added later. An email can't be taken back or safely guessed |
| "Quiet" uses HubSpot's Last Contacted date | By HubSpot's definition it ignores notes and tasks, so the demo's own records don't reset it |
| Deal history goes to Claude without the contact's name and email | They aren't needed for the draft. Code adds the greeting. Company and deal names, lost reasons and notes are sent |
| Notes are cleaned before Claude sees them | Email addresses, phone numbers and the contact's first name are removed. Other personal details typed into a note are not recognised |
| The agent has three narrow tools | It can read one account, search case studies and hand in a draft. It cannot write to HubSpot or send anything |
| Keyword search instead of embeddings | Six short documents don't need another service. The search cases show where it misses, which is the reason to change it |
| Rules take over if Claude fails | An AI outage must not lose a lead |
| `ai_last_lead_id` is written last | It marks the lead as done, so an interrupted lead can be sent again |
| Creates are not retried after a 5xx | The first try may have worked, and a retry could make a duplicate |

## Known limits

- Answers go to the mailbox in `EMAIL_REPLY_TO`. Neither they nor the sent email count as contact in
  HubSpot's Last Contacted date, and bounces are not written back to HubSpot.
- A request to hear no more must be set in HubSpot by a person.
- Sending to customers has only run against a simulated mail service so far.
- An account looks quiet if nobody logged their calls and emails in HubSpot.
- Reasons come only from deals, notes and case studies. It doesn't look for outside news.
- `reactivate` checks up to 200 companies a run, and ranking ignores differences in currency.
- A task has an assignee only if the company has an owner in HubSpot.
- The whole flow has run once from a PC against a HubSpot test account: Claude scored two enquiries,
  and a person approved one of Claude's drafts, which became a task. That was before replies to new
  enquiries were added. What happens when Claude fails
  has only been tested with scripted answers.
- A double click is caught when one copy of the app is running. Several copies could still save a
  second note, or pay for the same draft twice.
- The demo runs online with the simulated HubSpot. It has not run online against a real account, and
  the Docker image has only been built and started in the automatic checks.
- The daily limit is checked before each job, so one job can go over it by its own cost. Runs at
  the same moment can add to that.
- Wrong passwords are slowed down but not blocked, and there is no second step at sign-in. For
  production, use the company's single sign-on.
- Alerts come from the app itself, so it can't report that it is down. Point an outside monitor at
  `/healthz` for that. Sending has only been tested against a simulated mail service.
- Only the web pages and `/leads` raise alerts. The commands don't.
- If HubSpot takes longer than the 8-second wait to create its own company for a new contact, the
  demo creates one too, which leaves a duplicate.
- HubSpot doesn't enforce unique company domains, and search can lag. Two new leads from the same
  company at the same moment can create two companies.
- If the last step fails after the note is saved, sending the lead again adds a second note.
- After 30 days only a contact's most recent lead is remembered as done. Sending an older one again
  then adds a note and a reply draft.
- Replies by Claude have not been measured yet. `evaluate` writes four of them to read.
- Webhooks are checked and logged. Nothing acts on them yet.
- `/leads` answers after all HubSpot calls finish. For production, put a queue in front.
