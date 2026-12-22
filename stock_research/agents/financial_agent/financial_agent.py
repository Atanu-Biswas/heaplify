from __future__ import annotations
from datetime import date
from typing import Any
from langchain_core.messages import HumanMessage, SystemMessage
from stock_research.state import StockResearchState
from .data_provider import FinancialMetricDataProvider
from stock_research.progress import step
from stock_research.agents.create_llm_instance import LLMInstanceFactory
from stock_research.config.settings import settings
from .llm_config import (
    build_financial_system_prompt,
    build_financial_summary_system_prompt,
    extract_json_object
)
from stock_research.virtual_file_system import VirtualFileSystem
import uuid


def build_llm_payload(
    state: StockResearchState,
    financial_data: dict[str, Any],
) -> dict[str, Any]:
    company = financial_data.get("company", {})
    return {
        "company": {
            "name": company.get("name"),
            "symbol": state["stock_symbol"],
            "isin": company.get("isin"),
        },
        "metadata": {
            "analysis_date": state.get("analysis_date", date.today().isoformat()),
            "currency": "INR",
            "unit": "likely_inr_crore",
            "reporting_basis": "consolidated",
            "sources": [
                "upstox",
                "screener_excel",
            ],
        },
        "calculated_metrics": {
            "revenue_growth": financial_data.get("revenue_growth", {}),
            "profitability": financial_data.get("profitability", {}),
            "return_ratios": financial_data.get("return_ratios", {}),
        },
        "historical_data": {
            "annual": financial_data.get("profitability", {}).get(
                "period_values", {}
            ),
            "quarterly": financial_data.get("quarterly_revenue", {}),
        },
        "data_quality": {
            "warnings": [],
            "missing_metrics": [],
            "provisional_metrics": [
                "ebitda",
                "roce",
            ],
            "cross_source_validation": [],
            "provider_errors": financial_data.get("provider_errors", {}),
        },
        "source_file": company.get("source_file"),
    }


def financial_agent(
    state: StockResearchState,
) -> dict:
    """Collect, calculate and interpret financial performance metrics."""
    symbol = state["stock_symbol"]
    isin = state.get("isin") if "isin" in state else None
    try:
        step("Reading financial statements from Upstox and the Screener file")
        data_provider = FinancialMetricDataProvider()
        financial_data = data_provider.collect(
            isin=isin,
            company_hint=symbol,
        )
    except Exception as exc:
        return {
            "agent_results": {
                "financial": {
                    "status": "error",
                    "stock_symbol": symbol,
                    "error": str(exc),
                }
            }
        }

    try:
        llm_instance = LLMInstanceFactory.create_open_router_llm_instance(
            settings.OPEN_ROUTER_FINANCIAL_AGENT_MODEL
        )
        payload = build_llm_payload(state, financial_data)
        step("Calculated growth, margins and returns; the AI now writes the report")
        response = llm_instance.invoke([
            SystemMessage(content=build_financial_system_prompt()),
            HumanMessage(
                content=(
                    "Analyze the following financial data and return the required "
                    "JSON report:\n"
                    f"{__import__('json').dumps(payload, ensure_ascii=False, default=str)}"
                )
            ),
        ])
        report = extract_json_object(response)
    except Exception as exc:
        return {
            "agent_results": {
                "financial": {
                    "status": "error",
                    "stock_symbol": symbol,
                    "error": f"LLM report generation failed: {exc}",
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
            agent_name="financial",
            filename="financial_report.json",
            payload=report,
        )

        step("Report saved; the AI now shortens it to a summary")
        summary_llm = LLMInstanceFactory.create_open_router_llm_instance(
            settings.OPEN_ROUTER_SUMMARY_MODEL
        )
        summary_response = summary_llm.invoke([
            SystemMessage(content=build_financial_summary_system_prompt()),
            HumanMessage(
                content=(
                    "Summarize the following financial performance report:\n"
                    f"{__import__('json').dumps(report, ensure_ascii=False, default=str)}"
                )
            ),
        ])
        summary = extract_json_object(summary_response)
    except Exception as exc:
        return {
            "agent_results": {
                "financial": {
                    "status": "error",
                    "stock_symbol": symbol,
                    "error": f"Financial report storage or summarization failed: {exc}",
                }
            },
            "run_id": state.get("run_id"),
        }

    return {
        "agent_results": {
            "financial": {
                "status": "completed",
                "stock_symbol": symbol,
                "summary": summary,
                "report_ref": report_ref,
            }
        },
        "run_id": run_id,
    }
