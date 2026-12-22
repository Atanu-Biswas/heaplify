"""The Screener exports that the user uploaded, in PostgreSQL."""

from __future__ import annotations

from typing import Any

import psycopg
from psycopg.rows import dict_row

from stock_research.config.settings import settings
from stock_research.data_collection.providers.screener import Stock, check
from stock_research.database.source_store import SCHEMA_PATH


class WorkbookStore:
    """Every method uses its own short connection, so it can be used by parallel runs."""

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url

    def _connect(self) -> psycopg.Connection:
        return psycopg.connect(self.database_url, connect_timeout=10, row_factory=dict_row)

    def create_tables(self) -> None:
        with self._connect() as connection:
            connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))

    def status(self, symbol: str) -> dict[str, Any] | None:
        """Company, newest year and upload day of the file of a stock, if there is one."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT company, latest_year, added_at::date AS added "
                "FROM screener_workbooks WHERE symbol = %s",
                (symbol,),
            ).fetchone()
        return row and {**row, "added": row["added"].isoformat()}

    def add(self, stock: Stock, content: bytes) -> dict[str, Any]:
        """Check an export and keep it as the file of this stock, in place of an older one."""
        found = check(stock, content)
        with self._connect() as connection:
            # One file per company, also if its symbol has changed.
            connection.execute(
                "DELETE FROM screener_workbooks WHERE symbol = %s AND isin <> %s",
                (stock.symbol, stock.isin),
            )
            row = connection.execute(
                "INSERT INTO screener_workbooks (isin, symbol, company, latest_year, content) "
                "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (isin) DO UPDATE SET "
                "symbol = EXCLUDED.symbol, company = EXCLUDED.company, "
                "latest_year = EXCLUDED.latest_year, content = EXCLUDED.content, added_at = now() "
                "RETURNING added_at::date AS added",
                (stock.isin, stock.symbol, found["company"], found["latest_year"], content),
            ).fetchone()
        return {**found, "added": row["added"].isoformat()}

    def find(self, isin: str | None = None, symbol: str | None = None) -> str:
        """ISIN of the stock with a file, by its ISIN or else its symbol, or FileNotFoundError.

        Never the file of another company: there is no search by name.
        """
        column, value = ("isin", isin) if isin else ("symbol", symbol)
        value = str(value or "").strip().upper()
        with self._connect() as connection:
            row = value and connection.execute(
                f"SELECT isin FROM screener_workbooks WHERE {column} = %s", (value,)
            ).fetchone()
        if not row:
            raise FileNotFoundError(f"There is no Screener file for {value or 'this stock'}")
        return row["isin"]

    def content(self, isin: str) -> bytes:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT content FROM screener_workbooks WHERE isin = %s", (isin,)
            ).fetchone()
        if not row:
            raise FileNotFoundError(f"There is no Screener file for {isin}")
        return bytes(row["content"])


def default_workbook_store() -> WorkbookStore:
    if not settings.DATABASE_URL:
        raise RuntimeError(
            "DATABASE_URL is not configured; set it in .env "
            "(postgresql://user:password@host:port/database)"
        )
    return WorkbookStore(settings.DATABASE_URL)
