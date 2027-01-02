"""The database: every AI run, each enquiry's score, and the drafts that wait for a person.

SQLite on a PC, PostgreSQL when hosted. The SQL is written to work on both.
No enquiry text, names or emails go into the run log. Drafts hold what the approver must see.
A score holds the summary that is also in the HubSpot note, for SCORE_DAYS. Old drafts are deleted
by clear_old. People's passwords are hashed before they get here.
"""

import json
import secrets
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

from .claude import Usage
from .models import SyncResult

Row = dict[str, Any]
SCORE_DAYS = 30
ALERT_DAYS = 90
LEFT_ALONE_DAYS = 180  # how long a decision keeps an account out of the search

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS runs (
        id TEXT PRIMARY KEY, at TEXT NOT NULL, kind TEXT NOT NULL, reference TEXT NOT NULL,
        source TEXT NOT NULL, model TEXT NOT NULL, input_tokens INTEGER NOT NULL,
        output_tokens INTEGER NOT NULL, cost_usd DOUBLE PRECISION NOT NULL,
        seconds DOUBLE PRECISION NOT NULL, calls INTEGER NOT NULL, tool_calls INTEGER NOT NULL,
        tool_errors INTEGER NOT NULL, error TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS runs_at ON runs (at)",
    """CREATE TABLE IF NOT EXISTS scores (
        lead_id TEXT PRIMARY KEY, at TEXT NOT NULL, result TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS last_search (
        id TEXT PRIMARY KEY, skipped TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS drafts (
        id TEXT PRIMARY KEY, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        status TEXT NOT NULL, company_id TEXT NOT NULL, company_name TEXT NOT NULL,
        contact_id TEXT NOT NULL, contact_email TEXT NOT NULL, owner_id TEXT NOT NULL,
        quiet_days INTEGER NOT NULL, source TEXT NOT NULL, reason TEXT NOT NULL,
        sources TEXT NOT NULL, subject TEXT NOT NULL, message TEXT NOT NULL,
        original TEXT NOT NULL, decided_by TEXT NOT NULL DEFAULT '',
        task_id TEXT NOT NULL DEFAULT '', problem TEXT NOT NULL DEFAULT '')""",
    """CREATE TABLE IF NOT EXISTS users (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, sign_in TEXT NOT NULL UNIQUE,
        role TEXT NOT NULL, password TEXT NOT NULL, version TEXT NOT NULL,
        created_at TEXT NOT NULL)""",
    "CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT NOT NULL)",
    # When each kind of alert was last sent, and the list of sent alerts
    "CREATE TABLE IF NOT EXISTS alert_times (name TEXT PRIMARY KEY, at TEXT NOT NULL)",
    """CREATE TABLE IF NOT EXISTS alerts (
        id TEXT PRIMARY KEY, at TEXT NOT NULL, title TEXT NOT NULL,
        recipients INTEGER NOT NULL, problem TEXT NOT NULL)""",
]
# Added after the first version. A database made before then gets them when the app starts.
ADDED = {"kind": "'reconnect'", "lead_id": "''", "deal_id": "''", "enquiry": "''",
         "reject_reason": "''", "cleared": "''",
         # When sending began, when it worked, and the mail service's id
         "send_started": "''", "sent_at": "''", "mail_id": "''"}
INDEXES = [
    "DROP INDEX IF EXISTS one_open_draft",
    # Two people pressing the button at once must not queue the same company twice.
    """CREATE UNIQUE INDEX IF NOT EXISTS one_open_reconnect ON drafts (company_id)
        WHERE kind = 'reconnect' AND status IN ('pending', 'approving')""",
    """CREATE UNIQUE INDEX IF NOT EXISTS one_reply ON drafts (lead_id)
        WHERE kind = 'reply' AND status IN ('pending', 'approving')""",
]


def stamp(moment: datetime | None = None) -> str:
    """One fixed format in UTC, so text order is time order."""
    return (moment or datetime.now(UTC)).astimezone(UTC).isoformat(timespec="milliseconds")


class Store:
    def __init__(self, url: str) -> None:
        """url: a postgresql:// address, or the path of a SQLite file."""
        self._url = url
        self._postgres = url.startswith(("postgres://", "postgresql://"))
        with self._connect() as run:
            if self._postgres:  # hosted copies can start at once, and would block each other
                run("SELECT pg_advisory_xact_lock(7283)")
            for statement in SCHEMA:
                run(statement)
            have = {column[0] for column in run("SELECT * FROM drafts LIMIT 0").description}
            for name, default in ADDED.items():
                if name not in have:
                    run(f"ALTER TABLE drafts ADD COLUMN {name} TEXT NOT NULL DEFAULT {default}")
            for statement in INDEXES:
                run(statement)

    @contextmanager
    def _connect(self) -> Iterator[Any]:
        """One short connection per job, committed at the end. Suits threads and serverless."""
        connection: Any
        if self._postgres:
            import psycopg
            from psycopg.rows import dict_row
            # Transaction poolers, common with hosted databases, can't keep prepared statements.
            connection = psycopg.connect(self._url, row_factory=dict_row, connect_timeout=10,
                                         prepare_threshold=None)
        else:
            connection = sqlite3.connect(self._url, timeout=10)
            connection.row_factory = sqlite3.Row

        def run(sql: str, *values: Any) -> Any:
            return connection.execute(sql.replace("?", "%s") if self._postgres else sql, values)

        try:
            yield run
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _all(self, sql: str, *values: Any) -> list[Row]:
        with self._connect() as run:
            return [dict(row) for row in run(sql, *values).fetchall()]

    def check(self) -> None:
        """Raises when the database can't be reached."""
        self._all("SELECT 1 AS ok")

    # Runs

    def record(self, kind: str, reference: str, source: str, usage: Usage) -> None:
        with self._connect() as run:
            run("""INSERT INTO runs (id, at, kind, reference, source, model, input_tokens,
                output_tokens, cost_usd, seconds, calls, tool_calls, tool_errors, error)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                uuid.uuid4().hex, stamp(), kind, reference, source, usage.model,
                usage.input_tokens, usage.output_tokens, usage.cost_usd, usage.seconds,
                usage.calls, usage.tool_calls, usage.tool_errors, usage.error)

    def spent_since(self, moment: datetime) -> float:
        rows = self._all("SELECT COALESCE(SUM(cost_usd), 0) AS usd FROM runs WHERE at >= ?",
                         stamp(moment))
        return float(rows[0]["usd"])

    def run_summary(self, since: datetime) -> list[Row]:
        return self._all("""SELECT kind, COUNT(*) AS runs,
            SUM(CASE WHEN source = 'claude' THEN 1 ELSE 0 END) AS by_claude,
            SUM(CASE WHEN error <> '' THEN 1 ELSE 0 END) AS failed,
            SUM(CASE WHEN source <> 'claude' AND error = '' THEN 1 ELSE 0 END) AS claude_off,
            SUM(tool_calls) AS tool_calls, SUM(tool_errors) AS tool_errors,
            SUM(cost_usd) AS cost_usd,
            AVG(CASE WHEN source = 'claude' THEN cost_usd END) AS cost_each,
            AVG(CASE WHEN source = 'claude' THEN seconds END) AS seconds_each
            FROM runs WHERE at >= ? GROUP BY kind ORDER BY kind""", stamp(since))

    def daily(self, since: datetime) -> list[Row]:
        """Runs and cost per day, in UTC. The date is the start of the stored text."""
        return self._all("""SELECT SUBSTR(at, 1, 10) AS day,
            SUM(CASE WHEN source = 'claude' THEN 1 ELSE 0 END) AS by_claude,
            SUM(CASE WHEN source <> 'claude' AND error <> '' THEN 1 ELSE 0 END) AS failed,
            SUM(CASE WHEN source <> 'claude' AND error = '' THEN 1 ELSE 0 END) AS claude_off,
            SUM(cost_usd) AS cost_usd
            FROM runs WHERE at >= ? GROUP BY SUBSTR(at, 1, 10) ORDER BY day""", stamp(since))

    def failures(self, since: datetime, limit: int = 20) -> list[Row]:
        return self._all("""SELECT at, kind, source, seconds, cost_usd, error
            FROM runs WHERE at >= ? AND error <> ''
            ORDER BY at DESC LIMIT ?""", stamp(since), limit)

    def latest_runs(self, limit: int = 20) -> list[Row]:
        return self._all("""SELECT at, kind, source, seconds, cost_usd, error FROM runs
            ORDER BY at DESC LIMIT ?""", limit)

    # Scores, so that a form sent twice can show its first answer

    def save_score(self, result: SyncResult) -> None:
        with self._connect() as run:
            run("DELETE FROM scores WHERE at < ?",
                stamp(datetime.now(UTC) - timedelta(days=SCORE_DAYS)))
            run("""INSERT INTO scores (lead_id, at, result) VALUES (?, ?, ?)
                ON CONFLICT (lead_id) DO UPDATE SET at = excluded.at, result = excluded.result""",
                result.lead_id, stamp(), result.model_dump_json())

    def score(self, lead_id: str) -> SyncResult | None:
        rows = self._all("SELECT result FROM scores WHERE lead_id = ?", lead_id)
        return SyncResult.model_validate_json(rows[0]["result"]) if rows else None

    # Drafts

    def add_draft(self, draft: Row) -> bool:
        """False when the company already has an open draft, or the enquiry one."""
        now = stamp()
        values = {
            **draft, "id": uuid.uuid4().hex, "created_at": now, "updated_at": now,
            "status": "pending", "sources": json.dumps(draft["sources"]),
            "original": json.dumps([draft["subject"], draft["message"]]),
        }
        names = ", ".join(values)
        marks = ", ".join("?" * len(values))
        with self._connect() as run:
            done = run(f"INSERT INTO drafts ({names}) VALUES ({marks}) "  # noqa: S608 - our names
                       "ON CONFLICT DO NOTHING", *values.values())
            return bool(done.rowcount == 1)

    def draft(self, draft_id: str) -> Row | None:
        rows = self._all("SELECT * FROM drafts WHERE id = ?", draft_id)
        return self._open(rows[0]) if rows else None

    def drafts(self, *, waiting: bool, limit: int = 50) -> list[Row]:
        if waiting:
            rows = self._all("""SELECT * FROM drafts WHERE status IN ('pending', 'approving')
                ORDER BY CASE WHEN kind = 'reply' THEN 0 ELSE 1 END, created_at LIMIT ?""", limit)
        else:
            rows = self._all("""SELECT * FROM drafts WHERE status IN ('approved', 'rejected')
                AND cleared = '' ORDER BY updated_at DESC LIMIT ?""", limit)
        return [self._open(row) for row in rows]

    def last_draft(self, company_id: str, since: datetime) -> Row | None:
        """The newest reconnect draft that is still open, or was decided since then."""
        rows = self._all("""SELECT status, task_id, mail_id FROM drafts
            WHERE kind = 'reconnect' AND company_id = ?
            AND (status IN ('pending', 'approving') OR updated_at >= ?)
            ORDER BY created_at DESC LIMIT 1""", company_id, stamp(since))
        return rows[0] if rows else None

    def reply_waits(self, lead_id: str) -> bool:
        return bool(self._all("""SELECT id FROM drafts WHERE kind = 'reply' AND lead_id = ?
            AND status IN ('pending', 'approving')""", lead_id))

    def save_search(self, skipped: list[Row]) -> None:
        """The accounts that the newest search left alone, each with a name and why."""
        with self._connect() as run:
            run("""INSERT INTO last_search (id, skipped) VALUES ('last', ?)
                ON CONFLICT (id) DO UPDATE SET skipped = excluded.skipped""", json.dumps(skipped))

    def last_search(self) -> list[Row]:
        rows = self._all("SELECT skipped FROM last_search")
        return json.loads(rows[0]["skipped"]) if rows else []

    def claim(self, draft_id: str, subject: str, message: str, who: str, stale: datetime) -> bool:
        """Take a draft for approval. Only one caller wins. A claim that died can be retaken.
        Once sending has begun, the text stays as it was, and so does the name once it is sent."""
        with self._connect() as run:
            done = run("""UPDATE drafts SET status = 'approving',
                subject = CASE WHEN send_started = '' THEN ? ELSE subject END,
                message = CASE WHEN send_started = '' THEN ? ELSE message END,
                decided_by = CASE WHEN sent_at = '' THEN ? ELSE decided_by END,
                updated_at = ?, problem = '' WHERE id = ?
                AND (status = 'pending' OR (status = 'approving' AND updated_at < ?))""",
                subject, message, who, stamp(), draft_id, stamp(stale))
            return bool(done.rowcount == 1)

    def start_sending(self, draft: Row) -> bool:
        """Noted before the email goes, so that a crash can't hide it. False when someone else
        took the draft over and changed the text."""
        with self._connect() as run:
            done = run("""UPDATE drafts SET send_started = ? WHERE id = ? AND status = 'approving'
                AND sent_at = '' AND subject = ? AND message = ?""",
                draft["send_started"] or stamp(), draft["id"], draft["subject"], draft["message"])
            return bool(done.rowcount == 1)

    def not_sent(self, draft_id: str) -> None:
        with self._connect() as run:
            run("UPDATE drafts SET send_started = '' WHERE id = ? AND sent_at = ''", draft_id)

    def sent(self, draft_id: str, mail_id: str) -> None:
        with self._connect() as run:
            run("UPDATE drafts SET sent_at = ?, mail_id = ? WHERE id = ? AND sent_at = ''",
                stamp(), mail_id, draft_id)

    def approved(self, draft_id: str, task_id: str) -> None:
        with self._connect() as run:
            run("UPDATE drafts SET status = 'approved', task_id = ?, updated_at = ? WHERE id = ?",
                task_id, stamp(), draft_id)

    def release(self, draft_id: str, problem: str) -> None:
        """Approval failed: put the draft back, and say why."""
        with self._connect() as run:
            run("""UPDATE drafts SET status = 'pending', problem = ?, updated_at = ?
                WHERE id = ?""", problem, stamp(), draft_id)

    def edit(self, draft_id: str, subject: str, message: str) -> bool:
        """Keep a person's changes while the draft goes on waiting."""
        with self._connect() as run:
            done = run("""UPDATE drafts SET subject = ?, message = ?, updated_at = ?
                WHERE id = ? AND status = 'pending' AND send_started = ''""",
                subject, message, stamp(), draft_id)
            return bool(done.rowcount == 1)

    def delete(self, draft_id: str) -> bool:
        """Remove a waiting draft, unless its email may have gone. Unlike a rejection,
        it does not keep the account out."""
        with self._connect() as run:
            done = run("""DELETE FROM drafts WHERE id = ? AND status = 'pending'
                AND send_started = ''""", draft_id)
            return bool(done.rowcount == 1)

    def reject(self, draft_id: str, who: str, reason: str = "") -> bool:
        with self._connect() as run:
            done = run("""UPDATE drafts SET status = 'rejected', decided_by = ?, updated_at = ?,
                reject_reason = ? WHERE id = ? AND status = 'pending' AND sent_at = ''""",
                who, stamp(), reason, draft_id)
            return bool(done.rowcount == 1)

    def clear_drafts(self) -> None:
        """Only for the simulated demo, so the next visitor can start again."""
        with self._connect() as run:
            run("DELETE FROM drafts")

    def clear_old(self, days: int) -> int:
        """Delete drafts that nobody changed for this many days. Returns how many.

        A decision about a quiet account must go on keeping it out of the search, so a bare row
        stays for that long: HubSpot's numbers and the decision, without names or text."""
        now = datetime.now(UTC)
        old = stamp(now - timedelta(days=days))
        with self._connect() as run:
            gone = run("""DELETE FROM drafts WHERE updated_at < ? AND cleared = ''
                AND (kind = 'reply' OR (status <> 'approved' AND status <> 'rejected'
                     AND send_started = ''))""", old).rowcount
            gone += run("""UPDATE drafts SET cleared = 'yes',
                status = CASE WHEN status = 'approved' THEN status ELSE 'rejected' END,
                company_name = '', contact_id = '',
                contact_email = '', owner_id = '', reason = '', sources = '[]', subject = '',
                message = '', original = '[]', decided_by = '', problem = '', enquiry = '',
                reject_reason = '' WHERE updated_at < ? AND cleared = ''""", old).rowcount
            run("DELETE FROM drafts WHERE cleared = 'yes' AND updated_at < ?",
                stamp(now - timedelta(days=LEFT_ALONE_DAYS)))
        return int(gone)

    def waiting(self) -> tuple[int, str]:
        """How many drafts wait for a person, and when the oldest was made."""
        (row,) = self._all("""SELECT COUNT(*) AS n, COALESCE(MIN(created_at), '') AS oldest
            FROM drafts WHERE status IN ('pending', 'approving')""")
        return row["n"], row["oldest"]

    def decisions(self, since: datetime) -> dict[str, dict[str, int]]:
        """How people judged the drafts, per writer: the quality signal from real use."""
        counts: dict[str, dict[str, int]] = {}
        for row in self._all("""SELECT source, status, subject, message, original FROM drafts
                WHERE status IN ('approved', 'rejected') AND cleared = ''
                AND updated_at >= ?""", stamp(since)):
            same = [row["subject"], row["message"]] == json.loads(row["original"])
            outcome = "rejected" if row["status"] == "rejected" else "as is" if same else "edited"
            per = counts.setdefault(row["source"], {"as is": 0, "edited": 0, "rejected": 0})
            per[outcome] += 1
        return counts

    def reject_reasons(self, since: datetime) -> list[Row]:
        return self._all("""SELECT reject_reason AS reason, COUNT(*) AS drafts FROM drafts
            WHERE status = 'rejected' AND updated_at >= ?
            GROUP BY reject_reason ORDER BY COUNT(*) DESC, reject_reason""", stamp(since))

    @staticmethod
    def _open(row: Row) -> Row:
        return {**row, "sources": json.loads(row["sources"])}

    # People

    def users(self) -> list[Row]:
        return self._all("SELECT id, name, role, created_at FROM users ORDER BY sign_in")

    def user(self, user_id: str) -> Row | None:
        rows = self._all("SELECT * FROM users WHERE id = ?", user_id)
        return rows[0] if rows else None

    def user_named(self, sign_in: str) -> Row | None:
        rows = self._all("SELECT * FROM users WHERE sign_in = ?", sign_in)
        return rows[0] if rows else None

    def add_user(self, name: str, role: str, password: str) -> bool:
        """False when the name is taken. The password comes in hashed."""
        with self._connect() as run:
            done = run("""INSERT INTO users (id, name, sign_in, role, password, version, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING""", uuid.uuid4().hex, name,
                name.casefold(), role, password, uuid.uuid4().hex, stamp())
            return bool(done.rowcount == 1)

    def set_role(self, user_id: str, role: str) -> bool:
        with self._connect() as run:
            return bool(run("UPDATE users SET role = ? WHERE id = ?", role, user_id).rowcount)

    def set_password(self, user_id: str, password: str) -> bool:
        with self._connect() as run:
            return bool(run("UPDATE users SET password = ?, version = ? WHERE id = ?",
                            password, uuid.uuid4().hex, user_id).rowcount)

    def remove_user(self, user_id: str) -> bool:
        with self._connect() as run:
            return bool(run("DELETE FROM users WHERE id = ?", user_id).rowcount)

    # Settings

    def setting(self, name: str) -> str:
        rows = self._all("SELECT value FROM settings WHERE name = ?", name)
        return str(rows[0]["value"]) if rows else ""

    def save_setting(self, name: str, value: str) -> None:
        with self._connect() as run:
            run("""INSERT INTO settings (name, value) VALUES (?, ?)
                ON CONFLICT (name) DO UPDATE SET value = excluded.value""", name, value)

    def session_key(self) -> str:
        """Made once and shared by all copies of the service."""
        with self._connect() as run:
            run("INSERT INTO settings (name, value) VALUES ('session key', ?) "
                "ON CONFLICT DO NOTHING", secrets.token_hex(32))
        return self.setting("session key")

    # Alerts

    def claim_alert(self, name: str, before: str) -> bool:
        """True for one caller only, and only when the last time was before this moment."""
        with self._connect() as run:
            done = run("""INSERT INTO alert_times (name, at) VALUES (?, ?)
                ON CONFLICT (name) DO UPDATE SET at = excluded.at WHERE alert_times.at < ?""",
                name, stamp(), before)
            return bool(done.rowcount == 1)

    def free_alert(self, name: str) -> None:
        with self._connect() as run:
            run("DELETE FROM alert_times WHERE name = ?", name)

    def log_alert(self, title: str, recipients: int, problem: str) -> None:
        old = stamp(datetime.now(UTC) - timedelta(days=ALERT_DAYS))
        with self._connect() as run:
            run("DELETE FROM alerts WHERE at < ?", old)
            run("DELETE FROM alert_times WHERE at < ?", old)
            run("INSERT INTO alerts (id, at, title, recipients, problem) VALUES (?, ?, ?, ?, ?)",
                uuid.uuid4().hex, stamp(), title, recipients, problem)

    def latest_alerts(self, limit: int = 10) -> list[Row]:
        return self._all("SELECT * FROM alerts ORDER BY at DESC LIMIT ?", limit)

    def day(self, start: datetime, end: datetime) -> Row:
        (row,) = self._all("""SELECT COUNT(*) AS runs, COALESCE(SUM(cost_usd), 0) AS cost_usd,
            COALESCE(SUM(CASE WHEN source = 'claude' THEN 1 ELSE 0 END), 0) AS by_claude,
            COALESCE(SUM(CASE WHEN error <> '' THEN 1 ELSE 0 END), 0) AS failed
            FROM runs WHERE at >= ? AND at < ?""", stamp(start), stamp(end))
        return row

    def decided(self, start: datetime, end: datetime) -> dict[str, int]:
        rows = self._all("""SELECT status, COUNT(*) AS n FROM drafts
            WHERE updated_at >= ? AND updated_at < ? GROUP BY status""", stamp(start), stamp(end))
        found = {row["status"]: row["n"] for row in rows}
        return {status: found.get(status, 0) for status in ("approved", "rejected")}
