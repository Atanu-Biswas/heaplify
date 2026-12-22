from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from langchain_core.runnables.config import ContextThreadPoolExecutor

from stock_research.config.settings import settings
from stock_research.progress import step
from stock_research.data_collection.errors import NoFilingsError
from stock_research.data_collection.source_registry import SOURCE_HANDLERS
from stock_research.database import SourceStore, default_store
from stock_research.state import StockResearchState

# Sources this agent uses, and how far back a refresh looks for published filings.
# Each must be listed in source_registry.SOURCE_HANDLERS.
MANAGEMENT_GOVERNANCE_SOURCES = {
    "nse/corporate_governance": timedelta(days=365),
    "nse/shareholding_pattern": timedelta(days=365),
    # Half-yearly
    "nse/related_party_transactions": timedelta(days=365),
    # Yearly: one year could miss a report filed later than the one before it.
    "nse/business_responsibility_and_sustainability": timedelta(days=730),
}
# About one year of quarterly filings, with room for an extra one.
RECORDS_PER_SOURCE = 5


def _refresh_source(code: str, symbol: str) -> dict[str, Any]:
    """Run one tool, which saves its output itself; report instead of raising."""
    today = date.today()
    start = today - MANAGEMENT_GOVERNANCE_SOURCES[code]
    name = code.split("/")[-1].replace("_", " ")
    step(f"Checking NSE filings: {name}")
    try:
        result = SOURCE_HANDLERS[code]().handle(symbol, start, today)
    except NoFilingsError as exc:
        step(f"No filings found: {name}")
        return {"status": "no_filings", "error": str(exc)}
    except Exception as exc:
        step(f"Could not load {name}: {str(exc)[:150]}")
        return {"status": "failed", "error": str(exc)}
    sync = result["sync"]
    step(f"{name.capitalize()}: {sync.get('new', 0)} new, {sync.get('updated', 0)} changed, "
         f"{sync.get('unchanged', 0)} already summarised")
    return {"status": "partial" if sync["errors"] else "completed", **sync}


def _read_source(store: SourceStore, code: str, symbol: str) -> dict[str, Any]:
    """Read the current stored records of one source."""
    last_refresh = store.last_successful_run(code, symbol)
    records = []
    for record in store.current_records(code, symbol, RECORDS_PER_SOURCE):
        published_at = record["published_at"]
        # The full tool output (payload) is large, so only its id is passed on.
        records.append({
            "record_id": record["id"],
            "period": record["record_key"],
            "version": record["version"],
            "published_at": published_at.isoformat() if published_at else None,
            "summary": record["summary"],
            "summary_status": record["summary_status"],
            "validation_issues": record["payload"]["llm_summary"].get(
                "validation_issues", []
            ),
        })
    return {
        "status": "completed" if records else "no_data",
        "last_successful_refresh": last_refresh.isoformat() if last_refresh else None,
        "records": records,
    }


def management_governance_agent(state: StockResearchState) -> dict:
    """Return management and governance summaries, refreshing them first if enabled."""
    symbol = state["stock_symbol"].strip().upper()
    refresh = settings.MANAGMENT_AND_GOVERNANCE_REFRESH
    result: dict[str, Any] = {
        "status": "completed",
        "stock_symbol": symbol,
        "mode": "refresh" if refresh else "database",
        "sources": {},
    }

    refreshed: dict[str, dict] = {}
    if refresh:
        with ContextThreadPoolExecutor(len(MANAGEMENT_GOVERNANCE_SOURCES)) as pool:
            refreshed = dict(zip(
                MANAGEMENT_GOVERNANCE_SOURCES,
                pool.map(
                    lambda code: _refresh_source(code, symbol),
                    MANAGEMENT_GOVERNANCE_SOURCES,
                ),
            ))

    try:
        store = default_store()
        for code in MANAGEMENT_GOVERNANCE_SOURCES:
            # Also after a failed refresh: older stored data is still useful.
            source = _read_source(store, code, symbol)
            if refresh:
                source["refresh"] = refreshed[code]
            result["sources"][code] = source
    except Exception as exc:
        result.update(status="error", error=f"Reading the database failed: {exc}")
        return {"agent_results": {"management_governance": result}}

    sources = result["sources"].values()
    if not any(source["records"] for source in sources):
        result["status"] = "error"
        result["error"] = (
            "No data could be collected; see the refresh result of each source"
            if refresh
            else "No stored data; set MANAGMENT_AND_GOVERNANCE_REFRESH=TRUE to fetch it"
        )
    elif any(
        refresh_status not in ("completed", "no_filings")
        or (not source["records"] and refresh_status != "no_filings")
        for source in sources
        for refresh_status in [source.get("refresh", {}).get("status", "completed")]
    ):
        result["status"] = "partial"
    return {"agent_results": {"management_governance": result}}
