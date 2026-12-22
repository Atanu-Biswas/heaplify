import json
import unittest
from pathlib import Path
from unittest.mock import patch

from langchain_core.messages import AIMessage

from stock_research.agents.financial_agent.financial_agent import (
    build_llm_payload,
    financial_agent,
)
from stock_research.agents.financial_agent.llm_config import (
    extract_json_object,
)


class MockProvider:
    def collect(self, isin=None, company_hint=None):
        return {
            "company": {
                "name": "TEST COMPANY",
                "isin": isin or "INE000000000",
                "source_file": "Test.xlsx",
            },
            "revenue_growth": {
                "3_year_cagr": 8.2,
                "period_values": {"2024": 100.0, "2025": 108.2},
                "sources": {"2024": "screener_excel", "2025": "upstox"},
            },
            "profitability": {
                "net_profit_margin": {"2024": 10.0, "2025": 12.0},
                "period_values": {"sales": {"2024": 100.0, "2025": 108.2}},
            },
            "return_ratios": {
                "roe": {"2024": 12.0, "2025": 14.0},
            },
            "quarterly_revenue": {
                "period_values": {"2025-03-31": 25.0},
            },
            "provider_errors": {},
        }


class MockLLM:
    def invoke(self, messages):
        return AIMessage(content=json.dumps({
            "agent": "financial_performance_agent",
            "executive_summary": {
                "overall_assessment": "Test report",
                "key_strengths": [],
                "key_concerns": [],
                "data_confidence": "medium",
            },
        }))


class FinancialAgentTests(unittest.TestCase):
    def test_dump_financial_agent_input_json(self):
        state = {
            "stock_symbol": "TEST",
            "isin": "INE000000000",
            "analysis_date": "2026-12-18",
            "agent_results": {},
        }
        data = MockProvider().collect(
            isin="INE000000000",
            company_hint="TEST",
        )
        payload = build_llm_payload(state, data)

        output_path = (
            Path(__file__).resolve().parent
            / "output"
            / "financial_agent_input.json"
        )
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False, default=str) + "\n",
            encoding="utf-8",
        )

        dumped = json.loads(output_path.read_text(encoding="utf-8"))
        self.assertEqual(dumped, payload)
        self.assertEqual(dumped["company"]["symbol"], "TEST")

    def test_build_llm_payload(self):
        state = {
            "stock_symbol": "TEST",
            "isin": "INE000000000",
            "analysis_date": "2026-12-18",
            "agent_results": {},
        }
        data = MockProvider().collect(
            isin="INE000000000",
            company_hint="TEST",
        )
        payload = build_llm_payload(state, data)

        self.assertEqual(payload["company"]["symbol"], "TEST")
        self.assertEqual(payload["calculated_metrics"]["revenue_growth"]["3_year_cagr"], 8.2)

    def test_agent_with_mock_llm(self):
        state = {
            "stock_symbol": "TEST",
            "isin": "INE000000000",
            "analysis_date": "2026-12-18",
            "agent_results": {},
        }
        with (
            patch(
                "stock_research.agents.financial_agent.financial_agent."
                "FinancialMetricDataProvider",
                return_value=MockProvider(),
            ),
            patch(
                "stock_research.agents.financial_agent.financial_agent."
                "LLMInstanceFactory.create_open_router_llm_instance",
                return_value=MockLLM(),
            ),
            patch(
                "stock_research.agents.financial_agent.financial_agent."
                "VirtualFileSystem.write_json",
                return_value={
                    "uri": "vfs://runs/test/financial/financial_report.json",
                    "path": "/tmp/financial_report.json",
                },
            ),
        ):
            result = financial_agent(state)

        financial = result["agent_results"]["financial"]
        self.assertEqual(financial["status"], "completed")
        self.assertIn("report_ref", financial)
        self.assertIn("summary", financial)
        self.assertNotIn("llm_report", financial)
        self.assertNotIn("data", financial)

    def test_extract_json_object_from_code_fence(self):
        response = AIMessage(content='```json\n{"agent": "financial_performance_agent"}\n```')
        parsed = extract_json_object(response)
        self.assertEqual(parsed["agent"], "financial_performance_agent")


if __name__ == "__main__":
    unittest.main()
