"""Shared LLM step of the NSE tools: write a summary, check it, ask for corrections."""

from __future__ import annotations

import json
import re

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from stock_research.agents.create_llm_instance import LLMInstanceFactory
from stock_research.agents.util.llm_config import extract_json_object
from stock_research.config.settings import settings

MAX_SUMMARY_ATTEMPTS = 3

_QUANTITY = re.compile(r"(\d[\d,]*(?:\.\d+)?)(?:\s*(crore|lakh)\b)?", re.IGNORECASE)


def quantities(text: str) -> dict[tuple[float, str], str]:
    """Map (value, crore/lakh unit) to how the text writes it."""
    return {
        (float(match.group(1).replace(",", "")), (match.group(2) or "").lower()):
            match.group(0)
        for match in _QUANTITY.finditer(text)
    }


def unsupported_numbers(text: str, source: str) -> list[str]:
    """Numbers in text that source does not contain with the same unit."""
    known = quantities(source)
    return [
        written
        for (value, unit), written in quantities(text).items()
        if (value, unit) not in known
        # Small whole numbers are usually plain counts ("three of the 5 ...").
        and not (not unit and value <= 10 and value.is_integer())
    ]


class FilingSummarizer:
    """Subclasses set these attributes and may add checks in extra_issues()."""

    system_prompt: str
    min_lines: int
    max_lines: int
    # Name of the model setting, also used in the "not configured" message.
    model_setting: str
    # CSV columns the LLM does not need, such as file links.
    hidden_columns: tuple[str, ...] = ()

    def __init__(self, llm_instance: object | None = None) -> None:
        self.llm_instance = llm_instance

    @staticmethod
    def failed(status: str, reason: str) -> dict:
        return {
            "status": status,
            "reason": reason,
            "summary": None,
            "summary_lines": [],
            "summary_line_count": 0,
            "follow_up": [],
            "validation_issues": [],
        }

    def extra_issues(self, lines: list[str], source: str, **context: object) -> list[str]:
        return []

    def _validate(self, report: dict, source: str, context: dict) -> list[str]:
        """Normalize the summary lines in place and return any problems found."""
        lines = report.get("summary_lines")
        if isinstance(lines, str):
            lines = lines.splitlines()
        lines = [
            re.sub(r"\s+", " ", str(line)).strip()
            for line in (lines if isinstance(lines, list) else [])
        ]
        lines = [line for line in lines if line]
        report["summary"] = "\n".join(lines)
        report["summary_lines"] = lines
        report["summary_line_count"] = len(lines)

        issues = []
        if not self.min_lines <= len(lines) <= self.max_lines:
            issues.append(
                f"summary_lines has {len(lines)} items; it must have "
                f"{self.min_lines} to {self.max_lines}"
            )
        unsupported = unsupported_numbers(report["summary"], source)
        if unsupported:
            issues.append(
                "these numbers do not appear in FACTS: " + ", ".join(unsupported)
            )
        return issues + self.extra_issues(lines, source, **context)

    def summarize(self, csv_row: dict[str, str], facts: str, **context: object) -> dict:
        """Summarize one filing; context is passed on to extra_issues()."""
        if self.llm_instance is None:
            model = getattr(settings, self.model_setting)
            if not (settings.OPEN_ROUTER_API_KEY and model):
                return self.failed(
                    "unavailable",
                    f"OPEN_ROUTER_API_KEY or {self.model_setting} is not configured",
                )
            self.llm_instance = LLMInstanceFactory.create_open_router_llm_instance(model)

        metadata = {
            key: value
            for key, value in csv_row.items()
            if key not in self.hidden_columns
        }
        source = (
            f"=== CSV ROW ===\n{json.dumps(metadata, ensure_ascii=False, indent=1)}"
            f"\n\n=== FACTS ===\n{facts}"
        )
        request = [
            SystemMessage(content=self.system_prompt),
            HumanMessage(content=(
                f"{source}\n\n=== END OF FILING ===\n"
                f"Write the {self.min_lines} to {self.max_lines} line investor "
                "summary as the required JSON object."
            )),
        ]

        messages = request
        best: dict | None = None
        best_issues: list[str] = []
        error = ""
        for _ in range(MAX_SUMMARY_ATTEMPTS):
            try:
                response = self.llm_instance.invoke(messages)
            except Exception as exc:
                error = f"LLM summary failed: {exc}"
                break
            try:
                report = extract_json_object(response)
            except ValueError as exc:
                error = f"LLM returned invalid JSON: {exc}"
                messages = request
                continue
            issues = self._validate(report, source, context)
            if best is None or len(issues) < len(best_issues):
                best, best_issues = report, issues
            if not issues:
                break
            messages = request + [
                AIMessage(content=json.dumps(
                    {
                        "summary_lines": report["summary_lines"],
                        "follow_up": report.get("follow_up", []),
                    },
                    ensure_ascii=False,
                )),
                HumanMessage(content=(
                    "Correct these problems: " + "; ".join(issues) + ". "
                    "Copy numbers and units exactly from FACTS. If there are too few "
                    "lines, add facts you left out; never invent or repeat. "
                    "Return the complete corrected JSON object."
                )),
            ]

        if best is None:
            return self.failed("error", error)
        return {
            "status": "needs_review" if best_issues else "completed",
            "reason": None,
            "summary": best["summary"],
            "summary_lines": best["summary_lines"],
            "summary_line_count": best["summary_line_count"],
            "follow_up": best.get("follow_up") or [],
            "validation_issues": best_issues,
        }
