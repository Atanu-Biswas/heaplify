from __future__ import annotations

import json
from pathlib import Path
from langchain_core.messages import AIMessage
from langchain_openai import ChatOpenAI

from stock_research.agents.create_llm_instance import LLMInstanceFactory
from stock_research.config.settings import settings

def load_financial_performance_skill() -> str:
    skill_path = (
        Path(__file__).resolve().parents[1]
        / "financial_agent"
        / "financial_performance_skill.md"
    )
    return skill_path.read_text(encoding="utf-8")

def load_financial_summary_skill() -> str:
    skill_path = (
        Path(__file__).resolve().parents[1]
        / "financial_agent"
        / "financial_summary_skill.md"
    )
    return skill_path.read_text(encoding="utf-8")

def load_financial_health_skill() -> str:
    skill_path = (
        Path(__file__).resolve().parents[1]
        / "financial_health_agent"
        / "financial_health_skill.md"
    )
    return skill_path.read_text(encoding="utf-8")

def load_financial_health_summary_skill() -> str:
    skill_path = (
        Path(__file__).resolve().parents[1]
        / "financial_health_agent"
        / "financial_health_summary_skill.md"
    )
    return skill_path.read_text(encoding="utf-8")

def build_financial_system_prompt() -> str:
    skill = load_financial_performance_skill()
    return (
        "You are the financial performance analyst for a stock research system.\n"
        "Follow the loaded skill exactly. Use only the supplied financial data.\n"
        "Return one valid JSON object and no Markdown or commentary.\n"
        "Every numeric conclusion must be traceable to the supplied periods and "
        "source metadata. Missing values must remain missing.\n\n"
        f"{skill}"
    )

def build_financial_summary_system_prompt() -> str:
    skill = load_financial_summary_skill()
    return (
        "You summarize an existing financial performance report.\n"
        "Follow the loaded skill exactly. Do not use external data or add conclusions "
        "that are not supported by the supplied report.\n"
        "Return one valid JSON object and no Markdown or commentary.\n\n"
        f"{skill}"
    )

def build_financial_health_system_prompt() -> str:
    skill = load_financial_health_skill()
    return (
        "You are the financial health analyst for a stock research system.\n"
        "Follow the loaded skill exactly. Use only the supplied financial data.\n"
        "Return one valid JSON object and no Markdown or commentary.\n"
        "Every numeric conclusion must be traceable to supplied periods and "
        "source metadata. Missing values must remain missing.\n\n"
        f"{skill}"
    )

def build_financial_health_summary_system_prompt() -> str:
    skill = load_financial_health_summary_skill()
    return (
        "You summarize an existing financial health report.\n"
        "Follow the loaded skill exactly. Do not use external data or add conclusions "
        "that are not supported by the supplied report.\n"
        "Return one valid JSON object and no Markdown or commentary.\n\n"
        f"{skill}"
    )

def extract_json_object(response: AIMessage | str) -> dict:
    content = response.content if isinstance(response, AIMessage) else response
    if isinstance(response, AIMessage) and (
        response.response_metadata.get("finish_reason") == "length"
    ):
        raise ValueError("the answer of the AI model was cut off at its token limit")
    if isinstance(content, list):
        content = "".join(
            block.get("text", "")
            if isinstance(block, dict)
            else str(block)
            for block in content
        )

    text = str(content).strip()
    if text.startswith("```"):
        text = text.strip("`").strip()
        if text.lower().startswith("json"):
            text = text[4:].strip()

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("The AI model did not return valid JSON")
        parsed = json.loads(text[start:end + 1])

    if not isinstance(parsed, dict):
        raise ValueError("The JSON of the AI model must be an object")
    return parsed
