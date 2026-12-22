from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from stock_research.agents.managment_governance_agent.management_governance_agent import (
    management_governance_agent,
)
from stock_research.state import create_initial_state


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run the management and governance agent and save its JSON output.",
    )
    parser.add_argument("--symbol", default="RELIANCE")
    parser.add_argument(
        "--output",
        type=Path,
        default=(
            Path(__file__).resolve().parent
            / "output"
            / "management_governance_agent_output.json"
        ),
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    state = create_initial_state(args.symbol)

    result = management_governance_agent(state)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(result, indent=2, ensure_ascii=False, default=str) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(result, indent=2, ensure_ascii=False, default=str))
    print(f"\nSaved management-governance-agent output to {args.output}")

    management_governance = result["agent_results"]["management_governance"]
    return 0 if management_governance["status"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
