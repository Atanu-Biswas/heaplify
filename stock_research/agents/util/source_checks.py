"""Checks of LLM statements against the sources they cite.

A source is a dictionary with "id", "date" (ISO date or None), "headline" and "content".
"""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from stock_research.agents.util.llm_config import extract_json_object

CHECK_ATTEMPTS = 2

_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _numbers(text: str) -> dict[float, int]:
    """Numbers in the text, with how many decimals they are written."""
    return {
        float(number.replace(",", "")): len(number.partition(".")[2])
        for number in _NUMBER.findall(text)
    }


def _dates(text: str) -> set[tuple[str, int]]:
    """Dates such as "October 15", "15 Oct" or "2026-10-15" as (month, day)."""
    iso = {
        (_MONTHS[int(month) - 1], int(day))
        for month, day in re.findall(r"\b\d{4}-(0[1-9]|1[0-2])-(\d{2})(?!\d)", text)
    }
    return iso | {
        ((before or after)[:3].casefold(), int(day))
        for before, day, after in re.findall(
            rf"(?:\b({_MONTH})\.? (?=\d))?\b(\d{{1,2}})(?:st|nd|rd|th)?\b(?:[ -]({_MONTH})\b)?",
            text, re.IGNORECASE,
        )
        if before or after
    }


def item_issues(
    item: Any, text_keys: tuple[str, ...], sources: dict[Any, dict[str, Any]]
) -> list[str]:
    """Problems of one summary item: its text, its source ids, its dates and numbers."""
    if not isinstance(item, dict) or not all(
        isinstance(item.get(key), str) and item[key].strip() for key in text_keys
    ):
        return [f"every item needs the text fields {', '.join(text_keys)}"]
    text = " ".join(item[key] for key in text_keys)
    short = text[:60]
    cited = item.get("sources")
    if not isinstance(cited, list) or not cited or any(
        not isinstance(source, (int, str)) or source not in sources for source in cited
    ):
        return [f"'{short}...' needs the ids of existing sources in sources"]
    known: set[float] = set()
    known_dates: set[tuple[str, int]] = set()
    for source in (sources[source_id] for source_id in cited):
        source_text = f"{source['date']} {source['headline']} {source['content']}"
        known |= _numbers(source_text).keys()
        known_dates |= _dates(source_text)
        if source["date"]:
            published = date.fromisoformat(source["date"])
            known_dates.add((f"{published:%b}".casefold(), published.day))
    wrong_dates = sorted(_dates(text) - known_dates)
    if wrong_dates:
        return [
            f"'{short}...' has dates that are not in its sources: "
            + ", ".join(f"{month.title()} {day}" for month, day in wrong_dates)
        ]
    unknown = sorted(
        number for number, decimals in _numbers(text).items()
        if number not in known
        # Rounded to the decimals that are written, such as 8.56 for 8.5637
        and not (decimals and any(round(value, decimals) == number for value in known))
        # Large amounts are often written without their decimals.
        and not (number >= 1000 and any(round(value) == number for value in known))
        # "FY27" for 2027
        and not (number < 100 and 2000 + number in known)
        # Years are often added to a date; small whole numbers are usually plain counts.
        and not (number.is_integer() and (number <= 10 or 2000 <= number <= 2100))
    )
    if unknown:
        return [
            f"'{short}...' has numbers that are not in its sources: "
            + ", ".join(f"{number:g}" for number in unknown)
        ]
    return []


def _articles(
    statements: list[dict[str, Any]], sources: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The sources that the statements cite."""
    used = {source for statement in statements for source in statement["sources"]}
    return [
        {key: source[key] for key in ("id", "date", "headline", "content")}
        for source in sources
        if source["id"] in used
    ]


def find_wrong_statements(
    statements: list[dict[str, Any]], sources: list[dict[str, Any]], llm: Any
) -> dict[int, str]:
    """Let an LLM call compare {"text", "sources"} statements with their sources.

    It finds what number checks cannot, such as a planned deal reported as completed.
    Returns the correction of every wrong statement by its position in the list.
    """
    if not statements:
        return {}
    payload = {
        "statements": [
            {"id": number, "text": statement["text"], "sources": statement["sources"]}
            for number, statement in enumerate(statements, 1)
        ],
        "articles": _articles(statements, sources),
    }
    skill = (Path(__file__).parent / "fact_check_skill.md").read_text(encoding="utf-8")
    request = [
        SystemMessage(content=skill),
        HumanMessage(content=(
            "Check these statements and return the required JSON object:\n"
            f"{json.dumps(payload, ensure_ascii=False)}"
        )),
    ]
    # Without this check nothing is published, so one broken answer must not end it.
    for attempt in range(1, CHECK_ATTEMPTS + 1):
        try:
            verdicts = extract_json_object(llm.invoke(request)).get("statements")
            if not isinstance(verdicts, list):
                raise ValueError("the fact check returned no statements")
            break
        except Exception:
            if attempt == CHECK_ATTEMPTS:
                raise
    return {
        verdict["id"] - 1: str(verdict.get("correction") or "not supported by its sources")
        for verdict in verdicts
        if isinstance(verdict, dict) and verdict.get("verdict") == "wrong"
        and isinstance(verdict.get("id"), int) and 0 < verdict["id"] <= len(statements)
    }


def correct_statements(
    statements: list[dict[str, Any]], sources: list[dict[str, Any]], llm: Any
) -> dict[int, dict[str, Any]]:
    """Let an LLM call rewrite {"text", "sources", "problem", "place"} statements.

    Returns the new {"text", "sources"} by position. An empty text means that nothing of the
    statement can be supported. The result is not checked here.
    """
    cited = [
        {"sources": [
            source for source in (
                statement["sources"] if isinstance(statement["sources"], list) else []
            )
            if isinstance(source, (int, str))
        ]}
        for statement in statements
    ]
    known = {source["id"] for source in sources}
    # A statement without usable ids may come from any of the sources.
    everywhere = any(not known.intersection(entry["sources"]) for entry in cited)
    payload = {
        "statements": [
            {"id": number, **statement} for number, statement in enumerate(statements, 1)
        ],
        "articles": _articles([{"sources": known}] if everywhere else cited, sources),
    }
    skill = (Path(__file__).parent / "fact_correction_skill.md").read_text(encoding="utf-8")
    report = extract_json_object(llm.invoke([
        SystemMessage(content=skill),
        HumanMessage(content=(
            "Correct these statements and return the required JSON object:\n"
            f"{json.dumps(payload, ensure_ascii=False)}"
        )),
    ]))
    corrected = report.get("statements")
    if not isinstance(corrected, list):
        raise ValueError("the correction returned no statements")
    return {
        item["id"] - 1: {"text": item["text"].strip(), "sources": item.get("sources")}
        for item in corrected
        if isinstance(item, dict) and isinstance(item.get("text"), str)
        and isinstance(item.get("id"), int) and 0 < item["id"] <= len(statements)
    }
