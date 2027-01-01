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
set -a; . ./.env; set +a
```

On Windows, in PowerShell:

```powershell
Copy-Item .env.example .env
notepad .env                # add the keys, save and close
Get-Content .env | Where-Object { $_ -match '^\w+=.' } | ForEach-Object {
  $name, $value = $_ -split '=', 2
  Set-Item "Env:$name" $value
}
```

Load the settings again in each new terminal window.

Claude Opus 5.6 is the default model and needs 30-day data retention on the Anthropic account.
If the account uses zero data retention, set `CLAUDE_MODEL=claude-opus-5-5`.

## 3. Create the custom properties

```bash
hubspot-lead-demo setup
```

This adds `ai_lead_score`, `ai_lead_tier` and `ai_last_lead_id` to contacts, and
`source_lead_id` to deals. It is safe to run again.

## 4. Send a lead

Change the email in `examples/lead.json` to a test address you own, because HubSpot may reject
the made-up `.example` domain. Then:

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

## Live checklist

- [ ] `setup` lists four properties; a second run creates nothing
- [ ] The contact shows a score and tier
- [ ] The company, deal and note are linked to the contact
- [ ] Sending the same file again says "already processed"
- [ ] The summary reads as if written by Claude, and the output says "scored by claude"
- [ ] `reactivate` lists Harbour Foods and Ridgeway College, and leaves accounts with open deals alone
- [ ] After `--save`, each has one task with the draft; a second run creates none

New deals go to the first stage of the `default` pipeline. To use another one, set
`HUBSPOT_PIPELINE`, and `HUBSPOT_DEAL_STAGE` if it shouldn't be the first stage, to the internal
IDs from the pipeline settings.

HubSpot can create a company from a contact's email domain by itself (**Settings > Objects >
Companies > Create and associate companies with contacts**). The demo waits up to 8 seconds for
that company and uses it, so the first lead from a new company takes a little longer.

## Optional: the web service

Set `LEADS_API_KEY` to a long random value, then:

```bash
hubspot-lead-demo serve
curl -X POST http://127.0.0.1:8000/leads -H "X-Api-Key: $LEADS_API_KEY" \
  -H "Content-Type: application/json" -d @examples/lead.json
```

On Windows, run the second command in a new PowerShell window with the settings loaded:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/leads -Method Post -ContentType "application/json" `
  -Headers @{ "X-Api-Key" = $env:LEADS_API_KEY } -InFile examples\lead.json
```

Call `/leads` from your server, not from browser code, or the key becomes public.

## Optional: webhooks

Service keys don't support webhooks. They need a project-based app made with the HubSpot CLI.
Set `HUBSPOT_CLIENT_SECRET` to that app's client secret, and `PUBLIC_WEBHOOK_URL` to the exact
public HTTPS address that HubSpot calls, ending in `/webhooks/hubspot`.
