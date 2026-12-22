from __future__ import annotations

from datetime import date
import json
import uuid
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from stock_research.agents.create_llm_instance import LLMInstanceFactory
from stock_research.agents.util.data_provider import FinancialMetricDataProvider
from stock_research.agents.util.llm_config import extract_json_object
from stock_research.config.settings import settings
from stock_research.progress import step
from stock_research.state import StockResearchState
from stock_research.virtual_file_system import VirtualFileSystem
from .valuation_calculations import ValuationCalculations
from .llm_config import (
    build_valuation_summary_system_prompt,
    build_valuation_system_prompt,
)


def calculate_valuation(
    collected: dict[str, Any],
    assumptions: dict[str, Any],
    market_data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    company = collected.get("company", {})
    health = collected.get("financial_health", {})
    annual = health.get("annual", {})
    market_data = market_data or collected.get("market_data", {}) or {}
    market_values = ValuationCalculations.market_values(market_data, annual)
    relative = ValuationCalculations.relative_valuation(
        annual,
        market_values,
        market_data.get("historical_prices", []) or [],
        collected.get("ttm"),
    )
    historical = ValuationCalculations.historical_valuation(
        annual,
        market_data.get("historical_prices", []) or [],
        relative["current"]["P/E"],
    )
    dcf = ValuationCalculations.dcf(annual, market_values, assumptions)
    return {
        "company": company,
        "market_values": market_values,
        "relative_valuation": relative,
        "historical_valuation": historical,
        "intrinsic_valuation": {
            "DCF": dcf,
            "earnings_based": {"status": "not_implemented"},
            "FCF_yield": {"status": "not_implemented"},
            "DDM": {"status": "not_implemented"},
        },
    }


def build_llm_payload(
    state: StockResearchState,
    collected: dict[str, Any],
    assumptions: dict[str, Any] | None = None,
) -> dict[str, Any]:
    assumptions = assumptions or {
        "forecast_years": 5,
        "bear_case": {
            "revenue_growth": 0.04,
            "ebit_margin": 0.09,
            "wacc": 0.13,
            "terminal_growth": 0.03,
        },
        "base_case": {
            "revenue_growth": 0.08,
            "ebit_margin": 0.11,
            "wacc": 0.11,
            "terminal_growth": 0.04,
        },
        "bull_case": {
            "revenue_growth": 0.12,
            "ebit_margin": 0.13,
            "wacc": 0.10,
            "terminal_growth": 0.05,
        },
    }
    health = collected.get("financial_health", {})
    calculated = calculate_valuation(collected, assumptions)
    return {
        "company": {
            "symbol": state["stock_symbol"],
            "company_name": collected.get("company", {}).get("name"),
            "industry": health.get("company", {}).get("industry"),
            "reporting_basis": "CONSOLIDATED",
            "currency": "INR",
            "unit": "CRORE",
            "analysis_date": state.get("analysis_date", date.today().isoformat()),
            "industry_classification": {
                "macro_sector": None,
                "sector": None,
                "industry": health.get("company", {}).get("industry"),
                "basic_industry": None,
            },
        },
        "valuation_assumptions": assumptions,
        "ttm": collected.get("ttm", {
            "status": "unavailable",
            "revenue": {"status": "unavailable", "value": None},
            "net_profit": {"status": "unavailable", "value": None},
            "eps": {"status": "unavailable", "value": None},
        }),
        "calculated_metrics": calculated,
        "data_quality": health.get("data_quality", {}),
    }


def valuation_agent(state: StockResearchState) -> dict:
    symbol = state["stock_symbol"]
    isin = state.get("isin") if "isin" in state else None
    try:
        step("Reading share prices and financial statements")
        collected = FinancialMetricDataProvider().collect(
            isin=isin,
            company_hint=symbol,
        )
        payload = build_llm_payload(state, collected)
        step("Calculated today's and past price multiples; the AI now judges them")
    except Exception as exc:
        return {
            "agent_results": {
                "valuation": {
                    "status": "error",
                    "stock_symbol": symbol,
                    "error": f"Valuation data collection failed: {exc}",
                }
            }
        }

    try:
        report_llm = LLMInstanceFactory.create_open_router_llm_instance(
            settings.OPEN_ROUTER_VALUATION_AGENT_MODEL
        )
        response = report_llm.invoke([
            SystemMessage(content=build_valuation_system_prompt()),
            HumanMessage(
                content=(
                    "Analyze the calculated valuation data and return the "
                    "required JSON report:\n"
                    f"{json.dumps(payload, ensure_ascii=False, default=str)}"
                )
            ),
        ])
        report = extract_json_object(response)
    except Exception as exc:
        return {
            "agent_results": {
                "valuation": {
                    "status": "error",
                    "stock_symbol": symbol,
                    "error": f"Valuation report generation failed: {exc}",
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
            agent_name="valuation",
            filename="valuation_report.json",
            payload=report,
        )
        summary_llm = LLMInstanceFactory.create_open_router_llm_instance(
            settings.OPEN_ROUTER_SUMMARY_MODEL
        )
        summary_response = summary_llm.invoke([
            SystemMessage(content=build_valuation_summary_system_prompt()),
            HumanMessage(
                content=(
                    "Summarize the following valuation report:\n"
                    f"{json.dumps(report, ensure_ascii=False, default=str)}"
                )
            ),
        ])
        summary = extract_json_object(summary_response)
    except Exception as exc:
        return {
            "agent_results": {
                "valuation": {
                    "status": "error",
                    "stock_symbol": symbol,
                    "error": f"Valuation report storage or summarization failed: {exc}",
                }
            },
            "run_id": state.get("run_id"),
        }

    return {
        "agent_results": {
            "valuation": {
                "status": "completed",
                "execution_status": "COMPLETED",
                "stock_symbol": symbol,
                "summary": summary,
                "report_ref": report_ref,
            }
        },
        "run_id": run_id,
    }
