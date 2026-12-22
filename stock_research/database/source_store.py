from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row

from stock_research.config.settings import settings

SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def _json(value: Any) -> str:
    # PostgreSQL JSONB cannot store NUL characters.
    return json.dumps(value, ensure_ascii=False, default=str).replace("\\u0000", "")


class SourceStore:
    """Reads and writes versioned source records in PostgreSQL.

    Each method uses its own short connection, so none stays open during the slow
    downloads and LLM calls between them.
    """

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url

    def _connect(self) -> psycopg.Connection:
        return psycopg.connect(
            self.database_url, connect_timeout=10, row_factory=dict_row
        )

    def create_tables(self) -> None:
        with self._connect() as connection:
            connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))

    def register_source(self, code: str) -> int:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT id FROM data_sources WHERE code = %s", (code,)
            ).fetchone()
            if row is None:
                row = connection.execute(
                    "INSERT INTO data_sources (code) VALUES (%s) "
                    "ON CONFLICT (code) DO UPDATE SET code = EXCLUDED.code RETURNING id",
                    (code,),
                ).fetchone()
            return row["id"]

    def start_run(
        self, source: str, symbol: str, from_date: date | None, to_date: date | None
    ) -> int:
        source_id = self.register_source(source)
        with self._connect() as connection:
            return connection.execute(
                "INSERT INTO source_runs (source_id, symbol, from_date, to_date) "
                "VALUES (%s, %s, %s, %s) RETURNING id",
                (source_id, symbol, from_date, to_date),
            ).fetchone()["id"]

    def finish_run(
        self, run_id: int, status: str, counts: dict[str, int], errors: list[dict]
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE source_runs SET status = %s, new_count = %s, "
                "updated_count = %s, unchanged_count = %s, failed_count = %s, "
                "errors = %s, finished_at = now() WHERE id = %s",
                (
                    status, counts["new"], counts["updated"], counts["unchanged"],
                    counts["failed"], _json(errors), run_id,
                ),
            )

    def find_version(
        self, source: str, symbol: str, record_key: str, fingerprint: str
    ) -> dict | None:
        """Return the newest stored version with exactly this source metadata."""
        with self._connect() as connection:
            return connection.execute(
                "SELECT r.* FROM source_records r "
                "JOIN data_sources s ON s.id = r.source_id "
                "WHERE s.code = %s AND r.symbol = %s AND r.record_key = %s "
                "AND r.fingerprint = %s ORDER BY r.version DESC LIMIT 1",
                (source, symbol, record_key, fingerprint),
            ).fetchone()

    @staticmethod
    def _lock_current(
        connection: psycopg.Connection, source_id: int, symbol: str, record_key: str
    ) -> dict | None:
        """Lock one record key for this transaction and return its current version."""
        connection.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"{source_id}|{symbol}|{record_key}",),
        )
        return connection.execute(
            "SELECT id, published_at FROM source_records WHERE source_id = %s "
            "AND symbol = %s AND record_key = %s AND is_current",
            (source_id, symbol, record_key),
        ).fetchone()

    @staticmethod
    def _supersedes(published_at: datetime | None, current: dict | None) -> bool:
        """A filing published before the current one must never replace it."""
        return (
            current is None
            or published_at is None
            or current["published_at"] is None
            or published_at >= current["published_at"]
        )

    @staticmethod
    def _expire(connection: psycopg.Connection, record_id: int) -> None:
        connection.execute(
            "UPDATE source_records SET is_current = false, expired_at = now() "
            "WHERE id = %s",
            (record_id,),
        )

    def save_version(
        self,
        source: str,
        symbol: str,
        *,
        record_key: str,
        record_date: date | None,
        published_at: datetime | None,
        fingerprint: str,
        metadata: dict,
        summary: str,
        summary_status: str,
        payload: dict,
        run_id: int | None,
    ) -> int:
        """Add a version, expire the one it replaces, and return its number."""
        source_id = self.register_source(source)
        with self._connect() as connection:
            current = self._lock_current(connection, source_id, symbol, record_key)
            becomes_current = self._supersedes(published_at, current)
            if current is not None and becomes_current:
                self._expire(connection, current["id"])
            return connection.execute(
                "INSERT INTO source_records (source_id, symbol, record_key, version, "
                "is_current, expired_at, record_date, published_at, fingerprint, "
                "metadata, summary, summary_status, payload, run_id) "
                "SELECT %(source_id)s, %(symbol)s, %(key)s, COALESCE(MAX(version), 0) + 1, "
                "%(current)s, CASE WHEN %(current)s THEN NULL ELSE now() END, "
                "%(record_date)s, %(published_at)s, %(fingerprint)s, %(metadata)s, "
                "%(summary)s, %(summary_status)s, %(payload)s, %(run_id)s "
                "FROM source_records WHERE source_id = %(source_id)s "
                "AND symbol = %(symbol)s AND record_key = %(key)s RETURNING version",
                {
                    "source_id": source_id,
                    "symbol": symbol,
                    "key": record_key,
                    "current": becomes_current,
                    "record_date": record_date,
                    "published_at": published_at,
                    "fingerprint": fingerprint,
                    "metadata": _json(metadata),
                    "summary": summary.replace("\x00", ""),
                    "summary_status": summary_status,
                    "payload": _json(payload),
                    "run_id": run_id,
                },
            ).fetchone()["version"]

    def confirm_version(self, record: dict) -> None:
        """Note that the source still lists this version; make it current if it
        is the latest filing but had been expired."""
        with self._connect() as connection:
            current = self._lock_current(
                connection, record["source_id"], record["symbol"], record["record_key"]
            )
            if (current is None or current["id"] != record["id"]) and self._supersedes(
                record["published_at"], current
            ):
                if current is not None:
                    self._expire(connection, current["id"])
                connection.execute(
                    "UPDATE source_records SET is_current = true, expired_at = NULL "
                    "WHERE id = %s",
                    (record["id"],),
                )
            connection.execute(
                "UPDATE source_records SET last_checked_at = now() WHERE id = %s",
                (record["id"],),
            )

    def current_records(
        self, source: str, symbol: str, limit: int | None = None
    ) -> list[dict]:
        """Return the current version of each record, newest first."""
        with self._connect() as connection:
            return connection.execute(
                "SELECT * FROM current_source_records WHERE source = %s AND symbol = %s "
                "ORDER BY record_date DESC NULLS LAST, record_key DESC LIMIT %s",
                (source, symbol, limit),
            ).fetchall()

    def last_successful_run(self, source: str, symbol: str) -> datetime | None:
        with self._connect() as connection:
            return connection.execute(
                "SELECT MAX(r.finished_at) AS finished_at FROM source_runs r "
                "JOIN data_sources s ON s.id = r.source_id "
                "WHERE s.code = %s AND r.symbol = %s AND r.status = 'completed'",
                (source, symbol),
            ).fetchone()["finished_at"]


def default_store() -> SourceStore:
    if not settings.DATABASE_URL:
        raise RuntimeError(
            "DATABASE_URL is not configured; set it in .env "
            "(postgresql://user:password@host:port/database)"
        )
    return SourceStore(settings.DATABASE_URL)
