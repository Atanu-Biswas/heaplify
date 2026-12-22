import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from langchain_core.messages import AIMessage

from stock_research.agents.financial_health_agent.financial_health_agent import (
    build_llm_payload,
    financial_health_agent,
)
from stock_research.agents.financial_health_agent.financial_health_calculations import (
    FinancialHealthCalculations,
)
from stock_research.config.settings import settings
from stock_research.unit_test.example_workbook import skip_without_upload
from stock_research.agents.financial_agent.data_provider import (
    FinancialMetricDataProvider,
)


class MockHealthProvider:
    def collect(self, isin=None, company_hint=None):
        return {
            "company": {},
            "financial_health": {
                "company": {
                    "symbol": "TEST",
                    "company_name": "TEST COMPANY",
                    "isin": isin,
                    "industry": None,
                    "reporting_basis": "CONSOLIDATED",
                    "currency": "INR",
                    "unit": "CRORE",
                },
                "annual": {
                    "FY2022": {
                        "balance_sheet": {
                            "total_assets": 1500000,
                            "shareholders_equity": 500000,
                            "total_debt": 300000,
                            "current_assets": 300000,
                            "current_liabilities": 250000,
                            "cash_and_cash_equivalents": 50000,
                            "short_term_investments": 20000,
                            "inventory": 80000,
                            "trade_receivables": 60000,
                        },
                        "income_statement": {
                            "revenue": 600000,
                            "ebit": 90000,
                            "ebitda": 120000,
                            "finance_cost": 20000,
                            "net_profit": 50000,
                        },
                        "cash_flow": {
                            "operating_cash_flow": 100000,
                            "capital_expenditure": 60000,
                        },
                        "share_information": {
                            "number_of_shares": 6760000000,
                        },
                    }
                },
                "quarterly": {},
                "data_quality": {
                    "sources": ["UPSTOX", "SCREENER"],
                    "missing_fields": [],
                    "warnings": [],
                },
            },
        }


class MockReportLLM:
    def invoke(self, messages):
        return AIMessage(content=json.dumps({
            "agent": "financial_health_agent",
            "conclusion": "Test health report",
        }))


class MockSummaryLLM:
    def invoke(self, messages):
        return AIMessage(content=json.dumps({
            "overall_assessment": "Test summary",
            "key_warnings": [],
            "financial_health_score": None,
            "data_confidence": "medium",
        }))


class FinancialHealthAgentTests(unittest.TestCase):
    def test_real_data_dump_financial_health_agent_input_and_output(self):
        if not settings.OPEN_ROUTER_API_KEY:
            self.skipTest("OPEN_ROUTER_API_KEY is not configured")
        if not settings.OPEN_ROUTER_FINANCIAL_HEALTH_AGENT_MODEL:
            self.skipTest(
                "OPEN_ROUTER_FINANCIAL_HEALTH_AGENT_MODEL is not configured"
            )
        if not settings.OPEN_ROUTER_SUMMARY_MODEL:
            self.skipTest("OPEN_ROUTER_SUMMARY_MODEL is not configured")

        symbol = os.getenv("FINANCIAL_HEALTH_TEST_SYMBOL", "RELIANCE")
        isin = os.getenv("FINANCIAL_HEALTH_TEST_ISIN", "INE002A01018")
        state = {
            "stock_symbol": symbol,
            "isin": isin,
            "analysis_date": "2026-12-18",
            "run_id": f"test-{symbol.lower()}",
            "agent_results": {},
        }
        output_path = (
            Path(__file__).resolve().parent
            / "output"
        )
        output_path.mkdir(parents=True, exist_ok=True)
        input_path = output_path / "financial_health_agent_input_actual.json"
        output_json_path = (
            output_path / "financial_health_agent_output_actual.json"
        )
        report_path = output_path / "financial_health_agent_report_actual.json"

        skip_without_upload(self, isin)
        provider = FinancialMetricDataProvider()
        collected = provider.collect(isin=isin, company_hint=symbol)
        health_data = collected["financial_health"]
        payload = build_llm_payload(state, health_data)

        result = financial_health_agent(state)

        input_path.write_text(
            json.dumps(
                payload,
                indent=2,
                ensure_ascii=False,
                default=str,
            ) + "\n",
            encoding="utf-8",
        )
        output_json_path.write_text(
            json.dumps(result, indent=2, ensure_ascii=False, default=str) + "\n",
            encoding="utf-8",
        )
        financial_health = result["agent_results"]["financial_health"]
        if financial_health.get("report_ref", {}).get("path"):
            stored_report = Path(financial_health["report_ref"]["path"])
            if stored_report.exists():
                report_path.write_text(
                    stored_report.read_text(encoding="utf-8"),
                    encoding="utf-8",
                )

        dumped_input = json.loads(input_path.read_text(encoding="utf-8"))
        dumped_output = json.loads(output_json_path.read_text(encoding="utf-8"))
        self.assertEqual(dumped_input["company"]["symbol"], symbol)
        self.assertIn("annual", dumped_input)
        self.assertIn("quarterly", dumped_input)
        self.assertIn("data_quality", dumped_input)
        self.assertNotIn("calculated_metrics", dumped_input)
        self.assertEqual(
            dumped_output["agent_results"]["financial_health"]["status"],
            "completed",
        )

    def test_calculations(self):
        metrics = FinancialHealthCalculations.calculate({
            "FY2022": {
                "balance_sheet": {
                    "shareholders_equity": 500000,
                    "total_debt": 300000,
                    "current_assets": 300000,
                    "current_liabilities": 250000,
                    "inventory": 80000,
                    "cash_and_cash_equivalents": 50000,
                    "short_term_investments": 20000,
                },
                "income_statement": {
                    "ebit": 90000,
                    "ebitda": 120000,
                    "finance_cost": 20000,
                    "net_profit": 50000,
                },
                "cash_flow": {
                    "operating_cash_flow": 100000,
                    "capital_expenditure": 60000,
                },
                "share_information": {},
            }
        })

        self.assertEqual(metrics["debt_to_equity"]["FY2022"], 0.6)
        self.assertEqual(metrics["interest_coverage_ratio"]["FY2022"], 4.5)
        self.assertEqual(metrics["current_ratio"]["FY2022"], 1.2)
        self.assertEqual(metrics["quick_ratio"]["FY2022"], 0.88)
        self.assertEqual(metrics["free_cash_flow"]["FY2022"], 40000)
        self.assertEqual(metrics["cash_conversion_percent"]["FY2022"], 200)
        self.assertEqual(metrics["net_debt_to_ebitda"]["FY2022"], 1.9167)

    def test_agent_state_does_not_attach_report(self):
        state = {
            "stock_symbol": "TEST",
            "isin": "INE000000000",
            "analysis_date": "2026-12-18",
            "agent_results": {},
        }
        with (
            patch(
                "stock_research.agents.financial_health_agent."
                "financial_health_agent.FinancialMetricDataProvider",
                return_value=MockHealthProvider(),
            ),
            patch(
                "stock_research.agents.financial_health_agent."
                "financial_health_agent.LLMInstanceFactory."
                "create_open_router_llm_instance",
                side_effect=[MockReportLLM(), MockSummaryLLM()],
            ),
            patch(
                "stock_research.agents.financial_health_agent."
                "financial_health_agent.VirtualFileSystem.write_json",
                return_value={
                    "uri": "vfs://runs/test/financial_health/report.json",
                    "path": "/tmp/report.json",
                },
            ),
        ):
            result = financial_health_agent(state)

        financial = result["agent_results"]["financial_health"]
        self.assertEqual(financial["status"], "completed")
        self.assertIn("summary", financial)
        self.assertIn("report_ref", financial)
        self.assertNotIn("llm_report", financial)
        self.assertNotIn("data", financial)


if __name__ == "__main__":
    unittest.main()
