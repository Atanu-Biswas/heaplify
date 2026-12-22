import unittest

from stock_research.agents.financial_agent.data_provider import (
    FinancialMetricDataProvider,
)
from stock_research.agents.financial_agent.financial_calculations import (
    FinancialCalculations,
)
from stock_research.unit_test.example_workbook import EXAMPLE, MemoryWorkbooks


class MockUpstoxProvider:
    def get_income_statement(
        self,
        isin,
        statement_type="consolidated",
        time_period="yearly",
    ):
        return {"status": "success", "data": {}}

    def get_balance_sheet(self, isin, statement_type="consolidated"):
        return {"status": "success", "data": {}}

    def get_cash_flow(self, isin, statement_type="consolidated"):
        return {"status": "success", "data": {}}


class FinancialDataProviderTests(unittest.TestCase):
    def test_screener_figures_without_upstox_figures(self):
        provider = FinancialMetricDataProvider(
            MemoryWorkbooks(EXAMPLE), upstox_provider=MockUpstoxProvider()
        )
        result = provider.collect(isin=EXAMPLE.isin)

        self.assertEqual(result["company"]["name"], "EXAMPLE INDUSTRIES LTD")
        self.assertIn("2026", result["revenue_growth"]["period_values"])
        self.assertIsNotNone(
            result["revenue_growth"]["3_year_cagr"]
        )
        self.assertIsNotNone(
            result["revenue_growth"]["10_year_cagr"]
        )
        self.assertIn("2026", result["profitability"]["net_profit_margin"])

    def test_cagr_and_margin_calculations(self):
        revenue = {"2023": 100.0, "2024": 110.0, "2025": 121.0, "2026": 133.1}
        net_profit = {"2023": 10.0, "2024": 11.0, "2025": 12.1, "2026": 13.31}

        cagr = FinancialCalculations.cagr_from_series(revenue, 3)
        margins = FinancialCalculations.margin(net_profit, revenue)

        self.assertEqual(cagr, 10.0)
        self.assertEqual(margins["2026"], 10.0)

    def test_financial_health_data_is_prepared(self):
        provider = FinancialMetricDataProvider(
            MemoryWorkbooks(EXAMPLE), upstox_provider=MockUpstoxProvider()
        )
        result = provider.collect(isin=EXAMPLE.isin)
        health = result["financial_health"]

        self.assertEqual(health["company"]["isin"], EXAMPLE.isin)
        self.assertIn("annual", health)
        self.assertIn("quarterly", health)
        self.assertIn("data_quality", health)


if __name__ == "__main__":
    unittest.main()
