from __future__ import annotations

import json
from pathlib import Path

from langchain_core.messages import AIMessage


def load_valuation_skill() -> str:
    return (Path(__file__).with_name("valuation_skill.md")).read_text(
        encoding="utf-8"
    )


def load_valuation_summary_skill() -> str:
    return (Path(__file__).with_name("valuation_summary_skill.md")).read_text(
        encoding="utf-8"
    )


def build_valuation_system_prompt() -> str:
    return (
        "You are the valuation analyst for a stock research system.\n"
        "Use only supplied and pre-calculated data. Investigate whether a premium "
        "or discount is justified, but do not invent missing facts.\n"
        "Return one valid JSON object and no Markdown or commentary.\n\n"
        f"{load_valuation_skill()}"
    )


def build_valuation_summary_system_prompt() -> str:
    return (
        "Summarize an existing valuation report using only supplied facts.\n"
        "Return one valid JSON object and no Markdown or commentary.\n\n"
        f"{load_valuation_summary_skill()}"
    )
