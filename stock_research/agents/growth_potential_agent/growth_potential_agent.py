"""Growth potential agent: research the web in at most three rounds, then write a view."""

from __future__ import annotations

import json
import re
from concurrent.futures import wait
from datetime import date
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.runnables import RunnableLambda
from langchain_core.runnables.config import ContextThreadPoolExecutor

from stock_research.agents.create_llm_instance import LLMInstanceFactory
from stock_research.agents.util.llm_config import extract_json_object
from stock_research.agents.util.source_checks import find_wrong_statements, item_issues
from stock_research.agents.util.web_search import WebSearchError, search_web
from stock_research.config.settings import settings
from stock_research.progress import step
from stock_research.state import StockResearchState

# The research loop is counted here and not by the LLM, so it always ends.
MAX_ROUNDS = 3
FIRST_ROUND_SEARCHES = 6
LATER_ROUND_SEARCHES = 3
SAME_SEARCH_SHARE = 0.7
# Most searches take under 10 s, but now and then one takes 80 s or more.
ROUND_SEARCH_SECONDS = 25
MAX_REPORT_ATTEMPTS = 2
# A thinner report usually means that the LLM skipped most of the sources.
MIN_ITEMS = {"current_growth": 2, "growth_drivers": 2, "growth_risks": 2, "analyst_views": 1}

RATINGS = {"strong", "moderate", "weak", "uncertain"}
CONFIDENCES = {"high", "medium", "low"}
_TEXTS = ("headline", "conclusion")
_LISTS = ("current_growth", "growth_drivers", "growth_risks", "analyst_views", "watch_next")
# Results of other agents that help here, and the part of each that is used.
_OTHER_AGENTS = ("financial", "financial_health", "valuation", "news", "management_governance")
_MAX_FINDING_CHARACTERS = 8_000


def _load_skill(name: str) -> str:
    return (Path(__file__).parent / name).read_text(encoding="utf-8")


def _ask(llm: Any, skill: str, task: str, payload: dict[str, Any]) -> dict[str, Any]:
    return extract_json_object(llm.invoke([
        SystemMessage(content=_load_skill(skill)),
        HumanMessage(content=f"{task}:\n{json.dumps(payload, ensure_ascii=False)}"),
    ]))


def collect_known_findings(agent_results: dict[str, Any]) -> list[dict[str, Any]]:
    """Summaries of the agents that already ran, in the form of sources."""
    findings = []
    for name in _OTHER_AGENTS:
        result = agent_results.get(name) or {}
        content = result.get("summary")
        if name == "management_governance":
            # Only the latest filing of each source; older ones add little about growth.
            content = {
                code: source["records"][0]["summary"]
                for code, source in (result.get("sources") or {}).items()
                if source.get("records")
            }
        if content:
            findings.append({
                "id": name,
                "date": None,  # Unknown: a fresh summary can be based on old figures.
                "headline": f"Findings of the {name} agent",
                "content": json.dumps(content, ensure_ascii=False)[:_MAX_FINDING_CHARACTERS],
                "url": None,
            })
    return findings


def _choose_searches(
    llm: Any, payload: dict[str, Any], searched: list[dict[str, Any]], limit: int
) -> list[dict[str, str]]:
    """Searches the LLM asks for, without repeated ones, at most `limit`."""
    report = _ask(llm, "growth_research_skill.md", "Choose the searches for this round", payload)
    asked = report.get("searches")
    seen = [item["query"] for item in searched]
    chosen = []
    for item in asked if isinstance(asked, list) else []:
        query = item.get("query") if isinstance(item, dict) else None
        if not isinstance(query, str) or not query.strip():
            continue
        if any(_is_same_search(query, other) for other in seen):
            continue
        seen.append(query)
        chosen.append({
            "topic": str(item.get("topic") or ""),
            "question": str(item.get("question") or ""),
            "query": query.strip(),
        })
    return chosen[:limit]


def _is_same_search(first: str, second: str) -> bool:
    """Whether two queries share most of their words, in any order."""
    words, others = (set(re.findall(r"\w+", query.casefold())) for query in (first, second))
    return len(words & others) >= SAME_SEARCH_SHARE * len(words | others)


def research(
    company: dict[str, Any], known: list[dict[str, Any]], llm: Any
) -> dict[str, Any]:
    """Search in rounds until nothing is missing, nothing new is found, or MAX_ROUNDS."""
    searched: list[dict[str, Any]] = []
    pages: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    rounds, stop_reason = 0, "round limit reached"
    while rounds < MAX_ROUNDS:
        payload: dict[str, Any] = {
            "company": company,
            "round": rounds + 1,
            "known": {item["id"]: item["content"] for item in known},
        }
        if rounds:
            payload["searched"] = [
                {key: item[key] for key in ("topic", "query", "pages_found")}
                for item in searched
            ]
            payload["found"] = [
                {"title": page["headline"], "content": page["content"]}
                for page in pages.values()
            ]
        try:
            chosen = _choose_searches(
                llm, payload, searched, LATER_ROUND_SEARCHES if rounds else FIRST_ROUND_SEARCHES
            )
        except Exception as exc:
            errors.append(f"Planning round {rounds + 1} failed: {exc}")
            stop_reason = "planning failed"
            break
        if not chosen:
            stop_reason = "nothing important missing" if rounds else "no searches planned"
            break

        rounds += 1
        pages_before = len(pages)
        step(f"Round {rounds}: searching the web for {len(chosen)} open questions",
             phase="searching", round=rounds)
        for item in chosen:
            step(f"Searching: {item['query']}", search=item["query"], state="searching",
                 round=rounds, topic=item["topic"])
        # As a runnable, every search is a step of its own in the trace.
        search = RunnableLambda(lambda query: search_web(query), name="web_search")
        pool = ContextThreadPoolExecutor(len(chosen))
        futures = [pool.submit(search.invoke, item["query"]) for item in chosen]
        # A single slow search must not hold up the whole round; its result is not waited for.
        done, _ = wait(futures, timeout=ROUND_SEARCH_SECONDS)
        pool.shutdown(wait=False, cancel_futures=True)
        for item, future in zip(chosen, futures):
            if future not in done:
                errors.append(
                    f"Web search for {item['query']!r} took longer than "
                    f"{ROUND_SEARCH_SECONDS} s and was skipped"
                )
                step(f"Skipped, too slow: {item['query']}", search=item["query"],
                     state="skipped", round=rounds)
                found = []
            else:
                try:
                    found = future.result()
                except WebSearchError as exc:
                    errors.append(str(exc))
                    step(f"Search failed: {item['query']}", search=item["query"],
                         state="failed", round=rounds)
                    found = []
            searched.append({**item, "round": rounds, "pages_found": len(found)})
            for page in found:
                pages.setdefault(page["url"], {
                    "id": f"W{len(pages) + 1}",
                    "date": None,  # The date is in the text of the page, if at all.
                    "headline": page["title"],
                    "content": page["content"],
                    "url": page["url"],
                })
        step(f"Round {rounds} finished: {len(pages) - pages_before} new pages",
             phase="round_done", round=rounds, new_pages=len(pages) - pages_before)
        if len(pages) == pages_before:
            stop_reason = "no new pages found"
            break
    return {
        "pages": list(pages.values()),
        "searched": searched,
        "rounds": rounds,
        "stop_reason": stop_reason,
        "errors": errors,
    }


def check_report(
    report: dict[str, Any], sources: list[dict[str, Any]], llm: Any
) -> tuple[dict[str, Any], list[str]]:
    """Return the report without the items that fail the checks, and the problems found."""
    by_id = {source["id"]: source for source in sources}
    issues: list[str] = []
    checked: dict[str, Any] = {}
    for field, allowed in (("growth_potential", RATINGS), ("confidence", CONFIDENCES)):
        checked[field] = report.get(field) if report.get(field) in allowed else None
        if checked[field] is None:
            issues.append(f"{field} must be one of {sorted(allowed)}")

    places: list[tuple[str, dict[str, Any]]] = []
    for field in (*_TEXTS, *_LISTS):
        items = [report.get(field)] if field in _TEXTS else report.get(field)
        if not isinstance(items, list):
            issues.append(f"{field} must be a list")
            items = []
        for item in items:
            found = item_issues(item, ("text",), by_id)
            issues += [f"{field}: {issue}" for issue in found]
            if not found:
                places.append((field, {"text": item["text"], "sources": item["sources"]}))
    try:
        wrong = find_wrong_statements([item for _, item in places], sources, llm)
    except Exception as exc:
        wrong = {}
        issues.append(f"the fact check did not run: {exc}")
    issues += [
        f"{places[position][0]}: wrong statement "
        f"'{places[position][1]['text'][:80]}...': {correction}"
        for position, correction in wrong.items()
    ]
    kept = [place for position, place in enumerate(places) if position not in wrong]
    for field in _TEXTS:
        checked[field] = next((item for name, item in kept if name == field), None)
    for field in _LISTS:
        checked[field] = [item for name, item in kept if name == field]
    issues += [
        f"{field} needs at least {minimum} valid items; use more of the sources, or say in "
        "not_found what is missing"
        for field, minimum in MIN_ITEMS.items()
        if len(checked[field]) < minimum
    ]
    not_found = report.get("not_found")
    checked["not_found"] = [
        str(item) for item in (not_found if isinstance(not_found, list) else [])
    ]
    return checked, issues


def write_report(
    company: dict[str, Any], sources: list[dict[str, Any]], llm: Any, checker: Any
) -> tuple[dict[str, Any], list[str]]:
    """Write the report, let the LLM correct it once, and return the better version."""
    payload = {
        "company": company,
        "sources": [
            {key: value for key, value in source.items() if key != "url"} for source in sources
        ],
    }
    request = [
        SystemMessage(content=_load_skill("growth_report_skill.md")),
        HumanMessage(content=(
            "Write the growth potential report as the required JSON object:\n"
            f"{json.dumps(payload, ensure_ascii=False)}"
        )),
    ]
    messages = request
    best: tuple[dict[str, Any], list[str]] | None = None
    error = ""
    for _ in range(MAX_REPORT_ATTEMPTS):
        try:
            report = extract_json_object(llm.invoke(messages))
        except Exception as exc:
            error = str(exc)
            continue
        checked, issues = check_report(report, sources, checker)
        if best is None or len(issues) < len(best[1]):
            best = checked, issues
        if not issues:
            break
        messages = request + [
            AIMessage(content=json.dumps(report, ensure_ascii=False)),
            HumanMessage(content=(
                "Correct only these problems, keep everything else, and return the complete "
                "JSON object again: " + "; ".join(issues)
            )),
        ]
    if best is None:
        raise RuntimeError(f"The LLM returned no valid report: {error}")
    if not any(best[0][field] for field in (*_TEXTS, *_LISTS)):
        raise RuntimeError("The report failed the checks: " + "; ".join(best[1]))
    return best


def growth_potential_agent(state: StockResearchState) -> dict:
    """Return a view on the growth potential in the state. Nothing is stored elsewhere."""
    symbol = state["stock_symbol"].strip().upper()
    today = state.get("analysis_date") or date.today().isoformat()
    agent_results = state.get("agent_results") or {}
    company = {
        "symbol": symbol,
        "name": (agent_results.get("news") or {}).get("company_name"),
        "today": today,
    }
    result: dict[str, Any] = {"status": "completed", "stock_symbol": symbol}
    try:
        planner = LLMInstanceFactory.create_open_router_llm_instance(
            settings.OPEN_ROUTER_SUMMARY_MODEL
        )
        writer = LLMInstanceFactory.create_open_router_llm_instance(
            settings.OPEN_ROUTER_GROWTH_POTENTIAL_MODEL
        )
        known = collect_known_findings(agent_results)
        step("Looking for what the other agents did not find", phase="planning")
        found = research(company, known, planner)
        step(f"Research finished ({found['stop_reason']}); the AI now writes the report",
             phase="writing", pages=len(found["pages"]))
        result["research"] = {
            key: found[key] for key in ("rounds", "stop_reason", "searched", "errors")
        }
        if not found["pages"]:
            result.update(
                status="error", error="The web research found nothing; see research.errors"
            )
            return {"agent_results": {"growth_potential": result}}
        sources = known + found["pages"]
        result["summary"], result["validation_issues"] = write_report(
            company, sources, writer, planner
        )
    except Exception as exc:
        result.update(status="error", error=f"Growth research failed: {exc}")
        return {"agent_results": {"growth_potential": result}}

    cited = {
        source
        for field in (*_TEXTS, *_LISTS)
        for item in (
            [result["summary"][field]] if field in _TEXTS else result["summary"][field]
        )
        if item
        for source in item["sources"]
    }
    result["sources"] = [
        {"id": source["id"], "title": source["headline"], "url": source["url"]}
        for source in sources
        if source["id"] in cited
    ]
    if found["errors"] or result["validation_issues"]:
        result["status"] = "partial"
    return {"agent_results": {"growth_potential": result}}
