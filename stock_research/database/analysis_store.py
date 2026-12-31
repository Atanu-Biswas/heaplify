from __future__ import annotations

from datetime import date, datetime
from typing import Any

import psycopg
from psycopg.rows import dict_row

from stock_research.config.settings import settings
from stock_research.database.source_store import SCHEMA_PATH, _json

_RUNS = (
    "SELECT r.run_id, r.batch_id, s.symbol, s.company_name, r.analysis_date, r.status, "
    "r.errors, r.trace_id, r.trace_url, r.report_html, r.report_pdf, r.requested_at, "
    "r.started_at, r.finished_at, c.total_score, c.rating, c.rankable "
    "FROM analysis_runs r JOIN stock_symbols s ON s.id = r.symbol_id "
    "LEFT JOIN stock_scores c ON c.run_id = r.run_id "
)


class AnalysisStore:
    """Analysis runs, the output of every agent, and the scores, in PostgreSQL.

    Every method uses its own short connection, so it can be used by parallel runs.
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

    def create_run(
        self, run_id: str, batch_id: str, symbol: str, isin: str | None, analysis_date: date
    ) -> tuple[dict, bool]:
        """Add a queued run. If the stock is being analysed already, return that run and False."""
        with self._connect() as connection:
            symbol_id = connection.execute(
                "INSERT INTO stock_symbols (symbol, isin) VALUES (%s, %s) "
                "ON CONFLICT (symbol) DO UPDATE "
                "SET isin = COALESCE(EXCLUDED.isin, stock_symbols.isin) RETURNING id",
                (symbol, isin),
            ).fetchone()["id"]
            # The row of the symbol is locked now, so the active run cannot change meanwhile
            # except by finishing, and then the insert succeeds.
            created = connection.execute(
                "INSERT INTO analysis_runs (run_id, batch_id, symbol_id, analysis_date) "
                "VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (symbol_id) WHERE status IN ('queued', 'running') DO NOTHING "
                "RETURNING run_id",
                (run_id, batch_id, symbol_id, analysis_date),
            ).fetchone()
            if created:
                run = connection.execute(_RUNS + "WHERE r.run_id = %s", (run_id,)).fetchone()
            else:
                run = connection.execute(
                    _RUNS + "WHERE r.symbol_id = %s ORDER BY r.requested_at DESC LIMIT 1",
                    (symbol_id,),
                ).fetchone()
            return run, created is not None

    def start_run(self, run_id: str, trace_id: str | None) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE analysis_runs SET status = 'running', started_at = now(), "
                "trace_id = %s WHERE run_id = %s",
                (trace_id, run_id),
            )

    def finish_run(
        self,
        run_id: str,
        status: str,
        errors: list[str],
        *,
        company_name: str | None = None,
        trace_url: str | None = None,
        report_html: str | None = None,
        report_pdf: str | None = None,
    ) -> None:
        with self._connect() as connection:
            row = connection.execute(
                "UPDATE analysis_runs SET status = %s, errors = %s, trace_url = %s, "
                "report_html = %s, report_pdf = %s, finished_at = now() "
                "WHERE run_id = %s RETURNING symbol_id",
                (status, _json(errors), trace_url, report_html, report_pdf, run_id),
            ).fetchone()
            if row and company_name:
                connection.execute(
                    "UPDATE stock_symbols SET company_name = %s WHERE id = %s",
                    (company_name, row["symbol_id"]),
                )

    def fail_interrupted_runs(self) -> int:
        """Close runs that a stopped server left open, so the stocks can be analysed again."""
        with self._connect() as connection:
            return connection.execute(
                "UPDATE analysis_runs SET status = 'failed', finished_at = now(), "
                "errors = errors || '[\"The server stopped before the analysis finished\"]' "
                "WHERE status IN ('queued', 'running')"
            ).rowcount

    def save_agent_result(
        self,
        run_id: str,
        agent: str,
        *,
        status: str,
        output: dict[str, Any],
        summary: Any,
        error: str | None,
        started_at: datetime,
        finished_at: datetime,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO agent_results (run_id, symbol_id, agent, status, output, "
                "summary, error, started_at, finished_at) "
                "SELECT run_id, symbol_id, %s, %s, %s, %s, %s, %s, %s "
                "FROM analysis_runs WHERE run_id = %s",
                (
                    agent, status, _json(output), _json(summary) if summary else None,
                    error, started_at, finished_at, run_id,
                ),
            )

    def save_score(self, run_id: str, method: str, score: dict[str, Any]) -> None:
        pillars = {name: pillar["score"] for name, pillar in score["pillars"].items()}
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO stock_scores (run_id, symbol_id, method, total_score, rating, "
                "coverage_percent, rankable, financial_quality, business_quality, "
                "growth_potential, valuation_attractiveness, management_governance, details) "
                "SELECT run_id, symbol_id, %(method)s, %(total)s, %(rating)s, "
                "%(coverage)s, %(rankable)s, %(financial_quality)s, %(business_quality)s, "
                "%(growth_potential)s, %(valuation_attractiveness)s, "
                "%(management_governance)s, %(details)s "
                "FROM analysis_runs WHERE run_id = %(run_id)s",
                {
                    **pillars,
                    "run_id": run_id,
                    "method": method,
                    "total": score["total"],
                    "rating": score["rating"],
                    "coverage": score["coverage_percent"],
                    "rankable": score["rankable"],
                    "details": _json(score),
                },
            )

    def get_run(self, run_id: str) -> dict | None:
        with self._connect() as connection:
            return connection.execute(_RUNS + "WHERE r.run_id = %s", (run_id,)).fetchone()

    def list_runs(
        self, symbol: str | None = None, batch_id: str | None = None, limit: int = 50
    ) -> list[dict]:
        with self._connect() as connection:
            return connection.execute(
                _RUNS + "WHERE (%(symbol)s::text IS NULL OR s.symbol = %(symbol)s) "
                "AND (%(batch)s::uuid IS NULL OR r.batch_id = %(batch)s::uuid) "
                "ORDER BY r.requested_at DESC, s.symbol LIMIT %(limit)s",
                {"symbol": symbol, "batch": batch_id, "limit": limit},
            ).fetchall()

    def agent_results(self, run_id: str) -> list[dict]:
        """Status and summary of every agent of a run; the complete output is left out."""
        with self._connect() as connection:
            return connection.execute(
                "SELECT agent, status, summary, error, started_at, finished_at "
                "FROM agent_results WHERE run_id = %s ORDER BY finished_at",
                (run_id,),
            ).fetchall()

    def agent_result(self, run_id: str, agent: str) -> dict | None:
        with self._connect() as connection:
            return connection.execute(
                "SELECT agent, status, output, summary, error, started_at, finished_at "
                "FROM agent_results WHERE run_id = %s AND agent = %s",
                (run_id, agent),
            ).fetchone()

    def add_event(
        self, run_id: str, agent: str, kind: str, message: str, detail: dict | None = None
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO run_events (run_id, agent, kind, message, detail) "
                "VALUES (%s, %s, %s, %s, %s)",
                (run_id, agent, kind, message[:1000], _json(detail) if detail else None),
            )

    def events(self, run_id: str, after: int = 0) -> list[dict]:
        """Events of a run with an id above `after`, oldest first."""
        with self._connect() as connection:
            return connection.execute(
                "SELECT id, at, agent, kind, message, detail FROM run_events "
                "WHERE run_id = %s AND id > %s ORDER BY id LIMIT 1000",
                (run_id, after),
            ).fetchall()

    def ranking(self, method: str) -> list[dict]:
        """The newest score of every stock, best first. Stocks that are not rankable have
        no rank and come last."""
        with self._connect() as connection:
            return connection.execute(
                "WITH latest AS ("
                "  SELECT DISTINCT ON (c.symbol_id) c.*, s.symbol, s.company_name, "
                "         r.analysis_date "
                "  FROM stock_scores c JOIN stock_symbols s ON s.id = c.symbol_id "
                "  JOIN analysis_runs r ON r.run_id = c.run_id "
                "  WHERE c.method = %s ORDER BY c.symbol_id, c.created_at DESC) "
                "SELECT CASE WHEN rankable THEN "
                "         rank() OVER (PARTITION BY rankable ORDER BY total_score DESC) "
                "       END AS rank, "
                "       symbol, company_name, total_score, rating, coverage_percent, "
                "       rankable, financial_quality, business_quality, growth_potential, "
                "       valuation_attractiveness, management_governance, analysis_date, run_id "
                "FROM latest ORDER BY rankable DESC, total_score DESC, symbol",
                (method,),
            ).fetchall()


def default_analysis_store() -> AnalysisStore:
    if not settings.DATABASE_URL:
        raise RuntimeError(
            "DATABASE_URL is not configured; set it in .env "
            "(postgresql://user:password@host:port/database)"
        )
    return AnalysisStore(settings.DATABASE_URL)
