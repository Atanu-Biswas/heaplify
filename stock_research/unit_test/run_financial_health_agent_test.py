from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from stock_research.agents.financial_health_agent.financial_health_agent import (
    financial_health_agent,
)
from stock_research.state import create_initial_state


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run the financial health agent and save its JSON output.",
    )
    parser.add_argument("--symbol", default="RELIANCE")
    parser.add_argument("--isin", default="INE002A01018")
    parser.add_argument(
        "--output",
        type=Path,
        default=(
            Path(__file__).resolve().parent
            / "output"
            / "financial_health_agent_output.json"
        ),
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    state = create_initial_state(args.symbol)
    state["isin"] = args.isin

    result = financial_health_agent(state)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(result, indent=2, ensure_ascii=False, default=str) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(result, indent=2, ensure_ascii=False, default=str))
    print(f"\nSaved financial-health-agent output to {args.output}")

    financial_health = result["agent_results"]["financial_health"]
    return 0 if financial_health["status"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
