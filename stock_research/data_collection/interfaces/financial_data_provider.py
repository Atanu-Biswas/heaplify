from abc import ABC, abstractmethod
from typing import Any


class FinancialDataProvider(ABC):

    @abstractmethod
    def get_income_statement(
        self,
        isin: str,
        statement_type: str = "consolidated",
        time_period: str = "yearly"
    ) -> dict[str, Any]:
        pass

    @abstractmethod
    def get_balance_sheet(
        self,
        isin: str,
        statement_type: str = "consolidated"
    ) -> dict[str, Any]:
        pass

    @abstractmethod
    def get_cash_flow(
        self,
        isin: str,
        statement_type: str = "consolidated"
    ) -> dict[str, Any]:
        pass