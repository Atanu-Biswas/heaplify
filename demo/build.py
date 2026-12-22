"""Build the demo page: python demo/build.py

Runs the real final agent and the real PDF report on a fictional company. Only the AI answers
are scripted, so this needs no key, no database and no money.
"""

from __future__ import annotations

import base64
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]

import example  # noqa: E402
from stock_research.agents.finalize_agent import finalize_agent as final  # noqa: E402
from stock_research.agents.finalize_agent.scoring import criterion_points  # noqa: E402
from stock_research.report.build_report import render_html  # noqa: E402


def run() -> dict:
    """State after the final agent."""
    state = {
        "stock_symbol": example.SYMBOL,
        "analysis_date": example.DAY,
        "agent_results": example.AGENTS,
        "errors": [],
    }
    model = example.ScriptedModel()
    with patch.object(
        final.LLMInstanceFactory, "create_open_router_llm_instance", lambda *_: model
    ):
        state |= final.finalize_agent(state)
    if state["research_status"] != "completed" or state["final_report"]["scoring_issues"]:
        raise SystemExit(json.dumps(
            [state["errors"], state["final_report"].get("scoring_issues")], indent=1
        ))
    return state


def short_problem(problem: str) -> str:
    """Without the repeated beginning of the statement."""
    text = re.sub(r"^'.*?\.\.\.' has", "Has", problem).removeprefix("wrong: ")
    return text[0].upper() + text[1:]


def page_data(state: dict) -> dict:
    report = state["final_report"]
    pillars = []
    for pillar in report["score"]["pillars"].values():
        criteria = [
            {
                "name": name.replace("_", " ").capitalize(),
                "points": verdict["points"],
                "weight": verdict["weight"],
                "evidence": verdict["evidence"],
                "runs": [
                    criterion_points(name, {"level": level}) for level in example.LEVELS[name][0]
                ] if name in example.LEVELS else None,
            }
            for name, verdict in pillar["criteria"].items()
        ]
        pillars.append({**pillar, "criteria": criteria})
    results = {
        name: {key: value for key, value in result.items() if key != "articles"}
        for name, result in state["agent_results"].items()
    }
    results["finalize"] = {
        "status": report["status"],
        "score": {
            "total": report["score"]["total"],
            "rating": report["score"]["rating"],
            "runs": report["score"]["runs"],
            "coverage_percent": report["score"]["coverage_percent"],
            "pillars": {key: value["score"] for key, value in report["score"]["pillars"].items()},
        },
        "corrections": len(report["corrections"]),
        "summary": {"overview": report["summary"]["overview"]},
    }
    return {
        "total": report["score"]["total"],
        "rating": report["score"]["rating"],
        "pillars": pillars,
        "results": results,
        "corrections": [
            {**entry, "problem": short_problem(entry["problem"])} for entry in report["corrections"]
        ],
    }


def main() -> None:
    from weasyprint import HTML

    state = run()
    with tempfile.TemporaryDirectory() as folder:
        pdf = Path(folder) / "report.pdf"
        HTML(string=render_html(state)).write_pdf(pdf)
        subprocess.run(
            ["pdftoppm", "-r", "80", "-f", "1", "-l", "1", "-jpeg", "-singlefile", pdf,
             Path(folder) / "cover"], check=True,
        )
        files = {
            "__PDF__": pdf.read_bytes(),
            "__COVER__": (Path(folder) / "cover.jpg").read_bytes(),
        }
    data = json.dumps(page_data(state), ensure_ascii=False).replace("<", "\\u003c")
    page = (HERE / "template.html").read_text(encoding="utf-8").replace("__DATA__", data)
    for mark, content in files.items():
        page = page.replace(mark, base64.b64encode(content).decode())
    (HERE / "index.html").write_text(page, encoding="utf-8")
    print(f"demo/index.html: {len(page) // 1024} KB, score {page_data(state)['total']}")


if __name__ == "__main__":
    main()
