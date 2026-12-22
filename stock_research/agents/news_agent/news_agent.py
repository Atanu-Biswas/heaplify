"""News & Events Intelligence Agent: scrape recent news and summarize it for the state."""

from __future__ import annotations

import json
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from stock_research.agents.create_llm_instance import LLMInstanceFactory
from stock_research.agents.util.llm_config import extract_json_object
from stock_research.agents.util.source_checks import find_wrong_statements, item_issues
from stock_research.config.settings import settings
from stock_research.progress import step
from stock_research.state import StockResearchState

from .yahoo_news_scraper import parse_date, scrape_news

MAX_NEWS_AGE = timedelta(days=365)
MAX_ARTICLE_CHARACTERS = 6_000
MAX_ATTEMPTS = 3

# Labels of the relevance step; only articles with the first two are summarized.
USED_LABELS = ("main", "fact")
LABELS = (*USED_LABELS, "passing", "unrelated")
CATEGORIES = {
    "results", "orders", "acquisition", "partnership", "legal_regulatory", "management",
    "capital", "operations", "sector", "analyst_opinion", "other",
}
IMPACTS = {"positive", "negative", "mixed", "neutral"}
IMPORTANCES = {"high", "medium", "low"}
_TEXT_LISTS = ("positive_factors", "risk_factors", "watch_next")



def _load_skill(name: str) -> str:
    return (Path(__file__).parent / name).read_text(encoding="utf-8")


def _short_name(company_name: str) -> str:
    return re.sub(
        r"(?:\s+(?:limited|ltd|co|company)\.?)+$", "", company_name, flags=re.IGNORECASE
    )


def _mentions_company(article: dict[str, str], symbol: str, company_name: str | None) -> bool:
    """Yahoo also lists articles that never name the company.

    A symbol like "TCS" in capitals is enough. One like "M&M", also a candy, is not: the
    article must then contain the first word of the company name too ("Mahindra").
    """
    text = f"{article['headline']}\n{article['content']}".replace(" and ", " & ")

    def named(name: str) -> bool:
        pattern = re.escape(name.replace(" and ", " & "))
        return bool(re.search(rf"(?<!\w){pattern}(?!\w)", text, re.IGNORECASE))

    ticker = re.sub(r"\.(?:NS|BO)$", "", symbol)
    if not company_name:
        return named(ticker)
    if named(_short_name(company_name)):
        return True
    if ticker.isalnum():
        return bool(re.search(rf"(?<!\w){ticker}(?!\w)", text))
    return named(ticker) and named(company_name.split()[0])


def select_articles(
    articles: list[dict[str, str]], symbol: str, company_name: str | None, today: date
) -> list[dict[str, Any]]:
    """Keep recent articles that name the company, and number them."""
    selected = []
    for article in articles:
        published = parse_date(article["date"])
        if published and today - published.date() > MAX_NEWS_AGE:
            continue
        if _mentions_company(article, symbol, company_name):
            selected.append({
                "id": len(selected) + 1,
                "date": published.date().isoformat() if published else None,
                "headline": article["headline"],
                "content": article["content"][:MAX_ARTICLE_CHARACTERS],
                "url": article["url"],
            })
    return selected


def classify_articles(
    company: dict[str, Any], articles: list[dict[str, Any]], llm: Any
) -> dict[int, str]:
    """Let the LLM label the articles; a name alone cannot tell M&M from the candy.

    Raises RuntimeError if not every article gets a label.
    """
    payload = {
        "company": company,
        "articles": [
            {
                "id": article["id"],
                "headline": article["headline"],
                "content": article["content"],
            }
            for article in articles
        ],
    }
    request = [
        SystemMessage(content=_load_skill("news_relevance_skill.md")),
        HumanMessage(content=(
            "Label these articles and return the required JSON object:\n"
            f"{json.dumps(payload, ensure_ascii=False)}"
        )),
    ]
    labels: dict[int, str] = {}
    for _ in range(MAX_ATTEMPTS):
        try:
            report = extract_json_object(llm.invoke(request))
        except ValueError:
            continue
        items = report.get("articles")
        for item in items if isinstance(items, list) else []:
            if isinstance(item, dict) and item.get("label") in LABELS:
                labels[item.get("id")] = item["label"]
        if all(article["id"] in labels for article in articles):
            return {
                # A headline that names the company is never about somebody else.
                article["id"]: "fact"
                if labels[article["id"]] == "unrelated"
                and company["name"]
                and _short_name(company["name"]).casefold() in article["headline"].casefold()
                else labels[article["id"]]
                for article in articles
            }
    raise RuntimeError("The LLM did not label every article")


def check_summary(
    report: dict[str, Any], articles: list[dict[str, Any]]
) -> tuple[dict[str, Any], list[str]]:
    """Return the report without its faulty items, and the problems found."""
    by_id = {article["id"]: article for article in articles}
    issues: list[str] = []
    checked: dict[str, Any] = {}

    for field in ("overview", "sentiment_reason"):
        found = item_issues(report.get(field), ("text",), by_id)
        issues += [f"{field}: {issue}" for issue in found]
        checked[field] = None if found else report[field]
    checked["overall_sentiment"] = report.get("overall_sentiment")
    if checked["overall_sentiment"] not in IMPACTS:
        issues.append(f"overall_sentiment must be one of {sorted(IMPACTS)}")
        checked["overall_sentiment"] = None

    for field in ("key_events", *_TEXT_LISTS):
        items = report.get(field)
        if not isinstance(items, list):
            issues.append(f"{field} must be a list")
            items = []
        keys = ("event", "why_it_matters") if field == "key_events" else ("text",)
        checked[field] = []
        for item in items:
            found = item_issues(item, keys, by_id)
            if not found and field == "key_events":
                found = [
                    f"'{item['event'][:60]}...': {label} must be one of {sorted(allowed)}"
                    for label, allowed in (
                        ("category", CATEGORIES), ("impact", IMPACTS), ("importance", IMPORTANCES),
                    )
                    if item.get(label) not in allowed
                ]
            issues += found
            if not found:
                # Only known fields: in a correction the LLM sees and then invents the dates.
                item = {
                    key: item[key]
                    for key in (*keys, "category", "impact", "importance", "sources")
                    if key in item
                }
                if field == "key_events":
                    dates = [by_id[source]["date"] for source in item["sources"]]
                    item["first_reported"] = min(filter(None, dates), default=None)
                    item["last_reported"] = max(filter(None, dates), default=None)
                checked[field].append(item)

    not_used = report.get("not_used")
    checked["not_used"] = [
        {"id": item["id"], "reason": str(item.get("reason") or "")}
        for item in (not_used if isinstance(not_used, list) else [])
        if isinstance(item, dict) and item.get("id") in by_id
    ]
    return checked, issues


def _cited(summary: dict[str, Any]) -> set[int]:
    return {source for event in summary["key_events"] for source in event["sources"]}


def missing_parts(summary: dict[str, Any], articles: list[dict[str, Any]]) -> list[str]:
    """What a complete summary would still need."""
    accounted = _cited(summary) | {item["id"] for item in summary["not_used"]}
    return [
        f"{field} is missing"
        for field in ("overview", "overall_sentiment", "sentiment_reason")
        if not summary[field]
    ] + [
        f"article {article['id']} ('{article['headline'][:60]}') is in no key event"
        for article in articles
        if article["id"] not in accounted
    ]


def merge_summaries(summary: dict[str, Any], addition: dict[str, Any]) -> dict[str, Any]:
    """Add what a correction brought; items that passed the checks are never lost."""
    cited = _cited(summary)
    merged = {field: summary[field] or addition[field] for field in summary}
    # An event with only known sources would repeat one that is already there.
    merged["key_events"] = summary["key_events"] + [
        event for event in addition["key_events"] if not set(event["sources"]) <= cited
    ]
    known = {item["id"] for item in summary["not_used"]}
    merged["not_used"] = summary["not_used"] + [
        item for item in addition["not_used"] if item["id"] not in known
    ]
    return merged


def fact_check(
    summary: dict[str, Any], articles: list[dict[str, Any]], llm: Any
) -> tuple[dict[str, Any], list[str]]:
    """Return the summary without the statements its sources contradict, and the problems."""
    places: list[tuple[str, int | None]] = [
        (field, None) for field in ("overview", "sentiment_reason") if summary[field]
    ] + [
        (field, position)
        for field in ("key_events", *_TEXT_LISTS)
        for position in range(len(summary[field]))
    ]
    statements = []
    for field, position in places:
        item = summary[field] if position is None else summary[field][position]
        statements.append({
            "text": item["event"] if field == "key_events" else item["text"],
            "sources": item["sources"],
        })
    wrong = find_wrong_statements(statements, articles, llm)
    bad_places = {places[position] for position in wrong}
    checked = {
        field: (
            [item for position, item in enumerate(value) if (field, position) not in bad_places]
            if isinstance(value, list)
            else None if (field, None) in bad_places else value
        )
        for field, value in summary.items()
    }
    return checked, [
        f"wrong statement '{statements[position]['text'][:80]}...': {correction}"
        for position, correction in wrong.items()
    ]


def summarize_news(
    company: dict[str, Any], articles: list[dict[str, Any]], llm: Any
) -> tuple[dict[str, Any], list[str]]:
    """Ask for the summary, let the LLM correct it, and return it with remaining issues."""
    payload = {
        "company": company,
        "articles": [
            {key: value for key, value in article.items() if key != "url"}
            for article in articles
        ],
    }
    request = [
        SystemMessage(content=_load_skill("news_events_skill.md")),
        HumanMessage(content=(
            "Analyse these articles and return the required JSON object:\n"
            f"{json.dumps(payload, ensure_ascii=False)}"
        )),
    ]
    messages = request
    summary: dict[str, Any] | None = None
    missing: list[str] = []
    unchecked: list[str] = []
    error = ""
    for _ in range(MAX_ATTEMPTS):
        try:
            report = extract_json_object(llm.invoke(messages))
        except ValueError as exc:
            error = str(exc)
            continue
        except Exception:
            if summary is None:
                raise
            break  # Return what the earlier attempts gave.
        checked, issues = check_summary(report, articles)
        if summary is None:
            # At first only articles that are mainly about something else may be left out.
            labels = {article["id"]: article["label"] for article in articles}
            checked["not_used"] = [
                item for item in checked["not_used"] if labels[item["id"]] == "fact"
            ]
        try:
            checked, wrong = fact_check(checked, articles, llm)
            issues += wrong
        except Exception as exc:
            unchecked = [f"not every statement was fact-checked: {exc}"]
        summary = merge_summaries(summary, checked) if summary else checked
        missing = missing_parts(summary, articles)
        if not missing:
            break
        messages = request + [
            AIMessage(content=json.dumps(summary, ensure_ascii=False)),
            HumanMessage(content=(
                "These items passed the checks and are kept. Still needed: "
                + "; ".join(missing) + ". Problems of the items that were removed: "
                + ("; ".join(issues) or "none") + ".\n"
                "Return a JSON object of the same format with ONLY the missing parts, and "
                "empty lists for the rest. Give every missing article a key event with the "
                "fact it states about the company. If that event is already listed, or the "
                "article states none, put the article in not_used with the reason. Allegations, "
                "penalties and results are always facts and need a key event."
            )),
        ]
    if summary is None:
        raise RuntimeError(f"The LLM returned no valid JSON: {error}")
    if not summary["overview"] and not summary["key_events"]:
        raise RuntimeError("The LLM summary failed the checks: " + "; ".join(missing))
    ranks = {"high": 0, "medium": 1, "low": 2}
    summary["key_events"].sort(key=lambda item: item["last_reported"] or "", reverse=True)
    summary["key_events"].sort(key=lambda item: ranks[item["importance"]])
    return summary, missing + unchecked


def news_agent(state: StockResearchState) -> dict:
    """Return the news summary in the state. Nothing is written to the database."""
    symbol = state["stock_symbol"].strip().upper()
    result: dict[str, Any] = {"status": "completed", "stock_symbol": symbol}
    try:
        # Created first: without an LLM, scraping would be for nothing.
        llm = LLMInstanceFactory.create_open_router_llm_instance(
            settings.OPEN_ROUTER_NEWS_AGENT_MODEL
        )
        step("Collecting articles from Yahoo Finance")
        news = scrape_news(symbol)
    except Exception as exc:
        result.update(status="error", error=f"News collection failed: {exc}")
        return {"agent_results": {"news": result}}

    today = date.fromisoformat(state.get("analysis_date") or date.today().isoformat())
    company = {"symbol": symbol, "name": news["company_name"], "today": today.isoformat()}
    articles = select_articles(news["articles"], symbol, news["company_name"], today)
    step(f"{len(news['articles'])} articles found, {len(articles)} recent ones name the company")
    result.update({
        "company_name": news["company_name"],
        "articles_found": len(news["articles"]),
        # The numbers in "sources" of the summary are ids of this list.
        "articles": [],
        "collection_errors": news["errors"],
    })
    try:
        if articles:
            labels = classify_articles(company, articles, llm)
            articles = [
                {**article, "label": labels[article["id"]]}
                for article in articles
                if labels[article["id"]] in USED_LABELS
            ]
        result["articles"] = [
            {key: article[key] for key in ("id", "date", "headline", "label", "url")}
            for article in articles
        ]
        if articles:
            step(f"{len(articles)} articles are about the company; the AI now extracts events")
            result["summary"], result["validation_issues"] = summarize_news(
                company, articles, llm
            )
        elif news["errors"]:
            result.update(
                status="error",
                error="No usable article could be collected; see collection_errors",
            )
            return {"agent_results": {"news": result}}
        else:
            result["status"] = "no_news"
            return {"agent_results": {"news": result}}
    except Exception as exc:
        result.update(status="error", error=f"News summarization failed: {exc}")
        return {"agent_results": {"news": result}}
    if news["errors"] or result["validation_issues"]:
        result["status"] = "partial"
    return {"agent_results": {"news": result}}
