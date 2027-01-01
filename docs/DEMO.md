# Demo script (about 10 minutes)

**Before you start:** finish the live checklist in [SETUP.md](SETUP.md), open HubSpot on the
contacts page, and use a lead that you haven't sent before. If the internet fails, run
`hubspot-lead-demo --no-ai demo`, and say that HubSpot is simulated.

| Time | Show | Say |
|---|---|---|
| 1 min | The diagram in the README | "Sales reps lose time reading every enquiry. This reads them first and explains its score." |
| 2 min | `hubspot-lead-demo send examples/lead.json` | "One enquiry becomes a contact, a company, a deal and a note." |
| 2 min | The contact and its note in HubSpot | "The rep sees why it scored high, and what to do next." |
| 1 min | Send the same file again | "Forms get submitted twice. Nothing is duplicated." |
| 2 min | `decide()` in `qualifier.py` | "The AI gives marks. The business rule is ordinary code that you can test." |
| 1 min | `pytest` | "This includes failures: rate limits, outages and forged webhooks." |
| 1 min | Known limits in the README | "This is what I'd build next for production." |

## Questions to expect

**What if the AI is wrong?** The rep sees the original enquiry next to the score, and no lead is
thrown away. Before real use, I'd compare scores with leads that sales has already judged.

**Can someone trick it by typing instructions in the form?** They might raise their own score.
They can't make it do anything else: the model has no tools, and code decides what is written.

**What happens when Claude or HubSpot is down?** Without Claude, keyword rules score the lead.
Without HubSpot, the caller gets an error and can safely send the lead again.

**Why not the official HubSpot Python library?** The demo needs few calls, and a small client
keeps the API version and the retry rules visible. For a larger build I'd reconsider it.

**How would it scale?** Add a queue, workers that respect HubSpot's rate limits, and batch calls.

**How would you work from an architect's design?** The parts are separate: the scorer, the HubSpot
client and the web service can each be replaced without rewriting the others.
