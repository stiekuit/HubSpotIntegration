"""Keep AI spending inside a daily limit, and write every run to the log."""

import logging
from datetime import UTC, datetime

from .alerts import Alerts
from .claude import Usage
from .store import Store

log = logging.getLogger(__name__)
LIMIT = "daily limit"


def _today() -> datetime:
    return datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)


class Budget:
    """Without a store, nothing is logged and there is no limit."""

    def __init__(self, store: Store | None = None, daily_usd: float = 0,
                 alerts: Alerts | None = None, *, share: float = 1) -> None:
        """share: how much of the daily limit may be spent by anyone before this stops."""
        self._store = store
        self._alerts = alerts
        self._daily_usd = daily_usd
        self._share = share

    def allows(self, usage: Usage) -> bool:
        """Checked before each job, so the last job of the day can go slightly over."""
        if not self._store:
            return True
        if self._store.spent_since(_today()) < self._daily_usd * self._share:
            return True
        usage.fail(f"{LIMIT} of ${self._daily_usd * self._share:g} reached")
        return False

    def record(self, kind: str, reference: str, by_claude: bool, usage: Usage) -> None:
        if self._store:
            self._store.record(kind, reference, "claude" if by_claude else "rules", usage)
        if self._store and self._alerts:
            if usage.error and not usage.error.startswith(LIMIT):
                self._alerts.claude_failed(usage.error)
            if usage.cost_usd:
                self._alerts.spent(self._store.spent_since(_today()), self._daily_usd)
