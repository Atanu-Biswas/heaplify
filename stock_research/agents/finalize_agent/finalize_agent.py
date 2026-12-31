"""Final agent: score the stock on fixed criteria and summarize the research."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from statistics import median
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables.config import ContextThreadPoolExecutor

from stock_research.agents.create_llm_instance import LLMInstanceFactory
from stock_research.agents.finalize_agent.final_summary import write_summary
from stock_research.agents.finalize_agent.scoring import (
    CRITERIA,
    PILLARS,
    criterion_points,
    method_id,
    total_score,
)
from stock_research.agents.util.agent_output import agent_report, agent_summary
from stock_research.agents.util.llm_config import extract_json_object
from stock_research.agents.util.source_checks import item_issues
from stock_research.config.settings import settings
from stock_research.progress import step
from stock_research.state import StockResearchState

# Independent gradings of the same sources; the median removes chance differences.
SCORING_RUNS = 3
MAX_ATTEMPTS = 2
# OpenRouter reserves credit for the longest possible answer of every parallel request.
MAX_ANSWER_TOKENS = 16_000
# Long texts and checks do not need hidden reasoning. Some models use all their tokens for it
# and then return an empty answer.
WITHOUT_REASONING = {"reasoning": {"enabled": False}}

# The financial health agent grades this itself, so no LLM has to repeat it here.
_HEALTH_CRITERION = "financial_strength"


def _load_skill(name: str) -> str:
    return (Path(__file__).parent / name).read_text(encoding="utf-8")


def _source(name: str, headline: str, content: Any) -> dict[str, Any]:
    return {
        "id": name,
        "date": None,
        "headline": headline,
        "content": json.dumps(content, ensure_ascii=False),
    }


def collect_sources(agent_results: dict[str, Any]) -> list[dict[str, Any]]:
    """The summary of every agent, with its detailed report where one was stored."""
    sources = []
    for name, result in sorted(agent_results.items()):
        result = result or {}
        content = agent_summary(name, result)
        if content and name != "management_governance":
            content = {"summary": content}
            report = agent_report(result)
            if report is not None:
                content["report"] = report
        if content:
            sources.append(_source(name, f"Findings of the {name} agent", content))
    return sources


def _grade_once(
    company: dict[str, Any], sources: list[dict[str, Any]], llm: Any
) -> dict[str, dict[str, Any]]:
    """One grading: for every criterion a verdict with points, None, or an issue."""
    payload = {
        "company": company,
        "sources": [{key: source[key] for key in ("id", "content")} for source in sources],
    }
    error: Exception | None = None
    for _ in range(MAX_ATTEMPTS):
        try:
            scores = extract_json_object(llm.invoke([
                SystemMessage(content=_load_skill("final_scoring_skill.md")),
                HumanMessage(content=(
                    "Grade this company and return the required JSON object:\n"
                    f"{json.dumps(payload, ensure_ascii=False)}"
                )),
            ])).get("scores")
            if not isinstance(scores, dict):
                raise ValueError("the grading has no scores")
            break
        except Exception as exc:
            error = exc
    else:
        raise RuntimeError(f"The LLM returned no valid grading: {error}")

    by_id = {source["id"]: source for source in sources}
    return {
        name: _check_verdict(name, scores.get(name), by_id)
        for name in CRITERIA
        if name != _HEALTH_CRITERION
    }


def _check_verdict(
    name: str, verdict: Any, sources: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    if not isinstance(verdict, dict) or not isinstance(verdict.get("assessable"), bool):
        return {"issue": "no verdict"}
    evidence = str(verdict.get("evidence") or "")
    if not verdict["assessable"]:
        return {"points": None, "evidence": evidence, "sources": []}
    try:
        points = criterion_points(name, verdict)
    except ValueError as exc:
        return {"issue": str(exc)}
    basis = (
        {"values": {key: verdict["values"][key] for key in CRITERIA[name].inputs}}
        if CRITERIA[name].formula
        else {"level": verdict["level"]}
    )
    # The copied figures must be in the cited sources as well; -1 only marks a loss.
    figures = [
        repr(number)
        for value in basis.get("values", {}).values()
        for number in (value if isinstance(value, list) else [value])
        if number != -1
    ]
    item = {"text": " ".join([evidence, *figures]), "sources": verdict.get("sources")}
    issues = item_issues(item, ("text",), sources) if evidence else ["no evidence"]
    if issues:
        return {"issue": issues[0]}
    return {"points": points, **basis, "evidence": evidence, "sources": verdict["sources"]}


def _combine(name: str, verdicts: list[dict[str, Any]]) -> tuple[dict[str, Any], list[str]]:
    """Median of the gradings of one criterion; not assessed if most of them say so."""
    valid = [verdict for verdict in verdicts if "issue" not in verdict]
    issues = [f"{name}: {verdict['issue']}" for verdict in verdicts if "issue" in verdict]
    scored = [verdict for verdict in valid if verdict["points"] is not None]
    if not valid:
        return {"points": None, "evidence": "No grading passed the checks", "sources": []}, issues
    if len(scored) * 2 <= len(valid):
        return next(verdict for verdict in valid if verdict["points"] is None), []
    middle = median(verdict["points"] for verdict in scored)
    nearest = min(scored, key=lambda verdict: abs(verdict["points"] - middle))
    spread = max(v["points"] for v in scored) - min(v["points"] for v in scored)
    return {**nearest, "points": round(middle, 1), "spread": round(spread, 1)}, []


def score_stock(
    company: dict[str, Any],
    sources: list[dict[str, Any]],
    agent_results: dict[str, Any],
    llm: Any,
) -> tuple[dict[str, Any], list[str]]:
    """Grade the sources several times and return the score with all criteria, and issues."""
    step(f"Grading {len(CRITERIA) - 1} criteria, {SCORING_RUNS} times at once",
         phase="grading", runs=SCORING_RUNS)
    with ContextThreadPoolExecutor(SCORING_RUNS) as pool:
        futures = [pool.submit(_grade_once, company, sources, llm) for _ in range(SCORING_RUNS)]
    gradings, errors = [], []
    for future in futures:
        try:
            gradings.append(future.result())
        except Exception as exc:
            errors.append(str(exc))
    if len(gradings) * 2 <= SCORING_RUNS:
        raise RuntimeError("Too few gradings succeeded: " + "; ".join(errors))

    issues = errors
    criteria: dict[str, dict[str, Any]] = {}
    for name in CRITERIA:
        if name == _HEALTH_CRITERION:
            criteria[name] = _health_verdict(agent_results)
        else:
            criteria[name], found = _combine(name, [grading[name] for grading in gradings])
            issues += found
    score = total_score({name: verdict["points"] for name, verdict in criteria.items()})
    step(f"Score calculated from the median of {len(gradings)} gradings: {score['total']}",
         phase="scored", score=score["total"], rating=score.get("rating"))
    for key, pillar in PILLARS.items():
        score["pillars"][key]["criteria"] = {
            name: {"weight": criterion.weight, **criteria[name]}
            for name, criterion in pillar["criteria"].items()
        }
    score["runs"] = len(gradings)
    return score, issues


def _health_verdict(agent_results: dict[str, Any]) -> dict[str, Any]:
    summary = (agent_results.get("financial_health") or {}).get("summary") or {}
    value = summary.get("financial_health_score")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 100:
        return {"points": None, "evidence": "No financial health score", "sources": []}
    return {
        "points": criterion_points(_HEALTH_CRITERION, {"values": {"health_score": value}}),
        "values": {"health_score": value},
        "evidence": f"The financial health agent gives {value:g} of 100.",
        "sources": ["financial_health"],
    }


def current_method() -> str:
    """Id of the scoring method in use. Scores may only be compared if it is the same."""
    return method_id(
        _load_skill("final_scoring_skill.md"), settings.OPEN_ROUTER_FINALIZE_MODEL, SCORING_RUNS
    )


def finalize_agent(state: StockResearchState) -> dict:
    """Return the final report and its overview text in the state."""
    symbol = state["stock_symbol"].strip().upper()
    agent_results = state.get("agent_results") or {}
    company = {
        "symbol": symbol,
        "today": state.get("analysis_date") or date.today().isoformat(),
    }
    model = settings.OPEN_ROUTER_FINALIZE_MODEL
    report: dict[str, Any] = {
        "status": "completed",
        "stock_symbol": symbol,
        "analysis_date": company["today"],
        "method": current_method(),
        "failed_agents": sorted(
            name for name, result in agent_results.items()
            if (result or {}).get("status") == "error"
        ),
    }
    errors = list(state.get("errors") or [])

    def finish(status: str, error: str | None = None) -> dict:
        report["status"] = status
        if error:
            report["error"] = error
            errors.append(error)
        overview = (report.get("summary") or {}).get("overview") or {}
        return {
            "research_status": status,
            "final_report": report,
            "final_summary": overview.get("text", ""),
            "errors": errors,
        }

    sources = collect_sources(agent_results)
    if not sources:
        return finish("error", "No agent delivered findings to score")
    try:
        instance = LLMInstanceFactory.create_open_router_llm_instance(model)
        options = {"temperature": 0, "max_tokens": MAX_ANSWER_TOKENS}
        llm = instance.bind(**options)
        writer = instance.bind(**options, extra_body=WITHOUT_REASONING)
        report["score"], report["scoring_issues"] = score_stock(
            company, sources, agent_results, llm
        )
    except Exception as exc:
        return finish("error", f"Final scoring failed: {exc}")
    try:
        report["summary"], report["corrections"], report["summary_issues"] = write_summary(
            company, report["score"], sources, writer
        )
    except Exception as exc:
        return finish("partial", f"Final summary failed: {exc}")
    reasons = []
    if report["failed_agents"]:
        reasons.append("Agents without a result: " + ", ".join(report["failed_agents"]))
    if not report["score"]["rankable"]:
        reasons.append("Too few criteria could be assessed to rank the stock")
    if report["summary_issues"]:
        reasons.append(
            "Left out of the final summary, or not checked: " + "; ".join(report["summary_issues"])
        )
    errors += reasons
    return finish("partial" if reasons else "completed")
