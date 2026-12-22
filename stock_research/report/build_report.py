"""Public HTML and PDF report of one analysis, made from the state without an LLM.

Only the checked text of the final agent, the score diagram and links are shown. Everything
else in the state is internal and stays in the database.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader

from stock_research.agents.finalize_agent.final_summary import LISTS, SECTIONS
from stock_research.agents.finalize_agent.scoring import PILLARS
from stock_research.state import StockResearchState
from stock_research.virtual_file_system import VirtualFileSystem

logger = logging.getLogger(__name__)

# Font setup inside the PDF library is shared, and one PDF takes only a few seconds.
_PDF_LOCK = threading.Lock()


def _safe_url(value: Any) -> str | None:
    """Links come from web pages, so only ordinary web addresses become links."""
    if not isinstance(value, str):
        return None
    try:
        return value if urlsplit(value).scheme in ("http", "https") else None
    except ValueError:
        return None


def _day(value: Any) -> str:
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return str(value)
    return f"{parsed.day} {parsed:%B %Y}"


def _environment() -> Environment:
    environment = Environment(
        loader=FileSystemLoader(Path(__file__).parent),
        autoescape=True,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    environment.filters["day"] = _day
    return environment


def _references(results: dict[str, Any]) -> list[dict[str, str]]:
    """Web pages and news articles behind the report, each once."""
    news = (results.get("news") or {}).get("articles") or []
    pages = (results.get("growth_potential") or {}).get("sources") or []
    found: dict[str, dict[str, str]] = {}
    for item in [*pages, *news]:
        url = _safe_url(item.get("url"))
        if url:
            title = item.get("title") or item.get("headline") or url
            site = urlsplit(url).netloc.removeprefix("www.")
            found.setdefault(url, {"title": str(title), "url": url, "site": site})
    return list(found.values())


def render_html(state: StockResearchState) -> str:
    results = state.get("agent_results") or {}
    report = state.get("final_report") or {}
    summary = report.get("summary") or {}
    if not summary.get("overview"):
        raise ValueError("there is no checked final summary to publish")
    score = report.get("score") or {}
    return _environment().get_template("report.html.j2").render(
        symbol=state["stock_symbol"],
        company=(results.get("news") or {}).get("company_name"),
        analysis_date=state.get("analysis_date"),
        # A score that rests mostly on neutral filling would mislead readers.
        score=score if score.get("rankable") else None,
        pillars=[score["pillars"][name] for name in PILLARS] if score else [],
        summary=summary,
        lists=LISTS,
        sections=SECTIONS,
        references=_references(results),
    )


def _no_downloads(url: str, *args: Any, **kwargs: Any) -> Any:
    raise ValueError(f"The report loads no external files: {url}")


def build_report(state: StockResearchState) -> dict[str, str]:
    """Write the report next to the other files of the run and return both paths."""
    from weasyprint import HTML  # Slow to import and only needed here

    html = render_html(state)
    run_id = state.get("run_id") or f"{state.get('analysis_date')}-{state['stock_symbol']}"
    paths = {
        kind: VirtualFileSystem().path_for(
            run_id=run_id, agent_name="report", filename=f"stock_report.{kind}"
        )
        for kind in ("html", "pdf")
    }
    paths["html"].write_text(html, encoding="utf-8")
    with _PDF_LOCK:
        HTML(string=html, url_fetcher=_no_downloads).write_pdf(paths["pdf"])
    return {kind: str(path) for kind, path in paths.items()}


def report_node(state: StockResearchState) -> dict:
    """Last step of the graph. A failure here keeps the analysis itself."""
    try:
        return {"report_files": build_report(state)}
    except Exception as exc:
        logger.exception("The report of %s failed", state["stock_symbol"])
        status = state.get("research_status")
        return {
            "research_status": "partial" if status == "completed" else status,
            "errors": [*(state.get("errors") or []), f"The report could not be made: {exc}"],
        }
