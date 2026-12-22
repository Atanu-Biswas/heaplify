from __future__ import annotations

import re
import uuid
from datetime import date
from typing import Annotated, Any
from typing_extensions import NotRequired, TypedDict


def merge_agent_results(
    current: dict[str, Any] | None,
    update: dict[str, Any] | None,
) -> dict[str, Any]:
    """Merge outputs from parallel agents by agent name."""
    return {**(current or {}), **(update or {})}


def keep_first_run_id(current: str | None, update: str | None) -> str | None:
    """Parallel agents may each report a run id in the same step; keep the first one."""
    return current or update


class StockResearchState(TypedDict):
    # Required input
    stock_symbol: str
    isin: NotRequired[str]

    # Run metadata
    analysis_date: NotRequired[str]
    run_id: NotRequired[Annotated[str, keep_first_run_id]]

    # Parallel agents write to this shared map using the reducer above.
    agent_results: Annotated[dict[str, Any], merge_agent_results]

    # Workflow output
    research_status: NotRequired[str]
    final_summary: NotRequired[str]
    final_report: NotRequired[dict[str, Any]]
    report_files: NotRequired[dict[str, str]]
    errors: NotRequired[list[str]]


def create_initial_state(stock_symbol: str) -> StockResearchState:
    """Create a clean initial state for one stock research run."""
    symbol = stock_symbol.strip().upper()
    if not symbol:
        raise ValueError("stock_symbol cannot be empty")

    today = date.today().isoformat()
    name = re.sub(r"[^a-z0-9]+", "-", symbol.lower()).strip("-")
    return {
        "stock_symbol": symbol,
        "analysis_date": today,
        "run_id": f"{today}-{name}-{uuid.uuid4().hex[:8]}",
        "agent_results": {},
        "research_status": "started",
        "errors": [],
    }
