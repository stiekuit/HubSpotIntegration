"""Keep AI spending inside a daily limit, and write every run to the log."""

import logging
from datetime import UTC, datetime

from .claude import Usage
from .store import Store

log = logging.getLogger(__name__)


class Budget:
    """Without a store, nothing is logged and there is no limit."""

    def __init__(self, store: Store | None = None, daily_usd: float = 0) -> None:
        self._store = store
        self._daily_usd = daily_usd

    def allows(self, usage: Usage) -> bool:
        """Checked before each job, so the last job of the day can go slightly over."""
        if not self._store:
            return True
        today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        if self._store.spent_since(today) < self._daily_usd:
            return True
        usage.fail(f"daily limit of ${self._daily_usd:g} reached")
        return False

    def record(self, kind: str, reference: str, by_claude: bool, usage: Usage) -> None:
        if self._store:
            self._store.record(kind, reference, "claude" if by_claude else "rules", usage)
