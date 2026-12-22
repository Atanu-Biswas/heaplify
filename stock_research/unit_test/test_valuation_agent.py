import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from langchain_core.messages import AIMessage

from stock_research.agents.valuation_agent.valuation_agent import (
    build_llm_payload,
    valuation_agent,
)
from stock_research.agents.valuation_agent.valuation_calculations import (
    ValuationCalculations,
)
from stock_research.agents.util.data_provider import FinancialMetricDataProvider
from stock_research.config.settings import settings
from stock_research.unit_test.example_workbook import EXAMPLE, MemoryWorkbooks, skip_without_upload


class MockValuationProvider:
    def collect(self, isin=None, company_hint=None):
        return {
            "company": {
                "name": "TEST COMPANY",
                "isin": isin,
                "source_file": "Test.xlsx",
            },
            "financial_health": {
                "company": {
                    "symbol": "TEST",
                    "industry": "Testing",
                    "reporting_basis": "CONSOLIDATED",
                },
                "annual": {
                    "FY2024": {
                        "balance_sheet": {
                            "total_debt": 300,
                            "cash_and_cash_equivalents": 50,
                            "shareholders_equity": 500,
                        },
                        "income_statement": {
                            "revenue": 1000,
                            "ebit": 150,
                            "ebitda": 200,
                            "net_profit": 100,
                            "eps": 10,
                        },
                        "cash_flow": {
                            "capital_expenditure": 60,
                        },
                        "share_information": {
                            "number_of_shares": 10,
                        },
                    }
                },
                "data_quality": {
                    "sources": ["UPSTOX", "SCREENER"],
                    "missing_fields": [],
                    "warnings": [],
                },
            },
        }


class MockLLM:
    def invoke(self, messages):
        return AIMessage(content=json.dumps({
            "agent": "valuation_agent",
            "conclusion": "Test valuation report",
        }))


class MockSummaryLLM:
    def invoke(self, messages):
        return AIMessage(content=json.dumps({
            "overall_assessment": "Test valuation summary",
            "valuation_status": "undetermined",
            "key_reasons": [],
            "key_risks": [],
            "data_confidence": "medium",
            "top_follow_up": [],
        }))


class ValuationAgentTests(unittest.TestCase):
    def test_current_metric_validation_records_ttm_status(self):
        annual = {
            "FY2026": {
                "balance_sheet": {
                    "shareholders_equity": 500,
                    "total_debt": 300,
                    "cash_and_cash_equivalents": 50,
                },
                "income_statement": {
                    "revenue": 1000,
                    "ebitda": 200,
                },
                "share_information": {"number_of_shares": 10},
            }
        }
        market_values = {
            "market_cap": 140,
            "enterprise_value": 150,
            "current_price": 70,
        }
        ttm = {
            "status": "available",
            "reporting_basis": "UNVERIFIED",
            "revenue": {
                "status": "available",
                "value": 900,
                "periods": ["2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"],
                "source": "SCREENER",
            },
            "net_profit": {
                "status": "available",
                "value": 80,
                "periods": ["2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"],
                "source": "SCREENER",
            },
            "eps": {
                "status": "available",
                "value": 8,
                "method": "ttm_attributable_earnings_over_latest_share_count",
                "source": "SCREENER_CALCULATED",
                "basis_status": "provisional",
            },
        }
        relative = ValuationCalculations.relative_valuation(
            annual,
            market_values,
            ttm=ttm,
        )
        validation = relative["metric_validation"]
        self.assertEqual(validation["P_E"]["validation_status"], "provisional")
        self.assertEqual(validation["P_E"]["calculation_status"], "calculated")
        self.assertEqual(
            validation["P_S"]["source_metadata"]["reporting_basis"],
            "UNVERIFIED",
        )
        self.assertEqual(validation["PEG"]["calculation_status"], "not_calculated")

    def test_missing_denominators_remain_not_calculated(self):
        annual = {
            "FY2026": {
                "balance_sheet": {
                    "shareholders_equity": 0,
                    "total_debt": 300,
                    "cash_and_cash_equivalents": 50,
                },
                "income_statement": {
                    "revenue": None,
                    "ebitda": None,
                },
                "share_information": {"number_of_shares": 10},
            }
        }
        market_values = {
            "market_cap": 140,
            "enterprise_value": 150,
            "current_price": 70,
        }
        relative = ValuationCalculations.relative_valuation(
            annual,
            market_values,
        )
        validation = relative["metric_validation"]
        self.assertIsNone(validation["P_B"]["value"])
        self.assertIsNone(validation["EV_EBITDA"]["value"])
        self.assertIsNone(validation["P_S"]["value"])
        self.assertIsNone(validation["EV_SALES"]["value"])

    def test_historical_publication_dates_are_not_inferred(self):
        annual = {
            "FY2026": {
                "balance_sheet": {
                    "shareholders_equity": 500,
                    "total_debt": 300,
                    "cash_and_cash_equivalents": 50,
                },
                "income_statement": {
                    "revenue": 1000,
                    "ebitda": 200,
                    "net_profit": None,
                },
                "share_information": {"number_of_shares": 10},
            }
        }
        historical = ValuationCalculations.historical_valuation(
            annual,
            [{"timestamp": "2026-03-31", "close": 1246}],
        )
        period = historical["by_period"]["FY2026"]
        self.assertIsNone(period["results_publication_date"])
        self.assertFalse(period["financial_data_available_at_valuation_date"])
        self.assertEqual(period["look_ahead_bias_status"], "unknown")
        self.assertEqual(
            historical["publication_date_validation"]["status"],
            "not_verified",
        )
    def test_current_valuation_consumes_ttm_denominators(self):
        annual = {
            "FY2026": {
                "balance_sheet": {
                    "shareholders_equity": 566235,
                    "total_debt": 234008,
                    "cash_and_cash_equivalents": 108179,
                },
                "income_statement": {
                    "revenue": 504026,
                    "ebitda": 147171,
                },
                "share_information": {"number_of_shares": 13532472634},
            }
        }
        market_values = {
            "market_cap": 1686146.0901964,
            "enterprise_value": 1811975.0901964,
            "current_price": 1246,
        }
        ttm = {
            "status": "available",
            "revenue": {
                "status": "available",
                "value": 599012,
                "periods": ["2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"],
                "source": "SCREENER",
            },
            "net_profit": {
                "status": "available",
                "value": 45444,
                "periods": ["2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"],
                "source": "SCREENER",
            },
            "eps": {
                "status": "available",
                "value": 33.5814,
                "method": "ttm_attributable_earnings_over_latest_share_count",
                "source": "SCREENER_CALCULATED",
            },
        }

        relative = ValuationCalculations.relative_valuation(
            annual,
            market_values,
            ttm=ttm,
        )

        self.assertEqual(relative["current"]["P/E"], 37.1038)
        self.assertEqual(relative["current"]["P/S"], 2.8149)
        self.assertEqual(relative["current"]["EV/Sales"], 3.0249)
        self.assertEqual(relative["current"]["basis"], "TTM")
        self.assertEqual(relative["current"]["TTM_status"], "available")
        self.assertEqual(relative["current"]["period"]["start"], "2025-12-31")
        self.assertEqual(relative["current"]["period"]["end"], "2026-09-30")
        self.assertEqual(relative["current"]["TTM_period"]["start"], "2025-12-31")
        self.assertEqual(relative["current"]["TTM_period"]["end"], "2026-09-30")

    def test_historical_window_requires_fy2022_through_fy2026(self):
        annual = {}
        for year in range(2017, 2027):
            annual[f"FY{year}"] = {
                "balance_sheet": {
                    "total_debt": 300,
                    "cash_and_cash_equivalents": 50,
                    "shareholders_equity": 500,
                },
                "income_statement": {
                    "revenue": 1000,
                    "ebitda": 200,
                    "net_profit": 100,
                    "eps": 10,
                },
                "share_information": {"number_of_shares": 10},
            }
        historical = ValuationCalculations.historical_valuation(
            annual,
            [
                {"timestamp": f"{year}-03-31", "close": 100 + year - 2022}
                for year in range(2022, 2027)
            ],
            current_pe=20,
        )

        self.assertEqual(historical["window"]["start_period"], "FY2022")
        self.assertEqual(historical["window"]["end_period"], "FY2026")
        self.assertEqual(historical["five_year"]["P/E"]["count"], 5)
        self.assertEqual(historical["window"]["status"], "available")

    def test_quarterly_figures_of_the_screener_file(self):
        provider = FinancialMetricDataProvider(
            MemoryWorkbooks(EXAMPLE), upstox_provider=None,
        )
        collected = provider.collect(
            isin=EXAMPLE.isin,
            company_hint=EXAMPLE.symbol,
        )
        quarterly = collected["quarterly"]
        self.assertIn("2026-03-31", quarterly["net_profit"])
        self.assertIn("2026-03-31", quarterly["revenue"])

    def test_net_profit_conflict_is_not_silently_resolved(self):
        observations, conflicts = (
            FinancialMetricDataProvider._build_metric_observations(
                {"net_profit": {"2026": 95610.0}},
                {"net_profit": {"2026": 43851.0}},
                "net_profit",
                metric="net_profit",
            )
        )
        self.assertTrue(observations)
        self.assertEqual(conflicts[0]["resolution_status"], "incompatible")
        self.assertEqual(conflicts[0]["period"], "2026")

    def test_historical_and_relative_fy2026_pe_are_reconciled(self):
        annual = {
            "FY2026": {
                "balance_sheet": {
                    "total_debt": 300,
                    "cash_and_cash_equivalents": 50,
                    "shareholders_equity": 500,
                },
                "income_statement": {
                    "revenue": 1000,
                    "ebit": 150,
                    "ebitda": 200,
                    "net_profit": 100,
                    "eps": 65.5527,
                },
                "cash_flow": {},
                "share_information": {"number_of_shares": 10},
            }
        }
        market_values = {
            "market_cap": 1490,
            "enterprise_value": 1740,
            "current_price": 1246,
        }
        historical_prices = [
            {"timestamp": "2026-03-31", "close": 1343.9}
        ]

        relative = ValuationCalculations.relative_valuation(
            annual,
            market_values,
            historical_prices,
        )
        historical = ValuationCalculations.historical_valuation(
            annual,
            historical_prices,
            relative["current"]["P/E"],
        )

        relative_pe = relative["annual"]["P/E"]["FY2026"]
        historical_pe = historical["by_period"]["FY2026"]["P/E"]
        self.assertEqual(relative_pe, 20.5011)
        self.assertEqual(historical_pe, 20.5011)

    def test_real_data_dump_valuation_agent_input_and_output(self):
        if not settings.OPEN_ROUTER_API_KEY:
            self.skipTest("OPEN_ROUTER_API_KEY is not configured")
        if not settings.OPEN_ROUTER_VALUATION_AGENT_MODEL:
            self.skipTest("OPEN_ROUTER_VALUATION_AGENT_MODEL is not configured")
        if not settings.OPEN_ROUTER_SUMMARY_MODEL:
            self.skipTest("OPEN_ROUTER_SUMMARY_MODEL is not configured")

        symbol = os.getenv("VALUATION_TEST_SYMBOL", "RELIANCE")
        isin = os.getenv("VALUATION_TEST_ISIN", "INE002A01018")
        state = {
            "stock_symbol": symbol,
            "isin": isin,
            "analysis_date": "2026-12-19",
            "run_id": f"test-{symbol.lower()}",
            "agent_results": {},
        }

        skip_without_upload(self, isin)
        provider = FinancialMetricDataProvider()
        collected = provider.collect(isin=isin, company_hint=symbol)
        payload = build_llm_payload(state, collected)

        output_dir = Path(__file__).resolve().parent / "output"
        output_dir.mkdir(parents=True, exist_ok=True)
        input_path = output_dir / "valuation_agent_input_actual.json"
        input_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False, default=str) + "\n",
            encoding="utf-8",
        )

        result = valuation_agent(state)
        output_path = output_dir / "valuation_agent_output_actual.json"
        output_path.write_text(
            json.dumps(result, indent=2, ensure_ascii=False, default=str) + "\n",
            encoding="utf-8",
        )

        valuation = result["agent_results"]["valuation"]
        if valuation.get("report_ref", {}).get("path"):
            stored_report = Path(valuation["report_ref"]["path"])
            if stored_report.exists():
                (output_dir / "valuation_agent_report_actual.json").write_text(
                    stored_report.read_text(encoding="utf-8"),
                    encoding="utf-8",
                )

        dumped_input = json.loads(input_path.read_text(encoding="utf-8"))
        dumped_output = json.loads(output_path.read_text(encoding="utf-8"))
        self.assertEqual(dumped_input["company"]["symbol"], symbol)
        self.assertIn("calculated_metrics", dumped_input)
        self.assertEqual(
            dumped_output["agent_results"]["valuation"]["status"],
            "completed",
        )

    def test_relative_and_historical_calculations(self):
        market_values = {
            "current_price": 140,
            "shares_outstanding": 10,
            "diluted_shares_outstanding": 10,
            "market_cap": 1400,
            "total_debt": 300,
            "cash_and_cash_equivalents": 50,
            "net_debt": 250,
            "enterprise_value": 1650,
        }
        annual = {
            "FY2024": {
                "balance_sheet": {
                    "total_debt": 300,
                    "cash_and_cash_equivalents": 50,
                    "shareholders_equity": 500,
                },
                "income_statement": {
                    "revenue": 1000,
                    "ebit": 150,
                    "ebitda": 200,
                    "net_profit": 100,
                    "eps": 10,
                },
                "cash_flow": {},
                "share_information": {"number_of_shares": 10},
            }
        }

        relative = ValuationCalculations.relative_valuation(
            annual,
            market_values,
        )
        historical = ValuationCalculations.historical_valuation(
            annual,
            [{"timestamp": "2024-03-31", "close": 140}],
            relative["current"]["P/E"],
        )

        self.assertEqual(relative["current"]["P/E"], 14)
        self.assertEqual(relative["current"]["P/B"], 2.8)
        self.assertEqual(relative["current"]["EV/EBITDA"], 8.25)
        self.assertEqual(relative["current"]["PEG"], None)
        self.assertIn("unavailable", relative["PEG_status"])
        self.assertEqual(historical["five_year"]["P/E"]["count"], 1)
        self.assertEqual(historical["current_vs_historical"]["current_P/E"], 14)

    def test_missing_cash_does_not_create_net_debt(self):
        annual = {
            "FY2024": {
                "balance_sheet": {
                    "total_debt": 300,
                    "shareholders_equity": 500,
                },
                "income_statement": {},
                "cash_flow": {},
                "share_information": {"number_of_shares": 10},
            }
        }
        market_values = ValuationCalculations.market_values(
            {
                "current_price": 140,
                "shares_outstanding": 10,
            },
            annual,
        )
        self.assertIsNone(market_values["cash_and_cash_equivalents"])
        self.assertIsNone(market_values["net_debt"])
        self.assertIsNone(market_values["enterprise_value"])

    def test_dcf_scenario(self):
        annual = {
            "FY2024": {
                "balance_sheet": {
                    "total_debt": 300,
                    "cash_and_cash_equivalents": 50,
                },
                "income_statement": {
                    "revenue": 1000,
                    "ebit": 150,
                    "depreciation": 30,
                    "tax_rate": 0.25,
                },
                "cash_flow": {
                    "capital_expenditure": 60,
                    "change_in_working_capital": 10,
                },
                "share_information": {"number_of_shares": 10},
            }
        }
        market_values = {
            "current_price": 100,
            "diluted_shares_outstanding": 10,
            "net_debt": 250,
        }
        assumptions = {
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

        dcf = ValuationCalculations.dcf(
            annual,
            market_values,
            assumptions,
        )

        self.assertEqual(dcf["status"], "calculated")
        self.assertIn("base", dcf["scenarios"])
        self.assertIsNotNone(
            dcf["scenarios"]["base"]["intrinsic_value_per_share"]
        )
        self.assertTrue(dcf["sensitivity"])

    def test_historical_summary_includes_minimum_and_maximum(self):
        annual = {
            "FY2025": {
                "balance_sheet": {
                    "shareholders_equity": 500,
                    "total_debt": 300,
                    "cash_and_cash_equivalents": 50,
                },
                "income_statement": {
                    "revenue": 900,
                    "ebitda": 180,
                    "net_profit": 80,
                    "eps": 10,
                },
                "share_information": {"number_of_shares": 8},
            },
            "FY2026": {
                "balance_sheet": {
                    "shareholders_equity": 600,
                    "total_debt": 300,
                    "cash_and_cash_equivalents": 50,
                },
                "income_statement": {
                    "revenue": 1000,
                    "ebitda": 200,
                    "net_profit": 75,
                    "eps": 7,
                },
                "share_information": {"number_of_shares": 10},
            },
        }
        market_values = {
            "market_cap": 140,
            "enterprise_value": 150,
            "current_price": 70,
        }
        historical = ValuationCalculations.historical_valuation(
            annual,
            [
                {"timestamp": "2025-03-31", "close": 100},
                {"timestamp": "2026-03-31", "close": 140},
            ],
        )
        pe_summary = historical["five_year"]["P/E"]
        self.assertIn("minimum", pe_summary)
        self.assertIn("maximum", pe_summary)
        self.assertIn("P/S", historical["five_year"])
        self.assertIn("EV/Sales", historical["five_year"])

    def test_ttm_requires_four_consecutive_available_quarters(self):
        from stock_research.agents.util.data_provider import (
            FinancialMetricDataProvider,
        )

        ttm = FinancialMetricDataProvider._ttm_from_quarters({
            "2026-03-31": 10,
            "2026-06-30": 11,
            "2026-09-30": 12,
            "2026-12-31": 13,
        })
        self.assertEqual(ttm["status"], "available")
        self.assertEqual(ttm["value"], 46)

    def test_eps_growth_is_structured_and_negative_growth_rejects_peg(self):
        annual = {
            "FY2025": {
                "balance_sheet": {"shareholders_equity": 500},
                "income_statement": {
                    "revenue": 900,
                    "ebitda": 180,
                    "net_profit": 80,
                    "eps": 10,
                },
                "share_information": {"number_of_shares": 8},
            },
            "FY2026": {
                "balance_sheet": {"shareholders_equity": 500},
                "income_statement": {
                    "revenue": 1000,
                    "ebitda": 200,
                    "net_profit": 75,
                    "eps": 7,
                },
                "share_information": {"number_of_shares": 10},
            },
        }
        market_values = {
            "market_cap": 140,
            "enterprise_value": 150,
            "current_price": 70,
        }

        relative = ValuationCalculations.relative_valuation(
            annual,
            market_values,
        )

        self.assertEqual(relative["EPS_growth"]["yoy"]["value"], -30)
        self.assertEqual(relative["EPS_growth"]["yoy"]["start_period"], "FY2025")
        self.assertEqual(relative["EPS_growth"]["yoy"]["end_period"], "FY2026")
        self.assertEqual(relative["EPS_growth"]["yoy"]["method"], "YOY")
        self.assertIsNone(relative["current"]["PEG"])
        self.assertIn("yoy", relative["PEG"])

    def test_dcf_rejects_invalid_wacc_and_terminal_growth(self):
        annual = {
            "FY2026": {
                "balance_sheet": {
                    "cash_and_cash_equivalents": 50,
                },
                "income_statement": {
                    "revenue": 1000,
                    "ebit": 150,
                    "depreciation": 30,
                    "tax_rate": 0.25,
                },
                "cash_flow": {
                    "capital_expenditure": 60,
                    "change_in_working_capital": 10,
                },
                "share_information": {"number_of_shares": 10},
            }
        }
        market_values = {
            "current_price": 100,
            "diluted_shares_outstanding": 10,
            "net_debt": 250,
        }
        assumptions = {
            "forecast_years": 5,
            "bear_case": {
                "revenue_growth": 0.04,
                "ebit_margin": 0.09,
                "wacc": 0.03,
                "terminal_growth": 0.05,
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

        dcf = ValuationCalculations.dcf(
            annual,
            market_values,
            assumptions,
        )

        self.assertEqual(dcf["status"], "provisional")
        self.assertTrue(
            any(
                "WACC must exceed terminal growth" in error
                for error in dcf["assumption_errors"]
            )
        )
        state = {
            "stock_symbol": "TEST",
            "isin": "INE000000000",
            "analysis_date": "2026-12-19",
            "agent_results": {},
        }
        payload = build_llm_payload(
            state,
            MockValuationProvider().collect(
                isin="INE000000000",
                company_hint="TEST",
            ),
        )

        self.assertEqual(payload["company"]["symbol"], "TEST")
        self.assertIn("relative_valuation", payload["calculated_metrics"])
        self.assertIn("historical_valuation", payload["calculated_metrics"])
        self.assertIn("intrinsic_valuation", payload["calculated_metrics"])


if __name__ == "__main__":
    unittest.main()
