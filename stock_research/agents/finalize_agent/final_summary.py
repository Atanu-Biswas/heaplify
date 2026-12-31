"""The text of the public report: written, checked and corrected before anything is stored."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from stock_research.agents.util.llm_config import extract_json_object
from stock_research.progress import step
from stock_research.agents.util.source_checks import (
    correct_statements,
    find_wrong_statements,
    item_issues,
)

MAX_ATTEMPTS = 3
# Each correction is checked again, so a statement can be corrected more than once.
MAX_CORRECTION_ROUNDS = 3

# Lists of the report itself and of its sections, with their titles. Every section also has
# an "assessment".
LISTS = {"strengths": "Key strengths", "concerns": "Key concerns", "watch_next": "What to watch next"}
SECTIONS: dict[str, tuple[str, dict[str, str]]] = {
    "financial_performance": (
        "Financial Performance", {"strengths": "Strengths", "concerns": "Concerns"}
    ),
    "financial_health": (
        "Financial Health", {"strengths": "Strengths", "concerns": "Concerns"}
    ),
    "business": ("Business", {"segments": "Business areas", "competition": "Competition"}),
    "growth": ("Growth Potential", {
        "current_growth": "Current growth", "drivers": "Growth drivers", "risks": "Growth risks",
    }),
    "valuation": ("Valuation", {"points": "Key points", "analyst_views": "Analyst views"}),
    "governance": ("Management & Governance", {
        "board": "Board and compliance", "ownership": "Ownership",
        "related_parties": "Related-party transactions", "sustainability": "Sustainability",
    }),
    "news": ("News & Events", {"events": "Recent events"}),
}

# Words that only make sense inside this system. A hit is rewritten, not just removed.
_INTERNAL = re.compile(
    r"""
      \b\w+_\w+\b                                  # names such as growth_potential
    | \bW\d+\b                                     # ids of web sources
    | \b(?:financial|health|news|valuation|growth|governance|research|final)\ agents?\b
    | \b(?:this|the|our)\ (?:score|scoring)\b | \bscor(?:es|ed)\b | \bout\ of\ 100\b | \bpillars?\b
    | \bneutral\ 50\b | \bnot\ assess(?:ed|able)\b | \bcriteri(?:on|a)\b
    | \bdata\ (?:confidence|gaps?|quality|series)\b | \bmetadata\b
    | \b(?:low|medium|high)\ confidence\b | \bprovisional(?:ly)?\b | \bunverified\b
    | \bnot\ comparable\b | \bundetermined\b | \binsufficient\ (?:data|evidence)\b
    | \b(?:financial|valuation|news|research)\ data\b
    | \bused\ (?:here|in\ this\ report)\b | \b(?:given|found)\ in\ this\ report\b
    | \bfirm\ basis\b | \bcannot\ be\ (?:confirmed|verified|assessed|determined|judged)\b
    | \bsupplied\ (?:data|figures?|periods?|series|reports?|sources?)\b
    | \b(?:the|other|two|between|both|these|available)\ sources\b
    | \b(?:is|are|was|were)\ (?:missing|unavailable|not\ available|not\ provided|not\ supplied)\b
    """,
    re.IGNORECASE | re.VERBOSE,
)


def internal_words(text: str) -> list[str]:
    """Wording in the text that must not be published."""
    return sorted({match.group(0) for match in _INTERNAL.finditer(text)})


def _is_item(value: Any) -> bool:
    return isinstance(value, dict) and isinstance(value.get("text"), str) and bool(
        value["text"].strip()
    )


def form_problems(report: dict[str, Any]) -> list[str]:
    """Places where the report is not in the required form.

    An item in the wrong form cannot be checked against its sources and would be left out,
    so the answer is asked for again instead.
    """
    if not _is_item(report.get("overview")):
        return ["overview must be one item {'text': ..., 'sources': [...]}"]
    places: list[tuple[str, Any, bool]] = [(field, report.get(field), True) for field in LISTS]
    for section, (_, fields) in SECTIONS.items():
        content = report.get(section)
        if content is None:
            continue
        if not isinstance(content, dict):
            places.append((section, content, False))
            continue
        assessment = content.get("assessment")
        if assessment not in (None, {}) and not _is_item(assessment):
            places.append((f"{section}.assessment", assessment, False))
        places += [(f"{section}.{field}", content.get(field), True) for field in fields]
    problems = []
    for place, value, is_list in places:
        if not is_list:
            problems.append(f"{place} must be an object, with items {{'text', 'sources'}}")
        elif value is None:
            continue
        elif not isinstance(value, list):
            problems.append(f"{place} must be a list")
        else:
            wrong = [str(number) for number, item in enumerate(value, 1) if not _is_item(item)]
            if wrong:
                problems.append(f"{place}: item {', '.join(wrong)} must be "
                                "{'text': ..., 'sources': [...]}, not a plain string")
    return problems


def _write(
    company: dict[str, Any], score: dict[str, Any], sources: list[dict[str, Any]], llm: Any
) -> tuple[dict[str, Any], list[str]]:
    """The report as the LLM wrote it, and the places that are still in the wrong form."""
    payload = {
        "company": company,
        "rating": {
            "overall": score["rating"],
            **{pillar["name"]: pillar["score"] for pillar in score["pillars"].values()},
        },
        "sources": [{key: source[key] for key in ("id", "content")} for source in sources],
    }
    skill = (Path(__file__).parent / "final_summary_skill.md").read_text(encoding="utf-8")
    request = [
        SystemMessage(content=skill),
        HumanMessage(content=(
            "Write the report as the required JSON object:\n"
            f"{json.dumps(payload, ensure_ascii=False)}"
        )),
    ]
    messages = request
    error: Exception | None = None
    # The answer with the fewest form problems, if none is fully right.
    best: tuple[dict[str, Any], list[str]] | None = None
    for _ in range(MAX_ATTEMPTS):
        try:
            answer = llm.invoke(messages)
            # The same request would give the same broken answer again.
            messages = [*request, answer]
            report = extract_json_object(answer)
            problems = form_problems(report)
            if not problems:
                return report, []
            if _is_item(report.get("overview")) and (
                best is None or len(problems) < len(best[1])
            ):
                best = report, problems
            raise ValueError("; ".join(problems))
        except Exception as exc:
            error = exc
            if len(messages) > len(request):
                messages = [*messages[:len(request) + 1], HumanMessage(content=(
                    f"This is not the required JSON object: {exc}. Return the complete object "
                    "again as valid JSON, with every item in the form "
                    "{\"text\": \"...\", \"sources\": [\"...\"]}."
                ))]
    if best is not None:
        return best
    raise RuntimeError(f"The LLM returned no valid report: {error}")


def _statements(report: dict[str, Any]) -> list[dict[str, Any]]:
    """All items of the report in one list, each with its place (section, field)."""
    places: list[tuple[str | None, str, Any]] = [(None, "overview", [report.get("overview")])]
    places += [(None, field, report.get(field)) for field in LISTS]
    for section, (_, fields) in SECTIONS.items():
        content = report.get(section)
        if isinstance(content, dict):
            places.append((section, "assessment", [content.get("assessment")]))
            places += [(section, field, content.get(field)) for field in fields]
    return [
        {"place": (section, field), "text": item["text"].strip(), "sources": item.get("sources")}
        for section, field, items in places
        for item in (items if isinstance(items, list) else [])
        if isinstance(item, dict) and isinstance(item.get("text"), str) and item["text"].strip()
    ]


def _count(number: int, word: str) -> str:
    return f"{number} {word}" + ("" if number == 1 else "s") + (" is" if number == 1 else " are")


def _place(statement: dict[str, Any]) -> str:
    return ".".join(part for part in statement["place"] if part)


def _find_problems(
    statements: list[dict[str, Any]], sources: list[dict[str, Any]], llm: Any
) -> dict[int, str]:
    """Problem of every faulty statement that is not marked as checked, by its position."""
    by_id = {source["id"]: source for source in sources}
    problems: dict[int, str] = {}
    open_positions = [i for i, statement in enumerate(statements) if not statement.get("checked")]
    for position in open_positions:
        statement = statements[position]
        found = item_issues(statement, ("text",), by_id)
        words = internal_words(statement["text"])
        if words:
            found.append("not for the public, rewrite without: " + ", ".join(words))
        if found:
            problems[position] = "; ".join(found)
    to_compare = [position for position in open_positions if position not in problems]
    wrong = find_wrong_statements([statements[i] for i in to_compare], sources, llm)
    problems |= {to_compare[index]: f"wrong: {reason}" for index, reason in wrong.items()}
    for position in to_compare:
        statements[position]["checked"] = position not in problems
    return problems


def _without_bad_sentences(
    statement: dict[str, Any], by_id: dict[Any, dict[str, Any]]
) -> str | None:
    """The text without the sentences that fail the checks, or None if all of them pass."""
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z₹])", statement["text"])
    good = [
        sentence for sentence in sentences
        if not internal_words(sentence)
        and not item_issues({**statement, "text": sentence}, ("text",), by_id)
    ]
    return None if len(good) == len(sentences) else " ".join(good)


def _correct(
    statements: list[dict[str, Any]], sources: list[dict[str, Any]], llm: Any
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Check and rewrite until every statement is right.

    Returns the statements, a log of the corrections, and what could not be solved.
    """
    log: list[dict[str, Any]] = []
    by_id = {source["id"]: source for source in sources}
    for round_number in range(MAX_CORRECTION_ROUNDS + 1):
        count = sum(not statement.get("checked") for statement in statements)
        step(f"Checking {count} statement{"" if count == 1 else "s"} against their sources"
             + (" again" if round_number else ""), phase="checking", statements=count)
        try:
            problems = _find_problems(statements, sources, llm)
        except Exception as exc:
            # Unchecked text is not published.
            kept = [statement for statement in statements if statement.get("checked")]
            return kept, log, [f"the fact check did not run: {exc}"]
        if not problems or round_number == MAX_CORRECTION_ROUNDS:
            break
        step(f"{_count(len(problems), 'statement')} wrong or unclear; correcting "
             + ("it" if len(problems) == 1 else "them"), phase="correcting",
             statements=len(problems))
        positions = list(problems)
        corrected: dict[int, dict[str, Any]] = {}
        if round_number == MAX_CORRECTION_ROUNDS - 1:
            # The LLM could not solve these: keep at least the good sentences.
            for index, position in enumerate(positions):
                text = _without_bad_sentences(statements[position], by_id)
                if text:
                    corrected[index] = {"text": text}
        left = [index for index in range(len(positions)) if index not in corrected]
        try:
            rewritten = correct_statements(
                [
                    {"text": statements[positions[i]]["text"],
                     "sources": statements[positions[i]]["sources"],
                     "problem": problems[positions[i]],
                     "place": _place(statements[positions[i]])}
                    for i in left
                ],
                sources, llm,
            ) if left else {}
        except Exception:
            rewritten = {}  # The next round finds the same problems and tries again.
        corrected |= {left[index]: new for index, new in rewritten.items()}
        for index, new in corrected.items():
            statement = statements[positions[index]]
            log.append({
                "place": _place(statement),
                "problem": problems[positions[index]],
                "before": statement["text"],
                "after": new["text"],
            })
            statement.update(new)
        # Nothing of these could be supported by the sources.
        statements = [statement for statement in statements if statement["text"]]
    issues = [
        f"{_place(statements[position])}: {problem}"
        for position, problem in problems.items()
    ]
    return [s for i, s in enumerate(statements) if i not in problems], log, issues


def write_summary(
    company: dict[str, Any],
    score: dict[str, Any],
    sources: list[dict[str, Any]],
    llm: Any,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    """Return the checked report, the corrections made, and what had to be left out."""
    step("Writing the report", phase="writing")
    written, form_issues = _write(company, score, sources, llm)
    statements, log, issues = _correct(_statements(written), sources, llm)
    # Items in the wrong form are left out; say so instead of losing them unnoticed.
    issues = [f"left out, not in the required form: {problem}" for problem in form_issues] + issues

    def items(section: str | None, field: str) -> list[dict[str, Any]]:
        return [
            {"text": statement["text"], "sources": statement["sources"]}
            for statement in statements
            if statement["place"] == (section, field)
        ]

    report: dict[str, Any] = {"overview": next(iter(items(None, "overview")), None)}
    report |= {field: items(None, field) for field in LISTS}
    for section, (_, fields) in SECTIONS.items():
        report[section] = {
            "assessment": next(iter(items(section, "assessment")), None),
            **{field: items(section, field) for field in fields},
        }
    if report["overview"] is None and not any("overview" in issue for issue in issues):
        issues.append("overview: nothing could be supported by the sources")
    return report, log, issues
