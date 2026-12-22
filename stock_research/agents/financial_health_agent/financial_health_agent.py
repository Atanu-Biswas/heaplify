from __future__ import annotations

from datetime import date
import json
import uuid
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from stock_research.agents.create_llm_instance import LLMInstanceFactory
from stock_research.agents.financial_agent.data_provider import (
    FinancialMetricDataProvider,
)
from stock_research.agents.financial_agent.llm_config import (
    build_financial_health_summary_system_prompt,
    build_financial_health_system_prompt,
    extract_json_object,
)
from stock_research.config.settings import settings
from stock_research.progress import step
from stock_research.state import StockResearchState
from stock_research.virtual_file_system import VirtualFileSystem

def build_llm_payload(
    state: StockResearchState,
    health_data: dict[str, Any],
) -> dict[str, Any]:
    company = health_data.get("company", {})
    payload = {
        "company": {
            "symbol": state["stock_symbol"],
            "company_name": company.get("company_name"),
            "isin": company.get("isin"),
            "industry": company.get("industry"),
            "reporting_basis": company.get("reporting_basis"),
            "currency": company.get("currency"),
            "unit": company.get("unit"),
            "analysis_date": state.get(
                "analysis_date",
                date.today().isoformat(),
            ),
        },
        "annual": health_data.get("annual", {}),
        "quarterly": health_data.get("quarterly", {}),
        "data_quality": health_data.get("data_quality", {}),
    }
    return payload


def financial_health_agent(state: StockResearchState) -> dict:
    """Assess balance-sheet strength, liquidity, debt and cash generation."""
    symbol = state["stock_symbol"]
    isin = state.get("isin") if "isin" in state else None

    try:
        step("Reading balance sheets and cash flows")
        data_provider = FinancialMetricDataProvider()
        collected = data_provider.collect(
            isin=isin,
            company_hint=symbol,
        )
        health_data = collected["financial_health"]
    except Exception as exc:
        return {
            "agent_results": {
                "financial_health": {
                    "status": "error",
                    "stock_symbol": symbol,
                    "error": f"Financial health data collection failed: {exc}",
                }
            }
        }

    try:
        payload = build_llm_payload(state, health_data)
        step("Calculated debt, liquidity and cash flow; the AI now grades them")
        report_llm = LLMInstanceFactory.create_open_router_llm_instance(
            settings.OPEN_ROUTER_FINANCIAL_HEALTH_AGENT_MODEL
        )
        response = report_llm.invoke([
            SystemMessage(content=build_financial_health_system_prompt()),
            HumanMessage(
                content=(
                    "Analyze the following financial health data and return the "
                    "required JSON report:\n"
                    f"{json.dumps(payload, ensure_ascii=False, default=str)}"
                )
            ),
        ])
        report = extract_json_object(response)
    except Exception as exc:
        return {
            "agent_results": {
                "financial_health": {
                    "status": "error",
                    "stock_symbol": symbol,
                    "error": f"Financial health report generation failed: {exc}",
                }
            }
        }

    try:
        run_id = state.get("run_id") or (
            f"{state.get('analysis_date', date.today().isoformat())}-"
            f"{symbol.lower()}-{uuid.uuid4().hex[:8]}"
        )
        report_ref = VirtualFileSystem().write_json(
            run_id=run_id,
            agent_name="financial_health",
            filename="financial_health_report.json",
            payload=report,
        )
        step("Report saved; the AI now shortens it to a summary")

        summary_llm = LLMInstanceFactory.create_open_router_llm_instance(
            settings.OPEN_ROUTER_SUMMARY_MODEL
        )
        summary_response = summary_llm.invoke([
            SystemMessage(
                content=build_financial_health_summary_system_prompt()
            ),
            HumanMessage(
                content=(
                    "Summarize the following financial health report:\n"
                    f"{json.dumps(report, ensure_ascii=False, default=str)}"
                )
            ),
        ])
        summary = extract_json_object(summary_response)
    except Exception as exc:
        return {
            "agent_results": {
                "financial_health": {
                    "status": "error",
                    "stock_symbol": symbol,
                    "error": (
                        "Financial health report storage or summarization "
                        f"failed: {exc}"
                    ),
                }
            },
            "run_id": state.get("run_id"),
        }

    return {
        "agent_results": {
            "financial_health": {
                "status": "completed",
                "stock_symbol": symbol,
                "summary": summary,
                "report_ref": report_ref,
            }
        },
        "run_id": run_id,
    }
