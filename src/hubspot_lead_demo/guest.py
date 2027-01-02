"""One shared sign-in for the public demo, whose name and password anyone may know.

A guest looks around and scores enquiries, a few each minute for all guests together. Strangers
share it, so a guest never sees what other people typed or decided, and nothing a guest types is
saved. It exists only while HubSpot is simulated.
"""

from datetime import UTC, datetime, timedelta

import anthropic

from .budget import Budget
from .config import Settings
from .fake_hubspot import FakeHubSpot
from .hubspot import HubSpotClient
from .models import Lead
from .pages import EXAMPLES, FIELDS
from .qualifier import Qualifier
from .reactivation import Reactivator, add_samples, draft_row
from .replies import reply_row, reply_with_rules
from .store import Row, Store, stamp

WINDOW = timedelta(minutes=1)
# Guests can use up this part of the daily limit for Claude. The rest is kept for everyone else.
SHARE = 0.5


class Guest:
    def __init__(self, settings: Settings, store: Store, claude: anthropic.Anthropic | None,
                 budget: Budget) -> None:
        self._store = store
        self.per_minute = settings.guest_scores_per_minute
        self.qualifier = Qualifier(claude, settings.model, budget)

    def may_score(self) -> bool:
        """Takes one of the places for this minute. They are in the database, because the hosted
        demo runs as several copies."""
        before = stamp(datetime.now(UTC) - WINDOW)
        return any(self._store.claim_alert(f"guest {place}", before)
                   for place in range(self.per_minute))

    @staticmethod
    def drafts() -> list[Row]:
        """Examples made on the spot from the made-up accounts, not the drafts that wait for the
        reviewers: those can hold names and words that somebody typed."""
        lead = Lead(**dict(zip(FIELDS, EXAMPLES[0][1:], strict=True)))
        rows = [reply_row(lead, reply_with_rules(Qualifier(None, "").qualify(lead)), "rules")]
        hubspot = HubSpotClient("simulated", transport=FakeHubSpot().transport())
        try:
            now = datetime.now(UTC)
            add_samples(hubspot, "default", now)
            found = Reactivator(hubspot, None, "", now=now).run()
            rows += [draft_row(s) for s in found.suggestions]
        finally:
            hubspot.close()
        return [{**row, "id": "example", "problem": ""} for row in rows]
