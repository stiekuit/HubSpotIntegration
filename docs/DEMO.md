# Demo script (about 17 minutes)

**Before you start:** finish the live checklist in [SETUP.md](SETUP.md), open HubSpot on the
contacts page, run `hubspot-lead-demo serve` and sign in as `admin`, and use a lead that you haven't sent before. If the internet fails, run
`hubspot-lead-demo --no-ai demo` and
`hubspot-lead-demo --no-ai serve --simulated`, and say that HubSpot is simulated.

| Time | Show | Say |
|---|---|---|
| 1 min | The diagram in the README | "Sales reps lose time reading every enquiry. This reads them first and explains its score." |
| 2 min | `hubspot-lead-demo send examples/lead.json` | "One enquiry becomes a contact, a company, a deal and a note." |
| 2 min | The contact and its note in HubSpot | "The rep sees why it scored high, and what to do next." |
| 2 min | **Review drafts**: the reply to that enquiry | "Claude has drafted the answer. I check it, change it if needed, and approve it." |
| 1 min | Send the same file again | "Forms get submitted twice. Nothing is duplicated." |
| 3 min | **Review drafts**, then **Find quiet accounts** | "New leads are half of it. This finds past customers nobody has spoken to. Claude looks up their history and a similar project, then drafts a message." |
| 2 min | Edit a draft, approve it, and open the record in HubSpot | "Claude can't send anything. Only this button can, and it records who pressed it." With made-up accounts, add: "Sending is simulated here." |
| 1 min | **Monitor runs** | "What it costs, when it failed, and how often people change what it wrote." |
| 1 min | `decide()` in `qualifier.py` | "The AI gives marks. The business rule is ordinary code that you can test." |
| 1 min | **Compare results** | "This is how I know whether Claude is worth its cost compared with simple rules." |
| 1 min | Known limits in the README | "This is what I'd build next for production." |

## Questions to expect

**What happens when the agent makes a bad tool call?** It gets an error back and can correct
itself, up to eight turns. After that a template writes the draft, and the failure shows under
**Monitor runs**.

**Why not embeddings for the search?** There are six short documents. The search cases show
where keywords miss, so I'd know when a better search pays for itself.

**What if the AI is wrong?** The rep sees the original enquiry next to the score, and no lead is
thrown away. `evaluate` compares Claude with plain rules on
24 enquiries I wrote myself. Before real use, I'd repeat that with leads that sales has judged.

**Can someone trick it by typing instructions in the form?** They might raise their own score.
They can't make it do anything else: scoring has no tools, and code decides what is written. They
could try to steer the drafted reply, which is why a person reads every one.

**Why not send the emails without approval?** The CRM may not
hold the whole story. A person can check a draft in a minute, and can't take back a bad email.

**What would make the reconnect reasons better?** Outside signals, such as company news or a new
person in the role. Today it uses deals, notes and case studies.

**What happens when Claude or HubSpot is down?** Without Claude, keyword rules score the lead.
Without HubSpot, the caller gets an error and can safely send the lead again.

**Why not the official HubSpot Python library?** The demo needs few calls, and a small client
keeps the API version and the retry rules visible. For a larger build I'd reconsider it.

**How would it scale?** Add a queue, workers that respect HubSpot's rate limits, and batch calls.

**How would you work from an architect's design?** The parts are separate: the scorer, the HubSpot
client and the web service can each be replaced without rewriting the others.
