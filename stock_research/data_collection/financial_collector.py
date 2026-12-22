from typing import Any

from data_collection.interfaces.financial_data_provider import (
    FinancialDataProvider
)


class FinancialCollector:

    def __init__(self, provider: FinancialDataProvider):
        self.provider = provider

    def collect(
        self,
        isin: str,
        statement_type: str = "consolidated"
    ) -> dict[str, Any]:

        return {
            "income_statement": self.provider.get_income_statement(
                isin,
                statement_type,
                "yearly"
            ),

            "quarterly_income_statement": self.provider.get_income_statement(
                isin,
                statement_type,
                "quarterly"
            ),

            "balance_sheet": self.provider.get_balance_sheet(
                isin,
                statement_type
            ),

            "cash_flow": self.provider.get_cash_flow(
                isin,
                statement_type
            )
        }