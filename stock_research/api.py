"""The app and its HTTP API: python -m stock_research.api, then open http://127.0.0.1:8000

Run one server process only: at start it closes the runs that a previous one left open.
Concurrency comes from threads, see MAX_CONCURRENT_ANALYSES.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID

import requests
import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, StringConstraints

from stock_research import observability
from stock_research.agents.finalize_agent.finalize_agent import current_method
from stock_research.analysis_service import AnalysisService, MissingWorkbookError
from stock_research.config.settings import settings
from stock_research.data_collection.providers.screener import (
    UnknownSymbolError,
    WorkbookError,
    export_page,
    find_stock,
    search,
)
from stock_research.data_collection.providers.screener.workbooks import MAX_FILE_BYTES
from stock_research.database import default_analysis_store
from stock_research.database.workbook_store import default_workbook_store

logger = logging.getLogger(__name__)

Symbol = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, to_upper=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9&.\-]{0,19}$"
    ),
]


class AnalysisRequest(BaseModel):
    symbols: list[Symbol] = Field(
        min_length=1, max_length=20, examples=[["RELIANCE", "TCS", "INFY"]]
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    store = default_analysis_store()
    store.create_tables()
    interrupted = store.fail_interrupted_runs()
    if interrupted:
        logger.warning("Closed %s interrupted runs", interrupted)
    if not observability.tracing_enabled():
        logger.warning("Langfuse tracing is off: LANGFUSE_PUBLIC_KEY or _SECRET_KEY is not set")
    app.state.service = AnalysisService(store)
    yield
    app.state.service.close()
    observability.flush()


app = FastAPI(title="Stock Research API", lifespan=lifespan)


WEB = Path(__file__).parent / "web"


@app.get("/", include_in_schema=False)
def app_page() -> FileResponse:
    return FileResponse(WEB / "index.html", media_type="text/html")


@app.get("/setup")
def setup() -> dict[str, Any]:
    """Which settings are missing, so that the app can say so before a run fails."""
    return {
        "openrouter": bool(settings.OPEN_ROUTER_API_KEY),
        "upstox": bool(settings.UPSTOX_ACCESS_TOKEN),
        "langfuse": observability.tracing_enabled(),
        "governance_refresh": settings.MANAGMENT_AND_GOVERNANCE_REFRESH,
    }


def _stock(symbol: str) -> Any:
    try:
        return find_stock(symbol)
    except UnknownSymbolError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (requests.RequestException, ValueError) as exc:
        raise HTTPException(503, f"The list of NSE shares could not be loaded: {exc}") from exc


def _describe(stock: Any) -> dict[str, Any]:
    return {
        "symbol": stock.symbol,
        "name": stock.name,
        "isin": stock.isin,
        "screener_page": export_page(stock.symbol),
        "workbook": default_workbook_store().status(stock.symbol),
    }


@app.get("/stocks")
def find_stocks(q: Annotated[str, Query(min_length=1, max_length=60)]) -> list[dict[str, Any]]:
    """NSE shares whose symbol or name matches, best first."""
    try:
        return [
            {"symbol": stock.symbol, "name": stock.name, "isin": stock.isin}
            for stock in search(q, 10)
        ]
    except (requests.RequestException, ValueError) as exc:
        raise HTTPException(503, f"The list of NSE shares could not be loaded: {exc}") from exc


@app.get("/stocks/{symbol}")
def get_stock(symbol: str) -> dict[str, Any]:
    """A share, its page on Screener, and its Screener file, if there is one."""
    return _describe(_stock(symbol))


@app.put("/stocks/{symbol}/workbook")
async def add_workbook(symbol: str, request: Request) -> dict[str, Any]:
    """Check the Screener export in the request body and keep it as the file of this stock."""
    stock = _stock(symbol)
    content = await request.body()
    if not content:
        raise HTTPException(422, "The file is empty")
    if len(content) > MAX_FILE_BYTES:
        raise HTTPException(413, "The file is larger than a Screener export can be")
    try:
        added = default_workbook_store().add(stock, content)
    except WorkbookError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {**_describe(stock), "checked": added}


def get_service(request: Request) -> AnalysisService:
    return request.app.state.service


Service = Annotated[AnalysisService, Depends(get_service)]


def _public(run: dict[str, Any]) -> dict[str, Any]:
    """A run with links instead of the file paths of the server."""
    run = dict(run)
    for kind in ("html", "pdf"):
        path = run.pop(f"report_{kind}")
        run[f"report_{kind}_url"] = (
            f"/runs/{run['run_id']}/report?format={kind}" if path else None
        )
    return run


def _find_run(service: AnalysisService, run_id: str) -> dict[str, Any]:
    run = service.store.get_run(run_id)
    if run is None:
        raise HTTPException(404, f"No run {run_id}")
    return run


@app.post("/analyses", status_code=202)
def start_analyses(body: AnalysisRequest, service: Service) -> dict[str, Any]:
    """Start one analysis per stock, in parallel, and return their run ids at once."""
    try:
        batch_id, runs = service.submit(body.symbols)
    except MissingWorkbookError as exc:
        raise HTTPException(
            422, {"message": "Nothing was started", "problems": exc.symbols}
        ) from exc
    return {"batch_id": batch_id, "runs": [_public(run) for run in runs]}


@app.get("/runs")
def list_runs(
    service: Service,
    symbol: str | None = None,
    batch_id: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> list[dict[str, Any]]:
    """Runs, newest first."""
    runs = service.store.list_runs(
        symbol.strip().upper() if symbol else None, str(batch_id) if batch_id else None, limit
    )
    return [_public(run) for run in runs]


@app.get("/runs/{run_id}")
def get_run(run_id: str, service: Service) -> dict[str, Any]:
    """Status of a run and the summaries of the agents that have finished."""
    run = _find_run(service, run_id)
    return {**_public(run), "agents": service.store.agent_results(run_id)}


@app.get("/runs/{run_id}/events")
def get_events(
    run_id: str, service: Service, after: Annotated[int, Query(ge=0)] = 0
) -> list[dict[str, Any]]:
    """What the agents did, oldest first. Pass the last id seen as `after` to get only news."""
    _find_run(service, run_id)
    return service.store.events(run_id, after)


@app.get("/runs/{run_id}/agents/{agent}")
def get_agent_result(run_id: str, agent: str, service: Service) -> dict[str, Any]:
    """The complete output of one agent."""
    result = service.store.agent_result(run_id, agent)
    if result is None:
        raise HTTPException(404, f"No result of {agent} for run {run_id}")
    return result


@app.get("/runs/{run_id}/report")
def get_report(
    run_id: str, service: Service, format: Literal["pdf", "html"] = "pdf"
) -> FileResponse:
    path = _find_run(service, run_id)[f"report_{format}"]
    if not path or not Path(path).is_file():
        raise HTTPException(404, f"Run {run_id} has no {format} report")
    return FileResponse(
        path,
        media_type="application/pdf" if format == "pdf" else "text/html",
        filename=f"{run_id}.{format}",
        content_disposition_type="inline",
    )


@app.get("/ranking")
def get_ranking(service: Service, method: str | None = None) -> dict[str, Any]:
    """Stocks by their newest score. Only scores of one scoring method are compared."""
    method = method or current_method()
    return {"method": method, "stocks": service.store.ranking(method)}


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("weasyprint").setLevel(logging.WARNING)
    shown = "127.0.0.1" if settings.API_HOST in ("0.0.0.0", "::") else settings.API_HOST
    print(f"Open http://{shown}:{settings.API_PORT} in your browser", flush=True)
    uvicorn.run(app, host=settings.API_HOST, port=settings.API_PORT)


if __name__ == "__main__":
    main()
