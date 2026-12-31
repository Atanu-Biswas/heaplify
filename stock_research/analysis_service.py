"""Runs analyses of several stocks at the same time and stores everything they produce."""

from __future__ import annotations

import logging
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

import requests

from stock_research.agents.util.agent_output import agent_report, agent_summary
from stock_research.agents.util.data_provider import FinancialMetricDataProvider
from stock_research.config.settings import settings
from stock_research.data_collection.providers.screener import find_isin, normalize_symbol
from stock_research.database import AnalysisStore
from stock_research.graph import ON_AGENT_RESULT, build_research_graph
from stock_research.observability import trace_run
from stock_research.progress import ON_PROGRESS, ProgressCallback
from stock_research.state import create_initial_state

logger = logging.getLogger(__name__)


class MissingWorkbookError(ValueError):
    """Unknown stocks or stocks without a Screener workbook; `symbols` maps them to the reason."""

    def __init__(self, symbols: dict[str, str]) -> None:
        super().__init__("Unknown, or no Screener workbook: " + ", ".join(symbols))
        self.symbols = symbols


class AnalysisService:
    """Each analysis has its own thread and its own state. They share only the compiled
    graph, which keeps no state, and the database, where every call has its own connection.
    """

    def __init__(self, store: AnalysisStore, max_concurrent: int | None = None) -> None:
        self.store = store
        self.graph = build_research_graph()
        self.max_concurrent = max_concurrent or settings.MAX_CONCURRENT_ANALYSES
        self.pool = ThreadPoolExecutor(self.max_concurrent, thread_name_prefix="analysis")

    def submit(self, symbols: list[str]) -> tuple[str, list[dict[str, Any]]]:
        """Start one run per stock and return at once, with the batch id and the runs.

        A stock that is being analysed already is not started again; its active run is
        returned with "already_active". Nothing is started if a symbol is unknown or has no
        Screener file.
        """
        symbols = list(dict.fromkeys(map(normalize_symbol, symbols)))
        isins, missing = {}, {}
        provider = FinancialMetricDataProvider()
        for symbol in symbols:
            try:
                find_isin(symbol)
                isins[symbol] = provider.find_workbook(symbol)
            except FileNotFoundError:
                missing[symbol] = (
                    f"There is no Screener file for {symbol} yet. Export it on Screener and "
                    "upload it in the app first."
                )
            except LookupError as exc:
                missing[symbol] = str(exc)
            except (requests.RequestException, ValueError) as exc:
                missing[symbol] = f"The list of NSE symbols could not be loaded: {exc}"
        if missing:
            raise MissingWorkbookError(missing)

        batch_id = str(uuid.uuid4())
        runs = []
        for symbol in symbols:
            state = create_initial_state(symbol)
            run, created = self.store.create_run(
                state["run_id"], batch_id, symbol, isins[symbol], state["analysis_date"]
            )
            if created:
                self.pool.submit(self._run, state, batch_id)
            runs.append({**run, "already_active": not created})
        return batch_id, runs

    def _run(self, state: dict[str, Any], batch_id: str) -> None:
        run_id, symbol = state["run_id"], state["stock_symbol"]
        errors: list[str] = []

        def save(agent: str, result: dict, started_at: datetime, finished_at: datetime) -> None:
            # A database problem must not throw away an analysis that was already paid for.
            try:
                self._save_result(run_id, agent, result, started_at, finished_at)
            except Exception as exc:
                logger.exception("Saving %s of %s failed", agent, run_id)
                errors.append(f"Saving the result of {agent} failed: {exc}")

        def event(agent: str, kind: str, message: str, detail: dict | None = None) -> None:
            try:
                self.store.add_event(run_id, agent, kind, message, detail)
            except Exception:
                logger.warning("Event of %s could not be saved", run_id, exc_info=True)

        final: dict[str, Any] = {}
        trace_url = None
        try:
            with trace_run(run_id, symbol, batch_id) as trace:
                self.store.start_run(run_id, trace.trace_id)
                final = self.graph.invoke(state, {
                    "callbacks": [*trace.callbacks, ProgressCallback(event)],
                    "run_name": f"stock analysis {symbol}",
                    "configurable": {ON_AGENT_RESULT: save, ON_PROGRESS: event},
                })
            trace_url = trace.url()
            status = {"completed": "completed", "partial": "partial"}.get(
                final.get("research_status"), "failed"
            )
        except Exception as exc:
            logger.exception("Analysis %s failed", run_id)
            errors.append(f"{type(exc).__name__}: {exc}")
            status = "failed"

        errors = [*(final.get("errors") or []), *errors]
        if errors and status == "completed":
            status = "partial"
        files = final.get("report_files") or {}
        news = (final.get("agent_results") or {}).get("news") or {}
        try:
            self.store.finish_run(
                run_id,
                status,
                errors,
                company_name=news.get("company_name"),
                trace_url=trace_url,
                report_html=files.get("html"),
                report_pdf=files.get("pdf"),
            )
        except Exception:
            logger.exception("Closing run %s in the database failed", run_id)

    def _save_result(
        self,
        run_id: str,
        agent: str,
        result: dict[str, Any],
        started_at: datetime,
        finished_at: datetime,
    ) -> None:
        output = dict(result)
        report = agent_report(result)
        if report is not None:
            output["report"] = report
        self.store.save_agent_result(
            run_id,
            agent,
            status=result.get("status") or "unknown",
            output=output,
            summary=agent_summary(agent, result),
            error=result.get("error"),
            started_at=started_at,
            finished_at=finished_at,
        )
        if agent == "finalize" and result.get("score"):
            self.store.save_score(run_id, result["method"], result["score"])

    def close(self) -> None:
        """Start nothing new and wait for the analyses that are running."""
        self.pool.shutdown(wait=True, cancel_futures=True)
