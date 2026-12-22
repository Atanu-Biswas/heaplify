import argparse
import json
import sys
import uuid
from pathlib import Path

from stock_research.data_collection.providers.screener import export_page, find_stock
from stock_research.database.workbook_store import default_workbook_store
from stock_research.graph import build_research_graph
from stock_research.observability import flush, trace_run
from stock_research.state import create_initial_state


def run_research(stock_symbol: str, screener_file: Path | None = None) -> dict:
    stock = find_stock(stock_symbol)
    workbooks = default_workbook_store()
    workbooks.create_tables()
    if screener_file:
        workbooks.add(stock, screener_file.read_bytes())
    elif workbooks.status(stock.symbol) is None:
        raise SystemExit(
            f"There is no Screener file for {stock.symbol} yet. Export it on "
            f"{export_page(stock.symbol)} and pass it with --screener-file."
        )
    graph = build_research_graph()
    initial_state = create_initial_state(stock.symbol)
    try:
        with trace_run(initial_state["run_id"], stock.symbol, str(uuid.uuid4())) as trace:
            result = graph.invoke(initial_state, {
                "callbacks": trace.callbacks,
                "run_name": f"stock analysis {stock.symbol}",
            })
        url = trace.url()
        if url:
            # Not on stdout, which contains only the JSON result.
            print(f"Langfuse trace: {url}", file=sys.stderr)
        return result
    finally:
        flush()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run stock fundamental research.")
    parser.add_argument(
        "--symbol",
        required=True,
        help="NSE symbol, for example RELIANCE or TCS",
    )
    parser.add_argument(
        "--screener-file",
        type=Path,
        help="Screener Excel export of the company. Needed once; it is kept in the database.",
    )
    args = parser.parse_args()

    result = run_research(args.symbol, args.screener_file)
    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    main()
