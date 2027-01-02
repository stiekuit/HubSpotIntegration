# Connect a real HubSpot account

Use a test account, not one that holds customer data.

## 1. Create a HubSpot service key

HubSpot no longer allows new legacy private apps, so this uses a service key.

1. In HubSpot, open **Development > Keys > Service keys**. In some accounts it is under
   **Settings > Integrations > Service Keys**.
2. Select **Create service key** and add these scopes:
   - `crm.objects.contacts.read` and `crm.objects.contacts.write`
   - `crm.objects.companies.read` and `crm.objects.companies.write`
   - `crm.objects.deals.read` and `crm.objects.deals.write`
   - `crm.schemas.contacts.write` and `crm.schemas.deals.write` (only for `setup`)
3. Copy the key. If HubSpot answers 403, its message names the scope that is missing.

## 2. Fill in the settings

```bash
cp .env.example .env        # then add HUBSPOT_ACCESS_TOKEN and ANTHROPIC_API_KEY
hubspot-lead-demo check
```

On Windows, in PowerShell:

```powershell
Copy-Item .env.example .env
notepad .env                # add the keys, save and close
.\.venv\Scripts\hubspot-lead-demo.exe check
```

The commands read `.env` by themselves. A setting that is already in the terminal wins over the
file, so open a new terminal after you change a key. `check` makes one small call to HubSpot and
one to Claude, and says which one fails and why. The Claude call costs a fraction of a cent.

Claude Opus 5.6 is the default model and needs 30-day data retention on the Anthropic account.
If the account uses zero data retention, set `CLAUDE_MODEL=claude-opus-5-5`.

## 3. Create the custom properties

```bash
hubspot-lead-demo setup
```

This adds `ai_lead_score`, `ai_lead_tier` and `ai_last_lead_id` to contacts, and
`source_lead_id` to deals. It is safe to run again.

## 4. Send a lead

`examples/lead.json` holds a made-up enquiry. Keep its address ending in `.example.com`, or use a
test address you own: HubSpot refuses addresses that end in `.example`. Then:

```bash
hubspot-lead-demo send examples/lead.json
```

## 5. Find accounts that went quiet

A new test account has no old customers, so add two made-up ones first. Use `seed` only in a test
account.

```bash
hubspot-lead-demo seed
hubspot-lead-demo reactivate           # preview, writes nothing
hubspot-lead-demo reactivate --save    # creates the tasks
```

Wait a minute after `seed`, because HubSpot's search takes a moment to catch up. The tasks appear
on the company and contact, and under **Tasks**. According to HubSpot's documentation the contact
scopes above also cover tasks. If HubSpot answers 403, add the scope that its message names.

## 6. Use the web pages

```bash
hubspot-lead-demo serve                  # real HubSpot
hubspot-lead-demo serve --simulated      # made-up accounts
```

Open http://127.0.0.1:8000 and sign in as `admin` with `ADMIN_PASSWORD`, or with the password it
prints if you didn't set one. Add other people under **Settings**, each with a role. Under **Review drafts**, select **Find quiet accounts**, edit a
draft, and approve it. The task appears in HubSpot. **Score an enquiry** writes its contact,
company, deal and note to HubSpot too, and puts a drafted reply under **Review drafts** when the
enquiry is promising. Cost and failures are under **Monitor runs**.

An account that already has a reconnect task is left out for 180 days. To repeat this with the
`seed` accounts, delete their tasks in HubSpot first. The page lists the accounts it left alone and
why. An account whose draft you rejected stays out for 180 days. Delete the draft instead if you
want the account to be found again.

## 7. Compare Claude with the rules

```bash
hubspot-lead-demo evaluate --output results.txt
```

It makes about 50 calls to Claude, prints what they cost, and doesn't touch HubSpot. When all
enquiries have run, it saves `src/hubspot_lead_demo/eval_cases/claude_run.json`, which adds Claude's
column to the **Compare results** page. Commit that file to show the results online. Update the
table in the README with the results, including the bad ones.

## Live checklist

- [ ] `setup` lists four properties; a second run creates nothing
- [ ] The contact shows a score and tier
- [ ] The company, deal and note are linked to the contact
- [ ] Sending the same file again says "already processed"
- [ ] The summary reads as if written by Claude, and the output says "scored by claude"
- [ ] `reactivate` lists Harbour Foods and Ridgeway College, and leaves accounts with open deals alone
- [ ] After `--save`, each has one task with the draft; a second run creates none
- [ ] `check` says ok for HubSpot and Claude
- [ ] A hot enquiry puts one reply under **Review drafts**, and approving it creates one task
- [ ] A draft on the web page says "Written by Claude", and approving it creates one task

New deals go to the first stage of the `default` pipeline. To use another one, set
`HUBSPOT_PIPELINE`, and `HUBSPOT_DEAL_STAGE` if it shouldn't be the first stage, to the internal
IDs from the pipeline settings.

HubSpot can create a company from a contact's email domain by itself (**Settings > Objects >
Companies > Create and associate companies with contacts**). The demo waits up to 8 seconds for
that company and uses it, so the first lead from a new company takes a little longer.

## Optional: the web service

`serve` also accepts leads from a website form. Set `LEADS_API_KEY` to a long random value, then:

```bash
hubspot-lead-demo serve
curl -X POST http://127.0.0.1:8000/leads -H "X-Api-Key: $LEADS_API_KEY" \
  -H "Content-Type: application/json" -d @examples/lead.json
```

On Windows, run the second command in a new PowerShell window, with your `LEADS_API_KEY` in place of `...`:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/leads -Method Post -ContentType "application/json" `
  -Headers @{ "X-Api-Key" = "..." } -InFile examples\lead.json
```

Call `/leads` from your server, not from browser code, or the key becomes public.

## Optional: webhooks

Service keys don't support webhooks. They need a project-based app made with the HubSpot CLI.
Set `HUBSPOT_CLIENT_SECRET` to that app's client secret, and `PUBLIC_WEBHOOK_URL` to the exact
public HTTPS address that HubSpot calls, ending in `/webhooks/hubspot`.

## Optional: put it online

This makes the sign-in page reachable for anyone who has the address. Start with `SIMULATED=1`:
visitors see made-up accounts, and no HubSpot key is needed.

1. Create a PostgreSQL database, for example with Neon or Supabase, and copy its connection
   address. On Supabase, use the **Transaction pooler** address.
2. In Vercel, import this repository as a new project and keep the detected settings. If Vercel
   can't be given access to the repository, deploy a folder with the four files below instead.
3. Before the first deployment, add these environment variables:

| Name | Value |
|---|---|
| `DATABASE_URL` | the PostgreSQL address |
| `ADMIN_PASSWORD` | 12 characters or more, used nowhere else |
| `SIMULATED` | `1` |
| `ANTHROPIC_API_KEY` | your Claude key; leave it out to use templates |
| `GUEST_PASSWORD` | optional: lets anyone sign in as `guest` with this password, see below |
| `SITE_TITLE` | the name at the top of the pages, for example with your own name |
| `DAILY_AI_BUDGET_USD` | what Claude may cost per day, for example `1` |
| `RESEND_API_KEY` | for alerts by email: a Resend key with sending access only |
| `ALERT_FROM` | the sender, for example `CRM demo <alerts@mail.example.com>`, on a domain verified in Resend |
| `ALERT_EMAILS` | who gets the alerts at first; admins change it under **Settings** |
| `EMAIL_FROM`, `EMAIL_REPLY_TO` | only with a real HubSpot account, see below: who approved drafts come from, and who gets the answers |
| `CRON_SECRET` | optional: 16 letters and numbers or more, which Vercel then sends with the daily job |

4. Deploy, open `/healthz`, then sign in on the main page.

To use the real HubSpot account, replace `SIMULATED` with `HUBSPOT_ACCESS_TOKEN`. The tables are
created on the first start. If a setting is missing, the log names it. Set a spending limit in the
Claude Console too, as a second stop.

### A sign-in for the public

Set `GUEST_PASSWORD` to a password you are happy to publish. A guest can open every page except
Settings and can score enquiries: two per minute, counted over all guests together. Change that with
`GUEST_SCORES_PER_MINUTE`, where `0` means looking only. Opening pages is not limited.

Guests see example drafts, not the real ones, because those can hold what other people typed. What a
guest types is not saved. Guests get keyword rules once half the daily limit for Claude is spent, so
the rest stays for the others. The sign-in works only while HubSpot is simulated. To close it, remove
the setting and deploy again.

### Emailing approved drafts

With a real HubSpot account, approving a draft can email the customer. Set all three, in `.env` or in
Vercel: `RESEND_API_KEY`, `EMAIL_FROM` (a name and an address on a domain verified in Resend) and
`EMAIL_REPLY_TO` (a mailbox that a person reads). The button then says **Approve and send**.

`hubspot-lead-demo check` says whether it is on. Try it first with an enquiry from your own address.
Leave the two `EMAIL_` settings empty to get a HubSpot task instead. While HubSpot is simulated, no
email is ever sent to a customer.

To deploy without connecting Vercel to GitHub, use these four files. Put the full id of the commit
you want in place of `COMMIT`, and change it to release a new version.

`app.py`

```python
from fastapi import FastAPI

from hubspot_lead_demo.server import create

app: FastAPI = create()
```

`requirements.txt`

```text
fastapi>=0.115
hubspot-ai-lead-demo @ https://github.com/stiekuit/HubSpotIntegration/archive/COMMIT.zip
```

`.python-version` holds `3.13`, and `vercel.json` gives each request up to five minutes and
runs the daily job:

```json
{
  "functions": { "app.py": { "maxDuration": 300 } },
  "crons": [{ "path": "/tasks/daily", "schedule": "0 5 * * *" }]
}
```

The daily job deletes old drafts, checks for drafts that waited too long, and sends the summary of
the day before. Times are UTC, and Vercel's free plan may start it at any minute of that hour. On
another host, have a scheduler open `/tasks/daily` once a day. It does its work once per day, however
often it is called. Opening **Review drafts** also deletes old drafts.

A changed setting takes effect with the next deployment.

Any host that runs containers works with the same settings, using the `Dockerfile`. To remove the
site, delete the project and the database.
