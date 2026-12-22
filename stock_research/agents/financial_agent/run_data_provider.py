from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

try:
    from .data_provider import FinancialMetricDataProvider
except ImportError:
    if __package__:
        raise

    project_root = Path(__file__).resolve().parents[3]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))

    from stock_research.agents.financial_agent.data_provider import (
        FinancialMetricDataProvider,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Generate financial data-provider output for a stock."
    )
    parser.add_argument(
        "--isin",
        help="Company ISIN, for example INE002A01018.",
    )
    parser.add_argument(
        "--company",
        help="NSE symbol of the company, used when no ISIN is given.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Optional JSON file path. If omitted, writes JSON to stdout.",
    )
    parser.add_argument(
        "--compact",
        action="store_true",
        help="Print compact JSON instead of indented JSON.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if not args.isin and not args.company:
        print(
            "Error: provide at least --isin or --company.",
            file=sys.stderr,
        )
        return 2

    try:
        provider = FinancialMetricDataProvider()
        result = provider.collect(
            isin=args.isin,
            company_hint=args.company,
        )

        json_text = json.dumps(
            result,
            indent=None if args.compact else 2,
            ensure_ascii=False,
        )

        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json_text + "\n", encoding="utf-8")
            print(f"Wrote output to {args.output}")
        else:
            print(json_text)
        return 0
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
