from __future__ import annotations

class FinancialHealthCalculations:
    @staticmethod
    def ratio(numerator: float | None, denominator: float | None) -> float | None:
        if numerator is None or denominator in (None, 0):
            return None
        return round(numerator / denominator, 4)

    @staticmethod
    def percentage(numerator: float | None, denominator: float | None) -> float | None:
        if numerator is None or denominator in (None, 0):
            return None
        return round((numerator / denominator) * 100, 4)

    @staticmethod
    def growth(current: float | None, previous: float | None) -> float | None:
        if current is None or previous in (None, 0):
            return None
        return round(((current - previous) / abs(previous)) * 100, 4)

    @staticmethod
    def latest(values: dict[str, float | None]) -> dict:
        available = [
            (period, value)
            for period, value in values.items()
            if value is not None
        ]
        if not available:
            return {"period": None, "value": None}
        period, value = sorted(available)[-1]
        return {"period": period, "value": value}

    @classmethod
    def calculate(cls, annual: dict) -> dict:
        debt_to_equity = {}
        interest_coverage = {}
        current_ratio = {}
        quick_ratio = {}
        operating_cash_flow = {}
        free_cash_flow = {}
        cash_conversion = {}
        net_debt_to_ebitda = {}
        receivables = {}
        inventory = {}
        financing_cash_flow = {}
        shares = {}

        for period in sorted(annual):
            sections = annual[period]
            balance = sections.get("balance_sheet", {})
            income = sections.get("income_statement", {})
            cash = sections.get("cash_flow", {})
            share = sections.get("share_information", {})

            equity = cls._number(balance.get("shareholders_equity"))
            debt = cls._number(balance.get("total_debt"))
            ebit = cls._number(income.get("ebit"))
            finance_cost = cls._number(income.get("finance_cost"))
            ebitda = cls._number(income.get("ebitda"))
            current_assets = cls._number(balance.get("current_assets"))
            current_liabilities = cls._number(balance.get("current_liabilities"))
            inventory_value = cls._number(balance.get("inventory"))
            receivables_value = cls._number(balance.get("trade_receivables"))
            cash_value = cls._number(balance.get("cash_and_cash_equivalents"))
            short_term_investments = cls._number(
                balance.get("short_term_investments")
            )
            operating_cash = cls._number(cash.get("operating_cash_flow"))
            net_profit = cls._number(income.get("net_profit"))
            capex = cls._number(cash.get("capital_expenditure"))
            financing_cash = cls._number(cash.get("financing_cash_flow"))
            share_count = cls._number(share.get("number_of_shares"))

            debt_to_equity[period] = cls.ratio(debt, equity)
            interest_coverage[period] = cls.ratio(ebit, finance_cost)
            current_ratio[period] = cls.ratio(
                current_assets,
                current_liabilities,
            )
            quick_assets = (
                current_assets - inventory_value
                if current_assets is not None and inventory_value is not None
                else None
            )
            quick_ratio[period] = cls.ratio(
                quick_assets,
                current_liabilities,
            )
            operating_cash_flow[period] = operating_cash
            free_cash_flow[period] = (
                operating_cash - capex
                if operating_cash is not None and capex is not None
                else None
            )
            cash_conversion[period] = cls.percentage(
                operating_cash,
                net_profit,
            )
            net_debt = (
                debt - ((cash_value or 0) + (short_term_investments or 0))
                if debt is not None
                else None
            )
            net_debt_to_ebitda[period] = cls.ratio(net_debt, ebitda)
            receivables[period] = receivables_value
            inventory[period] = inventory_value
            financing_cash_flow[period] = financing_cash
            shares[period] = share_count

        receivables_growth = cls._growth_series(receivables)
        inventory_growth = cls._growth_series(inventory)
        operating_cash_trend = cls._growth_series(operating_cash_flow)

        return {
            "debt_to_equity": debt_to_equity,
            "interest_coverage_ratio": interest_coverage,
            "current_ratio": current_ratio,
            "quick_ratio": quick_ratio,
            "operating_cash_flow": operating_cash_flow,
            "free_cash_flow": free_cash_flow,
            "cash_conversion_percent": cash_conversion,
            "net_debt_to_ebitda": net_debt_to_ebitda,
            "receivables": receivables,
            "inventory": inventory,
            "receivables_growth": receivables_growth,
            "inventory_growth": inventory_growth,
            "operating_cash_flow_growth": operating_cash_trend,
            "financing_cash_flow": financing_cash_flow,
            "number_of_shares": shares,
            "latest": {
                "debt_to_equity": cls.latest(debt_to_equity),
                "interest_coverage_ratio": cls.latest(interest_coverage),
                "current_ratio": cls.latest(current_ratio),
                "quick_ratio": cls.latest(quick_ratio),
                "operating_cash_flow": cls.latest(operating_cash_flow),
                "free_cash_flow": cls.latest(free_cash_flow),
                "cash_conversion_percent": cls.latest(cash_conversion),
                "net_debt_to_ebitda": cls.latest(net_debt_to_ebitda),
            },
        }

    @staticmethod
    def _number(value: object) -> float | None:
        if value in (None, ""):
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    @classmethod
    def _growth_series(
        cls,
        values: dict[str, float | None],
    ) -> list[dict]:
        periods = sorted(period for period, value in values.items() if value is not None)
        result = []
        for index in range(1, len(periods)):
            current_period = periods[index]
            previous_period = periods[index - 1]
            result.append({
                "period": current_period,
                "base_period": previous_period,
                "growth_percent": cls.growth(
                    values[current_period],
                    values[previous_period],
                ),
            })
        return result
